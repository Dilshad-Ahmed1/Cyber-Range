from __future__ import annotations

import hmac
import os

from fastapi import Header, HTTPException, WebSocket

API_TOKEN_ENV = "CYBER_RANGE_API_TOKEN"


def configured_api_token() -> str | None:
    """Return the operator-configured API token, or ``None`` if auth is off."""
    token = os.environ.get(API_TOKEN_ENV, "").strip()
    return token or None


def token_matches(provided: str | None, expected: str | None = None) -> bool:
    """Constant-time bearer-token comparison.

    With no configured token auth is disabled (local development), which keeps
    the default single-operator workflow usable. Deployments must set
    ``CYBER_RANGE_API_TOKEN`` before exposing the server beyond loopback.
    """
    expected = configured_api_token() if expected is None else expected
    if expected is None:
        return True
    if not provided:
        return False
    return hmac.compare_digest(
        provided.encode("utf-8"),
        expected.encode("utf-8"),
    )


async def require_api_token(
    authorization: str | None = Header(default=None),
) -> None:
    """FastAPI dependency protecting state-changing HTTP endpoints."""
    if configured_api_token() is None:
        return
    scheme, _, value = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token_matches(value.strip()):
        raise HTTPException(
            status_code=401,
            detail="missing or invalid bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )


def websocket_token_allowed(websocket: WebSocket) -> bool:
    """Accept the token as ``?token=`` or an ``Authorization`` header."""
    if configured_api_token() is None:
        return True
    provided = websocket.query_params.get("token") or ""
    scheme, _, value = (websocket.headers.get("authorization") or "").partition(" ")
    if scheme.lower() == "bearer":
        provided = value.strip()
    return token_matches(provided)
