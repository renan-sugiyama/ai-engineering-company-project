from __future__ import annotations

import os

import httpx
from mcpauth import MCPAuth
from mcpauth.config import AuthServerConfig, AuthServerType, AuthorizationServerMetadata


OAUTH_ISSUER = os.getenv("OAUTH_ISSUER", "")
OAUTH_RESOURCE = os.getenv("OAUTH_RESOURCE", "nexova-company-tools")
OAUTH_JWKS_URI = os.getenv("OAUTH_JWKS_URI", "")
OAUTH_AUTHORIZATION_ENDPOINT = os.getenv("OAUTH_AUTHORIZATION_ENDPOINT", "")
OAUTH_TOKEN_ENDPOINT = os.getenv("OAUTH_TOKEN_ENDPOINT", "")


class OAuthConfigurationError(RuntimeError):
    pass


def discover_authorization_server() -> AuthorizationServerMetadata:
    issuer = OAUTH_ISSUER.rstrip("/")
    if not issuer:
        raise OAuthConfigurationError("OAUTH_ISSUER is required")

    jwks_uri = OAUTH_JWKS_URI
    authorization_endpoint = OAUTH_AUTHORIZATION_ENDPOINT
    token_endpoint = OAUTH_TOKEN_ENDPOINT

    if not (jwks_uri and authorization_endpoint and token_endpoint):
        discovery_url = f"{issuer}/.well-known/openid-configuration"
        try:
            with httpx.Client(timeout=5.0) as client:
                response = client.get(discovery_url)
                response.raise_for_status()
                payload = response.json()
        except Exception as exc:
            raise OAuthConfigurationError(
                f"Unable to discover OAuth metadata from {discovery_url}"
            ) from exc
        jwks_uri = jwks_uri or payload.get("jwks_uri")
        authorization_endpoint = authorization_endpoint or payload.get("authorization_endpoint")
        token_endpoint = token_endpoint or payload.get("token_endpoint")

    if not (jwks_uri and authorization_endpoint and token_endpoint):
        raise OAuthConfigurationError("OAuth discovery did not provide JWKS and endpoint URLs")

    return AuthorizationServerMetadata(
        issuer=issuer,
        authorization_endpoint=authorization_endpoint,
        token_endpoint=token_endpoint,
        jwks_uri=jwks_uri,
        response_types_supported=["code"],
        grant_types_supported=["authorization_code", "refresh_token"],
        code_challenge_methods_supported=["S256"],
        scope_supported=["incidents.read", "incidents.write", "inventory.read"],
    )


def build_mcp_auth() -> tuple[MCPAuth, str]:
    metadata = discover_authorization_server()
    mcp_auth = MCPAuth(
        server=AuthServerConfig(metadata=metadata, type=AuthServerType.OIDC)
    )
    return mcp_auth, OAUTH_RESOURCE


def require_scope(mcp_auth: MCPAuth, scope: str) -> str:
    auth_info = mcp_auth.auth_info
    if auth_info is None:
        raise PermissionError("MISSING_AUTHENTICATION")
    if scope not in auth_info.scopes:
        raise PermissionError("INSUFFICIENT_SCOPE")
    return auth_info.subject
