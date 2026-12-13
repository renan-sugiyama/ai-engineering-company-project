from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx

from .mcp_client import load_incident_mcp_tools


class MCPLookupUnavailableError(RuntimeError):
    pass


def normalize_mcp_result(result: Any) -> dict[str, Any] | None:
    normalized: dict[str, Any] | None = None
    if isinstance(result, dict):
        normalized = result
    elif hasattr(result, "content"):
        content = getattr(result, "content")
        if isinstance(content, str):
            try:
                normalized = json.loads(content)
            except json.JSONDecodeError:
                normalized = None
        elif isinstance(content, list):
            text = "".join(
                item.get("text", "") if isinstance(item, dict) else str(getattr(item, "text", ""))
                for item in content
            )
            try:
                normalized = json.loads(text)
            except json.JSONDecodeError:
                normalized = None
    elif isinstance(result, list):
        text = "".join(
            item.get("text", "") if isinstance(item, dict) else str(getattr(item, "text", ""))
            for item in result
        )
        try:
            normalized = json.loads(text)
        except json.JSONDecodeError:
            normalized = None
    elif isinstance(result, str):
        try:
            normalized = json.loads(result)
        except json.JSONDecodeError:
            normalized = None

    if isinstance(normalized, dict) and isinstance(normalized.get("structuredContent"), dict):
        normalized = normalized["structuredContent"]
    return normalized


def lookup_incident(
    incident_id: str, *, client_account: str | None = None
) -> dict[str, Any]:
    if not incident_id.strip():
        return {
            "outcome": "missing_identifier",
            "incident": None,
            "error_kind": "missing_identifier",
        }
    if not client_account:
        return {
            "outcome": "unauthorized",
            "incident": None,
            "error_kind": "missing_client_scope",
        }

    async def invoke() -> dict[str, Any]:
        tools = await load_incident_mcp_tools()
        query_tool = next((tool for tool in tools if tool.name == "incident_query"), None)
        if query_tool is None:
            raise MCPLookupUnavailableError("The incident_query MCP tool is unavailable")
        return await query_tool.ainvoke({"payload": {"incident_id": incident_id}})

    try:
        result = asyncio.run(invoke())
    except (httpx.HTTPError, MCPLookupUnavailableError, RuntimeError, TimeoutError, ValueError):
        return {
            "outcome": "unavailable",
            "incident": None,
            "error_kind": "connection",
        }

    if isinstance(result, dict) and "error" in result:
        error = result["error"]
        code = error.get("code") if isinstance(error, dict) else None
        http_status = error.get("http_status") if isinstance(error, dict) else None
        if code == "NOT_FOUND" or http_status == 404:
            return {
                "outcome": "not_found",
                "incident": None,
                "error_kind": "not_found",
            }
        return {
            "outcome": "unavailable",
            "incident": None,
            "error_kind": code or "mcp_error",
        }

    normalized = normalize_mcp_result(result)
    if isinstance(normalized, dict):
        incident = normalized.get("incident")
        if isinstance(incident, dict):
            if incident.get("client_account") != client_account:
                return {
                    "outcome": "unauthorized",
                    "incident": None,
                    "error_kind": "cross_account",
                }
            return {
                "outcome": "found",
                "incident": incident,
                "error_kind": None,
            }

    return {
        "outcome": "unavailable",
        "incident": None,
        "error_kind": "invalid_response",
    }
