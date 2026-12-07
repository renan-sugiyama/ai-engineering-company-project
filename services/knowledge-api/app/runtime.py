from __future__ import annotations

import copy
import json
import logging
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from langgraph.graph.state import CompiledStateGraph

from .agent import PUBLIC_AGENT_ERROR, AgentState

logger = logging.getLogger(__name__)


def _trace_snapshot(state: AgentState) -> AgentState:
    snapshot = copy.deepcopy(state)
    result = snapshot.get("incident_result")
    if result and isinstance(result.get("incident"), dict):
        incident = result["incident"]
        result["incident"] = {
            key: incident[key]
            for key in ("id", "status")
            if key in incident
        }
    return snapshot


class AgentTraceStore:
    def __init__(self, database_path: str | Path):
        self.database_path = str(database_path)
        if self.database_path != ":memory:":
            Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS agent_runs (
                    run_id TEXT PRIMARY KEY,
                    question TEXT NOT NULL,
                    status TEXT NOT NULL,
                    answer TEXT,
                    error TEXT,
                    success INTEGER NOT NULL,
                    started_at TEXT NOT NULL,
                    completed_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS agent_run_events (
                    run_id TEXT NOT NULL REFERENCES agent_runs(run_id),
                    event_index INTEGER NOT NULL,
                    node TEXT NOT NULL,
                    occurred_at TEXT NOT NULL,
                    state_json TEXT NOT NULL,
                    PRIMARY KEY (run_id, event_index)
                );
                """
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    def record(self, trace: dict[str, Any]) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO agent_runs
                    (run_id, question, status, answer, error, success, started_at, completed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    trace["run_id"],
                    trace["question"],
                    trace["status"],
                    trace["answer"],
                    trace["error"],
                    int(trace["success"]),
                    trace["started_at"],
                    trace["completed_at"],
                ),
            )
            connection.executemany(
                """
                INSERT INTO agent_run_events (run_id, event_index, node, occurred_at, state_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                [
                    (
                        trace["run_id"],
                        index,
                        event["node"],
                        event["occurred_at"],
                        json.dumps(event["state"], ensure_ascii=True, default=str),
                    )
                    for index, event in enumerate(trace["events"])
                ],
            )

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            run = connection.execute(
                "SELECT * FROM agent_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            if run is None:
                return None
            events = connection.execute(
                "SELECT node, occurred_at, state_json FROM agent_run_events WHERE run_id = ? ORDER BY event_index",
                (run_id,),
            ).fetchall()
        return {
            **dict(run),
            "success": bool(run["success"]),
            "events": [
                {
                    "node": event["node"],
                    "occurred_at": event["occurred_at"],
                    "state": json.loads(event["state_json"]),
                }
                for event in events
            ],
        }

    def list_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as connection:
            runs = connection.execute(
                "SELECT * FROM agent_runs ORDER BY completed_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [{**dict(run), "success": bool(run["success"])} for run in runs]


class AgentRunner:
    def __init__(self, graph: CompiledStateGraph, trace_store: AgentTraceStore):
        self.graph = graph
        self.trace_store = trace_store

    def invoke(self, run_id: str, question: str) -> dict[str, Any]:
        started_at = datetime.now(UTC).isoformat()
        state: AgentState = {
            "run_id": run_id,
            "question": question,
            "context": [],
            "route": "none",
            "sources": [],
            "incident_id": None,
            "incident_result": None,
            "answer": None,
            "error": None,
            "status": "started",
        }
        events: list[dict[str, Any]] = []
        config = {"configurable": {"thread_id": run_id}}
        try:
            for update in self.graph.stream(
                state, config=config, stream_mode="updates"
            ):
                for node, values in update.items():
                    state.update(values)
                    events.append(
                        {
                            "node": node,
                            "occurred_at": datetime.now(UTC).isoformat(),
                            "state": _trace_snapshot(state),
                        }
                    )
            checkpoint = self.graph.get_state(config)
            state.update(checkpoint.values)
        except Exception:
            logger.exception("Support-agent execution failed for run_id=%s", run_id)
            state.update({"status": "error", "error": PUBLIC_AGENT_ERROR})
        events.append(
            {
                "node": "END",
                "occurred_at": datetime.now(UTC).isoformat(),
                "state": _trace_snapshot(state),
            }
        )
        completed_at = datetime.now(UTC).isoformat()
        trace = {
            "run_id": run_id,
            "question": question,
            "status": state["status"],
            "answer": state["answer"],
            "error": state["error"],
            "success": state["status"]
            in {"answered", "answered_no_context", "answered_fallback"},
            "started_at": started_at,
            "completed_at": completed_at,
            "events": events,
        }
        self.trace_store.record(trace)
        return state
