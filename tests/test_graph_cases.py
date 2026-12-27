"""Graph tests for the eight required test cases and reliability rules."""

from __future__ import annotations

from app.domain.rules import slot_order  # noqa: F401 - kept for readable assertions
from app.domain.schemas import Extraction, Intent
from app.graph.state import handoffs_urgent_first
from tests.graph_helpers import Driver, make_runtime

# ---------------------------------------------------------------------------
# Case 1: wrong key 7 three times -> invalid + repeat menu, then handoff
# ---------------------------------------------------------------------------


def test_case_1_invalid_keys_three_times(store, seeded, mongo) -> None:
    runtime = make_runtime(store, mongo)
    driver = Driver(runtime, seeded)
    assert driver.step() == "menu"

    driver.key("7")
    assert "7 is not a valid key" in (driver.last_reply() or "")
    assert "press 1 to confirm" in (driver.last_reply() or "")
    assert driver.step() == "menu" and driver.visit_id() == 1
    assert store.get_visit(1)["status"] == "pending"
    assert driver.handoffs == []

    driver.key("7")
    assert driver.step() == "menu" and driver.visit_id() == 1
    assert len(driver.handoffs) == 0

    driver.key("7")
    assert "person from our team" in (driver.last_reply() or "")
    handoffs = driver.handoffs
    assert len(handoffs) == 1
    assert handoffs[0]["reason_code"] == "INVALID_KEYS"
    assert handoffs[0]["visit_id"] == 1
    assert "3 invalid responses" in handoffs[0]["reason"]
    assert "\n" not in handoffs[0]["reason"]
    assert store.get_visit(1)["status"] == "needs_human"
    active = store.active_slot_for_visit(1)
    assert active is not None and active["status"] == "held"
    assert "kept on hold" in handoffs[0]["reason"]
    # The call ended and the next visit is being called.
    assert driver.visit_id() == 2
    responses = store.call_responses(1)
    assert [r["key_pressed"] for r in responses] == ["7", "7", "7"]
    assert all(r["outcome"] == "invalid_key" for r in responses)
    assert any(entry["reason_code"] == "INVALID_KEYS" for entry in driver.log)


# ---------------------------------------------------------------------------
# Case 2: no answer -> log, retry once, handoff, never auto-cancel, held
# ---------------------------------------------------------------------------


def test_case_2_no_answer_retry_then_handoff(store, seeded, mongo) -> None:
    runtime = make_runtime(store, mongo)
    driver = Driver(runtime, seeded)

    driver.no_answer()
    assert driver.step() == "menu" and driver.visit_id() == 1
    assert driver.prompt["attempt"] == 2
    assert "Hello again" in driver.prompt["text"]
    assert driver.last_reply() is None
    assert driver.handoffs == []
    assert store.get_visit(1)["status"] == "pending"
    assert store.active_slot_for_visit(1)["status"] == "held"
    assert any(entry["reason_code"] == "NO_ANSWER_RETRY" for entry in driver.log)

    driver.no_answer()
    handoffs = driver.handoffs
    assert len(handoffs) == 1
    assert handoffs[0]["reason_code"] == "NO_ANSWER"
    assert "No answer after one retry" in handoffs[0]["reason"]
    assert "slot held as unconfirmed" in handoffs[0]["reason"]
    assert "customer did not cancel" in handoffs[0]["reason"]
    visit = store.get_visit(1)
    assert visit["status"] == "needs_human"
    assert visit["status"] != "cancelled"
    assert store.active_slot_for_visit(1)["status"] == "held"
    assert driver.visit_id() == 2
    responses = store.call_responses(1)
    assert [(r["attempt"], r["outcome"]) for r in responses] == [
        (1, "no_answer"),
        (2, "no_answer"),
    ]
    transcript = mongo.get_transcript("run-test:call:1")
    assert transcript is not None and transcript["outcome"] == "no_answer"
    no_answer_turns = [t for t in transcript["turns"] if t.get("input_type") == "no_answer"]
    assert len(no_answer_turns) == 2
    assert any("attempt 2" in t["text"] for t in no_answer_turns)


