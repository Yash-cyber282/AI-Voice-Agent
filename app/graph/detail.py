"""Detail agent: problem, landmark and time-slot questions, offers and contradictions.

The Detail agent runs after the Calling agent hands over a call:
* open questions (problem, landmark, preferred time slot) use speech/text;
* the confirm-slot, slot-offer and contradiction questions also accept keys;
* urgency and opt-out are checked before any model call on every utterance;
* a question is routed to the FAQ node and the call resumes afterwards;
* a contradiction (confirmed, then "I won't be home") asks cancel or reschedule
  and hands off when the answer is unclear.
"""

from __future__ import annotations

import copy
from typing import Any

from langgraph.types import interrupt

from app.domain.messages import appliance_label, slot_label, slot_list, t
from app.domain.rules import (
    check_guards,
    find_away_phrase,
    is_bare_negation,
    is_cost_estimate_question,
    keyword_intent,
    meaningful_text,
)
from app.domain.schemas import (
    MAX_DETAIL_TRIES,
    Intent,
    VisitStatus,
    WaitingStatus,
)
from app.graph.actions import (
    begin_reschedule,
    book_offered_slot,
    cancel_visit,
    continue_after_details,
    evaluate_slot_preference,
    finish_confirmed,
    hold_for_human_on_slot_offer,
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
    say,
    start_faq,
)
from app.graph.state import (
    AWAITING_CONFIRM_SLOT,
    AWAITING_CONTRADICTION,
    AWAITING_LANDMARK,
    AWAITING_PROBLEM,
    AWAITING_SLOT_OFFER,
    AWAITING_TIME_SLOT,
    DETAIL_STEPS,
    AgentState,
    append_turn,
    end_call,
    slot_dict,
)

OPEN_STEPS = (AWAITING_PROBLEM, AWAITING_LANDMARK, AWAITING_TIME_SLOT)
CHOICE_STEPS = (AWAITING_CONFIRM_SLOT, AWAITING_SLOT_OFFER, AWAITING_CONTRADICTION)


# ---------------------------------------------------------------------------
# Prompts shown before interrupt()
# ---------------------------------------------------------------------------


def _slot_code(call: dict[str, Any]) -> str:
    return (call.get("current_slot") or {}).get("slot_code", "")


def detail_prompt_text(call: dict[str, Any]) -> str:
    """The next question for the Detail agent's current ``awaiting`` step."""
    lang = call["language"]
    step = call["awaiting"]
    if step == AWAITING_PROBLEM:
        key = "ask_problem_again" if call.get("reask") else "ask_problem"
        return t(key, lang, appliance=appliance_label(call["appliance"], lang))
    if step == AWAITING_LANDMARK:
        key = "ask_landmark_again" if call.get("reask") else "ask_landmark"
        return t(key, lang)
    if step == AWAITING_TIME_SLOT:
        key = "ask_preferred_slot_again" if call.get("reask") else "ask_preferred_slot"
        return t(key, lang, slots=slot_list(lang))
    if step == AWAITING_CONFIRM_SLOT:
        slot_text = slot_label(_slot_code(call), lang)
        if call.get("reask"):
            return t("confirm_slot_again", lang, slot=slot_text)
        same = bool(call.get("rescheduling")) and bool(call.get("current_slot"))
        key = "confirm_slot_same_q" if same else "confirm_slot_q"
        return t(key, lang, slot=slot_text)
    if step == AWAITING_SLOT_OFFER:
        offered = call.get("offered_slot") or {}
        offered_text = slot_label(offered.get("slot_code"), lang)
        wanted_text = slot_label(offered.get("wanted_slot"), lang)
        if offered.get("is_alternative"):
            key = (
                "slot_offer_alternative_tentative"
                if offered.get("tentative")
                else "slot_offer_alternative"
            )
            return t(key, lang, wanted=wanted_text, offered=offered_text)
        key = "slot_offer_tentative" if offered.get("tentative") else "slot_offer_open"
        return t(key, lang, slot=offered_text)
    if step == AWAITING_CONTRADICTION:
        return t("contradiction_q", lang)
    raise ValueError(f"detail_prompt_text: unknown step {step!r}")


