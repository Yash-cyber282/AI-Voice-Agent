"""Deterministic fake chat model used when no Gemini key is configured.

The fake model is a real LangChain ``BaseChatModel`` that goes through the same
``with_structured_output(schema, method="json_schema")`` path as Gemini, so the
graph, prompts, retries and tests run without a network or API key.

It only *reads language* (intent keywords, time expressions, urgency/opt-out
phrases, FAQ context lines). Every routing, scheduling and safety decision is
still made by plain Python in ``app.domain`` and ``app.graph``.
"""

from __future__ import annotations

import json
import re
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable, RunnableConfig, RunnableSerializable
from pydantic import BaseModel

from app.domain.rules import (
    _first_match,
    _norm,
    check_guards,
    detect_language,
    find_away_phrase,
    keyword_intent,
    meaningful_text,
)
from app.domain.schemas import Extraction, FaqAnswer, Intent, SlotCertainty

# ---------------------------------------------------------------------------
# Time expressions (language reading, not policy)
# ---------------------------------------------------------------------------

#: Explicit two-hour windows written as a range, e.g. "2-4 pm", "14 to 16".
_RANGE_SLOT_PATTERNS: tuple[tuple[str, str], ...] = (
    (
        "10-12",
        r"(?<!\d)10(?::00)?\s*(?:am|baje|am se)?\s*(?:-|to|se|से|taa?)\s*"
        r"12(?::00)?\s*(?:pm|baje|bje|बजे)?",
    ),
    (
        "12-14",
        r"(?<!\d)12(?::00)?\s*(?:pm|baje)?\s*(?:-|to|se|से|taa?)\s*(?:2|14)(?::00)?\s*(?:pm|baje|bje|बजे)?",
    ),
    (
        "14-16",
        r"(?<!\d)(?:14|2)(?::00)?\s*(?:pm|baje)?\s*(?:-|to|se|से|taa?)\s*(?:16|4)(?::00)?\s*(?:pm|baje|bje|बजे)?",
    ),
    (
        "16-18",
        r"(?<!\d)(?:16|4)(?::00)?\s*(?:pm|baje)?\s*(?:-|to|se|से|taa?)\s*(?:18|6)(?::00)?\s*(?:pm|baje|bje|बजे)?",
    ),
)

#: A single hour mention, e.g. "at 2 pm", "shaam 4 baje", "12 बजे".
_SINGLE_HOUR_SLOT_PATTERNS: tuple[tuple[str, str], ...] = (
    ("10-12", r"(?<!\d)10(?::00)?\s*(?:am|baje|bje|बजे|o'clock|oclock)"),
    (
        "12-14",
        r"(?<!\d)12(?::00)?\s*(?:pm|baje|bje|बजे|o'clock|oclock)|दोपहर\s*12|dopahar\s*12|dopahar\s*me\s*12",
    ),
    (
        "14-16",
        r"(?<!\d)(?:14|2)(?::00)?\s*(?:pm|baje|bje|बजे|o'clock|oclock)|दोपहर\s*2|dopahar\s*2|afternoon\s*(?:at\s*)?2",
    ),
    (
        "16-18",
        r"(?<!\d)(?:16|4)(?::00)?\s*(?:pm|baje|bje|बजे|o'clock|oclock)|शाम\s*4|shaam\s*4|sham\s*4",
    ),
)

#: Vague time-of-day expressions -> (slot code, always tentative).
_VAGUE_SLOT_PHRASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "14-16",
        (
            "after lunch",
            "post lunch",
            "after-lunch",
            "lunch ke baad",
            "lunch ke baad",
            "lunch bad",
            "lunch ke paschat",
            "दोपहर के बाद",
            "लंच के बाद",
            "खाने के बाद",
        ),
    ),
    (
        "12-14",
        (
            "before lunch",
            "pre lunch",
            "lunch se pehle",
            "lunch ke pehle",
            "दोपहर से पहले",
            "लंच से पहले",
        ),
    ),
    ("14-16", ("afternoon", "दोपहर", "dopahar", "dopehar", "दोपहर में")),
    ("10-12", ("morning", "subah", "सुबह", "सुबह में", "सुबह को")),
    ("16-18", ("evening", "shaam", "sham", "शाम", "शाम को")),
)

_HEDGE_PHRASES: tuple[str, ...] = (
    "maybe",
    "may be",
    "perhaps",
    "probably",
    "around",
    "about",
    "approx",
    "approximately",
    "roughly",
    "sort of",
    "kind of",
    "shayad",
    "lagbhag",
    "aas paas",
    "aas-paas",
    "kareeb",
    "शायद",
    "लगभग",
    "आसपास",
    "करीब",
)