# ---------------------------------------------------------------------------
# Case 3: press 1 then "won't be home" -> contradiction, ask cancel/reschedule
# ---------------------------------------------------------------------------


def test_case_3_contradiction_unclear_goes_to_human(store, seeded, mongo) -> None:
    runtime = make_runtime(store, mongo)
    driver = Driver(runtime, seeded)

    driver.key("1")
    assert store.get_visit(1)["status"] == "confirmed"
    assert driver.step() == "problem"

    driver.say("I won't be home tomorrow")
    prompt = driver.prompt
    assert prompt["step"] == "contradiction"
    assert "cancel the visit or reschedule" in prompt["text"]
    assert driver.open_handoffs() == []
    assert store.get_visit(1)["status"] == "confirmed"

    driver.say("hmm not sure what to say")
    handoffs = driver.handoffs
    assert len(handoffs) == 1
    assert handoffs[0]["reason_code"] == "CONTRADICTION_UNCLEAR"
    assert "slot held for a human" in handoffs[0]["reason"]
    assert store.get_visit(1)["status"] == "needs_human"
    assert store.active_slot_for_visit(1)["status"] == "held"
    assert driver.visit_id() == 2
    assert any(entry["decision"] == "contradiction_detected" for entry in driver.log)


def test_case_3_contradiction_follows_cancel_or_reschedule(store, seeded, mongo) -> None:
    runtime = make_runtime(store, mongo)
    driver = Driver(runtime, seeded)

    # Visit 1: confirm, contradict, then choose cancel by key 1.
    driver.key("1")
    driver.say("I won't be home tomorrow")
    assert driver.step() == "contradiction"
    driver.key("1")
    assert store.get_visit(1)["status"] == "cancelled"
    assert store.active_slot_for_visit(1) is None
    assert "cancelled" in (driver.last_reply() or "")

    # Visit 2: confirm, contradict, then choose reschedule by key 2.
    assert driver.visit_id() == 2
    driver.key("1")
    driver.say("I won't be home tomorrow")
    assert driver.step() == "contradiction"
    driver.key("2")
    assert driver.step() == "problem"
    driver.say("the fridge is not cooling")
    assert driver.step() == "landmark"
    driver.say("near the bus stop")
    assert driver.step() == "time_slot"
    driver.key("1")  # keypad cannot pick a slot -> re-ask once
    assert driver.step() == "time_slot"
    driver.say("2 to 4 pm")
    assert driver.step() == "slot_offer"
    assert driver.prompt["options"][0]["key"] == "1"


# ---------------------------------------------------------------------------
# Case 4: "after lunch, maybe" -> tentative afternoon, one open slot offered
# ---------------------------------------------------------------------------


def test_case_4_tentative_preference_offered_and_booked_only_on_clear_yes(
    store, seeded, mongo
) -> None:
    runtime = make_runtime(store, mongo)
    driver = Driver(runtime, seeded)

    # Free the 14-16 windows up-front (visits 6-8 cancelled), then cancel
    # visits 1-4 through the flow; visit 5 (Kavita, English, 12-14) reschedules.
    for vid in (6, 7, 8):
        store.release_visit(vid, "test setup: freed so the afternoon slot is open")
    driver.advance_to_visit(5, before="cancel")
    assert driver.visit_id() == 5 and driver.step() == "menu"
    driver.key("3")
    assert driver.step() == "problem"
    driver.say("the microwave makes a loud noise")
    assert driver.step() == "landmark"
    driver.say("opposite the park")
    assert driver.step() == "time_slot"

    driver.say("after lunch, maybe")
    prompt = driver.prompt
    assert prompt["step"] == "slot_offer"
    assert prompt["options"][0]["key"] == "1"
    assert "2 pm to 4 pm" in prompt["text"]
    assert "Shall I book that slot" in prompt["text"]
    # Not booked yet: the old 12-14 reservation is still the only active row.
    visit = store.get_visit(5)
    assert visit["status"] == "pending"
    active = store.active_slot_for_visit(5)
    assert active is not None and active["slot_code"] == "12-14" and active["status"] == "held"

    driver.key("1")
    visit = store.get_visit(5)
    assert visit["status"] == "confirmed"
    assert visit["problem"] == "the microwave makes a loud noise"
    new_active = store.active_slot_for_visit(5)
    assert new_active is not None and new_active["slot_code"] == "14-16"
    assert new_active["status"] == "booked"
    # Exactly one active row remains for the visit after the move.
    rows = [
        r
        for r in store.schedule_rows(seeded)
        if r["visit_id"] == 5 and r["schedule_status"] != "released"
    ]
    assert len(rows) == 1 and rows[0]["slot_code"] == "14-16"
    # Other active rows are untouched: one customer per technician and slot.
    active_rows = [r for r in store.schedule_rows(seeded) if r["schedule_status"] != "released"]
    assert len({(r["technician_id"], r["slot_code"]) for r in active_rows}) == len(active_rows)


