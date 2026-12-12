from __future__ import annotations

import os
from typing import Any

import httpx


class BackendError(Exception):
    def __init__(self, status_code: int, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details


class CompanyBackends:
    def __init__(
        self,
        incident_base_url: str | None = None,
        inventory_base_url: str | None = None,
        incident_user: str | None = None,
        inventory_user: str | None = None,
        timeout: float = 5.0,
    ) -> None:
        self.incident_base_url = (incident_base_url or os.getenv("INCIDENT_API_BASE_URL", "http://localhost:8004")).rstrip("/")
        self.inventory_base_url = (inventory_base_url or os.getenv("INVENTORY_API_BASE_URL", "http://localhost:8001")).rstrip("/")
        self.incident_user = incident_user or os.getenv("INCIDENT_API_USER", "local-user")
        self.inventory_user = inventory_user or os.getenv("INVENTORY_API_USER", "local-user")
        self.timeout = timeout

    async def _request(self, method: str, url: str, headers: dict[str, str], json: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.request(method, url, headers=headers, json=json)
        except httpx.TimeoutException as exc:
            raise BackendError(503, "UPSTREAM_TIMEOUT", "The company service timed out.") from exc
        except httpx.RequestError as exc:
            raise BackendError(503, "UPSTREAM_UNAVAILABLE", "The company service is unavailable.") from exc

        if response.status_code == 404:
            raise BackendError(404, "NOT_FOUND", "The requested company resource was not found.", response_json(response))
        if response.status_code == 409:
            raise BackendError(409, "LIFECYCLE_CONFLICT", "The requested incident status transition is invalid.", response_json(response))
        if response.status_code in (400, 422):
            raise BackendError(422, "VALIDATION_ERROR", "The company API rejected the request.", response_json(response))
        if response.status_code >= 400:
            raise BackendError(response.status_code, "UPSTREAM_ERROR", "The company API returned an error.", response_json(response))
        try:
            payload = response.json()
        except ValueError as exc:
            raise BackendError(502, "INVALID_UPSTREAM_RESPONSE", "The company API returned invalid JSON.") from exc
        if not isinstance(payload, dict):
            raise BackendError(502, "INVALID_UPSTREAM_RESPONSE", "The company API returned an unexpected payload.")
        return payload

    async def incident_query(self, incident_id: str) -> dict[str, Any]:
        return await self._request(
            "GET",
            f"{self.incident_base_url}/incidents/{incident_id}",
            {"X-Backoffice-User": self.incident_user},
        )

    async def incident_create(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._request(
            "POST",
            f"{self.incident_base_url}/incidents",
            {"X-Backoffice-User": self.incident_user},
            payload,
        )

    async def incident_status(self, incident_id: str, status: str, reason: str | None) -> dict[str, Any]:
        return await self._request(
            "PATCH",
            f"{self.incident_base_url}/api/incidents/{incident_id}/status",
            {"X-Backoffice-User": self.incident_user},
            {"status": status, "reason": reason},
        )

    async def inventory_query(self, action: str, item_id: str | None = None) -> dict[str, Any]:
        if action == "list":
            path = "/inventory/items"
        elif action == "below_reorder_point":
            path = "/inventory/items/below-reorder-point"
        elif action == "get" and item_id:
            path = f"/inventory/items/{item_id}"
        else:
            raise BackendError(422, "VALIDATION_ERROR", "The inventory query action is invalid.")
        return await self._request(
            "GET",
            f"{self.inventory_base_url}{path}",
            {"X-Inventory-User": self.inventory_user},
        )


def response_json(response: httpx.Response) -> dict[str, Any] | None:
    try:
        payload = response.json()
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else {"payload": payload}
