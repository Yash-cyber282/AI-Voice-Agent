"""Shared runtime helpers for the graph nodes.

Everything here is plain Python: recording responses, creating handoffs and
decision-log entries, the safety/opt-out paths that run before any model call,
and the no-answer rule. Nodes call these helpers after ``interrupt()`` resumes
so side effects happen exactly once per customer input (and all DB writes are
repeat-safe if a node is re-executed after a crash).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.db.mongo import MongoStore
from app.db.postgres import PostgresStore
from app.domain.messages import t
from app.domain.rules import Guards
from app.domain.schemas import (
    MAX_CALL_ATTEMPTS,
    Handoff,
    LogEntry,
    VisitStatus,
    WaitingStatus,
)
from app.graph.state import (
    AWAITING_MENU,
    AWAITING_OFFER_MENU,
    AgentState,
    append_turn,
    end_call,
    slot_dict,
    utcnow_iso,
)
from app.llm.extractor import ExtractionResult, extract_utterance
from app.llm.model import ModelGateway


@dataclass
class Runtime:
    """Services the graph nodes need (injected so tests can swap them)."""

    store: PostgresStore
    mongo: MongoStore
    gateway: ModelGateway
    faq: Any  # app.rag.faq.FaqService (duck-typed to avoid a circular import)


# ---------------------------------------------------------------------------
# Decision log + handoff emitter
# ---------------------------------------------------------------------------


class Emitter:
    """Collects handoffs/log entries for one node step and mirrors them to Mongo.

    Log entries are written to MongoDB's ``decision_logs`` collection right
    away (retrying, never raising). The same entries are returned in state so
    the API and the Postgres checkpointer keep the full visible history.
    """

    def __init__(self, runtime: Runtime, state: AgentState) -> None:
        self.runtime = runtime
        self.run_id = state["run_id"]
        self.handoffs: list[dict[str, Any]] = list(state.get("handoffs", []))
        self.entries: list[dict[str, Any]] = list(state.get("log", []))
        self.alerts: list[dict[str, Any]] = []

    def handoff(
        self,
        *,
        visit_id: int | None,
        agent: str,
        reason_code: str,
        reason: str,
        priority: str = "normal",
        call: dict[str, Any] | None = None,
        customer_name: str | None = None,
    ) -> dict[str, Any]:
        seq = len(self.handoffs) + 1
        record = Handoff(
            id=f"h-{self.run_id[-6:]}-{seq:02d}",
            visit_id=visit_id,
            call_id=call.get("call_id") if call else None,
            customer_name=customer_name or (call.get("customer_name") if call else None),
            priority=priority,
            reason_code=reason_code,
            reason=reason,
            agent=agent,
            status="open",
            created_at=utcnow_iso(),
        )
        entry = record.to_dict()
        self.handoffs.append(entry)
        self.alerts.append(entry)
        return entry

    def log(
        self,
        *,
        agent: str,
        decision: str,
        reason_code: str,
        reason: str,
        sent_to_human: bool = False,
        visit_id: int | None = None,
    ) -> dict[str, Any]:
        seq = len(self.entries) + 1
        entry = LogEntry(
            seq=seq,
            at=utcnow_iso(),
            visit_id=visit_id,
            agent=agent,
            decision=decision,
            reason_code=reason_code,
            reason=reason,
            sent_to_human=sent_to_human,
        ).to_dict()
        self.entries.append(entry)
        body = {k: v for k, v in entry.items() if k not in ("seq", "at")}
        self.runtime.mongo.log_decision(self.run_id, seq, body, trace_id=None)
        return entry

    def updates(self) -> dict[str, Any]:
        return {"handoffs": self.handoffs, "log": self.entries, "alerts": self.alerts}


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ParsedInput:
    kind: str  # "dtmf" | "speech" | "no_answer"
    value: str | None = None
    key: str | None = None
    valid_dtmf: bool = False


def parse_input(resume_value: Any) -> ParsedInput:
    """Read the resume value delivered by ``interrupt()``."""
    if not isinstance(resume_value, dict):
        return ParsedInput(kind="no_answer")
    kind = str(resume_value.get("type") or "").lower()
    raw = resume_value.get("value")
    if kind == "no_answer":
        return ParsedInput(kind="no_answer")
    if kind == "dtmf":
        text = str(raw).strip() if raw is not None else ""
        if len(text) == 1 and text in "0123456789*#":
            return ParsedInput(kind="dtmf", value=text, key=text, valid_dtmf=True)
        return ParsedInput(kind="dtmf", value=text or None, key=None, valid_dtmf=False)
    text = " ".join(str(raw).split()) if raw is not None else ""
    return ParsedInput(kind="speech", value=text)


def say(call: dict[str, Any], text: str) -> str:
    """Append an agent turn to the transcript and return the text."""
    append_turn(call, "agent", text)
    return text


def record_response(
    runtime: Runtime,
    call: dict[str, Any],
    *,
    key: str | None,
    outcome: str,
    attempt: int | None = None,
) -> None:
    """Save one customer response (repeat-safe on visit, attempt, turn)."""
    runtime.store.record_response(
        call["visit_id"],
        attempt if attempt is not None else call["attempt"],
        call["response_count"],
        key,
        outcome,
    )


def node_updates(
    call: dict[str, Any], reply: str | None, emitter: Emitter, **extra: Any
) -> dict[str, Any]:
    """Build the state update a resumed interactive node returns."""
    updates: dict[str, Any] = {"call": call, "reply": reply, **emitter.updates()}
    updates.update(extra)
    return updates


def add_customer_turn(call: dict[str, Any], parsed: ParsedInput) -> None:
    if parsed.kind == "dtmf":
        append_turn(call, "customer", parsed.value or "", input_type="dtmf", key=parsed.key)
    elif parsed.kind == "speech":
        append_turn(call, "customer", parsed.value or "", input_type="speech")
    else:  # no_answer is recorded as a system note by the no-answer handler
        return


# ---------------------------------------------------------------------------
# Prompt payloads (the value passed to interrupt())
# ---------------------------------------------------------------------------

OPTIONS: dict[str, list[dict[str, str]]] = {
    "menu": [
        {"key": "1", "label": "Confirm"},
        {"key": "2", "label": "Cancel"},
        {"key": "3", "label": "Reschedule"},
    ],
    "offer_menu": [
        {"key": "1", "label": "Accept this slot"},
        {"key": "2", "label": "Decline"},
        {"key": "3", "label": "Need a different time"},
    ],
    "confirm_slot": [
        {"key": "1", "label": "Time is fine"},
        {"key": "2", "label": "Change the time"},
    ],
    "slot_offer": [
        {"key": "1", "label": "Book this slot"},
        {"key": "2", "label": "No"},
    ],
    "contradiction": [
        {"key": "1", "label": "Cancel the visit"},
        {"key": "2", "label": "Reschedule the visit"},
    ],
}


def input_prompt(call: dict[str, Any], text: str, *, step: str | None = None) -> dict[str, Any]:
    """Build the interrupt payload for the next customer input."""
    awaiting = step or call["awaiting"]
    return {
        "kind": "input",
        "turn_id": f"{call['call_id']}:a{call['attempt']}:t{call.get('response_count', 0) + 1}",
        "text": text,
        "step": awaiting,
        "visit_id": call["visit_id"],
        "customer_name": call["customer_name"],
        "language": call["language"],
        "attempt": call["attempt"],
        "purpose": call["purpose"],
        "options": OPTIONS.get(awaiting, []),
        "handoffs": [],
    }


# ---------------------------------------------------------------------------
# Safety and opt-out paths (checked first on every utterance, every step)
# ---------------------------------------------------------------------------


def handle_urgent(
    runtime: Runtime,
    emitter: Emitter,
    call: dict[str, Any],
    *,
    agent: str,
    phrase: str,
    also_opt_out: bool = False,
) -> str:
    """Safety script, urgent handoff at the top of the queue, end the call."""
    visit_id = call["visit_id"]
    reason = (
        f'Urgent: customer reported "{phrase}" on the call; safety script given, '
        "human must call back now"
    )
    runtime.store.hold_visit(visit_id, VisitStatus.URGENT, f"urgent: {phrase}")
    if call["purpose"] == "offer":
        runtime.store.mark_waiting(visit_id, WaitingStatus.CLOSED)
    if also_opt_out:
        runtime.store.set_do_not_call(call["customer_id"])
        reason += "; customer also asked not to be called again (do-not-call set)"
    emitter.handoff(
        visit_id=visit_id,
        agent=agent,
        reason_code="URGENT_SAFETY",
        reason=reason,
        priority="urgent",
        call=call,
    )
    emitter.log(
        agent=agent,
        decision="handoff_urgent",
        reason_code="URGENT_SAFETY",
        reason=(
            f'Urgent handoff created: customer reported "{phrase}"; call ended, slot held as urgent'
        ),
        sent_to_human=True,
        visit_id=visit_id,
    )
    reply = say(call, t("urgent_safety", call["language"]))
    end_call(call, "urgent")
    return reply


def handle_opt_out(
    runtime: Runtime, emitter: Emitter, call: dict[str, Any], *, agent: str, phrase: str
) -> str:
    """Apologise, set do-not-call immediately, hold (not cancel) and hand off."""
    visit_id = call["visit_id"]
    runtime.store.set_do_not_call(call["customer_id"])
    runtime.store.hold_visit(
        visit_id,
        VisitStatus.DO_NOT_CALL,
        "do-not-call requested on call; visit held for a human to confirm or cancel",
    )
    if call["purpose"] == "offer":
        runtime.store.mark_waiting(visit_id, WaitingStatus.CLOSED)
    emitter.handoff(
        visit_id=visit_id,
        agent=agent,
        reason_code="DO_NOT_CALL_REQUESTED",
        reason=(
            f'Customer asked not to be called again ("{phrase}"); do-not-call is set '
            "and the visit is held for a human to confirm or cancel"
        ),
        priority="normal",
        call=call,
    )
    emitter.log(
        agent=agent,
        decision="handoff_do_not_call",
        reason_code="DO_NOT_CALL_REQUESTED",
        reason="Customer opted out; do-not-call set at once, visit not auto-cancelled, call ended",
        sent_to_human=True,
        visit_id=visit_id,
    )
    reply = say(call, t("opt_out", call["language"]))
    end_call(call, "opt_out")
    return reply


def guard_reply(
    runtime: Runtime,
    emitter: Emitter,
    call: dict[str, Any],
    guards: Guards,
    *,
    agent: str,
) -> str | None:
    """Apply keyword-guard results; returns the reply when the call ended."""
    if guards.opt_out:
        return handle_opt_out(
            runtime, emitter, call, agent=agent, phrase=guards.opt_out_phrase or "opt-out"
        )
    if guards.urgent:
        return handle_urgent(
            runtime,
            emitter,
            call,
            agent=agent,
            phrase=guards.urgent_phrase or "safety risk",
        )
    return None


# ---------------------------------------------------------------------------
# Model reading
# ---------------------------------------------------------------------------


def read_speech(
    runtime: Runtime,
    state: AgentState,
    call: dict[str, Any],
    *,
    agent: str,
    text: str,
    step: str,
) -> ExtractionResult:
    """Call the extraction model (one retry) and store the attempt in Mongo."""
    result = extract_utterance(
        runtime.gateway,
        text,
        step=step,
        appliance=call["appliance"],
        language=call["language"],
        visit_id=call["visit_id"],
        run_id=state["run_id"],
        call_id=call["call_id"],
        confirmed_once=bool(call.get("confirmed_once")),
        question_asked=call.get("last_question"),
    )
    document = result.to_document(
        visit_id=call["visit_id"], call_id=call["call_id"], turn=call["response_count"]
    )
    runtime.mongo.save_extraction(
        state["run_id"], call["visit_id"], call["response_count"], document
    )
    return result


def handle_model_unavailable(
    runtime: Runtime,
    emitter: Emitter,
    call: dict[str, Any],
    *,
    agent: str,
    errors: list[str],
) -> str:
    """One retry already happened; hand off to a human and end the call."""
    visit_id = call["visit_id"]
    confirmed = bool(call.get("confirmed_once"))
    if confirmed:
        runtime.store.set_visit_status(visit_id, VisitStatus.NEEDS_HUMAN)
        kept = "confirmed booking kept"
    else:
        runtime.store.hold_visit(
            visit_id, VisitStatus.NEEDS_HUMAN, "model unavailable; slot held for a human"
        )
        kept = "slot held"
    if call["purpose"] == "offer":
        runtime.store.mark_waiting(visit_id, WaitingStatus.CLOSED)
    first_error = errors[0] if errors else "unknown error"
    emitter.handoff(
        visit_id=visit_id,
        agent=agent,
        reason_code="MODEL_UNAVAILABLE",
        reason=f"Model failed after one retry ({first_error}); {kept}, needs a human",
        priority="normal",
        call=call,
    )
    emitter.log(
        agent=agent,
        decision="handoff_model_failed",
        reason_code="MODEL_UNAVAILABLE",
        reason=f"Model timeout/bad output failed after retry; {kept} and handed to a human",
        sent_to_human=True,
        visit_id=visit_id,
    )
    reply = say(call, t("model_unavailable", call["language"]))
    end_call(call, "model_unavailable")
    return reply


def start_faq(
    emitter: Emitter,
    call: dict[str, Any],
    *,
    agent: str,
    question: str,
) -> None:
    """Queue a customer question for the FAQ node; the call resumes afterwards."""
    call["pending_faq"] = {"question": question, "awaiting": call["awaiting"]}
    emitter.log(
        agent=agent,
        decision="customer_question",
        reason_code="FAQ_QUESTION",
        reason=f'Customer asked: "{question[:160]}"',
        sent_to_human=False,
        visit_id=call["visit_id"],
    )


# ---------------------------------------------------------------------------
# Invalid answers at a choice point (wrong key or unclear speech)
# ---------------------------------------------------------------------------


def handle_invalid_choice(
    runtime: Runtime,
    emitter: Emitter,
    call: dict[str, Any],
    *,
    agent: str,
    step: str,
    key: str | None = None,
    hold_on_handoff: bool = True,
    repeat: str | None = None,
) -> str:
    """Count one invalid response at a choice point; hand off on the third."""
    visit_id = call["visit_id"]
    lang = call["language"]
    call["invalid_keys"] = int(call.get("invalid_keys", 0)) + 1
    count = call["invalid_keys"]
    prefix = t("invalid_key", lang, key=key) if key is not None else t("menu_not_understood", lang)
    if count >= 3:
        if hold_on_handoff:
            runtime.store.hold_visit(
                visit_id,
                VisitStatus.NEEDS_HUMAN,
                f"no valid choice after {count} tries at {step}; slot held for a human",
            )
            kept = "slot kept on hold"
        else:
            runtime.store.set_visit_status(visit_id, VisitStatus.NEEDS_HUMAN)
            kept = "confirmed booking kept"
        if call["purpose"] == "offer":
            runtime.store.mark_waiting(visit_id, WaitingStatus.CLOSED)
        emitter.handoff(
            visit_id=visit_id,
            agent=agent,
            reason_code="INVALID_KEYS",
            reason=f"{count} invalid responses at {step}; {kept}, needs a human",
            priority="normal",
            call=call,
        )
        emitter.log(
            agent=agent,
            decision="handoff_invalid_keys",
            reason_code="INVALID_KEYS",
            reason=f"{count} invalid responses at {step}; handed to a human and {kept}",
            sent_to_human=True,
            visit_id=visit_id,
        )
        reply = say(call, prefix + " " + t("handoff_after_invalid", lang))
        end_call(call, "invalid_keys")
        return reply
    emitter.log(
        agent=agent,
        decision="invalid_response",
        reason_code="INVALID_KEY" if key is not None else "UNCLEAR_ANSWER",
        reason=f"Invalid response at {step} ({count} of 3); repeating the choice",
        sent_to_human=False,
        visit_id=visit_id,
    )
    call["reask"] = True
    # Repeat the question right away so the customer hears the options again.
    return say(call, f"{prefix} {repeat}" if repeat else prefix)


# ---------------------------------------------------------------------------
# No answer (same rule at every step)
# ---------------------------------------------------------------------------


def handle_no_answer(
    runtime: Runtime,
    emitter: Emitter,
    call: dict[str, Any],
    *,
    agent: str,
    attempt_before: int,
) -> str | None:
    """Log no-answer, retry once, then hand off. Never cancels automatically."""
    visit_id = call["visit_id"]
    runtime.store.record_response(
        visit_id, attempt_before, call["response_count"], None, "no_answer"
    )
    if attempt_before < MAX_CALL_ATTEMPTS:
        call["attempt"] = attempt_before + 1
        call["awaiting"] = AWAITING_MENU if call["purpose"] == "confirm" else AWAITING_OFFER_MENU
        call["greeted"] = False
        call["reask"] = False
        call["rescheduling"] = False
        call["offered_slot"] = None
        call["pending_faq"] = None
        call["invalid_keys"] = 0
        call["detail_retries"] = 0
        fresh_slot = slot_dict(runtime.store.active_slot_for_visit(visit_id))
        if fresh_slot:
            call["current_slot"] = fresh_slot
        append_turn(
            call, "system", "No answer on attempt 1. Retrying once.", input_type="no_answer"
        )
        emitter.log(
            agent=agent,
            decision="no_answer_retry",
            reason_code="NO_ANSWER_RETRY",
            reason="No answer on attempt 1; logged, retrying once, slot left reserved",
            sent_to_human=False,
            visit_id=visit_id,
        )
        return None

    active = runtime.store.active_slot_for_visit(visit_id)
    confirmed = bool(call.get("confirmed_once")) or (
        active is not None and active.get("status") == "booked"
    )
    if confirmed:
        runtime.store.set_visit_status(visit_id, VisitStatus.NEEDS_HUMAN)
        row_note = "confirmed booking kept"
    elif active is not None:
        runtime.store.hold_visit(
            visit_id, VisitStatus.NEEDS_HUMAN, "no answer after one retry; slot held as unconfirmed"
        )
        row_note = "slot held as unconfirmed"
    else:
        runtime.store.set_visit_status(visit_id, VisitStatus.NEEDS_HUMAN)
        row_note = "no slot held"
    if call["purpose"] == "offer":
        runtime.store.mark_waiting(visit_id, WaitingStatus.CLOSED)
    emitter.handoff(
        visit_id=visit_id,
        agent=agent,
        reason_code="NO_ANSWER",
        reason=f"No answer after one retry; {row_note}; customer did not cancel",
        priority="normal",
        call=call,
    )
    emitter.log(
        agent=agent,
        decision="handoff_no_answer",
        reason_code="NO_ANSWER",
        reason=f"No answer on attempt 2; {row_note} and handed to a human (never auto-cancelled)",
        sent_to_human=True,
        visit_id=visit_id,
    )
    append_turn(
        call, "system", "No answer on attempt 2. Handed off to a human.", input_type="no_answer"
    )
    reply = say(call, t("no_answer_end", call["language"]))
    end_call(call, "no_answer")
    return reply
