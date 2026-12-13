# Nexova Agent Memory

## Architecture

The Nexova support agent uses a separate SQLite store for approved operational memory. It is stored in the knowledge-agent database selected by `KNOWLEDGE_AGENT_DB_PATH` and is isolated from company Qdrant collections. Direct RAG remains read-only; agent memory tables never feed RAG ingestion.

The implementation uses structured records rather than vector embeddings or a knowledge graph:

- category: escalation procedure, recurring client preference, or helpdesk incident pattern
- support or client scope
- normalized memory key and bounded content
- approval actor, timestamps, expiry, and proposal reference
- append-only proposal and decision audit events

SQLite fits this milestone because the expected memory set is small, fields and scope are more important than cosine similarity, and existing checkpoints/traces already share SQLite. A vector store would add unnecessary retrieval noise and would not enforce explicit authorization. A knowledge graph would add relationship infrastructure not required by the approved fact types. Fine-tuning would be slow, non-auditable, and unable to selectively forget entries.

## Identity and authorization

`POST /agent/query` requires a verified bearer session. The session is validated through the existing Auth API. `conversation_id` identifies the stable conversation supplied by the caller; `actor_id` comes only from the authenticated principal.

Shared memory is readable by authenticated support users. Active writes require the verified user ID to appear in `KNOWLEDGE_AGENT_SUPERVISOR_USER_IDS`. An unset allowlist or mismatched user fails closed.

Run trace endpoints require authentication. A non-supervisor can retrieve only runs owned by the verified actor; a configured supervisor can inspect all runs.

## Proposal lifecycle

The model has one structured completion for the agent answer, optional proposal, and optional pending-proposal decision. It does not make a second model call for self-evaluation.

A proposal remains pending for 24 hours and only one proposal is pending per actor. The next message is classified against that exact proposal as `approve`, `reject`, `edit`, or `ambiguous`. Confidence below `0.80` is not approval. Silence, topic changes, low confidence, and invalid intent discard the proposal.

An edit updates the pending proposal and requires another explicit approval. Rejection leaves active memory unchanged. An approved supervisor decision atomically creates or supersedes an active entry and writes the outcome to append-only audit history.

## Memory policy

Memorable facts include corrected reusable escalation procedures, recurring preferences of client companies, and repeatable incident routing patterns.

Never store candidate resumes, ratings, interview notes, active headhunting negotiation salary information, or one-off corrections tied to a single ticket.

The storage interface screens eligibility before creating a proposal. Restricted content is removed or redacted before LangGraph checkpoint or trace persistence.

## Poisoning controls

The implementation combines:

- Auth API session verification and actor identity derived from it
- supervisor allowlist authorization for shared writes
- proposal eligibility and scope validation
- explicit approval against the exact pending proposal
- ambiguity/default-discard behavior
- deduplication and superseding of existing keys
- append-only decision history

These controls prevent unauthorized or unconfirmed writes and preserve provenance. They do not prove that an authorized operational claim is objectively true.

## Consolidation and cleanup

Active memory is bounded to 200 entries and 1,000 characters per entry. An entry expires 180 days after it was created or last retrieved. Retrieval refreshes `last_used_at` and expiry. The oldest entry is evicted if the cap is reached; the same normalized key and scope replaces or deduplicates an existing entry, with the old entry retained as superseded where applicable.

Proposal, edit, rejection, expiry, superseding, eviction, and approval events remain in append-only audit storage. Active-memory cleanup does not remove audit history.

## Evidence cycles

### Approved update

1. A synthetic support supervisor submits: `Payroll tickets for retail clients now resolve within 24 hours.`
2. The agent returns a structured memory proposal asking for confirmation.
3. The supervisor sends a clear approval to the same pending proposal.
4. The SQLite store writes an active entry and an approved audit event.
5. A later synthetic interaction retrieves the approved entry and passes it explicitly to answer generation.

This cycle is covered by `tests/pipelines/test_agent_memory.py` and uses isolated temporary SQLite databases.

### Rejected update

1. A synthetic support supervisor receives a proposal for a finance-client communication preference.
2. The supervisor sends a clear rejection.
3. The proposal is closed as rejected; no active entry is created or changed.
4. A later interaction finds no approved finance preference in memory.

The rejection outcome remains in audit history. This cycle is covered by `tests/pipelines/test_agent_memory.py`.

## Non-memorable examples

The agent should not generate proposals for:

- checking the current number of open tickets
- closing remarks such as `Perfect, thanks`
- a one-line summary of a single ticket
- candidate personal data or resume/rating details
- active headhunting salary negotiations

Memorable examples include:

- a payroll-ticket SLA correction
- a recurring finance-client email-confirmation preference
- a premium-client urgent-routing pattern
