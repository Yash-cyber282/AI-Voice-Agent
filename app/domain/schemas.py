"""Domain schemas, enums and API contract models.

This module is the bottom of the dependency graph: it imports nothing else
from the app (section 7 of the plan). Everything here is plain data plus small
normalisation helpers, so it can be reused by the model layer, the graph, the
database layer and the API.
"""

from __future__ import annotations

import re
from datetime import date
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# ---------------------------------------------------------------------------
# Constants shared across the app
# ---------------------------------------------------------------------------

SLOT_CODES: tuple[str, ...] = ("10-12", "12-14", "14-16", "16-18")
SLOT_LABELS: dict[str, str] = {
    "10-12": "10 am to 12 pm",
    "12-14": "12 pm to 2 pm",
    "14-16": "2 pm to 4 pm",
    "16-18": "4 pm to 6 pm",
}
SLOT_LABELS_HI: dict[str, str] = {
    "10-12": "सुबह 10 से दोपहर 12 बजे",
    "12-14": "दोपहर 12 से 2 बजे",
    "14-16": "दोपहर 2 से शाम 4 बजे",
    "16-18": "शाम 4 से 6 बजे",
}

#: Three invalid key presses in total, then the call is handed to a human.
MAX_MENU_KEYS = 3
#: One retry after "no answer" (two attempts in total).
MAX_CALL_ATTEMPTS = 2
#: Open-ended detail questions are re-asked this many times before a handoff.
MAX_DETAIL_TRIES = 2


class Language(StrEnum):
    EN = "en"
    HI = "hi"
    HINGLISH = "hinglish"


class Intent(StrEnum):
    CONFIRM = "confirm"
    CANCEL = "cancel"
    RESCHEDULE = "reschedule"
    QUESTION = "question"
    OPT_OUT = "opt_out"
    UNCLEAR = "unclear"


class SlotCertainty(StrEnum):
    FIRM = "firm"
    TENTATIVE = "tentative"


class SlotCode(StrEnum):
    S10_12 = "10-12"
    S12_14 = "12-14"
    S14_16 = "14-16"
    S16_18 = "16-18"


