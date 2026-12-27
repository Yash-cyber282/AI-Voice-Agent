"""Day-run service behind the API routes.

The FastAPI layer in :mod:`app.main` stays thin: it validates the HTTP shape
and maps errors to the shared ``{code, message}`` body. Everything else lives
here so it can also be exercised from tests without HTTP:

* start a day run (one active run at a time), seed the mock day if it is empty
* resume the LangGraph run with one customer input (dtmf / speech / no_answer)
* submit the dispatcher review and turn a rejected review into a 409 conflict
* build ``RunView`` responses and the schedule / escalation queries

A single process-wide lock plus the Postgres ``runs`` partial unique index
protect the one-active-run rule and stop two inputs racing on the same turn.
"""

from __future__ import annotations

import logging
import threading
import uuid
from datetime import date, timedelta
from typing import Any

from langgraph.types import Command

from app.config import Settings
from app.db.mongo import MongoStore
from app.db.postgres import ActiveRunExistsError, PostgresStore
from app.domain.scheduler import build_schedule_board
from app.domain.schemas import (
    CallPrompt,
    CallView,
    EscalationsView,
    Handoff,
    InputRequest,
    InputType,
    LogEntry,
    Progress,
    ReviewRequest,
    RunStatus,
    RunView,
    ScheduleView,
    TranscriptTurn,
)
from app.graph import new_initial_state
from app.llm.model import ModelGateway, trace_config
from app.rag.faq import FaqService
from scripts.seed import seed_day

logger = logging.getLogger(__name__)

_VALID_DTMF = frozenset("0123456789*#")


# ---------------------------------------------------------------------------
# Errors (mapped to HTTP status + shared error shape in app.main)
# ---------------------------------------------------------------------------


class ServiceError(Exception):
    """A request the service refuses; the API turns it into ``{code, message}``."""

    status_code = 400
    code = "SERVICE_ERROR"

    def __init__(
        self, message: str, *, code: str | None = None, details: Any | None = None
    ) -> None:
        super().__init__(message)
        self.message = message
        self.details = details
        if code:
            self.code = code


class RunNotFoundError(ServiceError):
    status_code = 404
    code = "RUN_NOT_FOUND"


class RunStateError(ServiceError):
    status_code = 409


class StaleTurnError(ServiceError):
    status_code = 409
    code = "STALE_TURN"


class InvalidInputError(ServiceError):
    status_code = 422
    code = "INVALID_INPUT"


class ActiveRunConflictError(ServiceError):
    status_code = 409
    code = "ACTIVE_RUN_EXISTS"


class RunAlreadyCommittedError(ServiceError):
    status_code = 409
    code = "RUN_ALREADY_COMMITTED"


class ReviewRejectedError(ServiceError):
    status_code = 409
    code = "REVIEW_CONFLICT"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _handoff_sort_key(handoff: dict[str, Any]) -> tuple[int, str, str]:
    return (
        0 if handoff.get("priority") == "urgent" else 1,
        str(handoff.get("created_at") or ""),
        str(handoff.get("id") or ""),
    )


