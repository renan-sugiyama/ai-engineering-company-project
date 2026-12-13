import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from concurrent.futures import ThreadPoolExecutor
from langgraph.checkpoint.sqlite import SqliteSaver

KNOWLEDGE_API_DIR = Path(__file__).resolve().parents[2] / "services" / "knowledge-api"
sys.path.insert(0, str(KNOWLEDGE_API_DIR))

from app.memory import AgentMemoryStore, MEMORY_LIMIT, MEMORY_TTL, PROPOSAL_TTL
from app.auth import authenticate_agent_user, is_support_supervisor
from app.agent import create_support_agent
from app.runtime import AgentRunner, AgentTraceStore
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from unittest.mock import MagicMock, patch


NOW = datetime(2026, 12, 12, 12, tzinfo=UTC)
SUPERVISOR = "support-supervisor-1"


def make_proposal(
    *,
    content="Payroll tickets for retail clients resolve within 24 hours.",
    key="payroll_ticket_sla",
    category="escalation_procedure",
    scope="support",
    client_name=None,
):
    return {
        "content": content,
        "reason": "This is a reusable support procedure correction.",
        "category": category,
        "scope": scope,
        "client_name": client_name,
        "key": key,
        "reusable": True,
    }


def propose(store, proposal=None, *, run_id="proposal-run", now=NOW):
    return store.create_proposal(
        actor_id=SUPERVISOR,
        conversation_id="support-chat-1",
        run_id=run_id,
        question="Payroll tickets now resolve in 24 hours.",
        proposal=proposal or make_proposal(),
        authorized=True,
        now=now,
    )


def decide(store, intent, *, run_id="decision-run", now=NOW, confidence=0.99):
    return store.resolve_proposal(
        actor_id=SUPERVISOR,
        intent=intent,
        confidence=confidence,
        decision_message=f"I {intent} this proposal.",
        run_id=run_id,
        authorized=True,
        now=now,
    )


def test_approved_memory_survives_reopen_and_is_retrievable(tmp_path):
    database_path = tmp_path / "agent.db"
    store = AgentMemoryStore(database_path)

    assert propose(store)["status"] == "pending"
    assert store.list_active() == []
    assert decide(store, "approve")["status"] == "approved"

    reopened = AgentMemoryStore(database_path)
    memories = reopened.retrieve("What is the payroll ticket SLA for retail?", now=NOW)
    assert len(memories) == 1
    assert memories[0]["content"] == "Payroll tickets for retail clients resolve within 24 hours."
    assert memories[0]["approved_by"] == SUPERVISOR
    events = reopened.list_audit_events()
    assert [event["event_type"] for event in events] == [
        "proposal_created",
        "proposal_decision",
    ]
    assert events[0]["outcome"] == "pending"
    assert events[1]["outcome"] == "approved"
    assert events[0]["source_hash"]
    assert events[0]["content"] == memories[0]["content"]


@pytest.mark.parametrize(
    ("intent", "confidence", "expected"),
    [("reject", 0.99, "rejected"), ("ambiguous", 0.99, "discarded"), ("approve", 0.4, "discarded")],
)
def test_nonapproval_never_changes_active_memory(tmp_path, intent, confidence, expected):
    store = AgentMemoryStore(tmp_path / "agent.db")
    propose(store)

    assert decide(store, intent, confidence=confidence)["status"] == expected
    assert store.list_active() == []
    assert store.get_pending(SUPERVISOR, now=NOW) is None
    assert store.list_audit_events()[-1]["outcome"] in {"rejected", "ambiguous"}


def test_only_one_pending_proposal_exists_per_actor(tmp_path):
    store = AgentMemoryStore(tmp_path / "agent.db")
    assert propose(store)["status"] == "pending"

    second = propose(
        store,
        make_proposal(
            content="Finance clients require email confirmation before ticket closure.",
            key="finance_close_confirmation",
            category="client_preference",
            scope="client",
            client_name="Finance client",
        ),
        run_id="second-proposal-run",
    )

    assert second["status"] == "pending_exists"
    assert len([event for event in store.list_audit_events() if event["event_type"] == "proposal_created"]) == 1


