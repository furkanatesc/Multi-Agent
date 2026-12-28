"""Shared builders for the node API, queue waiter and ingest tests."""

from __future__ import annotations

import hashlib
import socket
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from src.orchestra.adapters.memory import FixedClock
from src.orchestra.hub.composition import Hub
from src.orchestra.hub.node_api import build_node_router
from src.orchestra.hub.queue_waiter import QueueWaiter, waiter_dsn
from tests.orchestra.hub.api_support import make_hub

NODE_PREFIX = "/api/orchestra/node"

TOKEN_1 = "node-one-token-" + "a" * 32
TOKEN_2 = "node-two-token-" + "b" * 32
TOKEN_3 = "node-three-token-" + "c" * 32  # node-3 has no token_sha256 configured


def sha(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


N1 = bearer(TOKEN_1)
N2 = bearer(TOKEN_2)

NODE_YAML = f"""\
schema_version: 1
nodes:
  - name: node-1
    os: windows
    token_sha256: {sha(TOKEN_1)}
  - name: node-2
    os: linux
    billing: api
    token_sha256: {sha(TOKEN_2)}
  - name: node-3
    os: linux
services:
  - name: svc-a
    node: node-1
    path: /srv/svc-a
    policy: automatic
  - name: svc-b
    node: node-1
    path: /srv/svc-b
    description: the b service
    policy: automatic
    read_commands: ["git status", "git log -n 20 --oneline"]
    action_commands:
      restart: ["systemctl restart svc-b"]
    automatic_actions: ["pytest*"]
  - name: svc-c
    node: node-1
    path: /srv/svc-c
    policy: approved
  - name: svc-d
    node: node-2
    path: /srv/svc-d
    policy: automatic
budgets:
  svc-b: {{per_request_tokens: 50000, per_request_usd: 2.0}}
  svc-d: {{per_request_tokens: 1000, per_request_usd: 0.5}}
prices:
  version: "test"
  models:
    m: {{input_per_mtok: 3.0, output_per_mtok: 15.0, cache_per_mtok: 0.3}}
"""


def make_node_hub(
    engine: Engine,
    tmp_path: Path,
    clock: FixedClock | None = None,
    *,
    seed: bool = True,
) -> Hub:
    path = tmp_path / "orchestra-nodes.yaml"
    path.write_text(NODE_YAML, encoding="utf-8")
    return make_hub(engine, tmp_path, clock, seed=seed, CONFIG_PATH=path)


def make_node_app(hub: Hub, waiter: QueueWaiter) -> FastAPI:
    """The node router with the waiter run by the app's lifespan."""

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        await waiter.start()
        try:
            yield
        finally:
            await waiter.stop()

    app = FastAPI(lifespan=lifespan)
    app.include_router(build_node_router(hub, waiter), prefix=NODE_PREFIX)
    return app


@contextmanager
def live_node_server(hub: Hub, waiter: QueueWaiter) -> Iterator[str]:
    """The node app (same router, Hub and waiter as :func:`node_client`) in a
    real uvicorn server on ``127.0.0.1``, on a background thread; yields its
    base URL. For clients that must be a real ``httpx.Client`` (the node's
    ``HttpNodeTransport``): a Starlette ``TestClient`` is built on
    ``httpx2`` in newer Starlette releases and is not one."""
    import uvicorn

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    config = uvicorn.Config(
        make_node_app(hub, waiter),
        log_level="warning",
        access_log=False,
        lifespan="on",
        ws="none",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(
        target=server.run,
        kwargs={"sockets": [sock]},
        name="orchestra-test-hub",
        daemon=True,
    )
    thread.start()
    try:
        deadline = time.monotonic() + 30
        while not server.started:
            if not thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("uvicorn test server did not start")
            time.sleep(0.02)
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=30)
        sock.close()


def make_waiter(engine: Engine) -> QueueWaiter:
    return QueueWaiter(waiter_dsn(engine.url))


def node_client(hub: Hub, waiter: QueueWaiter) -> TestClient:
    """Use as a context manager, so the lifespan (and the waiter) runs."""
    return TestClient(make_node_app(hub, waiter))


_TABLES = text(
    "SELECT tablename FROM pg_tables WHERE schemaname = current_schema() "
    "AND tablename LIKE 'orchestra\\_%' ORDER BY tablename"
)


def snapshot(engine: Engine) -> dict[str, str]:
    """A digest of every orchestra_* table's rows, to prove nothing changed."""
    out: dict[str, str] = {}
    with engine.connect() as conn:
        for table in conn.scalars(_TABLES).all():
            out[table] = str(
                conn.scalar(
                    text(
                        f"SELECT coalesce(md5(string_agg(t::text, '|' "  # noqa: S608
                        f"ORDER BY t::text)), '') FROM {table} t"
                    )
                )
            )
    return out
