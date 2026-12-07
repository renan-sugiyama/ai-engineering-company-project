# Current State of the Project

## Repository status

The repository is a monorepo for Nexova Solutions with multiple implemented service slices. The active branch is `feature/langgraph-agent-base`; it contains a migration plan and has no LangGraph implementation changes yet. The worktree has one unrelated untracked file: `langgraph-agent-base.md`.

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
- `services/knowledge-api/`: FastAPI RAG endpoint for grounded company knowledge.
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

## Local validation and run commands

- API: from `services/incident-api`, create a virtual environment, install `requirements.txt`, then run `uvicorn app.main:app --reload`.
- API tests: `PYTHONPATH=. pytest` from `services/incident-api`, or `.venv/bin/pytest services/incident-api/tests/test_contracts.py -q` from the repository root.
- Incident manager: from `uis/backoffice/incident-manager`, run `npm install`, `npm run typecheck`, `npm run build`, and `npm run dev`.
- Inventory manager: from `uis/backoffice/inventory-manager`, run `npm install` and `npm run dev`.
- Public website: from `uis/website`, run `npm install`, `npm run dev`, `npm run typecheck`, `npm run build`, and `npm run start`.
- Operations dashboard: from `uis/backoffice/dashboard`, run `npm install`, `npm run dev`, `npm run typecheck`, `npm run build`, and `npm run start` (port `4173`).
- The incident-manager UI expects the API at its local Vite development server and sends `X-Backoffice-User: local-user` by default.

## Remaining gaps

- LangGraph dependency, graph module, compiled nodes, routing, and `POST /agent/query` are not implemented.
- Agent checkpointing and persistent/queryable run traces are not implemented.
- Support-agent trace eval tests are not implemented.
- Docker Compose exists, but complete production deployment and environment hardening remain outstanding.
- No production identity provider; local authentication depends on a seeded SQLite user.
- Phase 5 pilot validation is still pending with the Customer Support (outsourced service) team; local metrics use the approved Critical-only 24-hour elapsed-time SLA.
- MCP servers and workflow automation remain largely future work. RAG retrieval and the knowledge UI are implemented, with LangGraph migration as the next AI milestone.
- Test coverage includes incident API contracts, shared TypeScript types, and RAG pipeline unit tests. Comprehensive API persistence, UI workflow, agent routing, trace, and live-generation tests remain to be added.

## Overall assessment

The project has moved beyond initial scaffolding. Incident management, inventory, reporting, auth, dashboard, public website, Docker orchestration, RAG retrieval/generation, and a knowledge assistant are present. The next high-priority milestone is migrating the existing RAG flow to an explicit, checkpointed, traced LangGraph agent and verifying it through focused evals. Production hardening, broader tests, deployment, and additional AI capabilities remain outstanding.

## Latest validation baseline

- `PYTHONPATH=. uv run pytest tests/pipelines/test_rag.py -q`: 5 RAG tests pass.
- `uv run pytest tests/pipelines/test_rag.py -q` without an explicit `PYTHONPATH`: fails collection because `pytest.ini` currently sets `pythonpath = services/incident-api`, so it does not expose the root `data` package in that invocation.
