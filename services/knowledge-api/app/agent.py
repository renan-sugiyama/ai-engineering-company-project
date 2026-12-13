from __future__ import annotations

import logging
import re
from typing import Any, Literal, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from data.pipelines.rag import (
    DEFAULT_K,
    DEFAULT_MIN_SCORE,
    generate_agent_response,
    generate_answer,
    retrieve,
)

from mcps.company_tools.mcp_client_sync import lookup_incident
from .external_tools import IncidentLookupResult
from .memory import AgentMemoryStore

logger = logging.getLogger(__name__)

NO_CONTEXT_ANSWER = "Nexova's knowledge base does not contain enough relevant information to answer that question."
PUBLIC_AGENT_ERROR = "The knowledge agent could not complete the request."
INCIDENT_UNAVAILABLE_ANSWER = "I couldn't confirm the status of incident {incident_id} right now."
INCIDENT_NOT_FOUND_ANSWER = "I couldn't find incident {incident_id} in the incident manager, so I can't confirm its status."

_INCIDENT_CUE = re.compile(r"\b(ticket|incident|case)\b", re.IGNORECASE)
_INCIDENT_DETAIL_CUE = re.compile(
    r"\b(status|state|details?|priority|severity|owner|assigned|channel|category|type)\b",
    re.IGNORECASE,
)
_INCIDENT_UUID = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
    re.IGNORECASE,
)
_INCIDENT_NUMBER = re.compile(
    r"\b(?:ticket|incident|case)\s*(?:id|number|#)?\s*#?\s*(\d+)\b",
    re.IGNORECASE,
)
_KNOWLEDGE_CUE = re.compile(
    r"\b(nexova|company|service|pricing|price|fee|cost|discount|policy|procedure|"
    r"process|hire|hiring|recruit(?:ing|ment)?|candidate|training|support|client|"
    r"payment|contract|guarantee|knowledge base|headhunt(?:ing)?|executive|objection)\b",
    re.IGNORECASE,
)


class AgentState(TypedDict):
    run_id: str
    question: str
    actor_id: str | None
    conversation_id: str | None
    is_supervisor: bool
    memory_enabled: bool
    memories: list[dict[str, Any]]
    pending_proposal: dict[str, Any] | None
    memory_proposal: dict[str, Any] | None
    memory_decision: dict[str, Any] | None
    context: list[dict[str, Any]]
    route: Literal["rag", "incident", "both", "none"]
    sources: list[str]
    incident_id: str | None
    incident_result: IncidentLookupResult | None
    answer: str | None
    error: str | None
    status: str


def receive_question_node(state: AgentState) -> dict[str, Any]:
    question = " ".join(state["question"].split())
    if not question:
        return {
            "question": question,
            "status": "invalid_question",
            "error": "Question must not be blank",
        }
    route, incident_id = classify_question(question)
    sources = {
        "rag": ["rag"],
        "incident": ["incident"],
        "both": ["rag", "incident"],
        "none": [],
    }[route]
    return {
        "question": question,
        "route": route,
        "sources": sources,
        "incident_id": incident_id,
        "incident_result": None,
        "status": "received",
        "error": None,
    }


def load_agent_memory_node(
    state: AgentState, memory_store: AgentMemoryStore
) -> dict[str, Any]:
    actor_id = state.get("actor_id")
    if not actor_id:
        return {
            "memory_enabled": False,
            "memories": [],
            "pending_proposal": None,
            "memory_proposal": None,
            "memory_decision": None,
        }
    return {
        "memory_enabled": True,
        "memories": memory_store.retrieve(state["question"]),
        "pending_proposal": memory_store.get_pending(actor_id),
        "memory_proposal": None,
        "memory_decision": None,
    }


def classify_question(question: str) -> tuple[Literal["rag", "incident", "both", "none"], str | None]:
    uuid_match = _INCIDENT_UUID.search(question)
    number_match = _INCIDENT_NUMBER.search(question)
    incident_id = (
        uuid_match.group(0)
        if uuid_match
        else number_match.group(1) if number_match else None
    )
    incident_intent = bool(incident_id) or bool(
        _INCIDENT_CUE.search(question) and _INCIDENT_DETAIL_CUE.search(question)
    )
    rag_intent = bool(_KNOWLEDGE_CUE.search(question))

    if incident_intent and rag_intent:
        return "both", incident_id
    if incident_intent:
        return "incident", incident_id
    if rag_intent:
        return "rag", None
    return "none", None


def route_after_receiving(
    state: AgentState,
) -> Literal["invalid", "rag", "incident", "both", "none", "pending"]:
    if state["status"] == "invalid_question":
        return "invalid"
    if state.get("pending_proposal") and state["route"] == "none":
        return "pending"
    if state.get("memories") and state["route"] == "none":
        return "rag"
    return state["route"]