def test_restricted_candidate_content_is_not_saved_in_audit_or_pending_state(tmp_path):
    store = AgentMemoryStore(tmp_path / "agent.db")
    restricted = make_proposal(
        content="Candidate Elena's interview rating is 4 out of 5.",
        key="candidate_rating",
    )

    result = propose(store, restricted)

    assert result == {"status": "discarded", "reason": "restricted_content"}
    assert store.get_pending(SUPERVISOR, now=NOW) is None
    assert store.list_active() == []
    event = store.list_audit_events()[0]
    assert event["outcome"] == "restricted_content"
    assert event["content"] is None
    assert "Elena" not in str(event)


def test_edit_requires_confirmation_before_approval(tmp_path):
    store = AgentMemoryStore(tmp_path / "agent.db")
    propose(store)
    edited = make_proposal(content="Payroll tickets resolve within 24 hours.")

    result = store.resolve_proposal(
        actor_id=SUPERVISOR,
        intent="edit",
        confidence=0.99,
        decision_message="Change the wording.",
        run_id="edit-run",
        authorized=True,
        edited_proposal=edited,
        now=NOW + timedelta(minutes=1),
    )

    assert result["status"] == "edited"
    assert store.list_active() == []
    assert store.get_pending(SUPERVISOR, now=NOW + timedelta(minutes=1))["content"] == edited["content"]
    assert decide(store, "approve", now=NOW + timedelta(minutes=2))["status"] == "approved"
    assert store.list_active()[0]["content"] == edited["content"]


def test_active_memory_capacity_evicts_oldest_and_preserves_audit(tmp_path):
    store = AgentMemoryStore(tmp_path / "agent.db")

    for number in range(MEMORY_LIMIT + 1):
        proposal = make_proposal(
            content=f"Support procedure {number} resolves through the controlled workflow.",
            key=f"supportprocedure{number}",
        )
        result = store.create_proposal(
            actor_id=f"{SUPERVISOR}-{number}",
            conversation_id=f"capacity-chat-{number}",
            run_id=f"capacity-run-{number}",
            question=proposal["content"],
            proposal=proposal,
            authorized=True,
            now=NOW,
        )
        assert result["status"] == "pending"
        decision = store.resolve_proposal(
            actor_id=f"{SUPERVISOR}-{number}",
            intent="approve",
            confidence=0.99,
            decision_message="Approved.",
            run_id=f"capacity-run-{number}",
            authorized=True,
            now=NOW,
        )
        assert decision["status"] == "approved"

    active = store.list_active()
    assert len(active) == MEMORY_LIMIT
    assert not any(entry["memory_key"] == "supportprocedure0" for entry in active)
    audit = store.list_audit_events()
    assert any(event["event_type"] == "memory_evicted" for event in audit)


def test_expired_pending_and_active_memories_are_not_retrieved(tmp_path):
    store = AgentMemoryStore(tmp_path / "agent.db")
    propose(store)
    assert store.get_pending(SUPERVISOR, now=NOW + PROPOSAL_TTL) is None
    assert store.list_audit_events()[-1]["outcome"] == "expired"

    propose(store, run_id="second-proposal", now=NOW + PROPOSAL_TTL + timedelta(seconds=1))
    decide(store, "approve", now=NOW + PROPOSAL_TTL + timedelta(seconds=2))
    after_expiry = NOW + PROPOSAL_TTL + timedelta(seconds=2) + MEMORY_TTL

    assert store.retrieve("payroll ticket SLA", now=after_expiry) == []
    assert store.list_active(now=after_expiry) == []


def test_client_scoped_memory_requires_trusted_client_account(tmp_path):
    store = AgentMemoryStore(tmp_path / "agent.db")
    proposal = make_proposal(
        content="Finance client wants email confirmation before closing tickets.",
        key="finance_close_confirmation",
        category="client_preference",
        scope="client",
        client_name="Finance client",
    )
    propose(store, proposal)
    decide(store, "approve")

    assert store.retrieve("Finance client email confirmation", now=NOW) == []
    assert store.retrieve(
        "email confirmation before closing tickets", client_account="Other client", now=NOW
    ) == []
    assert len(
        store.retrieve(
            "email confirmation before closing tickets",
            client_account="Finance client",
            now=NOW,
        )
    ) == 1