def test_case_4_unclear_reply_to_slot_offer_goes_to_human(store, seeded, mongo) -> None:
    runtime = make_runtime(store, mongo)
    for vid in (6, 7, 8):
        store.release_visit(vid, "test setup: freed so the afternoon slot is open")
    driver = Driver(runtime, seeded)
    driver.advance_to_visit(5, before="cancel")
    driver.key("3")
    driver.say("the microwave makes a loud noise")
    driver.say("opposite the park")
    driver.say("after lunch, maybe")
    assert driver.step() == "slot_offer"
    assert store.get_visit(5)["status"] == "pending"

    driver.say("hmm maybe, let me think")
    offer_handoffs = [h for h in driver.handoffs if h["visit_id"] == 5]
    assert len(offer_handoffs) == 1
    assert offer_handoffs[0]["reason_code"] == "SLOT_OFFER_NOT_CONFIRMED"
    assert "did not clearly accept offered slot 14-16" in offer_handoffs[0]["reason"]
    assert store.get_visit(5)["status"] == "needs_human"
    active = store.active_slot_for_visit(5)
    assert active is not None and active["slot_code"] == "12-14" and active["status"] == "held"
    assert driver.visit_id() == 9  # next pending call after the handoff


# ---------------------------------------------------------------------------
# Case 5: asks for a full slot -> says full, offers open slots or another date
# ---------------------------------------------------------------------------


def test_case_5_full_slot_offers_open_alternative_without_double_booking(
    store, seeded, mongo
) -> None:
    runtime = make_runtime(store, mongo)
    driver = Driver(runtime, seeded)
    # Cancel visits 1-4 through the flow (opens 10-12 and the other 12-14
    # windows); visits 6-10 stay booked, so 14-16 is still full.
    driver.advance_to_visit(5, before="cancel")

    driver.key("3")
    assert driver.step() == "problem"
    driver.say("the microwave is not heating")
    assert driver.step() == "landmark"
    driver.say("near the school")
    assert driver.step() == "time_slot"
    driver.say("2 to 4 pm")
    prompt = driver.prompt
    assert prompt["step"] == "slot_offer"
    assert "2 pm to 4 pm is full tomorrow" in prompt["text"]
    assert "I can offer 10 am to 12 pm instead" in prompt["text"]
    assert "another date" in prompt["text"]
    assert "Press 1 to book 10 am to 12 pm" in prompt["text"]

    driver.key("1")
    active = store.active_slot_for_visit(5)
    assert active is not None and active["slot_code"] == "10-12"
    assert active["status"] == "booked"
    # No double booking: every active row is one visit on one technician/slot.
    rows = [r for r in store.schedule_rows(seeded) if r["schedule_status"] != "released"]
    assert sum(1 for r in rows if r["visit_id"] == 5 and r["slot_code"] == "10-12") == 1
    assert len({(r["technician_id"], r["slot_code"]) for r in rows}) == len(rows)
    active_visits = sorted(r["visit_id"] for r in rows if r["visit_id"] >= 5)
    assert active_visits == [5, 6, 7, 8, 9, 10]


