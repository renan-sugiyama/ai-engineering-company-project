import sys
from importlib import import_module
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.sqlite import SqliteSaver

KNOWLEDGE_API_DIR = Path(__file__).resolve().parents[2] / "services" / "knowledge-api"
sys.path.insert(0, str(KNOWLEDGE_API_DIR))

agent_module = import_module("app.agent")
NO_CONTEXT_ANSWER = agent_module.NO_CONTEXT_ANSWER
create_support_agent = agent_module.create_support_agent
AgentRunner = import_module("app.runtime").AgentRunner
AgentTraceStore = import_module("app.runtime").AgentTraceStore
create_app = import_module("main").create_app


@pytest.fixture(name="agent_runtime")
def build_agent_runtime(tmp_path):
    checkpoint_path = tmp_path / "checkpoints.db"
    trace_store = AgentTraceStore(tmp_path / "traces.db")
    with SqliteSaver.from_conn_string(str(checkpoint_path)) as checkpointer:
        checkpointer.setup()
        graph = create_support_agent(checkpointer)
        yield AgentRunner(graph, trace_store), graph


def test_empty_question_ends_before_retrieval(agent_runtime):
    runner, _ = agent_runtime
    with patch.object(
        agent_module, "retrieve", side_effect=AssertionError("retrieval must not run")
    ):
        result = runner.invoke("invalid-run", "   ")

    trace = runner.trace_store.get_run("invalid-run")
    assert result["status"] == "invalid_question"
    assert [event["node"] for event in trace["events"]] == [
        "receive_question_node",
        "END",
    ]
    assert trace["events"][0]["state"]["error"] == "Question must not be blank"


def test_no_context_routes_to_deterministic_answer(agent_runtime):
    runner, _ = agent_runtime
    with (
        patch.object(agent_module, "retrieve", return_value=[]) as retrieve,
        patch.object(
            agent_module,
            "generate_answer",
            side_effect=AssertionError("generation must not run"),
        ),
    ):
        result = runner.invoke(
            "no-context-run", "What is the policy for an unknown offer?"
        )

    trace = runner.trace_store.get_run("no-context-run")
    assert result["answer"] == NO_CONTEXT_ANSWER
    assert result["status"] == "answered_no_context"
    assert [event["node"] for event in trace["events"]] == [
        "receive_question_node",
        "retrieve_context_node",
        "no_context_answer_node",
        "END",
    ]
    retrieve.assert_called_once()


def test_retrieved_context_is_passed_unchanged_to_generation(agent_runtime):
    runner, _ = agent_runtime
    chunk = {
        "source_document": "nexova-pricing-model.en.md",
        "section": "Executive headhunting",
        "text": "Standard fee: 22% of the hired role's gross annual salary.",
    }
    generated_answer = "The standard headhunting fee is 22% of gross annual salary."
    with (
        patch.object(agent_module, "retrieve", return_value=[chunk]),
        patch.object(
            agent_module, "generate_answer", return_value=generated_answer
        ) as generate,
    ):
        result = runner.invoke("context-run", "  What is the fee? ")

    trace = runner.trace_store.get_run("context-run")
    generate.assert_called_once_with("What is the fee?", [chunk])
    assert result["answer"] == generated_answer
    assert [event["node"] for event in trace["events"]] == [
        "receive_question_node",
        "retrieve_context_node",
        "generate_answer_node",
        "END",
    ]
    assert trace["events"][1]["state"]["context"] == [chunk]


def test_grounded_policy_trace_contains_source_and_approval_rule(agent_runtime):
    runner, _ = agent_runtime
    question = "What is Nexova's headhunting fee and when is a discount allowed?"
    policy_text = (
        "Standard fee: 22% of the hired role's gross annual salary. "
        "A discount below 22% must never be offered without Marcos Ib\u00e1\u00f1ez's approval."
    )
    chunk = {
        "source_document": "nexova-objection-handling.en.md",
        "section": "22% seems expensive compared to other firms",
        "text": policy_text,
    }
    grounded_answer = "The standard fee is 22%; any discount below 22% requires Marcos Ib\u00e1\u00f1ez's approval."
    with (
        patch.object(agent_module, "retrieve", return_value=[chunk]),
        patch.object(agent_module, "generate_answer", return_value=grounded_answer),
    ):
        runner.invoke("grounded-run", question)

    trace = runner.trace_store.get_run("grounded-run")
    event_state = trace["events"][1]["state"]
    assert (
        event_state["context"][0]["source_document"]
        == "nexova-objection-handling.en.md"
    )
    assert "22%" in event_state["context"][0]["text"]
    assert "Marcos Ib\u00e1\u00f1ez" in event_state["context"][0]["text"]
    assert "22%" in trace["answer"]
    assert "Marcos Ib\u00e1\u00f1ez" in trace["answer"]


