import sys
from importlib import import_module
from pathlib import Path
from unittest.mock import Mock, patch

import httpx
import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.sqlite import SqliteSaver

KNOWLEDGE_API_DIR = Path(__file__).resolve().parents[2] / "services" / "knowledge-api"
sys.path.insert(0, str(KNOWLEDGE_API_DIR))

agent_module = import_module("app.agent")
auth_module = import_module("app.auth")
external_tools_module = import_module("app.external_tools")
NO_CONTEXT_ANSWER = agent_module.NO_CONTEXT_ANSWER
create_support_agent = agent_module.create_support_agent
lookup_incident = external_tools_module.lookup_incident
AgentRunner = import_module("app.runtime").AgentRunner
AgentTraceStore = import_module("app.runtime").AgentTraceStore
create_app = import_module("main").create_app


def authenticated_agent_client(app, user_id="support-supervisor-1"):
    app.dependency_overrides[auth_module.authenticate_agent_user] = lambda: {
        "userId": user_id
    }
    return TestClient(app)


@pytest.fixture(name="agent_runtime")
def build_agent_runtime(tmp_path):
    checkpoint_path = tmp_path / "checkpoints.db"
    trace_store = AgentTraceStore(tmp_path / "traces.db")
    with SqliteSaver.from_conn_string(str(checkpoint_path)) as checkpointer:
        checkpointer.setup()
        graph = create_support_agent(checkpointer)
        yield AgentRunner(graph, trace_store), graph


def incident_record(incident_id="482"):
    return {
        "id": incident_id,
        "title": "Login unavailable",
        "description": "Users cannot sign in.",
        "channel": "email",
        "type": "access",
        "severity": "high",
        "responsible_area": "technical_support",
        "status": "in_progress",
        "reporter": "Support team",
        "client_account": None,
        "updated_at": "2026-12-07T10:00:00+00:00",
        "sla_target_at": None,
    }


def test_incident_tool_uses_get_auth_and_four_second_timeout(monkeypatch):
    monkeypatch.setenv("INCIDENT_API_BASE_URL", "http://incident.test/")
    monkeypatch.setenv("INCIDENT_API_USER", "configured-user")
    response = Mock(status_code=200)
    response.json.return_value = {
        "incident": incident_record(),
        "audit_history": [],
    }
    response.raise_for_status.return_value = None

    with patch.object(external_tools_module.httpx, "get", return_value=response) as get:
        result = lookup_incident("482")

    assert result == {
        "outcome": "found",
        "incident": incident_record(),
        "error_kind": None,
    }
    get.assert_called_once_with(
        "http://incident.test/incidents/482",
        headers={"X-Backoffice-User": "configured-user"},
        timeout=4.0,
    )


def test_incident_tool_returns_not_found_without_parsing_a_record(monkeypatch):
    monkeypatch.setenv("INCIDENT_API_USER", "configured-user")
    with patch.object(
        external_tools_module.httpx, "get", return_value=Mock(status_code=404)
    ):
        result = lookup_incident("missing")

    assert result == {
        "outcome": "not_found",
        "incident": None,
        "error_kind": "not_found",
    }


def test_incident_tool_does_not_call_service_without_identifier(monkeypatch):
    monkeypatch.setenv("INCIDENT_API_USER", "configured-user")
    with patch.object(external_tools_module.httpx, "get") as get:
        result = lookup_incident("")

    assert result["outcome"] == "missing_identifier"
    get.assert_not_called()


@pytest.mark.parametrize(
    ("failure", "error_kind"),
    [
        (httpx.TimeoutException("timed out"), "timeout"),
        (
            httpx.ConnectError(
                "connection failed",
                request=httpx.Request("GET", "http://incident.test/incidents/482"),
            ),
            "connection",
        ),
    ],
)
def test_incident_tool_recovers_from_network_failures(
    monkeypatch, failure, error_kind
):
    monkeypatch.setenv("INCIDENT_API_USER", "configured-user")
    with patch.object(external_tools_module.httpx, "get", side_effect=failure):
        result = lookup_incident("482")

    assert result["outcome"] == "unavailable"
    assert result["incident"] is None
    assert result["error_kind"] == error_kind


