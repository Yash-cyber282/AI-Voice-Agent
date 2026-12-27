"""Turn one customer utterance into the Extraction JSON, with one retry.

The extractor never makes a decision: it returns the parsed
:class:`~app.domain.schemas.Extraction` (or a failure marker) and the graph
applies the rules. The result also carries what MongoDB needs to store the
extraction document (model, prompt version, errors).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.domain.schemas import Extraction
from app.llm.model import ModelGateway, ModelUnavailableError, trace_config
from app.llm.prompts import build_extraction_messages


@dataclass
class ExtractionResult:
    extraction: Extraction | None
    failed: bool
    attempts: int
    errors: list[str] = field(default_factory=list)
    backend: str = "fake"
    model: str = "fake-deterministic"
    prompt_version: str = "v1"

    def to_document(self, *, visit_id: int, call_id: str | None, turn: int) -> dict[str, Any]:
        """JSON-serialisable document stored in Mongo ``extractions``."""
        return {
            "visit_id": visit_id,
            "call_id": call_id,
            "turn": turn,
            "extraction": self.extraction.model_dump(mode="json") if self.extraction else None,
            "failed": self.failed,
            "attempts": self.attempts,
            "errors": self.errors,
            "model": self.model,
            "backend": self.backend,
            "prompt_version": self.prompt_version,
        }


def extract_utterance(
    gateway: ModelGateway,
    utterance: str,
    *,
    step: str,
    appliance: str,
    language: str,
    visit_id: int | None = None,
    run_id: str | None = None,
    call_id: str | None = None,
    confirmed_once: bool = False,
    question_asked: str | None = None,
) -> ExtractionResult:
    """Run the extraction call (max two attempts). Never raises for model errors."""
    messages = build_extraction_messages(
        utterance,
        step=step,
        appliance=appliance,
        language=language,
        confirmed_once=confirmed_once,
        question_asked=question_asked,
    )
    config = trace_config(
        run_name="detail_extract_utterance",
        tags=["agent:detail", "task:extract"],
        run_id=run_id,
        visit_id=visit_id,
        call_id=call_id,
        step=step,
        prompt_version=gateway.prompt_version,
    )
    try:
        parsed, errors, attempts = gateway.invoke_with_retry(
            Extraction, messages, retries=1, config=config
        )
    except ModelUnavailableError as exc:
        return ExtractionResult(
            extraction=None,
            failed=True,
            attempts=exc.attempts,
            errors=exc.errors,
            backend=gateway.backend,
            model=gateway.model_name,
            prompt_version=gateway.prompt_version,
        )
    return ExtractionResult(
        extraction=parsed,
        failed=False,
        attempts=attempts,
        errors=errors,
        backend=gateway.backend,
        model=gateway.model_name,
        prompt_version=gateway.prompt_version,
    )
