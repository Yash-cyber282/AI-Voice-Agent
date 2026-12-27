"""LangGraph assembly for the three-agent Shramii calling system.

Visible routing (each agent is a node, edges are conditional):

    START -> load_day -> advance
    advance --+--> calling / detail / faq      (while a call is active)
              +--> decision                     (no calls left to make)
              +--> review -> commit -> END      (open handoffs after Decision)
              +--> commit -> END                (no open handoffs)
    calling / detail / faq --> calling | detail | faq (next step) | advance (call ended)
    faq --> resumes the question the customer was answering
    decision --> advance (offer call queued) | decision | review | commit
    review --> commit (accepted) | review (rejected: pauses again with the conflict)

``advance`` is the visible handoff point between calling and Decision: it pops
the visit queue, re-checks do-not-call, skips DNC customers with a handoff and
creates the call context. ``calling`` and ``detail`` call ``interrupt()`` once
per customer input; every node computes its prompt before ``interrupt()`` and
performs side effects only after resuming, so a resumed step is repeat-safe.
"""

from __future__ import annotations

from typing import Any

from langgraph.graph import END, START, StateGraph

from app.graph.calling import advance, calling_node, load_day
from app.graph.common import Runtime
from app.graph.decision import decision_node
from app.graph.detail import detail_node
from app.graph.faq_node import faq_node
from app.graph.review import commit_node, review_node
from app.graph.state import (
    AWAITING_MENU,
    AWAITING_OFFER_MENU,
    DETAIL_STEPS,
    AgentState,
    should_review,
)

CALL_EDGES = {
    "calling": "calling",
    "detail": "detail",
    "faq": "faq",
    "advance": "advance",
}
ADVANCE_EDGES = {
    **CALL_EDGES,
    "decision": "decision",
    "review": "review",
    "commit": "commit",
}
DECISION_EDGES = {
    "decision": "decision",
    "advance": "advance",
    "review": "review",
    "commit": "commit",
}


def _dispatch_target(state: AgentState) -> str | None:
    """The next interactive step for an active call, else None."""
    call = state.get("call")
    if not call or call.get("call_status") != "active":
        return None
    if call.get("pending_faq"):
        return "faq"
    awaiting = call.get("awaiting")
    if awaiting in (AWAITING_MENU, AWAITING_OFFER_MENU):
        return "calling"
    if awaiting in DETAIL_STEPS:
        return "detail"
    return None


def route_after_advance(state: AgentState) -> str:
    target = _dispatch_target(state)
    if target is not None:
        return target
    if not state.get("decision_complete"):
        return "decision"
    if should_review(state):
        return "review"
    return "commit"


def route_after_call(state: AgentState) -> str:
    target = _dispatch_target(state)
    if target is not None:
        return target
    return "advance"


def route_after_decision(state: AgentState) -> str:
    if state.get("pending_offer"):
        return "advance"
    if not state.get("decision_complete"):
        return "decision"
    if should_review(state):
        return "review"
    return "commit"


def route_after_review(state: AgentState) -> str:
    """Commit after a successful review; pause again after a rejected one."""
    if state.get("review_done"):
        return "commit"
    return "review"


def new_initial_state(run_id: str, visit_date: str) -> dict[str, Any]:
    """The graph input for a new day run."""
    return {
        "run_id": run_id,
        "visit_date": visit_date,
        "phase": "init",
        "queue": [],
        "results": {},
        "offer_results": {},
        "handoffs": [],
        "log": [],
        "alerts": [],
        "reply": None,
        "call": None,
        "pending_offer": None,
        "decision_complete": False,
        "review_done": False,
        "review_actions": [],
        "review_conflict": [],
        "review_attempt": 0,
        "schedule": None,
    }


def build_graph(runtime: Runtime, *, checkpointer: Any = None) -> Any:
    """Compile the parent graph with the three agents and their routing."""
    builder = StateGraph(AgentState)

    def _load_day(state: AgentState) -> dict[str, Any]:
        return load_day(state, runtime)

    def _advance(state: AgentState) -> dict[str, Any]:
        return advance(state, runtime)

    def _calling(state: AgentState) -> dict[str, Any]:
        return calling_node(state, runtime)

    def _detail(state: AgentState) -> dict[str, Any]:
        return detail_node(state, runtime)

    def _faq(state: AgentState) -> dict[str, Any]:
        return faq_node(state, runtime)

    def _decision(state: AgentState) -> dict[str, Any]:
        return decision_node(state, runtime)

    def _review(state: AgentState) -> dict[str, Any]:
        return review_node(state, runtime)

    def _commit(state: AgentState) -> dict[str, Any]:
        return commit_node(state, runtime)

    builder.add_node("load_day", _load_day)
    builder.add_node("advance", _advance)
    builder.add_node("calling", _calling)
    builder.add_node("detail", _detail)
    builder.add_node("faq", _faq)
    builder.add_node("decision", _decision)
    builder.add_node("review", _review)
    builder.add_node("commit", _commit)

    builder.add_edge(START, "load_day")
    builder.add_edge("load_day", "advance")
    builder.add_conditional_edges("advance", route_after_advance, ADVANCE_EDGES)
    builder.add_conditional_edges("calling", route_after_call, CALL_EDGES)
    builder.add_conditional_edges("detail", route_after_call, CALL_EDGES)
    builder.add_conditional_edges("faq", route_after_call, CALL_EDGES)
    builder.add_conditional_edges("decision", route_after_decision, DECISION_EDGES)
    builder.add_conditional_edges(
        "review", route_after_review, {"commit": "commit", "review": "review"}
    )
    builder.add_edge("commit", END)

    return builder.compile(checkpointer=checkpointer, name="shramii_day")