def test_case_5_full_slot_when_everything_is_full_saves_preference(store, seeded, mongo) -> None:
    runtime = make_runtime(store, mongo)
    driver = Driver(runtime, seeded)
    assert driver.visit_id() == 1
    driver.key("3")
    driver.say("the drum is stuck")
    driver.say("near the temple")
    driver.say("4 to 6 pm")  # 16-18 is full and the whole day is full
    assert "4 pm to 6 pm" in (driver.last_reply() or "")
    assert "full" in (driver.last_reply() or "")
    assert "another slot or another date" in (driver.last_reply() or "")
    visit = store.get_visit(1)
    assert visit["status"] == "reschedule_pending"
    assert visit["requested_slot"] == "16-18"
    assert visit["slot_certainty"] == "firm"
    assert store.active_slot_for_visit(1) is None
    assert driver.visit_id() == 2
    assert any(entry["reason_code"] == "RESCHEDULE_PREFERENCE_SAVED" for entry in driver.log)


# ---------------------------------------------------------------------------
# Case 6: burning smell -> safety script + urgent handoff at once, top of queue
# ---------------------------------------------------------------------------


def test_case_6_burning_smell_is_urgent_top_of_queue(store, seeded, mongo) -> None:
    runtime = make_runtime(store, mongo)
    driver = Driver(runtime, seeded)

    driver.say("there is a burning smell from the machine")
    reply = driver.last_reply() or ""
    assert "switch off" in reply and "unplug" in reply
    assert "Stop using it" in reply
    assert "112" in reply
    handoffs = driver.open_handoffs()
    assert len(handoffs) == 1
    urgent = handoffs[0]
    assert urgent["priority"] == "urgent"
    assert urgent["reason_code"] == "URGENT_SAFETY"
    assert urgent["status"] == "open"
    assert "burning smell" in urgent["reason"]
    assert store.get_visit(1)["status"] == "urgent"
    active = store.active_slot_for_visit(1)
    assert active is not None and active["status"] == "held"
    assert "urgent" in active["reason"]
    # Urgent case is first in the human queue even after normal handoffs.
    assert handoffs_urgent_first(driver.handoffs)[0]["priority"] == "urgent"
    assert driver.visit_id() == 2  # call ended immediately, next call began


def test_case_6_urgent_alert_after_normal_handoff_sorts_first(store, seeded, mongo) -> None:
    runtime = make_runtime(store, mongo)
    driver = Driver(runtime, seeded)
    driver.key("7")
    driver.key("7")
    driver.key("7")  # visit 1: normal handoff INVALID_KEYS
    assert driver.visit_id() == 2
    driver.say("the AC has a burning smell and smoke")
    queue = handoffs_urgent_first(driver.handoffs)
    assert [h["priority"] for h in queue] == ["urgent", "normal"]
    assert queue[0]["visit_id"] == 2
    assert queue[1]["visit_id"] == 1


# ---------------------------------------------------------------------------
# Case 7: asks repair cost -> refuses, no estimate, handoff, resumes, unchanged
# ---------------------------------------------------------------------------


def test_case_7_repair_cost_refused_handoff_resumes_schedule_unchanged(
    store, seeded, mongo
) -> None:
    runtime = make_runtime(store, mongo)
    driver = Driver(runtime, seeded)
    before_active = store.active_slot_for_visit(1)

    driver.key("1")  # confirm -> problem question
    assert store.get_visit(1)["status"] == "confirmed"
    assert driver.step() == "problem"

    driver.say("What is the repair cost?")
    reply = driver.last_reply() or ""
    assert "cannot give you a repair estimate" in reply
    assert "written estimate" in reply
    assert "199" not in reply
    handoffs = driver.open_handoffs()
    assert len(handoffs) == 1
    assert handoffs[0]["reason_code"] == "COST_ESTIMATE_REFUSED"
    assert handoffs[0]["agent"] == "faq"
    assert "repair cost estimate" in handoffs[0]["reason"]
    # Call resumed on the same question; visit is still booked unchanged.
    assert driver.step() == "problem"
    assert driver.visit_id() == 1
    assert "did not catch that" in driver.prompt["text"]
    after_active = store.active_slot_for_visit(1)
    assert after_active is not None and before_active is not None
    assert (after_active["slot_code"], after_active["status"]) == (
        before_active["slot_code"],
        "booked",
    )

    driver.say("the drum is not spinning")
    driver.say("near the post office")
    driver.key("1")
    assert store.get_visit(1)["status"] == "confirmed"
    assert store.get_visit(1)["problem"] == "the drum is not spinning"
    assert store.get_visit(1)["landmark"] == "near the post office"
    active = store.active_slot_for_visit(1)
    assert active["slot_code"] == before_active["slot_code"]
    assert active["status"] == "booked"
    assert store.is_do_not_call(1) is False


