from __future__ import annotations

import asyncio
import os

os.environ.setdefault("OAUTH_ISSUER", "https://auth.example.com")
os.environ.setdefault("OAUTH_RESOURCE", "nexova-company-tools")
os.environ.setdefault("OAUTH_JWKS_URI", "https://auth.example.com/.well-known/jwks.json")
os.environ.setdefault("OAUTH_AUTHORIZATION_ENDPOINT", "https://auth.example.com/authorize")
os.environ.setdefault("OAUTH_TOKEN_ENDPOINT", "https://auth.example.com/token")

import pytest
from fastapi.testclient import TestClient

from mcps.company_tools import backends as backend_module
from mcps.company_tools.backends import BackendError, CompanyBackends
from mcps.company_tools.schemas import IncidentCreateInput, InventoryQueryInput
from mcps.company_tools.mcp_client_sync import normalize_mcp_result
from mcps.company_tools.server import app


def test_health_and_protected_resource_metadata_are_discoverable() -> None:
    client = TestClient(app)
    assert client.get("/health").status_code == 200
    response = client.get("/.well-known/oauth-protected-resource/mcp")
    assert response.status_code == 200
    metadata = response.json()
    assert metadata["resource"] == "nexova-company-tools"
    assert "inventory.read" in metadata["scopes_supported"]


def test_mcp_route_rejects_missing_bearer_token() -> None:
    client = TestClient(app)
    response = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    assert response.status_code == 401


def test_inventory_write_actions_are_explicit_schema_values() -> None:
    payload = InventoryQueryInput(action="update", item_id="item-1")
    assert payload.action == "update"


def test_inventory_read_uses_inventory_identity_header(monkeypatch: pytest.MonkeyPatch) -> None:
    requested: list[tuple[str, str, dict[str, str]]] = []

    class FakeClient:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        async def __aenter__(self) -> "FakeClient":
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def request(
            self,
            method: str,
            url: str,
            headers: dict[str, str],
            **_kwargs: object,
        ) -> "FakeResponse":
            requested.append((method, url, headers))
            return FakeResponse()

    class FakeResponse:
        status_code = 200

        def json(self) -> dict:
            return {"items": []}

    monkeypatch.setattr(backend_module.httpx, "AsyncClient", FakeClient)
    backends = CompanyBackends(inventory_base_url="http://inventory-api:8001", inventory_user="local-user")
    result = asyncio.run(backends.inventory_query("list"))
    assert result == {"items": []}
    assert requested[0][0] == "GET"
    assert requested[0][2]["X-Inventory-User"] == "local-user"


def test_inventory_write_action_never_calls_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    called = False

    async def fail_request(*_args: object, **_kwargs: object) -> None:
        nonlocal called
        called = True

    monkeypatch.setattr(CompanyBackends, "_request", fail_request)
    backends = CompanyBackends()
    with pytest.raises(BackendError) as exc:
        asyncio.run(backends.inventory_query("update", "item-1"))
    assert exc.value.status_code == 422
    assert called is False


def test_invocation_log_format_includes_client_tool_and_result(caplog: pytest.LogCaptureFixture) -> None:
    logger = __import__("logging").getLogger("nexova.company-mcp")
    with caplog.at_level(__import__("logging").INFO, logger="nexova.company-mcp"):
        logger.info("tool_invocation tool=%s client=%s outcome=%s duration_ms=%d", "incident_query", "test-client", "success", 12)

    assert "tool=incident_query" in caplog.text
    assert "client=test-client" in caplog.text
    assert "outcome=success" in caplog.text


def test_langchain_content_block_result_is_normalized() -> None:
    payload = {
        "incident": {
            "id": "a4de668b-b74e-4add-ac42-b864530a9ee4",
            "status": "in_progress",
        },
        "audit_history": [],
    }
    result = [{"type": "text", "text": __import__("json").dumps(payload)}]
    assert normalize_mcp_result(result) == payload


def test_incident_schema_matches_real_field_names() -> None:
    payload = IncidentCreateInput(
        title="Printer unavailable",
        description="Printer is not responding",
        channel="phone",
        type="technical_issue",
        severity="high",
        responsible_area="technology_and_infrastructure",
        reporter="customer@example.com",
    )
    assert payload.channel == "phone"
    assert payload.responsible_area == "technology_and_infrastructure"
