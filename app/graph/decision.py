"""Decision agent: place reschedules, fill freed slots from the waiting list.

Plain Python applies the scheduling rules from :mod:`app.domain.scheduler`:
1. waiting-list do-not-call entries are closed with a handoff (never called);
2. firm reschedule preferences are placed with an atomic database booking when
   their slot is open; tentative, missing or still-full preferences go to a
   human with a one-line reason;
3. open slots are offered to the best waiting-list entry (priority, slot fit,
   time added); the slot is held and an offer call is queued;
4. when nothing is left to place or offer, the day is marked complete and the
   graph moves to human review (if cases are open) or straight to commit.
"""

from __future__ import annotations

from typing import Any

from app.db.postgres import SlotTakenError
from app.domain.scheduler import (
    choose_waiting_offer,
    find_open_slot_for_preference,
)
from app.domain.schemas import ScheduleStatus, VisitStatus, WaitingStatus
from app.graph.common import Emitter, Runtime
from app.graph.state import AgentState

_MAX_LOOP = 200


def _close_do_not_call_waiting(runtime: Runtime, emitter: Emitter, visit_date: str) -> None:
    """Never offer a slot to a do-not-call waiting-list customer."""
    for _ in range(_MAX_LOOP):
        entries = runtime.store.waiting_entries(visit_date)
        entry = next(
            (
                e
                for e in entries
                if e.get("waiting_status") == "waiting"
                and e.get("visit_status") == "waiting"
                and e.get("do_not_call")
            ),
            None,
        )
        if entry is None:
            return
        visit_id = int(entry["visit_id"])
        runtime.store.mark_waiting(visit_id, WaitingStatus.CLOSED)
        runtime.store.hold_visit(
            visit_id,
            VisitStatus.DO_NOT_CALL,
            "skipped offer: customer is on the do-not-call list",
        )
        emitter.handoff(
            visit_id=visit_id,
            agent="decision",
            reason_code="DO_NOT_CALL_SKIPPED",
            reason=(
                f"Waiting-list customer {entry['customer_name']} is on do-not-call; "
                "offer skipped without calling and no slot reserved"
            ),
            customer_name=entry.get("customer_name"),
        )
        emitter.log(
            agent="decision",
            decision="skip_do_not_call",
            reason_code="DO_NOT_CALL_SKIPPED",
            reason=(
                "Do-not-call checked before offering a freed slot; entry closed, "
                "no call made, handed to a human"
            ),
            sent_to_human=True,
            visit_id=visit_id,
        )


def _place_reschedules(runtime: Runtime, emitter: Emitter, visit_date: str) -> None:
    """Place every firm reschedule preference whose slot is open, else hand off."""
    for _ in range(_MAX_LOOP):
        visits = runtime.store.load_day_visits(visit_date)
        visit = next((v for v in visits if v["status"] == "reschedule_pending"), None)
        if visit is None:
            return
        visit_id = int(visit["id"])
        requested = visit.get("requested_slot")
        certainty = visit.get("slot_certainty")
        open_slots = runtime.store.open_slots(visit_date)
        slot = find_open_slot_for_preference(visit, open_slots)
        attempted = slot is not None
        if slot is not None:
            try:
                runtime.store.book_slot(
                    visit_id,
                    visit_date,
                    int(slot["technician_id"]),
                    slot["slot_code"],
                    f"firm reschedule preference {requested} placed by Decision agent",
                    schedule_status=ScheduleStatus.BOOKED,
                    visit_status=VisitStatus.CONFIRMED,
                    release_existing=True,
                )
            except SlotTakenError:
                slot = None
            else:
                emitter.log(
                    agent="decision",
                    decision="place_reschedule",
                    reason_code="RESCHEDULE_PLACED",
                    reason=(
                        f"Firm preference {requested} for {visit['customer_name']} placed "
                        f"with {slot.get('technician_name')} (technician "
                        f"{slot['technician_id']}); slot booked"
                    ),
                    sent_to_human=False,
                    visit_id=visit_id,
                )
                continue

        if attempted:
            reason = (
                f"Reschedule slot {requested} for {visit['customer_name']} was taken "
                "concurrently; human must arrange another slot or date"
            )
        elif not requested:
            reason = (
                f"{visit['customer_name']} needs a different time or date; no specific "
                "slot was captured, human must call back"
            )
        elif certainty != "firm":
            reason = (
                f"{visit['customer_name']} gave a tentative preference for {requested}; "
                "human must confirm a slot before booking"
            )
        else:
            reason = (
                f"Firm preference {requested} for {visit['customer_name']} is still full; "
                "human must offer another slot or date"
            )
        runtime.store.set_visit_status(visit_id, VisitStatus.NEEDS_HUMAN)
        emitter.handoff(
            visit_id=visit_id,
            agent="decision",
            reason_code="RESCHEDULE_NEEDS_HUMAN",
            reason=reason,
            priority="normal",
            customer_name=visit.get("customer_name"),
        )
        emitter.log(
            agent="decision",
            decision="handoff_reschedule",
            reason_code="RESCHEDULE_NEEDS_HUMAN",
            reason=f"{reason}; handed to a human",
            sent_to_human=True,
            visit_id=visit_id,
        )


