from __future__ import annotations

import logging
from typing import Any, Literal, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from data.pipelines.rag import DEFAULT_K, DEFAULT_MIN_SCORE, generate_answer, retrieve

logger = logging.getLogger(__name__)

NO_CONTEXT_ANSWER = "Nexova's knowledge base does not contain enough relevant information to answer that question."
PUBLIC_AGENT_ERROR = "The knowledge agent could not complete the request."


class AgentState(TypedDict):
    run_id: str
    question: str
    context: list[dict[str, Any]]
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
    return {"question": question, "status": "received", "error": None}


def route_after_receiving(state: AgentState) -> Literal["invalid", "retrieve"]:
    return "invalid" if state["status"] == "invalid_question" else "retrieve"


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
) -> Literal["error", "no_context", "generate"]:
    if state["status"] == "error":
        return "error"
    return "generate" if state["context"] else "no_context"


def generate_answer_node(state: AgentState) -> dict[str, Any]:
    try:
        answer = generate_answer(state["question"], state["context"])
    except Exception:
        logger.exception(
            "Support-agent generation failed for run_id=%s", state["run_id"]
        )
        return {"status": "error", "error": "Generation failed"}
    return {"answer": answer, "status": "answered", "error": None}


def no_context_answer_node(_state: AgentState) -> dict[str, Any]:
    return {"answer": NO_CONTEXT_ANSWER, "status": "answered_no_context", "error": None}


def error_node(_state: AgentState) -> dict[str, Any]:
    return {"error": PUBLIC_AGENT_ERROR, "status": "error"}


def create_support_agent(
    checkpointer: BaseCheckpointSaver | None,
) -> CompiledStateGraph:
    graph = StateGraph(AgentState)
    graph.add_node("receive_question_node", receive_question_node)
    graph.add_node("retrieve_context_node", retrieve_context_node)
    graph.add_node("generate_answer_node", generate_answer_node)
    graph.add_node("no_context_answer_node", no_context_answer_node)
    graph.add_node("error_node", error_node)
    graph.add_edge(START, "receive_question_node")
    graph.add_conditional_edges(
        "receive_question_node",
        route_after_receiving,
        {"invalid": END, "retrieve": "retrieve_context_node"},
    )
    graph.add_conditional_edges(
        "retrieve_context_node",
        route_after_retrieval,
        {
            "error": "error_node",
            "no_context": "no_context_answer_node",
            "generate": "generate_answer_node",
        },
    )
    graph.add_edge("generate_answer_node", END)
    graph.add_edge("no_context_answer_node", END)
    graph.add_edge("error_node", END)
    try:
        return graph.compile(checkpointer=checkpointer)
    except Exception as exc:
        raise RuntimeError("Unable to compile the Nexova support-agent graph") from exc
