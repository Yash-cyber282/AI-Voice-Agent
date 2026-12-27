"""MongoDB layer tests: indexes, required query, repeat-safe writes, failure handling."""

from __future__ import annotations

import time

from app.db.mongo import MongoStore


def _entry(seq: int, sent_to_human: bool, reason_code: str = "TEST") -> dict:
    return {
        "agent": "detail",
        "decision": "handoff",
        "reason": f"reason {seq}",
        "sent_to_human": sent_to_human,
        "reason_code": reason_code,
        "visit_id": 100 + seq,
    }


def test_required_compound_index_exists(mongo: MongoStore) -> None:
    info = mongo.decision_logs.index_information()
    keys = [tuple(spec["key"]) for spec in info.values()]
    assert (("sent_to_human", 1), ("created_at", -1)) in keys
    assert "run_id_1_seq_1" in info or any(
        [tuple(spec["key"]) for spec in info.values()] == [("run_id", 1), ("seq", 1)]
        for spec in info.values()
    )


def test_required_query_returns_only_handoffs_newest_first(mongo: MongoStore) -> None:
    for seq in range(1, 6):
        mongo.log_decision("run-1", seq, _entry(seq, sent_to_human=seq in (2, 4, 5)), None)
        time.sleep(0.002)
    handoffs = mongo.handed_off_decisions(limit=10, run_id="run-1")
    assert [doc["seq"] for doc in handoffs] == [5, 4, 2]
    assert all(doc["sent_to_human"] is True for doc in handoffs)
    assert [doc["seq"] for doc in mongo.handed_off_decisions(limit=2, run_id="run-1")] == [5, 4]


def test_decision_log_is_repeat_safe(mongo: MongoStore) -> None:
    assert mongo.log_decision("run-1", 1, _entry(1, True), "trace-1") is True
    changed = {**_entry(1, True), "reason": "updated after retry"}
    assert mongo.log_decision("run-1", 1, changed, "trace-1") is True
    docs = mongo.decisions_for_run("run-1")
    assert len(docs) == 1 and docs[0]["reason"] == "updated after retry"
    assert docs[0]["trace_id"] == "trace-1"


def test_transcript_is_repeat_safe_and_readable(mongo: MongoStore) -> None:
    doc = {
        "run_id": "run-1",
        "visit_id": 1,
        "language": "en",
        "turns": [{"role": "agent", "text": "Press 1 to confirm"}],
    }
    assert mongo.save_transcript("run-1:call:1", doc) is True
    doc["turns"].append({"role": "customer", "text": "1"})
    assert mongo.save_transcript("run-1:call:1", doc) is True
    stored = mongo.get_transcript("run-1:call:1")
    assert stored is not None
    assert stored["visit_id"] == 1 and len(stored["turns"]) == 2
    assert len(mongo.transcripts_for_run("run-1")) == 1


def test_extraction_is_repeat_safe(mongo: MongoStore) -> None:
    extraction = {"intent": "confirm", "urgent": False, "language": "en"}
    assert mongo.save_extraction("run-1", 7, 2, {"extraction": extraction, "errors": []}) is True
    assert (
        mongo.save_extraction("run-1", 7, 2, {"extraction": extraction, "errors": ["retry"]})
        is True
    )
    rows = mongo.extractions_for_run("run-1")
    assert len(rows) == 1 and rows[0]["errors"] == ["retry"] and rows[0]["visit_id"] == 7


def test_failed_write_is_retried_then_logged_not_raised() -> None:
    store = MongoStore("mongodb://127.0.0.1:1/", "unreachable", timeout_ms=40)
    started = time.time()
    try:
        assert store.log_decision("run-x", 1, _entry(1, True), None) is False
        assert store.write_failures == 1
    finally:
        store.close()
    assert time.time() - started < 5


def test_health_reports_availability(mongo: MongoStore) -> None:
    assert mongo.health() is True