def test_incident_tool_recovers_from_http_and_invalid_response(monkeypatch):
    monkeypatch.setenv("INCIDENT_API_USER", "configured-user")
    request = httpx.Request("GET", "http://incident.test/incidents/482")
    http_error_response = httpx.Response(503, request=request)
    malformed_response = Mock(status_code=200)
    malformed_response.json.return_value = {"incident": {}}
    malformed_response.raise_for_status.return_value = None

    with patch.object(
        external_tools_module.httpx,
        "get",
        side_effect=[http_error_response, malformed_response],
    ):
        http_error = lookup_incident("482")
        invalid_response = lookup_incident("482")

    assert http_error["error_kind"] == "http_status"
    assert invalid_response["error_kind"] == "invalid_response"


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


def test_unrelated_question_skips_rag_and_incident_tool(agent_runtime):
    runner, _ = agent_runtime
    with (
        patch.object(
            agent_module,
            "retrieve",
            side_effect=AssertionError("unrelated questions must not call RAG"),
        ),
        patch.object(
            agent_module,
            "lookup_incident",
            side_effect=AssertionError("unrelated questions must not call incident API"),
        ),
        patch.object(
            agent_module,
            "generate_answer",
            side_effect=AssertionError("unrelated questions must not call generation"),
        ),
    ):
        result = runner.invoke("no-source-run", "What is the capital of Portugal?")

    trace = runner.trace_store.get_run("no-source-run")
    assert result["answer"] == NO_CONTEXT_ANSWER
    assert result["status"] == "answered_no_context"
    assert trace["events"][0]["state"]["route"] == "none"
    assert [event["node"] for event in trace["events"]] == [
        "receive_question_node",
        "no_context_answer_node",
        "END",
    ]


def test_incident_question_uses_tool_without_rag(agent_runtime):
    runner, _ = agent_runtime
    result_payload = {
        "outcome": "found",
        "incident": incident_record(),
        "error_kind": None,
    }
    with (
        patch.object(
            agent_module,
            "retrieve",
            side_effect=AssertionError("incident lookup must not call RAG"),
        ),
        patch.object(agent_module, "lookup_incident", return_value=result_payload),
        patch.object(
            agent_module,
            "generate_answer",
            side_effect=AssertionError("live incident answers are deterministic"),
        ),
    ):
        result = runner.invoke("incident-only-run", "What's the status of ticket 482?")

    trace = runner.trace_store.get_run("incident-only-run")
    assert result["status"] == "answered"
    assert "Status: in_progress" in result["answer"]
    assert [event["node"] for event in trace["events"]] == [
        "receive_question_node",
        "lookup_incident_node",
        "generate_answer_node",
        "END",
    ]
    assert trace["events"][0]["state"]["route"] == "incident"
    assert trace["events"][1]["state"]["incident_result"]["outcome"] == "found"


def test_knowledge_question_uses_rag_without_incident_tool(agent_runtime):
    runner, _ = agent_runtime
    chunk = {"source_document": "policy", "text": "Critical incidents use the approved SLA."}
    with (
        patch.object(agent_module, "retrieve", return_value=[chunk]),
        patch.object(
            agent_module,
            "lookup_incident",
            side_effect=AssertionError("policy questions must not call incident API"),
        ),
        patch.object(agent_module, "generate_answer", return_value="Use the approved SLA."),
    ):
        result = runner.invoke("rag-only-run", "What is the policy for critical incidents?")

    trace = runner.trace_store.get_run("rag-only-run")
    assert result["answer"] == "Use the approved SLA."
    assert [event["node"] for event in trace["events"]] == [
        "receive_question_node",
        "retrieve_context_node",
        "generate_answer_node",
        "END",
    ]
    assert trace["events"][0]["state"]["route"] == "rag"


