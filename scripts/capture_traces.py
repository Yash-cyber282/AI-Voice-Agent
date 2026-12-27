"""Capture two traces: one successful call and one INJECTED model failure.

Trace 1 (success): visit 1 confirms by keypad, asks the visit-charge FAQ
(retrieval + grounded LangChain answer), gives problem and landmark, confirms
the slot. It shows the LangChain extraction calls, the FAQ answer call, the
graph node routing, the decision log and the database effect.

Trace 2 (failure, labelled INJECTED): ``LLM_FAULT=timeout`` is switched on with
the test switch, so the extraction call fails with an injected timeout, the
gateway retries once and then hands off to a human with a one-line reason.
The keypad still works while the model is down.

Each trace is written as structured local JSON under ``docs/traces/`` and both
are rendered into ``docs/traces.md``. When ``LANGSMITH_TRACING=true`` and
``LANGSMITH_API_KEY`` are configured, a LangChainTracer is attached to every
graph run and the root LangSmith run URL is recorded in both the JSON and the
markdown. Without a key the local trace is the backup and the page says so.

Usage:
    python -m scripts.capture_traces                 # tomorrow, docs/traces.md
    python -m scripts.capture_traces --date 2026-12-28
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.config import PROJECT_ROOT, Settings, get_settings
from app.db.mongo import MongoStore
from app.db.postgres import PostgresStore
from app.graph import Runtime, build_graph, new_initial_state
from app.llm.model import ModelGateway, ModelUnavailableError, trace_config
from app.rag.faq import FaqService
from scripts.seed import seed_day

TRACES_DIR = PROJECT_ROOT / "docs" / "traces"
TRACES_MD = PROJECT_ROOT / "docs" / "traces.md"


def _utcnow_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# Recording wrappers: model calls and FAQ answers, without changing behaviour
# ---------------------------------------------------------------------------


def _messages_summary(messages: Any, *, limit: int = 700) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for message in messages or []:
        if isinstance(message, (list, tuple)) and len(message) == 2:
            role, content = message
        elif hasattr(message, "content"):
            role = getattr(message, "type", type(message).__name__)
            content = message.content
        else:
            role, content = "message", str(message)
        text = (
            content
            if isinstance(content, str)
            else json.dumps(content, ensure_ascii=False, default=str)
        )
        out.append({"role": str(role), "content": text[:limit]})
    return out


class RecordingGateway(ModelGateway):
    """ModelGateway that records every structured call (including retries)."""

    def __init__(self, settings: Settings, *, fault: str = "none") -> None:
        super().__init__(settings, fault=fault)
        self.calls: list[dict[str, Any]] = []

    def invoke_with_retry(
        self,
        schema: Any,
        messages: Any,
        *,
        retries: int = 1,
        config: Any = None,
    ) -> tuple[Any, list[str], int]:
        started = time.perf_counter()
        record: dict[str, Any] = {
            "schema": getattr(schema, "__name__", str(schema)),
            "model": self.model_name,
            "backend": self.backend,
            "prompt_version": self.prompt_version,
            "fault": self.fault,
            "messages": _messages_summary(messages),
            "started_at": _utcnow_iso(),
        }
        try:
            result, errors, attempts = super().invoke_with_retry(
                schema, messages, retries=retries, config=config
            )
        except ModelUnavailableError as exc:
            record.update(
                {
                    "outcome": "unavailable_after_retry",
                    "attempts": exc.attempts,
                    "errors": list(exc.errors),
                    "result": None,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                }
            )
            self.calls.append(record)
            raise
        record.update(
            {
                "outcome": "ok" if attempts == 1 else "recovered_after_retry",
                "attempts": attempts,
                "errors": list(errors),
                "result": result.model_dump(mode="json"),
                "duration_ms": round((time.perf_counter() - started) * 1000, 3),
            }
        )
        self.calls.append(record)
        return result, errors, attempts


class RecordingFaq(FaqService):
    """FaqService that records retrieval + answer outcomes."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.events: list[dict[str, Any]] = []

    def answer_question(self, question: str, language: str = "en") -> Any:
        result = super().answer_question(question, language)
        self.events.append({"language": language, **result.to_document()})
        return result