# Single question words only count at the start of the utterance; otherwise
# "not sure what to say" would wrongly look like a question.
_QUESTION_STARTERS: frozenset[str] = frozenset(
    {
        "what",
        "how",
        "when",
        "where",
        "why",
        "who",
        "which",
        "whose",
        "whom",
        "does",
        "kaise",
        "kab",
        "kahan",
        "kitna",
        "kitne",
        "kitni",
        "kyun",
        "kyu",
        "kaun",
        "kaunsa",
        "kaunsi",
        "kaunse",
        "कैसे",
        "कब",
        "कहाँ",
        "कितना",
        "कितने",
        "कितनी",
        "क्यों",
        "कौन",
        "कौनसा",
    }
)

# Multi-word question openings are unambiguous wherever they occur; "kya" is
# included because it turns a Hindi/Hinglish sentence into a question anywhere.
_QUESTION_PHRASES: tuple[str, ...] = (
    "do you",
    "did you",
    "can you",
    "could you",
    "would you",
    "will you",
    "is it",
    "is there",
    "are you",
    "are there",
    "should i",
    "have you",
    "kya",
    "क्या",
)

_QUESTION_FILLERS: frozenset[str] = frozenset(
    {"so", "and", "but", "ok", "okay", "well", "aur", "to", "toh"}
)

_APPLIANCE_WORDS: tuple[tuple[str, str], ...] = (
    ("washing_machine", "washing machine"),
    ("washing_machine", "washer"),
    ("refrigerator", "refrigerator"),
    ("refrigerator", "fridge"),
    ("air_conditioner", "air conditioner"),
    ("air_conditioner", " ac "),
    ("microwave_oven", "microwave"),
    ("water_heater", "water heater"),
    ("water_heater", "geyser"),
    ("ceiling_fan", "ceiling fan"),
    ("ceiling_fan", "fan"),
    ("dishwasher", "dishwasher"),
    ("air_cooler", "air cooler"),
    ("air_cooler", "cooler"),
)


def parse_slot_preference(text: str | None) -> tuple[str | None, str | None]:
    """Read a preferred slot and its certainty from customer words.

    * explicit window ("2 to 4 pm", "14-16", "12 baje") -> ``(slot, "firm")``
    * vague time ("after lunch, maybe", "evening")       -> ``(slot, "tentative")``
    * a hedge word next to an explicit window            -> ``(slot, "tentative")``

    Returns ``(None, None)`` when no time expression is present.
    """
    if not text:
        return None, None
    normalized = _norm(text)
    hedge = _first_match(normalized, _HEDGE_PHRASES) is not None

    for slot, pattern in _RANGE_SLOT_PATTERNS:
        if re.search(pattern, normalized):
            return slot, "tentative" if hedge else "firm"

    vague_slot: str | None = None
    for slot, phrases in _VAGUE_SLOT_PHRASES:
        if _first_match(normalized, phrases) is not None:
            vague_slot = slot
            break
    if vague_slot is not None:
        return vague_slot, "tentative"

    for slot, pattern in _SINGLE_HOUR_SLOT_PATTERNS:
        if re.search(pattern, normalized):
            return slot, "tentative" if hedge else "firm"

    return None, None


def _looks_like_question(normalized: str) -> bool:
    if "?" in normalized:
        return True
    if _first_match(normalized, _QUESTION_PHRASES) is not None:
        return True
    words = [w.strip(",.!;:\"'") for w in normalized.split()]
    words = [w for w in words if w]
    while words and words[0] in _QUESTION_FILLERS:
        words.pop(0)
    return bool(words) and words[0] in _QUESTION_STARTERS


def _classify_intent(text: str, urgent: bool, opt_out: bool) -> Intent:
    if opt_out:
        return Intent.OPT_OUT
    # Explicit words win over everything else; urgency itself is carried by
    # the separate ``urgent`` flag, which the graph checks before the intent.
    explicit = keyword_intent(text)
    if explicit is not None:
        return Intent(explicit)
    if find_away_phrase(text) is not None:
        return Intent.RESCHEDULE
    if not urgent and _looks_like_question(_norm(text)):
        return Intent.QUESTION
    return Intent.UNCLEAR


def _detect_appliance(text: str) -> str | None:
    padded = f" {_norm(text)} "
    for appliance, word in _APPLIANCE_WORDS:
        if word in padded:
            return appliance
    return None


def _marker_block(text: str, start: str, end: str) -> str:
    # Markers always sit on their own lines: "<START>\n<data>\n<END>".
    match = re.search(
        r"^" + re.escape(start) + r"\n(.*?)\n" + re.escape(end) + r"$",
        text,
        re.DOTALL | re.MULTILINE,
    )
    return match.group(1).strip() if match else ""