# ---------------------------------------------------------------------------
# Handoff helpers
# ---------------------------------------------------------------------------


def _detail_unclear(
    runtime: Runtime,
    emitter: Emitter,
    call: dict[str, Any],
    *,
    step: str,
    source: str,
) -> str | None:
    """Re-ask an open detail question once, then hand off."""
    visit_id = call["visit_id"]
    lang = call["language"]
    call["detail_retries"] = int(call.get("detail_retries", 0)) + 1
    tries = call["detail_retries"]
    if tries >= MAX_DETAIL_TRIES:
        confirmed = bool(call.get("confirmed_once"))
        if confirmed:
            runtime.store.set_visit_status(visit_id, VisitStatus.NEEDS_HUMAN)
            kept = "confirmed booking kept"
        else:
            runtime.store.hold_visit(
                visit_id,
                VisitStatus.NEEDS_HUMAN,
                f"no usable {step} after re-ask ({source}); slot held for a human",
            )
            kept = "slot kept on hold"
        if call["purpose"] == "offer":
            runtime.store.mark_waiting(visit_id, WaitingStatus.CLOSED)
        emitter.handoff(
            visit_id=visit_id,
            agent="detail",
            reason_code="DETAIL_UNCLEAR",
            reason=(
                f"Could not get a usable {step} after re-asking ({source}); {kept}, needs a human"
            ),
            priority="normal",
            call=call,
        )
        emitter.log(
            agent="detail",
            decision="handoff_detail_unclear",
            reason_code="DETAIL_UNCLEAR",
            reason=f"No usable {step} after re-ask ({source}); handed to a human and {kept}",
            sent_to_human=True,
            visit_id=visit_id,
        )
        reply = say(call, t("hold_unclear", lang))
        end_call(call, "detail_unclear")
        return reply
    emitter.log(
        agent="detail",
        decision="detail_reask",
        reason_code="DETAIL_NOT_UNDERSTOOD",
        reason=(
            f"Could not read a usable {step} ({source}); re-asking once "
            f"({tries} of {MAX_DETAIL_TRIES})"
        ),
        sent_to_human=False,
        visit_id=visit_id,
    )
    call["reask"] = True
    return None


def _contradiction_unclear(
    runtime: Runtime,
    emitter: Emitter,
    call: dict[str, Any],
    *,
    source: str,
) -> str:
    """Confirmed, then not at home, and the reply did not pick cancel or reschedule."""
    visit_id = call["visit_id"]
    lang = call["language"]
    runtime.store.hold_visit(
        visit_id,
        VisitStatus.NEEDS_HUMAN,
        "customer confirmed the visit then said they will not be home; unclear whether to "
        "cancel or reschedule; slot held for a human",
    )
    if call["purpose"] == "offer":
        runtime.store.mark_waiting(visit_id, WaitingStatus.CLOSED)
    emitter.handoff(
        visit_id=visit_id,
        agent="detail",
        reason_code="CONTRADICTION_UNCLEAR",
        reason=(
            "Customer confirmed the visit and then said they will not be home "
            f"({source}); reply did not clearly choose cancel or reschedule, slot held "
            "for a human"
        ),
        priority="normal",
        call=call,
    )
    emitter.log(
        agent="detail",
        decision="handoff_contradiction_unclear",
        reason_code="CONTRADICTION_UNCLEAR",
        reason=(
            "Contradiction answer was unclear whether to cancel or reschedule; "
            "slot held and handed to a human"
        ),
        sent_to_human=True,
        visit_id=visit_id,
    )
    reply = say(call, t("hold_unclear", lang))
    end_call(call, "contradiction_unclear")
    return reply


