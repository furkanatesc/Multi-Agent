"""WebSocket trace stream: first-frame auth, then events in seq order."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine
from starlette.websockets import WebSocketDisconnect

from src.orchestra.hub import stream
from src.orchestra.hub.composition import Hub
from tests.orchestra import T0
from tests.orchestra.hub.api_support import PREFIX, TOKEN, make_client, make_hub

integration = pytest.mark.integration

_NO_DB = create_engine("postgresql+psycopg://u:p@127.0.0.1:1/none")
_URL = f"{PREFIX}/stream"


def _append(hub: Hub, n: int) -> list[int]:
    with hub.unit_of_work() as uow:
        return [
            uow.trace.append("test.event", ("s1",), {"i": i, "t": "ğüş"}, T0).seq
            for i in range(n)
        ]


def _close_code(client: TestClient, *frames: dict[str, Any]) -> int:
    with client.websocket_connect(_URL) as ws:
        for frame in frames:
            ws.send_json(frame)
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    return closed.value.code


# -- auth (no database: auth fails before any query) ------------------------------


def test_ws_rejects_bad_auth_frames(tmp_path: Path) -> None:
    client = make_client(make_hub(_NO_DB, tmp_path, seed=False))
    assert _close_code(client, {"type": "auth", "token": "wrong"}) == 4401
    assert _close_code(client, {"type": "subscribe", "after_seq": 0}) == 4401
    assert _close_code(client, {"type": "auth", "token": TOKEN, "x": 1}) == 4401


def test_ws_auth_timeout_closes_4401(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stream, "AUTH_TIMEOUT_SECONDS", 0.05)
    client = make_client(make_hub(_NO_DB, tmp_path, seed=False))
    assert _close_code(client) == 4401


def test_ws_empty_token_closes_4503(tmp_path: Path) -> None:
    client = make_client(make_hub(_NO_DB, tmp_path, seed=False, OPERATOR_TOKEN=""))
    assert _close_code(client, {"type": "auth", "token": ""}) == 4503


def test_ws_bad_subscribe_closes_4400(tmp_path: Path) -> None:
    client = make_client(make_hub(_NO_DB, tmp_path, seed=False))
    code = _close_code(
        client,
        {"type": "auth", "token": TOKEN},
        {"type": "subscribe", "after_seq": "soon"},
    )
    assert code == 4400


# -- integration ----------------------------------------------------------------------


@integration
def test_ws_bad_token_closes_4401_before_events(
    pg_committing_engine: Engine, tmp_path: Path
) -> None:
    hub = make_hub(pg_committing_engine, tmp_path)
    _append(hub, 2)
    client = make_client(hub)
    code = _close_code(
        client,
        {"type": "auth", "token": "wrong"},
        {"type": "subscribe", "after_seq": -1},
    )
    assert code == 4401


@integration
def test_ws_resume_after_seq_no_gap_no_dup(
    pg_committing_engine: Engine, tmp_path: Path
) -> None:
    hub = make_hub(pg_committing_engine, tmp_path)
    first, second, third = _append(hub, 3)
    client = make_client(hub)

    with client.websocket_connect(_URL) as ws:
        ws.send_json({"type": "auth", "token": TOKEN})
        ws.send_json({"type": "subscribe", "after_seq": first})
        got = [ws.receive_json(), ws.receive_json()]
        assert [(f["type"], f["seq"]) for f in got] == [
            ("event", second),
            ("event", third),
        ]
        assert got[0]["event_type"] == "test.event"
        assert got[0]["payload"] == {"i": 1, "t": "ğüş"}
        assert got[0]["subject_ids"] == ["s1"]

        (fourth,) = _append(hub, 1)
        assert ws.receive_json()["seq"] == fourth
        (fifth,) = _append(hub, 1)  # nothing arrives between fourth and fifth
        assert ws.receive_json()["seq"] == fifth