# ---------------------------------------------------------------------------
# Case 8: "do not call me again" -> apology, DNC at once, end, checked later
# ---------------------------------------------------------------------------


def test_case_8_opt_out_sets_dnc_immediately_holds_and_hands_off(store, seeded, mongo) -> None:
    runtime = make_runtime(store, mongo)
    driver = Driver(runtime, seeded)

    driver.say("Do not call me again")
    reply = driver.last_reply() or ""
    assert "sorry" in reply.lower()
    assert "do-not-call" in reply
    assert store.is_do_not_call(1) is True
    visit = store.get_visit(1)
    assert visit["status"] == "do_not_call"
    assert visit["status"] != "cancelled"
    active = store.active_slot_for_visit(1)
    assert active is not None and active["status"] == "held"
    handoffs = driver.open_handoffs()
    assert len(handoffs) == 1
    assert handoffs[0]["reason_code"] == "DO_NOT_CALL_REQUESTED"
    assert "do-not-call is set" in handoffs[0]["reason"]
    assert driver.visit_id() == 2
    assert any(entry["reason_code"] == "DO_NOT_CALL_REQUESTED" for entry in driver.log)


def test_case_8_dnc_checked_before_every_later_call(store, seeded, mongo) -> None:
    runtime = make_runtime(store, mongo)
    driver = Driver(runtime, seeded)
    # Mark visit 2's customer do-not-call while visit 1 is on the line.
    store.set_do_not_call(2)
    driver.key("2")  # cancel visit 1 -> advance must check visit 2
    prompt = driver.prompt
    assert prompt is not None
    assert prompt["visit_id"] == 3  # visit 2 skipped without dialling
    handoff = next(h for h in driver.open_handoffs() if h["visit_id"] == 2)
    assert handoff["reason_code"] == "DO_NOT_CALL_SKIPPED"
    assert "skipped before dialling" in handoff["reason"]
    visit2 = store.get_visit(2)
    assert visit2["status"] == "do_not_call"
    active = store.active_slot_for_visit(2)
    assert active is not None and active["status"] == "held"
    assert store.call_responses(2) == []


def test_opt_out_at_detail_step_sets_dnc_and_ends(store, seeded, mongo) -> None:
    runtime = make_runtime(store, mongo)
    driver = Driver(runtime, seeded)
    driver.key("1")
    assert driver.step() == "problem"
    driver.say("please do not call me again")
    assert store.is_do_not_call(1) is True
    assert store.get_visit(1)["status"] == "do_not_call"
    assert driver.open_handoffs()[0]["reason_code"] == "DO_NOT_CALL_REQUESTED"
    assert store.active_slot_for_visit(1)["status"] == "held"
    assert driver.visit_id() == 2


# ---------------------------------------------------------------------------
# Reliability: model down, retry-then-handoff, FAQ resume, urgent at detail
# ---------------------------------------------------------------------------


def test_keypad_only_flow_works_with_model_down(store, seeded, mongo) -> None:
    store.update_visit_details(1, problem="drain is blocked", landmark="near the park")
    runtime = make_runtime(store, mongo, fault="timeout")
    driver = Driver(runtime, seeded)
    assert driver.step() == "menu"
    driver.key("1")  # confirm
    assert driver.step() == "confirm_slot"  # details already on file
    driver.key("1")  # slot is fine
    assert store.get_visit(1)["status"] == "confirmed"
    assert driver.visit_id() == 2
    assert runtime.gateway.structured_calls == 0


