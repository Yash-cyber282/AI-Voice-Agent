"""Run the eight required test cases from ``data/scenarios.yaml``.

Every scenario gets a fresh seeded day in real PostgreSQL (schema reset +
migrations + seed) and a fresh MongoDB database. The graph is driven through
its public interrupt/resume protocol with the offline deterministic fake model
(``LLM_BACKEND=fake``) and hash embeddings, so the whole run needs no API key
and no network.

Usage:
    python -m scripts.run_scenarios                  # tomorrow, write docs/test_results.md
    python -m scripts.run_scenarios --date 2026-12-28
    python -m scripts.run_scenarios --only case_4_tentative_preference

Output:
    docs/test_results.md   pass/fail table, conversation transcripts, DB and
                           decision evidence for each case, JSONL check.
Exit code 0 only when every scenario and the JSONL validation pass.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.config import DATA_DIR, PROJECT_ROOT, Settings, get_settings
from app.db.mongo import MongoStore
from app.db.postgres import PostgresStore
from app.domain.scheduler import build_schedule_board
from app.domain.schemas import Extraction
from app.graph import Runtime, build_graph, new_initial_state
from app.graph.state import handoffs_urgent_first
from app.llm.model import ModelGateway
from app.rag.faq import FaqService
from scripts.seed import seed_day

SCENARIOS_PATH = DATA_DIR / "scenarios.yaml"
FINETUNE_PATH = DATA_DIR / "finetune.jsonl"
RESULTS_PATH = PROJECT_ROOT / "docs" / "test_results.md"


class ScenarioError(Exception):
    """A scenario script could not be followed."""


# ---------------------------------------------------------------------------
# Driving the graph exactly like the API layer will
# ---------------------------------------------------------------------------


class DayDriver:
    """Start a day run and resume each interrupt with one customer input."""

    def __init__(self, runtime: Runtime, visit_date: date, *, run_id: str) -> None:
        self.run_id = run_id
        self.graph = build_graph(runtime, checkpointer=InMemorySaver())
        self.config = {"configurable": {"thread_id": run_id}}
        self.result: dict[str, Any] = self.graph.invoke(
            new_initial_state(run_id, visit_date.isoformat()), self.config
        )

    @property
    def prompt(self) -> dict[str, Any] | None:
        interrupts = self.result.get("__interrupt__")
        if not interrupts:
            return None
        return dict(interrupts[0].value)

    @property
    def state(self) -> dict[str, Any]:
        return self.result

    @property
    def log(self) -> list[dict[str, Any]]:
        return self.result.get("log", [])

    @property
    def handoffs(self) -> list[dict[str, Any]]:
        return self.result.get("handoffs", [])

    def open_handoffs(self) -> list[dict[str, Any]]:
        return [h for h in self.handoffs if h.get("status") == "open"]

    def last_reply(self) -> str | None:
        return self.result.get("reply")

    def step(self) -> str | None:
        prompt = self.prompt
        return prompt.get("step") if prompt else None

    def visit_id(self) -> int | None:
        prompt = self.prompt
        return prompt.get("visit_id") if prompt else None

    def resume(self, value: dict[str, Any]) -> dict[str, Any]:
        self.result = self.graph.invoke(Command(resume=value), self.config)
        return self.result

    def key(self, value: str) -> dict[str, Any]:
        return self.resume({"type": "dtmf", "value": value})

    def say(self, text: str) -> dict[str, Any]:
        return self.resume({"type": "speech", "value": text})

    def no_answer(self) -> dict[str, Any]:
        return self.resume({"type": "no_answer"})

    def review(self, actions: list[dict[str, Any]]) -> dict[str, Any]:
        return self.resume({"actions": actions})

    def advance_to_visit(self, target: int, *, before: str = "cancel") -> None:
        """Process earlier visits until ``target`` is being called."""
        while True:
            prompt = self.prompt
            if prompt is None:
                raise ScenarioError(f"day ended before reaching visit {target}")
            if prompt.get("kind") == "review":
                raise ScenarioError(f"reached review before visit {target}")
            if prompt.get("visit_id") == target:
                return
            if prompt.get("step") not in ("menu", "offer_menu"):
                raise ScenarioError(
                    f"cannot advance from step {prompt.get('step')!r} on visit "
                    f"{prompt.get('visit_id')}"
                )
            if before == "cancel":
                self.key("2")
            elif before == "confirm":
                self._confirm_quick()
            else:
                raise ScenarioError(f"unknown advance mode {before!r}")

    def _confirm_quick(self) -> None:
        prompt = self.prompt or {}
        if prompt.get("step") not in ("menu", "offer_menu"):
            raise ScenarioError(f"cannot quick-confirm from step {prompt.get('step')!r}")
        self.key("1")
        if self.step() == "problem":
            self.say("not working properly")
        if self.step() == "landmark":
            self.say("near the main market")
        if self.step() == "confirm_slot":
            self.key("1")


# ---------------------------------------------------------------------------
# Expectations
# ---------------------------------------------------------------------------


_KNOWN_EXPECT_KEYS = frozenset(
    {
        "reply_contains",
        "reply_not_contains",
        "reply_contains_ci",
        "prompt_step",
        "prompt_kind",
        "prompt_visit_id",
        "prompt_attempt",
        "prompt_text_contains",
        "prompt_first_option_key",
        "interrupted",
        "no_open_handoffs",
        "open_handoff_count",
        "handoff_contains",
        "queue_priority_order",
        "queue_first_visit",
        "visit_status",
        "visit_fields",
        "active_slot",
        "active_visits",
        "no_double_booking",
        "call_response_outcomes",
        "log_decisions_include",
        "log_reason_codes_include",
        "dnc",
        "schedule_summary",
    }
)


def _check_expect(
    expect: dict[str, Any], driver: DayDriver, store: PostgresStore, visit_date: date
) -> tuple[int, list[str]]:
    """Check one ``expect`` block. Returns (number of checks, failures)."""
    checks = 0
    failures: list[str] = []

    def fail(message: str) -> None:
        failures.append(message)

    reply = driver.last_reply() or ""
    prompt = driver.prompt or {}

    for known in sorted(_KNOWN_EXPECT_KEYS):
        if known not in expect:
            continue

        if known == "reply_contains":
            checks += 1
            for text in expect[known]:
                if text not in reply:
                    fail(f"reply missing {text!r}; reply={reply!r}")

        elif known == "reply_not_contains":
            checks += 1
            for text in expect[known]:
                if text in reply:
                    fail(f"reply must not contain {text!r}; reply={reply!r}")

        elif known == "reply_contains_ci":
            checks += 1
            lowered = reply.lower()
            for text in expect[known]:
                if str(text).lower() not in lowered:
                    fail(f"reply missing {text!r} (case-insensitive); reply={reply!r}")

        elif known == "prompt_step":
            checks += 1
            if prompt.get("step") != expect[known]:
                fail(f"prompt step is {prompt.get('step')!r}, expected {expect[known]!r}")

        elif known == "prompt_kind":
            checks += 1
            if prompt.get("kind") != expect[known]:
                fail(f"prompt kind is {prompt.get('kind')!r}, expected {expect[known]!r}")

        elif known == "prompt_visit_id":
            checks += 1
            if prompt.get("visit_id") != int(expect[known]):
                fail(f"prompt visit_id is {prompt.get('visit_id')!r}, expected {expect[known]!r}")

        elif known == "prompt_attempt":
            checks += 1
            if prompt.get("attempt") != int(expect[known]):
                fail(f"prompt attempt is {prompt.get('attempt')!r}, expected {expect[known]!r}")

        elif known == "prompt_text_contains":
            checks += 1
            text = str(prompt.get("text") or "")
            for needle in expect[known]:
                if needle not in text:
                    fail(f"prompt text missing {needle!r}; prompt={text!r}")

        elif known == "prompt_first_option_key":
            checks += 1
            options = prompt.get("options") or []
            actual = options[0].get("key") if options else None
            if actual != str(expect[known]):
                fail(
                    f"first prompt option key is {actual!r}, expected {expect[known]!r}; "
                    f"options={options!r}"
                )

        elif known == "interrupted":
            checks += 1
            actual = bool(driver.result.get("__interrupt__"))
            if actual != bool(expect[known]):
                fail(f"interrupted is {actual}, expected {bool(expect[known])}")

        elif known == "no_open_handoffs":
            checks += 1
            open_count = len(driver.open_handoffs())
            want_none = bool(expect[known])
            if want_none and open_count:
                fail(f"expected no open handoffs, found {open_count}")
            if not want_none and not open_count:
                fail("expected at least one open handoff, found none")

        elif known == "open_handoff_count":
            checks += 1
            actual = len(driver.open_handoffs())
            if actual != int(expect[known]):
                fail(f"open handoff count is {actual}, expected {expect[known]}")

        elif known == "handoff_contains":
            checks += 1
            for spec in expect[known]:
                matches = []
                for handoff in driver.handoffs:
                    simple_ok = all(
                        handoff.get(key) == value
                        for key, value in spec.items()
                        if key not in ("reason_contains",)
                    )
                    reason_ok = all(
                        needle in str(handoff.get("reason") or "")
                        for needle in spec.get("reason_contains", [])
                    )
                    if simple_ok and reason_ok:
                        matches.append(handoff)
                if not matches:
                    fail(f"no handoff matches {spec!r}; handoffs={driver.handoffs!r}")

        elif known == "queue_priority_order":
            checks += 1
            queue = handoffs_urgent_first(driver.open_handoffs())
            actual = [h.get("priority") for h in queue]
            if actual != list(expect[known]):
                fail(f"human queue priorities are {actual!r}, expected {expect[known]!r}")

        elif known == "queue_first_visit":
            checks += 1
            queue = handoffs_urgent_first(driver.open_handoffs())
            actual = queue[0].get("visit_id") if queue else None
            if actual != int(expect[known]):
                fail(f"first human queue visit is {actual!r}, expected {expect[known]!r}")

        elif known == "visit_status":
            checks += 1
            for visit_key, expected_status in expect[known].items():
                visit_id = int(visit_key)
                visit = store.get_visit(visit_id) or {}
                if visit.get("status") != expected_status:
                    fail(
                        f"visit {visit_id} status is {visit.get('status')!r}, "
                        f"expected {expected_status!r}"
                    )

        elif known == "visit_fields":
            checks += 1
            for visit_key, fields in expect[known].items():
                visit_id = int(visit_key)
                visit = store.get_visit(visit_id) or {}
                for name, expected_value in fields.items():
                    if visit.get(name) != expected_value:
                        fail(
                            f"visit {visit_id} {name} is {visit.get(name)!r}, "
                            f"expected {expected_value!r}"
                        )

        elif known == "active_slot":
            checks += 1
            for visit_key, spec in expect[known].items():
                visit_id = int(visit_key)
                active = store.active_slot_for_visit(visit_id)
                if spec is None:
                    if active is not None:
                        fail(f"visit {visit_id} should have no active slot, found {active!r}")
                    continue
                if active is None:
                    fail(f"visit {visit_id} has no active slot, expected {spec!r}")
                    continue
                for name, expected_value in spec.items():
                    if active.get(name) != expected_value:
                        fail(
                            f"visit {visit_id} active slot {name} is {active.get(name)!r}, "
                            f"expected {expected_value!r}"
                        )

        elif known == "active_visits":
            checks += 1
            rows = [
                r for r in store.schedule_rows(visit_date) if r.get("schedule_status") != "released"
            ]
            actual = sorted({int(r["visit_id"]) for r in rows})
            expected = [int(v) for v in expect[known]]
            if actual != expected:
                fail(f"active schedule visits are {actual}, expected {expected}")

        elif known == "no_double_booking":
            checks += 1
            if bool(expect[known]):
                rows = [
                    r
                    for r in store.schedule_rows(visit_date)
                    if r.get("schedule_status") != "released"
                ]
                pairs = [(r["technician_id"], r["slot_code"]) for r in rows]
                if len(set(pairs)) != len(pairs):
                    fail(f"double booking found: {pairs!r}")
                visits = [int(r["visit_id"]) for r in rows]
                if len(set(visits)) != len(visits):
                    fail(f"a visit holds more than one active slot: {visits!r}")

        elif known == "call_response_outcomes":
            checks += 1
            for visit_key, expected_outcomes in expect[known].items():
                visit_id = int(visit_key)
                actual = [r["outcome"] for r in store.call_responses(visit_id)]
                if actual != list(expected_outcomes):
                    fail(
                        f"visit {visit_id} response outcomes are {actual!r}, "
                        f"expected {list(expected_outcomes)!r}"
                    )

        elif known == "log_decisions_include":
            checks += 1
            decisions = [entry.get("decision") for entry in driver.log]
            for expected in expect[known]:
                if expected not in decisions:
                    fail(f"decision log has no decision {expected!r}; decisions={decisions!r}")

        elif known == "log_reason_codes_include":
            checks += 1
            codes = {entry.get("reason_code") for entry in driver.log}
            for expected in expect[known]:
                if expected not in codes:
                    fail(f"decision log has no reason_code {expected!r}; codes={sorted(codes)!r}")

        elif known == "dnc":
            checks += 1
            for visit_key, expected_flag in expect[known].items():
                visit_id = int(visit_key)
                visit = store.get_visit(visit_id) or {}
                actual = bool(visit.get("do_not_call"))
                if actual != bool(expected_flag):
                    fail(
                        f"visit {visit_id} do_not_call is {actual}, expected {bool(expected_flag)}"
                    )

        elif known == "schedule_summary":
            checks += 1
            board = build_schedule_board(
                visit_date,
                store.technician_capacity(visit_date),
                store.schedule_rows(visit_date),
            )
            if board["summary"] != expect[known]:
                fail(f"schedule summary is {board['summary']!r}, expected {expect[known]!r}")

    unknown = sorted(set(expect) - set(_KNOWN_EXPECT_KEYS))
    if unknown:
        failures.append(f"unknown expectation key(s): {', '.join(unknown)}")
    return checks, failures


# ---------------------------------------------------------------------------
# Executing one scenario + collecting evidence
# ---------------------------------------------------------------------------


@dataclass
class ScenarioResult:
    scenario: dict[str, Any]
    passed: bool = True
    checks: int = 0
    failures: list[str] = field(default_factory=list)
    error: str | None = None
    turns: list[dict[str, Any]] = field(default_factory=list)
    evidence: dict[str, Any] = field(default_factory=dict)


def _prompt_summary(prompt: dict[str, Any] | None) -> str:
    if prompt is None:
        return "run finished"
    if prompt.get("kind") == "review":
        handoffs = prompt.get("handoffs") or []
        return f"review ({len(handoffs)} open handoff(s))"
    step = prompt.get("step") or prompt.get("kind") or "input"
    bits = [str(step), f"visit {prompt.get('visit_id')}"]
    if int(prompt.get("attempt") or 1) > 1:
        bits.append(f"attempt {prompt.get('attempt')}")
    options = prompt.get("options") or []
    if options:
        bits.append("keys " + "/".join(str(o.get("key")) for o in options))
    return " · ".join(bits)


def _apply_setup(scenario: dict[str, Any], store: PostgresStore) -> None:
    setup = scenario.get("setup") or {}
    for visit_id in setup.get("release_visits", []):
        store.release_visit(
            int(visit_id),
            "scenario setup: freed so the slot is open for this case",
        )
    for visit_id in setup.get("set_dnc", []):
        visit = store.get_visit(int(visit_id))
        if visit is None:
            raise ScenarioError(f"setup: unknown visit {visit_id}")
        store.set_do_not_call(int(visit["customer_id"]))
    for visit_id, fields in (setup.get("update_details") or {}).items():
        store.update_visit_details(int(visit_id), **fields)


def _collect_evidence(
    driver: DayDriver, store: PostgresStore, mongo: MongoStore, visit_date: date, run_id: str
) -> dict[str, Any]:
    with store.pool.connection() as conn:
        visit_rows = conn.execute(
            """
            SELECT v.id, c.name AS customer_name, v.status, c.do_not_call,
                   v.problem, v.landmark, v.requested_slot, v.slot_certainty
            FROM visits v JOIN customers c ON c.id = v.customer_id
            WHERE v.visit_date = %s ORDER BY v.id
            """,
            (visit_date,),
        ).fetchall()
        response_rows = conn.execute(
            """
            SELECT r.visit_id, r.attempt, r.turn, r.key_pressed, r.outcome
            FROM call_responses r JOIN visits v ON v.id = r.visit_id
            WHERE v.visit_date = %s
            ORDER BY r.visit_id, r.attempt, r.turn
            """,
            (visit_date,),
        ).fetchall()
    schedule = store.schedule_rows(visit_date)
    active_by_visit = {int(row["visit_id"]): row for row in schedule}
    visits = []
    for row in visit_rows:
        item = dict(row)
        slot = active_by_visit.get(int(row["id"]))
        item["active_slot"] = slot["slot_code"] if slot else None
        item["technician_name"] = slot["technician_name"] if slot else None
        item["schedule_status"] = slot["schedule_status"] if slot else None
        visits.append(item)
    return {
        "visits": visits,
        "responses": [dict(row) for row in response_rows],
        "schedule": schedule,
        "handoffs": list(driver.handoffs),
        "log": list(driver.log),
        "transcripts": len(mongo.transcripts_for_run(run_id)),
        "extractions": len(mongo.extractions_for_run(run_id)),
        "mongo_decisions": len(mongo.decisions_for_run(run_id)),
        "mongo_write_failures": getattr(mongo, "write_failures", 0),
        "final_prompt": _prompt_summary(driver.prompt),
    }


def execute_scenario(
    scenario: dict[str, Any],
    store: PostgresStore,
    mongo: MongoStore,
    settings: Settings,
    visit_date: date,
) -> ScenarioResult:
    run_id = f"scenario-{scenario['id']}"
    result = ScenarioResult(scenario=scenario)
    _apply_setup(scenario, store)
    gateway = ModelGateway(settings, fault="none")
    runtime = Runtime(
        store=store,
        mongo=mongo,
        gateway=gateway,
        faq=FaqService(gateway, settings),
    )
    driver = DayDriver(runtime, visit_date, run_id=run_id)

    try:
        for step in scenario.get("steps", []):
            action = step.get("action")
            if action == "key":
                label = f"key `{step['value']}`"
                driver.key(str(step["value"]))
            elif action == "say":
                label = f'say "{step["text"]}"'
                driver.say(str(step["text"]))
            elif action == "no_answer":
                label = "no answer"
                driver.no_answer()
            elif action == "advance_to_visit":
                before = str(step.get("before", "cancel"))
                label = f"_(advance to visit {step['visit_id']} by {before})_"
                driver.advance_to_visit(int(step["visit_id"]), before=before)
            elif action == "review":
                actions = list(step.get("actions") or [])
                label = f"_(review: {len(actions)} action(s))_"
                driver.review(actions)
            else:
                raise ScenarioError(f"unknown step action {action!r}")

            result.turns.append(
                {
                    "input": label,
                    "reply": driver.last_reply(),
                    "prompt": _prompt_summary(driver.prompt),
                }
            )
            if "expect" in step:
                count, failures = _check_expect(step["expect"], driver, store, visit_date)
                result.checks += count
                result.failures.extend(f"step {len(result.turns)}: {msg}" for msg in failures)

        if "expect" in scenario and result.error is None:
            count, failures = _check_expect(scenario["expect"], driver, store, visit_date)
            result.checks += count
            result.failures.extend(f"final: {msg}" for msg in failures)
    except Exception as exc:  # scenario-level failure, keep going with the next case
        result.error = f"{type(exc).__name__}: {exc}"

    result.evidence = _collect_evidence(driver, store, mongo, visit_date, run_id)
    result.passed = result.error is None and not result.failures
    return result


# ---------------------------------------------------------------------------
# JSONL validation
# ---------------------------------------------------------------------------


def validate_finetune(
    path: Path = FINETUNE_PATH,
) -> tuple[list[dict[str, Any]], dict[str, bool], list[str]]:
    """Validate the 10 extraction samples and their required coverage."""
    errors: list[str] = []
    samples: list[dict[str, Any]] = []
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    for number, line in enumerate(lines, start=1):
        try:
            raw = json.loads(line)
        except json.JSONDecodeError as exc:
            errors.append(f"line {number}: invalid JSON ({exc})")
            continue
        if not isinstance(raw, dict):
            errors.append(f"line {number}: expected a JSON object")
            continue
        missing = [k for k in ("id", "language", "tags", "input", "output") if k not in raw]
        if missing:
            errors.append(f"line {number}: missing key(s) {', '.join(missing)}")
            continue
        try:
            extraction = Extraction.model_validate(raw["output"])
        except Exception as exc:
            errors.append(f"line {number} ({raw.get('id')}): output is not an Extraction: {exc}")
            continue
        if not str(raw["input"]).strip():
            errors.append(f"line {number} ({raw.get('id')}): empty input")
        samples.append(
            {
                **raw,
                "validated_output": extraction.model_dump(mode="json"),
            }
        )
    if len(samples) != 10:
        errors.append(
            f"expected 10 valid JSONL samples, found {len(samples)} of {len(lines)} lines"
        )
    languages = {str(s["language"]) for s in samples}
    all_tags = {str(tag) for s in samples for tag in s.get("tags", [])}
    coverage = {
        "English": "en" in languages,
        "Hindi script": "hi" in languages,
        "Hinglish": "hinglish" in languages,
        "Vague times": "vague_time" in all_tags,
        "Urgency": "urgency" in all_tags,
        "Opt-out": "opt_out" in all_tags,
    }
    for label, present in coverage.items():
        if not present:
            errors.append(f"coverage missing: {label}")
    return samples, coverage, errors


# ---------------------------------------------------------------------------
# Markdown rendering
# ---------------------------------------------------------------------------


def _cell(value: Any) -> str:
    if value is None or value == "":
        return "—"
    return str(value).replace("|", "\\|").replace("\n", " ").strip()


def _display_setup(scenario: dict[str, Any]) -> str:
    setup = scenario.get("setup") or {}
    parts = []
    if setup.get("release_visits"):
        parts.append(
            "free slots by releasing visits " + ", ".join(map(str, setup["release_visits"]))
        )
    if setup.get("set_dnc"):
        parts.append("mark visits " + ", ".join(map(str, setup["set_dnc"])) + " do-not-call")
    if setup.get("update_details"):
        parts.append("pre-fill details for visits " + ", ".join(map(str, setup["update_details"])))
    return "; ".join(parts) if parts else "clean seeded day"


def _render_scenario(result: ScenarioResult) -> list[str]:
    scenario = result.scenario
    case = scenario.get("case", "?")
    variant = " (variant)" if scenario.get("variant_of") else ""
    status = "PASS" if result.passed else "FAIL"
    lines: list[str] = []
    lines.append(f"## Case {case}{variant} — {scenario.get('title', scenario['id'])}")
    lines.append("")
    detail = f"**Result: {status}** · {result.checks} expectation group(s) checked"
    if scenario.get("variant_of"):
        detail += f" · variant of case {scenario['variant_of']}"
    lines.append(detail)
    lines.append("")
    if scenario.get("requirement"):
        lines.append(str(scenario["requirement"]).strip())
        lines.append("")
    lines.append(f"**Schedule effect:** {scenario.get('schedule_effect', '—')}")
    lines.append("")
    lines.append(f"**Setup:** {_display_setup(scenario)} · scenario id `{scenario['id']}`")
    lines.append("")
    if result.error:
        lines.append(f"> **Scenario error:** {result.error}")
        lines.append("")
    if result.failures:
        lines.append("**Failed checks:**")
        lines.append("")
        for failure in result.failures:
            lines.append(f"- {failure}")
        lines.append("")

    lines.append("### Conversation")
    lines.append("")
    if result.turns:
        lines.append("| # | Customer input | Agent reply | Next prompt |")
        lines.append("|---|---|---|---|")
        for index, turn in enumerate(result.turns, start=1):
            lines.append(
                f"| {index} | {_cell(turn['input'])} | {_cell(turn['reply'])} | "
                f"{_cell(turn['prompt'])} |"
            )
    else:
        lines.append("_No steps were played._")
    lines.append("")

    evidence = result.evidence
    if evidence:
        handoffs = evidence.get("handoffs", [])
        lines.append("### Handoffs")
        lines.append("")
        if handoffs:
            lines.append("| Visit | Priority | Reason code | Agent | Status | Reason |")
            lines.append("|---|---|---|---|---|---|")
            for handoff in handoffs:
                lines.append(
                    f"| {_cell(handoff.get('visit_id'))} | {_cell(handoff.get('priority'))} | "
                    f"{_cell(handoff.get('reason_code'))} | {_cell(handoff.get('agent'))} | "
                    f"{_cell(handoff.get('status'))} | {_cell(handoff.get('reason'))} |"
                )
        else:
            lines.append("No handoffs were created in this scenario.")
        lines.append("")

        visits = evidence.get("visits", [])
        changed = [
            row
            for row in visits
            if row["status"] != "pending"
            or row.get("do_not_call")
            or row.get("requested_slot")
            or row.get("active_slot")
        ]
        lines.append("### Visits and schedule")
        lines.append("")
        if changed:
            lines.append(
                "| Visit | Customer | Visit status | DNC | Active slot | Schedule status "
                "| Problem | Landmark | Requested |"
            )
            lines.append("|---|---|---|---|---|---|---|---|---|")
            for row in changed:
                slot = (
                    f"{row['active_slot']} ({row['technician_name']})"
                    if row.get("active_slot")
                    else None
                )
                lines.append(
                    f"| {row['id']} | {_cell(row['customer_name'])} | {_cell(row['status'])} | "
                    f"{'yes' if row.get('do_not_call') else 'no'} | {_cell(slot)} | "
                    f"{_cell(row.get('schedule_status'))} | {_cell(row.get('problem'))} | "
                    f"{_cell(row.get('landmark'))} | {_cell(row.get('requested_slot'))} |"
                )
            lines.append("")
            lines.append("_Unlisted visits have no active schedule row and were not touched._")
        else:
            lines.append("_No visit changed state._")
        lines.append("")

        schedule = evidence.get("schedule", [])
        lines.append("Active schedule rows for the day (required schedule query):")
        lines.append("")
        if schedule:
            lines.append("| Technician | Slot | Visit | Customer | Schedule status |")
            lines.append("|---|---|---|---|---|")
            for row in schedule:
                lines.append(
                    f"| {_cell(row['technician_name'])} | {_cell(row['slot_code'])} | "
                    f"{row['visit_id']} | {_cell(row['customer_name'])} | "
                    f"{_cell(row['schedule_status'])} |"
                )
        else:
            lines.append("_No active schedule rows._")
        lines.append("")

        responses = evidence.get("responses", [])
        if responses:
            lines.append("### Saved call responses (call_responses)")
            lines.append("")
            lines.append("| Visit | Attempt | Turn | Key | Outcome |")
            lines.append("|---|---|---|---|---|")
            for row in responses:
                lines.append(
                    f"| {row['visit_id']} | {row['attempt']} | {row['turn']} | "
                    f"{_cell(row['key_pressed'])} | {_cell(row['outcome'])} |"
                )
            lines.append("")

        log = evidence.get("log", [])
        if log:
            lines.append("### Decision trail")
            lines.append("")
            lines.append("| Visit | Agent | Decision | Reason code | Human | Reason |")
            lines.append("|---|---|---|---|---|---|")
            for entry in log:
                lines.append(
                    f"| {_cell(entry.get('visit_id'))} | {_cell(entry.get('agent'))} | "
                    f"{_cell(entry.get('decision'))} | {_cell(entry.get('reason_code'))} | "
                    f"{'yes' if entry.get('sent_to_human') else 'no'} | "
                    f"{_cell(entry.get('reason'))} |"
                )
            lines.append("")

        lines.append(
            "**Store evidence:** "
            f"PostgreSQL active schedule rows {len(schedule)}, saved call responses "
            f"{len(responses)}, decision log entries {len(log)}; MongoDB transcripts "
            f"{evidence.get('transcripts', 0)}, extractions "
            f"{evidence.get('extractions', 0)}, decision_logs "
            f"{evidence.get('mongo_decisions', 0)}, Mongo write failures "
            f"{evidence.get('mongo_write_failures', 0)}. "
            f"End state: `{evidence.get('final_prompt')}`."
        )
        lines.append("")
    return lines


def render_markdown(
    results: list[ScenarioResult],
    samples: list[dict[str, Any]],
    coverage: dict[str, bool],
    jsonl_errors: list[str],
    *,
    visit_date: date,
    generated_at: str,
    model_label: str,
) -> str:
    passed = sum(1 for r in results if r.passed)
    lines: list[str] = [
        "# Shramii Voice AI Agent — test results",
        "",
        f"Generated by `python -m scripts.run_scenarios` on {generated_at} for visit date "
        f"`{visit_date.isoformat()}`.",
        "",
        "| Setting | Value |",
        "|---|---|",
        "| Scenarios | `data/scenarios.yaml` (8 required cases + variants) |",
        f"| Model | `{model_label}` (offline deterministic fake, no API key or network) |",
        "| Embeddings | `hash-ngram-v1` fallback (`EMBEDDING_BACKEND=hash`) |",
        "| PostgreSQL | real local database, schema reset + migrations + seed per scenario |",
        "| MongoDB | real local database, fresh database per scenario "
        "(transcripts, extractions, decision_logs) |",
        "| Graph | compiled LangGraph, same `interrupt()` / resume protocol as the API |",
        "",
        "## Summary",
        "",
        f"**{passed}/{len(results)} scenarios passed** (8 required cases plus variants); "
        f"JSONL samples: {'valid' if not jsonl_errors else 'INVALID'} ({len(samples)} samples).",
        "",
        "| Case | Scenario | Result | Checks | What it proves | Schedule effect |",
        "|---|---|---|---|---|---|",
    ]
    for result in results:
        scenario = result.scenario
        case = str(scenario.get("case", "?")) + (" (variant)" if scenario.get("variant_of") else "")
        lines.append(
            f"| {case} | `{scenario['id']}` | {'PASS' if result.passed else 'FAIL'} | "
            f"{result.checks} | {_cell(scenario.get('title'))} | "
            f"{_cell(scenario.get('schedule_effect'))} |"
        )
    lines.append("")
    failed = [r for r in results if not r.passed]
    if failed:
        lines.append("## Failures")
        lines.append("")
        for result in failed:
            lines.append(f"### `{result.scenario['id']}`")
            if result.error:
                lines.append(f"- Error: {result.error}")
            for failure in result.failures:
                lines.append(f"- {failure}")
            lines.append("")

    lines.append("## Scenario results")
    lines.append("")
    for result in results:
        lines.extend(_render_scenario(result))
        lines.append("")

    lines.append("## 10 JSONL extraction samples (`data/finetune.jsonl`)")
    lines.append("")
    lines.append(
        f"Validated **{len(samples)}/10** lines against the `Extraction` schema on generation: "
        + ", ".join(f"{label}: {'yes' if ok else 'NO'}" for label, ok in coverage.items())
        + "."
    )
    lines.append("")
    if jsonl_errors:
        lines.append("**Validation errors:**")
        lines.append("")
        for error in jsonl_errors:
            lines.append(f"- {error}")
        lines.append("")
    lines.append("| ID | Language | Tags | Customer utterance | Expected extraction |")
    lines.append("|---|---|---|---|---|")
    for sample in samples:
        output = json.dumps(sample["validated_output"], ensure_ascii=False)
        tags = ", ".join(str(tag) for tag in sample.get("tags", []))
        lines.append(
            f"| `{sample['id']}` | {_cell(sample['language'])} | {_cell(tags)} | "
            f"{_cell(sample['input'])} | `{_cell(output)}` |"
        )
    lines.append("")
    lines.append(
        "_These samples are labelled examples for future fine-tuning; they are kept out of the "
        "prompts. Live Gemini extraction and LangSmith traces require API keys and are covered "
        "separately in `docs/traces.md`._"
    )
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def load_scenarios(path: Path = SCENARIOS_PATH) -> list[dict[str, Any]]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    scenarios = data.get("scenarios") if isinstance(data, dict) else None
    if not isinstance(scenarios, list) or not scenarios:
        raise ScenarioError(f"{path} has no scenarios list")
    return scenarios


def _offline_settings(base: Settings) -> Settings:
    """Deterministic offline settings: fake model + hash embeddings, real DBs."""
    return Settings(
        llm_backend="fake",
        embedding_backend="hash",
        llm_fault="none",
        postgres_dsn=base.postgres_dsn,
        mongo_uri=base.mongo_uri,
        mongo_db=base.mongo_db,
        langsmith_tracing=False,
        langsmith_api_key=None,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the 8 Shramii test cases")
    parser.add_argument("--date", help="visit date YYYY-MM-DD (default: tomorrow)")
    parser.add_argument(
        "--only",
        help="comma-separated scenario ids to run (default: all in data/scenarios.yaml)",
    )
    parser.add_argument(
        "--out",
        default=str(RESULTS_PATH),
        help="markdown output path (default: docs/test_results.md)",
    )
    args = parser.parse_args(argv)

    visit_date = date.fromisoformat(args.date) if args.date else date.today() + timedelta(days=1)
    # Evidence runs stay offline even when the developer's .env has live tracing keys.
    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGSMITH_API_KEY"] = ""
    base = get_settings()
    settings = _offline_settings(base)
    scenarios = load_scenarios()
    if args.only:
        wanted = {part.strip() for part in args.only.split(",") if part.strip()}
        scenarios = [s for s in scenarios if s["id"] in wanted]
        if not scenarios:
            print(f"no scenario matched --only {args.only!r}", file=sys.stderr)
            return 2

    samples, coverage, jsonl_errors = validate_finetune()

    store = PostgresStore(settings.postgres_dsn)
    results: list[ScenarioResult] = []
    try:
        for scenario in scenarios:
            store.reset_schema()
            store.migrate()
            seed_day(store, visit_date)
            db_name = f"shramii_scenarios_{uuid.uuid4().hex[:8]}"
            mongo = MongoStore(settings.mongo_uri, db_name, timeout_ms=2000)
            try:
                mongo.ensure_indexes()
                result = execute_scenario(scenario, store, mongo, settings, visit_date)
            finally:
                try:
                    mongo._client.drop_database(db_name)  # noqa: SLF001 - cleanup
                finally:
                    mongo.close()
            results.append(result)
            label = "PASS" if result.passed else "FAIL"
            print(f"[{label}] case {scenario.get('case', '?')} {scenario['id']}")
            for failure in result.failures:
                print(f"       - {failure}")
            if result.error:
                print(f"       - error: {result.error}")
    except Exception as exc:  # connection/setup failure: give one clear message
        print(
            "Could not run scenarios: "
            f"{type(exc).__name__}: {exc}\n"
            "Check that PostgreSQL and MongoDB are reachable with POSTGRES_DSN and MONGO_URI "
            "from .env (for example: docker compose up -d).",
            file=sys.stderr,
        )
        return 2
    finally:
        store.close()

    gateway = ModelGateway(settings, fault="none")
    markdown = render_markdown(
        results,
        samples,
        coverage,
        jsonl_errors,
        visit_date=visit_date,
        generated_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
        model_label=gateway.model_name,
    )
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(markdown, encoding="utf-8", newline="\n")
    print(f"wrote {out_path} ({len(results)} scenario(s))")
    if jsonl_errors:
        print("JSONL validation errors:", file=sys.stderr)
        for error in jsonl_errors:
            print(f"  - {error}", file=sys.stderr)
    ok = all(r.passed for r in results) and not jsonl_errors
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
