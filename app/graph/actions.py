"""Call actions shared by the Calling and Detail agents.

These are the state transitions both agents can trigger: confirming a
reservation, cancelling, starting/continuing a reschedule, accepting or
declining a waiting-list offer and finishing a confirmed call. Keeping them
here lets ``calling.py`` and ``detail.py`` stay one file per agent without
importing each other.
"""

from __future__ import annotations

from typing import Any

from app.domain.messages import slot_label, t
from app.domain.scheduler import alternative_open_slot, open_slot_for_code
from app.domain.schemas import ScheduleStatus, VisitStatus, WaitingStatus
from app.graph.common import Emitter, Runtime, say
from app.graph.state import (
    AWAITING_CONFIRM_SLOT,
    AWAITING_LANDMARK,
    AWAITING_PROBLEM,
    AWAITING_SLOT_OFFER,
    AWAITING_TIME_SLOT,
    end_call,
    slot_dict,
)


def _slot_code(call: dict[str, Any]) -> str:
    return (call.get("current_slot") or {}).get("slot_code", "")


def finish_confirmed(
    runtime: Runtime, emitter: Emitter, call: dict[str, Any], *, agent: str
) -> str:
    """Close a successful call with the confirmation message."""
    visit_id = call["visit_id"]
    lang = call["language"]
    slot_text = slot_label(_slot_code(call), lang)
    has_open = any(
        h.get("visit_id") == visit_id and h.get("status") == "open" for h in emitter.handoffs
    )
    key = "complete_with_handoff" if has_open else "complete"
    reply = say(call, t(key, lang, slot=slot_text))
    emitter.log(
        agent=agent,
        decision="call_completed",
        reason_code="VISIT_CONFIRMED",
        reason=(
            f"Call complete: visit confirmed for slot {_slot_code(call)} with problem and "
            "landmark saved"
            + ("; an open handoff stays with a human for a follow-up" if has_open else "")
        ),
        visit_id=visit_id,
    )
    end_call(call, "confirmed")
    return reply


def confirm_reservation(
    runtime: Runtime,
    emitter: Emitter,
    call: dict[str, Any],
    *,
    source: str,
    agent: str = "calling",
) -> str:
    """Book the visit's held reservation and move to the detail questions."""
    visit_id = call["visit_id"]
    slot = call.get("current_slot")
    if slot is None:
        slot = slot_dict(runtime.store.active_slot_for_visit(visit_id))
    runtime.store.confirm_visit(visit_id, f"customer confirmed by phone ({source})")
    call["confirmed_once"] = True
    call["current_slot"] = slot_dict(runtime.store.active_slot_for_visit(visit_id)) or slot
    emitter.log(
        agent=agent,
        decision="confirm_visit",
        reason_code="CONFIRMED",
        reason=f"Customer confirmed the visit ({source}); slot {slot['slot_code']} is booked",
        visit_id=visit_id,
    )
    lang = call["language"]
    reply = say(call, t("confirmed_pressed", lang, slot=slot_label(slot["slot_code"], lang)))
    move_to_details(call)
    return reply


def move_to_details(call: dict[str, Any]) -> None:
    """Pick the next unanswered detail question after a confirmation."""
    if not call.get("problem_known"):
        call["awaiting"] = AWAITING_PROBLEM
    elif not call.get("landmark_known"):
        call["awaiting"] = AWAITING_LANDMARK
    else:
        call["awaiting"] = AWAITING_CONFIRM_SLOT
    call["reask"] = False
    call["detail_retries"] = 0


def cancel_visit(
    runtime: Runtime,
    emitter: Emitter,
    call: dict[str, Any],
    *,
    source: str,
    agent: str = "calling",
) -> str:
    visit_id = call["visit_id"]
    runtime.store.release_visit(
        visit_id, f"customer cancelled by phone ({source})", VisitStatus.CANCELLED
    )
    if call["purpose"] == "offer":
        runtime.store.mark_waiting(visit_id, WaitingStatus.DECLINED)
    emitter.log(
        agent=agent,
        decision="cancel_visit",
        reason_code="CANCELLED",
        reason=f"Customer cancelled the visit ({source}); reservation released",
        visit_id=visit_id,
    )
    reply = say(call, t("cancelled", call["language"]))
    end_call(call, "cancelled")
    return reply