def _sorted_handoffs(handoffs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Urgent first, then oldest first — the human queue order."""
    return sorted(handoffs, key=_handoff_sort_key)


def _prompt_from_snapshot(snapshot: Any) -> dict[str, Any] | None:
    """The payload of the LangGraph ``interrupt()`` the run is waiting on."""
    for task in getattr(snapshot, "tasks", ()) or ():
        for item in getattr(task, "interrupts", ()) or ():
            value = getattr(item, "value", None)
            if isinstance(value, dict):
                return dict(value)
    return None


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


class RunService:
    """Owns the graph handle and exposes one method per API action."""

    def __init__(
        self,
        *,
        settings: Settings,
        store: PostgresStore,
        mongo: MongoStore,
        gateway: ModelGateway,
        faq: FaqService,
        graph: Any,
    ) -> None:
        self.settings = settings
        self.store = store
        self.mongo = mongo
        self.gateway = gateway
        self.faq = faq
        self.graph = graph
        self._lock = threading.RLock()

    # -- config / snapshots ------------------------------------------------

    def _config(self, run_id: str, *, operation: str = "run") -> dict[str, Any]:
        config: dict[str, Any] = {"configurable": {"thread_id": run_id}}
        config.update(
            trace_config(
                run_name=f"shramii-{operation}",
                tags=["shramii", "api", operation],
                run_id=run_id,
                prompt_version=self.gateway.prompt_version,
            )
        )
        return config

    def _snapshot(self, run_id: str) -> Any:
        return self.graph.get_state(self._config(run_id))

    # -- run lifecycle -----------------------------------------------------

    def start_run(self, visit_date: date | None = None) -> RunView:
        """Start a fresh day run; 409 if another run is still active."""
        visit_date = visit_date or (date.today() + timedelta(days=1))
        with self._lock:
            active = self.store.active_run()
            if active is not None:
                raise self._active_conflict(active)
            # One graph run per visit date: a committed day cannot be re-run
            # (it would dial only the remaining visits on top of final data).
            existing = self.store.latest_run_for_date(visit_date)
            if existing is not None and existing["status"] == RunStatus.COMPLETED.value:
                raise RunAlreadyCommittedError(
                    f"Visit date {visit_date.isoformat()} already has a committed "
                    "run; choose another date (or reset the demo database).",
                    details={
                        "run_id": existing["run_id"],
                        "visit_date": visit_date.isoformat(),
                        "status": existing["status"],
                    },
                )
            # Demo convenience: an empty date gets the mock seeded day, so a
            # fresh clone can run the whole day from the UI without a seed step.
            if self.store.count_visits(visit_date) == 0:
                seed_day(self.store, visit_date)
                logger.info("Seeded mock day for %s", visit_date.isoformat())
            run_id = f"run-{visit_date.strftime('%Y%m%d')}-{uuid.uuid4().hex[:8]}"
            try:
                self.store.create_run(run_id, visit_date)
            except ActiveRunExistsError as exc:
                raise self._active_conflict(self.store.active_run()) from exc
            try:
                self.graph.invoke(
                    new_initial_state(run_id, visit_date.isoformat()),
                    self._config(run_id, operation="start"),
                )
            except Exception:
                logger.exception("Run %s failed to start", run_id)
                self.store.update_run_status(run_id, RunStatus.FAILED)
                raise
            return self._view(run_id)

    def _active_conflict(self, active: dict[str, Any] | None) -> ActiveRunConflictError:
        message = (
            "A run is already active; finish or commit it before starting another one."
        )
        if active:
            message = (
                f"Run {active['run_id']} is still active "
                f"({active['status']}); finish or commit it first."
            )
        return ActiveRunConflictError(message, details=active)

    def get_run(self, run_id: str) -> RunView:
        with self._lock:
            return self._view(run_id)

    def submit_input(self, run_id: str, payload: InputRequest) -> RunView:
        """Resume the awaited prompt once; rejects stale turns with 409."""
        with self._lock:
            run = self._require_run(run_id)
            snapshot = self._snapshot(run_id)
            prompt = _prompt_from_snapshot(snapshot)
            if prompt is None:
                raise RunStateError(
                    "The run is not waiting for a customer input.",
                    code="RUN_NOT_AWAITING_INPUT",
                    details={"status": run["status"]},
                )
            if prompt.get("kind") == "review":
                raise RunStateError(
                    "All calls are done; the run is waiting for the dispatcher review.",
                    code="RUN_AWAITING_REVIEW",
                    details={"turn_id": prompt.get("turn_id")},
                )
            if payload.turn_id != prompt.get("turn_id"):
                raise StaleTurnError(
                    "This turn is stale; refresh the run and answer the current prompt.",
                    details={
                        "expected_turn_id": prompt.get("turn_id"),
                        "received_turn_id": payload.turn_id,
                        "visit_id": prompt.get("visit_id"),
                        "step": prompt.get("step"),
                    },
                )
            resume = self._resume_value(payload)
            self.graph.invoke(
                Command(resume=resume),
                self._config(run_id, operation="input"),
            )
            return self._view(run_id)

    def submit_review(self, run_id: str, payload: ReviewRequest) -> RunView:
        """Resume the review pause with dispatcher actions (atomic in Postgres)."""
        with self._lock:
            run = self._require_run(run_id)
            snapshot = self._snapshot(run_id)
            prompt = _prompt_from_snapshot(snapshot)
            if run["status"] != RunStatus.AWAITING_REVIEW.value or (
                prompt is None or prompt.get("kind") != "review"
            ):
                raise RunStateError(
                    "The run is not waiting for a review.",
                    code="RUN_NOT_AWAITING_REVIEW",
                    details={"status": run["status"]},
                )
            actions = [action.model_dump(mode="json") for action in payload.actions]
            self.graph.invoke(
                Command(resume={"actions": actions}),
                self._config(run_id, operation="review"),
            )
            snapshot = self._snapshot(run_id)
            prompt = _prompt_from_snapshot(snapshot)
            error = (prompt or {}).get("error") or {}
            if error.get("code") == "REVIEW_CONFLICT":
                conflicts = list(error.get("details") or [])
                # The graph rolled the batch back and is paused at review
                # again with a fresh turn id; reflect that in the runs row.
                self.store.update_run_status(run_id, RunStatus.AWAITING_REVIEW)
                message = "; ".join(
                    str(item.get("message") or "Review action rejected")
                    for item in conflicts
                )
                raise ReviewRejectedError(
                    message or "Review actions conflict with the current schedule.",
                    details=conflicts,
                )
            return self._view(run_id)

    # -- queries -----------------------------------------------------------

    def schedule(self, visit_date: date) -> ScheduleView:
        board = build_schedule_board(
            visit_date,
            self.store.technician_capacity(visit_date),
            self.store.schedule_rows(visit_date),
        )
        return ScheduleView.model_validate(board)

    def escalations(self, visit_date: date) -> EscalationsView:
        """Handoffs of the latest run for a date, urgent first."""
        run = self.store.latest_run_for_date(visit_date)
        if run is None:
            return EscalationsView(date=visit_date, run_id=None, escalations=[])
        snapshot = self._snapshot(run["run_id"])
        values = dict(getattr(snapshot, "values", None) or {})
        handoffs = list(values.get("handoffs") or [])
        return EscalationsView(
            date=visit_date,
            run_id=run["run_id"],
            escalations=[
                Handoff.model_validate(item) for item in _sorted_handoffs(handoffs)
            ],
        )

    # -- internals ---------------------------------------------------------

    def _require_run(self, run_id: str) -> dict[str, Any]:
        run = self.store.get_run(run_id)
        if run is None:
            raise RunNotFoundError(f"Run {run_id!r} does not exist.")
        return run

    def _resume_value(self, payload: InputRequest) -> dict[str, Any]:
        if payload.type == InputType.DTMF:
            raw = (payload.value or "").strip()
            if len(raw) != 1 or raw not in _VALID_DTMF:
                raise InvalidInputError(
                    "dtmf value must be one key (0-9, * or #); "
                    "a wrong key such as 7 is accepted and recorded as an invalid choice"
                )
            return {"type": "dtmf", "value": raw}
        if payload.type == InputType.SPEECH:
            text = (payload.value or "").strip()
            if not text:
                raise InvalidInputError("speech value must not be empty")
            limit = self.settings.max_speech_chars
            if len(text) > limit:
                raise InvalidInputError(
                    f"speech value is too long ({len(text)} characters); "
                    f"the limit is {limit} characters"
                )
            return {"type": "speech", "value": text}
        return {"type": "no_answer"}

    def _derive_status(
        self,
        prompt: dict[str, Any] | None,
        values: dict[str, Any],
        stored_status: RunStatus,
    ) -> RunStatus:
        """Keep the runs row in step with the graph's awaited prompt."""
        if prompt is None:
            if values.get("phase") == "done":
                return RunStatus.COMPLETED
            return stored_status if stored_status == RunStatus.FAILED else RunStatus.FAILED
        if prompt.get("kind") == "review":
            return RunStatus.AWAITING_REVIEW
        return RunStatus.AWAITING_INPUT

    def _view(self, run_id: str) -> RunView:
        run = self._require_run(run_id)
        stored_status = RunStatus(run["status"])
        snapshot = self._snapshot(run_id)
        values = dict(getattr(snapshot, "values", None) or {})
        prompt = _prompt_from_snapshot(snapshot)
        if values:
            status = self._derive_status(prompt, values, stored_status)
        else:
            status = (
                stored_status
                if stored_status in (RunStatus.COMPLETED, RunStatus.FAILED)
                else RunStatus.FAILED
            )
        if status != stored_status:
            self.store.update_run_status(run_id, status)

        handoffs_raw = list(values.get("handoffs") or [])
        handoffs = [
            Handoff.model_validate(item) for item in _sorted_handoffs(handoffs_raw)
        ]
        alerts = [Handoff.model_validate(item) for item in values.get("alerts") or []]
        log = [LogEntry.model_validate(item) for item in values.get("log") or []]

        call_raw = values.get("call")
        call_view: CallView | None = None
        if call_raw:
            call_view = CallView(
                visit_id=call_raw.get("visit_id"),
                customer_name=call_raw.get("customer_name"),
                language=call_raw.get("language"),
                attempt=call_raw.get("attempt"),
                purpose=call_raw.get("purpose"),
                active=call_raw.get("call_status") == "active",
                outcome=call_raw.get("outcome"),
                turns=[
                    TranscriptTurn.model_validate(turn)
                    for turn in call_raw.get("turns") or []
                ],
            )

        results = dict(values.get("results") or {})
        total = int(
            values.get("queue_total")
            if values.get("queue_total") is not None
            else len(values.get("day_visits") or [])
        )
        called = len(results)
        progress = Progress(
            total=total,
            called=called,
            remaining=max(0, total - called),
            confirmed=sum(1 for outcome in results.values() if outcome == "confirmed"),
            cancelled=sum(1 for outcome in results.values() if outcome == "cancelled"),
            handoffs_open=sum(1 for item in handoffs_raw if item.get("status") == "open"),
        )

        schedule_raw = values.get("schedule")
        return RunView(
            run_id=run_id,
            visit_date=date.fromisoformat(str(run["visit_date"])[:10]),
            status=status,
            prompt=CallPrompt.model_validate(prompt) if prompt else None,
            reply=values.get("reply"),
            alerts=alerts,
            call=call_view,
            handoffs=handoffs,
            log=log,
            schedule=ScheduleView.model_validate(schedule_raw) if schedule_raw else None,
            progress=progress,
        )