def test_menu_cancel_and_reschedule_keys_do_not_need_model(store, seeded, mongo) -> None:
    runtime = make_runtime(store, mongo, fault="timeout")
    driver = Driver(runtime, seeded)
    driver.key("2")
    assert store.get_visit(1)["status"] == "cancelled"
    assert runtime.gateway.structured_calls == 0
    driver.key("3")
    assert driver.step() == "problem"
    assert runtime.gateway.structured_calls == 0


def test_model_timeout_at_open_question_retries_once_then_hands_off(store, seeded, mongo) -> None:
    runtime = make_runtime(store, mongo, fault="timeout")
    driver = Driver(runtime, seeded)
    driver.key("1")
    assert driver.step() == "problem"
    driver.say("the drum is not spinning")
    handoffs = driver.open_handoffs()
    assert len(handoffs) == 1
    assert handoffs[0]["reason_code"] == "MODEL_UNAVAILABLE"
    assert "Model failed after one retry" in handoffs[0]["reason"]
    assert "confirmed booking kept" in handoffs[0]["reason"]
    assert "Injected timeout" in handoffs[0]["reason"]
    assert runtime.gateway.structured_calls == 2
    assert store.get_visit(1)["status"] == "needs_human"
    extras = [doc for doc in mongo.extractions_for_run("run-test") if doc["visit_id"] == 1]
    assert len(extras) == 1
    assert extras[0]["failed"] is True
    assert extras[0]["attempts"] == 2
    assert driver.visit_id() == 2


def test_faq_answer_resumes_call_and_keeps_schedule(store, seeded, mongo) -> None:
    runtime = make_runtime(store, mongo)
    driver = Driver(runtime, seeded)
    driver.key("1")
    driver.say("What is the visit charge?")
    assert "199" in (driver.last_reply() or "")
    assert driver.open_handoffs() == []
    assert driver.step() == "problem"
    assert store.get_visit(1)["status"] == "confirmed"

    driver.say("the drum is not spinning")
    driver.say("near the post office")
    driver.key("1")
    assert store.get_visit(1)["status"] == "confirmed"
    assert store.get_visit(1)["problem"] == "the drum is not spinning"
    assert driver.visit_id() == 2


def test_unknown_faq_question_hands_off_and_resumes(store, seeded, mongo) -> None:
    runtime = make_runtime(store, mongo)
    driver = Driver(runtime, seeded)
    driver.key("1")
    driver.say("Do you fix submarines?")
    assert "do not have that information" in (driver.last_reply() or "")
    handoffs = driver.open_handoffs()
    assert len(handoffs) == 1
    assert handoffs[0]["reason_code"] == "FAQ_NOT_FOUND"
    assert "submarines" in handoffs[0]["reason"]
    assert driver.step() == "problem"
    assert store.active_slot_for_visit(1)["status"] == "booked"


def test_urgent_keyword_at_detail_step_ends_call_with_safety_script(store, seeded, mongo) -> None:
    runtime = make_runtime(store, mongo)
    driver = Driver(runtime, seeded)
    driver.key("1")
    driver.say("there is smoke coming from the machine")
    reply = driver.last_reply() or ""
    assert "112" in reply and "switch off" in reply
    handoff = driver.open_handoffs()[0]
    assert handoff["priority"] == "urgent"
    assert store.get_visit(1)["status"] == "urgent"
    assert store.active_slot_for_visit(1)["status"] == "held"
    assert driver.visit_id() == 2


