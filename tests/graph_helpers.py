"""Graph test helpers: an in-memory driver around the compiled LangGraph."""

from __future__ import annotations

from typing import Any

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.config import Settings
from app.graph import Runtime, build_graph, new_initial_state
from app.llm.model import ModelGateway
from app.rag.faq import FaqService


def make_runtime(store: Any, mongo: Any, *, fault: str = "none") -> Runtime:
    settings = Settings(llm_backend="fake", embedding_backend="hash", llm_fault=fault)
    gateway = ModelGateway(settings, fault=fault)
    faq = FaqService(gateway, settings)
    return Runtime(store=store, mongo=mongo, gateway=gateway, faq=faq)


class Driver:
    """Drives the graph from interrupt to interrupt like the API layer will."""

    def __init__(self, runtime: Runtime, visit_date: Any, *, run_id: str = "run-test") -> None:
        self.runtime = runtime
        self.run_id = run_id
        self.graph = build_graph(runtime, checkpointer=InMemorySaver())
        self.config = {"configurable": {"thread_id": run_id}}
        self.result: dict[str, Any] = self.graph.invoke(
            new_initial_state(run_id, visit_date.isoformat()), self.config
        )

    # -- inspecting ---------------------------------------------------------

    @property
    def state(self) -> dict[str, Any]:
        return self.result

    @property
    def interrupted(self) -> bool:
        return bool(self.result.get("__interrupt__"))

    @property
    def prompt(self) -> dict[str, Any] | None:
        interrupts = self.result.get("__interrupt__")
        if not interrupts:
            return None
        return dict(interrupts[0].value)

    @property
    def call(self) -> dict[str, Any] | None:
        return self.result.get("call")

    @property
    def log(self) -> list[dict[str, Any]]:
        return self.result.get("log", [])

    @property
    def handoffs(self) -> list[dict[str, Any]]:
        return self.result.get("handoffs", [])

    def open_handoffs(self) -> list[dict[str, Any]]:
        return [h for h in self.handoffs if h.get("status") == "open"]

    # -- sending ------------------------------------------------------------

    def resume(self, value: Any) -> dict[str, Any]:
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

    def last_reply(self) -> str | None:
        return self.result.get("reply")

    # -- shortcuts for the seeded day --------------------------------------

    def step(self) -> str | None:
        prompt = self.prompt
        return prompt.get("step") if prompt else None

    def visit_id(self) -> int | None:
        prompt = self.prompt
        return prompt.get("visit_id") if prompt else None

    def confirm_quick(
        self,
        problem: str = "not working properly",
        landmark: str = "near the main market",
    ) -> None:
        """Confirm the current call: key 1, problem, landmark, slot is fine."""
        assert self.step() in ("menu", "offer_menu"), self.prompt
        self.key("1")
        assert self.step() == "problem", self.prompt
        self.say(problem)
        assert self.step() == "landmark", self.prompt
        self.say(landmark)
        assert self.step() == "confirm_slot", self.prompt
        self.key("1")

    def cancel_current(self) -> None:
        assert self.step() == "menu", self.prompt
        self.key("2")
        assert self.step() in ("menu", "offer_menu", "review") or not self.interrupted

    def advance_to_visit(
        self,
        target_visit_id: int,
        *,
        before: str = "cancel",
    ) -> None:
        """Process earlier visits until ``target_visit_id`` is being called."""
        while True:
            prompt = self.prompt
            assert prompt is not None, "day ended before reaching the target visit"
            if prompt.get("kind") == "review":
                raise AssertionError("reached review before the target visit")
            if prompt.get("visit_id") == target_visit_id:
                return
            if before == "cancel":
                self.cancel_current()
            else:
                self.confirm_quick()
