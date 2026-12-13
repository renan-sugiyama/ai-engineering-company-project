from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

MEMORY_LIMIT = 200
MEMORY_MAX_LENGTH = 1000
MEMORY_TTL = timedelta(days=180)
PROPOSAL_TTL = timedelta(hours=24)
DECISION_CONFIDENCE = 0.8
MAX_RETRIEVED_MEMORIES = 5

MemoryCategory = Literal[
    "escalation_procedure", "client_preference", "incident_pattern"
]
MemoryIntent = Literal["approve", "reject", "edit", "ambiguous"]

_ALLOWED_CATEGORIES = {
    "escalation_procedure",
    "client_preference",
    "incident_pattern",
}
_RESTRICTED_MEMORY = re.compile(
    r"\b(candidate|applicant|resume|résumé|cv|interview notes?|interview ratings?|"
    r"candidate ratings?|active salary negotiations?|salary negotiation)\b",
    re.IGNORECASE,
)
_WORD = re.compile(r"[a-z0-9]{3,}", re.IGNORECASE)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _timestamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _message_hash(value: str | None) -> str | None:
    if not value:
        return None
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _normalize_key(value: str) -> str:
    return " ".join(_WORD.findall(value.lower()))[:240]


def _tokens(value: str) -> set[str]:
    return set(_WORD.findall(value.lower()))


def contains_restricted_content(value: str) -> bool:
    return bool(_RESTRICTED_MEMORY.search(value))


def validate_proposal(proposal: dict[str, Any]) -> tuple[bool, str]:
    content = proposal.get("content")
    reason = proposal.get("reason")
    category = proposal.get("category")
    scope = proposal.get("scope")
    reusable = proposal.get("reusable")
    if not isinstance(content, str) or not content.strip():
        return False, "missing_content"
    if len(content.strip()) > MEMORY_MAX_LENGTH:
        return False, "content_too_long"
    if not isinstance(reason, str) or not reason.strip():
        return False, "missing_reason"
    if category not in _ALLOWED_CATEGORIES:
        return False, "unsupported_category"
    if scope not in {"support", "client"}:
        return False, "unsupported_scope"
    client_name = proposal.get("client_name")
    if scope == "client" and (not isinstance(client_name, str) or not client_name.strip()):
        return False, "missing_client_scope"
    if scope == "support" and client_name:
        return False, "unexpected_client_scope"
    if reusable is not True:
        return False, "not_reusable"
    if _RESTRICTED_MEMORY.search(f"{content} {reason}"):
        return False, "restricted_content"
    key = proposal.get("key")
    if not isinstance(key, str) or not key.strip():
        return False, "missing_key"
    return True, "eligible"


