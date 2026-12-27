"""Smoke test of the first call in the seeded day."""

from __future__ import annotations

from tests.graph_helpers import Driver, make_runtime


def test_first_call_confirm_flow(store, seeded, mongo) -> None:
    runtime = make_runtime(store, mongo)
    driver = Driver(runtime, seeded)
    prompt = driver.prompt
    assert prompt is not None
    assert prompt["kind"] == "input"
    assert prompt["visit_id"] == 1
    assert prompt["customer_name"] == "Asha Verma"
    assert "Press 1 to confirm" in prompt["text"]

    driver.key("1")
    assert driver.last_reply() and "confirmed" in driver.last_reply()
    assert store.get_visit(1)["status"] == "confirmed"
    assert driver.prompt is not None
    assert driver.prompt["step"] == "problem"

    driver.say("the drum is not spinning")
    assert driver.prompt["step"] == "landmark"
    assert store.get_visit(1)["problem"] == "the drum is not spinning"

    driver.say("near SBI ATM")
    assert driver.prompt["step"] == "confirm_slot"
    assert store.get_visit(1)["landmark"] == "near SBI ATM"

    driver.key("1")
    assert "confirmed" in (driver.last_reply() or "")
    assert driver.prompt is not None and driver.prompt["visit_id"] == 2
    assert driver.call is not None and driver.call["visit_id"] == 2
    transcript = mongo.get_transcript("run-test:call:1")
    assert transcript is not None and transcript["outcome"] == "confirmed"
