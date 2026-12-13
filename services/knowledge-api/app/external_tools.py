"""Deprecated: direct incident HTTP lookup is no longer used by the LangGraph graph.

The MCP server migration keeps this module for backward compatibility and legacy tests only.
"""

from __future__ import annotations

import os
from typing import Any, Literal, TypedDict
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ValidationError

INCIDENT_REQUEST_TIMEOUT_SECONDS = 4.0


class IncidentRecord(BaseModel):
    id: str
    title: str
    description: str
    channel: str
    type: str
    severity: str
    responsible_area: str
    status: str
    reporter: str
    client_account: str | None
    updated_at: str
    sla_target_at: str | None


class IncidentDetailPayload(BaseModel):
    incident: IncidentRecord
    audit_history: list[dict[str, Any]]


class IncidentLookupResult(TypedDict):
    outcome: Literal[
        "found", "not_found", "unavailable", "missing_identifier", "unauthorized"
    ]
    incident: dict[str, Any] | None
    error_kind: str | None


def _result(
    outcome: Literal["found", "not_found", "unavailable", "missing_identifier"],
    incident: dict[str, Any] | None = None,
    error_kind: str | None = None,
) -> IncidentLookupResult:
    return {"outcome": outcome, "incident": incident, "error_kind": error_kind}


def lookup_incident(incident_id: str) -> IncidentLookupResult:
    if not incident_id.strip():
        return _result("missing_identifier", error_kind="missing_identifier")

    base_url = os.getenv("INCIDENT_API_BASE_URL", "http://localhost:8004").rstrip("/")
    user = os.getenv("INCIDENT_API_USER")
    if not user:
        return _result("unavailable", error_kind="configuration")

    try:
        response = httpx.get(
            f"{base_url}/incidents/{quote(incident_id, safe='')}",
            headers={"X-Backoffice-User": user},
            timeout=INCIDENT_REQUEST_TIMEOUT_SECONDS,
        )
        if response.status_code == 404:
            return _result("not_found", error_kind="not_found")
        response.raise_for_status()
        payload = IncidentDetailPayload.model_validate(response.json())
    except httpx.TimeoutException:
        return _result("unavailable", error_kind="timeout")
    except httpx.HTTPStatusError:
        return _result("unavailable", error_kind="http_status")
    except httpx.RequestError:
        return _result("unavailable", error_kind="connection")
    except (ValidationError, ValueError):
        return _result("unavailable", error_kind="invalid_response")

    return _result("found", incident=payload.incident.model_dump(mode="json"))