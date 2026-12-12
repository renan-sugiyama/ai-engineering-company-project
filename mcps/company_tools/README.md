# Nexova Company Tools MCP Server

This MCP server exposes authenticated incident and inventory tools over Streamable HTTP.

## Transport

The server uses Streamable HTTP because it is intended for remote and multi-client use, including MCP Playground. Stdio is only suitable for one local process and does not provide an HTTP OAuth boundary.

## Run locally

The repository includes a local Keycloak realm with the Nexova MCP client and test user:

```bash
make up PROFILE=keycloak
make up PROFILE=mcp BUILD=1
```

Keycloak login:

- Admin console: `http://localhost:8180/admin`
- Realm: `nexova`
- Test user: `mcp-user`
- Test password: `mcp-password`

The Keycloak defaults are also defined in `.env.local`. For an external compliant provider:

```bash
export OAUTH_ISSUER="https://your-provider.example"
export OAUTH_RESOURCE="nexova-company-tools"
export OAUTH_JWKS_URI="https://your-provider.example/.well-known/jwks.json"
export OAUTH_AUTHORIZATION_ENDPOINT="https://your-provider.example/authorize"
export OAUTH_TOKEN_ENDPOINT="https://your-provider.example/token"
export MCP_COMPANY_TOOLS_TOKEN="service-account-access-token"

make mcp
```

The server listens on `127.0.0.1:8007` and exposes:

- MCP endpoint: `/mcp/` (use `/mcp/` directly; `/mcp` may redirect)
- Health: `/health`
- Protected Resource Metadata: `/.well-known/oauth-protected-resource/mcp`
- Authorization server metadata: `/.well-known/oauth-authorization-server`

No tool or tool discovery operation is available without a valid bearer JWT for `OAUTH_RESOURCE`.

## Environment

- `OAUTH_ISSUER`: issuer URL from the compliant OAuth 2.1/OIDC provider.
- `OAUTH_RESOURCE`: expected access-token audience and MCP resource identifier.
- `OAUTH_JWKS_URI`: provider JWKS URL.
- `OAUTH_AUTHORIZATION_ENDPOINT`: provider authorization endpoint.
- `OAUTH_TOKEN_ENDPOINT`: provider token endpoint.
- `INCIDENT_API_BASE_URL`: incident backend URL.
- `INCIDENT_API_USER`: active incident backend identity header value.
- `INVENTORY_API_BASE_URL`: inventory backend URL.
- `INVENTORY_API_USER`: active inventory backend identity header value.
- `MCP_COMPANY_TOOLS_URL`: MCP URL for the knowledge agent.
- `MCP_COMPANY_TOOLS_TOKEN`: service-account token with `incidents.read`.

## Tools

| Tool                     | Scope             | Side effect                                | Input                                                                                     |
| ------------------------ | ----------------- | ------------------------------------------ | ----------------------------------------------------------------------------------------- |
| `incident_query`         | `incidents.read`  | None                                       | `incident_id`                                                                             |
| `incident_create`        | `incidents.write` | Creates an incident                        | Title, description, channel, type, severity, responsible area, reporter, optional account |
| `incident_update_status` | `incidents.write` | Updates lifecycle status and audit history | `incident_id`, `status`, optional `reason`                                                |
| `inventory_query`        | `inventory.read`  | None; GET operations only                  | `action` (`list`, `below_reorder_point`, `get`), optional `item_id`                       |

Incident status changes use `PATCH /api/incidents/{incident_id}/status` and preserve the existing lifecycle transition and audit rules.

## Inventory write rejection

The inventory tool accepts explicit write-shaped actions for controlled rejection: `create`, `update`, `delete`, `patch`, `movement`, or `quantity_change`. It returns `READ_ONLY_VIOLATION` with HTTP status `403` and never sends a write request to the inventory API.

## Errors

| Category                     | HTTP code | Code                                        |
| ---------------------------- | --------: | ------------------------------------------- |
| Missing/invalid bearer token |       401 | MCP Auth response                           |
| Missing scope                |       403 | `INSUFFICIENT_SCOPE`                        |
| Inventory write attempt      |       403 | `READ_ONLY_VIOLATION`                       |
| Validation                   |       422 | `VALIDATION_ERROR`                          |
| Not found                    |       404 | `NOT_FOUND`                                 |
| Invalid lifecycle transition |       409 | `LIFECYCLE_CONFLICT`                        |
| Backend timeout/unavailable  |       503 | `UPSTREAM_TIMEOUT` / `UPSTREAM_UNAVAILABLE` |

Every tool invocation is logged with client subject, tool name, outcome, and duration. Bearer tokens and downstream secrets are not logged.

## Codespaces / MCP Playground

1. Run `make mcp` together with the incident and inventory profiles if those services are not already running.
2. In Codespaces, open the Ports view and locate port `8007`.
3. Set port visibility to public and copy the forwarded HTTPS URL.
4. Use `<forwarded-url>/mcp/` in MCP Playground.
5. Configure Playground with a valid OAuth access token for `nexova-company-tools`.

Do not use `localhost` or `127.0.0.1` as the public Playground URL.

## Local validation completed

The local stack was validated with Keycloak realm `nexova` and public client `nexova-mcp`:

- `/health`: HTTP 200.
- `/.well-known/oauth-protected-resource/mcp`: HTTP 200 with the three Nexova scopes.
- Unauthenticated `tools/list`: HTTP 401.
- Keycloak user `mcp-user` issued a JWT with issuer `http://localhost:8180/realms/nexova`, audience `nexova-company-tools`, and all three scopes.
- Authenticated `initialize`: HTTP 200 with server name `nexova-company-tools` and MCP session ID.
- Authenticated `tools/list`: returned `incident_query`, `incident_create`, `incident_update_status`, and `inventory_query`.
- Inventory list: returned the real inventory payload.
- Inventory `update`: returned `READ_ONLY_VIOLATION` with HTTP status 403 and did not mutate inventory.
- Incident create: created test incident `a4de668b-b74e-4add-ac42-b864530a9ee4`.
- Incident status: moved the test incident from `open` to `in_progress` through the lifecycle tool.
- Incident query: returned the test incident with a `status_changed` audit event.