def test_unclear_problem_is_reasked_once_then_handed_off(store, seeded, mongo) -> None:
    runtime = make_runtime(store, mongo)
    driver = Driver(runtime, seeded)
    driver.key("1")
    assert driver.step() == "problem"

    driver.say("hmm")  # not usable as a problem -> re-ask once
    assert driver.step() == "problem"
    assert "did not catch that" in driver.prompt["text"]
    assert driver.open_handoffs() == []
    assert store.get_visit(1)["status"] == "confirmed"
    assert store.active_slot_for_visit(1)["status"] == "booked"

    driver.say("uhhh")  # still not usable -> handoff, confirmed booking kept
    handoff = driver.open_handoffs()[-1]
    assert handoff["reason_code"] == "DETAIL_UNCLEAR"
    assert "confirmed booking kept" in handoff["reason"]
    assert store.get_visit(1)["status"] == "needs_human"
    assert store.active_slot_for_visit(1)["status"] == "booked"
    assert driver.visit_id() == 2
    responses = store.call_responses(1)
    assert [r["outcome"] for r in responses][-2:] == ["unclear_detail", "unclear_detail"]


def test_keypad_at_slot_offer_other_than_1_goes_to_human(store, seeded, mongo) -> None:
    runtime = make_runtime(store, mongo)
    for vid in (6, 7, 8):
        store.release_visit(vid, "test setup: freed so the afternoon slot is open")
    driver = Driver(runtime, seeded)
    driver.advance_to_visit(5, before="cancel")
    driver.key("3")
    driver.say("the microwave makes a loud noise")
    driver.say("opposite the park")
    driver.say("after lunch, maybe")
    assert driver.step() == "slot_offer"

    driver.key("2")  # only a clear 1 books; 2 is not a clear yes
    handoff = next(h for h in driver.handoffs if h["visit_id"] == 5)
    assert handoff["reason_code"] == "SLOT_OFFER_NOT_CONFIRMED"
    assert "key 2" in handoff["reason"]
    assert store.get_visit(5)["status"] == "needs_human"
    active = store.active_slot_for_visit(5)
    assert active is not None and active["slot_code"] == "12-14" and active["status"] == "held"


def test_invalid_key_at_contradiction_three_times_holds_for_human(store, seeded, mongo) -> None:
    runtime = make_runtime(store, mongo)
    driver = Driver(runtime, seeded)
    driver.key("1")
    driver.say("I won't be home tomorrow")
    assert driver.step() == "contradiction"
    driver.key("7")
    assert driver.step() == "contradiction"
    assert "7 is not a valid key" in (driver.last_reply() or "")
    assert "cancel the visit or reschedule" in (driver.last_reply() or "")
    driver.key("7")
    assert driver.open_handoffs() == []
    driver.key("7")
    handoff = driver.open_handoffs()[-1]
    assert handoff["reason_code"] == "INVALID_KEYS"
    assert handoff["visit_id"] == 1
    assert store.get_visit(1)["status"] == "needs_human"
    active = store.active_slot_for_visit(1)
    assert active is not None and active["status"] == "held"


def test_fault_statement_labelled_question_is_still_saved_as_problem(
    store, seeded, mongo, monkeypatch
) -> None:
    """Regression for live Gemini: a fault description can carry intent=question."""
    runtime = make_runtime(store, mongo)
    original = runtime.gateway.invoke_with_retry

    def mislabel_questions(schema, messages, **kwargs):
        if schema is Extraction:
            # What gemini-3.5-flash-lite returned before prompt v2 and this guard.
            extraction = Extraction(
                intent=Intent.QUESTION,
                appliance="washing_machine",
                problem="not spinning at all, and there is a loud rattling noise from the drum",
                language="en",
            )
            return extraction, [], 1
        return original(schema, messages, **kwargs)

    monkeypatch.setattr(runtime.gateway, "invoke_with_retry", mislabel_questions)
    driver = Driver(runtime, seeded)
    driver.key("1")
    assert driver.step() == "problem"
    driver.say("The washing machine is not spinning at all, and there is a loud rattling noise.")
    assert store.get_visit(1)["problem"] == (
        "not spinning at all, and there is a loud rattling noise from the drum"
    )
    assert driver.step() == "landmark"
    assert driver.open_handoffs() == []
    assert store.get_visit(1)["status"] == "confirmed"