@patch("app.auth.httpx.Client")
def test_agent_identity_is_verified_by_auth_api(client_factory):
    client = MagicMock()
    client.__enter__.return_value = client
    client.post.return_value.status_code = 200
    client.post.return_value.json.return_value = {
        "userId": SUPERVISOR,
        "clientAccounts": ["test-client-a"],
    }
    client_factory.return_value = client

    principal = authenticate_agent_user(
        HTTPAuthorizationCredentials(scheme="Bearer", credentials="session-token")
    )

    assert principal == {
        "userId": SUPERVISOR,
        "clientAccounts": ["test-client-a"],
    }
    client.post.assert_called_once_with(
        "http://127.0.0.1:8003/login",
        headers={"Authorization": "Bearer session-token"},
    )


def test_supervisor_allowlist_fails_closed_when_missing_or_mismatched(monkeypatch):
    monkeypatch.delenv("KNOWLEDGE_AGENT_SUPERVISOR_USER_IDS", raising=False)
    assert not is_support_supervisor({"userId": SUPERVISOR})

    monkeypatch.setenv("KNOWLEDGE_AGENT_SUPERVISOR_USER_IDS", "support-supervisor-2")
    assert not is_support_supervisor({"userId": SUPERVISOR})

    monkeypatch.setenv(
        "KNOWLEDGE_AGENT_SUPERVISOR_USER_IDS", f"support-supervisor-2, {SUPERVISOR}"
    )
    assert is_support_supervisor({"userId": SUPERVISOR})


def test_missing_bearer_is_rejected():
    with pytest.raises(HTTPException) as error:
        authenticate_agent_user(None)

    assert error.value.status_code == 401


def test_unauthorized_approval_discards_without_active_write(tmp_path):
    store = AgentMemoryStore(tmp_path / "agent.db")
    propose(store)

    result = store.resolve_proposal(
        actor_id=SUPERVISOR,
        intent="approve",
        confidence=0.99,
        decision_message="Yes.",
        run_id="unauthorized-run",
        authorized=False,
        now=NOW,
    )

    assert result == {"status": "discarded", "reason": "unauthorized_approval"}
    assert store.list_active() == []


def test_concurrent_proposal_creation_keeps_one_pending(tmp_path):
    store = AgentMemoryStore(tmp_path / "agent.db")

    def create(run_number):
        return store.create_proposal(
            actor_id=SUPERVISOR,
            conversation_id=f"conversation-{run_number}",
            run_id=f"run-{run_number}",
            question="Payroll tickets now resolve in 24 hours.",
            proposal=make_proposal(),
            authorized=True,
            now=NOW,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(create, [1, 2]))

    assert sorted(result["status"] for result in results).count("pending") == 1
    assert store.get_pending(SUPERVISOR, now=NOW) is not None