def test_combined_question_runs_rag_then_incident_and_separates_evidence(agent_runtime):
    runner, _ = agent_runtime
    chunk = {"source_document": "policy", "text": "Escalate critical incidents immediately."}
    tool_result = {
        "outcome": "found",
        "incident": incident_record(),
        "error_kind": None,
    }
    with (
        patch.object(agent_module, "retrieve", return_value=[chunk]),
        patch.object(agent_module, "lookup_incident", return_value=tool_result),
        patch.object(agent_module, "generate_answer", return_value="Escalate critical incidents immediately.") as generate,
    ):
        result = runner.invoke(
            "combined-run",
            "What is the status of ticket 482 and what is our escalation policy?",
        )

    trace = runner.trace_store.get_run("combined-run")
    nodes = [event["node"] for event in trace["events"]]
    assert nodes == [
        "receive_question_node",
        "retrieve_context_node",
        "lookup_incident_node",
        "generate_answer_node",
        "END",
    ]
    assert trace["events"][0]["state"]["route"] == "both"
    assert trace["events"][0]["state"]["sources"] == ["rag", "incident"]
    assert "policy" in generate.call_args.args[0].lower()
    assert "Do not state or infer any live incident details" in generate.call_args.args[0]
    assert "Escalate critical incidents immediately." in result["answer"]
    assert "Status: in_progress" in result["answer"]


def test_combined_route_reports_missing_rag_context_with_live_incident(agent_runtime):
    runner, _ = agent_runtime
    tool_result = {
        "outcome": "found",
        "incident": incident_record(),
        "error_kind": None,
    }
    with (
        patch.object(agent_module, "retrieve", return_value=[]),
        patch.object(agent_module, "lookup_incident", return_value=tool_result),
        patch.object(
            agent_module,
            "generate_answer",
            side_effect=AssertionError("empty RAG context must not be generated"),
        ),
    ):
        result = runner.invoke(
            "combined-empty-context-run",
            "What is the status of ticket 482 and what is our escalation policy?",
        )

    assert NO_CONTEXT_ANSWER in result["answer"]
    assert "Status: in_progress" in result["answer"]


@pytest.mark.parametrize(
    ("outcome", "error_kind", "expected_text"),
    [
        ("not_found", "not_found", "couldn't find incident 482"),
        ("unavailable", "timeout", "couldn't confirm the status of incident 482"),
    ],
)
def test_incident_failure_returns_honest_fallback_without_rag_or_generation(
    agent_runtime, outcome, error_kind, expected_text
):
    runner, _ = agent_runtime
    result_payload = {"outcome": outcome, "incident": None, "error_kind": error_kind}
    with (
        patch.object(
            agent_module,
            "retrieve",
            side_effect=AssertionError("incident-only fallback must not call RAG"),
        ),
        patch.object(agent_module, "lookup_incident", return_value=result_payload),
        patch.object(
            agent_module,
            "generate_answer",
            side_effect=AssertionError("failed lookup must not reach generation"),
        ),
    ):
        result = runner.invoke("incident-fallback-run", "What's the status of ticket 482?")

    trace = runner.trace_store.get_run("incident-fallback-run")
    assert result["status"] == "answered_fallback"
    assert expected_text in result["answer"]
    assert "in_progress" not in result["answer"]
    assert trace["events"][1]["state"]["incident_result"]["outcome"] == outcome
    assert trace["events"][2]["node"] == "incident_fallback_answer_node"


def test_incident_question_without_identifier_asks_for_one(agent_runtime):
    runner, _ = agent_runtime
    with (
        patch.object(
            agent_module,
            "retrieve",
            side_effect=AssertionError("incident lookup must not call RAG"),
        ),
        patch.object(
            agent_module,
            "lookup_incident",
            return_value={
                "outcome": "missing_identifier",
                "incident": None,
                "error_kind": "missing_identifier",
            },
        ) as lookup,
    ):
        result = runner.invoke("missing-id-run", "What's the status of the ticket?")

    assert result["status"] == "answered_fallback"
    assert "provide the incident ID" in result["answer"]
    lookup.assert_called_once_with("")


