"""Unit tests for the pure scheduling rules of the Decision agent."""

from __future__ import annotations

from app.domain.scheduler import (
    alternative_open_slot,
    build_schedule_board,
    choose_waiting_offer,
    earliest_open_slot,
    find_open_slot_for_preference,
    open_slot_for_code,
    pick_slot_for_entry,
    rank_waiting_entries,
)


def slot(technician_id: int, slot_code: str) -> dict:
    return {
        "technician_id": technician_id,
        "technician_name": f"T{technician_id}",
        "slot_code": slot_code,
    }


def entry(
    visit_id: int, priority: int, requested: str | None, added_at: str, **overrides: object
) -> dict:
    base = {
        "visit_id": visit_id,
        "priority": priority,
        "requested_slot": requested,
        "added_at": added_at,
        "waiting_status": "waiting",
        "visit_status": "waiting",
        "do_not_call": False,
        "customer_name": f"Customer {visit_id}",
        "language": "en",
        "appliance": "washing_machine",
    }
    base.update(overrides)
    return base


def test_open_slot_for_code_picks_lowest_technician_id() -> None:
    open_slots = sorted(
        [slot(2, "12-14"), slot(1, "12-14"), slot(1, "16-18")],
        key=lambda s: (s["slot_code"], s["technician_id"]),
    )
    assert open_slot_for_code(open_slots, "12-14")["technician_id"] == 1
    assert open_slot_for_code(open_slots, "10-12") is None
    assert open_slot_for_code(open_slots, None) is None


def test_earliest_open_slot_orders_by_slot_then_technician() -> None:
    open_slots = [slot(1, "16-18"), slot(2, "12-14"), slot(1, "12-14")]
    assert earliest_open_slot(open_slots) == slot(1, "12-14")
    assert earliest_open_slot([]) is None


def test_alternative_slot_excludes_the_full_preferred_slot() -> None:
    open_slots = [slot(2, "12-14"), slot(1, "16-18")]
    assert alternative_open_slot(open_slots, "14-16") == slot(2, "12-14")
    assert alternative_open_slot(open_slots, "12-14") == slot(1, "16-18")
    assert alternative_open_slot([slot(2, "12-14")], "12-14") is None


def test_priority_dominates_fit_and_time() -> None:
    open_slots = [slot(2, "12-14")]
    entries = [
        entry(3, priority=3, requested="16-18", added_at="2026-12-26T08:00:00+00:00"),
        entry(1, priority=1, requested="14-16", added_at="2026-12-26T10:00:00+00:00"),
        entry(2, priority=2, requested="10-12", added_at="2026-12-26T09:00:00+00:00"),
    ]
    ranked = rank_waiting_entries(entries, open_slots)
    assert [e["visit_id"] for e in ranked] == [1, 2, 3]


def test_slot_fit_breaks_ties_within_the_same_priority() -> None:
    open_slots = [slot(2, "12-14")]
    entries = [
        entry(1, priority=1, requested="10-12", added_at="2026-12-26T08:00:00+00:00"),
        entry(2, priority=1, requested="12-14", added_at="2026-12-26T09:00:00+00:00"),
    ]
    ranked = rank_waiting_entries(entries, open_slots)
    assert [e["visit_id"] for e in ranked] == [2, 1]


def test_time_added_breaks_remaining_ties() -> None:
    open_slots = [slot(2, "12-14")]
    entries = [
        entry(1, priority=2, requested="14-16", added_at="2026-12-26T10:00:00+00:00"),
        entry(2, priority=2, requested="16-18", added_at="2026-12-26T09:00:00+00:00"),
    ]
    ranked = rank_waiting_entries(entries, open_slots)
    assert [e["visit_id"] for e in ranked] == [2, 1]


def test_rank_ignores_entries_that_are_not_waiting() -> None:
    open_slots = [slot(2, "12-14")]
    entries = [
        entry(1, 1, "12-14", "2026-12-26T08:00:00+00:00", waiting_status="declined"),
        entry(2, 1, "12-14", "2026-12-26T08:00:00+00:00", visit_status="needs_human"),
        entry(3, 2, "12-14", "2026-12-26T09:00:00+00:00"),
    ]
    assert [e["visit_id"] for e in rank_waiting_entries(entries, open_slots)] == [3]


