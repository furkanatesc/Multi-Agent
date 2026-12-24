"""``WS /stream``: the trace, in ``seq`` order, polled from Postgres.

Protocol:

1. The first frame, within ``AUTH_TIMEOUT_SECONDS``, must be
   ``{"type": "auth", "token": <operator token>}``; otherwise the socket is
   closed with 4401 before any event is sent. With no token configured it is
   closed with 4503 (the WebSocket form of HTTP 503).
2. Then ``{"type": "subscribe", "after_seq": <int>}`` (-1, the default, means
   from the first event); a malformed frame closes with 4400.

A binary, non-JSON (including too deeply nested) or wrongly shaped frame
closes with 4401 before auth and 4400 after it; it is logged once at info
level, never with its content.
3. The server sends ``{"type": "event", ...TraceEventOut}`` for every event
   with ``seq > after_seq``, oldest first, polling every ``WS_POLL_SECONDS``
   (R4: no LISTEN, so hub processes stay stateless). A client that reconnects
   with the last seq it saw misses nothing and gets no duplicate.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Literal

from fastapi import WebSocket, WebSocketDisconnect
from pydantic import ValidationError

from src.core.logging import logger
from src.orchestra.core.types import TraceEvent
from src.orchestra.hub.auth import token_configured, token_matches
from src.orchestra.hub.composition import Hub
from src.orchestra.hub.schemas import AuthFrame, SubscribeFrame, TraceEventOut

AUTH_TIMEOUT_SECONDS = 5.0
CLOSE_BAD_FRAME = 4400
CLOSE_UNAUTHORIZED = 4401
CLOSE_TOKEN_NOT_CONFIGURED = 4503
BATCH = 500


class _BadFrame(Exception):  # noqa: N818
    """A frame that is not one JSON text message of the expected shape."""


async def _receive_frame(websocket: WebSocket, timeout: float | None) -> Any:
    """The next text frame parsed as JSON; _BadFrame for anything else.

    WebSocketDisconnect on a disconnect, TimeoutError after `timeout`.
    """
    message = await asyncio.wait_for(websocket.receive(), timeout)
    if message["type"] == "websocket.disconnect":
        raise WebSocketDisconnect(message.get("code", 1000))
    text = message.get("text")
    if not isinstance(text, str):
        raise _BadFrame
    try:
        return json.loads(text)
    except (ValueError, RecursionError) as exc:  # deep nesting recurses
        raise _BadFrame from exc


async def _reject(
    websocket: WebSocket, code: int, stage: Literal["auth", "subscribe"]
) -> None:
    logger.info("orchestra.stream_rejected", stage=stage, code=code)
    await websocket.close(code=code)


async def _authenticate(websocket: WebSocket, hub: Hub) -> bool:
    if not token_configured(hub.settings):
        await _reject(websocket, CLOSE_TOKEN_NOT_CONFIGURED, "auth")
        return False
    try:
        raw = await _receive_frame(websocket, AUTH_TIMEOUT_SECONDS)
        frame: AuthFrame | None = AuthFrame.model_validate(raw)
    except (TimeoutError, _BadFrame, ValidationError):
        frame = None
    if frame is None or not token_matches(hub.settings, frame.token):
        await _reject(websocket, CLOSE_UNAUTHORIZED, "auth")
        return False
    return True


def _since(hub: Hub, after_seq: int) -> list[TraceEvent]:
    with hub.read_only() as uow:  # never queues behind writers
        return uow.trace.since(after_seq, BATCH)


async def _client_left(websocket: WebSocket, timeout: float) -> bool:
    """Wait up to `timeout` for the client; True if it disconnected.

    Frames other than a disconnect are ignored.
    """
    try:
        message = await asyncio.wait_for(websocket.receive(), timeout)
    except TimeoutError:
        return False
    return bool(message["type"] == "websocket.disconnect")


async def serve_stream(websocket: WebSocket, hub: Hub) -> None:
    await websocket.accept()
    try:
        if not await _authenticate(websocket, hub):
            return
        try:
            raw = await _receive_frame(websocket, None)
            subscribe = SubscribeFrame.model_validate(raw)
        except (_BadFrame, ValidationError):
            await _reject(websocket, CLOSE_BAD_FRAME, "subscribe")
            return
        last = subscribe.after_seq
        while True:
            events = await asyncio.to_thread(_since, hub, last)
            for event in events:
                out = TraceEventOut.from_event(event).model_dump(mode="json")
                await websocket.send_json({"type": "event", **out})
                last = event.seq
            if len(events) < BATCH and await _client_left(
                websocket, hub.settings.WS_POLL_SECONDS
            ):
                return
    except WebSocketDisconnect:
        return
    except Exception:
        logger.exception("orchestra.stream_failed")
        raise