class VisitStatus(StrEnum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    CANCELLED = "cancelled"
    NEEDS_HUMAN = "needs_human"
    URGENT = "urgent"
    DO_NOT_CALL = "do_not_call"
    RESCHEDULE_PENDING = "reschedule_pending"
    WAITING = "waiting"
    DECLINED = "declined"


class ScheduleStatus(StrEnum):
    HELD = "held"
    BOOKED = "booked"
    RELEASED = "released"


class WaitingStatus(StrEnum):
    WAITING = "waiting"
    OFFERED = "offered"
    PLACED = "placed"
    DECLINED = "declined"
    CLOSED = "closed"


class HandoffPriority(StrEnum):
    URGENT = "urgent"
    NORMAL = "normal"


class HandoffStatus(StrEnum):
    OPEN = "open"
    RESOLVED = "resolved"


class ReviewActionType(StrEnum):
    ASSIGN = "assign"
    CANCEL = "cancel"
    KEEP_HELD = "keep_held"


class RunStatus(StrEnum):
    AWAITING_INPUT = "awaiting_input"
    AWAITING_REVIEW = "awaiting_review"
    COMPLETED = "completed"
    FAILED = "failed"


class InputType(StrEnum):
    DTMF = "dtmf"
    SPEECH = "speech"
    NO_ANSWER = "no_answer"


# ---------------------------------------------------------------------------
# Slot normalisation
# ---------------------------------------------------------------------------

_SLOT_ALIASES: dict[str, str] = {
    "10-12": "10-12",
    "10-12pm": "10-12",
    "10am-12pm": "10-12",
    "10:00-12:00": "10-12",
    "10to12": "10-12",
    "10-12:00": "10-12",
    "12-14": "12-14",
    "12-2": "12-14",
    "12pm-2pm": "12-14",
    "12:00-14:00": "12-14",
    "12to2": "12-14",
    "12-2pm": "12-14",
    "14-16": "14-16",
    "2-4": "14-16",
    "2pm-4pm": "14-16",
    "2-4pm": "14-16",
    "14:00-16:00": "14-16",
    "2to4": "14-16",
    "16-18": "16-18",
    "4-6": "16-18",
    "4pm-6pm": "16-18",
    "4-6pm": "16-18",
    "16:00-18:00": "16-18",
    "4to6": "16-18",
}

_SLOT_RE = re.compile(r"^(\d{1,2})(?::00)?\s*(?:am|pm)?\s*-\s*(\d{1,2})(?::00)?\s*(?:am|pm)?$")


def normalize_slot(value: Any) -> str | None:
    """Map common slot spellings ("2-4 pm", "14:00-16:00") to a slot code.

    Returns ``None`` for anything that is not one of the four slot windows.
    """
    if value is None:
        return None
    if isinstance(value, SlotCode):
        return value.value
    text = str(value).strip().lower().replace("–", "-").replace("—", "-")
    text = text.replace(".", "").replace(" ", "")
    if not text:
        return None
    if text in _SLOT_ALIASES:
        return _SLOT_ALIASES[text]
    match = _SLOT_RE.match(text)
    if not match:
        return None
    start, end = int(match.group(1)), int(match.group(2))
    if start < 9:  # "2-4" written without pm
        start, end = start + 12, end + 12
    candidate = f"{start}-{end}"
    if candidate in SLOT_CODES:
        return candidate
    return None


# ---------------------------------------------------------------------------
# Model structured-output schemas
# ---------------------------------------------------------------------------


class Extraction(BaseModel):
    """The extraction format from section 8 of the architecture plan."""

    model_config = ConfigDict(extra="ignore")

    intent: Intent
    appliance: str | None = None
    problem: str | None = None
    landmark: str | None = None
    preferred_slot: SlotCode | None = None
    slot_certainty: SlotCertainty | None = None
    urgent: bool = False
    urgency_reason: str | None = None
    language: Language | None = None

    @field_validator("appliance", "problem", "landmark", "urgency_reason", mode="before")
    @classmethod
    def _clean_text(cls, value: Any) -> str | None:
        if value is None:
            return None
        text = " ".join(str(value).split()).strip()
        if not text or text.lower() in {"null", "none", "n/a", "na"}:
            return None
        return text[:300]

    @field_validator("preferred_slot", mode="before")
    @classmethod
    def _coerce_slot(cls, value: Any) -> str | None:
        if value is None:
            return None
        normalized = normalize_slot(value)
        if normalized is None:
            raise ValueError(f"preferred_slot must be one of {SLOT_CODES}")
        return normalized

    @field_validator("appliance", mode="before")
    @classmethod
    def _normalize_appliance(cls, value: Any) -> str | None:
        if value is None:
            return None
        text = str(value).strip().lower().replace("-", "_").replace(" ", "_")
        aliases = {
            "fridge": "refrigerator",
            "ac": "air_conditioner",
            "a_c": "air_conditioner",
            "microwave": "microwave_oven",
            "geyser": "water_heater",
            "fan": "ceiling_fan",
            "cooler": "air_cooler",
        }
        return aliases.get(text, text) or None


class FaqAnswer(BaseModel):
    """Structured answer produced from retrieved FAQ and price-list entries."""

    model_config = ConfigDict(extra="ignore")

    answered: bool
    answer: str = Field(default="", max_length=600)


# ---------------------------------------------------------------------------
# Graph-level records (kept as plain JSON-like dicts in graph state)
# ---------------------------------------------------------------------------


class Handoff(BaseModel):
    """A case sent to a human, with a one-line reason (F6)."""

    id: str
    visit_id: int | None
    call_id: str | None = None
    customer_name: str | None = None
    priority: HandoffPriority = HandoffPriority.NORMAL
    reason_code: str
    reason: str
    agent: str
    status: HandoffStatus = HandoffStatus.OPEN
    resolution: str | None = None
    resolution_note: str | None = None
    created_at: str
    resolved_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


class LogEntry(BaseModel):
    """One explainable decision: reason code + one line of text (F6)."""

    seq: int
    at: str
    visit_id: int | None = None
    agent: str
    decision: str
    reason_code: str
    reason: str
    sent_to_human: bool = False

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


class TranscriptTurn(BaseModel):
    role: Literal["agent", "customer", "system"]
    text: str
    input_type: str | None = None
    key: str | None = None
    at: str


# ---------------------------------------------------------------------------
# API contract
# ---------------------------------------------------------------------------


class RunCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    visit_date: date | None = None


class InputRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    turn_id: str = Field(min_length=1, max_length=120)
    type: InputType
    value: str | None = None

    @field_validator("type", mode="before")
    @classmethod
    def _lower_type(cls, value: Any) -> Any:
        return value.strip().lower() if isinstance(value, str) else value


class ReviewAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    visit_id: int
    action: ReviewActionType
    technician_id: int | None = None
    slot: SlotCode | None = None
    note: str | None = Field(default=None, max_length=300)

    @field_validator("action", mode="before")
    @classmethod
    def _lower_action(cls, value: Any) -> Any:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("slot", mode="before")
    @classmethod
    def _slot(cls, value: Any) -> Any:
        if value is None or value == "":
            return None
        normalized = normalize_slot(value)
        if normalized is None:
            raise ValueError(f"slot must be one of {SLOT_CODES}")
        return normalized

    @field_validator("note", mode="before")
    @classmethod
    def _note(cls, value: Any) -> Any:
        if isinstance(value, str):
            value = value.strip()
            return value or None
        return value

    @model_validator(mode="after")
    def _check_action_fields(self) -> ReviewAction:
        if self.action == ReviewActionType.ASSIGN:
            if self.technician_id is None or self.slot is None:
                raise ValueError("assign needs both technician_id and slot")
        elif self.technician_id is not None or self.slot is not None:
            raise ValueError(f"{self.action.value} does not take technician_id or slot")
        return self


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: An empty list is valid: it commits a day that has no open handoffs.
    actions: list[ReviewAction] = Field(default_factory=list, max_length=100)


class PromptOption(BaseModel):
    key: str
    label: str


class CallPrompt(BaseModel):
    """What the simulator shows while the graph waits for the next input."""

    kind: Literal["input", "review"]
    turn_id: str
    text: str
    step: str | None = None
    visit_id: int | None = None
    customer_name: str | None = None
    language: str | None = None
    attempt: int | None = None
    purpose: str | None = None
    options: list[PromptOption] = Field(default_factory=list)
    handoffs: list[Handoff] = Field(default_factory=list)
    #: Present on a review prompt after a rejected submission (REVIEW_CONFLICT).
    error: dict[str, Any] | None = None


class CallView(BaseModel):
    visit_id: int | None = None
    customer_name: str | None = None
    language: str | None = None
    attempt: int | None = None
    purpose: str | None = None
    active: bool = False
    outcome: str | None = None
    turns: list[TranscriptTurn] = Field(default_factory=list)


class Progress(BaseModel):
    total: int = 0
    called: int = 0
    remaining: int = 0
    confirmed: int = 0
    cancelled: int = 0
    handoffs_open: int = 0


class RunView(BaseModel):
    run_id: str
    visit_date: date
    status: RunStatus
    prompt: CallPrompt | None = None
    reply: str | None = None
    alerts: list[Handoff] = Field(default_factory=list)
    call: CallView | None = None
    handoffs: list[Handoff] = Field(default_factory=list)
    log: list[LogEntry] = Field(default_factory=list)
    schedule: ScheduleView | None = None
    progress: Progress = Field(default_factory=Progress)


class RunSummary(BaseModel):
    run_id: str
    visit_date: date
    status: RunStatus
    created_at: str | None = None
    updated_at: str | None = None


class ScheduleRow(BaseModel):
    technician_id: int
    technician_name: str
    slot_code: str
    visit_id: int
    schedule_status: str
    reason: str
    customer_name: str
    phone: str
    language: str
    appliance: str
    problem: str | None = None
    landmark: str | None = None
    visit_status: str


class ScheduleSlot(BaseModel):
    slot_code: str
    visit_id: int | None = None
    schedule_status: str | None = None
    reason: str | None = None
    customer_name: str | None = None
    phone: str | None = None
    language: str | None = None
    appliance: str | None = None
    problem: str | None = None
    landmark: str | None = None
    visit_status: str | None = None


class TechnicianSchedule(BaseModel):
    technician_id: int
    technician_name: str
    slots: list[ScheduleSlot]


class ScheduleView(BaseModel):
    date: date
    technicians: list[TechnicianSchedule] = Field(default_factory=list)
    rows: list[ScheduleRow] = Field(default_factory=list)
    summary: dict[str, int] = Field(default_factory=dict)


class EscalationsView(BaseModel):
    date: date
    run_id: str | None = None
    escalations: list[Handoff] = Field(default_factory=list)


class ErrorBody(BaseModel):
    code: str
    message: str
    details: Any | None = None


# Resolve the API models once all referenced types above are defined.
for _model in (
    CallPrompt,
    CallView,
    Progress,
    RunView,
    ScheduleRow,
    ScheduleSlot,
    TechnicianSchedule,
    ScheduleView,
    EscalationsView,
    ErrorBody,
):
    _model.model_rebuild()
