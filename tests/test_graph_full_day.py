"""Whole seeded day through the three agents: calls, Decision, review, commit."""

from __future__ import annotations

import pytest

from app.db.postgres import SlotTakenError
from tests.graph_helpers import Driver, make_runtime

RUN_ID = "run-full-day"


def _run_to_review(driver: Driver, store, seeded) -> None:
    """Play the whole seeded day up to the dispatcher review pause."""

    # -- visit 1 Asha (en): keypad confirm with problem and landmark ---------
    assert driver.visit_id() == 1 and driver.step() == "menu"
    driver.key("1")
    assert driver.step() == "problem"
    driver.say("the drum is not spinning")
    assert driver.step() == "landmark"
    driver.say("near the SBI ATM")
    assert driver.step() == "confirm_slot"
    driver.key("1")
    assert store.get_visit(1)["status"] == "confirmed"

    # -- visit 2 Ramesh (en): keypad cancel frees the 10-12 window -----------
    assert driver.visit_id() == 2 and driver.step() == "menu"
    driver.key("2")
    assert store.get_visit(2)["status"] == "cancelled"
    assert store.active_slot_for_visit(2) is None

    # -- visit 3 Sunita (hi): keypad cancel frees 12-14 with Ravi ------------
    assert driver.visit_id() == 3 and driver.step() == "menu"
    driver.key("2")
    assert store.get_visit(3)["status"] == "cancelled"
    assert store.active_slot_for_visit(3) is None

    # -- visit 4 Imran (hinglish): reschedule to vague "shaam" (16-18 full),
    #    offered the open 10-12 alternative tentatively, accepts on key 1 -----
    assert driver.visit_id() == 4 and driver.step() == "menu"
    driver.key("3")
    assert driver.step() == "problem"
    driver.say("AC thanda nahi kar raha")
    assert driver.step() == "landmark"
    driver.say("park ke saamne")
    assert driver.step() == "time_slot"
    driver.say("shaam ko")
    prompt = driver.prompt
    assert prompt["step"] == "slot_offer"
    assert "4 pm to 6 pm full hai" in prompt["text"]
    assert "10 am to 12 pm" in prompt["text"]
    assert prompt["options"][0]["key"] == "1"
    driver.key("1")
    assert store.get_visit(4)["status"] == "confirmed"
    active4 = store.active_slot_for_visit(4)
    assert active4 is not None and active4["slot_code"] == "10-12"
    assert active4["status"] == "booked"

    # -- visit 5 Kavita (en, 12-14): reschedules to full 14-16, is offered the
    #    open 12-14 alternative with another technician, accepts on key 1 -----
    assert driver.visit_id() == 5 and driver.step() == "menu"
    driver.key("3")
    assert driver.step() == "problem"
    driver.say("the microwave makes a weird noise")
    assert driver.step() == "landmark"
    driver.say("near the bus depot")
    assert driver.step() == "time_slot"
    driver.say("2 to 4 pm")
    prompt = driver.prompt
    assert prompt["step"] == "slot_offer"
    assert "2 pm to 4 pm is full tomorrow" in prompt["text"]
    assert "I can offer 12 pm to 2 pm instead" in prompt["text"]
    assert "Press 1 to book 12 pm to 2 pm" in prompt["text"]
    driver.key("1")
    assert store.get_visit(5)["status"] == "confirmed"
    active5 = store.active_slot_for_visit(5)
    assert active5 is not None and active5["slot_code"] == "12-14"
    assert active5["status"] == "booked"

    # -- visit 6 Deepak (hinglish): keypad confirm with details ---------------
    assert driver.visit_id() == 6 and driver.step() == "menu"
    driver.key("1")
    assert driver.step() == "problem"
    driver.say("washing machine se paani leak ho raha hai")
    assert driver.step() == "landmark"
    driver.say("school ke paas")
    assert driver.step() == "confirm_slot"
    driver.key("1")
    assert store.get_visit(6)["status"] == "confirmed"

    # -- visit 7 Farida (hi): speech confirm with details ---------------------
    assert driver.visit_id() == 7 and driver.step() == "menu"
    driver.say("haan")
    driver.say("geyser garam nahi hota")
    driver.say("chauk ke paas")
    assert driver.step() == "confirm_slot"
    driver.say("haan")
    assert store.get_visit(7)["status"] == "confirmed"

    # -- visit 8 Arjun (en): cancels by speech, frees 14-16 with Anita --------
    assert driver.visit_id() == 8 and driver.step() == "menu"
    driver.say("please cancel the visit")
    assert store.get_visit(8)["status"] == "cancelled"

    # -- visit 9 Neha (hinglish): no answer twice -> retry, handoff, held -----
    assert driver.visit_id() == 9 and driver.step() == "menu"
    driver.no_answer()
    assert driver.visit_id() == 9 and driver.prompt["attempt"] == 2
    driver.no_answer()
    visit9 = store.get_visit(9)
    assert visit9["status"] == "needs_human"
    assert store.active_slot_for_visit(9)["status"] == "held"

    # -- visit 10 Meera: do-not-call, skipped before dialling ----------------
    # Decision then offers the freed 14-16 slot to Pooja (priority 1).

    # -- visit 11 Pooja (hinglish, offer): accepts, then gives details --------
    assert driver.visit_id() == 11 and driver.step() == "offer_menu"
    assert driver.prompt["purpose"] == "offer"
    driver.key("1")
    assert driver.step() == "problem"
    driver.say("washing machine se paani tapak raha hai")
    assert driver.step() == "landmark"
    driver.say("nadi kinare wale mandir ke paas")
    assert driver.prompt is not None and driver.prompt["visit_id"] == 12
    assert store.get_visit(11)["status"] == "confirmed"
    assert store.active_slot_for_visit(11)["slot_code"] == "14-16"

    # -- visit 12 Vikram (hi, offer 12-14): declines --------------------------
    assert driver.visit_id() == 12 and driver.step() == "offer_menu"
    driver.key("2")
    assert store.get_visit(12)["status"] == "declined"
    assert store.active_slot_for_visit(12) is None

    # -- visit 13 Sneha (en, offer 12-14): wants a different time -> human ----
    assert driver.visit_id() == 13 and driver.step() == "offer_menu"
    driver.key("3")
    assert store.get_visit(13)["status"] == "needs_human"
    active13 = store.active_slot_for_visit(13)
    assert (
        active13 is not None and active13["slot_code"] == "12-14" and active13["status"] == "held"
    )
    assert active13["technician_id"] == 2  # Suresh's freed 12-14 window

    # -- visit 14 Mohan (hi, offer 14-16): accepts and gives details ----------
    assert driver.visit_id() == 14 and driver.step() == "offer_menu"
    driver.key("1")
    assert driver.step() == "problem"
    driver.say("fridge thanda nahi hota")
    assert driver.step() == "landmark"
    driver.say("bus stand ke paas")
    assert store.get_visit(14)["status"] == "confirmed"
    active14 = store.active_slot_for_visit(14)
    assert active14 is not None and active14["slot_code"] == "12-14"

    # -- Decision finishes: review pause with the three open cases ------------
    prompt = driver.prompt
    assert prompt is not None and prompt["kind"] == "review"
    assert prompt["turn_id"] == f"{driver.run_id}:review:1"
    assert {h["visit_id"] for h in prompt["handoffs"]} == {9, 10, 13}
    assert all(h["status"] == "open" for h in prompt["handoffs"])

    # Nothing is committed yet while the dispatcher has not reviewed.
    assert driver.state.get("decision_complete") is True
    assert driver.state.get("review_done") is False
    assert driver.state.get("schedule") is None