# ---------------------------------------------------------------------------
# Graph driver that records node routing per step
# ---------------------------------------------------------------------------


def _snapshot_prompt(snapshot: Any) -> dict[str, Any] | None:
    for task in getattr(snapshot, "tasks", ()) or ():
        for interrupt in getattr(task, "interrupts", ()) or ():
            value = getattr(interrupt, "value", None)
            if isinstance(value, dict):
                return value
    return None


class TraceDriver:
    """Drive the graph with stream_mode='updates' to capture the node path."""

    def __init__(
        self,
        runtime: Runtime,
        visit_date: date,
        *,
        run_id: str,
        trace_meta: dict[str, Any] | None = None,
        callbacks: list[Any] | None = None,
    ) -> None:
        self.runtime = runtime
        self.run_id = run_id
        self.graph = build_graph(runtime, checkpointer=InMemorySaver())
        config: dict[str, Any] = {"configurable": {"thread_id": run_id}}
        if trace_meta:
            config.update(trace_config(**trace_meta))
        if callbacks:
            config["callbacks"] = callbacks
        self.config = config
        self.steps: list[dict[str, Any]] = []
        self.values: dict[str, Any] = {}
        self.prompt: dict[str, Any] | None = None
        self._stream(
            new_initial_state(run_id, visit_date.isoformat()),
            input_desc="_(start run)_",
        )

    def _stream(self, payload: Any, *, input_desc: str) -> None:
        gateway = self.runtime.gateway
        faq = self.runtime.faq
        calls_before = len(getattr(gateway, "calls", []))
        faq_before = len(getattr(faq, "events", []))
        log_before = len(self.values.get("log") or [])
        nodes: list[str] = []
        for chunk in self.graph.stream(payload, self.config, stream_mode="updates"):
            for name in chunk:
                if name != "__interrupt__":
                    nodes.append(name)
        snapshot = self.graph.get_state(self.config)
        self.values = dict(snapshot.values)
        self.prompt = _snapshot_prompt(snapshot)
        log = list(self.values.get("log") or [])
        self.steps.append(
            {
                "input": input_desc,
                "nodes": nodes,
                "llm_calls": list(getattr(gateway, "calls", [])[calls_before:]),
                "faq_events": list(getattr(faq, "events", [])[faq_before:]),
                "decisions": log[log_before:],
                "reply": self.values.get("reply"),
                "prompt": self.prompt,
            }
        )

    def key(self, value: str) -> None:
        self._stream(Command(resume={"type": "dtmf", "value": value}), input_desc=f"key `{value}`")

    def say(self, text: str) -> None:
        self._stream(
            Command(resume={"type": "speech", "value": text}),
            input_desc=f'say "{text}"',
        )


# ---------------------------------------------------------------------------
# Trace runners
# ---------------------------------------------------------------------------


def _trace_settings(base: Settings, *, fault: str) -> Settings:
    """Offline fake model + hash embeddings (real DBs), with the fault switch."""
    return Settings(
        llm_backend="fake",
        embedding_backend="hash",
        llm_fault=fault,
        postgres_dsn=base.postgres_dsn,
        mongo_uri=base.mongo_uri,
        mongo_db=base.mongo_db,
        langsmith_tracing=base.langsmith_tracing,
        langsmith_api_key=base.langsmith_api_key,
        langsmith_project=base.langsmith_project,
        langsmith_endpoint=base.langsmith_endpoint,
    )


def _make_tracer(settings: Settings) -> Any | None:
    if not settings.langsmith_enabled:
        return None
    from langchain_core.tracers import LangChainTracer

    return LangChainTracer(project_name=settings.langsmith_project)


