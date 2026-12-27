"""End-of-day review pause and schedule commit."""

from __future__ import annotations

from typing import Any

from langgraph.types import interrupt

from app.db.postgres import ReviewConflictError
from app.domain.messages import t
from app.domain.scheduler import build_schedule_board
from app.graph.common import Emitter, Runtime
from app.graph.state import (
    AgentState,
    handoffs_urgent_first,
    utcnow_iso,
)


def _normalize_actions(resume_value: Any) -> list[dict[str, Any]]:
    if isinstance(resume_value, dict):
        raw = resume_value.get("actions") or []
    elif isinstance(resume_value, list):
        raw = resume_value
    else:
        raw = []
    actions: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict) or "visit_id" not in item or "action" not in item:
            continue
        action: dict[str, Any] = {
            "visit_id": int(item["visit_id"]),
            "action": str(item["action"]).lower(),
        }
        for key in ("technician_id", "slot", "note"):
            value = item.get(key)
            if value is not None and value != "":
                action[key] = int(value) if key == "technician_id" else str(value)
        actions.append(action)
    return actions


def review_node(state: AgentState, runtime: Runtime) -> dict[str, Any]:
    """Pause once for the dispatcher; applying actions is atomic in Postgres.

    If the submitted actions conflict (for example a slot was taken), nothing
    is applied: the conflicts are recorded in the state, logged, and the node
    pauses again with a fresh review payload so the caller can retry.
    """
    run_id = state["run_id"]
    attempt = int(state.get("review_attempt", 0)) + 1
    open_handoffs = handoffs_urgent_first(state.get("handoffs", []))
    previous_conflict = list(state.get("review_conflict") or [])
    payload: dict[str, Any] = {
        "kind": "review",
        "turn_id": f"{run_id}:review:{attempt}",
        "text": t("review_summary", "en"),
        "step": "review",
        "handoffs": open_handoffs,
        "options": [],
    }
    if previous_conflict:
        payload["error"] = {"code": "REVIEW_CONFLICT", "details": previous_conflict}
    # Pure computation before interrupt(); re-executed identically on resume.
    resume_value = interrupt(payload)

    actions = _normalize_actions(resume_value)
    emitter = Emitter(runtime, state)
    try:
        runtime.store.apply_review_actions(actions)
    except ReviewConflictError as exc:
        conflicts = list(exc.conflicts)
        for conflict in conflicts:
            code = str(conflict.get("code") or "REVIEW_CONFLICT")
            message = str(conflict.get("message") or "Review action rejected")
            visit_id = conflict.get("visit_id")
            emitter.log(
                agent="review",
                decision="review_conflict",
                reason_code=code,
                reason=(
                    f"Review action for visit {visit_id} rejected ({message}); "
                    "no action from that submission was applied"
                ),
                sent_to_human=False,
                visit_id=int(visit_id) if visit_id is not None else None,
            )
        return {
            "review_conflict": conflicts,
            "review_attempt": attempt,
            "review_done": False,
            "review_actions": [],
            "phase": "review",
            **emitter.updates(),
        }

    action_by_visit = {int(a["visit_id"]): a for a in actions}
    resolved_at = utcnow_iso()
    for handoff in emitter.handoffs:
        if handoff.get("status") != "open":
            continue
        action = action_by_visit.get(int(handoff["visit_id"])) if handoff.get("visit_id") else None
        handoff["status"] = "resolved"
        handoff["resolved_at"] = resolved_at
        handoff["resolution"] = action["action"] if action else "reviewed"
        if action and action.get("note"):
            handoff["resolution_note"] = action["note"]
        elif handoff.get("resolution_note") is None:
            handoff["resolution_note"] = "Reviewed by the dispatcher at the end-of-day pause"
    emitter.alerts = []
    for action in actions:
        kind = action["action"]
        note = action.get("note")
        extra = ""
        if kind == "assign":
            extra = f" to technician {action.get('technician_id')} in slot {action.get('slot')}"
        reason = f"Dispatcher chose {kind} for visit {action['visit_id']}{extra}"
        if note:
            reason += f" ({note})"
        emitter.log(
            agent="review",
            decision=f"review_{kind}",
            reason_code="REVIEW_ACTION",
            reason=reason,
            sent_to_human=False,
            visit_id=action["visit_id"],
        )
    emitter.log(
        agent="review",
        decision="review_submitted",
        reason_code="REVIEW_SUBMITTED",
        reason=(
            f"Dispatcher reviewed {len(open_handoffs)} open case(s) with "
            f"{len(actions)} action(s); queue cleared and schedule changes applied"
        ),
        sent_to_human=False,
    )
    return {
        "review_done": True,
        "review_actions": actions,
        "review_conflict": [],
        "review_attempt": attempt,
        "reply": None,
        "phase": "review",
        **emitter.updates(),
    }


def commit_node(state: AgentState, runtime: Runtime) -> dict[str, Any]:
    """Record the committed day's schedule (already persisted row by row)."""
    visit_date = state["visit_date"]
    emitter = Emitter(runtime, state)
    board = build_schedule_board(
        visit_date,
        runtime.store.technician_capacity(visit_date),
        runtime.store.schedule_rows(visit_date),
    )
    summary = board["summary"]
    open_count = sum(1 for h in emitter.handoffs if h.get("status") == "open")
    reply = (
        f"Day committed: {summary['booked']} booked, {summary['held']} held, "
        f"{summary['open']} open of {summary['capacity']} slots; "
        f"{open_count} open handoff(s) left."
    )
    emitter.log(
        agent="decision",
        decision="commit_schedule",
        reason_code="SCHEDULE_COMMITTED",
        reason=reply,
        sent_to_human=False,
    )
    return {
        "phase": "done",
        "decision_complete": True,
        "schedule": board,
        "reply": reply,
        **emitter.updates(),
    }
