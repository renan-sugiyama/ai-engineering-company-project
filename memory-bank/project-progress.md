# DEV-55 async reporting queue

- Added Redis-backed Celery producer/worker for Reporting API manual runs, plus authenticated `GET /tasks/{task_id}` status lookup and terminal retry failure persistence in `reporting.celery_task_dlq`.
- Local Compose profiles `reporting` and `celery` now include Redis, Celery worker, Flower, Prefect server, deployment bootstrap, and a process worker. Deployment: `support_performance_flow/local` in `local-process-pool`; UI is localhost-only at `http://localhost:4200`. Start with `docker compose --profile reporting up -d --build` (or the corresponding Make profile commands). The Prefect worker uses `infra/docker/start-database-api.sh` so flow subprocesses inherit DB URLs; Celery worker must receive both `PREFECT_API_URL` and `PREFECT_SUPPORT_PERFORMANCE_DEPLOYMENT`.
- Validation: `docker compose --profile reporting config --quiet` passed; Prefect UI and Reporting docs returned HTTP 200. Focused API tests previously passed: `PYTHONPATH=. uv run pytest services/reporting/tests/test_reporting_api.py -q` (13 passed). Authenticated live enqueue returned HTTP 202 in 70.9 ms; Celery task `8282f029-4fa8-49bc-b8b3-6edda1e64b6f` returned success and Prefect run `6daf98cd-a611-435f-a2a4-c7b11d89a370` was independently inspected as `Completed`. Prefect worker logs showed extraction, transformation, publication, and evaluation snapshot subflows completed. The earlier unavailable-deployment test verified retries after 2/4/8 seconds and DLQ attempt 4 with error and timestamp; `max_retries=3` means four total executions, so ticket wording must be reconciled.
- Still unverified: API-only shutdown while work is queued, Flower task detail visibility (UI reachable only), unknown task/invalid-period/auth edge cases, and an intentionally failing run with Prefect configured. Celery emits a root-user warning. See `.plan/dev-55-async-task-queue.md` for remaining acceptance items and runtime evidence. No credentials were printed or committed.

# Current State of the Project

## Repository status

The repository is a monorepo for Nexova Solutions with multiple implemented service slices. The active branch is `feature/agent-guardrails`. The LangGraph support-agent implementation is present. The worktree also has the untracked root file `langgraph-external-tools.md`; preserve it as user work.

Recent merged work has added multi-service Compose orchestration and the knowledge/RAG slice in addition to incident management.

## Current file structure

- `services/incident-api/`: FastAPI service, application package, routers, schemas, SQLite database, migrations, and API contract tests.
  - `app/main.py`: FastAPI application entry point.
  - `app/constants.py`: controlled catalogs, lifecycle transitions, and SLA constants.
  - `app/db.py`: SQLite connection, initialization, migrations, row mapping, and audit persistence helpers.
  - `app/dependencies.py`: backoffice-user authentication dependency.
  - `app/schemas.py`: API request and response models.
  - `app/routers/`: health, catalog, incident, and summary endpoints.
  - `migrations/`: initial schema and catalog-code repair migrations.
  - `tests/test_contracts.py`: API contract coverage.
- `uis/backoffice/incident-manager/`: existing Vite React application for queue, creation, detail, editing, lifecycle actions, audit history, filters, and severity summary.
  - `src/api/`: API client and TanStack Query setup.
  - `src/components/`: shell, forms, table, filters, dialogs, pills, and summary cards.
  - `src/pages/`: queue, form, and detail views.
  - `src/hooks/`: catalog, incident, mutation, and summary queries.
  - `src/store/`: Zustand UI state.
- `uis/website/`: Next.js 16 public company website using the App Router, React 19, and TypeScript. The homepage is statically rendered.
- `uis/backoffice/dashboard/`: Next.js 16 static operations dashboard using the App Router, React 19, and TypeScript; it is separate from the API-connected incident manager.
- `uis/backoffice/inventory-manager/`: existing standalone Vite React application for inventory item management.
- `packages/shared/`: TypeScript incident and catalog contracts with a typecheck test.
- `services/knowledge-api/`: FastAPI RAG and LangGraph agent API.
  - `main.py`: existing `POST /knowledge/query`, agent `POST /agent/query`, and trace inspection routes.
  - `app/agent.py`: minimal graph state, receive/retrieve/generate/no-context/error nodes, conditional routing, and graph compilation.
  - `app/runtime.py`: SQLite run/event trace store and graph streaming/checkpoint runner.
