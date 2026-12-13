# Technology Stack

## Current project structure

The repository is organized as a monorepo with clear separation by responsibility:

- `services/` for backend APIs and workers
- `uis/` for user-facing apps
- `data/` for datasets and pipelines
- `agents/` for AI agents
- `skills/` for reusable AI capabilities
- `mcps/` for MCP servers
- `workflows/` for automation orchestration
- `packages/` for shared reusable modules
- `shared/` for loose shared assets
- `infra/` for deployment and infrastructure
- `docs/` for cross-project documentation

## Existing technologies and conventions reflected in the repo

### Shared code and contracts

The project already includes a shared package:

- `packages/shared/package.json`
- `packages/shared/types/index.ts`

This indicates a TypeScript-first approach for shared models and contracts.

### Frontend: incident back office

The incident-management back office is implemented under
`uis/backoffice/incident-manager` as a
TypeScript React application.

- React and React DOM for the component-based UI.
- TypeScript for the application entrypoint, component props, API responses,
  form payloads, and UI state models.
- Vite for local development and production builds.
- React Router for the incident queue, creation, and detail routes.
- Zustand for local UI state such as filters, pagination, and toast messages.
- TanStack Query for API requests, server-state caching, and invalidation after
  incident mutations.
- Prettier through the VS Code workspace formatter for TypeScript, TSX, and CSS
  files on save.

The back office consumes the centralized FastAPI service through its incident,
catalog, summary, assignment, lifecycle, and audit endpoints. Its local
commands are:

```bash
npm install
npm run dev
npm run typecheck
npm run build
```

### Frontend: public website

The public company website lives under `uis/website` and uses Next.js 16 with
the App Router, React 19, and TypeScript. The homepage is statically rendered;
its shared sections and styles live under `src/components`, `src/site`, and
`src/styles.css`. Its local commands are `npm run dev`, `npm run typecheck`,
`npm run build`, and `npm run start` from `uis/website`.

### Frontend: operations dashboard

The static operations overview under `uis/backoffice/dashboard` uses Next.js 16
App Router, React 19, and TypeScript. It is separate from the API-connected
incident manager. Run `npm run dev`, `npm run typecheck`, `npm run build`, or
`npm run start` from that package; its server uses port `4173`.

### Runtime and orchestration model

The repository uses Docker Compose for local multi-service orchestration:

- `docker-compose.yml` includes `compose.services.yml` and loads `.env.local`.
- `compose.services.yml` defines infrastructure and service profiles for knowledge, incident, inventory, telemetry, reporting, dashboard, auth, and website workloads.
- Backend services run from the repository root through `uvicorn` with mounted source volumes for development.
- Frontend services use Node-based development containers with named volumes for dependencies and build caches.

The centralized FastAPI services use separate entrypoints by service. The incident service is under `services/incident-api/app/main.py`; the knowledge service is under `services/knowledge-api/main.py`.

### AI, RAG, and agent model

The implemented knowledge slice uses:

- `data/process/rag.py` for collection setup, embedding, and Qdrant access
- `data/pipelines/rag.py` for `retrieve()`, `generate_answer()`, and `query()`
- `services/knowledge-api/main.py` for `POST /knowledge/query`
- `services/knowledge-api/app/agent.py` and `app/runtime.py` for the compiled LangGraph support agent and run tracing
- Qdrant for vector retrieval
- an OpenAI-compatible generation API configured through `GENERATION_MODEL`, `GENERATION_API_KEY`, and `GENERATION_BASE_URL`
- `uis/backoffice/knowledge-assistant` for a Next.js 16 sales knowledge UI

The knowledge API retains `POST /knowledge/query` and adds `POST /agent/query`, `GET /agent/runs`, and `GET /agent/runs/{run_id}`. The compiled LangGraph graph uses explicit minimal state and conditional routing and calls the existing `retrieve()` and `generate_answer()` functions rather than duplicating RAG logic. The knowledge-assistant UI still posts to `/knowledge/query`; it has not yet been migrated to the agent route.

LangGraph and `langgraph-checkpoint-sqlite` are declared in `pyproject.toml` and `infra/docker/knowledge-requirements.txt`, the dependency file used to build the knowledge API image. LangGraph checkpoints, agent trace/event tables, approved memory entries, pending proposals, and append-only memory decisions share the SQLite database selected by `KNOWLEDGE_AGENT_DB_PATH`. The knowledge Compose profile mounts `/data/agent_runs.db` as the named `knowledge_agent_data` volume and enables the Auth API dependency.

