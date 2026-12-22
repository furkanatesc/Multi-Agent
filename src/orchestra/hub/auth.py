"""Operator-token auth for /api/orchestra; fails closed.

An empty configured token never means "open": every route answers 503
``operator_token_not_configured`` and the WebSocket closes with 4503. The
configured token is stripped first, so a whitespace-only token is empty too.
"""

from __future__ import annotations

import hmac
from collections.abc import Callable

from fastapi import Request

from src.orchestra.hub.settings import HubSettings

TOKEN_NOT_CONFIGURED = "operator_token_not_configured"
UNAUTHORIZED = "unauthorized"


class ApiError(Exception):
    """Answered as ``{"error": code}`` with `status` by the orchestra routes."""

    def __init__(
        self, status: int, code: str, headers: dict[str, str] | None = None
    ) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.headers = headers


def configured_token(settings: HubSettings) -> str:
    """The operator token, stripped; "" means not configured."""
    return settings.OPERATOR_TOKEN.get_secret_value().strip()


def token_configured(settings: HubSettings) -> bool:
    return bool(configured_token(settings))


def token_matches(settings: HubSettings, presented: str) -> bool:
    """Constant-time compare; False when no token is configured."""
    expected = configured_token(settings)
    if not expected:
        return False
    return hmac.compare_digest(presented.encode(), expected.encode())


def make_require_operator(settings: HubSettings) -> Callable[[Request], None]:
    """FastAPI dependency: ``Authorization: Bearer <ORCHESTRA_OPERATOR_TOKEN>``."""

    def require_operator(request: Request) -> None:
        if not token_configured(settings):
            raise ApiError(503, TOKEN_NOT_CONFIGURED)
        scheme, _, presented = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not token_matches(settings, presented):
            raise ApiError(401, UNAUTHORIZED, {"WWW-Authenticate": "Bearer"})

    return require_operator