def _finish_tracer(tracer: Any | None) -> tuple[str | None, str]:
    if tracer is None:
        return None, (
            "LangSmith is not configured (LANGSMITH_TRACING/LANGSMITH_API_KEY unset); "
            "this is the local structured trace fallback."
        )
    try:
        try:
            tracer.wait_for_futures()  # type: ignore[attr-defined]
        except Exception:
            pass
        url = tracer.get_run_url()
        return url, "LangSmith tracing enabled; run URL captured from the root run."
    except Exception as exc:  # pragma: no cover - needs a live LangSmith key
        return None, f"LangSmith tracing enabled but the run URL could not be read: {exc}"


def _collect_trace_store(
    driver: TraceDriver,
    store: PostgresStore,
    mongo: MongoStore,
    visit_date: date,
    run_id: str,
    *,
    kind: str,
    run_name: str,
    tracer_url: str | None,
    langsmith_status: str,
    note: str,
    fault: str,
) -> dict[str, Any]:
    visit_ids = sorted(
        {1}
        | {
            int(entry["visit_id"])
            for entry in driver.values.get("log", [])
            if entry.get("visit_id") is not None
        }
        | {
            int(handoff["visit_id"])
            for handoff in driver.values.get("handoffs", [])
            if handoff.get("visit_id") is not None
        }
    )
    visits = [visit for visit_id in visit_ids if (visit := store.get_visit(visit_id))]
    for visit in visits:
        active = store.active_slot_for_visit(int(visit["id"]))
        visit["active_slot"] = dict(active) if active else None
    return {
        "trace": {
            "kind": kind,
            "run_name": run_name,
            "run_id": run_id,
            "fault": fault,
            "note": note,
            "generated_at": _utcnow_iso(),
            "langsmith_enabled": tracer_url is not None,
            "langsmith_url": tracer_url,
            "langsmith_status": langsmith_status,
        },
        "model": {
            "backend": "fake",
            "model": driver.runtime.gateway.model_name,
            "prompt_version": driver.runtime.gateway.prompt_version,
            "fault": driver.runtime.gateway.fault,
        },
        "faq": driver.runtime.faq.describe(),
        "steps": driver.steps,
        "handoffs": list(driver.values.get("handoffs") or []),
        "decisions": list(driver.values.get("log") or []),
        "store_effect": {
            "visits": visits,
            "active_schedule": store.schedule_rows(visit_date),
        },
        "mongo": {
            "transcripts": [
                {
                    "call_id": doc.get("call_id"),
                    "visit_id": doc.get("visit_id"),
                    "purpose": doc.get("purpose"),
                    "outcome": doc.get("outcome"),
                    "turns": len(doc.get("turns") or []),
                }
                for doc in mongo.transcripts_for_run(run_id)
            ],
            "extractions": [
                {
                    "visit_id": doc.get("visit_id"),
                    "attempts": doc.get("attempts"),
                    "failed": doc.get("failed"),
                    "errors": doc.get("errors"),
                }
                for doc in mongo.extractions_for_run(run_id)
            ],
            "decision_logs": len(mongo.decisions_for_run(run_id)),
            "write_failures": getattr(mongo, "write_failures", 0),
        },
    }


