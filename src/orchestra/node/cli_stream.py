"""Robust reading of ``claude -p --output-format stream-json`` output.

Lines are length-capped (an oversized line is skipped to its newline and
counted as malformed); a line that is not a JSON object is counted and
skipped; unknown event types are ignored. Nothing read here is ever logged.

Usage: each ``assistant`` event carries the usage of its API message; one
message can arrive as several events with the same ``message.id``, so usage
is kept per id (last wins) and summed. The final ``result`` event's ``usage``
and ``total_cost_usd`` replace the running figures.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import replace
from typing import IO, Any

from src.orchestra.core.types import Usage
from src.orchestra.node.usage_map import estimate_cost_usd, to_usage

MAX_LINE_BYTES = 8 * 1024 * 1024
SESSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\[\]/-]{0,127}$")
OVERSIZED = b""  # put for a skipped oversized line (parses as malformed)


def read_lines(
    stream: IO[bytes], put: Callable[[bytes | None], None], max_line: int
) -> None:
    """Put every line of `stream` (b"" for an oversized one), then None."""
    try:
        while True:
            line = stream.readline(max_line + 1)
            if not line:
                break
            if len(line) > max_line and not line.endswith(b"\n"):
                while True:
                    rest = stream.readline(max_line + 1)
                    if not rest or rest.endswith(b"\n"):
                        break
                put(OVERSIZED)
                continue
            put(line)
    except (OSError, ValueError):
        pass
    finally:
        put(None)


def _int_usage(raw: object) -> dict[str, int]:
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items() if isinstance(k, str) and type(v) is int}


class StreamState:
    """What one run's stream said so far."""

    def __init__(self) -> None:
        self._usage: dict[str, dict[str, int]] = {}
        self._anon = 0
        self.model = ""
        self.session_id = ""
        self.result: dict[str, Any] | None = None
        self.malformed = 0
        self._tool_results: list[tuple[str, bool]] = []
        self.tool_ids: set[str] = set()  # tool_use / tool_result ids seen

    def feed(self, line: bytes) -> str | None:
        """Parse one line; the event type, or None if it was skipped."""
        try:
            doc = json.loads(line)
        except (ValueError, UnicodeDecodeError):
            self.malformed += 1
            return None
        if not isinstance(doc, dict) or not isinstance(doc.get("type"), str):
            self.malformed += 1
            return None
        kind: str = doc["type"]
        self._session(doc.get("session_id"))
        if kind == "system":
            self._model(doc.get("model"))
        elif kind == "assistant":
            if not self._assistant(doc.get("message")):
                self.malformed += 1
                return None
        elif kind == "user":
            self._user(doc.get("message"))
        elif kind == "result":
            self.result = doc
        return kind

    def _session(self, sid: object) -> None:
        if isinstance(sid, str) and SESSION_RE.match(sid):
            self.session_id = sid

    def _model(self, model: object) -> None:
        if isinstance(model, str) and _MODEL_RE.match(model):
            self.model = model

    def _assistant(self, msg: object) -> bool:
        if not isinstance(msg, dict):
            return False
        self._model(msg.get("model"))
        mid = msg.get("id")
        if not isinstance(mid, str) or not mid:
            self._anon += 1
            mid = f"\0anon{self._anon}"
        self._usage[mid] = _int_usage(msg.get("usage"))
        content = msg.get("content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    use_id = block.get("id")
                    if isinstance(use_id, str) and use_id:
                        self.tool_ids.add(use_id)
        return True

    def _user(self, msg: object) -> None:
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, list):
            return
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                use_id = block.get("tool_use_id")
                if isinstance(use_id, str) and use_id:
                    self.tool_ids.add(use_id)
                self._tool_results.append(
                    (
                        use_id if isinstance(use_id, str) else "",
                        block.get("is_error") is True,
                    )
                )

    def take_tool_results(self) -> list[tuple[str, bool]]:
        """``(tool_use_id, is_error)`` of the tool results since the last call."""
        out, self._tool_results = self._tool_results, []
        return out

    def cumulative(self) -> Usage:
        total = Usage(model=self.model)
        cost = 0.0
        for raw in self._usage.values():
            total = total + to_usage(raw, self.model)
            cost += estimate_cost_usd(raw, self.model)
        return replace(total, model=self.model, cost_usd=cost)

    def final_usage(self) -> Usage:
        """The ``result`` usage, unless the running sum is larger (never
        under-report spend: N8)."""
        running = self.cumulative()
        if self.result is None:
            return running
        return final_usage(
            self.result.get("usage"), self.result.get("total_cost_usd"), running
        )

    def result_text(self) -> str:
        text = self.result.get("result") if self.result else None
        return text if isinstance(text, str) else ""

    def result_is_error(self) -> bool:
        """``is_error`` decides (never ``subtype``); anything but False is an
        error."""
        return self.result is None or self.result.get("is_error") is not False


def valid_model(model: str) -> bool:
    return bool(_MODEL_RE.match(model))


def valid_session_ref(ref: str) -> bool:
    return bool(SESSION_RE.match(ref))


def final_usage(raw: object, cost: object, running: Usage) -> Usage:
    """`raw` result usage and `cost` (``total_cost_usd``) over the `running`
    figures: the larger token total wins, so spend is never under-reported."""
    usage = (
        to_usage(_int_usage(raw), running.model) if isinstance(raw, dict) else running
    )
    if usage.total_tokens < running.total_tokens:
        usage = running
    if isinstance(cost, bool) or not isinstance(cost, int | float) or cost < 0:
        cost = running.cost_usd
    return replace(usage, cost_usd=max(float(cost), running.cost_usd))
