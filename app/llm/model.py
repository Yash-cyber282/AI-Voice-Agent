"""Model gateway: LangChain structured output, fault switch and one retry.

* ``LLM_BACKEND=auto`` picks Gemini when ``GEMINI_API_KEY`` is set, otherwise
  the deterministic :class:`~app.llm.fake.FakeChatModel`.
* Both adapters expose the same LangChain call:
  ``model.with_structured_output(schema, method="json_schema", include_raw=True)``.
* ``LLM_FAULT`` is the test switch used to show the failure path and capture
  the second LangSmith trace: ``timeout`` (every call times out), ``bad_output``
  (unparseable output) and ``first_timeout`` (the first call times out once).
  Faults are labelled "injected" in errors and logs.
* A failed call (timeout, bad output, API error) is retried ONCE by
  :meth:`ModelGateway.invoke_with_retry`; a second failure raises
  :class:`ModelUnavailableError` so the caller can hand the case to a human.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, TypeVar

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.runnables import Runnable, RunnableConfig, RunnableSerializable
from pydantic import BaseModel

from app.config import Settings, get_settings
from app.llm.fake import FakeChatModel
from app.llm.prompts import PROMPT_VERSION

logger = logging.getLogger(__name__)

SchemaT = TypeVar("SchemaT", bound=BaseModel)


class ModelCallError(Exception):
    """One model call failed (timeout, bad output or provider error)."""


class ModelTimeoutError(ModelCallError):
    """The model did not answer in time."""


class ModelBadOutputError(ModelCallError):
    """The model answered but the output was missing, unparseable or invalid."""


class ModelUnavailableError(Exception):
    """Every attempt failed; the caller must fall back or hand off to a human."""

    def __init__(self, errors: list[str], attempts: int) -> None:
        self.errors = errors
        self.attempts = attempts
        super().__init__(
            f"Model failed after {attempts} attempt(s): {'; '.join(errors) or 'unknown error'}"
        )


@dataclass
class FaultState:
    """Shared fault-injection state (``first_timeout`` fires only once)."""

    first_timeout_consumed: bool = False


def _looks_like_timeout(exc: BaseException) -> bool:
    if isinstance(exc, TimeoutError):
        return True
    name = type(exc).__name__.lower()
    text = str(exc).lower()
    return "timeout" in name or "timedout" in name or "timed out" in text or "timeout" in text


def build_chat_model(settings: Settings, *, backend: str | None = None) -> BaseChatModel:
    """Create the chat model adapter chosen by the configuration."""
    resolved = backend or settings.resolved_llm_backend
    if resolved == "gemini":
        if not settings.gemini_api_key:
            raise ModelCallError(
                "LLM_BACKEND=gemini needs GEMINI_API_KEY; set the key or use LLM_BACKEND=fake"
            )
        from langchain_google_genai import ChatGoogleGenerativeAI

        return ChatGoogleGenerativeAI(
            model=settings.gemini_model,
            google_api_key=settings.gemini_api_key,
            temperature=0,
            timeout=settings.llm_timeout_seconds,
            max_retries=0,  # retries are handled once, explicitly, by the gateway
        )
    return FakeChatModel()


class _StructuredModelRunnable(RunnableSerializable[Any, Any]):
    """One structured model call with the optional fault switch.

    Invoking this runnable is traceable by LangSmith like any LangChain
    runnable. It returns the parsed Pydantic object or raises a
    :class:`ModelCallError`.
    """

    gateway: Any
    response_model: type[BaseModel]
    name: str | None = "structured_model"

    def invoke(self, input: Any, config: RunnableConfig | None = None, **kwargs: Any) -> BaseModel:
        return self._invoke(input, config, **kwargs)

    def _invoke(self, input: Any, config: RunnableConfig | None, **kwargs: Any) -> BaseModel:
        gateway: ModelGateway = self.gateway
        return gateway._call_once(self.response_model, input, config)


class ModelGateway:
    """Single entry point for the two model tasks (extraction and FAQ)."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        chat_model: BaseChatModel | None = None,
        fault: str | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        if chat_model is None:
            self.backend = self.settings.resolved_llm_backend
            self.chat_model: BaseChatModel = build_chat_model(self.settings, backend=self.backend)
        else:
            self.chat_model = chat_model
            self.backend = "fake" if isinstance(chat_model, FakeChatModel) else "custom"
        self.fault = (fault if fault is not None else self.settings.llm_fault) or "none"
        self.fault_state = FaultState()
        self.prompt_version = PROMPT_VERSION
        self.structured_calls = 0
        self._bases: dict[type[BaseModel], Runnable] = {}

    # -- metadata ----------------------------------------------------------

    @property
    def model_name(self) -> str:
        if self.backend == "gemini":
            return self.settings.gemini_model
        if self.backend == "fake":
            return "fake-deterministic"
        return type(self.chat_model).__name__

    def describe(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "model": self.model_name,
            "prompt_version": self.prompt_version,
            "fault": self.fault,
        }

    # -- structured calls --------------------------------------------------

    def _base_for(self, schema: type[BaseModel]) -> Runnable:
        base = self._bases.get(schema)
        if base is None:
            base = self.chat_model.with_structured_output(
                schema, method="json_schema", include_raw=True
            )
            self._bases[schema] = base
        return base

    def structured(self, schema: type[SchemaT]) -> Runnable:
        """Return a runnable that performs one structured call for ``schema``."""
        return _StructuredModelRunnable(gateway=self, response_model=schema)

    def _check_fault(self) -> None:
        if self.fault == "timeout":
            raise ModelTimeoutError("Injected timeout (LLM_FAULT=timeout)")
        if self.fault == "bad_output":
            raise ModelBadOutputError("Injected bad output (LLM_FAULT=bad_output)")
        if self.fault == "first_timeout" and not self.fault_state.first_timeout_consumed:
            self.fault_state.first_timeout_consumed = True
            raise ModelTimeoutError("Injected first-call timeout (LLM_FAULT=first_timeout)")

    def _call_once(
        self, schema: type[SchemaT], messages: Any, config: RunnableConfig | None
    ) -> SchemaT:
        self.structured_calls += 1
        self._check_fault()
        try:
            result = self._base_for(schema).invoke(messages, config)
        except ModelCallError:
            raise
        except Exception as exc:  # provider/network/parse failure -> one classified error
            if _looks_like_timeout(exc):
                raise ModelTimeoutError(f"Model timeout: {exc}") from exc
            raise ModelBadOutputError(f"Model call failed: {type(exc).__name__}: {exc}") from exc
        return self._extract(schema, result)

    @staticmethod
    def _extract(schema: type[SchemaT], result: Any) -> SchemaT:
        """Pull the parsed object out of an ``include_raw`` result."""
        if isinstance(result, schema):
            return result
        if isinstance(result, BaseModel):  # already parsed, wrong schema
            return schema.model_validate(result.model_dump())
        if isinstance(result, dict):
            if "parsed" in result or "parsing_error" in result:
                parsed = result.get("parsed")
                error = result.get("parsing_error")
                if error is not None or parsed is None:
                    raise ModelBadOutputError(f"Model output could not be parsed: {error}")
                if isinstance(parsed, schema):
                    return parsed
                if isinstance(parsed, BaseModel):
                    return schema.model_validate(parsed.model_dump())
                return schema.model_validate(parsed)
            return schema.model_validate(result)
        if isinstance(result, str):
            try:
                return schema.model_validate_json(result)
            except Exception as exc:
                raise ModelBadOutputError(f"Model output is not valid JSON: {exc}") from exc
        raise ModelBadOutputError(f"Unexpected model output type: {type(result).__name__}")

    def invoke_with_retry(
        self,
        schema: type[SchemaT],
        messages: Any,
        *,
        retries: int = 1,
        config: RunnableConfig | None = None,
    ) -> tuple[SchemaT, list[str], int]:
        """Call the model and retry once on failure.

        Returns ``(parsed, errors_from_failed_attempts, attempts)``. Raises
        :class:`ModelUnavailableError` when every attempt failed.
        """
        errors: list[str] = []
        attempts = 0
        runnable = self.structured(schema)
        for attempt in range(1, retries + 2):
            attempts = attempt
            try:
                result = runnable.invoke(messages, config)
                return result, errors, attempts
            except ModelCallError as exc:
                message = f"attempt {attempt}: {type(exc).__name__}: {exc}"
                errors.append(message)
                logger.warning("Model call for %s failed: %s", schema.__name__, message)
        raise ModelUnavailableError(errors, attempts)


def trace_config(
    *, run_name: str, tags: list[str] | None = None, **metadata: Any
) -> RunnableConfig:
    """Build a LangChain config carrying trace name, tags and metadata.

    The keys are harmless when LangSmith is off; when it is on, they become
    the run name, tags and metadata of the trace tree.
    """
    return {
        "run_name": run_name,
        "tags": tags or [],
        "metadata": {k: v for k, v in metadata.items() if v is not None},
    }