def capture_success(
    store: PostgresStore, mongo: MongoStore, base_settings: Settings, visit_date: date
) -> dict[str, Any]:
    settings = _trace_settings(base_settings, fault="none")
    run_id = "trace-success"
    run_name = "shramii-success-visit-charge-faq"
    gateway = RecordingGateway(settings, fault="none")
    faq = RecordingFaq(gateway, settings)
    runtime = Runtime(store=store, mongo=mongo, gateway=gateway, faq=faq)
    tracer = _make_tracer(settings)
    driver = TraceDriver(
        runtime,
        visit_date,
        run_id=run_id,
        trace_meta={
            "run_name": run_name,
            "tags": ["shramii", "trace", "success"],
            "kind": "success",
            "visit_date": visit_date.isoformat(),
            "prompt_version": gateway.prompt_version,
        },
        callbacks=[tracer] if tracer else None,
    )
    driver.key("1")
    driver.say("What is the visit charge?")
    driver.say("the drum is not spinning")
    driver.say("near the SBI ATM")
    driver.key("1")
    url, status = _finish_tracer(tracer)

    # Sanity checks so the success trace cannot silently become a failure.
    handoffs = driver.values.get("handoffs") or []
    visit1 = store.get_visit(1) or {}
    slot = store.active_slot_for_visit(1) or {}
    if handoffs:
        raise RuntimeError(f"success trace unexpectedly created handoffs: {handoffs!r}")
    if visit1.get("status") != "confirmed" or slot.get("status") != "booked":
        raise RuntimeError(f"success trace did not confirm visit 1: {visit1!r} / {slot!r}")
    if not faq.events or faq.events[0].get("kind") != "answered":
        raise RuntimeError(f"success trace FAQ was not answered: {faq.events!r}")
    if any(call.get("outcome") != "ok" for call in gateway.calls):
        raise RuntimeError(f"success trace had a failed model call: {gateway.calls!r}")
    return _collect_trace_store(
        driver,
        store,
        mongo,
        visit_date,
        run_id,
        kind="success",
        run_name=run_name,
        tracer_url=url,
        langsmith_status=status,
        note="Successful call: keypad confirm, grounded FAQ answer, details saved, slot confirmed.",
        fault="none",
    )


def capture_injected_failure(
    store: PostgresStore, mongo: MongoStore, base_settings: Settings, visit_date: date
) -> dict[str, Any]:
    settings = _trace_settings(base_settings, fault="timeout")
    run_id = "trace-injected-timeout"
    run_name = "shramii-injected-timeout-failure"
    gateway = RecordingGateway(settings, fault="timeout")
    faq = RecordingFaq(gateway, settings)
    runtime = Runtime(store=store, mongo=mongo, gateway=gateway, faq=faq)
    tracer = _make_tracer(settings)
    driver = TraceDriver(
        runtime,
        visit_date,
        run_id=run_id,
        trace_meta={
            "run_name": run_name,
            "tags": ["shramii", "trace", "injected-failure", "llm-timeout"],
            "kind": "injected_failure",
            "injected_fault": "timeout",
            "visit_date": visit_date.isoformat(),
            "prompt_version": gateway.prompt_version,
        },
        callbacks=[tracer] if tracer else None,
    )
    driver.key("1")  # keypad works without the model
    driver.say("the drum is not spinning")  # extraction times out twice -> handoff
    url, status = _finish_tracer(tracer)

    handoffs = driver.values.get("handoffs") or []
    visit1 = store.get_visit(1) or {}
    if not handoffs or handoffs[0].get("reason_code") != "MODEL_UNAVAILABLE":
        raise RuntimeError(f"injected failure trace did not hand off: {handoffs!r}")
    if not any(
        call.get("outcome") == "unavailable_after_retry" and call.get("attempts") == 2
        for call in gateway.calls
    ):
        raise RuntimeError(
            f"injected failure trace did not show retry then failure: {gateway.calls!r}"
        )
    if visit1.get("status") != "needs_human":
        raise RuntimeError(f"injected failure trace did not hand visit 1 to a human: {visit1!r}")
    return _collect_trace_store(
        driver,
        store,
        mongo,
        visit_date,
        run_id,
        kind="injected_failure",
        run_name=run_name,
        tracer_url=url,
        langsmith_status=status,
        note=(
            "INJECTED failure: LLM_FAULT=timeout was set on purpose with the test switch; "
            "the timeout is not a live provider outage. The keypad still worked, the model "
            "call failed, was retried once, then the call was handed to a human."
        ),
        fault="timeout",
    )


# ---------------------------------------------------------------------------
# Markdown rendering
# ---------------------------------------------------------------------------


def _cell(value: Any) -> str:
    if value is None or value == "":
        return "—"
    return str(value).replace("|", "\\|").replace("\n", " ").strip()


