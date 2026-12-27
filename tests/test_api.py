"""API tests against real PostgreSQL and MongoDB through FastAPI's TestClient.

The offline fake model and hash embeddings are used, so no network or API key
is needed. ``create_app`` is given test settings; its lifespan starts the real
Postgres checkpointer, graph, store and Mongo client.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import date, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pymongo import MongoClient

from app.config import Settings
from app.domain.schemas import RunStatus
from app.main import create_app
from tests.conftest import TEST_DAY

ERROR_KEYS = {"code", "message"}


@pytest.fixture
def api_settings(store, _mongo_server: str) -> Settings:
    return Settings(
        llm_backend="fake",
        embedding_backend="hash",
        llm_fault="none",
        postgres_dsn=store.dsn,
        mongo_uri=_mongo_server,
        mongo_db=f"shramii_api_{uuid.uuid4().hex[:8]}",
        max_speech_chars=500,
    )


@pytest.fixture
def client(api_settings: Settings, seeded: date) -> Iterator[TestClient]:
    app = create_app(api_settings)
    with TestClient(app) as test_client:
        yield test_client
    MongoClient(api_settings.mongo_uri).drop_database(api_settings.mongo_db)


def _start(client: TestClient, visit_date: date = TEST_DAY) -> dict[str, Any]:
    response = client.post("/api/runs", json={"visit_date": visit_date.isoformat()})
    assert response.status_code == 201, response.text
    return response.json()


def _send(
    client: TestClient,
    run: dict[str, Any],
    type_: str,
    value: str | None = None,
    *,
    turn_id: str | None = None,
) -> dict[str, Any]:
    prompt = run.get("prompt") or {}
    body: dict[str, Any] = {
        "turn_id": turn_id if turn_id is not None else prompt["turn_id"],
        "type": type_,
    }
    if value is not None:
        body["value"] = value
    response = client.post(f"/api/runs/{run['run_id']}/input", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def _assert_error(response, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    body = response.json()
    assert ERROR_KEYS <= set(body), body
    assert body["code"] == code, body
    assert isinstance(body["message"], str) and body["message"]
    return body


# ---------------------------------------------------------------------------
# Starting, reading and active-run rule
# ---------------------------------------------------------------------------


def test_start_run_returns_first_prompt_and_blocks_second_active_run(
    client: TestClient,
) -> None:
    run = _start(client)
    assert run["run_id"].startswith(f"run-{TEST_DAY.strftime('%Y%m%d')}-")
    assert run["visit_date"] == TEST_DAY.isoformat()
    assert run["status"] == RunStatus.AWAITING_INPUT.value
    prompt = run["prompt"]
    assert prompt["kind"] == "input"
    assert prompt["step"] == "menu"
    assert prompt["visit_id"] == 1
    assert prompt["customer_name"] == "Asha Verma"
    assert [option["key"] for option in prompt["options"]] == ["1", "2", "3"]
    assert "Press 1 to confirm" in prompt["text"]
    assert prompt["turn_id"].startswith(f"{run['run_id']}:call:1:")
    assert run["progress"] == {
        "total": 10,
        "called": 0,
        "remaining": 10,
        "confirmed": 0,
        "cancelled": 0,
        "handoffs_open": 0,
    }

    second = client.post("/api/runs", json={"visit_date": TEST_DAY.isoformat()})
    body = _assert_error(second, 409, "ACTIVE_RUN_EXISTS")
    assert body["details"]["run_id"] == run["run_id"]

    fetched = client.get(f"/api/runs/{run['run_id']}")
    assert fetched.status_code == 200
    assert fetched.json()["prompt"]["turn_id"] == prompt["turn_id"]

    missing = client.get("/api/runs/run-does-not-exist")
    _assert_error(missing, 404, "RUN_NOT_FOUND")


def test_start_run_without_body_uses_tomorrow_and_seeds_it(client: TestClient) -> None:
    response = client.post("/api/runs")
    assert response.status_code == 201, response.text
    run = response.json()
    tomorrow = date.today() + timedelta(days=1)
    assert run["visit_date"] == tomorrow.isoformat()
    assert run["status"] == RunStatus.AWAITING_INPUT.value
    assert run["prompt"]["step"] == "menu"
    assert run["prompt"]["customer_name"] == "Asha Verma"
    assert run["progress"]["total"] == 10


# ---------------------------------------------------------------------------
# Input validation, stale turns, wrong keys
# ---------------------------------------------------------------------------


def test_input_validation_and_stale_turn_do_not_advance_the_run(
    client: TestClient,
) -> None:
    run = _start(client)
    run_id = run["run_id"]
    first_turn = run["prompt"]["turn_id"]
    url = f"/api/runs/{run_id}/input"

    # Stale turn id is rejected before anything is recorded.
    stale = client.post(url, json={"turn_id": "stale-turn", "type": "dtmf", "value": "1"})
    body = _assert_error(stale, 409, "STALE_TURN")
    assert body["details"]["expected_turn_id"] == first_turn
    assert body["details"]["received_turn_id"] == "stale-turn"

    # Invalid inputs are 422 and leave the awaited prompt untouched.
    invalid_bodies = [
        {"turn_id": first_turn, "type": "dtmf", "value": "12"},
        {"turn_id": first_turn, "type": "dtmf", "value": "x"},
        {"turn_id": first_turn, "type": "dtmf"},
        {"turn_id": first_turn, "type": "speech", "value": "   "},
        {"turn_id": first_turn, "type": "speech", "value": "a" * 501},
        {"turn_id": first_turn, "type": "no_answer", "value": 5},
        {"turn_id": "", "type": "dtmf", "value": "1"},
        {"turn_id": first_turn, "type": "sms", "value": "1"},
        {"turn_id": first_turn, "type": "dtmf", "value": "1", "extra": True},
    ]
    for invalid in invalid_bodies:
        response = client.post(url, json=invalid)
        body = _assert_error(response, 422, response.json().get("code", "UNKNOWN"))
        assert body["code"] in {"INVALID_INPUT", "VALIDATION_ERROR"}, body
        assert body["message"]

    unchanged = client.get(f"/api/runs/{run_id}").json()
    assert unchanged["prompt"]["turn_id"] == first_turn
    assert unchanged["status"] == RunStatus.AWAITING_INPUT.value

    # Speech at the limit is accepted and treated as a speech answer; the
    # keyword guard sees no urgency/opt-out, and the speech is read by the model.
    speech = _send(client, run, "speech", "a" * 500)
    assert speech["status"] == RunStatus.AWAITING_INPUT.value
    assert speech["prompt"]["turn_id"] != first_turn
    assert speech["prompt"]["step"] == "menu"

    # Double click with the old turn is a stale turn now.
    double = client.post(url, json={"turn_id": first_turn, "type": "dtmf", "value": "1"})
    _assert_error(double, 409, "STALE_TURN")


def test_wrong_key_is_valid_input_and_is_recorded(
    client: TestClient, store
) -> None:
    run = _start(client)
    for _ in range(2):
        run = _send(client, run, "dtmf", "7")
        assert "7 is not a valid key" in run["reply"]
        assert run["prompt"]["step"] == "menu"
        assert run["status"] == RunStatus.AWAITING_INPUT.value
    run = _send(client, run, "dtmf", "7")
    assert "person from our team" in run["reply"]
    assert run["prompt"]["visit_id"] == 2
    assert run["prompt"]["step"] == "menu"

    outcomes = [row["outcome"] for row in store.call_responses(1)]
    assert outcomes == ["invalid_key", "invalid_key", "invalid_key"]
    assert run["handoffs"][0]["reason_code"] == "INVALID_KEYS"
    assert run["handoffs"][0]["status"] == "open"
    assert run["handoffs"][0]["priority"] == "normal"
    assert run["progress"]["handoffs_open"] == 1
    assert len(run["alerts"]) == 1
    # The slot is kept on hold for the human.
    slot = store.active_slot_for_visit(1)
    assert slot is not None and slot["status"] == "held"
    assert store.get_visit(1)["status"] == "needs_human"


def test_no_answer_is_accepted_and_recorded(client: TestClient, store) -> None:
    run = _start(client)
    run = _send(client, run, "no_answer")
    # First no-answer logs and retries once (attempt 2 of the same visit).
    assert run["prompt"]["visit_id"] == 1
    assert run["prompt"]["attempt"] == 2
    assert run["prompt"]["step"] == "menu"
    assert run["call"]["turns"][-1]["text"] == "No answer on attempt 1. Retrying once."
    outcomes = [row["outcome"] for row in store.call_responses(1)]
    assert outcomes == ["no_answer"]
    run = _send(client, run, "no_answer")
    assert run["prompt"]["visit_id"] == 2
    handoff = run["handoffs"][0]
    assert handoff["reason_code"] == "NO_ANSWER"
    assert store.get_visit(1)["status"] == "needs_human"
    outcome_names = [row["outcome"] for row in store.call_responses(1)]
    assert outcome_names == ["no_answer", "no_answer"]
    assert run["prompt"]["visit_id"] == 2


# ---------------------------------------------------------------------------
# Validation errors and error shape
# ---------------------------------------------------------------------------


def test_validation_errors_use_the_shared_shape(client: TestClient) -> None:
    bad_date = client.post("/api/runs", json={"visit_date": "not-a-date"})
    body = _assert_error(bad_date, 422, "VALIDATION_ERROR")
    assert body["details"]
    extra = client.post("/api/runs", json={"visit_date": TEST_DAY.isoformat(), "x": 1})
    _assert_error(extra, 422, "VALIDATION_ERROR")

    missing_date = client.get("/api/schedule")
    _assert_error(missing_date, 422, "VALIDATION_ERROR")
    bad_query = client.get("/api/schedule?date=2026-13-40")
    _assert_error(bad_query, 422, "VALIDATION_ERROR")
    missing_esc = client.get("/api/escalations")
    _assert_error(missing_esc, 422, "VALIDATION_ERROR")

    unknown_route = client.get("/api/nope")
    body = _assert_error(unknown_route, 404, "NOT_FOUND")
    assert set(body) == ERROR_KEYS
    wrong_method = client.delete("/api/runs/anything")
    _assert_error(wrong_method, 405, "METHOD_NOT_ALLOWED")


def test_schedule_and_escalations_queries_on_an_empty_date(client: TestClient) -> None:
    empty_day = TEST_DAY + timedelta(days=5)
    schedule = client.get(f"/api/schedule?date={empty_day.isoformat()}")
    assert schedule.status_code == 200, schedule.text
    board = schedule.json()
    assert board["date"] == empty_day.isoformat()
    assert board["technicians"] == []
    assert board["rows"] == []
    assert board["summary"] == {"capacity": 0, "booked": 0, "held": 0, "open": 0}

    escalations = client.get(f"/api/escalations?date={empty_day.isoformat()}")
    assert escalations.status_code == 200
    body = escalations.json()
    assert body == {"date": empty_day.isoformat(), "run_id": None, "escalations": []}

    # Seeded day before any run: the required schedule query shows capacity
    # with every visit's held reservation grouped per technician.
    seeded_board = client.get(f"/api/schedule?date={TEST_DAY.isoformat()}").json()
    assert len(seeded_board["technicians"]) == 3
    assert seeded_board["summary"] == {"capacity": 10, "booked": 0, "held": 10, "open": 0}
    assert [len(t["slots"]) for t in seeded_board["technicians"]] == [4, 3, 3]


def test_health_reports_both_databases_and_the_fake_model(client: TestClient) -> None:
    response = client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["postgres"] is True
    assert body["mongo"] is True
    assert body["model"]["backend"] == "fake"
    assert body["model"]["model"] == "fake-deterministic"
    assert body["faq"]["embedding_backend"] == "hash"


# ---------------------------------------------------------------------------
# Full day through the API: review conflict, retry, commit, new run
# ---------------------------------------------------------------------------


def test_full_day_review_conflict_then_commit_and_new_run(
    client: TestClient, store
) -> None:
    run = _start(client)
    run_id = run["run_id"]

    # Drive all calls through HTTP: visit 1 keys 7 three times (handoff, slot
    # held), visit 2 confirms with details, visits 3-10 cancel, waiting-list
    # offer calls decline, then the run pauses at review.
    while run["status"] == RunStatus.AWAITING_INPUT.value:
        prompt = run["prompt"]
        visit_id = prompt.get("visit_id")
        if prompt.get("purpose") == "offer":
            run = _send(client, run, "dtmf", "2")
        elif visit_id == 1:
            assert prompt["step"] == "menu"
            run = _send(client, run, "dtmf", "7")
        elif visit_id == 2:
            step = prompt["step"]
            if step == "menu":
                run = _send(client, run, "dtmf", "1")
            elif step == "problem":
                run = _send(client, run, "speech", "fridge is making noise")
            elif step == "landmark":
                run = _send(client, run, "speech", "near the temple")
            elif step == "confirm_slot":
                run = _send(client, run, "dtmf", "1")
            else:  # pragma: no cover - would be a flow bug
                raise AssertionError(f"unexpected step for visit 2: {prompt}")
        elif visit_id in range(3, 11):
            assert prompt["step"] == "menu"
            run = _send(client, run, "dtmf", "2")
        else:  # pragma: no cover - would be a flow bug
            raise AssertionError(f"unexpected prompt: {prompt}")

    assert run["status"] == RunStatus.AWAITING_REVIEW.value
    review_prompt = run["prompt"]
    assert review_prompt["kind"] == "review"
    assert review_prompt["step"] == "review"
    # Visit 1 failed 3 invalid keys; visit 10 (Meera) is on the do-not-call
    # list and was skipped before dialling. Both are normal-priority handoffs.
    assert [h["visit_id"] for h in review_prompt["handoffs"]] == [1, 10]
    assert [h["reason_code"] for h in review_prompt["handoffs"]] == [
        "INVALID_KEYS",
        "DO_NOT_CALL_SKIPPED",
    ]
    assert all(h["priority"] == "normal" for h in review_prompt["handoffs"])
    assert run["call"] is None or run["call"]["active"] is False

    # Input is refused while the run awaits review.
    refused = client.post(
        f"/api/runs/{run_id}/input",
        json={"turn_id": review_prompt["turn_id"], "type": "dtmf", "value": "1"},
    )
    _assert_error(refused, 409, "RUN_AWAITING_REVIEW")

    first_visit = client.get(f"/api/runs/{run_id}").json()
    assert first_visit["status"] == RunStatus.AWAITING_REVIEW.value
    assert first_visit["progress"]["called"] == 10

    # A review action that takes visit 2's booked slot is rejected atomically.
    conflict = client.post(
        f"/api/runs/{run_id}/review",
        json={
            "actions": [
                {
                    "visit_id": 1,
                    "action": "assign",
                    "technician_id": 2,
                    "slot": "10-12",
                    "note": "try to double book",
                }
            ]
        },
    )
    body = _assert_error(conflict, 409, "REVIEW_CONFLICT")
    assert body["details"][0]["code"] == "SLOT_TAKEN"
    assert body["details"][0]["visit_id"] == 1
    assert "taken" in body["message"].lower()

    # Nothing changed in PostgreSQL and the run paused again with a new turn id.
    visit1_slot = store.active_slot_for_visit(1)
    visit2_slot = store.active_slot_for_visit(2)
    assert visit1_slot is not None and visit1_slot["status"] == "held"
    assert visit1_slot["technician_id"] == 1
    assert visit2_slot is not None and visit2_slot["status"] == "booked"
    assert visit2_slot["technician_id"] == 2
    after_conflict = client.get(f"/api/runs/{run_id}").json()
    assert after_conflict["status"] == RunStatus.AWAITING_REVIEW.value
    assert after_conflict["prompt"]["turn_id"] != review_prompt["turn_id"]
    assert after_conflict["prompt"]["error"]["code"] == "REVIEW_CONFLICT"
    assert any(
        entry["decision"] == "review_conflict"
        for entry in after_conflict["log"]
    )

    # Invalid review bodies are 422 before touching the graph.
    for bad in (
        {"actions": [{"visit_id": 1, "action": "assign", "technician_id": 2}]},
        {"actions": [{"visit_id": 1, "action": "assign", "slot": "10-12"}]},
        {"actions": [{"visit_id": 1, "action": "cancel", "technician_id": 2}]},
        {"actions": [{"visit_id": 1, "action": "assign", "technician_id": 2, "slot": "9-11"}]},
        {"actions": [{"visit_id": 1, "action": "keep_held", "note": "x" * 301}]},
    ):
        response = client.post(f"/api/runs/{run_id}/review", json=bad)
        _assert_error(response, 422, "VALIDATION_ERROR")

    # A valid review keeps visit 1 held with a note, clears the queue, commits.
    resolved = client.post(
        f"/api/runs/{run_id}/review",
        json={
            "actions": [
                {"visit_id": 1, "action": "keep_held", "note": "call back tomorrow morning"}
            ]
        },
    )
    assert resolved.status_code == 200, resolved.text
    done = resolved.json()
    assert done["status"] == RunStatus.COMPLETED.value
    assert done["prompt"] is None
    assert done["reply"].startswith("Day committed:")
    assert "1 booked, 2 held" in done["reply"]
    assert done["schedule"]["summary"] == {
        "capacity": 10,
        "booked": 1,
        "held": 2,
        "open": 7,
    }
    assert done["progress"]["handoffs_open"] == 0
    assert len(done["handoffs"]) == 2
    handoff = next(item for item in done["handoffs"] if item["visit_id"] == 1)
    assert handoff["status"] == "resolved"
    assert handoff["resolution"] == "keep_held"
    assert handoff["resolution_note"] == "call back tomorrow morning"
    dnc_handoff = next(item for item in done["handoffs"] if item["visit_id"] == 10)
    assert dnc_handoff["status"] == "resolved"
    assert dnc_handoff["resolution"] == "reviewed"
    decisions = [entry["decision"] for entry in done["log"]]
    assert "review_keep_held" in decisions
    assert "review_submitted" in decisions
    assert "commit_schedule" in decisions

    # Both databases agree on the committed day.
    board = client.get(f"/api/schedule?date={TEST_DAY.isoformat()}").json()
    assert board["summary"] == {"capacity": 10, "booked": 1, "held": 2, "open": 7}
    active_visits = sorted(row["visit_id"] for row in board["rows"])
    assert active_visits == [1, 2, 10]
    assert len({(row["technician_id"], row["slot_code"]) for row in board["rows"]}) == 3
    # Visit 10 (do-not-call, skipped before dialling) kept its slot on hold.
    assert store.get_visit(10)["status"] == "do_not_call"
    assert store.active_slot_for_visit(10)["status"] == "held"

    escalations = client.get(f"/api/escalations?date={TEST_DAY.isoformat()}").json()
    assert escalations["run_id"] == run_id
    assert [item["visit_id"] for item in escalations["escalations"]] == [1, 10]
    assert all(item["status"] == "resolved" for item in escalations["escalations"])
    assert "invalid" in escalations["escalations"][0]["reason"].lower()
    assert "do-not-call" in escalations["escalations"][1]["reason"].lower()

    # Double submit / late input are clean 409s, not repeated side effects.
    _assert_error(
        client.post(
            f"/api/runs/{run_id}/review",
            json={"actions": [{"visit_id": 1, "action": "keep_held"}]},
        ),
        409,
        "RUN_NOT_AWAITING_REVIEW",
    )
    _assert_error(
        client.post(
            f"/api/runs/{run_id}/input",
            json={"turn_id": after_conflict["prompt"]["turn_id"], "type": "dtmf", "value": "1"},
        ),
        409,
        "RUN_NOT_AWAITING_INPUT",
    )
    _assert_error(
        client.post(
            f"/api/runs/{run_id}/review",
            json={
                "actions": [
                    {
                        "visit_id": 1,
                        "action": "assign",
                        "technician_id": 1,
                        "slot": "9-11",
                    }
                ]
            },
        ),
        422,
        "VALIDATION_ERROR",
    )

    # After commit a new run is allowed; an empty date is seeded automatically.
    next_day = TEST_DAY + timedelta(days=1)
    second_run = _start(client, next_day)
    assert second_run["run_id"] != run_id
    assert second_run["status"] == RunStatus.AWAITING_INPUT.value
    assert second_run["prompt"]["customer_name"] == "Asha Verma"
    assert second_run["visit_date"] == next_day.isoformat()
    assert second_run["progress"]["total"] == 10
    assert client.get(f"/api/runs/{run_id}").json()["status"] == RunStatus.COMPLETED.value


def test_day_with_no_open_handoffs_commits_directly_without_a_review_pause(
    client: TestClient, store
) -> None:
    # Make every customer reachable (no do-not-call skips) and have everyone
    # confirm, so the day finishes with an empty human queue.
    with store.pool.connection() as conn:
        conn.execute("UPDATE customers SET do_not_call = FALSE")

    run = _start(client)
    while run["status"] == RunStatus.AWAITING_INPUT.value:
        prompt = run["prompt"]
        assert prompt["visit_id"] in range(1, 11)
        step = prompt["step"]
        if step == "menu":
            run = _send(client, run, "dtmf", "1")
        elif step == "problem":
            run = _send(client, run, "speech", "it is not working properly")
        elif step == "landmark":
            run = _send(client, run, "speech", "near the main market")
        elif step == "confirm_slot":
            run = _send(client, run, "dtmf", "1")
        else:  # pragma: no cover - would be a flow bug
            raise AssertionError(f"unexpected step: {prompt}")

    # Nothing needs a human, so there is no review pause: Decision commits
    # the day straight away.
    assert run["status"] == RunStatus.COMPLETED.value
    assert run["prompt"] is None
    assert run["handoffs"] == []
    assert run["schedule"]["summary"] == {
        "capacity": 10,
        "booked": 10,
        "held": 0,
        "open": 0,
    }
    assert "0 open handoff(s) left" in run["reply"]

    # The review endpoint stays closed; the run already committed.
    response = client.post(
        f"/api/runs/{run['run_id']}/review", json={"actions": []}
    )
    _assert_error(response, 409, "RUN_NOT_AWAITING_REVIEW")

    # One run per visit date: the committed day cannot be dialled again.
    again = client.post("/api/runs", json={"visit_date": TEST_DAY.isoformat()})
    body = _assert_error(again, 409, "RUN_ALREADY_COMMITTED")
    assert body["details"]["run_id"] == run["run_id"]
    assert body["details"]["visit_date"] == TEST_DAY.isoformat()