def _enter_contradiction(
    emitter: Emitter,
    call: dict[str, Any],
    *,
    phrase: str,
) -> None:
    """Record that a confirmed customer just said they will not be home."""
    call["suspended_awaiting"] = call["awaiting"]
    call["awaiting"] = AWAITING_CONTRADICTION
    call["reask"] = False
    emitter.log(
        agent="detail",
        decision="contradiction_detected",
        reason_code="CONTRADICTION",
        reason=(
            f'Customer confirmed the visit and then said "{phrase}"; asking whether to '
            "cancel or reschedule"
        ),
        sent_to_human=False,
        visit_id=call["visit_id"],
    )


# ---------------------------------------------------------------------------
# Per-step handlers
# ---------------------------------------------------------------------------


def _finish_confirm_slot(
    runtime: Runtime,
    emitter: Emitter,
    call: dict[str, Any],
    *,
    source: str,
) -> str:
    """Customer said the slot time is still fine: make sure it is booked and end."""
    visit_id = call["visit_id"]
    if not call.get("confirmed_once"):
        slot = call.get("current_slot") or slot_dict(runtime.store.active_slot_for_visit(visit_id))
        runtime.store.confirm_visit(visit_id, f"customer confirmed the slot by phone ({source})")
        call["confirmed_once"] = True
        if slot:
            call["current_slot"] = slot
        emitter.log(
            agent="detail",
            decision="confirm_visit",
            reason_code="CONFIRMED",
            reason=(
                f"Customer confirmed the visit time ({source}); "
                f"slot {slot['slot_code'] if slot else 'n/a'} is booked"
            ),
            visit_id=visit_id,
        )
    call["rescheduling"] = False
    return finish_confirmed(runtime, emitter, call, agent="detail")


def _handle_timeslot_answer(
    runtime: Runtime,
    emitter: Emitter,
    call: dict[str, Any],
    *,
    visit_date: str,
    extraction: Any,
    explicit: str | None,
) -> str | None:
    visit_id = call["visit_id"]
    if explicit == "cancel" or extraction.intent == Intent.CANCEL:
        record_response(runtime, call, key=None, outcome="cancel_visit")
        return cancel_visit(runtime, emitter, call, source="speech", agent="detail")
    preferred = extraction.preferred_slot
    if not preferred:
        record_response(runtime, call, key=None, outcome="unclear_detail")
        return _detail_unclear(runtime, emitter, call, step=AWAITING_TIME_SLOT, source="speech")
    certainty = extraction.slot_certainty.value if extraction.slot_certainty is not None else "firm"
    record_response(runtime, call, key=None, outcome="time_slot")
    call["preferred_slot"] = str(preferred)
    call["slot_certainty"] = certainty
    emitter.log(
        agent="detail",
        decision="record_slot_preference",
        reason_code="TIME_SLOT_CAPTURED",
        reason=f"Customer preferred slot {preferred} ({certainty}) recorded",
        visit_id=visit_id,
    )
    return evaluate_slot_preference(
        runtime,
        emitter,
        call,
        visit_date=visit_date,
        slot=preferred,
        certainty=certainty,
    )


