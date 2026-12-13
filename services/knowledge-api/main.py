import logging
import os
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import FastAPI, HTTPException
from fastapi import Depends
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from langgraph.checkpoint.sqlite import SqliteSaver

from app.agent import create_support_agent
from app.auth import (
    authenticate_agent_user,
    is_support_supervisor,
    resolve_client_account,
)
from app.memory import AgentMemoryStore
from app.runtime import AgentRunner, AgentTraceStore
from data.pipelines.rag import query

logger = logging.getLogger(__name__)


class KnowledgeQueryRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


class KnowledgeQueryResponse(BaseModel):
    answer: str


class AgentQueryRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    conversation_id: str = Field(min_length=1, max_length=128)
    client_account: str | None = Field(default=None, min_length=1, max_length=128)


class AgentQueryResponse(BaseModel):
    run_id: str
    answer: str
    status: str


def _default_database_path() -> Path:
    configured_path = os.getenv("KNOWLEDGE_AGENT_DB_PATH")
    if configured_path:
        return Path(configured_path).expanduser()
    data_home = Path(os.getenv("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return data_home / "nexova-knowledge-api" / "agent_runs.db"


def create_app(database_path: str | Path | None = None) -> FastAPI:
    resolved_database_path = (
        Path(database_path) if database_path is not None else _default_database_path()
    )

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        resolved_database_path.parent.mkdir(parents=True, exist_ok=True)
        with SqliteSaver.from_conn_string(str(resolved_database_path)) as checkpointer:
            checkpointer.setup()
            memory_store = AgentMemoryStore(resolved_database_path)
            graph = create_support_agent(checkpointer, memory_store)
            application.state.agent = graph
            application.state.agent_runner = AgentRunner(
                graph,
                AgentTraceStore(resolved_database_path),
                memory_store,
            )
            yield

    application = FastAPI(
        title="Nexova Knowledge API", version="0.1.0", lifespan=lifespan
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:3000",
            "http://localhost:3001",
            "http://localhost:3002",
            "http://127.0.0.1:3002",
        ],
        allow_methods=["POST", "GET"],
        allow_headers=["Authorization", "Content-Type"],
    )

    @application.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @application.post("/knowledge/query", response_model=KnowledgeQueryResponse)
    def knowledge_query(
        request: KnowledgeQueryRequest,
        principal: dict[str, Any] = Depends(authenticate_agent_user),
    ) -> KnowledgeQueryResponse:
        if not is_support_supervisor(principal):
            raise HTTPException(
                status_code=403,
                detail="Internal knowledge access is restricted to support supervisors",
            )
        question = request.question.strip()
        if not question:
            raise HTTPException(status_code=422, detail="Question must not be blank")
        try:
            answer = query(question)
        except Exception as exc:
            raise HTTPException(
                status_code=503, detail="Knowledge service unavailable"
            ) from exc
        return KnowledgeQueryResponse(answer=answer)

    @application.post("/agent/query", response_model=AgentQueryResponse)
    def agent_query(
        request: AgentQueryRequest,
        principal: dict[str, Any] = Depends(authenticate_agent_user),
    ) -> AgentQueryResponse:
        question = request.question.strip()
        if not question:
            raise HTTPException(status_code=422, detail="Question must not be blank")
        client_account = resolve_client_account(principal, request.client_account)
        run_id = uuid.uuid4().hex
        try:
            result = application.state.agent_runner.invoke(
                run_id,
                question,
                actor_id=principal["userId"],
                client_account=client_account,
                conversation_id=request.conversation_id,
                is_supervisor=is_support_supervisor(principal),
            )
        except Exception as exc:
            logger.exception("Knowledge agent unavailable for run_id=%s", run_id)
            raise HTTPException(
                status_code=503, detail="Knowledge agent unavailable"
            ) from exc
        if result["status"] == "error":
            raise HTTPException(status_code=503, detail="Knowledge agent unavailable")
        return AgentQueryResponse(
            run_id=run_id, answer=result["answer"] or "", status=result["status"]
        )

    @application.get("/agent/runs/{run_id}")
    def get_agent_run(
        run_id: str,
        principal: dict[str, Any] = Depends(authenticate_agent_user),
    ) -> dict:
        actor_id = None if is_support_supervisor(principal) else principal["userId"]
        result = application.state.agent_runner.trace_store.get_run(
            run_id, actor_id=actor_id
        )
        if result is None:
            raise HTTPException(status_code=404, detail="Agent run not found")
        return result

    @application.get("/agent/runs")
    def list_agent_runs(
        limit: int = 50,
        principal: dict[str, Any] = Depends(authenticate_agent_user),
    ) -> list[dict]:
        if not 1 <= limit <= 100:
            raise HTTPException(
                status_code=422, detail="Limit must be between 1 and 100"
            )
        actor_id = None if is_support_supervisor(principal) else principal["userId"]
        return application.state.agent_runner.trace_store.list_runs(
            limit, actor_id=actor_id
        )

    @application.get("/agent/guardrails/summary")
    def get_guardrail_summary(
        run_ids: list[str] | None = None,
        principal: dict[str, Any] = Depends(authenticate_agent_user),
    ) -> dict[str, list[dict]]:
        if not is_support_supervisor(principal):
            raise HTTPException(status_code=403, detail="Support supervisor access is required")
        if run_ids is not None and (not run_ids or len(run_ids) > 100):
            raise HTTPException(
                status_code=422,
                detail="Provide between 1 and 100 run IDs when filtering the summary",
            )
        return {
            "counts": application.state.agent_runner.trace_store.guardrail_summary(
                run_ids=run_ids
            )
        }

    return application


app = create_app()
