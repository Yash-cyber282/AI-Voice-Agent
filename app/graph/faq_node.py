"""FAQ node: answer one pending customer question, refuse/hand off, then resume."""

from __future__ import annotations

import copy
from typing import Any

from app.graph.common import Emitter, Runtime, node_updates, say
from app.graph.state import AgentState


def faq_node(state: AgentState, runtime: Runtime) -> dict[str, Any]:
    """Answer the pending FAQ question and resume the call where it paused."""
    call = copy.deepcopy(state.get("call") or {})
    pending = call.get("pending_faq")
    if not pending:
        return {}
    visit_id = call["visit_id"]
    question = pending["question"]
    awaiting = pending.get("awaiting") or call["awaiting"]
    emitter = Emitter(runtime, state)
    new_call = copy.deepcopy(call)

    result = runtime.faq.answer_question(question, call["language"])
    new_call["last_faq"] = result.to_document()
    reply = say(new_call, result.reply)

    if result.answered:
        emitter.log(
            agent="faq",
            decision="faq_answered",
            reason_code="FAQ_ANSWERED",
            reason=(
                f'Answered "{question[:100]}" from FAQ entries '
                f"{', '.join(item.id for item in result.retrieved)}"
            ),
            sent_to_human=False,
            visit_id=visit_id,
        )
    else:
        reason = result.handoff_reason or f'FAQ could not answer "{question[:100]}"'
        emitter.handoff(
            visit_id=visit_id,
            agent="faq",
            reason_code=result.reason_code or "FAQ_NOT_FOUND",
            reason=reason,
            priority="normal",
            call=new_call,
        )
        emitter.log(
            agent="faq",
            decision="faq_refused",
            reason_code=result.reason_code or "FAQ_NOT_FOUND",
            reason=f"{reason}; call resumes and the remaining schedule is unchanged",
            sent_to_human=True,
            visit_id=visit_id,
        )

    # Resume the question the customer was answering before they asked.
    new_call["awaiting"] = awaiting
    new_call["reask"] = True
    new_call["pending_faq"] = None
    return node_updates(new_call, reply, emitter)
