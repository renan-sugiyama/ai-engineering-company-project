# Current State of the Project

## Repository status

The repository is a monorepo for Nexova Solutions with multiple implemented service slices. The active branch is `feature/langgraph-external-tools`. The LangGraph support-agent implementation is present. The worktree also has the untracked root file `langgraph-external-tools.md`; preserve it as user work.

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
- The Next.js knowledge assistant UI still calls `POST /knowledge/query`; it does not currently invoke the LangGraph agent.

## Local validation and run commands

- API: from `services/incident-api`, create a virtual environment, install `requirements.txt`, then run `uvicorn app.main:app --reload`.
- API tests: `PYTHONPATH=. pytest` from `services/incident-api`, or `.venv/bin/pytest services/incident-api/tests/test_contracts.py -q` from the repository root.
- Incident manager: from `uis/backoffice/incident-manager`, run `npm install`, `npm run typecheck`, `npm run build`, and `npm run dev`.
- Inventory manager: from `uis/backoffice/inventory-manager`, run `npm install` and `npm run dev`.
- Public website: from `uis/website`, run `npm install`, `npm run dev`, `npm run typecheck`, `npm run build`, and `npm run start`.
- Operations dashboard: from `uis/backoffice/dashboard`, run `npm install`, `npm run dev`, `npm run typecheck`, `npm run build`, and `npm run start` (port `4173`).
- The incident-manager UI expects the API at its local Vite development server and sends `X-Backoffice-User: local-user` by default.
- Knowledge/RAG/agent tests: `PYTHONPATH=. uv run pytest tests/pipelines/test_support_agent_evals.py tests/pipelines/test_rag.py -q` from the repository root.
- Rebuild the knowledge API image after changing its dependencies with `docker compose --profile knowledge up -d --build knowledge-api`.

## Remaining gaps

- The full `tests/pipelines` suite cannot collect until the existing `test_pipeline.py` Prefect dependency is installed/declared; all other pipeline tests pass when that module is excluded.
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
