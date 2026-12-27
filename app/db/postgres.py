"""PostgreSQL access layer.

This is the only module that talks to PostgreSQL. Every SQL statement is
parameterised; schema, indexes and the required queries live in ``sql/`` as
numbered migrations and named query files.

Booking rules enforced here (and by the database itself):
* one active row per (technician, date, slot)  -> uq_schedule_active_slot
* one active row per visit                     -> uq_schedule_active_visit
* a schedule row must point at real capacity  -> fk_schedule_capacity
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any

import psycopg
from psycopg import errors as pg_errors
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.domain.schemas import (
    SLOT_CODES,
    RunStatus,
    ScheduleStatus,
    VisitStatus,
    WaitingStatus,
)

logger = logging.getLogger(__name__)

SQL_DIR = Path(__file__).resolve().parent / "sql"
QUERY_DIR = SQL_DIR / "queries"

_ACTIVE_SCHEDULE = "s.status <> 'released'"


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class StoreError(Exception):
    """Base class for PostgreSQL-layer failures."""


class SlotTakenError(StoreError):
    """The (technician, slot) pair is already held or booked, or is not capacity."""


class ReviewConflictError(StoreError):
    """A dispatcher review action conflicts with the current schedule."""

    def __init__(self, conflicts: list[dict[str, Any]]) -> None:
        super().__init__("Review actions conflict with the current schedule")
        self.conflicts = conflicts


class ActiveRunExistsError(StoreError):
    """A run is already awaiting input or review."""


class VisitNotFoundError(StoreError):
    """The visit id does not exist for this date."""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _as_date(value: date | str) -> date:
    return value if isinstance(value, date) else date.fromisoformat(str(value))


def _query(name: str) -> str:
    return (QUERY_DIR / f"{name}.sql").read_text(encoding="utf-8")


def _iso(value: Any) -> Any:
    """Turn date/datetime values into ISO strings for JSON-like state."""
    if isinstance(value, date):
        return value.isoformat()
    return value


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


class PostgresStore:
    """Repository around a psycopg connection pool."""

    def __init__(self, dsn: str, *, max_pool_size: int = 8) -> None:
        self.dsn = dsn
        self._max_pool_size = max_pool_size
        self._pool: ConnectionPool | None = None
        self._pool_lock = threading.Lock()

    # -- lifecycle ---------------------------------------------------------

    @property
    def pool(self) -> ConnectionPool:
        if self._pool is None:
            with self._pool_lock:
                if self._pool is None:
                    self._pool = ConnectionPool(
                        self.dsn,
                        min_size=1,
                        max_size=self._max_pool_size,
                        kwargs={"row_factory": dict_row},
                        open=True,
                    )
        return self._pool

    def close(self) -> None:
        if self._pool is not None:
            self._pool.close()
            self._pool = None

    @contextmanager
    def _tx(self) -> Iterator[psycopg.Connection]:
        with self.pool.connection() as conn:
            with conn.transaction():
                yield conn

    def health(self) -> bool:
        try:
            with self.pool.connection() as conn:
                conn.execute("SELECT 1").fetchone()
            return True
        except Exception:  # pragma: no cover - depends on a down database
            logger.exception("PostgreSQL health check failed")
            return False

    # -- migrations --------------------------------------------------------

    def migrate(self) -> list[str]:
        """Apply numbered SQL files that have not been applied yet."""
        applied: list[str] = []
        with self._tx() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version    TEXT PRIMARY KEY,
                    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
            done = {
                row["version"]
                for row in conn.execute("SELECT version FROM schema_migrations").fetchall()
            }
            for path in sorted(SQL_DIR.glob("*.sql")):
                if path.name in done:
                    continue
                logger.info("Applying migration %s", path.name)
                conn.execute(path.read_text(encoding="utf-8"))
                conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (path.name,))
                applied.append(path.name)
        return applied

    def reset_schema(self) -> None:
        """Drop every table in the public schema and recreate the schema.

        Used by tests and by ``scripts/seed.py --reset``. Never called by the
        running application.
        """
        with self.pool.connection() as conn:
            conn.execute("DROP SCHEMA IF EXISTS public CASCADE")
            conn.execute("CREATE SCHEMA public")
            conn.commit()

    # -- reads: day, visits, capacity -------------------------------------

    def load_day_visits(self, visit_date: date | str) -> list[dict[str, Any]]:
        with self.pool.connection() as conn:
            rows = conn.execute(
                _query("day_visits"), {"visit_date": _as_date(visit_date)}
            ).fetchall()
        return [self._visit_row(row) for row in rows]

    def count_visits(self, visit_date: date | str) -> int:
        """Number of visits on a date, including waiting-list visits."""
        with self.pool.connection() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM visits WHERE visit_date = %s",
                (_as_date(visit_date),),
            ).fetchone()
        return int(row["n"])

    def waiting_entries(self, visit_date: date | str) -> list[dict[str, Any]]:
        with self.pool.connection() as conn:
            rows = conn.execute(
                _query("waiting_entries"), {"visit_date": _as_date(visit_date)}
            ).fetchall()
        return [
            {
                **row,
                "visit_date": _iso(row["visit_date"]),
                "added_at": row["added_at"].isoformat() if row["added_at"] else None,
            }
            for row in rows
        ]

    def get_visit(self, visit_id: int) -> dict[str, Any] | None:
        with self.pool.connection() as conn:
            row = conn.execute(
                """
                SELECT v.id, v.customer_id, v.visit_date, v.appliance, v.problem,
                       v.landmark, v.status, v.requested_slot, v.slot_certainty,
                       c.name AS customer_name, c.phone, c.language, c.do_not_call
                FROM visits v JOIN customers c ON c.id = v.customer_id
                WHERE v.id = %s
                """,
                (visit_id,),
            ).fetchone()
        return self._visit_row(row) if row else None

    @staticmethod
    def _visit_row(row: dict[str, Any]) -> dict[str, Any]:
        return {**row, "visit_date": _iso(row["visit_date"])}

    def is_do_not_call(self, customer_id: int) -> bool:
        with self.pool.connection() as conn:
            row = conn.execute(
                "SELECT do_not_call FROM customers WHERE id = %s", (customer_id,)
            ).fetchone()
        return bool(row and row["do_not_call"])

    def active_slot_for_visit(self, visit_id: int) -> dict[str, Any] | None:
        with self.pool.connection() as conn:
            return conn.execute(_query("active_slot_for_visit"), {"visit_id": visit_id}).fetchone()

    def open_slots(self, visit_date: date | str) -> list[dict[str, Any]]:
        """Free capacity for the date, ordered by slot, then technician id."""
        with self.pool.connection() as conn:
            rows = conn.execute(
                _query("open_slots"), {"visit_date": _as_date(visit_date)}
            ).fetchall()
        order = {code: i for i, code in enumerate(SLOT_CODES)}
        return sorted(rows, key=lambda r: (order.get(r["slot_code"], 99), r["technician_id"]))

    def slot_is_open(self, visit_date: date | str, technician_id: int, slot_code: str) -> bool:
        return any(
            s["technician_id"] == technician_id and s["slot_code"] == slot_code
            for s in self.open_slots(visit_date)
        )

    def technician_capacity(self, visit_date: date | str) -> list[dict[str, Any]]:
        with self.pool.connection() as conn:
            return conn.execute(
                _query("technician_capacity"), {"visit_date": _as_date(visit_date)}
            ).fetchall()

    def schedule_rows(self, visit_date: date | str) -> list[dict[str, Any]]:
        """The required schedule query: active rows joined and ordered."""
        with self.pool.connection() as conn:
            return conn.execute(
                _query("schedule_for_date"), {"visit_date": _as_date(visit_date)}
            ).fetchall()

    # -- writes: calls -----------------------------------------------------

    def record_response(
        self, visit_id: int, attempt: int, turn: int, key_pressed: str | None, outcome: str
    ) -> bool:
        """Save one customer response. Repeat-safe on (visit, attempt, turn)."""
        with self._tx() as conn:
            cur = conn.execute(
                """
                INSERT INTO call_responses (visit_id, attempt, turn, key_pressed, outcome)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (visit_id, attempt, turn) DO NOTHING
                """,
                (visit_id, attempt, turn, key_pressed, outcome),
            )
            return cur.rowcount == 1

    def call_responses(self, visit_id: int) -> list[dict[str, Any]]:
        with self.pool.connection() as conn:
            return conn.execute(
                """
                SELECT visit_id, attempt, turn, key_pressed, outcome, created_at
                FROM call_responses WHERE visit_id = %s
                ORDER BY attempt ASC, turn ASC
                """,
                (visit_id,),
            ).fetchall()

    def set_visit_status(self, visit_id: int, status: VisitStatus | str) -> None:
        with self._tx() as conn:
            conn.execute(
                "UPDATE visits SET status = %s, updated_at = now() WHERE id = %s",
                (str(status), visit_id),
            )

    def update_visit_details(
        self,
        visit_id: int,
        *,
        problem: str | None = None,
        landmark: str | None = None,
        appliance: str | None = None,
    ) -> None:
        """Store details as they are collected; None arguments are left untouched."""
        with self._tx() as conn:
            conn.execute(
                """
                UPDATE visits
                SET problem    = COALESCE(%s, problem),
                    landmark   = COALESCE(%s, landmark),
                    appliance  = COALESCE(%s, appliance),
                    updated_at = now()
                WHERE id = %s
                """,
                (problem, landmark, appliance, visit_id),
            )

    def set_do_not_call(self, customer_id: int) -> None:
        with self._tx() as conn:
            conn.execute("UPDATE customers SET do_not_call = TRUE WHERE id = %s", (customer_id,))

    # -- writes: schedule --------------------------------------------------

    def confirm_visit(self, visit_id: int, reason: str) -> dict[str, Any]:
        """Mark an existing reservation as booked and the visit as confirmed."""
        with self._tx() as conn:
            row = conn.execute(_query("active_slot_for_visit"), {"visit_id": visit_id}).fetchone()
            if row is None:
                raise StoreError(f"Visit {visit_id} has no active reservation to confirm")
            conn.execute(
                """
                UPDATE schedule SET status = 'booked', reason = %s, updated_at = now()
                WHERE id = %s
                """,
                (reason, row["id"]),
            )
            conn.execute(
                "UPDATE visits SET status = 'confirmed', updated_at = now() WHERE id = %s",
                (visit_id,),
            )
        return {**row, "status": ScheduleStatus.BOOKED.value, "reason": reason}

    def hold_visit(self, visit_id: int, visit_status: VisitStatus | str, reason: str) -> None:
        """Keep the visit's slot reserved (held) if it has one, and set status."""
        with self._tx() as conn:
            conn.execute(
                """
                UPDATE schedule SET status = 'held', reason = %s, updated_at = now()
                WHERE visit_id = %s AND status <> 'released'
                """,
                (reason, visit_id),
            )
            conn.execute(
                "UPDATE visits SET status = %s, updated_at = now() WHERE id = %s",
                (str(visit_status), visit_id),
            )

    def release_visit(
        self,
        visit_id: int,
        reason: str,
        visit_status: VisitStatus | str = VisitStatus.CANCELLED,
    ) -> None:
        """Free the visit's active slot (if any) and set the visit status."""
        with self._tx() as conn:
            conn.execute(
                """
                UPDATE schedule SET status = 'released', reason = %s, updated_at = now()
                WHERE visit_id = %s AND status <> 'released'
                """,
                (reason, visit_id),
            )
            conn.execute(
                "UPDATE visits SET status = %s, updated_at = now() WHERE id = %s",
                (str(visit_status), visit_id),
            )

    def save_reschedule_preference(
        self,
        visit_id: int,
        requested_slot: str | None,
        certainty: str | None,
        reason: str,
    ) -> None:
        """Save a reschedule preference for the Decision agent.

        The visit's old slot is released: the customer has said they cannot use
        it, so keeping it reserved would waste capacity. The visit becomes
        ``reschedule_pending`` with no active schedule row.
        """
        with self._tx() as conn:
            conn.execute(
                """
                UPDATE schedule SET status = 'released', reason = %s, updated_at = now()
                WHERE visit_id = %s AND status <> 'released'
                """,
                (reason, visit_id),
            )
            conn.execute(
                """
                UPDATE visits
                SET status = 'reschedule_pending', requested_slot = %s,
                    slot_certainty = %s, updated_at = now()
                WHERE id = %s
                """,
                (requested_slot, certainty, visit_id),
            )

    def book_slot(
        self,
        visit_id: int,
        visit_date: date | str,
        technician_id: int,
        slot_code: str,
        reason: str,
        *,
        schedule_status: ScheduleStatus | str = ScheduleStatus.BOOKED,
        visit_status: VisitStatus | str = VisitStatus.CONFIRMED,
        release_existing: bool = True,
    ) -> None:
        """Reserve a capacity slot for a visit, atomically.

        Releasing the visit's current reservation and inserting the new one
        happen in one transaction. Concurrent attempts on the same slot race
        on ``uq_schedule_active_slot``; exactly one commits and the other gets
        :class:`SlotTakenError`.
        """
        day = _as_date(visit_date)
        try:
            with self._tx() as conn:
                if release_existing:
                    conn.execute(
                        """
                        UPDATE schedule SET status = 'released', reason = %s, updated_at = now()
                        WHERE visit_id = %s AND status <> 'released'
                        """,
                        (f"released: {reason}", visit_id),
                    )
                conn.execute(
                    """
                    INSERT INTO schedule
                        (technician_id, visit_date, slot_code, visit_id, status, reason)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (technician_id, day, slot_code, visit_id, str(schedule_status), reason),
                )
                conn.execute(
                    "UPDATE visits SET status = %s, updated_at = now() WHERE id = %s",
                    (str(visit_status), visit_id),
                )
        except pg_errors.UniqueViolation as exc:
            constraint = getattr(exc.diag, "constraint_name", "") or ""
            if "uq_schedule_active_visit" in constraint:
                raise SlotTakenError(
                    f"Visit {visit_id} already holds an active reservation ({constraint})"
                ) from exc
            raise SlotTakenError(
                f"Slot {slot_code} with technician {technician_id} is already taken"
            ) from exc
        except pg_errors.ForeignKeyViolation as exc:
            raise SlotTakenError(
                f"Technician {technician_id} does not work slot {slot_code} on {day.isoformat()}"
            ) from exc

    def mark_waiting(self, visit_id: int, status: WaitingStatus | str) -> None:
        with self._tx() as conn:
            conn.execute(
                """
                UPDATE waiting_list SET status = %s
                WHERE visit_id = %s AND status IN ('waiting', 'offered')
                """,
                (str(status), visit_id),
            )

    # -- dispatcher review -------------------------------------------------

    def apply_review_actions(self, actions: Iterable[dict[str, Any]]) -> None:
        """Apply all dispatcher review actions in one transaction.

        ``assign`` needs ``technician_id`` and ``slot``; ``cancel`` and
        ``keep_held`` only need ``visit_id``. If any action conflicts (slot
        taken, unknown visit, missing fields) nothing is applied and
        :class:`ReviewConflictError` lists every conflict.
        """
        actions = list(actions)
        conflicts: list[dict[str, Any]] = []
        with self._tx() as conn:
            seen_visits: set[int] = set()
            for action in actions:
                visit_id = int(action["visit_id"])
                kind = str(action["action"])
                note = action.get("note")
                if visit_id in seen_visits:
                    conflicts.append(
                        {
                            "visit_id": visit_id,
                            "code": "DUPLICATE_VISIT",
                            "message": "The same visit appears more than once",
                        }
                    )
                    continue
                seen_visits.add(visit_id)
                visit = conn.execute(
                    "SELECT id, visit_date, status FROM visits WHERE id = %s FOR UPDATE",
                    (visit_id,),
                ).fetchone()
                if visit is None:
                    conflicts.append(
                        {
                            "visit_id": visit_id,
                            "code": "VISIT_NOT_FOUND",
                            "message": f"Visit {visit_id} does not exist",
                        }
                    )
                    continue
                if kind == "assign":
                    technician_id = action.get("technician_id")
                    slot = action.get("slot")
                    if technician_id is None or slot is None:
                        conflicts.append(
                            {
                                "visit_id": visit_id,
                                "code": "MISSING_FIELDS",
                                "message": "assign needs technician_id and slot",
                            }
                        )
                        continue
                    capacity = conn.execute(
                        """
                        SELECT 1 FROM technician_slots
                        WHERE technician_id = %s AND visit_date = %s AND slot_code = %s
                        """,
                        (technician_id, visit["visit_date"], slot),
                    ).fetchone()
                    if capacity is None:
                        conflicts.append(
                            {
                                "visit_id": visit_id,
                                "code": "SLOT_NOT_CAPACITY",
                                "message": f"Technician {technician_id} does not work {slot}",
                            }
                        )
                        continue
                    try:
                        with conn.transaction():
                            conn.execute(
                                """
                                UPDATE schedule SET status = 'released',
                                       reason = %s, updated_at = now()
                                WHERE visit_id = %s AND status <> 'released'
                                """,
                                ("released: dispatcher reassigned the visit", visit_id),
                            )
                            conn.execute(
                                """
                                INSERT INTO schedule
                                    (technician_id, visit_date, slot_code, visit_id, status, reason)
                                VALUES (%s, %s, %s, %s, 'booked', %s)
                                """,
                                (
                                    technician_id,
                                    visit["visit_date"],
                                    slot,
                                    visit_id,
                                    f"dispatcher assigned: {note}"
                                    if note
                                    else "dispatcher assigned",
                                ),
                            )
                            conn.execute(
                                "UPDATE visits SET status = 'confirmed', updated_at = now() "
                                "WHERE id = %s",
                                (visit_id,),
                            )
                            conn.execute(
                                "UPDATE waiting_list SET status = 'placed' "
                                "WHERE visit_id = %s AND status IN ('waiting', 'offered')",
                                (visit_id,),
                            )
                    except pg_errors.UniqueViolation:
                        conflicts.append(
                            {
                                "visit_id": visit_id,
                                "code": "SLOT_TAKEN",
                                "message": f"Slot {slot} with technician {technician_id} is taken",
                                "technician_id": technician_id,
                                "slot": slot,
                            }
                        )
                elif kind == "cancel":
                    conn.execute(
                        """
                        UPDATE schedule SET status = 'released', reason = %s, updated_at = now()
                        WHERE visit_id = %s AND status <> 'released'
                        """,
                        (
                            f"dispatcher cancelled: {note}" if note else "dispatcher cancelled",
                            visit_id,
                        ),
                    )
                    conn.execute(
                        "UPDATE visits SET status = 'cancelled', updated_at = now() WHERE id = %s",
                        (visit_id,),
                    )
                    conn.execute(
                        "UPDATE waiting_list SET status = 'declined' "
                        "WHERE visit_id = %s AND status IN ('waiting', 'offered')",
                        (visit_id,),
                    )
                elif kind == "keep_held":
                    # No schedule change: the reservation (if any) stays as it is.
                    continue
                else:
                    conflicts.append(
                        {
                            "visit_id": visit_id,
                            "code": "UNKNOWN_ACTION",
                            "message": f"Unknown review action {kind!r}",
                        }
                    )
            if conflicts:
                # Raising inside _tx rolls the whole transaction back.
                raise ReviewConflictError(conflicts)

    # -- runs registry -----------------------------------------------------

    def create_run(self, run_id: str, visit_date: date | str) -> None:
        try:
            with self._tx() as conn:
                conn.execute(
                    "INSERT INTO runs (run_id, visit_date, status) VALUES (%s, %s, %s)",
                    (run_id, _as_date(visit_date), RunStatus.AWAITING_INPUT.value),
                )
        except pg_errors.UniqueViolation as exc:
            raise ActiveRunExistsError("A run is already active") from exc

    def update_run_status(self, run_id: str, status: RunStatus | str) -> None:
        with self._tx() as conn:
            conn.execute(
                "UPDATE runs SET status = %s, updated_at = now() WHERE run_id = %s",
                (str(status), run_id),
            )

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self.pool.connection() as conn:
            row = conn.execute("SELECT * FROM runs WHERE run_id = %s", (run_id,)).fetchone()
        return self._run_row(row) if row else None

    def active_run(self) -> dict[str, Any] | None:
        with self.pool.connection() as conn:
            row = conn.execute(
                "SELECT * FROM runs WHERE status IN ('awaiting_input', 'awaiting_review') LIMIT 1"
            ).fetchone()
        return self._run_row(row) if row else None

    def latest_run_for_date(self, visit_date: date | str) -> dict[str, Any] | None:
        with self.pool.connection() as conn:
            row = conn.execute(
                """
                SELECT * FROM runs WHERE visit_date = %s AND status <> 'failed'
                ORDER BY created_at DESC LIMIT 1
                """,
                (_as_date(visit_date),),
            ).fetchone()
        return self._run_row(row) if row else None

    def list_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self.pool.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM runs ORDER BY created_at DESC LIMIT %s", (limit,)
            ).fetchall()
        return [self._run_row(row) for row in rows]

    @staticmethod
    def _run_row(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "run_id": row["run_id"],
            "visit_date": _iso(row["visit_date"]),
            "status": row["status"],
            "created_at": row["created_at"].isoformat(),
            "updated_at": row["updated_at"].isoformat(),
        }
