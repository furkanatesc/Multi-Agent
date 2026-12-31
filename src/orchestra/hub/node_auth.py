"""Node-token auth for /api/orchestra/node; fails closed.

A node presents ``Authorization: Bearer <token>``. The hub stores only the
SHA-256 of each node's token (``nodes[].token_sha256`` in ``orchestra.yaml``)
and compares the presented token's digest with every configured digest in
constant time, always all of them, so the response time does not depend on
which node (if any) matched. A missing, malformed or short token, or one that
matches no node (a node without ``token_sha256`` can never match), is 401
``node_unauthorized``. The token is never echoed or logged.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Callable, Mapping

from fastapi import Request

from src.orchestra.core.types import NodeName
from src.orchestra.hub.auth import ApiError

MIN_NODE_TOKEN_LENGTH = 32
NODE_UNAUTHORIZED = "node_unauthorized"
FOREIGN_SERVICE = "foreign_service"


def token_digest(token: str) -> str:
    """Lowercase hex SHA-256 of a node token, as ``token_sha256`` stores it."""
    return hashlib.sha256(token.encode()).hexdigest()


def match_node(
    digests: Mapping[NodeName, str | None], presented: str
) -> NodeName | None:
    """The node whose digest matches `presented`, comparing against all."""
    token = presented.strip()
    if len(token) < MIN_NODE_TOKEN_LENGTH:
        return None
    digest = token_digest(token).encode()
    found: NodeName | None = None
    for name, expected in digests.items():
        if expected is None:
            continue
        if hmac.compare_digest(digest, expected.encode()) and found is None:
            found = name
    return found


def unauthorized() -> ApiError:
    return ApiError(401, NODE_UNAUTHORIZED, {"WWW-Authenticate": "Bearer"})


def make_require_node(
    digests: Mapping[NodeName, str | None],
) -> Callable[[Request], NodeName]:
    """Router dependency: authenticates the node (401 otherwise) and keeps
    its name on the request for :func:`current_node`."""
    frozen = dict(digests)

    def require_node(request: Request) -> NodeName:
        scheme, _, presented = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer":
            raise unauthorized()
        node = match_node(frozen, presented)
        if node is None:
            raise unauthorized()
        request.state.orchestra_node = node
        return node

    return require_node


def current_node(request: Request) -> NodeName:
    """Route dependency: the node `require_node` authenticated (401 if none)."""
    node = getattr(request.state, "orchestra_node", None)
    if not isinstance(node, str):
        raise unauthorized()
    return node