def _prepare_waiting_offer(
    runtime: Runtime,
    emitter: Emitter,
    state: AgentState,
    visit_date: str,
) -> dict[str, Any] | None:
    entries = runtime.store.waiting_entries(visit_date)
    open_slots = runtime.store.open_slots(visit_date)
    offer = choose_waiting_offer(entries, open_slots)
    if offer is None:
        return None
    entry = offer.entry
    slot = offer.slot
    visit_id = int(entry["visit_id"])
    priority = int(entry["priority"])
    runtime.store.mark_waiting(visit_id, WaitingStatus.OFFERED)
    runtime.store.book_slot(
        visit_id,
        visit_date,
        int(slot["technician_id"]),
        slot["slot_code"],
        f"held for waiting-list offer call (priority {priority})",
        schedule_status=ScheduleStatus.HELD,
        visit_status=VisitStatus.WAITING,
        release_existing=True,
    )
    pending_offer = {
        "visit_id": visit_id,
        "customer_id": int(entry["customer_id"]),
        "customer_name": entry["customer_name"],
        "phone": entry.get("phone") or "",
        "language": entry.get("language") or "en",
        "appliance": entry.get("appliance") or "appliance",
        "slot": {
            "technician_id": int(slot["technician_id"]),
            "technician_name": slot.get("technician_name"),
            "slot_code": slot["slot_code"],
        },
        "waiting_priority": priority,
        "requested_slot": entry.get("requested_slot"),
    }
    emitter.log(
        agent="decision",
        decision="offer_waiting_list",
        reason_code="WAITING_LIST_OFFERED",
        reason=(
            f"Open slot {slot['slot_code']} with {slot.get('technician_name')} offered to "
            f"waiting-list customer {entry['customer_name']} (priority {priority}); "
            "slot held and offer call queued"
        ),
        sent_to_human=False,
        visit_id=visit_id,
    )
    return pending_offer


def decision_node(state: AgentState, runtime: Runtime) -> dict[str, Any]:
    """One Decision pass: reschedules, then at most one waiting-list offer."""
    visit_date = state["visit_date"]
    emitter = Emitter(runtime, state)

    _close_do_not_call_waiting(runtime, emitter, visit_date)
    _place_reschedules(runtime, emitter, visit_date)
    pending_offer = _prepare_waiting_offer(runtime, emitter, state, visit_date)

    if pending_offer is not None:
        queue = [int(v) for v in state.get("queue", [])] + [int(pending_offer["visit_id"])]
        return {
            "pending_offer": pending_offer,
            "queue": queue,
            "decision_complete": False,
            "phase": "decision",
            **emitter.updates(),
        }

    emitter.log(
        agent="decision",
        decision="day_planned",
        reason_code="DAY_PLANNED",
        reason=(
            "No reschedule or waiting-list pair left to place; "
            "schedule ready for human review or commit"
        ),
        sent_to_human=False,
    )
    return {
        "pending_offer": None,
        "decision_complete": True,
        "phase": "decision",
        **emitter.updates(),
    }