def _handle_open_answer(
    runtime: Runtime,
    emitter: Emitter,
    call: dict[str, Any],
    *,
    visit_date: str,
    extraction: Any,
    text: str,
    explicit: str | None,
    away: str | None,
) -> str | None:
    """Problem and landmark questions (speech already read by the model)."""
    visit_id = call["visit_id"]
    step = call["awaiting"]

    if explicit == "cancel" or extraction.intent == Intent.CANCEL:
        record_response(runtime, call, key=None, outcome="cancel_visit")
        return cancel_visit(runtime, emitter, call, source="speech", agent="detail")
    if explicit == "reschedule":
        record_response(runtime, call, key=None, outcome="reschedule_visit")
        return begin_reschedule(
            runtime,
            emitter,
            call,
            source="speech",
            visit_date=visit_date,
            agent="detail",
            preferred_slot=extraction.preferred_slot,
            certainty=(
                extraction.slot_certainty.value
                if extraction.slot_certainty is not None
                else ("firm" if extraction.preferred_slot else None)
            ),
        )
    if call.get("confirmed_once") and not call.get("rescheduling") and away:
        record_response(runtime, call, key=None, outcome="contradiction")
        _enter_contradiction(emitter, call, phrase=away)
        return None
    if extraction.intent == Intent.RESCHEDULE and not call.get("rescheduling"):
        record_response(runtime, call, key=None, outcome="reschedule_visit")
        return begin_reschedule(
            runtime,
            emitter,
            call,
            source="speech",
            visit_date=visit_date,
            agent="detail",
            preferred_slot=extraction.preferred_slot,
            certainty=(
                extraction.slot_certainty.value
                if extraction.slot_certainty is not None
                else ("firm" if extraction.preferred_slot else None)
            ),
        )

    value = extraction.problem if step == AWAITING_PROBLEM else extraction.landmark
    valid = (
        isinstance(value, str)
        and bool(value.strip())
        and meaningful_text(value)
        and not is_bare_negation(value)
    )
    if not valid:
        record_response(runtime, call, key=None, outcome="unclear_detail")
        return _detail_unclear(runtime, emitter, call, step=step, source="speech")

    cleaned = " ".join(value.split())
    record_response(runtime, call, key=None, outcome="detail_saved")
    if step == AWAITING_PROBLEM:
        runtime.store.update_visit_details(visit_id, problem=cleaned)
        call["problem"] = cleaned
        call["problem_known"] = True
        emitter.log(
            agent="detail",
            decision="save_problem",
            reason_code="PROBLEM_SAVED",
            reason=f'Problem recorded: "{cleaned[:160]}"',
            visit_id=visit_id,
        )
    else:
        runtime.store.update_visit_details(visit_id, landmark=cleaned)
        call["landmark"] = cleaned
        call["landmark_known"] = True
        emitter.log(
            agent="detail",
            decision="save_landmark",
            reason_code="LANDMARK_SAVED",
            reason=f'Landmark recorded: "{cleaned[:160]}"',
            visit_id=visit_id,
        )
    call["detail_retries"] = 0
    call["reask"] = False
    if step == AWAITING_PROBLEM and not call.get("landmark_known"):
        call["awaiting"] = AWAITING_LANDMARK
        return None
    return continue_after_details(runtime, emitter, call, visit_date=visit_date, agent="detail")


def _handle_confirm_slot_speech(
    runtime: Runtime,
    emitter: Emitter,
    call: dict[str, Any],
    *,
    visit_date: str,
    extraction: Any,
    text: str,
    explicit: str | None,
    away: str | None,
) -> str | None:
    if call.get("confirmed_once") and not call.get("rescheduling") and away:
        record_response(runtime, call, key=None, outcome="contradiction")
        _enter_contradiction(emitter, call, phrase=away)
        return None
    if explicit == "cancel" or extraction.intent == Intent.CANCEL:
        record_response(runtime, call, key=None, outcome="cancel_visit")
        return cancel_visit(runtime, emitter, call, source="speech", agent="detail")
    if explicit == "reschedule":
        record_response(runtime, call, key=None, outcome="reschedule_visit")
        return begin_reschedule(
            runtime, emitter, call, source="speech", visit_date=visit_date, agent="detail"
        )
    if explicit == "confirm" or extraction.intent == Intent.CONFIRM:
        record_response(runtime, call, key=None, outcome="confirm_slot_yes")
        return _finish_confirm_slot(runtime, emitter, call, source="speech")
    if extraction.intent == Intent.RESCHEDULE:
        if call.get("confirmed_once") and not call.get("rescheduling"):
            record_response(runtime, call, key=None, outcome="contradiction")
            _enter_contradiction(emitter, call, phrase=text)
            return None
        record_response(runtime, call, key=None, outcome="confirm_slot_change")
        return begin_reschedule(
            runtime, emitter, call, source="speech", visit_date=visit_date, agent="detail"
        )
    record_response(runtime, call, key=None, outcome="unclear_choice")
    return handle_invalid_choice(
        runtime,
        emitter,
        call,
        agent="detail",
        step=AWAITING_CONFIRM_SLOT,
        key=None,
        hold_on_handoff=not call.get("confirmed_once"),
        repeat=detail_prompt_text({**call, "reask": True}),
    )