def _review_actions() -> list[dict[str, object]]:
    return [
        {"visit_id": 9, "action": "keep_held", "note": "call again in the morning"},
        {"visit_id": 10, "action": "cancel", "note": "do-not-call customer; confirmed"},
        {
            "visit_id": 13,
            "action": "assign",
            "technician_id": 2,
            "slot": "12-14",
            "note": "callback confirmed 12-14 with Suresh",
        },
    ]


def test_full_seeded_day_reaches_review_and_commits(store, seeded, mongo) -> None:
    runtime = make_runtime(store, mongo)
    driver = Driver(runtime, seeded, run_id=RUN_ID)
    _run_to_review(driver, store, seeded)

    driver.review(_review_actions())

    # -- commit finished the graph; the schedule board is in the final state --
    assert driver.interrupted is False
    final = driver.state
    assert final["phase"] == "done"
    assert final["decision_complete"] is True
    assert final["review_done"] is True
    assert "Day committed" in (driver.last_reply() or "")

    board = final["schedule"]
    assert board["summary"] == {"booked": 8, "held": 1, "open": 1, "capacity": 10}
    summary_rows = {
        (row["technician_id"], row["slot_code"]): row for row in store.schedule_rows(seeded)
    }
    # Every active row is one visit on one technician and slot: no double booking.
    assert len(summary_rows) == 9
    assert store.active_slot_for_visit(9)["status"] == "held"
    assert store.get_visit(9)["status"] == "needs_human"
    assert store.get_visit(10)["status"] == "cancelled"
    assert store.active_slot_for_visit(10) is None
    assert store.get_visit(13)["status"] == "confirmed"
    assert store.active_slot_for_visit(13)["status"] == "booked"

    # -- waiting list outcomes -------------------------------------------------
    with store.pool.connection() as conn:
        waiting_rows = conn.execute(
            "SELECT visit_id, status FROM waiting_list ORDER BY visit_id"
        ).fetchall()
    waiting = {int(row["visit_id"]): row["status"] for row in waiting_rows}
    assert waiting == {11: "placed", 12: "declined", 13: "closed", 14: "placed"}

    # -- per-visit call results -------------------------------------------------
    results = final["results"]
    assert results == {
        "1": "confirmed",
        "2": "cancelled",
        "3": "cancelled",
        "4": "confirmed",
        "5": "confirmed",
        "6": "confirmed",
        "7": "confirmed",
        "8": "cancelled",
        "9": "no_answer",
        "10": "skipped_dnc",
    }
    assert final["offer_results"] == {
        "11": "confirmed",
        "12": "declined",
        "13": "offer_different_time",
        "14": "confirmed",
    }

    # -- handoffs: three from the calls + Meera, all resolved at review --------
    codes = [h["reason_code"] for h in final["handoffs"]]
    assert codes.count("DO_NOT_CALL_SKIPPED") == 1
    assert "NO_ANSWER" in codes
    assert "OFFER_DIFFERENT_TIME" in codes
    assert all(h["status"] == "resolved" for h in final["handoffs"])
    resolved = {h["visit_id"]: h for h in final["handoffs"] if h["visit_id"] != 10}
    assert resolved[9]["resolution"] == "keep_held"
    assert resolved[13]["resolution"] == "assign"
    assert "call again in the morning" in resolved[9]["resolution_note"]

    # -- log is the visible decision trail --------------------------------------
    decisions = [entry["decision"] for entry in final["log"]]
    for expected in (
        "start_call",
        "confirm_visit",
        "cancel_visit",
        "start_reschedule",
        "offer_alternative_slot",
        "handoff_no_answer",
        "skip_do_not_call",
        "offer_waiting_list",
        "day_planned",
        "review_submitted",
        "commit_schedule",
    ):
        assert expected in decisions, expected
    agents = {entry["agent"] for entry in final["log"]}
    assert {"calling", "detail", "decision", "review"} <= agents
    assert all("\n" not in entry["reason"] for entry in final["log"])

    # -- Mongo mirrors transcripts, extractions and decisions -------------------
    # Visits 1-9 were called (Meera was skipped before dialling) plus 4 offers.
    transcripts = mongo.transcripts_for_run(RUN_ID)
    assert len(transcripts) == 13
    assert 10 not in {int(t["visit_id"]) for t in transcripts}
    by_visit = {int(t["visit_id"]): t for t in transcripts}
    assert by_visit[1]["outcome"] == "confirmed"
    assert by_visit[9]["outcome"] == "no_answer"
    assert by_visit[11]["purpose"] == "offer"
    assert mongo.extractions_for_run(RUN_ID)
    assert mongo.decisions_for_run(RUN_ID)
    assert mongo.handed_off_decisions(run_id=RUN_ID)
    assert mongo.write_failures == 0

    # -- the database still refuses a double booking ----------------------------
    with pytest.raises(SlotTakenError):
        store.book_slot(
            2,
            seeded,
            1,
            "10-12",
            "must not be allowed: Ravi 10-12 is booked by visit 1",
        )


