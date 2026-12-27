"""Calling agent (plus the parent graph's load/advance nodes).

The Calling agent greets the customer and handles the level-1 menu:
1 confirm / 2 cancel / 3 reschedule, or the waiting-list offer menu
1 accept / 2 decline / 3 different time. Urgency and opt-out are checked
first on every utterance; keypad keys never touch the model, so the keypad
menu works with the model switched off.
"""

from __future__ import annotations

import copy
from typing import Any

from langgraph.types import interrupt

from app.domain.messages import appliance_label, slot_label, t
from app.domain.rules import check_guards, is_bare_negation, keyword_intent
from app.domain.schemas import Intent, VisitStatus, WaitingStatus
from app.graph.actions import (
    accept_offer,
    begin_reschedule,
    cancel_visit,
    confirm_reservation,
    decline_offer,
    offer_wants_different_time,
)
from app.graph.common import (
    Emitter,
    Runtime,
    add_customer_turn,
    guard_reply,
    handle_invalid_choice,
    handle_model_unavailable,
    handle_no_answer,
    handle_opt_out,
    handle_urgent,
    input_prompt,
    node_updates,
    parse_input,
    read_speech,
    record_response,
    start_faq,
)
from app.graph.state import (
    AWAITING_MENU,
    AWAITING_OFFER_MENU,
    AgentState,
    append_turn,
    new_call_context,
    slot_dict,
)

# ---------------------------------------------------------------------------
# Parent graph: load_day and advance
# ---------------------------------------------------------------------------


def load_day(state: AgentState, runtime: Runtime) -> dict[str, Any]:
    """Load the day's visits and build the calling queue (read-only)."""
    visits = runtime.store.load_day_visits(state["visit_date"])
    queue = [int(v["id"]) for v in visits if v["status"] == "pending"]
    return {
        "day_visits": visits,
        "queue": queue,
        "queue_total": len(queue),
        "results": {},
        "offer_results": {},
        "handoffs": [],
        "log": [],
        "alerts": [],
        "reply": None,
        "call": None,
        "pending_offer": None,
        "decision_complete": False,
        "review_done": False,
        "phase": "calling",
    }


def _skip_do_not_call(
    runtime: Runtime,
    emitter: Emitter,
    visit_id: int,
    customer_name: str,
) -> None:
    """Never dial a do-not-call customer; hand the case to a human instead."""
    runtime.store.hold_visit(
        visit_id,
        VisitStatus.DO_NOT_CALL,
        "skipped before call: customer is on the do-not-call list; slot left held",
    )
    emitter.handoff(
        visit_id=visit_id,
        agent="calling",
        reason_code="DO_NOT_CALL_SKIPPED",
        reason="Customer is on do-not-call; skipped before dialling and slot left held for a human",
        customer_name=customer_name,
    )
    emitter.log(
        agent="calling",
        decision="skip_do_not_call",
        reason_code="DO_NOT_CALL_SKIPPED",
        reason=(
            "Do-not-call checked before the call; skipped without dialling and handed to a human"
        ),
        sent_to_human=True,
        visit_id=visit_id,
    )