def _handle_slot_offer_speech(
    runtime: Runtime,
    emitter: Emitter,
    call: dict[str, Any],
    *,
    visit_date: str,
    extraction: Any,
    explicit: str | None,
    away: str | None,
) -> str:
    clear_yes = (explicit == "confirm" or extraction.intent == Intent.CONFIRM) and not away
    if clear_yes:
        record_response(runtime, call, key=None, outcome="slot_offer_yes")
        return book_offered_slot(runtime, emitter, call, visit_date=visit_date, agent="detail")
    record_response(runtime, call, key=None, outcome="slot_offer_not_confirmed")
    return hold_for_human_on_slot_offer(runtime, emitter, call, source="speech", agent="detail")


def _handle_contradiction_speech(
    runtime: Runtime,
    emitter: Emitter,
    call: dict[str, Any],
    *,
    visit_date: str,
    extraction: Any,
    text: str,
    explicit: str | None,
    away: str | None,
) -> str | None:
    if explicit == "cancel":
        record_response(runtime, call, key=None, outcome="cancel_visit")
        return cancel_visit(runtime, emitter, call, source="speech", agent="detail")
    if explicit == "reschedule":
        record_response(runtime, call, key=None, outcome="reschedule_visit")
        call["suspended_awaiting"] = None
        return begin_reschedule(
            runtime, emitter, call, source="speech", visit_date=visit_date, agent="detail"
        )
    if explicit == "confirm" or (extraction.intent == Intent.CONFIRM and not away):
        record_response(runtime, call, key=None, outcome="contradiction_resolved")
        call["awaiting"] = call.get("suspended_awaiting") or AWAITING_CONFIRM_SLOT
        call["suspended_awaiting"] = None
        call["reask"] = True
        emitter.log(
            agent="detail",
            decision="contradiction_resolved",
            reason_code="CONTRADICTION_RESOLVED",
            reason="Customer clarified they will be home; resuming the previous question",
            visit_id=call["visit_id"],
        )
        return None
    if extraction.intent == Intent.CANCEL and not away:
        record_response(runtime, call, key=None, outcome="cancel_visit")
        return cancel_visit(runtime, emitter, call, source="speech", agent="detail")
    if extraction.intent == Intent.RESCHEDULE and not away and explicit is None:
        # Generated by the model from an explicit reschedule phrase.
        record_response(runtime, call, key=None, outcome="reschedule_visit")
        call["suspended_awaiting"] = None
        return begin_reschedule(
            runtime, emitter, call, source="speech", visit_date=visit_date, agent="detail"
        )
    record_response(runtime, call, key=None, outcome="contradiction_unclear")
    return _contradiction_unclear(runtime, emitter, call, source="speech")


# ---------------------------------------------------------------------------
# Node
# ---------------------------------------------------------------------------


