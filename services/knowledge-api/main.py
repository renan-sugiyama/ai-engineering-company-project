import logging
import os
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from langgraph.checkpoint.sqlite import SqliteSaver

from app.agent import create_support_agent
from app.runtime import AgentRunner, AgentTraceStore
from data.pipelines.rag import query

logger = logging.getLogger(__name__)


class KnowledgeQueryRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


class KnowledgeQueryResponse(BaseModel):
    answer: str


class AgentQueryRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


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
            graph = create_support_agent(checkpointer)
            application.state.agent = graph
            application.state.agent_runner = AgentRunner(
                graph, AgentTraceStore(resolved_database_path)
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
        allow_headers=["Content-Type"],
    )

    @application.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @application.post("/knowledge/query", response_model=KnowledgeQueryResponse)
    def knowledge_query(request: KnowledgeQueryRequest) -> KnowledgeQueryResponse:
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
    def agent_query(request: AgentQueryRequest) -> AgentQueryResponse:
        question = request.question.strip()
        if not question:
            raise HTTPException(status_code=422, detail="Question must not be blank")
        run_id = uuid.uuid4().hex
        try:
            result = application.state.agent_runner.invoke(run_id, question)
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
    def get_agent_run(run_id: str) -> dict:
        result = application.state.agent_runner.trace_store.get_run(run_id)
        if result is None:
            raise HTTPException(status_code=404, detail="Agent run not found")
        return result

    @application.get("/agent/runs")
    def list_agent_runs(limit: int = 50) -> list[dict]:
        if not 1 <= limit <= 100:
            raise HTTPException(
                status_code=422, detail="Limit must be between 1 and 100"
            )
        return application.state.agent_runner.trace_store.list_runs(limit)

    return application


app = create_app()