def test_waiting_offer_prefers_the_requested_slot_then_the_earliest() -> None:
    entries = [entry(1, 1, "14-16", "2026-12-26T10:00:00+00:00")]
    assert pick_slot_for_entry(entries[0], [slot(1, "14-16"), slot(2, "12-14")]) == slot(1, "14-16")
    assert pick_slot_for_entry(entries[0], [slot(2, "16-18"), slot(2, "12-14")]) == slot(2, "12-14")


def test_choose_waiting_offer_skips_do_not_call_customers() -> None:
    open_slots = [slot(2, "12-14")]
    entries = [
        entry(
            1, priority=1, requested="14-16", added_at="2026-12-26T08:00:00+00:00", do_not_call=True
        ),
        entry(2, priority=2, requested="10-12", added_at="2026-12-26T09:00:00+00:00"),
    ]
    offer = choose_waiting_offer(entries, open_slots)
    assert offer is not None
    assert offer.visit_id == 2
    assert offer.slot == slot(2, "12-14")


def test_choose_waiting_offer_returns_none_without_open_slots_or_entries() -> None:
    entries = [entry(1, 1, "14-16", "2026-12-26T10:00:00+00:00")]
    assert choose_waiting_offer(entries, []) is None
    assert choose_waiting_offer([], [slot(2, "12-14")]) is None


def test_reschedule_preference_is_only_auto_placed_when_firm_and_open() -> None:
    open_slots = [slot(2, "14-16"), slot(2, "12-14")]
    firm = {"requested_slot": "14-16", "slot_certainty": "firm"}
    assert find_open_slot_for_preference(firm, open_slots) == slot(2, "14-16")
    assert (
        find_open_slot_for_preference({**firm, "slot_certainty": "tentative"}, open_slots) is None
    )
    assert find_open_slot_for_preference({**firm, "requested_slot": "16-18"}, open_slots) is None
    assert (
        find_open_slot_for_preference(
            {"requested_slot": None, "slot_certainty": "firm"}, open_slots
        )
        is None
    )


def test_schedule_board_groups_slots_by_technician() -> None:
    capacity = [
        {
            "technician_id": 1,
            "technician_name": "Ravi Kumar",
            "slot_code": "10-12",
            "visit_id": 1,
            "schedule_status": "booked",
        },
        {
            "technician_id": 1,
            "technician_name": "Ravi Kumar",
            "slot_code": "12-14",
            "visit_id": None,
            "schedule_status": None,
        },
        {
            "technician_id": 2,
            "technician_name": "Suresh Patil",
            "slot_code": "10-12",
            "visit_id": 2,
            "schedule_status": "held",
        },
    ]
    rows = [
        {
            "technician_id": 1,
            "technician_name": "Ravi Kumar",
            "slot_code": "10-12",
            "visit_id": 1,
            "schedule_status": "booked",
            "reason": "customer pressed 1",
            "customer_name": "Asha Verma",
            "phone": "+91-1",
            "language": "en",
            "appliance": "washing_machine",
            "problem": "drum",
            "landmark": "SBI",
            "visit_status": "confirmed",
        },
        {
            "technician_id": 2,
            "technician_name": "Suresh Patil",
            "slot_code": "10-12",
            "visit_id": 2,
            "schedule_status": "held",
            "reason": "seed",
            "customer_name": "Ramesh Iyer",
            "phone": "+91-2",
            "language": "en",
            "appliance": "refrigerator",
            "problem": None,
            "landmark": None,
            "visit_status": "pending",
        },
    ]
    board = build_schedule_board("2026-12-28", capacity, rows)
    assert [t["technician_name"] for t in board["technicians"]] == ["Ravi Kumar", "Suresh Patil"]
    ravi = board["technicians"][0]
    assert [s["slot_code"] for s in ravi["slots"]] == ["10-12", "12-14"]
    assert ravi["slots"][0]["customer_name"] == "Asha Verma"
    assert ravi["slots"][1]["visit_id"] is None and ravi["slots"][1]["reason"] is None
    assert board["summary"] == {"capacity": 3, "booked": 1, "held": 1, "open": 1}
    assert board["rows"] == rows
