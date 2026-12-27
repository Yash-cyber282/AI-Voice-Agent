"""Graph state and pure state helpers.

The state holds the date, the visit queue, the current call, results, handoffs
and the decision log — the same five things the plan lists in section 6. All
values are plain JSON-like dicts/lists so the Postgres checkpointer can store
them and the API can shape them into responses.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, TypedDict


class AgentState(TypedDict, total=False):
    """State shared by the parent graph and the call subgraph."""

    run_id: str
    visit_date: str
    #: Scheduled visits of the day (dicts from day_visits.sql), in visit id order.
    day_visits: list[dict[str, Any]]
    #: Visit ids still to call (confirm calls, then waiting-list offer calls).
    queue: list[int]
    queue_total: int
    #: Current (or most recent) call context; see ``new_call_context``.
    call: dict[str, Any] | None
    #: Waiting-list offer prepared by the Decision agent for the queued call.
    pending_offer: dict[str, Any] | None
    #: Calling-round outcome per visit id (string key), e.g. {"1": "confirmed"}.
    results: dict[str, str]
    #: Waiting-list offer call outcomes per visit id.
    offer_results: dict[str, str]
    handoffs: list[dict[str, Any]]
    log: list[dict[str, Any]]
    #: Handoffs created by the most recent graph step (for the urgent alert banner).
    alerts: list[dict[str, Any]]
    #: The agent's last reply to the customer (RunView.reply).
    reply: str | None
    #: True once the Decision agent has nothing left to place or offer.
    decision_complete: bool
    #: True once the dispatcher review has been submitted.
    review_done: bool
    #: Actions submitted at the review pause (normalised dicts).
    review_actions: list[dict[str, Any]]
    #: Conflicts from the last rejected review submission (empty when none).
    review_conflict: list[dict[str, Any]]
    #: How many review submissions were attempted (drives the review turn id).
    review_attempt: int
    #: Committed schedule board (same shape as GET /api/schedule).
    schedule: dict[str, Any] | None
    #: Coarse phase for debugging/visibility: calling, decision, review, done.
    phase: str


# Step names used in ``call["awaiting"]`` and in prompts.
AWAITING_MENU = "menu"
AWAITING_OFFER_MENU = "offer_menu"
AWAITING_PROBLEM = "problem"
AWAITING_LANDMARK = "landmark"
AWAITING_CONFIRM_SLOT = "confirm_slot"
AWAITING_TIME_SLOT = "time_slot"
AWAITING_SLOT_OFFER = "slot_offer"
AWAITING_CONTRADICTION = "contradiction"
AWAITING_CLOSED = "closed"

CHOICE_STEPS = (
    AWAITING_MENU,
    AWAITING_OFFER_MENU,
    AWAITING_CONFIRM_SLOT,
    AWAITING_SLOT_OFFER,
    AWAITING_CONTRADICTION,
)
DETAIL_STEPS = (
    AWAITING_PROBLEM,
    AWAITING_LANDMARK,
    AWAITING_CONFIRM_SLOT,
    AWAITING_TIME_SLOT,
    AWAITING_SLOT_OFFER,
    AWAITING_CONTRADICTION,
)

CALL_ACTIVE = "active"
CALL_ENDED = "ended"


def utcnow_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# Call context
# ---------------------------------------------------------------------------


def new_call_context(
    *,
    run_id: str,
    visit_id: int,
    customer_id: int,
    customer_name: str,
    phone: str,
    language: str,
    appliance: str,
    purpose: str,
    attempt: int = 1,
    current_slot: dict[str, Any] | None = None,
    problem: str | None = None,
    landmark: str | None = None,
    requested_slot: str | None = None,
) -> dict[str, Any]:
    """A fresh call context. ``purpose`` is ``"confirm"`` or ``"offer"``."""
    return {
        "visit_id": visit_id,
        "call_id": f"{run_id}:call:{visit_id}",
        "customer_id": customer_id,
        "customer_name": customer_name,
        "phone": phone,
        "language": language or "en",
        "appliance": appliance,
        "purpose": purpose,
        "attempt": attempt,
        "call_status": CALL_ACTIVE,
        "outcome": None,
        "awaiting": AWAITING_MENU if purpose == "confirm" else AWAITING_OFFER_MENU,
        "greeted": False,
        "current_slot": dict(current_slot) if current_slot else None,
        "offered_slot": None,
        "confirmed_once": False,
        "rescheduling": False,
        # Details already on file count as known; only missing ones are asked.
        "problem": problem,
        "landmark": landmark,
        "problem_known": bool(problem),
        "landmark_known": bool(landmark),
        "requested_slot": requested_slot,
        "preferred_slot": None,
        "slot_certainty": None,
        "invalid_keys": 0,
        "detail_retries": 0,
        "response_count": 0,
        "pending_faq": None,
        "reask": False,
        "suspended_awaiting": None,
        "turns": [],
        "started_at": utcnow_iso(),
        "ended_at": None,
    }


def append_turn(
    call: dict[str, Any],
    role: str,
    text: str,
    *,
    input_type: str | None = None,
    key: str | None = None,
) -> None:
    call["turns"].append(
        {
            "role": role,
            "text": text,
            "input_type": input_type,
            "key": key,
            "at": utcnow_iso(),
        }
    )


def end_call(call: dict[str, Any], outcome: str) -> None:
    call["call_status"] = CALL_ENDED
    call["outcome"] = outcome
    call["awaiting"] = AWAITING_CLOSED
    call["greeted"] = True
    call["reask"] = False
    call["pending_faq"] = None
    call["ended_at"] = utcnow_iso()


def slot_dict(slot: dict[str, Any] | None) -> dict[str, Any] | None:
    """Keep only the booking-relevant fields of a slot row."""
    if not slot:
        return None
    return {
        "technician_id": int(slot["technician_id"]),
        "slot_code": slot["slot_code"],
    }


# ---------------------------------------------------------------------------
# Handoff / log helpers
# ---------------------------------------------------------------------------


def open_handoffs(handoffs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [h for h in handoffs if h.get("status") == "open"]


def handoffs_urgent_first(handoffs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Open handoffs, urgent first, then oldest first (the human queue order)."""

    def sort_key(h: dict[str, Any]) -> tuple[int, str, str]:
        return (
            0 if h.get("priority") == "urgent" else 1,
            str(h.get("created_at") or ""),
            str(h.get("id") or ""),
        )

    return sorted((h for h in handoffs if h.get("status") == "open"), key=sort_key)


def should_review(state: AgentState) -> bool:
    return bool(open_handoffs(state.get("handoffs", []))) and not state.get("review_done", False)