- `infra/docker/knowledge-requirements.txt`: Docker image dependencies, including LangGraph and its SQLite checkpointer.
- `uis/backoffice/knowledge-assistant/`: Next.js 16 knowledge assistant UI.
- `data/pipelines/rag.py` and `data/process/rag.py`: RAG retrieval, generation, embedding, and Qdrant setup.
- `docs/`: approved catalog documentation, company knowledge, and layer guidance.
- `memory-bank/`: product context, implementation decisions, technology notes, visual design, and project state.
- `agents/`, `skills/`, `mcps/`, `workflows/`, `data/`, `infra/`, and `shared/`: broader AI engineering scaffolding and future extension areas.

## Frontend framework standard

New standalone React frontend applications must use Next.js App Router and
TypeScript. The incident manager and inventory manager are existing Vite
applications and remain exceptions.

## Implemented behavior

- FastAPI CRUD and listing endpoints for incidents.
- Controlled channels, types, severities, statuses, and responsible areas.
- Pagination, search, sorting, and incident-list filters.
- Validated lifecycle transitions and responsible-area assignment.
- Append-only audit events for status and responsible-area changes.
- Open-incident summary grouped by severity.
- SLA and backlog summary metrics, including overdue open incidents, resolution-time average, and resolved-within-SLA percentage.
- SQLite persistence with schema and catalog migrations.
- Header-based local backoffice authentication using `X-Backoffice-User`.
- React back office with protected API calls, cache invalidation, responsive operational layout, and local UI state.
- Compiled LangGraph support agent that reuses the established RAG retrieval/generation functions.
- SQLite-backed graph checkpoints and queryable per-run traces, with inspection routes for one or recent runs.
- Ten deterministic support-agent evals covering routing, retrieved-context handoff, policy grounding, API safety, and checkpoint persistence.
- The existing LangGraph agent applies deterministic scope, jailbreak, credential, account-isolation, and output guardrails; blocked/redirected events are logged and counted in SQLite.
- Authenticated user-to-client scope is resolved from Auth SQLite `client_accounts` and `user_client_accounts` memberships returned in the verified login/session response. `/agent/query` selects a user's sole membership or validates a requested tenant against all memberships; client-scoped RAG memory and MCP results fail closed without a match.
- `GET /agent/guardrails/summary` exposes aggregate counts only to configured support supervisors. The legacy direct sales-RAG route is also supervisor-restricted.
- The Next.js knowledge assistant UI still calls `POST /knowledge/query` and has no supervisor-session integration; it is currently blocked until that internal authentication flow is wired.

## Local validation and run commands

- API: from `services/incident-api`, create a virtual environment, install `requirements.txt`, then run `uvicorn app.main:app --reload`.
- API tests: `PYTHONPATH=. pytest` from `services/incident-api`, or `.venv/bin/pytest services/incident-api/tests/test_contracts.py -q` from the repository root.
- Incident manager: from `uis/backoffice/incident-manager`, run `npm install`, `npm run typecheck`, `npm run build`, and `npm run dev`.
- Inventory manager: from `uis/backoffice/inventory-manager`, run `npm install` and `npm run dev`.
- Public website: from `uis/website`, run `npm install`, `npm run dev`, `npm run typecheck`, `npm run build`, and `npm run start`.
- Operations dashboard: from `uis/backoffice/dashboard`, run `npm install`, `npm run dev`, `npm run typecheck`, `npm run build`, and `npm run start` (port `4173`).
- The incident-manager UI expects the API at its local Vite development server and sends `X-Backoffice-User: local-user` by default.
- Knowledge/RAG/agent tests: `PYTHONPATH=. uv run pytest tests/pipelines/test_auth_memberships.py tests/pipelines/test_agent_guardrails.py tests/pipelines/test_support_agent_evals.py tests/pipelines/test_agent_memory.py tests/pipelines/test_rag.py -q` from the repository root.
- Rebuild the knowledge API image after changing its dependencies with `docker compose --profile knowledge up -d --build knowledge-api`.

