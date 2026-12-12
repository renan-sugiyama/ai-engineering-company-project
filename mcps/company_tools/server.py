from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
from typing import Any

from fastmcp import FastMCP
from fastmcp.server.middleware import Middleware as FastMCPMiddleware
from fastmcp.server.middleware import MiddlewareContext
from fastmcp.server.middleware.logging import StructuredLoggingMiddleware
from starlette.middleware import Middleware as StarletteMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route

from .auth import build_mcp_auth, require_scope
from .backends import BackendError, CompanyBackends
from .schemas import (
    IncidentCreateInput,
    IncidentQueryInput,
    IncidentStatusInput,
    InventoryQueryInput,
)

logger = logging.getLogger("nexova.company-mcp")
logger.setLevel(logging.INFO)

_fastmcp_server: Any = None
_scoped_middleware: type[Any] | None = None

_fastmcp_server: Any = None
_scoped_middleware: type[Any] | None = None


class MCPToolAuthorizationError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def error_result(tool: str, code: str, message: str, http_status: int, details: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "error": {
            "code": code,
            "message": message,
            "tool": tool,
            "http_status": http_status,
            "details": details,
        }
    }


def build_app() -> Any:
    mcp_auth, resource = build_mcp_auth()

    class ToolInvocationLoggingMiddleware(FastMCPMiddleware):
        async def on_call_tool(self, context: MiddlewareContext, call_next: Any) -> Any:
            tool_name = getattr(context.message, "name", "unknown")
            auth_info = mcp_auth.auth_info
            client = auth_info.subject if auth_info is not None else "unknown"
            started_at = time.monotonic()
            print(
                json.dumps({"event": "tool_invocation_start", "tool": tool_name, "client": client}, separators=(",", ":")),
                file=sys.stderr,
                flush=True,
            )
            try:
                result = await call_next(context)
                print(
                    json.dumps({
                        "event": "tool_invocation",
                        "tool": tool_name,
                        "client": client,
                        "outcome": "success",
                        "duration_ms": round((time.monotonic() - started_at) * 1000),
                    }, separators=(",", ":")),
                    file=sys.stderr,
                    flush=True,
                )
                return result
            except Exception as exc:
                print(
                    json.dumps({
                        "event": "tool_invocation",
                        "tool": tool_name,
                        "client": client,
                        "outcome": type(exc).__name__,
                        "duration_ms": round((time.monotonic() - started_at) * 1000),
                    }, separators=(",", ":")),
                    file=sys.stderr,
                    flush=True,
                )
                raise

    backends = CompanyBackends()
    mcp = FastMCP(
        name="nexova-company-tools",
        instructions=(
            "Manage Nexova incidents and query inventory. Incident tools require incidents.read or "
            "incidents.write scopes. Inventory tools require inventory.read and never support writes."
        ),
        version="1.0.0",
    )
    mcp.add_middleware(ToolInvocationLoggingMiddleware())
    structured_logger = logging.getLogger("nexova.tool_invocations")
    structured_logger.setLevel(logging.INFO)
    if not structured_logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setLevel(logging.INFO)
        handler.setFormatter(logging.Formatter("%(message)s"))
        structured_logger.addHandler(handler)
    mcp.add_middleware(
        StructuredLoggingMiddleware(
            logger=structured_logger,
            include_payloads=True,
            methods=["tools/call"],
        )
    )

    def log_invocation(tool: str, client: str, result: dict[str, Any], started_at: float) -> None:
        error = result.get("error")
        outcome = error["code"] if isinstance(error, dict) else "success"
        duration_ms = round((time.monotonic() - started_at) * 1000)
        entry = {
            "event": "tool_invocation",
            "tool": tool,
            "client": client,
            "outcome": outcome,
            "duration_ms": duration_ms,
        }
        print(json.dumps(entry, separators=(",", ":")), file=sys.stderr, flush=True)
        logger.info(
            "tool_invocation tool=%s client=%s outcome=%s duration_ms=%d",
            tool,
            client,
            outcome,
            duration_ms,
        )

    def log_tool_start(tool: str, client: str) -> None:
        print(json.dumps({"event": "tool_invocation_start", "tool": tool, "client": client}, separators=(",", ":")), file=sys.stderr, flush=True)

    def tool_context() -> str:
        auth_info = mcp_auth.auth_info
        if auth_info is None:
            raise MCPToolAuthorizationError("UNAUTHENTICATED", "A valid bearer token is required.")
        return auth_info.subject

    def require_tool_scope(scope: str) -> str:
        try:
            return require_scope(mcp_auth, scope)
        except PermissionError as exc:
            code = str(exc)
            if code == "INSUFFICIENT_SCOPE":
                raise MCPToolAuthorizationError("INSUFFICIENT_SCOPE", f"Missing required scope: {scope}") from exc
            raise MCPToolAuthorizationError("UNAUTHENTICATED", "A valid bearer token is required.") from exc

    @mcp.tool(
        name="incident_query",
        description=(
            "Read one incident by its existing UUID incident_id. Returns incident fields and audit history. "
            "This tool is read-only and requires incidents.read."
        ),
    )
    async def incident_query(payload: IncidentQueryInput) -> dict[str, Any]:
        started_at = time.monotonic()
        tool = "incident_query"
        try:
            client = tool_context()
            require_tool_scope("incidents.read")
            log_tool_start(tool, client)
            result = await backends.incident_query(payload.incident_id)
            log_invocation(tool, client, result, started_at)
            return result
        except MCPToolAuthorizationError as exc:
            result = error_result(tool, exc.code, exc.message, 403 if exc.code == "INSUFFICIENT_SCOPE" else 401)
            log_invocation(tool, "unknown", result, started_at)
            return result
        except BackendError as exc:
            result = error_result(tool, exc.code, exc.message, exc.status_code, exc.details)
            log_invocation(tool, "unknown", result, started_at)
            return result

    @mcp.tool(
        name="incident_create",
        description=(
            "Create an incident using the existing Nexova channel, type, severity, responsible-area, and "
            "reporter fields. Requires incidents.write."
        ),
    )
    async def incident_create(payload: IncidentCreateInput) -> dict[str, Any]:
        started_at = time.monotonic()
        tool = "incident_create"
        try:
            client = tool_context()
            require_tool_scope("incidents.write")
            log_tool_start(tool, client)
            result = await backends.incident_create(payload.model_dump(exclude_none=False))
            log_invocation(tool, client, result, started_at)
            return result
        except MCPToolAuthorizationError as exc:
            result = error_result(tool, exc.code, exc.message, 403 if exc.code == "INSUFFICIENT_SCOPE" else 401)
            log_invocation(tool, "unknown", result, started_at)
            return result
        except BackendError as exc:
            result = error_result(tool, exc.code, exc.message, exc.status_code, exc.details)
            log_invocation(tool, "unknown", result, started_at)
            return result

    @mcp.tool(
        name="incident_update_status",
        description=(
            "Update an incident through the Nexova lifecycle endpoint. Uses incident_id, status, and optional reason. "
            "Requires incidents.write and must use only valid lifecycle transitions."
        ),
    )
    async def incident_update_status(payload: IncidentStatusInput) -> dict[str, Any]:
        started_at = time.monotonic()
        tool = "incident_update_status"
        try:
            client = tool_context()
            require_tool_scope("incidents.write")
            log_tool_start(tool, client)
            result = await backends.incident_status(payload.incident_id, payload.status, payload.reason)
            log_invocation(tool, client, result, started_at)
            return result
        except MCPToolAuthorizationError as exc:
            result = error_result(tool, exc.code, exc.message, 403 if exc.code == "INSUFFICIENT_SCOPE" else 401)
            log_invocation(tool, "unknown", result, started_at)
            return result
        except BackendError as exc:
            result = error_result(tool, exc.code, exc.message, exc.status_code, exc.details)
            log_invocation(tool, "unknown", result, started_at)
            return result

    @mcp.tool(
        name="inventory_query",
        description=(
            "Read-only inventory query. action may be list, below_reorder_point, or get. get requires item_id. "
            "Create, update, delete, patch, movement, and quantity-change operations are explicitly rejected. "
            "Requires inventory.read."
        ),
    )
    async def inventory_query(payload: InventoryQueryInput) -> dict[str, Any]:
        started_at = time.monotonic()
        tool = "inventory_query"
        try:
            client = tool_context()
            require_tool_scope("inventory.read")
            log_tool_start(tool, client)
            if payload.action in {"create", "update", "delete", "patch", "movement", "quantity_change"}:
                result = error_result(
                    tool,
                    "READ_ONLY_VIOLATION",
                    "Inventory is read-only. No write operation was sent to the inventory backend.",
                    403,
                    {"attempted_action": payload.action},
                )
            else:
                result = await backends.inventory_query(payload.action, payload.item_id)
            log_invocation(tool, client, result, started_at)
            return result
        except MCPToolAuthorizationError as exc:
            result = error_result(tool, exc.code, exc.message, 403 if exc.code == "INSUFFICIENT_SCOPE" else 401)
            log_invocation(tool, "unknown", result, started_at)
            return result
        except BackendError as exc:
            result = error_result(tool, exc.code, exc.message, exc.status_code, exc.details)
            log_invocation(tool, "unknown", result, started_at)
            return result

    mcp_app = mcp.http_app(path="/mcp", transport="streamable-http", json_response=False)
    BearerAuthMiddleware = mcp_auth.bearer_auth_middleware("jwt", audience=resource)

    class ScopedBearerAuthMiddleware:
        def __init__(self, app: Any) -> None:
            self.app = app
            self.bearer_app = BearerAuthMiddleware(app)

        async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
            path = scope.get("path", "")
            if path == "/health":
                await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain; charset=utf-8")]})
                await send({"type": "http.response.body", "body": b"ok"})
                return
            if path == "/.well-known/oauth-protected-resource/mcp":
                payload = {
                    "resource": resource,
                    "authorization_servers": [mcp_auth.server.metadata.issuer],
                    "bearer_methods_supported": ["header"],
                    "scopes_supported": ["incidents.read", "incidents.write", "inventory.read"],
                }
                await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/json")]})
                await send({"type": "http.response.body", "body": json.dumps(payload).encode("utf-8")})
                return
            if path in {"/.well-known/oauth-authorization-server", "/.well-known/openid-configuration"}:
                payload = mcp_auth.server.metadata.model_dump(exclude_none=True)
                await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/json")]})
                await send({"type": "http.response.body", "body": json.dumps(payload).encode("utf-8")})
                return

            if scope.get("method") == "POST" and path.rstrip("/") == "/mcp":
                body_chunks: list[bytes] = []
                status_code = 0

                async def capture_receive() -> dict[str, Any]:
                    message = await receive()
                    if message.get("type") == "http.request":
                        body_chunks.append(message.get("body", b""))
                    return message

                async def capture_send(message: dict[str, Any]) -> None:
                    nonlocal status_code
                    if message.get("type") == "http.response.start":
                        status_code = message.get("status", 0)
                    await send(message)

                await self.bearer_app(scope, capture_receive, capture_send)

                try:
                    rpc_payload = json.loads(b"".join(body_chunks).decode("utf-8"))
                except (json.JSONDecodeError, UnicodeDecodeError):
                    rpc_payload = None

                if isinstance(rpc_payload, dict) and rpc_payload.get("method") == "tools/call":
                    params = rpc_payload.get("params") or {}
                    tool_name = params.get("name", "unknown")
                    auth_info = mcp_auth.auth_info
                    client = auth_info.subject if auth_info is not None else "unknown"
                    print(
                        json.dumps({
                            "event": "tool_invocation",
                            "tool": tool_name,
                            "client": client,
                            "outcome": "success" if status_code < 400 else "error",
                            "http_status": status_code,
                        }, separators=(",", ":")),
                        file=sys.stderr,
                        flush=True,
                    )
                return

            await self.bearer_app(scope, receive, send)

    mcp_app.add_middleware(ScopedBearerAuthMiddleware)

    async def protected_resource_metadata(request: Request) -> JSONResponse:
        del request
        return JSONResponse(
            {
                "resource": resource,
                "authorization_servers": [mcp_auth.server.metadata.issuer],
                "bearer_methods_supported": ["header"],
                "scopes_supported": ["incidents.read", "incidents.write", "inventory.read"],
            }
        )

    async def health(request: Request) -> PlainTextResponse:
        del request
        return PlainTextResponse("ok")

    mcp_app.routes.append(Route("/.well-known/oauth-protected-resource/mcp", protected_resource_metadata, methods=["GET"]))
    mcp_app.routes.append(mcp_auth.metadata_route())
    mcp_app.routes.append(Route("/health", health, methods=["GET"]))

    global _fastmcp_server, _scoped_middleware
    _fastmcp_server = mcp
    _scoped_middleware = ScopedBearerAuthMiddleware
    return mcp_app


app = build_app()


if __name__ == "__main__":
    if _fastmcp_server is None or _scoped_middleware is None:
        raise RuntimeError("MCP server was not initialized")
    asyncio.run(
        _fastmcp_server.run_http_async(
            show_banner=False,
            transport="http",
            host=os.getenv("MCP_HOST", "0.0.0.0"),
            port=int(os.getenv("MCP_PORT", "8007")),
            path="/mcp",
            middleware=[StarletteMiddleware(_scoped_middleware)],
            json_response=False,
        )
    )
