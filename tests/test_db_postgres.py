"""PostgreSQL layer tests: schema, seed, constraints, concurrency and queries."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import psycopg
import pytest

from app.db.postgres import (
    ActiveRunExistsError,
    PostgresStore,
    ReviewConflictError,
    SlotTakenError,
    StoreError,
)
from tests.conftest import TEST_DAY


def _table_names(store: PostgresStore) -> set[str]:
    with store.pool.connection() as conn:
        rows = conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
        ).fetchall()
    return {row["tablename"] for row in rows}


def _visit_id(store: PostgresStore, customer_name: str) -> int:
    with store.pool.connection() as conn:
        row = conn.execute(
            """
            SELECT v.id FROM visits v JOIN customers c ON c.id = v.customer_id
            WHERE c.name = %s AND v.visit_date = %s
            """,
            (customer_name, TEST_DAY),
        ).fetchone()
    return int(row["id"])


def _active_rows(store: PostgresStore, visit_date: date = TEST_DAY) -> list[dict]:
    with store.pool.connection() as conn:
        return conn.execute(
            "SELECT * FROM schedule WHERE visit_date = %s AND status <> 'released' ORDER BY id",
            (visit_date,),
        ).fetchall()


# ---------------------------------------------------------------------------
# Schema and seed
# ---------------------------------------------------------------------------


def test_migrations_create_all_tables(store: PostgresStore) -> None:
    tables = _table_names(store)
    assert {
        "customers",
        "technicians",
        "technician_slots",
        "visits",
        "waiting_list",
        "call_responses",
        "schedule",
        "runs",
        "schema_migrations",
    } <= tables


def test_migrations_are_idempotent(store: PostgresStore) -> None:
    assert store.migrate() == []  # nothing left to apply


def test_required_indexes_exist(store: PostgresStore) -> None:
    with store.pool.connection() as conn:
        rows = conn.execute(
            "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public'"
        ).fetchall()
    indexes = {row["indexname"]: row["indexdef"] for row in rows}
    assert "uq_schedule_active_slot" in indexes
    assert "uq_schedule_active_visit" in indexes
    # Both are partial unique indexes that ignore released rows.
    assert "UNIQUE" in indexes["uq_schedule_active_slot"]
    assert "status" in indexes["uq_schedule_active_slot"]
    assert "UNIQUE" in indexes["uq_schedule_active_visit"]
    assert "idx_visits_date_status" in indexes
    assert "uq_runs_single_active" in indexes


def test_seed_fills_the_whole_day(seeded: date, store: PostgresStore) -> None:
    with store.pool.connection() as conn:
        counts = {
            table: conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]
            for table in ("technicians", "technician_slots", "visits", "waiting_list", "schedule")
        }
    assert counts["technicians"] == 3
    assert counts["technician_slots"] == 10  # 4 + 3 + 3
    assert counts["visits"] == 14  # 10 scheduled + 4 waiting-list visits
    assert counts["waiting_list"] == 4
    assert counts["schedule"] == 10
    assert store.open_slots(seeded) == []  # the day starts full
    statuses = {row["status"] for row in _active_rows(store)}
    assert statuses == {"held"}


def test_capacity_per_technician_is_4_3_3(store: PostgresStore) -> None:
    from scripts.seed import seed_day

    seed_day(store, TEST_DAY)
    with store.pool.connection() as conn:
        rows = conn.execute(
            """
            SELECT t.name, COUNT(*) AS n FROM technician_slots ts
            JOIN technicians t ON t.id = ts.technician_id
            WHERE ts.visit_date = %s GROUP BY t.name ORDER BY t.name
            """,
            (TEST_DAY,),
        ).fetchall()
    assert {row["name"]: row["n"] for row in rows} == {
        "Anita Sharma": 3,
        "Ravi Kumar": 4,
        "Suresh Patil": 3,
    }


def test_required_schedule_query_returns_10_visits_ordered(
    seeded: date, store: PostgresStore
) -> None:
    rows = store.schedule_rows(seeded)
    assert len(rows) == 10
    assert [(r["technician_id"], r["slot_code"]) for r in rows] == sorted(
        (r["technician_id"], r["slot_code"]) for r in rows
    )
    assert {"customer_name", "appliance", "schedule_status", "reason"} <= set(rows[0])
    assert all(row["schedule_status"] == "held" for row in rows)


# ---------------------------------------------------------------------------
# Double booking is blocked by the database
# ---------------------------------------------------------------------------


def test_direct_insert_cannot_double_book_a_slot(seeded: date, store: PostgresStore) -> None:
    waiting_visit = _visit_id(store, "Pooja Deshmukh")
    with pytest.raises(psycopg.errors.UniqueViolation):
        with store.pool.connection() as conn:
            conn.execute(
                """
                INSERT INTO schedule (technician_id, visit_date, slot_code, visit_id, status, reason)
                SELECT technician_id, visit_date, slot_code, %s, 'booked', 'test'
                FROM schedule WHERE visit_id = %s
                """,
                (waiting_visit, _visit_id(store, "Asha Verma")),
            )


def test_second_slot_for_the_same_visit_is_blocked(seeded: date, store: PostgresStore) -> None:
    asha = _visit_id(store, "Asha Verma")
    with pytest.raises(SlotTakenError, match="active reservation"):
        store.book_slot(asha, seeded, 2, "16-18", "test", release_existing=False)
    # Nothing changed.
    active = store.active_slot_for_visit(asha)
    assert active is not None and active["slot_code"] == "10-12" and active["status"] == "held"


def test_booking_a_held_slot_for_another_visit_fails(seeded: date, store: PostgresStore) -> None:
    pooja = _visit_id(store, "Pooja Deshmukh")
    with pytest.raises(SlotTakenError):
        store.book_slot(pooja, seeded, 1, "10-12", "test")  # held by Asha Verma
    assert store.active_slot_for_visit(pooja) is None


def test_booking_outside_technician_capacity_fails(seeded: date, store: PostgresStore) -> None:
    pooja = _visit_id(store, "Pooja Deshmukh")
    # Anita Sharma (id 3) does not work 10-12.
    store.release_visit(_visit_id(store, "Asha Verma"), "test release")
    assert all(
        s["technician_id"] != 3 for s in store.open_slots(seeded) if s["slot_code"] == "10-12"
    )
    with pytest.raises(SlotTakenError, match="does not work"):
        store.book_slot(pooja, seeded, 3, "10-12", "test")


def test_two_concurrent_bookings_for_one_slot_exactly_one_wins(
    seeded: date, store: PostgresStore
) -> None:
    """The race from section 8: two bookings for the same slot at the same time."""
    store.release_visit(_visit_id(store, "Asha Verma"), "free 10-12 with Ravi")
    contenders = [_visit_id(store, name) for name in ("Pooja Deshmukh", "Vikram Singh")]
    open_slot = next(s for s in store.open_slots(seeded) if s["slot_code"] == "10-12")
    barrier = threading.Barrier(len(contenders))

    def attempt(visit_id: int) -> str:
        barrier.wait(timeout=10)
        try:
            store.book_slot(
                visit_id, seeded, open_slot["technician_id"], "10-12", "concurrent test"
            )
            return "booked"
        except SlotTakenError:
            return "taken"

    with ThreadPoolExecutor(max_workers=len(contenders)) as pool:
        results = list(pool.map(attempt, contenders))

    assert sorted(results) == ["booked", "taken"]
    with store.pool.connection() as conn:
        active = conn.execute(
            """
            SELECT visit_id FROM schedule
            WHERE technician_id = %s AND visit_date = %s AND slot_code = '10-12' AND status <> 'released'
            """,
            (open_slot["technician_id"], seeded),
        ).fetchall()
    assert len(active) == 1
    assert active[0]["visit_id"] in contenders


# ---------------------------------------------------------------------------
# Booking operations
# ---------------------------------------------------------------------------


def test_confirm_visit_turns_held_into_booked(seeded: date, store: PostgresStore) -> None:
    asha = _visit_id(store, "Asha Verma")
    store.confirm_visit(asha, "customer pressed 1")
    active = store.active_slot_for_visit(asha)
    assert active["status"] == "booked" and active["reason"] == "customer pressed 1"
    assert store.get_visit(asha)["status"] == "confirmed"


def test_release_frees_the_slot_and_rebooking_works(seeded: date, store: PostgresStore) -> None:
    asha = _visit_id(store, "Asha Verma")
    store.release_visit(asha, "customer cancelled")
    assert store.active_slot_for_visit(asha) is None
    free = store.open_slots(seeded)
    assert [(s["technician_id"], s["slot_code"]) for s in free] == [(1, "10-12")]

    pooja = _visit_id(store, "Pooja Deshmukh")
    store.book_slot(pooja, seeded, 1, "10-12", "waiting-list customer confirmed")
    assert store.open_slots(seeded) == []
    assert store.active_slot_for_visit(pooja)["status"] == "booked"
    # The released row is kept as history, not deleted.
    with store.pool.connection() as conn:
        released = conn.execute(
            "SELECT status, reason FROM schedule WHERE visit_id = %s AND status = 'released'",
            (asha,),
        ).fetchall()
    assert len(released) == 1 and released[0]["reason"] == "customer cancelled"


def test_rebooking_a_visit_releases_its_previous_slot(seeded: date, store: PostgresStore) -> None:
    imran = _visit_id(store, "Imran Sheikh")  # 12-14 with Suresh (id 2)
    kavita = _visit_id(store, "Kavita Nair")  # 12-14 with Anita (id 3)
    store.release_visit(kavita, "customer rescheduled")
    store.book_slot(imran, seeded, 3, "12-14", "customer rescheduled on call")
    active = store.active_slot_for_visit(imran)
    assert (active["technician_id"], active["slot_code"], active["status"]) == (
        3,
        "12-14",
        "booked",
    )
    freed = [(s["technician_id"], s["slot_code"]) for s in store.open_slots(seeded)]
    assert freed == [(2, "12-14")]


def test_hold_visit_reserves_slot_without_confirming(seeded: date, store: PostgresStore) -> None:
    ramesh = _visit_id(store, "Ramesh Iyer")
    store.confirm_visit(ramesh, "customer pressed 1")
    store.hold_visit(ramesh, "needs_human", "unclear after confirming")
    active = store.active_slot_for_visit(ramesh)
    assert active["status"] == "held"
    assert store.get_visit(ramesh)["status"] == "needs_human"


def test_save_reschedule_preference_releases_old_slot(seeded: date, store: PostgresStore) -> None:
    imran = _visit_id(store, "Imran Sheikh")
    store.save_reschedule_preference(imran, "14-16", "firm", "preferred slot full")
    visit = store.get_visit(imran)
    assert visit["status"] == "reschedule_pending"
    assert visit["requested_slot"] == "14-16" and visit["slot_certainty"] == "firm"
    assert store.active_slot_for_visit(imran) is None
    assert (2, "12-14") in [(s["technician_id"], s["slot_code"]) for s in store.open_slots(seeded)]


def test_record_response_is_repeat_safe(seeded: date, store: PostgresStore) -> None:
    asha = _visit_id(store, "Asha Verma")
    assert store.record_response(asha, 1, 1, "7", "invalid_key") is True
    assert store.record_response(asha, 1, 1, "7", "invalid_key") is False
    assert store.record_response(asha, 1, 2, None, "no_answer") is True
    rows = store.call_responses(asha)
    assert [(r["attempt"], r["turn"], r["key_pressed"], r["outcome"]) for r in rows] == [
        (1, 1, "7", "invalid_key"),
        (1, 2, None, "no_answer"),
    ]


def test_update_visit_details_keeps_previous_values(seeded: date, store: PostgresStore) -> None:
    asha = _visit_id(store, "Asha Verma")
    store.update_visit_details(asha, problem="drum not spinning")
    store.update_visit_details(asha, landmark="near SBI ATM")
    visit = store.get_visit(asha)
    assert visit["problem"] == "drum not spinning"
    assert visit["landmark"] == "near SBI ATM"


def test_do_not_call_can_be_set_and_read(seeded: date, store: PostgresStore) -> None:
    meera = store.get_visit(_visit_id(store, "Meera Joshi"))
    assert meera["do_not_call"] is True
    asha = store.get_visit(_visit_id(store, "Asha Verma"))
    assert asha["do_not_call"] is False
    store.set_do_not_call(asha["customer_id"])
    assert store.is_do_not_call(asha["customer_id"]) is True


def test_waiting_entries_are_ordered_by_priority(seeded: date, store: PostgresStore) -> None:
    entries = store.waiting_entries(seeded)
    assert [e["priority"] for e in entries] == [1, 2, 3, 4]
    assert [e["customer_name"] for e in entries] == [
        "Pooja Deshmukh",
        "Vikram Singh",
        "Sneha Rao",
        "Mohan Das",
    ]
    assert all(e["waiting_status"] == "waiting" for e in entries)


# ---------------------------------------------------------------------------
# Dispatcher review
# ---------------------------------------------------------------------------


def test_review_assign_cancel_and_keep_held(seeded: date, store: PostgresStore) -> None:
    asha = _visit_id(store, "Asha Verma")
    ramesh = _visit_id(store, "Ramesh Iyer")
    mug = _visit_id(store, "Farida Khan")
    store.release_visit(asha, "customer cancelled")  # frees Ravi 10-12
    store.apply_review_actions(
        [
            {"visit_id": ramesh, "action": "keep_held", "note": "will call back"},
            {"visit_id": mug, "action": "cancel", "note": "duplicate request"},
            {
                "visit_id": asha,
                "action": "assign",
                "technician_id": 1,
                "slot": "10-12",
                "note": "customer called back",
            },
        ]
    )
    assert store.get_visit(asha)["status"] == "confirmed"
    assert store.get_visit(ramesh)["status"] == "pending"
    assert store.active_slot_for_visit(ramesh)["status"] == "held"
    assert store.get_visit(mug)["status"] == "cancelled"
    assert store.active_slot_for_visit(mug) is None


def test_review_is_atomic_and_reports_slot_conflicts(seeded: date, store: PostgresStore) -> None:
    ramesh = _visit_id(store, "Ramesh Iyer")
    asha = _visit_id(store, "Asha Verma")
    with pytest.raises(ReviewConflictError) as excinfo:
        store.apply_review_actions(
            [
                {"visit_id": asha, "action": "cancel"},
                # Ravi 14-16 is held by Deepak, so this must conflict.
                {"visit_id": ramesh, "action": "assign", "technician_id": 1, "slot": "14-16"},
            ]
        )
    assert [c["code"] for c in excinfo.value.conflicts] == ["SLOT_TAKEN"]
    # The cancel in the same batch was rolled back too.
    assert store.get_visit(asha)["status"] == "pending"
    assert store.active_slot_for_visit(asha)["status"] == "held"


def test_review_assign_to_non_capacity_slot_is_rejected(seeded: date, store: PostgresStore) -> None:
    ramesh = _visit_id(store, "Ramesh Iyer")
    with pytest.raises(ReviewConflictError) as excinfo:
        store.apply_review_actions(
            [{"visit_id": ramesh, "action": "assign", "technician_id": 3, "slot": "10-12"}]
        )
    assert excinfo.value.conflicts[0]["code"] == "SLOT_NOT_CAPACITY"


# ---------------------------------------------------------------------------
# Run registry
# ---------------------------------------------------------------------------


def test_only_one_active_run_is_allowed(store: PostgresStore) -> None:
    store.create_run("run-1", TEST_DAY)
    with pytest.raises(ActiveRunExistsError):
        store.create_run("run-2", TEST_DAY)
    store.update_run_status("run-1", "completed")
    store.create_run("run-2", TEST_DAY)  # allowed once the first run is finished
    assert store.active_run()["run_id"] == "run-2"
    assert [r["run_id"] for r in store.list_runs()] == ["run-2", "run-1"]


def test_confirm_without_reservation_raises_store_error(seeded: date, store: PostgresStore) -> None:
    pooja = _visit_id(store, "Pooja Deshmukh")
    with pytest.raises(StoreError):
        store.confirm_visit(pooja, "no reservation")