## Remaining gaps

- The full `tests/pipelines` suite cannot collect until the existing `test_pipeline.py` Prefect dependency is installed/declared; all other pipeline tests pass when that module is excluded.
- The `docs/company-knowledge-base/` corpus currently has no support-domain chunks with explicit global/client scope metadata. External support answers therefore fail closed until approved support documents are ingested and tagged.
- The Auth API provisions tenant memberships through SQL or the idempotent `scripts/seed_auth_client_membership.py` test seeder; there is not yet a user-management endpoint/UI.
- The internal sales knowledge UI needs an authenticated supervisor session to use the protected `/knowledge/query` endpoint.
- The default agent SQLite path is inside the knowledge API container and is not mounted as a Compose volume; container recreation can discard checkpoints and traces. Configure `KNOWLEDGE_AGENT_DB_PATH` to a mounted persistent path for durable container storage.
- Live retrieval did not return the objection-handling chunk for discount approval in a traced pricing question; the agent withheld the approval authority rather than hallucinating it. Improve and revalidate live retrieval.
- The knowledge-assistant UI still calls `POST /knowledge/query`; migrating it to `POST /agent/query` remains a separate product decision.
- Docker Compose exists, but complete production deployment and environment hardening remain outstanding.
- No production identity provider; local authentication depends on a seeded SQLite user.
- Phase 5 pilot validation is still pending with the Customer Support (outsourced service) team; local metrics use the approved Critical-only 24-hour elapsed-time SLA.
- Public MCP Playground forwarding remains to be performed in an external Codespaces or public-tunnel environment.
- Workflow automation remains future work. RAG retrieval, the knowledge UI, a separately invokable LangGraph agent, and the OAuth-protected MCP incident/inventory integration are implemented.
- Test coverage includes incident API contracts, shared TypeScript types, RAG tests, and support-agent route/trace/checkpoint evals. Broader service persistence and UI end-to-end coverage remain outstanding.

## Overall assessment

The project has moved beyond initial scaffolding. Incident management, inventory, reporting, auth, dashboard, public website, Docker orchestration, RAG retrieval/generation, the knowledge assistant, and a checkpointed/traced LangGraph support agent are present. The agent route is separate from the UI's current direct-RAG route. Next priorities include durable container storage, live retrieval validation for policy questions, resolving the missing Prefect test dependency, production hardening, broader testing, and additional AI capabilities.

## Latest validation baseline

### Nightly telemetry export orchestration (2026-12-21)