def test_graph_compile_failure_has_clear_setup_error():
    with patch.object(
        agent_module.StateGraph, "compile", side_effect=ValueError("compile detail")
    ):
        with pytest.raises(
            RuntimeError, match="Unable to compile the Nexova support-agent graph"
        ):
            create_support_agent(None)


def test_checkpoints_capture_retrieval_and_final_state(agent_runtime):
    runner, graph = agent_runtime
    chunk = {"source_document": "pricing", "text": "Standard fee: 22%."}
    with (
        patch.object(agent_module, "retrieve", return_value=[chunk]),
        patch.object(
            agent_module, "generate_answer", return_value="The standard fee is 22%."
        ),
    ):
        runner.invoke("checkpoint-run", "What is the fee?")

    config = {"configurable": {"thread_id": "checkpoint-run"}}
    final_state = graph.get_state(config)
    history = list(graph.get_state_history(config))
    statuses = {snapshot.values.get("status") for snapshot in history}
    assert final_state.values["run_id"] == "checkpoint-run"
    assert final_state.values["status"] == "answered"
    assert "retrieved" in statuses
    assert "answered" in statuses


def test_sqlite_checkpoint_survives_saver_reopen(tmp_path):
    checkpoint_path = tmp_path / "persistent-checkpoints.db"
    config = {"configurable": {"thread_id": "persistent-run"}}
    initial_state = {
        "run_id": "persistent-run",
        "question": "What is the fee?",
        "context": [],
        "answer": None,
        "error": None,
        "status": "started",
    }
    with (
        patch.object(
            agent_module, "retrieve", return_value=[{"text": "Standard fee: 22%."}]
        ),
        patch.object(
            agent_module, "generate_answer", return_value="The standard fee is 22%."
        ),
    ):
        with SqliteSaver.from_conn_string(str(checkpoint_path)) as checkpointer:
            checkpointer.setup()
            graph = create_support_agent(checkpointer)
            graph.invoke(initial_state, config=config)

    with SqliteSaver.from_conn_string(str(checkpoint_path)) as checkpointer:
        checkpointer.setup()
        restored_graph = create_support_agent(checkpointer)
        restored_state = restored_graph.get_state(config)

    assert restored_state.values["run_id"] == "persistent-run"
    assert restored_state.values["status"] == "answered"
    assert restored_state.values["answer"] == "The standard fee is 22%."


def test_agent_endpoint_returns_answer_and_queryable_trace(tmp_path):
    app = create_app(tmp_path / "api.db")
    with (
        patch.object(agent_module, "retrieve", return_value=[]),
        TestClient(app) as client,
    ):
        response = client.post(
            "/agent/query", json={"question": "What is not in the knowledge base?"}
        )
        payload = response.json()
        trace_response = client.get(f"/agent/runs/{payload['run_id']}")

    assert response.status_code == 200
    assert payload["status"] == "answered_no_context"
    assert payload["answer"] == NO_CONTEXT_ANSWER
    assert payload["run_id"]
    assert trace_response.status_code == 200
    assert trace_response.json()["events"][-1]["node"] == "END"


def test_agent_endpoint_rejects_blank_question(tmp_path):
    with TestClient(create_app(tmp_path / "api.db")) as client:
        response = client.post("/agent/query", json={"question": "   "})

    assert response.status_code == 422


def test_agent_endpoint_hides_graph_failure_details(tmp_path):
    app = create_app(tmp_path / "api.db")
    with (
        patch.object(
            agent_module,
            "retrieve",
            side_effect=RuntimeError("private provider detail"),
        ),
        TestClient(app) as client,
    ):
        response = client.post("/agent/query", json={"question": "What is the fee?"})

    assert response.status_code == 503
    assert "private provider detail" not in response.text
    assert response.json()["detail"] == "Knowledge agent unavailable"