def _prompt_label(prompt: dict[str, Any] | None) -> str:
    if prompt is None:
        return "run finished"
    if prompt.get("kind") == "review":
        return "review (" + str(len(prompt.get("handoffs") or [])) + " open handoff(s))"
    step = prompt.get("step") or prompt.get("kind") or "input"
    bits = [str(step), f"visit {prompt.get('visit_id')}"]
    if int(prompt.get("attempt") or 1) > 1:
        bits.append(f"attempt {prompt.get('attempt')}")
    return " · ".join(bits)


def _render_llm_call(call: dict[str, Any]) -> list[str]:
    task = "extraction" if call.get("schema") == "Extraction" else "faq_answer"
    lines = [
        f"- **LLM call `{call.get('schema')}`** ({task}) · model `{call.get('model')}` · "
        f"prompt `{call.get('prompt_version')}` · attempts `{call.get('attempts')}` · "
        f"outcome `{call.get('outcome')}` · {call.get('duration_ms')} ms"
    ]
    for error in call.get("errors") or []:
        lines.append(f"  - error: `{error}`")
    if call.get("result") is not None:
        lines.append(f"  - parsed: `{json.dumps(call['result'], ensure_ascii=False, default=str)}`")
    return lines


def _render_step(index: int, step: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    nodes = " → ".join(f"`{node}`" for node in step.get("nodes") or []) or "—"
    lines.append(f"#### Step {index} — {step.get('input')}")
    lines.append("")
    lines.append(f"- **Graph nodes:** {nodes}")
    reply = step.get("reply")
    lines.append(f"- **Agent reply:** {_cell(reply)}")
    lines.append(f"- **Next prompt:** `{_prompt_label(step.get('prompt'))}`")
    llm_calls = step.get("llm_calls") or []
    if llm_calls:
        lines.append(f"- **Model calls:** {len(llm_calls)}")
        for call in llm_calls:
            lines.extend("  " + line for line in _render_llm_call(call))
    else:
        lines.append("- **Model calls:** none")
    for event in step.get("faq_events") or []:
        retrieved = ", ".join(
            f"{item.get('id')} ({item.get('score')})" for item in event.get("retrieved") or []
        )
        lines.append(
            "- **FAQ retrieval:** "
            f"kind `{event.get('kind')}` · answered `{event.get('answered')}` · "
            f"retrieved `{retrieved or '—'}` · reply: {_cell(event.get('reply'))}"
        )
    for decision in step.get("decisions") or []:
        lines.append(
            "- **Decision:** "
            f"`{decision.get('agent')}` / `{decision.get('decision')}` / "
            f"`{decision.get('reason_code')}` — {_cell(decision.get('reason'))}"
        )
    lines.append("")
    return lines


def _render_trace(doc: dict[str, Any], *, title: str, json_path: str) -> list[str]:
    trace = doc["trace"]
    lines: list[str] = [f"## {title}", ""]
    if trace.get("fault") and trace.get("fault") != "none":
        lines.append(f"> **{trace['note']}**")
    else:
        lines.append(str(trace.get("note") or ""))
    lines.append("")
    lines.append("| Field | Value |")
    lines.append("|---|---|")
    lines.append(f"| Kind | `{trace.get('kind')}` |")
    lines.append(f"| Run name | `{trace.get('run_name')}` |")
    lines.append(f"| Run ID | `{trace.get('run_id')}` |")
    lines.append(f"| Injected fault | `{trace.get('fault')}` |")
    lines.append(
        f"| Model | `{doc['model'].get('model')}` (backend `{doc['model'].get('backend')}`) · "
        f"prompt `{doc['model'].get('prompt_version')}` |"
    )
    lines.append(
        f"| Embeddings | `{doc['faq'].get('embedding_backend')}` · "
        f"`{doc['faq'].get('embedding_model')}` · {doc['faq'].get('entries')} FAQ entries |"
    )
    url = trace.get("langsmith_url")
    lines.append(f"| LangSmith URL | {f'[{url}]({url})' if url else 'not available'} |")
    lines.append(f"| LangSmith status | {_cell(trace.get('langsmith_status'))} |")
    lines.append(f"| Local JSON backup | `{json_path}` |")
    lines.append("")

    lines.append("### Graph steps, model calls and decisions")
    lines.append("")
    for index, step in enumerate(doc.get("steps") or [], start=1):
        lines.extend(_render_step(index, step))

    handoffs = doc.get("handoffs") or []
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
        lines.append("No handoffs.")
    lines.append("")

    visits = doc.get("store_effect", {}).get("visits") or []
    lines.append("### Database effect")
    lines.append("")
    if visits:
        lines.append(
            "| Visit | Customer | Visit status | Active slot | Schedule status "
            "| Problem | Landmark |"
        )
        lines.append("|---|---|---|---|---|---|---|")
        for visit in visits:
            slot = visit.get("active_slot") or {}
            slot_text = (
                f"{slot.get('slot_code')} with technician {slot.get('technician_id')}"
                if slot
                else "—"
            )
            lines.append(
                f"| {visit.get('id')} | {_cell(visit.get('customer_name'))} | "
                f"{_cell(visit.get('status'))} | {_cell(slot_text)} | "
                f"{_cell(slot.get('status'))} | {_cell(visit.get('problem'))} | "
                f"{_cell(visit.get('landmark'))} |"
            )
        lines.append("")
    mongo_info = doc.get("mongo") or {}
    lines.append(
        f"- MongoDB: transcripts {len(mongo_info.get('transcripts') or [])}, "
        f"extractions {len(mongo_info.get('extractions') or [])}, "
        f"decision_logs {mongo_info.get('decision_logs')}, "
        f"write failures {mongo_info.get('write_failures')}."
    )
    for extra in mongo_info.get("extractions") or []:
        lines.append(
            f"- Extraction record (visit {extra.get('visit_id')}): attempts "
            f"`{extra.get('attempts')}`, failed `{extra.get('failed')}`, errors "
            f"`{'; '.join(extra.get('errors') or []) or '—'}`"
        )
    lines.append("")
    return lines


def render_markdown(
    success: dict[str, Any],
    failure: dict[str, Any],
    *,
    generated_at: str,
    visit_date: date,
) -> str:
    lines: list[str] = [
        "# Shramii Voice AI Agent — LangSmith traces (successful + injected failure)",
        "",
        f"Captured by `python -m scripts.capture_traces` on {generated_at} for visit date "
        f"`{visit_date.isoformat()}`.",
        "",
        "| Trace | Kind | Run name | LangSmith URL | Model |",
        "|---|---|---|---|---|",
    ]
    for doc in (success, failure):
        trace = doc["trace"]
        url = trace.get("langsmith_url")
        lines.append(
            f"| {trace.get('kind')} | `{trace.get('kind')}` | `{trace.get('run_name')}` | "
            f"{f'[{url}]({url})' if url else 'not available'} | `{doc['model'].get('model')}` |"
        )
    lines.extend(
        [
            "",
            "## How to capture the live LangSmith traces",
            "",
            "The graph nodes, model calls and FAQ lookups are wrapped with LangChain runnables and "
            "every run carries `run_name`, tags and metadata (including the prompt version). "
            "To record the live LangSmith traces:",
            "",
            "1. Set `LANGSMITH_TRACING=true`, `LANGSMITH_API_KEY=...` and optionally "
            "`LANGSMITH_PROJECT` in `.env` (see `.env.example`).",
            "2. Run `python -m scripts.capture_traces`. The script attaches a `LangChainTracer` to "
            "each graph run and writes the root LangSmith URL into this page and into both JSON "
            "trace files.",
            "3. Open the two URLs in LangSmith. The failure trace is labelled "
            "`injected-failure` / `llm-timeout` and its metadata has `injected_fault: timeout`.",
            "",
            "**Limitation:** no `LANGSMITH_API_KEY` was configured while building this "
            "repository, so live LangSmith upload and the two URLs were not verified here. "
            "The structured traces below are the local fallback captured from the same code "
            "path (real LangGraph routing, real model gateway, real PostgreSQL and MongoDB). "
            "Live Gemini calls are also unverified for the same reason: the offline "
            "deterministic fake model was used.",
            "",
        ]
    )
    lines.extend(
        _render_trace(
            success,
            title="Trace 1 — success: keypad confirm, grounded FAQ answer, details, confirmed slot",
            json_path="docs/traces/success_trace.json",
        )
    )
    lines.extend(
        _render_trace(
            failure,
            title="Trace 2 — INJECTED failure: model timeout, one retry, human handoff",
            json_path="docs/traces/injected_failure_trace.json",
        )
    )
    lines.extend(
        [
            "## What the two traces prove",
            "",
            "- **Success:** LangGraph routes `load_day → advance → calling → detail → calling → "
            "advance`; the LangChain extraction calls and the grounded FAQ answer call succeed; "
            "`visit_charge` retrieval returns the Rs 199 answer; visit 1 ends `confirmed` with "
            "problem and landmark saved and its 10-12 slot booked.",
            "- **Injected failure:** the keypad input (`key 1`) works with the model down; "
            "the next speech turn makes the extraction call fail with the injected timeout, "
            "the gateway retries once (two attempts recorded), then hands the visit to a "
            "human with the one-line reason `MODEL_UNAVAILABLE`, keeping the confirmed "
            "booking and moving to visit 2.",
            "",
        ]
    )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _reset_and_seed(store: PostgresStore, visit_date: date) -> None:
    store.reset_schema()
    store.migrate()
    seed_day(store, visit_date)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Capture the success and injected-failure traces")
    parser.add_argument("--date", help="visit date YYYY-MM-DD (default: tomorrow)")
    parser.add_argument(
        "--out",
        default=str(TRACES_MD),
        help="markdown output path (default: docs/traces.md)",
    )
    parser.add_argument(
        "--traces-dir",
        default=str(TRACES_DIR),
        help="directory for the JSON trace backups (default: docs/traces)",
    )
    args = parser.parse_args(argv)

    visit_date = date.fromisoformat(args.date) if args.date else date.today() + timedelta(days=1)
    base = get_settings()
    store = PostgresStore(base.postgres_dsn)
    docs: dict[str, dict[str, Any]] = {}
    try:
        for kind, runner in (
            ("success", capture_success),
            ("injected_failure", capture_injected_failure),
        ):
            _reset_and_seed(store, visit_date)
            db_name = f"shramii_traces_{uuid.uuid4().hex[:8]}"
            mongo = MongoStore(base.mongo_uri, db_name, timeout_ms=2000)
            try:
                mongo.ensure_indexes()
                docs[kind] = runner(store, mongo, base, visit_date)
            finally:
                try:
                    mongo._client.drop_database(db_name)  # noqa: SLF001 - cleanup
                finally:
                    mongo.close()
    except Exception as exc:
        print(
            "Could not capture traces: "
            f"{type(exc).__name__}: {exc}\n"
            "Check that PostgreSQL and MongoDB are reachable with POSTGRES_DSN and MONGO_URI "
            "from .env (for example: docker compose up -d).",
            file=sys.stderr,
        )
        return 2
    finally:
        store.close()

    traces_dir = Path(args.traces_dir)
    traces_dir.mkdir(parents=True, exist_ok=True)
    for filename, key in (
        ("success_trace.json", "success"),
        ("injected_failure_trace.json", "injected_failure"),
    ):
        path = traces_dir / filename
        path.write_text(
            json.dumps(docs[key], ensure_ascii=False, indent=2, default=str) + "\n",
            encoding="utf-8",
            newline="\n",
        )
    markdown = render_markdown(
        docs["success"],
        docs["injected_failure"],
        generated_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
        visit_date=visit_date,
    )
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(markdown, encoding="utf-8", newline="\n")
    print(f"wrote {out_path} and {traces_dir / '*.json'}")
    print(
        "LangSmith: "
        + (
            "live URLs captured"
            if docs["success"]["trace"]["langsmith_url"]
            else "not configured (local structured trace fallback)"
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