def test_combined_lookup_failure_keeps_rag_answer_and_discloses_missing_live_fact(agent_runtime):
    runner, _ = agent_runtime
    with (
        patch.object(agent_module, "retrieve", return_value=[{"text": "Escalate critical incidents immediately."}]),
        patch.object(
            agent_module,
            "lookup_incident",
            return_value={"outcome": "unavailable", "incident": None, "error_kind": "timeout"},
        ),
        patch.object(agent_module, "generate_answer", return_value="Escalate critical incidents immediately."),
    ):
        result = runner.invoke(
            "combined-fallback-run",
            "What is the status of ticket 482 and what is our escalation policy?",
        )

    assert "Escalate critical incidents immediately." in result["answer"]
    assert "couldn't confirm the status of incident 482" in result["answer"]
    assert "in_progress" not in result["answer"]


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
        patch.object(
            agent_module,
            "generate_agent_response",
            return_value={"answer": NO_CONTEXT_ANSWER, "memory_proposal": None, "pending_decision": None},
        ),
        authenticated_agent_client(app) as client,
    ):
        response = client.post(
            "/agent/query",
            json={"question": "What is not in the knowledge base?", "conversation_id": "chat-1"},
        )
        payload = response.json()
        trace_response = client.get(f"/agent/runs/{payload['run_id']}")

    assert response.status_code == 200
    assert payload["status"] == "answered_no_context"
    assert payload["answer"] == NO_CONTEXT_ANSWER
    assert payload["run_id"]
    assert trace_response.status_code == 200
    assert trace_response.json()["events"][-1]["node"] == "END"


def test_agent_endpoint_exposes_incident_source_in_queryable_trace(tmp_path):
    app = create_app(tmp_path / "incident-api.db")
    result_payload = {
        "outcome": "found",
        "incident": incident_record(),
        "error_kind": None,
    }
    with (
        patch.object(
            agent_module,
            "retrieve",
            side_effect=AssertionError("incident-only route must not use RAG"),
        ),
        patch.object(agent_module, "lookup_incident", return_value=result_payload),
        patch.object(
            agent_module,
            "generate_agent_response",
            return_value={"answer": "", "memory_proposal": None, "pending_decision": None},
        ),
        authenticated_agent_client(app) as client,
    ):
        response = client.post(
            "/agent/query",
            json={"question": "What's the status of ticket 482?", "conversation_id": "chat-2"},
        )
        payload = response.json()
        trace_response = client.get(f"/agent/runs/{payload['run_id']}")

    trace = trace_response.json()
    assert response.status_code == 200
    assert payload["status"] == "answered"
    assert trace_response.status_code == 200
    assert [event["node"] for event in trace["events"]] == [
        "receive_question_node",
        "load_agent_memory_node",
        "lookup_incident_node",
        "generate_answer_node",
        "END",
    ]
    assert trace["events"][2]["state"]["incident_result"]["outcome"] == "found"
    assert trace["events"][2]["state"]["incident_result"]["incident"] == {
        "id": "482",
        "status": "in_progress",
    }
    assert "Users cannot sign in." not in str(trace["events"])
    assert "Support team" not in str(trace["events"])
    assert trace["success"] is True


def test_agent_endpoint_rejects_blank_question(tmp_path):
    with authenticated_agent_client(create_app(tmp_path / "api.db")) as client:
        response = client.post(
            "/agent/query",
            json={"question": "   ", "conversation_id": "chat-3"},
        )

    assert response.status_code == 422


def test_agent_endpoint_hides_graph_failure_details(tmp_path):
    app = create_app(tmp_path / "api.db")
    with (
        patch.object(
            agent_module,
            "retrieve",
            side_effect=RuntimeError("private provider detail"),
        ),
        authenticated_agent_client(app) as client,
    ):
        response = client.post(
            "/agent/query",
            json={"question": "What is the fee?", "conversation_id": "chat-failure"},
        )

    assert response.status_code == 503
    assert "private provider detail" not in response.text
    assert response.json()["detail"] == "Knowledge agent unavailable"