class AgentMemoryStore:
    """SQLite-backed approved operational memory and append-only decisions."""

    def __init__(self, database_path: str | Path):
        self.database_path = str(database_path)
        if self.database_path != ":memory:":
            Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS agent_memory_proposals (
                    proposal_id TEXT PRIMARY KEY,
                    actor_id TEXT NOT NULL,
                    conversation_id TEXT NOT NULL,
                    originating_run_id TEXT NOT NULL,
                    category TEXT,
                    scope TEXT,
                    client_name TEXT,
                    memory_key TEXT,
                    content TEXT,
                    reason TEXT,
                    status TEXT NOT NULL,
                    proposed_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    decided_at TEXT,
                    decision_actor_id TEXT,
                    decision TEXT
                );
                CREATE UNIQUE INDEX IF NOT EXISTS one_pending_memory_proposal_per_actor
                    ON agent_memory_proposals(actor_id) WHERE status = 'pending';
                CREATE TABLE IF NOT EXISTS agent_memory_entries (
                    entry_id TEXT PRIMARY KEY,
                    proposal_id TEXT NOT NULL,
                    category TEXT NOT NULL,
                    scope TEXT NOT NULL,
                    client_name TEXT,
                    memory_key TEXT NOT NULL,
                    content TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_used_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    approved_by TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS active_agent_memory_expiry
                    ON agent_memory_entries(status, expires_at);
                CREATE TABLE IF NOT EXISTS agent_memory_audit_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    proposal_id TEXT,
                    actor_id TEXT,
                    event_type TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    content TEXT,
                    originating_run_id TEXT,
                    source_hash TEXT,
                    decision_hash TEXT,
                    occurred_at TEXT NOT NULL,
                    details_json TEXT NOT NULL DEFAULT '{}'
                );
                """
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def get_pending(self, actor_id: str, *, now: datetime | None = None) -> dict[str, Any] | None:
        current_time = now or _utcnow()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM agent_memory_proposals WHERE actor_id = ? AND status = 'pending'",
                (actor_id,),
            ).fetchone()
            if row is None:
                return None
            if datetime.fromisoformat(row["expires_at"]) <= current_time:
                self._close_proposal(
                    connection,
                    row,
                    status="discarded",
                    decision="expired",
                    decision_actor_id=actor_id,
                    decision_hash=None,
                    now=current_time,
                )
                return None
            return dict(row)

    def create_proposal(
        self,
        *,
        actor_id: str,
        conversation_id: str,
        run_id: str,
        question: str,
        proposal: dict[str, Any],
        authorized: bool,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        current_time = now or _utcnow()
        allowed, reason = validate_proposal(proposal)
        if not authorized:
            allowed, reason = False, "unauthorized_proposer"
        source_hash = _message_hash(question)
        proposal_id = uuid.uuid4().hex
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            pending = connection.execute(
                "SELECT proposal_id FROM agent_memory_proposals WHERE actor_id = ? AND status = 'pending'",
                (actor_id,),
            ).fetchone()
            if pending is not None:
                return {"status": "pending_exists", "proposal_id": pending["proposal_id"]}
            if not allowed:
                self._audit(
                    connection,
                    proposal_id=None,
                    actor_id=actor_id,
                    event_type="proposal_screened",
                    outcome=reason,
                    content=None,
                    run_id=run_id,
                    source_hash=source_hash,
                    decision_hash=None,
                    now=current_time,
                )
                return {"status": "discarded", "reason": reason}
            content = proposal["content"].strip()
            memory_key = _normalize_key(proposal["key"])
            connection.execute(
                """INSERT INTO agent_memory_proposals
                   (proposal_id, actor_id, conversation_id, originating_run_id,
                    category, scope, client_name, memory_key, content, reason,
                    status, proposed_at, expires_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)""",
                (
                    proposal_id,
                    actor_id,
                    conversation_id,
                    run_id,
                    proposal["category"],
                    proposal["scope"],
                    proposal.get("client_name"),
                    memory_key,
                    content,
                    proposal["reason"].strip(),
                    _timestamp(current_time),
                    _timestamp(current_time + PROPOSAL_TTL),
                ),
            )
            self._audit(
                connection,
                proposal_id=proposal_id,
                actor_id=actor_id,
                event_type="proposal_created",
                outcome="pending",
                content=content,
                run_id=run_id,
                source_hash=source_hash,
                decision_hash=None,
                now=current_time,
                details={"category": proposal["category"], "scope": proposal["scope"]},
            )
        return {"status": "pending", "proposal_id": proposal_id}

    def resolve_proposal(
        self,
        *,
        actor_id: str,
        intent: MemoryIntent,
        confidence: float,
        decision_message: str,
        run_id: str,
        authorized: bool,
        edited_proposal: dict[str, Any] | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        current_time = now or _utcnow()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM agent_memory_proposals WHERE actor_id = ? AND status = 'pending'",
                (actor_id,),
            ).fetchone()
            if row is None:
                return {"status": "no_pending"}
            if datetime.fromisoformat(row["expires_at"]) <= current_time:
                self._close_proposal(
                    connection,
                    row,
                    status="discarded",
                    decision="expired",
                    decision_actor_id=actor_id,
                    decision_hash=_message_hash(decision_message),
                    now=current_time,
                )
                return {"status": "discarded", "reason": "expired"}
            if confidence < DECISION_CONFIDENCE or intent == "ambiguous":
                self._close_proposal(
                    connection,
                    row,
                    status="discarded",
                    decision="ambiguous",
                    decision_actor_id=actor_id,
                    decision_hash=_message_hash(decision_message),
                    now=current_time,
                )
                return {"status": "discarded", "reason": "ambiguous"}
            if intent == "edit":
                if edited_proposal is None:
                    return {"status": "needs_confirmation", "proposal": dict(row)}
                allowed, reason = validate_proposal(edited_proposal)
                if not allowed:
                    self._close_proposal(
                        connection,
                        row,
                        status="discarded",
                        decision=f"ineligible_edit:{reason}",
                        decision_actor_id=actor_id,
                        decision_hash=_message_hash(decision_message),
                        now=current_time,
                    )
                    return {"status": "discarded", "reason": reason}
                connection.execute(
                    """UPDATE agent_memory_proposals
                       SET category = ?, scope = ?, client_name = ?, memory_key = ?,
                           content = ?, reason = ?, expires_at = ?
                       WHERE proposal_id = ? AND status = 'pending'""",
                    (
                        edited_proposal["category"],
                        edited_proposal["scope"],
                        edited_proposal.get("client_name"),
                        _normalize_key(edited_proposal["key"]),
                        edited_proposal["content"].strip(),
                        edited_proposal["reason"].strip(),
                        _timestamp(current_time + PROPOSAL_TTL),
                        row["proposal_id"],
                    ),
                )
                self._audit(
                    connection,
                    proposal_id=row["proposal_id"],
                    actor_id=actor_id,
                    event_type="proposal_edited",
                    outcome="awaiting_confirmation",
                    content=edited_proposal["content"].strip(),
                    run_id=run_id,
                    source_hash=row["proposal_id"],
                    decision_hash=_message_hash(decision_message),
                    now=current_time,
                )
                return {"status": "edited", "proposal": dict(row) | {"content": edited_proposal["content"].strip()}}
            if intent == "reject":
                self._close_proposal(
                    connection,
                    row,
                    status="rejected",
                    decision="rejected",
                    decision_actor_id=actor_id,
                    decision_hash=_message_hash(decision_message),
                    now=current_time,
                )
                return {"status": "rejected"}
            if intent == "approve":
                if not authorized:
                    self._close_proposal(
                        connection,
                        row,
                        status="discarded",
                        decision="unauthorized_approval",
                        decision_actor_id=actor_id,
                        decision_hash=_message_hash(decision_message),
                        now=current_time,
                    )
                    return {"status": "discarded", "reason": "unauthorized_approval"}
                return self._approve(connection, row, actor_id, decision_message, run_id, current_time)
            return {"status": "discarded", "reason": "unknown_intent"}

    def _approve(
        self,
        connection: sqlite3.Connection,
        proposal: sqlite3.Row,
        actor_id: str,
        decision_message: str,
        run_id: str,
        now: datetime,
    ) -> dict[str, Any]:
        timestamp = _timestamp(now)
        memory_key = proposal["memory_key"]
        active_match = connection.execute(
            """SELECT * FROM agent_memory_entries
               WHERE status = 'active' AND category = ? AND scope = ?
                 AND COALESCE(client_name, '') = COALESCE(?, '') AND memory_key = ?""",
            (proposal["category"], proposal["scope"], proposal["client_name"], memory_key),
        ).fetchone()
        if active_match is not None and active_match["content"] == proposal["content"]:
            connection.execute(
                """UPDATE agent_memory_entries SET last_used_at = ?, expires_at = ?
                   WHERE entry_id = ?""",
                (timestamp, _timestamp(now + MEMORY_TTL), active_match["entry_id"]),
            )
        else:
            if active_match is not None:
                connection.execute(
                    "UPDATE agent_memory_entries SET status = 'superseded', updated_at = ? WHERE entry_id = ?",
                    (timestamp, active_match["entry_id"]),
                )
                self._audit(
                    connection,
                    proposal_id=active_match["proposal_id"],
                    actor_id=actor_id,
                    event_type="memory_superseded",
                    outcome="superseded",
                    content=active_match["content"],
                    run_id=run_id,
                    source_hash=None,
                    decision_hash=None,
                    now=now,
                )
            count = connection.execute(
                "SELECT COUNT(*) AS count FROM agent_memory_entries WHERE status = 'active'"
            ).fetchone()["count"]
            if count >= MEMORY_LIMIT:
                oldest = connection.execute(
                    """SELECT * FROM agent_memory_entries WHERE status = 'active'
                       ORDER BY last_used_at ASC, created_at ASC LIMIT 1"""
                ).fetchone()
                if oldest is not None:
                    connection.execute(
                        "UPDATE agent_memory_entries SET status = 'evicted', updated_at = ? WHERE entry_id = ?",
                        (timestamp, oldest["entry_id"]),
                    )
                    self._audit(
                        connection,
                        proposal_id=oldest["proposal_id"],
                        actor_id=actor_id,
                        event_type="memory_evicted",
                        outcome="capacity_limit",
                        content=oldest["content"],
                        run_id=run_id,
                        source_hash=None,
                        decision_hash=None,
                        now=now,
                    )
            connection.execute(
                """INSERT INTO agent_memory_entries
                   (entry_id, proposal_id, category, scope, client_name, memory_key,
                    content, status, created_at, updated_at, last_used_at, expires_at, approved_by)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?)""",
                (
                    uuid.uuid4().hex,
                    proposal["proposal_id"],
                    proposal["category"],
                    proposal["scope"],
                    proposal["client_name"],
                    memory_key,
                    proposal["content"],
                    timestamp,
                    timestamp,
                    timestamp,
                    _timestamp(now + MEMORY_TTL),
                    actor_id,
                ),
            )
        self._close_proposal(
            connection,
            proposal,
            status="approved",
            decision="approved",
            decision_actor_id=actor_id,
            decision_hash=_message_hash(decision_message),
            now=now,
            run_id=run_id,
        )
        return {"status": "approved"}

    def _close_proposal(
        self,
        connection: sqlite3.Connection,
        proposal: sqlite3.Row,
        *,
        status: str,
        decision: str,
        decision_actor_id: str,
        decision_hash: str | None,
        now: datetime,
        run_id: str | None = None,
    ) -> None:
        connection.execute(
            """UPDATE agent_memory_proposals
               SET status = ?, decided_at = ?, decision_actor_id = ?, decision = ?
               WHERE proposal_id = ? AND status = 'pending'""",
            (status, _timestamp(now), decision_actor_id, decision, proposal["proposal_id"]),
        )
        self._audit(
            connection,
            proposal_id=proposal["proposal_id"],
            actor_id=decision_actor_id,
            event_type="proposal_decision",
            outcome=decision,
            content=proposal["content"],
            run_id=run_id or proposal["originating_run_id"],
            source_hash=proposal["proposal_id"],
            decision_hash=decision_hash,
            now=now,
        )

    def _audit(
        self,
        connection: sqlite3.Connection,
        *,
        proposal_id: str | None,
        actor_id: str | None,
        event_type: str,
        outcome: str,
        content: str | None,
        run_id: str | None,
        source_hash: str | None,
        decision_hash: str | None,
        now: datetime,
        details: dict[str, Any] | None = None,
    ) -> None:
        connection.execute(
            """INSERT INTO agent_memory_audit_events
               (proposal_id, actor_id, event_type, outcome, content,
                originating_run_id, source_hash, decision_hash, occurred_at, details_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                proposal_id,
                actor_id,
                event_type,
                outcome,
                content,
                run_id,
                source_hash,
                decision_hash,
                _timestamp(now),
                json.dumps(details or {}, ensure_ascii=True),
            ),
        )

    def retrieve(
        self,
        query: str,
        *,
        client_account: str | None = None,
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        current_time = now or _utcnow()
        query_tokens = _tokens(query)
        if not query_tokens:
            return []
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT * FROM agent_memory_entries
                   WHERE status = 'active' AND expires_at > ?""",
                (_timestamp(current_time),),
            ).fetchall()
            scored: list[tuple[int, sqlite3.Row]] = []
            for row in rows:
                if row["scope"] == "client":
                    if not client_account or row["client_name"] != client_account:
                        continue
                elif row["scope"] != "support":
                    continue
                overlap = query_tokens.intersection(
                    _tokens(f"{row['memory_key']} {row['content']} {row['client_name'] or ''}")
                )
                if overlap:
                    scored.append((len(overlap), row))
            scored.sort(key=lambda item: (-item[0], item[1]["last_used_at"]))
            selected = scored[:MAX_RETRIEVED_MEMORIES]
            if selected:
                connection.executemany(
                    "UPDATE agent_memory_entries SET last_used_at = ?, expires_at = ? WHERE entry_id = ?",
                    [
                        (
                            _timestamp(current_time),
                            _timestamp(current_time + MEMORY_TTL),
                            row["entry_id"],
                        )
                        for _, row in selected
                    ],
                )
        return [
            {
                "category": row["category"],
                "scope": row["scope"],
                "client_name": row["client_name"],
                "content": row["content"],
                "approved_by": row["approved_by"],
                "updated_at": row["updated_at"],
            }
            for _, row in selected
        ]

    def list_active(self, *, now: datetime | None = None) -> list[dict[str, Any]]:
        current_time = now or _utcnow()
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT * FROM agent_memory_entries
                   WHERE status = 'active' AND expires_at > ? ORDER BY created_at""",
                (_timestamp(current_time),),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_audit_events(self) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM agent_memory_audit_events ORDER BY event_id"
            ).fetchall()
        return [dict(row) for row in rows]

    def record_screened_interaction(self, actor_id: str, run_id: str, question: str) -> None:
        with self._connect() as connection:
            self._audit(
                connection,
                proposal_id=None,
                actor_id=actor_id,
                event_type="interaction_screened",
                outcome="restricted_content",
                content=None,
                run_id=run_id,
                source_hash=_message_hash(question),
                decision_hash=None,
                now=_utcnow(),
            )