def test_approved_and_rejected_cycles_are_visible_in_future_graph_turns(tmp_path):
    database_path = tmp_path / "agent.db"
    store = AgentMemoryStore(database_path)
    structured_responses = [
        {
            "answer": "Payroll tickets resolve within 24 hours. Should I remember this?",
            "memory_proposal": make_proposal(),
            "pending_decision": None,
        },
        {
            "answer": "I can answer the payroll procedure question.",
            "memory_proposal": None,
            "pending_decision": {"intent": "approve", "confidence": 0.99},
        },
        {
            "answer": "Payroll tickets resolve within 24 hours.",
            "memory_proposal": None,
            "pending_decision": None,
        },
        {
            "answer": "Finance clients prefer email confirmation. Should I remember this?",
            "memory_proposal": make_proposal(
                content="Finance client requires email confirmation before ticket closure.",
                key="finance_email_confirmation",
                category="client_preference",
                scope="client",
                client_name="Finance client",
            ),
            "pending_decision": None,
        },
        {
            "answer": "Understood.",
            "memory_proposal": None,
            "pending_decision": {"intent": "reject", "confidence": 0.99},
        },
        {
            "answer": "No approved finance-client preference was found.",
            "memory_proposal": None,
            "pending_decision": None,
        },
    ]
    with SqliteSaver.from_conn_string(str(tmp_path / "checkpoints.db")) as checkpointer:
        checkpointer.setup()
        graph = create_support_agent(checkpointer, store)
        runner = AgentRunner(graph, AgentTraceStore(database_path), store)
        with (
            patch("app.agent.retrieve", return_value=[]),
            patch(
                "app.agent.generate_agent_response", side_effect=structured_responses
            ) as generate,
        ):
            proposal_turn = runner.invoke(
                "approved-proposal",
                "Nexova payroll support procedure changed to 24 hours.",
                actor_id=SUPERVISOR,
                conversation_id="support-chat-approved",
                is_supervisor=True,
            )
            assert "Would you like me to remember" in proposal_turn["answer"]
            assert store.list_active() == []

            approval_turn = runner.invoke(
                "approved-decision",
                "Yes, and what is the Nexova payroll support procedure?",
                actor_id=SUPERVISOR,
                conversation_id="support-chat-approved",
                is_supervisor=True,
            )
            assert approval_turn["memory_decision"]["status"] == "approved"

            future_turn = runner.invoke(
                "approved-future-query",
                "What is the Nexova payroll support procedure?",
                actor_id=SUPERVISOR,
                conversation_id="support-chat-future",
                is_supervisor=True,
            )
            assert future_turn["answer"] == "Payroll tickets resolve within 24 hours."
            assert generate.call_args_list[2].args[2][0]["content"] == make_proposal()["content"]

            runner.invoke(
                "rejected-proposal",
                "Finance client prefers email confirmation before closure.",
                actor_id=SUPERVISOR,
                conversation_id="support-chat-rejected",
                is_supervisor=True,
            )
            rejected_turn = runner.invoke(
                "rejected-decision",
                "No, do not remember that preference.",
                actor_id=SUPERVISOR,
                conversation_id="support-chat-rejected",
                is_supervisor=True,
            )
            assert rejected_turn["memory_decision"]["status"] == "rejected"

            rejected_future_turn = runner.invoke(
                "rejected-future-query",
                "What does the Finance client prefer?",
                actor_id=SUPERVISOR,
                conversation_id="support-chat-after-rejection",
                is_supervisor=True,
            )
            assert rejected_future_turn["memories"] == []
            assert len(store.list_active()) == 1


def test_memory_only_future_question_reaches_structured_generation(tmp_path):
    store = AgentMemoryStore(tmp_path / "agent.db")
    proposal = make_proposal(
        content="Retail payroll tickets resolve within 24 hours.",
        key="retail_payroll_resolution_sla",
    )
    proposal_result = store.create_proposal(
        actor_id=SUPERVISOR,
        conversation_id="memory-only-chat",
        run_id="memory-only-proposal",
        question=proposal["content"],
        proposal=proposal,
        authorized=True,
        now=NOW,
    )
    assert proposal_result["status"] == "pending"
    assert store.resolve_proposal(
        actor_id=SUPERVISOR,
        intent="approve",
        confidence=0.99,
        decision_message="Yes.",
        run_id="memory-only-approval",
        authorized=True,
        now=NOW,
    )["status"] == "approved"

    memories = store.retrieve("What is the retail payroll ticket resolution SLA?", now=NOW)
    assert memories[0]["content"] == "Retail payroll tickets resolve within 24 hours."


def test_restricted_interaction_is_not_written_to_checkpoint_or_trace(tmp_path):
    database_path = tmp_path / "agent.db"
    store = AgentMemoryStore(database_path)
    with SqliteSaver.from_conn_string(str(tmp_path / "checkpoints.db")) as checkpointer:
        checkpointer.setup()
        graph = create_support_agent(checkpointer, store)
        runner = AgentRunner(graph, AgentTraceStore(database_path), store)

        result = runner.invoke(
            "restricted-run",
            "Candidate Elena's interview rating is 4 out of 5.",
            actor_id=SUPERVISOR,
            conversation_id="restricted-chat",
            is_supervisor=True,
        )

        trace = runner.trace_store.get_run("restricted-run")
        checkpoint = graph.get_state({"configurable": {"thread_id": "restricted-run"}})

    assert result["status"] == "answered_fallback"
    assert "cannot be handled" in result["answer"]
    assert trace["question"] == "[redacted restricted content]"
    assert "Elena" not in str(trace)
    assert checkpoint.values == {}
    assert store.list_active() == []
    assert store.list_audit_events()[0]["content"] is None