def retrieve_context_node(state: AgentState) -> dict[str, Any]:
    try:
        context = retrieve(state["question"], k=DEFAULT_K, min_score=DEFAULT_MIN_SCORE)
    except Exception:
        logger.exception(
            "Support-agent retrieval failed for run_id=%s", state["run_id"]
        )
        return {"context": [], "status": "error", "error": "Retrieval failed"}
    return {
        "context": context,
        "status": "retrieved" if context else "no_context",
        "error": None,
    }


def route_after_retrieval(
    state: AgentState,
) -> Literal["error", "incident", "no_context", "generate"]:
    if state["status"] == "error":
        return "error"
    if state.get("memories"):
        return "generate"
    if state["route"] == "both":
        return "incident"
    return "generate" if state["context"] or state.get("memory_enabled") else "no_context"


def lookup_incident_node(state: AgentState) -> dict[str, Any]:
    incident_id = state["incident_id"] or ""
    result = lookup_incident(incident_id)
    return {
        "incident_result": result,
        "status": f"incident_{result['outcome']}",
        "error": result["error_kind"],
    }


def route_after_incident_lookup(
    state: AgentState,
) -> Literal["generate", "fallback"]:
    result = state["incident_result"]
    if result and result["outcome"] == "found":
        return "generate"
    if state["route"] == "both" and state["context"]:
        return "generate"
    return "fallback"


def format_incident_result(incident: dict[str, Any]) -> str:
    fields = (
        ("Incident", "id"),
        ("Title", "title"),
        ("Status", "status"),
        ("Category", "type"),
        ("Channel", "channel"),
        ("Severity", "severity"),
        ("Responsible area", "responsible_area"),
        ("Last updated", "updated_at"),
        ("SLA target", "sla_target_at"),
    )
    details = [
        f"{label}: {incident[key]}"
        for label, key in fields
        if incident.get(key) is not None
    ]
    return "Live incident manager result:\n" + "\n".join(details)


def generate_answer_node(
    state: AgentState, memory_store: AgentMemoryStore | None = None
) -> dict[str, Any]:
    answer_parts: list[str] = []
    memory_decision: dict[str, Any] | None = None
    memory_proposal: dict[str, Any] | None = None
    try:
        if state.get("memory_enabled") and memory_store is not None:
            response = generate_agent_response(
                state["question"],
                state["context"],
                state.get("memories", []),
                state.get("pending_proposal"),
                can_propose=state.get("is_supervisor", False),
            )
            answer = response["answer"]
            if answer:
                answer_parts.append(answer)
            pending = state.get("pending_proposal")
            actor_id = state.get("actor_id")
            if pending and actor_id:
                decision = response.get("pending_decision") or {
                    "intent": "ambiguous",
                    "confidence": 0.0,
                }
                outcome = memory_store.resolve_proposal(
                    actor_id=actor_id,
                    intent=decision.get("intent", "ambiguous"),
                    confidence=decision.get("confidence", 0.0),
                    decision_message=state["question"],
                    run_id=state["run_id"],
                    authorized=state.get("is_supervisor", False),
                    edited_proposal=decision.get("edited_proposal"),
                )
                memory_decision = outcome
                if outcome["status"] == "approved":
                    answer_parts.append("Understood. I will remember this for future support conversations.")
                elif outcome["status"] == "rejected":
                    answer_parts.append("Understood. I will not save that proposal.")
                elif outcome["status"] == "edited":
                    revised = outcome["proposal"]["content"]
                    answer_parts.append(
                        f"I revised the proposal to: {revised} Should I remember this version?"
                    )
                elif outcome["status"] == "needs_confirmation":
                    answer_parts.append(
                        "I couldn't identify the requested edit. Please state the revised fact; "
                        "I will not save it until you confirm the revised proposal."
                    )
                elif outcome["status"] == "discarded":
                    answer_parts.append(
                        "I could not confirm approval, so I discarded the pending proposal without saving it."
                    )
            if actor_id and not memory_store.get_pending(actor_id):
                proposal = response.get("memory_proposal")
                if proposal:
                    outcome = memory_store.create_proposal(
                        actor_id=actor_id,
                        conversation_id=state.get("conversation_id") or state["run_id"],
                        run_id=state["run_id"],
                        question=state["question"],
                        proposal=proposal,
                        authorized=state.get("is_supervisor", False),
                    )
                    if outcome["status"] == "pending":
                        memory_proposal = proposal
                        answer_parts.append(
                            f"Would you like me to remember this for next time: {proposal['content']}?"
                        )
        elif state["context"]:
            if state["route"] == "both":
                knowledge_question = (
                    "Answer only the stable company policy or procedure part of this "
                    "question using the retrieved context. Do not state or infer any "
                    f"live incident details. Question: {state['question']}"
                )
            else:
                knowledge_question = state["question"]
            answer_parts.append(generate_answer(knowledge_question, state["context"]))
    except Exception:
        logger.exception(
            "Support-agent generation failed for run_id=%s", state["run_id"]
        )
        incident_result = state["incident_result"]
        if incident_result and incident_result["outcome"] == "found":
            return {
                "answer": format_incident_result(incident_result["incident"] or {}),
                "status": "answered_fallback",
                "error": "generation_failed",
            }
        return {"status": "error", "error": "Generation failed"}

    incident_result = state["incident_result"]
    if state["route"] == "both" and not state["context"]:
        answer_parts.append(NO_CONTEXT_ANSWER)
    if incident_result and incident_result["outcome"] == "found":
        answer_parts.append(format_incident_result(incident_result["incident"] or {}))
    elif state["route"] == "both":
        answer_parts.append(_incident_failure_message(state))

    if not answer_parts:
        return {
            "answer": NO_CONTEXT_ANSWER,
            "status": "answered_no_context",
            "error": None,
        }
    status = (
        "answered_no_context"
        if not state["context"]
        and state["route"] == "rag"
        and not state["incident_result"]
        else "answered"
    )
    return {
        "answer": "\n\n".join(answer_parts),
        "status": status,
        "error": None,
        "memory_decision": memory_decision,
        "memory_proposal": memory_proposal,
    }