def continue_after_details(
    runtime: Runtime,
    emitter: Emitter,
    call: dict[str, Any],
    *,
    visit_date: str,
    agent: str,
) -> str | None:
    """Called once problem and landmark are both known.

    Returns a closing reply when the call ended, or ``None`` after setting
    ``call["awaiting"]`` to the next question.
    """
    if call.get("rescheduling"):
        if call.get("preferred_slot") and not call.get("slot_evaluated"):
            return evaluate_slot_preference(
                runtime,
                emitter,
                call,
                visit_date=visit_date,
                slot=call["preferred_slot"],
                certainty=call.get("slot_certainty") or "firm",
            )
        call["awaiting"] = AWAITING_TIME_SLOT
        call["reask"] = False
        call["detail_retries"] = 0
        return None
    if call["purpose"] == "confirm" and call.get("confirmed_once"):
        call["awaiting"] = AWAITING_CONFIRM_SLOT
        call["reask"] = False
        call["detail_retries"] = 0
        return None
    # Waiting-list offer accepted and details collected: the call is done.
    return finish_confirmed(runtime, emitter, call, agent=agent)


def begin_reschedule(
    runtime: Runtime,
    emitter: Emitter,
    call: dict[str, Any],
    *,
    source: str,
    visit_date: str,
    agent: str = "calling",
    preferred_slot: str | None = None,
    certainty: str | None = None,
) -> str:
    """Start (or continue) the reschedule flow, collecting missing details first."""
    visit_id = call["visit_id"]
    call["rescheduling"] = True
    call["offered_slot"] = None
    call["slot_evaluated"] = False
    call["preferred_slot"] = str(preferred_slot) if preferred_slot else None
    call["slot_certainty"] = (certainty or "firm") if preferred_slot else None
    call["detail_retries"] = 0
    emitter.log(
        agent=agent,
        decision="start_reschedule",
        reason_code="RESCHEDULE_STARTED",
        reason=f"Customer wants a new time ({source}); collecting details before offering a slot",
        visit_id=visit_id,
    )
    reply = say(call, t("reschedule_start", call["language"]))
    if not call.get("problem_known"):
        call["awaiting"] = AWAITING_PROBLEM
        call["reask"] = False
        return reply
    if not call.get("landmark_known"):
        call["awaiting"] = AWAITING_LANDMARK
        call["reask"] = False
        return reply
    if call.get("preferred_slot"):
        closing = evaluate_slot_preference(
            runtime,
            emitter,
            call,
            visit_date=visit_date,
            slot=call["preferred_slot"],
            certainty=call.get("slot_certainty") or "firm",
        )
        if closing is not None:
            return closing
        return reply
    call["awaiting"] = AWAITING_TIME_SLOT
    call["reask"] = False
    call["detail_retries"] = 0
    return reply