def test_review_conflict_rolls_back_and_keeps_review_open(store, seeded, mongo) -> None:
    runtime = make_runtime(store, mongo)
    driver = Driver(runtime, seeded, run_id=f"{RUN_ID}-conflict")
    _run_to_review(driver, store, seeded)

    # Ravi 10-12 is already booked by visit 1; assigning Sneha there conflicts.
    bad = [
        {"visit_id": 13, "action": "assign", "technician_id": 1, "slot": "10-12"},
        {"visit_id": 10, "action": "cancel"},
    ]
    driver.review(bad)
    assert driver.state["review_done"] is False
    conflicts = driver.state["review_conflict"]
    assert conflicts[0]["code"] == "SLOT_TAKEN"
    assert conflicts[0]["visit_id"] == 13
    # Nothing from the conflicting batch was applied.
    assert store.get_visit(10)["status"] == "do_not_call"
    assert store.get_visit(13)["status"] == "needs_human"
    active13 = store.active_slot_for_visit(13)
    assert active13 is not None and active13["slot_code"] == "12-14"
    assert active13["status"] == "held"

    # The review pause is still open and now carries the conflict details.
    prompt = driver.prompt
    assert prompt is not None and prompt["kind"] == "review"
    assert prompt["turn_id"] == f"{driver.run_id}:review:2"
    assert prompt["error"]["code"] == "REVIEW_CONFLICT"
    assert prompt["error"]["details"][0]["code"] == "SLOT_TAKEN"
    assert all(h["status"] == "open" for h in prompt["handoffs"])
    assert any(entry["decision"] == "review_conflict" for entry in driver.log)

    # Retrying with a valid action list resolves the review and commits.
    driver.review(_review_actions())
    assert driver.interrupted is False
    assert driver.state["phase"] == "done"
    assert driver.state["schedule"]["summary"]["booked"] == 8
    assert driver.state["review_conflict"] == []
    assert all(h["status"] == "resolved" for h in driver.state["handoffs"])
