"""MongoDB access layer (transcripts, extractions, decision logs).

This is the only module that talks to MongoDB. PostgreSQL is the source of
truth: every MongoDB write happens after the PostgreSQL write has committed,
is retried, and a final failure is logged but never undoes a booking.

All writes are idempotent upserts with deterministic ``_id`` values, so a node
re-executed after a LangGraph resume cannot create duplicates.
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from typing import Any

from pymongo import ASCENDING, DESCENDING, MongoClient
from pymongo.collection import Collection
from pymongo.errors import PyMongoError

logger = logging.getLogger(__name__)


def utcnow() -> datetime:
    return datetime.now(UTC)


class MongoStore:
    """Thin wrapper over three collections with retrying, repeat-safe writes."""

    WRITE_ATTEMPTS = 3

    def __init__(self, uri: str, db_name: str, *, timeout_ms: int = 3000) -> None:
        self.uri = uri
        self.db_name = db_name
        self._client = MongoClient(uri, serverSelectionTimeoutMS=timeout_ms, tz_aware=True)
        self._db = self._client[db_name]
        self.transcripts: Collection = self._db["call_transcripts"]
        self.extractions: Collection = self._db["extractions"]
        self.decision_logs: Collection = self._db["decision_logs"]
        self.write_failures = 0

    def close(self) -> None:
        self._client.close()

    def health(self) -> bool:
        try:
            self._client.admin.command("ping")
            return True
        except Exception:  # pragma: no cover - depends on a down database
            logger.exception("MongoDB health check failed")
            return False

    def ensure_indexes(self) -> None:
        """Indexes for the required queries and idempotent lookups."""
        # Required query: decision_logs where sent_to_human is true, newest first.
        self.decision_logs.create_index([("sent_to_human", ASCENDING), ("created_at", DESCENDING)])
        self.decision_logs.create_index([("run_id", ASCENDING), ("seq", ASCENDING)])
        self.transcripts.create_index([("run_id", ASCENDING), ("visit_id", ASCENDING)])
        self.extractions.create_index([("run_id", ASCENDING), ("visit_id", ASCENDING)])

    # -- retrying writes ---------------------------------------------------

    def _write(self, op_name: str, func: Any) -> bool:
        for attempt in range(1, self.WRITE_ATTEMPTS + 1):
            try:
                func()
                return True
            except PyMongoError:
                logger.warning("MongoDB write %s failed (attempt %s)", op_name, attempt)
                if attempt < self.WRITE_ATTEMPTS:
                    time.sleep(0.05 * attempt)
        self.write_failures += 1
        logger.error(
            "MongoDB write %s failed after %s attempts; PostgreSQL state is unaffected",
            op_name,
            self.WRITE_ATTEMPTS,
        )
        return False

    # -- transcripts -------------------------------------------------------

    def save_transcript(self, call_id: str, document: dict[str, Any]) -> bool:
        """Insert or replace one call transcript (repeat-safe on call_id)."""
        doc = {**document, "call_id": call_id, "updated_at": utcnow()}
        doc.setdefault("created_at", utcnow())
        return self._write(
            "save_transcript",
            lambda: self.transcripts.replace_one({"_id": call_id}, doc, upsert=True),
        )

    def get_transcript(self, call_id: str) -> dict[str, Any] | None:
        return self.transcripts.find_one({"_id": call_id})

    def transcripts_for_run(self, run_id: str) -> list[dict[str, Any]]:
        return list(self.transcripts.find({"run_id": run_id}).sort("started_at", ASCENDING))

    # -- extractions -------------------------------------------------------

    def save_extraction(
        self, run_id: str, visit_id: int, turn: int, document: dict[str, Any]
    ) -> bool:
        """Store one model extraction (repeat-safe on run, visit, turn)."""
        doc = {
            **document,
            "run_id": run_id,
            "visit_id": visit_id,
            "turn": turn,
            "created_at": utcnow(),
        }
        key = f"{run_id}:{visit_id}:extract:{turn}"
        return self._write(
            "save_extraction",
            lambda: self.extractions.replace_one({"_id": key}, doc, upsert=True),
        )

    def extractions_for_run(self, run_id: str) -> list[dict[str, Any]]:
        return list(self.extractions.find({"run_id": run_id}).sort("created_at", ASCENDING))

    # -- decision logs -----------------------------------------------------

    def log_decision(
        self, run_id: str, seq: int, entry: dict[str, Any], trace_id: str | None
    ) -> bool:
        """Append one decision log entry (repeat-safe on run and seq)."""
        key = f"{run_id}:log:{seq}"
        doc = {
            "_id": key,
            "run_id": run_id,
            "seq": seq,
            "trace_id": trace_id or run_id,
            "created_at": utcnow(),
            **entry,
        }
        return self._write(
            "log_decision",
            lambda: self.decision_logs.replace_one({"_id": key}, doc, upsert=True),
        )

    def handed_off_decisions(
        self, limit: int = 50, run_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Required query: decision_logs where sent_to_human is true, newest first.

        Uses the compound index (sent_to_human, created_at desc).
        """
        query: dict[str, Any] = {"sent_to_human": True}
        if run_id:
            query["run_id"] = run_id
        return list(
            self.decision_logs.find(query)
            .sort([("created_at", DESCENDING), ("seq", DESCENDING)])
            .limit(limit)
        )

    def decisions_for_run(self, run_id: str) -> list[dict[str, Any]]:
        return list(self.decision_logs.find({"run_id": run_id}).sort("seq", ASCENDING))

    def describe_indexes(self) -> dict[str, list[str]]:
        """Index names per collection (used by the database tests and docs)."""
        return {
            "decision_logs": list(self.decision_logs.index_information().keys()),
            "call_transcripts": list(self.transcripts.index_information().keys()),
            "extractions": list(self.extractions.index_information().keys()),
        }