def advance(state: AgentState, runtime: Runtime) -> dict[str, Any]:
    """Pop the next visit to call; skip do-not-call customers with a handoff.

    Called after ``load_day``, after every finished call and after every
    Decision pass. Returns with ``call`` active when there is someone to
    call; otherwise the conditional edge routes to Decision, review or commit.
    """
    queue = [int(v) for v in state.get("queue", [])]
    results = dict(state.get("results", {}))
    offer_results = dict(state.get("offer_results", {}))
    pending_offer = state.get("pending_offer")
    emitter = Emitter(runtime, state)
    previous_alerts = list(state.get("alerts", []))
    visits = {int(v["id"]): v for v in state.get("day_visits", [])}

    def _updates() -> dict[str, Any]:
        """Keep handoffs raised by the call that just ended in ``alerts``.

        Without this, starting the next call would clear the alert banner
        before the client ever sees it (the graph pauses at the next prompt).
        """
        updates = emitter.updates()
        updates["alerts"] = previous_alerts + list(emitter.alerts)
        return updates

    # Record the call that just ended (repeat-safe; transcript upsert in Mongo).
    ended = state.get("call")
    if ended and ended.get("call_status") == "ended":
        ended_id = int(ended["visit_id"])
        outcome = ended.get("outcome") or "ended"
        if ended.get("purpose") == "offer":
            offer_results[str(ended_id)] = outcome
        else:
            results[str(ended_id)] = outcome
        runtime.mongo.save_transcript(
            ended["call_id"],
            {
                "run_id": state["run_id"],
                "visit_id": ended_id,
                "customer_id": ended.get("customer_id"),
                "customer_name": ended.get("customer_name"),
                "phone": ended.get("phone"),
                "language": ended.get("language"),
                "purpose": ended.get("purpose"),
                "attempt": ended.get("attempt"),
                "outcome": outcome,
                "started_at": ended.get("started_at"),
                "ended_at": ended.get("ended_at"),
                "turns": ended.get("turns", []),
            },
        )

    while queue:
        visit_id = queue.pop(0)
        # --- waiting-list offer call prepared by the Decision agent --------
        if pending_offer and int(pending_offer.get("visit_id", -1)) == visit_id:
            offer = dict(pending_offer)
            pending_offer = None
            if runtime.store.is_do_not_call(int(offer["customer_id"])):
                runtime.store.mark_waiting(visit_id, WaitingStatus.CLOSED)
                _skip_do_not_call(runtime, emitter, visit_id, offer["customer_name"])
                offer_results[str(visit_id)] = "skipped_dnc"
                continue
            call = new_call_context(
                run_id=state["run_id"],
                visit_id=visit_id,
                customer_id=int(offer["customer_id"]),
                customer_name=offer["customer_name"],
                phone=offer.get("phone", ""),
                language=offer.get("language", "en"),
                appliance=offer.get("appliance", "appliance"),
                purpose="offer",
                attempt=1,
                current_slot=offer["slot"],
                requested_slot=offer.get("requested_slot"),
            )
            emitter.log(
                agent="calling",
                decision="start_offer_call",
                reason_code="OFFER_CALL",
                reason=(
                    f"Calling {offer['customer_name']} to offer waiting-list slot "
                    f"{offer['slot']['slot_code']} (priority {offer.get('waiting_priority')})"
                ),
                visit_id=visit_id,
            )
            return {
                "queue": queue,
                "call": call,
                "pending_offer": None,
                "results": results,
                "offer_results": offer_results,
                "phase": "calling",
                **_updates(),
            }

        # --- normal confirmation call ---------------------------------------
        visit = visits.get(visit_id) or runtime.store.get_visit(visit_id)
        if visit is None:
            continue
        if visit.get("do_not_call") or runtime.store.is_do_not_call(int(visit["customer_id"])):
            _skip_do_not_call(runtime, emitter, visit_id, visit["customer_name"])
            results[str(visit_id)] = "skipped_dnc"
            continue

        active = runtime.store.active_slot_for_visit(visit_id)
        call = new_call_context(
            run_id=state["run_id"],
            visit_id=visit_id,
            customer_id=int(visit["customer_id"]),
            customer_name=visit["customer_name"],
            phone=visit.get("phone", ""),
            language=visit.get("language", "en"),
            appliance=visit["appliance"],
            purpose="confirm",
            attempt=1,
            current_slot=slot_dict(active),
            problem=visit.get("problem"),
            landmark=visit.get("landmark"),
        )
        active_slot = call.get("current_slot")
        slot_text = (
            slot_label(active_slot["slot_code"], "en") if active_slot else "no slot reserved"
        )
        emitter.log(
            agent="calling",
            decision="start_call",
            reason_code="START_CALL",
            reason=(
                f"Calling {visit['customer_name']} about tomorrow's "
                f"{appliance_label(visit['appliance'], 'en')} visit ({slot_text}); "
                "do-not-call checked"
            ),
            visit_id=visit_id,
        )
        return {
            "queue": queue,
            "call": call,
            "pending_offer": None,
            "results": results,
            "offer_results": offer_results,
            "phase": "calling",
            **_updates(),
        }

    # Nothing more to call right now; the edge after advance picks the next node.
    return {
        "queue": [],
        "pending_offer": None,
        "results": results,
        "offer_results": offer_results,
        "call": None,
        "phase": "decision"
        if not state.get("decision_complete")
        else state.get("phase", "calling"),
        **_updates(),
    }


