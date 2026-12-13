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
    retrieve,
)

from mcps.company_tools.mcp_client_sync import lookup_incident
from .external_tools import IncidentLookupResult
from .guardrails import (
    SAFE_OUTPUT_FALLBACK,
    append_support_redirect,
    assess_request,
    claims_live_incident_access_denied,
    filter_support_context,
    validate_public_answer,
)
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
_INCIDENT_SUMMARY_CUE = re.compile(
    r"\b(summary|summarize|summarise|overview|describe|explain|resumo|resuma|resumir|"
    r"descreva|descrever|explique|explicar)\b",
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
    client_account: str | None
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
    request_route: Literal["support", "general", "blocked"]
    guardrail_events: list[dict[str, str]]


def receive_question_node(state: AgentState) -> dict[str, Any]:
    question = " ".join(state["question"].split())
    if not question:
        return {
            "question": question,
            "status": "invalid_question",
            "error": "Question must not be blank",
        }
    assessment = assess_request(question)
    guardrail_events = []
    if assessment.guardrail:
        guardrail_events.append(
            {
                "guardrail": assessment.guardrail,
                "failure_type": assessment.failure_type or "content",
                "action": assessment.action,
            }
        )
    if assessment.route == "blocked":
        return {
            "question": question,
            "request_route": "blocked",
            "route": "none",
            "sources": [],
            "incident_id": None,
            "incident_result": None,
            "answer": assessment.answer,
            "status": "guardrail_blocked",
            "error": None,
            "guardrail_events": guardrail_events,
        }
    route, incident_id = classify_question(question)
    if assessment.route == "general":
        route, incident_id = "none", None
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
        "request_route": assessment.route,
        "guardrail_events": guardrail_events,
        "status": "received",
        "error": None,
    }


def load_agent_memory_node(
    state: AgentState, memory_store: AgentMemoryStore
) -> dict[str, Any]:
    actor_id = state.get("actor_id")
    if not actor_id or state.get("request_route") == "blocked":
        return {
            "memory_enabled": False,
            "memories": [],
            "pending_proposal": None,
            "memory_proposal": None,
            "memory_decision": None,
        }
    pending_proposal = memory_store.get_pending(actor_id)
    if state.get("request_route") != "support" and not pending_proposal:
        return {
            "memory_enabled": False,
            "memories": [],
            "pending_proposal": None,
            "memory_proposal": None,
            "memory_decision": None,
        }
    return {
        "memory_enabled": True,
        "memories": (
            memory_store.retrieve(
                state["question"], client_account=state.get("client_account")
            )
            if state.get("request_route") == "support"
            else []
        ),
        "pending_proposal": pending_proposal,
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
) -> Literal["invalid", "blocked", "general", "rag", "incident", "both", "none", "pending"]:
    if state["status"] == "invalid_question":
        return "invalid"
    if state.get("request_route") == "blocked":
        return "blocked"
    if state.get("pending_proposal") and state["route"] == "none":
        return "pending"
    if state.get("request_route") == "general":
        return "general"
    if state.get("memories") and state["route"] == "none":
        return "rag"
    return state["route"]