- Added an independent nightly telemetry export runner in `scripts/nightly_export.py` and a local shell wrapper in `scripts/run-nightly-export-local.sh`. The runner exports one UTC date slice to `data/raw/telemetry_YYYY-MM-DD.csv`, then invokes the existing pipeline CLI with `--trigger-source schedule`.
- Added `public.job_runs` schema and provisioning via `data/pipelines/job_runs_schema.sql`, plus `services/job_runner.py` for pending/processing/completed/failed state, per-job/date idempotency, and a processing lock. The ETL continues to record its own activity in `reporting.pipeline_runs`.
- Added focused tests in `tests/pipelines/test_nightly_export.py` and `tests/pipelines/test_job_runner.py`; the focused validation run passed 50 tests. Python compilation, shell syntax checks, and `git diff --check` passed. Prefect emitted a shutdown logging traceback after pytest reported success; this was third-party cleanup noise, not a test failure.
- Local Docker PostgreSQL was healthy and initialized with both orchestration and ETL audit tables. A manual run for `2026-12-19` completed with exit code 0; `job_runs` records `completed` with no error, and its CSV contains one event plus the header. The local source table had 20 events overall, newest at `2026-12-19 23:55:00+00`; there were no events on `2026-12-21`, so that date's CSV correctly contained only its header.
- The `data/pipelines/local_database_urls.sh` helper was updated to resolve its source path when sourced from zsh as well as Bash. Local URLs are derived from the root `.env.local` through Docker Compose and must never be printed or committed. `.env.local` exists locally and is not part of this change.
- The host cron template is in `infra/cron/nexova-nightly-export` with operating notes in `infra/cron/README.md`. It targets 02:00 UTC but is **not installed** in the user's crontab. Before installing it, fix the template invocation to use `bash` (the untracked local wrapper is not executable in the current checkout), and confirm the user's desired recurring schedule and Mac availability.
- One-time macOS `at` scheduling was unreliable: `atrun` was initially disabled; after the user enabled it, a queued direct script invocation failed due to file execute permissions and a Bash invocation from the scheduler failed with `Operation not permitted`. The stale jobs were removed. The user subsequently ran the wrapper manually from the interactive terminal successfully. Do not use `at` again without addressing macOS privacy/launch context; prefer a user LaunchAgent or host cron for recurring local execution.
- Workspace work remains uncommitted. Existing unrelated user changes must be preserved. Generated CSVs under `data/raw/`, evaluation artifacts under `data/eval/`, and `var/log/` are local outputs; review before staging or cleanup. No production environment exists, and production credentials/deployment are outside current scope.
- Remaining handoff: decide whether recurring local scheduling is desired; if yes, correct/install the host trigger and verify it safely. Otherwise, implementation and local manual validation are complete. Review the final worktree and artifacts before any commit.

- `PYTHONPATH=. uv run pytest tests/pipelines/test_support_agent_evals.py tests/pipelines/test_rag.py -q`: 15 passed.
- `PYTHONPATH=. uv run pytest tests/pipelines --ignore=tests/pipelines/test_pipeline.py -q`: 37 passed; full pipeline collection is blocked by missing `prefect` in `tests/pipelines/test_pipeline.py`.
- `uv run python -m compileall -q services/knowledge-api data/pipelines tests/pipelines`, `uv lock --check`, and `git diff --check`: passed.
- Docker knowledge API rebuilt with LangGraph and MCP adapter dependencies. `/health`, `/knowledge/query`, `/agent/query`, and trace retrieval returned HTTP 200; live pricing/discount retrieval omitted the approval chunk, and the agent withheld that fact.
- MCP server tests: 7 passed. Incident API contracts: 3 passed. LangGraph support-agent evals: 26 passed.
- Local Keycloak realm `nexova` issued issuer/audience/scoped JWTs. MCP `/health`, Protected Resource Metadata, unauthenticated `401`, authenticated initialization, tool discovery, inventory read, inventory write rejection, and incident create/query/status flows passed.
- Live `/agent/query` for incident `a4de668b-b74e-4add-ac42-b864530a9ee4` returned `status: in_progress` through the MCP incident-query tool; the knowledge graph no longer calls the incident API directly.
- Added Nexova support-agent memory as a separate SQLite capability with proposal, approval/rejection, edit, audit, expiry, deduplication, and 200-entry consolidation behavior.
- Memory writes require verified Auth API identity and a configured support-supervisor allowlist; trace reads are authenticated and scoped to the owning actor or supervisor.
- Restricted candidate personal data and active headhunting negotiation information are screened/redacted before memory, checkpoint, or trace persistence.
- Added `docs/agent-memory.md` with architecture, policy, poisoning controls, cleanup, and approved/rejected evidence cycles.
- Focused memory lifecycle and evidence validation: 16 memory tests passed; combined agent/memory regression validation: 40 tests passed.
- Fixed memory-only future questions so approved entries reach structured answer generation when no RAG context exists. Live Docker verification returned the approved retail payroll-ticket SLA of 24 hours in a later authenticated conversation.
- Milestone 8 and Auth membership validation: 117 pipeline tests passed with `tests/pipelines/test_pipeline.py` excluded (the known missing-Prefect dependency); Python compile, full-profile Compose config, and `git diff --check` passed. Live Auth/Knowledge checks verified the local user's tenant membership, own-tenant incident lookup, and 403 rejection for a different tenant.