The support-agent memory implementation is an explicit SQLite interface in `services/knowledge-api/app/memory.py`; it does not write to Qdrant or company knowledge collections. `POST /agent/query` requires a verified Auth API bearer session and stable `conversation_id`. Shared memory writes require a verified user ID in `KNOWLEDGE_AGENT_SUPERVISOR_USER_IDS`. Proposals are limited to eligible support procedures, recurring client-company preferences, and repeatable incident patterns. Pending proposals expire after 24 hours, active entries expire 180 days after creation or last retrieval, active memory is capped at 200 entries, and audit history remains append-only. Memory-only future questions route to structured answer generation when retrieved RAG context is empty.

Ten deterministic agent evals cover routing, grounding boundaries, checkpoint inspection and reopen persistence, trace retrieval, and the FastAPI contract. A live Docker check returned HTTP 200 from both query routes, but live agent retrieval did not return the objection-handling chunk needed to answer the discount-approval policy; the agent correctly withheld that unsupported fact.

The project supports reusable agent capabilities in `skills/`, external protocol integrations in `mcps/`, and workflow orchestration in `workflows/`. The company-tools MCP implementation currently exposes incident create/query/status and read-only inventory tools through Streamable HTTP.

### Data and evaluation model

The repository anticipates a data pipeline model:

- raw data
- processing pipelines
- cleaned intermediate outputs
- evaluation datasets

## Current implementation status

The repository now contains multiple working slices and local service profiles:

Implemented capabilities:

- FastAPI incident service under `services/incident-api`
- SQLite persistence and catalog repair migrations
- TypeScript React incident manager under `uis/backoffice/incident-manager`
- Shared TypeScript incident contracts under `packages/shared`
- API contract tests and frontend typecheck/build scripts
- RAG retrieval and generation functions with unit coverage
- Knowledge FastAPI service and Next.js knowledge assistant
- Compiled LangGraph support agent with conditional routing and reuse of the RAG functions
- SQLite agent checkpoints, queryable traces, and deterministic eval coverage
- Docker Compose profiles for knowledge, incident, inventory, mcp, keycloak, identity, telemetry, reporting, dashboard, auth, and website services
- OAuth-protected `mcps/company_tools/` MCP server using FastMCP-compatible Streamable HTTP tooling and MCP Auth
- Local Keycloak realm `nexova` for OIDC issuer, JWKS, authorization-code/PKCE test setup, and development access tokens
- LangGraph support-agent incident lookup migrated to `langchain-mcp-adapters`

Still outside the current implementation:

- wiring the knowledge-assistant UI to `/agent/query` if that is the desired product behavior
- public MCP Playground forwarding and externally recorded Playground evidence
- live Docker validation of approved-memory persistence across knowledge-container recreation
- improving and validating live retrieval of the discount-approval policy chunk
- production identity, deployment hardening, and complete end-to-end test coverage

### Local commands

- API setup and run: `cd services/incident-api`, create/activate a virtual environment, install `requirements.txt`, then run `uvicorn app.main:app --reload`.
- API tests: `PYTHONPATH=. pytest` from `services/incident-api`.
- Incident manager setup and run: `cd uis/backoffice/incident-manager`, `npm install`, then `npm run dev`.
- Incident-manager checks: `npm run typecheck` and `npm run build`.

The API is mounted from `services/incident-api/app/main.py` and exposes health, catalogs, incidents, and summary routers. SQLite stores incidents, users, and append-only audit events; migrations live under `services/incident-api/migrations/`. The incident manager uses `X-Backoffice-User` and defaults to the local `local-user` identity.

## Frontend framework standard

Every new standalone React frontend application under `uis/` must use Next.js
App Router and TypeScript. The incident manager and inventory manager are
existing Vite applications and remain exceptions; do not choose Vite for a new
application.

## Expected technology direction

The project supports a modern AI engineering architecture with a combination of:

- Python backend services (FastAPI expected)
- TypeScript React frontends and shared contracts/packages
- Next.js App Router for new standalone frontend applications
- Existing Vite applications: the incident manager and inventory manager
- React Router remains in the existing incident manager; new apps use Next.js App Router
- Zustand for local UI state
- TanStack Query for server state and API cache management
- LLM-based AI agents and skills
- workflow orchestration tools
- datasets and evaluation pipelines
- modular infrastructure and deployment configs