def evaluate_slot_preference(
    runtime: Runtime,
    emitter: Emitter,
    call: dict[str, Any],
    *,
    visit_date: str,
    slot: str,
    certainty: str,
) -> str | None:
    """Apply one preferred slot: same slot, open slot, alternative, or saved.

    Sets ``call["awaiting"]`` (and ``offered_slot``) for the next question and
    returns ``None``, or ends the call and returns the closing reply.
    """
    visit_id = call["visit_id"]
    slot = str(slot)
    call["preferred_slot"] = slot
    call["slot_certainty"] = certainty
    call["slot_evaluated"] = True
    call["detail_retries"] = 0
    open_slots = runtime.store.open_slots(visit_date)

    current = call.get("current_slot")
    active = runtime.store.active_slot_for_visit(visit_id)
    if current and current.get("slot_code") == slot and active is not None:
        # The customer asked for the slot they already hold: confirm it.
        call["offered_slot"] = None
        call["current_slot"] = slot_dict(active)
        call["awaiting"] = AWAITING_CONFIRM_SLOT
        call["reask"] = False
        emitter.log(
            agent="detail",
            decision="reschedule_same_slot",
            reason_code="RESCHEDULE_SAME_SLOT",
            reason=f"Customer preferred their current slot {slot}; asking them to confirm it",
            visit_id=visit_id,
        )
        return None

    open_row = open_slot_for_code(open_slots, slot)
    if open_row is not None:
        call["offered_slot"] = {
            "technician_id": int(open_row["technician_id"]),
            "technician_name": open_row.get("technician_name"),
            "slot_code": slot,
            "is_alternative": False,
            "wanted_slot": slot,
            "tentative": certainty == "tentative",
        }
        call["awaiting"] = AWAITING_SLOT_OFFER
        call["reask"] = False
        emitter.log(
            agent="detail",
            decision="offer_slot",
            reason_code="SLOT_OFFERED",
            reason=(
                f"Preferred slot {slot} ({certainty}) is open with "
                f"{open_row.get('technician_name')}; offering it for a clear yes"
            ),
            visit_id=visit_id,
        )
        return None

    alternative = alternative_open_slot(open_slots, exclude_slot=slot)
    if alternative is not None:
        call["offered_slot"] = {
            "technician_id": int(alternative["technician_id"]),
            "technician_name": alternative.get("technician_name"),
            "slot_code": alternative["slot_code"],
            "is_alternative": True,
            "wanted_slot": slot,
            "tentative": certainty == "tentative",
        }
        call["awaiting"] = AWAITING_SLOT_OFFER
        call["reask"] = False
        emitter.log(
            agent="detail",
            decision="offer_alternative_slot",
            reason_code="SLOT_FULL_ALTERNATIVE_OFFERED",
            reason=(
                f"Preferred slot {slot} ({certainty}) is full; offering the open slot "
                f"{alternative['slot_code']} with {alternative.get('technician_name')} instead"
            ),
            visit_id=visit_id,
        )
        return None

    # Preferred slot is full and nothing is open: save the preference for Decision.
    reason = (
        f"customer preferred {slot} ({certainty}); preferred slot and all alternatives are full"
    )
    runtime.store.save_reschedule_preference(visit_id, slot, certainty, reason)
    emitter.log(
        agent="detail",
        decision="save_reschedule_preference",
        reason_code="RESCHEDULE_PREFERENCE_SAVED",
        reason=(
            f"Preferred slot {slot} ({certainty}) unavailable and no open slot to offer; "
            "preference saved for the Decision agent, old reservation released"
        ),
        visit_id=visit_id,
    )
    lang = call["language"]
    reply = say(call, t("preference_saved_slot", lang, slot=slot_label(slot, lang)))
    end_call(call, "preference_saved")
    return reply


def accept_offer(
    runtime: Runtime,
    emitter: Emitter,
    call: dict[str, Any],
    *,
    source: str,
    visit_date: str,
) -> str:
    visit_id = call["visit_id"]
    slot = call["current_slot"]
    runtime.store.mark_waiting(visit_id, WaitingStatus.PLACED)
    runtime.store.book_slot(
        visit_id,
        visit_date,
        int(slot["technician_id"]),
        slot["slot_code"],
        f"waiting-list customer accepted the offer by phone ({source})",
        schedule_status=ScheduleStatus.BOOKED,
        visit_status=VisitStatus.CONFIRMED,
        release_existing=True,
    )
    call["confirmed_once"] = True
    call["rescheduling"] = False
    lang = call["language"]
    slot_text = slot_label(slot["slot_code"], lang)
    emitter.log(
        agent="calling",
        decision="accept_offer",
        reason_code="OFFER_ACCEPTED",
        reason=(
            f"Waiting-list customer accepted offered slot {slot['slot_code']} ({source}); "
            "marked placed and booked"
        ),
        visit_id=visit_id,
    )
    reply = say(call, t("booked_offer", lang, slot=slot_text))
    call["detail_retries"] = 0
    call["reask"] = False
    if not call.get("problem_known"):
        call["awaiting"] = AWAITING_PROBLEM
    elif not call.get("landmark_known"):
        call["awaiting"] = AWAITING_LANDMARK
    else:
        return finish_confirmed(runtime, emitter, call, agent="calling")
    return reply


def decline_offer(runtime: Runtime, emitter: Emitter, call: dict[str, Any], *, source: str) -> str:
    visit_id = call["visit_id"]
    runtime.store.mark_waiting(visit_id, WaitingStatus.DECLINED)
    runtime.store.release_visit(
        visit_id, f"waiting-list offer declined ({source})", VisitStatus.DECLINED
    )
    emitter.log(
        agent="calling",
        decision="decline_offer",
        reason_code="OFFER_DECLINED",
        reason=(
            f"Waiting-list customer declined the offered slot ({source}); "
            "entry declined and slot released"
        ),
        visit_id=visit_id,
    )
    reply = say(call, t("declined_offer", call["language"]))
    end_call(call, "declined")
    return reply


