from __future__ import annotations

import os

import httpx
from langchain_mcp_adapters.client import MultiServerMCPClient


async def load_incident_mcp_tools() -> list:
    url = os.getenv("MCP_COMPANY_TOOLS_URL", "http://localhost:8007/mcp")
    token = os.getenv("MCP_COMPANY_TOOLS_TOKEN")
    if not token:
        token_url = os.getenv("MCP_COMPANY_TOOLS_TOKEN_URL") or os.getenv("OAUTH_TOKEN_ENDPOINT")
        username = os.getenv("MCP_COMPANY_TOOLS_USERNAME", "mcp-user")
        password = os.getenv("MCP_COMPANY_TOOLS_PASSWORD", "mcp-password")
        client_id = os.getenv("MCP_COMPANY_TOOLS_CLIENT_ID", "nexova-mcp")
        if not token_url:
            raise RuntimeError("MCP_COMPANY_TOOLS_TOKEN or OAUTH_TOKEN_ENDPOINT is required")
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.post(
                token_url,
                data={
                    "grant_type": "password",
                    "client_id": client_id,
                    "username": username,
                    "password": password,
                    "scope": "openid incidents.read incidents.write inventory.read",
                },
            )
            response.raise_for_status()
            payload = response.json()
        token = payload.get("access_token")
        if not token:
            raise RuntimeError("Keycloak did not return an access token")

    client = MultiServerMCPClient(
        {
            "company_tools": {
                "transport": "streamable_http",
                "url": url,
                "headers": {"Authorization": f"Bearer {token}"},
            }
        }
    )
    tools = await client.get_tools(server_name="company_tools")
    return [tool for tool in tools if tool.name in {"incident_query", "incident_create", "incident_update_status"}]