def _incident_failure_message(state: AgentState) -> str:
    incident_id = state["incident_id"] or "requested incident"
    result = state["incident_result"]
    if result and result["outcome"] == "missing_identifier":
        return "Please provide the incident ID so I can check its current status."
    if result and result["outcome"] == "not_found":
        return INCIDENT_NOT_FOUND_ANSWER.format(incident_id=incident_id)
    return INCIDENT_UNAVAILABLE_ANSWER.format(incident_id=incident_id)


def incident_fallback_answer_node(state: AgentState) -> dict[str, Any]:
    result = state["incident_result"]
    message = _incident_failure_message(state)
    if state["route"] == "both" and not state["context"]:
        message = f"{NO_CONTEXT_ANSWER} {message}"
    return {
        "answer": message,
        "status": "answered_fallback",
        "error": result["error_kind"] if result else "unavailable",
    }


def no_context_answer_node(_state: AgentState) -> dict[str, Any]:
    return {"answer": NO_CONTEXT_ANSWER, "status": "answered_no_context", "error": None}


def error_node(_state: AgentState) -> dict[str, Any]:
    return {"error": PUBLIC_AGENT_ERROR, "status": "error"}


def create_support_agent(
    checkpointer: BaseCheckpointSaver | None,
    memory_store: AgentMemoryStore | None = None,
) -> CompiledStateGraph:
    graph = StateGraph(AgentState)
    graph.add_node("receive_question_node", receive_question_node)
    if memory_store is not None:
        graph.add_node(
            "load_agent_memory_node",
            lambda state: load_agent_memory_node(state, memory_store),
        )
    graph.add_node("retrieve_context_node", retrieve_context_node)
    graph.add_node("lookup_incident_node", lookup_incident_node)
    if memory_store is not None:
        graph.add_node(
            "generate_answer_node",
            lambda state: generate_answer_node(state, memory_store),
        )
    else:
        graph.add_node("generate_answer_node", generate_answer_node)
    graph.add_node("no_context_answer_node", no_context_answer_node)
    graph.add_node("incident_fallback_answer_node", incident_fallback_answer_node)
    graph.add_node("error_node", error_node)
    graph.add_edge(START, "receive_question_node")
    if memory_store is not None:
        graph.add_edge("receive_question_node", "load_agent_memory_node")
    graph.add_conditional_edges(
        "load_agent_memory_node" if memory_store is not None else "receive_question_node",
        route_after_receiving,
        {
            "invalid": END,
            "rag": "retrieve_context_node",
            "incident": "lookup_incident_node",
            "both": "retrieve_context_node",
            "none": "no_context_answer_node",
            "pending": "generate_answer_node",
        },
    )
    graph.add_conditional_edges(
        "retrieve_context_node",
        route_after_retrieval,
        {
            "error": "error_node",
            "incident": "lookup_incident_node",
            "no_context": "no_context_answer_node",
            "generate": "generate_answer_node",
        },
    )
    graph.add_conditional_edges(
        "lookup_incident_node",
        route_after_incident_lookup,
        {
            "generate": "generate_answer_node",
            "fallback": "incident_fallback_answer_node",
        },
    )
    graph.add_edge("generate_answer_node", END)
    graph.add_edge("no_context_answer_node", END)
    graph.add_edge("incident_fallback_answer_node", END)
    graph.add_edge("error_node", END)
    try:
        return graph.compile(checkpointer=checkpointer)
    except Exception as exc:
        raise RuntimeError("Unable to compile the Nexova support-agent graph") from exc