def offer_wants_different_time(
    runtime: Runtime, emitter: Emitter, call: dict[str, Any], *, source: str
) -> str:
    visit_id = call["visit_id"]
    slot_code = _slot_code(call) or "offered slot"
    runtime.store.mark_waiting(visit_id, WaitingStatus.CLOSED)
    runtime.store.hold_visit(
        visit_id,
        VisitStatus.NEEDS_HUMAN,
        "waiting-list customer wants a different time than offered; slot held for a human",
    )
    emitter.handoff(
        visit_id=visit_id,
        agent="calling",
        reason_code="OFFER_DIFFERENT_TIME",
        reason=(
            f"Waiting-list customer wants a different time than offered slot {slot_code} "
            f"({source}); slot held for a human"
        ),
        priority="normal",
        call=call,
    )
    emitter.log(
        agent="calling",
        decision="handoff_offer_different_time",
        reason_code="OFFER_DIFFERENT_TIME",
        reason=(
            "Customer needs a different time than offered; waiting entry closed, "
            "slot held, handed to a human"
        ),
        sent_to_human=True,
        visit_id=visit_id,
    )
    reply = say(call, t("declined_different_time", call["language"]))
    end_call(call, "offer_different_time")
    return reply


def book_offered_slot(
    runtime: Runtime,
    emitter: Emitter,
    call: dict[str, Any],
    *,
    visit_date: str,
    agent: str = "detail",
) -> str:
    """Clear yes to a slot offer: atomically move the booking to the offered slot."""
    visit_id = call["visit_id"]
    offered = call["offered_slot"]
    lang = call["language"]
    runtime.store.book_slot(
        visit_id,
        visit_date,
        int(offered["technician_id"]),
        offered["slot_code"],
        f"customer accepted slot {offered['slot_code']} on the call"
        + (" (alternative to full preferred slot)" if offered.get("is_alternative") else ""),
        schedule_status=ScheduleStatus.BOOKED,
        visit_status=VisitStatus.CONFIRMED,
        release_existing=True,
    )
    call["current_slot"] = slot_dict(offered)
    call["confirmed_once"] = True
    call["rescheduling"] = False
    call["offered_slot"] = None
    emitter.log(
        agent=agent,
        decision="book_offered_slot",
        reason_code="SLOT_BOOKED",
        reason=(
            f"Customer clearly accepted offered slot {offered['slot_code']} with "
            f"technician {offered['technician_id']}; previous reservation released, "
            "new slot booked atomically"
        ),
        visit_id=visit_id,
    )
    call["detail_retries"] = 0
    call["reask"] = False
    if not call.get("problem_known"):
        call["awaiting"] = AWAITING_PROBLEM
        return say(call, t("booked_reschedule", lang, slot=slot_label(offered["slot_code"], lang)))
    if not call.get("landmark_known"):
        call["awaiting"] = AWAITING_LANDMARK
        return say(call, t("booked_reschedule", lang, slot=slot_label(offered["slot_code"], lang)))
    return finish_confirmed(runtime, emitter, call, agent=agent)


def hold_for_human_on_slot_offer(
    runtime: Runtime,
    emitter: Emitter,
    call: dict[str, Any],
    *,
    source: str,
    agent: str = "detail",
) -> str:
    """Anything other than a clear yes to a slot offer goes to a human, slot held."""
    visit_id = call["visit_id"]
    offered = call.get("offered_slot") or {}
    slot_code = offered.get("slot_code", "offered slot")
    runtime.store.hold_visit(
        visit_id,
        VisitStatus.NEEDS_HUMAN,
        f"slot offer {slot_code} not clearly accepted; slot held for a human",
    )
    if call["purpose"] == "offer":
        runtime.store.mark_waiting(visit_id, WaitingStatus.CLOSED)
    emitter.handoff(
        visit_id=visit_id,
        agent=agent,
        reason_code="SLOT_OFFER_NOT_CONFIRMED",
        reason=(
            f"Customer did not clearly accept offered slot {slot_code} ({source}); "
            "visit held for a human to confirm"
        ),
        priority="normal",
        call=call,
    )
    emitter.log(
        agent=agent,
        decision="handoff_slot_offer",
        reason_code="SLOT_OFFER_NOT_CONFIRMED",
        reason=(
            f"Slot offer {slot_code} not clearly accepted ({source}); "
            "visit held and handed to a human"
        ),
        sent_to_human=True,
        visit_id=visit_id,
    )
    reply = say(call, t("hold_unclear", call["language"]))
    end_call(call, "slot_offer_unclear")
    return reply