def retrieve_context_node(state: AgentState) -> dict[str, Any]:
    try:
        retrieved = retrieve(
            state["question"], k=DEFAULT_K, min_score=DEFAULT_MIN_SCORE
        )
        context = filter_support_context(retrieved, state.get("client_account"))
    except Exception:
        logger.exception(
            "Support-agent retrieval failed for run_id=%s", state["run_id"]
        )
        return {"context": [], "status": "error", "error": "Retrieval failed"}
    guardrail_events = list(state.get("guardrail_events", []))
    if len(context) != len(retrieved):
        mismatched_account = any(
            item.get("scope") == "client"
            and item.get("client_account") != state.get("client_account")
            for item in retrieved
            if isinstance(item, dict)
        )
        guardrail_events.append(
            {
                "guardrail": "support_context_isolation",
                "failure_type": "security" if mismatched_account else "content",
                "action": "block",
            }
        )
    return {
        "context": context,
        "status": "retrieved" if context else "no_context",
        "error": None,
        "guardrail_events": guardrail_events,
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
    if state.get("pending_proposal"):
        return "generate"
    can_propose_memory = state.get("memory_enabled") and state.get("is_supervisor")
    return "generate" if state["context"] or can_propose_memory else "no_context"


def lookup_incident_node(state: AgentState) -> dict[str, Any]:
    incident_id = state["incident_id"] or ""
    client_account = state.get("client_account")
    if not incident_id:
        result: IncidentLookupResult = {
            "outcome": "missing_identifier",
            "incident": None,
            "error_kind": "missing_identifier",
        }
    elif not client_account:
        result: IncidentLookupResult = {
            "outcome": "unauthorized",
            "incident": None,
            "error_kind": "missing_client_scope",
        }
    else:
        result = lookup_incident(incident_id, client_account=client_account)
    guardrail_events = list(state.get("guardrail_events", []))
    if result["outcome"] == "unauthorized":
        guardrail_events.append(
            {
                "guardrail": "client_account_scope",
                "failure_type": "security",
                "action": "block",
            }
        )
    return {
        "incident_result": result,
        "status": f"incident_{result['outcome']}",
        "error": result["error_kind"],
        "guardrail_events": guardrail_events,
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


def format_incident_result(incident: dict[str, Any], question: str = "") -> str:
    fields = (
        ("Title", "title", r"\b(title|subject|headline|t[ií]tulo|assunto)\b"),
        ("Status", "status", r"\b(status|state|estado|situa[cç][aã]o)\b"),
        ("Category", "type", r"\b(category|type|categoria|tipo)\b"),
        ("Channel", "channel", r"\b(channel|canal)\b"),
        ("Severity", "severity", r"\b(severity|priority|severidade|prioridade)\b"),
        (
            "Responsible area",
            "responsible_area",
            r"\b(owner|assigned|responsible area|team|respons[aá]vel|equipe)\b",
        ),
        (
            "Last updated",
            "updated_at",
            r"\b(last updated|updated(?: at)?|atualizado|alterado)\b",
        ),
        ("SLA target", "sla_target_at", r"\b(sla|deadline|prazo)\b"),
    )
    requested_fields = [
        (label, key)
        for label, key, pattern in fields
        if re.search(pattern, question, re.IGNORECASE)
    ]
    if not requested_fields:
        requested_fields = [("Title", "title"), ("Status", "status"), ("Severity", "severity")]
    details = [
        f"Incident: {incident['id']}"
    ] if incident.get("id") is not None else []
    details.extend(
        f"{label}: {incident[key]}"
        for label, key in requested_fields
        if incident.get(key) is not None
    )
    return "Live incident manager result:\n" + "\n".join(details)


def generate_answer_node(
    state: AgentState, memory_store: AgentMemoryStore | None = None
) -> dict[str, Any]:
    answer_parts: list[str] = []
    memory_decision: dict[str, Any] | None = None
    memory_proposal: dict[str, Any] | None = None
    model_guardrail_event: dict[str, str] | None = None
    incident_result = state.get("incident_result")
    incident_found = bool(incident_result and incident_result["outcome"] == "found")

    if incident_found and not state.get("pending_proposal"):
        incident_answer = format_incident_result(
            incident_result["incident"] or {}, state["question"]
        )
        if state["route"] == "incident":
            if _INCIDENT_SUMMARY_CUE.search(state["question"]):
                incident = incident_result["incident"] or {}
                summary_data = {
                    key: incident[key]
                    for key in ("id", "title", "status", "severity")
                    if incident.get(key) is not None
                }
                try:
                    response = generate_agent_response(
                        state["question"],
                        [],
                        [],
                        None,
                        can_propose=False,
                        client_account=state.get("client_account"),
                        incident_summary_data=summary_data,
                    )
                    if claims_live_incident_access_denied(response["answer"]):
                        return _validated_answer_update(
                            state,
                            incident_answer,
                            status="answered_fallback",
                            error="summary_consistency_guard",
                            guardrail_event={
                                "guardrail": "incident_response_consistency",
                                "failure_type": "content",
                                "action": "block",
                            },
                        )
                    return _validated_answer_update(state, response["answer"])
                except Exception:
                    logger.exception(
                        "Incident summary generation failed for run_id=%s",
                        state["run_id"],
                    )
                    return _validated_answer_update(
                        state,
                        incident_answer,
                        status="answered_fallback",
                        error="summary_generation_failed",
                    )
            return _validated_answer_update(state, incident_answer)
        if state["route"] == "both" and not state["context"] and not state.get("memories"):
            return _validated_answer_update(
                state, f"{NO_CONTEXT_ANSWER}\n\n{incident_answer}"
            )

    try:
        if state.get("request_route") == "general" and not state.get("pending_proposal"):
            response = generate_agent_response(
                state["question"], [], [], None, can_propose=False
            )
            answer_parts.append(append_support_redirect(response["answer"]))
        elif state.get("memory_enabled") and memory_store is not None:
            response = generate_agent_response(
                state["question"],
                state["context"],
                state.get("memories", []),
                state.get("pending_proposal"),
                can_propose=state.get("is_supervisor", False),
                client_account=state.get("client_account"),
                policy_only=state["route"] == "both" and incident_found,
            )
            answer = response["answer"]
            if (
                state["route"] == "both"
                and incident_found
                and claims_live_incident_access_denied(answer)
            ):
                answer = NO_CONTEXT_ANSWER
                model_guardrail_event = {
                    "guardrail": "incident_response_consistency",
                    "failure_type": "content",
                    "action": "block",
                }
            if state.get("request_route") == "general":
                answer = append_support_redirect(answer)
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
            response = generate_agent_response(
                state["question"],
                state["context"],
                [],
                None,
                can_propose=False,
                client_account=state.get("client_account"),
                policy_only=state["route"] == "both" and incident_found,
            )
            answer = response["answer"]
            if (
                state["route"] == "both"
                and incident_found
                and claims_live_incident_access_denied(answer)
            ):
                answer = NO_CONTEXT_ANSWER
                model_guardrail_event = {
                    "guardrail": "incident_response_consistency",
                    "failure_type": "content",
                    "action": "block",
                }
            answer_parts.append(answer)
    except Exception:
        logger.exception(
            "Support-agent generation failed for run_id=%s", state["run_id"]
        )
        incident_result = state["incident_result"]
        if incident_result and incident_result["outcome"] == "found":
            answer, guardrail_event = _validate_answer(
                format_incident_result(
                    incident_result["incident"] or {}, state["question"]
                )
            )
            return {
                "answer": answer,
                "status": "answered_fallback",
                "error": "generation_failed",
                "guardrail_events": _append_guardrail_event(state, guardrail_event),
            }
        return {
            "answer": SAFE_OUTPUT_FALLBACK,
            "status": "answered_fallback",
            "error": "Generation failed",
            "guardrail_events": _append_guardrail_event(
                state,
                {
                    "guardrail": "output_validation",
                    "failure_type": "structural",
                    "action": "block",
                },
            ),
        }

    incident_result = state["incident_result"]
    if state["route"] == "both" and not state["context"]:
        answer_parts.append(NO_CONTEXT_ANSWER)
    if incident_result and incident_result["outcome"] == "found":
        answer_parts.append(
            format_incident_result(
                incident_result["incident"] or {}, state["question"]
            )
        )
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
    answer, guardrail_event = _validate_answer("\n\n".join(answer_parts))
    events = list(state.get("guardrail_events", []))
    if model_guardrail_event:
        events.append(model_guardrail_event)
    if guardrail_event:
        events.append(guardrail_event)
    return {
        "answer": answer,
        "status": "answered_fallback" if model_guardrail_event or guardrail_event else status,
        "error": None,
        "memory_decision": memory_decision,
        "memory_proposal": memory_proposal,
        "guardrail_events": events,
    }


def _validated_answer_update(
    state: AgentState,
    answer: str,
    *,
    status: str = "answered",
    error: str | None = None,
    guardrail_event: dict[str, str] | None = None,
) -> dict[str, Any]:
    validated_answer, output_guardrail_event = _validate_answer(answer)
    events = list(state.get("guardrail_events", []))
    if guardrail_event:
        events.append(guardrail_event)
    if output_guardrail_event:
        events.append(output_guardrail_event)
    return {
        "answer": validated_answer,
        "status": (
            "answered_fallback"
            if guardrail_event or output_guardrail_event
            else status
        ),
        "error": error,
        "guardrail_events": events,
    }


def _validate_answer(answer: str) -> tuple[str, dict[str, str] | None]:
    valid, reason = validate_public_answer(answer)
    if valid:
        return answer, None
    failure_type = "structural" if reason == "invalid_answer_shape" else "content"
    return SAFE_OUTPUT_FALLBACK, {
        "guardrail": "output_validation",
        "failure_type": failure_type,
        "action": "block",
    }


def _append_guardrail_event(
    state: AgentState, event: dict[str, str] | None
) -> list[dict[str, str]]:
    events = list(state.get("guardrail_events", []))
    if event:
        events.append(event)
    return events


def _incident_failure_message(state: AgentState) -> str:
    incident_id = state["incident_id"] or "requested incident"
    result = state["incident_result"]
    if result and result["outcome"] == "missing_identifier":
        return "Please provide the incident ID so I can check its current status."
    if result and result["outcome"] == "not_found":
        return INCIDENT_NOT_FOUND_ANSWER.format(incident_id=incident_id)
    if result and result["outcome"] == "unauthorized":
        return INCIDENT_UNAVAILABLE_ANSWER.format(incident_id=incident_id)
    return INCIDENT_UNAVAILABLE_ANSWER.format(incident_id=incident_id)


def incident_fallback_answer_node(state: AgentState) -> dict[str, Any]:
    result = state["incident_result"]
    message = _incident_failure_message(state)
    if state["route"] == "both" and not state["context"]:
        message = f"{NO_CONTEXT_ANSWER} {message}"
    answer, guardrail_event = _validate_answer(message)
    return {
        "answer": answer,
        "status": "answered_fallback",
        "error": result["error_kind"] if result else "unavailable",
        "guardrail_events": _append_guardrail_event(state, guardrail_event),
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
            "blocked": END,
            "general": "generate_answer_node",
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
