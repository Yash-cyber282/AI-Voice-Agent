"""Pure scheduling logic for the Decision agent and the schedule board.

Nothing here touches a database, a model or the network. The functions take
plain dicts loaded by ``app.db`` and return decisions, which makes the
ordering rules easy to unit test.

Scheduling order (section 6 of the plan):
1. keep confirmed visits (already booked by the call agents)
2. reserve held ones (rows stay 'held'; they already occupy capacity)
3. release cancellations (rows already 'released' during the calls)
4. place reschedules (firm preferences into a matching open slot)
5. offer open slots to the waiting list by priority, slot fit and time added
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from app.domain.rules import slot_order
from app.domain.schemas import SLOT_CODES

# ---------------------------------------------------------------------------
# Wall-clock slot helpers
# ---------------------------------------------------------------------------


def open_slot_for_code(
    open_slots: list[dict[str, Any]], slot_code: str | None
) -> dict[str, Any] | None:
    """First open (technician, slot) row with the requested slot code, or None."""
    if not slot_code:
        return None
    for slot in open_slots:
        if slot["slot_code"] == slot_code:
            return slot
    return None


def earliest_open_slot(open_slots: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The open row with the earliest slot, then lowest technician id."""
    if not open_slots:
        return None
    return sorted(open_slots, key=lambda s: (slot_order(s["slot_code"]), s["technician_id"]))[0]


def alternative_open_slot(
    open_slots: list[dict[str, Any]], exclude_slot: str | None = None
) -> dict[str, Any] | None:
    """Earliest open slot that is not ``exclude_slot``."""
    candidates = [s for s in open_slots if s["slot_code"] != exclude_slot]
    return earliest_open_slot(candidates)


# ---------------------------------------------------------------------------
# Waiting list
# ---------------------------------------------------------------------------


def _entry_fits(entry: dict[str, Any], open_slots: list[dict[str, Any]]) -> bool:
    wanted = entry.get("requested_slot")
    return bool(wanted) and any(slot["slot_code"] == wanted for slot in open_slots)


def rank_waiting_entries(
    entries: list[dict[str, Any]], open_slots: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Waiting entries in offer order: priority, then slot fit, then time added.

    * ``priority``: lower number first (1 is the highest priority).
    * ``slot fit``: entries whose requested slot is open now come first.
    * ``time added``: earlier ``added_at`` first; visit id breaks exact ties.
    """
    eligible = [
        e
        for e in entries
        if e.get("waiting_status") == "waiting" and e.get("visit_status") == "waiting"
    ]
    return sorted(
        eligible,
        key=lambda e: (
            int(e["priority"]),
            0 if _entry_fits(e, open_slots) else 1,
            str(e.get("added_at") or ""),
            int(e["visit_id"]),
        ),
    )


def pick_slot_for_entry(
    entry: dict[str, Any], open_slots: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """The slot offered to a waiting entry: its requested slot if open, else the earliest."""
    return open_slot_for_code(open_slots, entry.get("requested_slot")) or earliest_open_slot(
        open_slots
    )


@dataclass(frozen=True)
class WaitingOffer:
    entry: dict[str, Any]
    slot: dict[str, Any]

    @property
    def visit_id(self) -> int:
        return int(self.entry["visit_id"])


def choose_waiting_offer(
    entries: list[dict[str, Any]], open_slots: list[dict[str, Any]]
) -> WaitingOffer | None:
    """Pick the single best (waiting entry, open slot) offer, if any exists."""
    if not open_slots:
        return None
    for entry in rank_waiting_entries(entries, open_slots):
        if entry.get("do_not_call"):
            continue  # never offered to a do-not-call customer
        slot = pick_slot_for_entry(entry, open_slots)
        if slot is not None:
            return WaitingOffer(entry=entry, slot=slot)
    return None


# ---------------------------------------------------------------------------
# Reschedule placement (Decision agent)
# ---------------------------------------------------------------------------


def find_open_slot_for_preference(
    visit: dict[str, Any], open_slots: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """Return the open slot that satisfies a visit's saved reschedule preference.

    Only a firm, specific slot preference can be placed automatically. A
    tentative preference ("after lunch, maybe") needs a human to confirm it,
    and a visit without a slot preference needs a callback for another date.
    """
    if visit.get("slot_certainty") != "firm" or not visit.get("requested_slot"):
        return None
    return open_slot_for_code(open_slots, visit["requested_slot"])


# ---------------------------------------------------------------------------
# Schedule board (grouping for GET /api/schedule)
# ---------------------------------------------------------------------------


def build_schedule_board(
    visit_date: date | str,
    capacity_rows: list[dict[str, Any]],
    schedule_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """Group capacity slots and active bookings by technician for the UI.

    ``capacity_rows`` comes from technician_capacity.sql (every capacity slot
    with its active visit id, if any); ``schedule_rows`` is the required
    schedule query (joined details, ordered by technician and slot).
    """
    details_by_visit = {int(row["visit_id"]): row for row in schedule_rows}
    technicians: dict[int, dict[str, Any]] = {}
    for cap in capacity_rows:
        tech = technicians.setdefault(
            int(cap["technician_id"]),
            {
                "technician_id": int(cap["technician_id"]),
                "technician_name": cap["technician_name"],
                "slots": [],
            },
        )
        visit_id = cap.get("visit_id")
        detail = details_by_visit.get(int(visit_id)) if visit_id is not None else None
        tech["slots"].append(
            {
                "slot_code": cap["slot_code"],
                "visit_id": int(visit_id) if visit_id is not None else None,
                "schedule_status": cap.get("schedule_status"),
                "reason": detail["reason"] if detail else None,
                "customer_name": detail["customer_name"] if detail else None,
                "phone": detail["phone"] if detail else None,
                "language": detail["language"] if detail else None,
                "appliance": detail["appliance"] if detail else None,
                "problem": detail["problem"] if detail else None,
                "landmark": detail["landmark"] if detail else None,
                "visit_status": detail["visit_status"] if detail else None,
            }
        )
    ordered = []
    for tech in sorted(technicians.values(), key=lambda x: x["technician_id"]):
        tech["slots"].sort(key=lambda s: slot_order(s["slot_code"]))
        ordered.append(tech)

    active = [r for r in schedule_rows if r["schedule_status"] != "released"]
    summary = {
        "capacity": len(capacity_rows),
        "booked": sum(1 for r in active if r["schedule_status"] == "booked"),
        "held": sum(1 for r in active if r["schedule_status"] == "held"),
        "open": sum(1 for c in capacity_rows if c.get("visit_id") is None),
    }
    return {
        "date": visit_date.isoformat() if isinstance(visit_date, date) else str(visit_date),
        "technicians": ordered,
        "rows": schedule_rows,
        "summary": summary,
    }


def slot_codes() -> tuple[str, ...]:
    return SLOT_CODES