def _meta_value(text: str, key: str) -> str | None:
    match = re.search(rf"^{re.escape(key)}:\s*(.+)$", text, re.MULTILINE)
    return match.group(1).strip() if match else None


def _read_extraction(prompt_text: str) -> Extraction:
    utterance = _marker_block(prompt_text, "UTTERANCE_START", "UTTERANCE_END")
    step = (_meta_value(prompt_text, "STEP") or "").lower()
    guards = check_guards(utterance)

    intent = _classify_intent(utterance, guards.urgent, guards.opt_out)
    slot, certainty = parse_slot_preference(utterance)

    problem = None
    landmark = None
    if step == "problem" and meaningful_text(utterance) and not guards.opt_out:
        problem = " ".join(utterance.split())[:300]
    if step == "landmark" and meaningful_text(utterance) and not guards.opt_out:
        landmark = " ".join(utterance.split())[:300]

    urgency_reason = f"keyword: {guards.urgent_phrase}" if guards.urgent else None

    return Extraction(
        intent=intent,
        appliance=_detect_appliance(utterance),
        problem=problem,
        landmark=landmark,
        preferred_slot=slot,
        slot_certainty=SlotCertainty(certainty) if certainty else None,
        urgent=guards.urgent,
        urgency_reason=urgency_reason,
        language=detect_language(utterance),
    )


def _read_faq_answer(prompt_text: str) -> FaqAnswer:
    context = _marker_block(prompt_text, "CONTEXT_START", "CONTEXT_END")
    lines = [line.strip() for line in context.splitlines() if line.strip()]
    if not lines:
        return FaqAnswer(answered=False, answer="")
    # Context lines look like: "- [fee_visit] <answer text>".
    first = lines[0]
    answer = re.sub(r"^-\s*\[[^\]]+\]\s*", "", first).strip()
    return FaqAnswer(answered=bool(answer), answer=answer)


class _StructuredFakeRunnable(RunnableSerializable[Any, Any]):
    """Structured-output wrapper for :class:`FakeChatModel`.

    Mirrors what ``ChatGoogleGenerativeAI.with_structured_output(..., method=
    "json_schema", include_raw=True)`` returns: ``{"raw", "parsed",
    "parsing_error"}``.
    """

    model: Any
    response_model: type[BaseModel]
    include_raw: bool = False
    name: str | None = "fake_structured_output"

    def invoke(self, input: Any, config: RunnableConfig | None = None, **kwargs: Any) -> Any:
        return self._invoke(input, config, **kwargs)

    def _invoke(self, input: Any, config: RunnableConfig | None, **kwargs: Any) -> Any:
        message = self.model.invoke(input, config, schema=self.response_model)
        raw_text = message.content if isinstance(message.content, str) else str(message.content)
        try:
            parsed: BaseModel | None = self.response_model.model_validate_json(raw_text)
            parsing_error: Exception | None = None
        except Exception as exc:  # bad JSON / schema mismatch -> caller retries
            parsed, parsing_error = None, exc
        if self.include_raw:
            return {"raw": message, "parsed": parsed, "parsing_error": parsing_error}
        if parsing_error is not None:
            raise parsing_error
        return parsed


class FakeChatModel(BaseChatModel):
    """Deterministic stand-in for Gemini with the same structured-output API."""

    @property
    def _llm_type(self) -> str:
        return "shramii-fake"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        schema = kwargs.get("schema")
        prompt_text = "\n".join(str(getattr(m, "content", "")) for m in messages)
        if schema is None:
            content = json.dumps({"note": "fake model answers only structured calls"})
        elif schema is Extraction or "intent" in getattr(schema, "model_fields", {}):
            content = _read_extraction(prompt_text).model_dump_json()
        elif schema is FaqAnswer or "answered" in getattr(schema, "model_fields", {}):
            content = _read_faq_answer(prompt_text).model_dump_json()
        else:  # pragma: no cover - only two schemas exist
            raise ValueError(f"FakeChatModel does not know schema {schema!r}")
        message = AIMessage(content=content, response_metadata={"model_name": "fake-deterministic"})
        return ChatResult(generations=[ChatGeneration(message=message)])

    def with_structured_output(
        self,
        schema: type[BaseModel],
        *,
        method: str = "json_schema",
        include_raw: bool = False,
        **kwargs: Any,
    ) -> Runnable:
        if method not in ("json_schema", "json_mode"):
            raise ValueError(f"FakeChatModel supports method='json_schema', got {method!r}")
        return _StructuredFakeRunnable(model=self, response_model=schema, include_raw=include_raw)