def detail_node(state: AgentState, runtime: Runtime) -> dict[str, Any]:
    """Ask the current detail question, wait for one input, then process it."""
    call = copy.deepcopy(state["call"])
    awaiting = call["awaiting"]
    if awaiting not in DETAIL_STEPS:
        return {}
    visit_date = state["visit_date"]

    prompt_text = detail_prompt_text(call)
    resume_value = interrupt(input_prompt(call, prompt_text, step=awaiting))

    emitter = Emitter(runtime, state)
    new_call = copy.deepcopy(call)
    append_turn(new_call, "agent", prompt_text)
    new_call["last_question"] = prompt_text
    new_call["reask"] = False
    new_call["response_count"] = int(call.get("response_count", 0)) + 1
    attempt = new_call["attempt"]
    parsed = parse_input(resume_value)

    if parsed.kind == "no_answer":
        reply = handle_no_answer(runtime, emitter, new_call, agent="detail", attempt_before=attempt)
        return node_updates(new_call, reply, emitter)
    add_customer_turn(new_call, parsed)

    # ---- keypad -----------------------------------------------------------
    if parsed.kind == "dtmf":
        key = parsed.key
        if awaiting == AWAITING_SLOT_OFFER:
            # Only a clear "1" books the offered slot; anything else is a human case.
            if parsed.valid_dtmf and key == "1":
                record_response(
                    runtime,
                    new_call,
                    key=key,
                    outcome="key_1_at_slot_offer",
                    attempt=attempt,
                )
                reply = book_offered_slot(
                    runtime, emitter, new_call, visit_date=visit_date, agent="detail"
                )
            elif parsed.valid_dtmf:
                record_response(
                    runtime,
                    new_call,
                    key=key,
                    outcome="key_not_1_at_slot_offer",
                    attempt=attempt,
                )
                reply = hold_for_human_on_slot_offer(
                    runtime, emitter, new_call, source=f"key {key}", agent="detail"
                )
            else:
                record_response(runtime, new_call, key=None, outcome="invalid_key", attempt=attempt)
                reply = hold_for_human_on_slot_offer(
                    runtime, emitter, new_call, source="invalid key", agent="detail"
                )
            return node_updates(new_call, reply, emitter)
        if awaiting in CHOICE_STEPS:
            if key in ("1", "2", "3"):
                record_response(
                    runtime,
                    new_call,
                    key=key,
                    outcome=f"key_{key}_at_{awaiting}",
                    attempt=attempt,
                )
                if awaiting == AWAITING_CONFIRM_SLOT:
                    if key == "1":
                        reply = _finish_confirm_slot(runtime, emitter, new_call, source="key 1")
                        return node_updates(new_call, reply, emitter)
                    if key == "2":
                        reply = begin_reschedule(
                            runtime,
                            emitter,
                            new_call,
                            source="key 2",
                            visit_date=visit_date,
                            agent="detail",
                        )
                        return node_updates(new_call, reply, emitter)
                    reply = handle_invalid_choice(
                        runtime,
                        emitter,
                        new_call,
                        agent="detail",
                        step=awaiting,
                        key="3",
                        hold_on_handoff=not call.get("confirmed_once"),
                        repeat=detail_prompt_text({**new_call, "reask": True}),
                    )
                    return node_updates(new_call, reply, emitter)
                # contradiction
                if key == "1":
                    reply = cancel_visit(runtime, emitter, new_call, source="key 1", agent="detail")
                    return node_updates(new_call, reply, emitter)
                if key == "2":
                    new_call["suspended_awaiting"] = None
                    reply = begin_reschedule(
                        runtime,
                        emitter,
                        new_call,
                        source="key 2",
                        visit_date=visit_date,
                        agent="detail",
                    )
                    return node_updates(new_call, reply, emitter)
                reply = handle_invalid_choice(
                    runtime,
                    emitter,
                    new_call,
                    agent="detail",
                    step=awaiting,
                    key="3",
                    hold_on_handoff=True,
                    repeat=detail_prompt_text({**new_call, "reask": True}),
                )
                return node_updates(new_call, reply, emitter)
            record_response(runtime, new_call, key=key, outcome="invalid_key", attempt=attempt)
            reply = handle_invalid_choice(
                runtime,
                emitter,
                new_call,
                agent="detail",
                step=awaiting,
                key=key if parsed.valid_dtmf else None,
                hold_on_handoff=(
                    awaiting == AWAITING_CONTRADICTION or not call.get("confirmed_once")
                ),
                repeat=detail_prompt_text({**new_call, "reask": True}),
            )
            return node_updates(new_call, reply, emitter)

        # Open question: the keypad cannot answer it, so re-ask / hand off.
        record_response(runtime, new_call, key=key, outcome="unclear_detail", attempt=attempt)
        reply = _detail_unclear(
            runtime, emitter, new_call, step=awaiting, source=f"key {parsed.value}"
        )
        return node_updates(new_call, reply, emitter)

    # ---- speech -----------------------------------------------------------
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
        reply = guard_reply(runtime, emitter, new_call, guards, agent="detail") or ""
        return node_updates(new_call, reply, emitter)
    if "?" in text:
        record_response(runtime, new_call, key=None, outcome="question", attempt=attempt)
        start_faq(emitter, new_call, agent="detail", question=text)
        return node_updates(new_call, None, emitter)

    result = read_speech(runtime, state, new_call, agent="detail", text=text, step=awaiting)
    if result.failed or result.extraction is None:
        record_response(runtime, new_call, key=None, outcome="model_unavailable", attempt=attempt)
        reply = handle_model_unavailable(
            runtime, emitter, new_call, agent="detail", errors=result.errors
        )
        return node_updates(new_call, reply, emitter)
    extraction = result.extraction
    if extraction.urgent:
        record_response(runtime, new_call, key=None, outcome="urgent", attempt=attempt)
        reply = handle_urgent(
            runtime,
            emitter,
            new_call,
            agent="detail",
            phrase=extraction.urgency_reason or "safety risk",
        )
        return node_updates(new_call, reply, emitter)
    if extraction.intent == Intent.OPT_OUT:
        record_response(runtime, new_call, key=None, outcome="opt_out", attempt=attempt)
        reply = handle_opt_out(runtime, emitter, new_call, agent="detail", phrase=text)
        return node_updates(new_call, reply, emitter)
    explicit = keyword_intent(text)
    # A model "question" label must not divert an actual answer to the open
    # problem/landmark question (real Gemini sometimes labels a fault
    # description as a question). Rule keywords and cost questions still win.
    step_answer = (
        extraction.problem
        if awaiting == AWAITING_PROBLEM
        else extraction.landmark
        if awaiting == AWAITING_LANDMARK
        else None
    )
    has_step_answer = (
        isinstance(step_answer, str)
        and bool(step_answer.strip())
        and meaningful_text(step_answer)
        and not is_bare_negation(step_answer)
    )
    if (
        extraction.intent == Intent.QUESTION
        and explicit is None
        and (not has_step_answer or is_cost_estimate_question(text))
    ):
        record_response(runtime, new_call, key=None, outcome="question", attempt=attempt)
        start_faq(emitter, new_call, agent="detail", question=text)
        return node_updates(new_call, None, emitter)

    away = find_away_phrase(text)
    if awaiting == AWAITING_PROBLEM or awaiting == AWAITING_LANDMARK:
        reply = _handle_open_answer(
            runtime,
            emitter,
            new_call,
            visit_date=visit_date,
            extraction=extraction,
            text=text,
            explicit=explicit,
            away=away,
        )
    elif awaiting == AWAITING_CONFIRM_SLOT:
        reply = _handle_confirm_slot_speech(
            runtime,
            emitter,
            new_call,
            visit_date=visit_date,
            extraction=extraction,
            text=text,
            explicit=explicit,
            away=away,
        )
    elif awaiting == AWAITING_SLOT_OFFER:
        reply = _handle_slot_offer_speech(
            runtime,
            emitter,
            new_call,
            visit_date=visit_date,
            extraction=extraction,
            explicit=explicit,
            away=away,
        )
    elif awaiting == AWAITING_CONTRADICTION:
        reply = _handle_contradiction_speech(
            runtime,
            emitter,
            new_call,
            visit_date=visit_date,
            extraction=extraction,
            text=text,
            explicit=explicit,
            away=away,
        )
    elif awaiting == AWAITING_TIME_SLOT:
        reply = _handle_timeslot_answer(
            runtime,
            emitter,
            new_call,
            visit_date=visit_date,
            extraction=extraction,
            explicit=explicit,
        )
    else:  # pragma: no cover - guarded by DETAIL_STEPS
        return {}
    return node_updates(new_call, reply, emitter)