# ---------------------------------------------------------------------------
# Calling agent node (menu and offer menu)
# ---------------------------------------------------------------------------


def _menu_prompt_text(call: dict[str, Any]) -> str:
    lang = call["language"]
    slot_code = (call.get("current_slot") or {}).get("slot_code")
    if call["awaiting"] == AWAITING_MENU:
        if call["greeted"]:
            return t("menu_repeat", lang)
        key = "greeting_menu_retry" if call["attempt"] >= 2 else "greeting_menu"
    else:
        if call["greeted"]:
            return t("offer_menu_repeat", lang)
        key = "greeting_offer_retry" if call["attempt"] >= 2 else "greeting_offer"
    return t(
        key,
        lang,
        appliance=appliance_label(call["appliance"], lang),
        slot=slot_label(slot_code, lang),
    )


def _clear_intent(text: str, extraction_intent: Intent) -> str | None:
    """Explicit word check first, then the model's intent label."""
    explicit = keyword_intent(text)
    if explicit is not None:
        return explicit
    if extraction_intent == Intent.CONFIRM:
        return "confirm"
    if extraction_intent == Intent.CANCEL:
        return "cancel"
    if extraction_intent == Intent.RESCHEDULE:
        return "reschedule"
    return None


def calling_node(state: AgentState, runtime: Runtime) -> dict[str, Any]:
    """Greet / repeat the menu, then handle one customer input."""
    call = copy.deepcopy(state["call"])
    awaiting = call["awaiting"]
    if awaiting not in (AWAITING_MENU, AWAITING_OFFER_MENU):
        return {}  # not a menu step: the subgraph routes to the Detail agent
    visit_date = state["visit_date"]

    prompt_text = _menu_prompt_text(call)
    # Pure computation before interrupt(): re-executed identically on resume.
    resume_value = interrupt(input_prompt(call, prompt_text, step=awaiting))

    emitter = Emitter(runtime, state)
    new_call = copy.deepcopy(call)
    append_turn(new_call, "agent", prompt_text)
    new_call["last_question"] = prompt_text
    new_call["greeted"] = True
    new_call["reask"] = False
    new_call["response_count"] = int(call.get("response_count", 0)) + 1
    attempt = new_call["attempt"]
    parsed = parse_input(resume_value)

    if parsed.kind == "no_answer":
        reply = handle_no_answer(
            runtime, emitter, new_call, agent="calling", attempt_before=attempt
        )
        return node_updates(new_call, reply, emitter)
    add_customer_turn(new_call, parsed)

    is_offer = awaiting == AWAITING_OFFER_MENU
    if parsed.kind == "dtmf":
        key = parsed.key
        if key in ("1", "2", "3"):
            record_response(
                runtime,
                new_call,
                key=key,
                outcome={
                    "1": "menu_accept_or_confirm",
                    "2": "menu_decline_or_cancel",
                    "3": "menu_different_or_reschedule",
                }[key],
                attempt=attempt,
            )
            source = f"key {key}"
            if not is_offer:
                if key == "1":
                    reply = confirm_reservation(runtime, emitter, new_call, source=source)
                elif key == "2":
                    reply = cancel_visit(runtime, emitter, new_call, source=source)
                else:
                    reply = begin_reschedule(
                        runtime, emitter, new_call, source=source, visit_date=visit_date
                    )
            elif key == "1":
                reply = accept_offer(
                    runtime, emitter, new_call, source=source, visit_date=visit_date
                )
            elif key == "2":
                reply = decline_offer(runtime, emitter, new_call, source=source)
            else:
                reply = offer_wants_different_time(runtime, emitter, new_call, source=source)
            return node_updates(new_call, reply, emitter)
        # Any other keypad key is valid input to record but an invalid menu choice.
        record_response(runtime, new_call, key=key, outcome="invalid_key", attempt=attempt)
        reply = handle_invalid_choice(
            runtime,
            emitter,
            new_call,
            agent="calling",
            step=awaiting,
            key=key,
            repeat=_menu_prompt_text({**new_call, "reask": True}),
        )
        return node_updates(new_call, reply, emitter)

    # --- speech ------------------------------------------------------------
    text = parsed.value or ""
    guards = check_guards(text)
    if guards.opt_out or guards.urgent:
        record_response(
            runtime,
            new_call,
            key=None,
            outcome="opt_out" if guards.opt_out else "urgent",
            attempt=attempt,
        )
        reply = guard_reply(runtime, emitter, new_call, guards, agent="calling") or ""
        return node_updates(new_call, reply, emitter)

    if "?" in text:
        # FAQ shortcut: no model needed to spot a question; the call resumes after.
        record_response(runtime, new_call, key=None, outcome="question", attempt=attempt)
        start_faq(emitter, new_call, agent="calling", question=text)
        return node_updates(new_call, None, emitter)

    result = read_speech(runtime, state, new_call, agent="calling", text=text, step=awaiting)
    if result.failed or result.extraction is None:
        record_response(runtime, new_call, key=None, outcome="model_unavailable", attempt=attempt)
        reply = handle_model_unavailable(
            runtime, emitter, new_call, agent="calling", errors=result.errors
        )
        return node_updates(new_call, reply, emitter)

    extraction = result.extraction
    if extraction.urgent:
        record_response(runtime, new_call, key=None, outcome="urgent", attempt=attempt)
        reply = handle_urgent(
            runtime,
            emitter,
            new_call,
            agent="calling",
            phrase=extraction.urgency_reason or "safety risk",
        )
        return node_updates(new_call, reply, emitter)
    if extraction.intent == Intent.OPT_OUT:
        record_response(runtime, new_call, key=None, outcome="opt_out", attempt=attempt)
        reply = handle_opt_out(runtime, emitter, new_call, agent="calling", phrase=text)
        return node_updates(new_call, reply, emitter)
    if extraction.intent == Intent.QUESTION and keyword_intent(text) is None:
        record_response(runtime, new_call, key=None, outcome="question", attempt=attempt)
        start_faq(emitter, new_call, agent="calling", question=text)
        return node_updates(new_call, None, emitter)

    clear = _clear_intent(text, extraction.intent)
    if is_offer:
        if clear == "confirm":
            record_response(runtime, new_call, key=None, outcome="accept_offer", attempt=attempt)
            reply = accept_offer(runtime, emitter, new_call, source="speech", visit_date=visit_date)
        elif clear == "cancel" or is_bare_negation(text):
            record_response(runtime, new_call, key=None, outcome="decline_offer", attempt=attempt)
            reply = decline_offer(runtime, emitter, new_call, source="speech")
        elif clear == "reschedule":
            record_response(
                runtime, new_call, key=None, outcome="offer_different_time", attempt=attempt
            )
            reply = offer_wants_different_time(runtime, emitter, new_call, source="speech")
        else:
            record_response(runtime, new_call, key=None, outcome="unclear_choice", attempt=attempt)
            reply = handle_invalid_choice(
                runtime,
                emitter,
                new_call,
                agent="calling",
                step=awaiting,
                key=None,
                repeat=_menu_prompt_text({**new_call, "reask": True}),
            )
        return node_updates(new_call, reply, emitter)

    if clear == "confirm":
        record_response(runtime, new_call, key=None, outcome="confirm_visit", attempt=attempt)
        reply = confirm_reservation(runtime, emitter, new_call, source="speech")
    elif clear == "cancel":
        record_response(runtime, new_call, key=None, outcome="cancel_visit", attempt=attempt)
        reply = cancel_visit(runtime, emitter, new_call, source="speech")
    elif clear == "reschedule":
        record_response(runtime, new_call, key=None, outcome="reschedule_visit", attempt=attempt)
        preferred = extraction.preferred_slot
        certainty = (
            extraction.slot_certainty.value
            if extraction.slot_certainty is not None
            else ("firm" if preferred else None)
        )
        reply = begin_reschedule(
            runtime,
            emitter,
            new_call,
            source="speech",
            visit_date=visit_date,
            preferred_slot=preferred,
            certainty=certainty,
        )
    else:
        record_response(runtime, new_call, key=None, outcome="unclear_choice", attempt=attempt)
        reply = handle_invalid_choice(
            runtime,
            emitter,
            new_call,
            agent="calling",
            step=awaiting,
            key=None,
            repeat=_menu_prompt_text({**new_call, "reask": True}),
        )
    return node_updates(new_call, reply, emitter)
