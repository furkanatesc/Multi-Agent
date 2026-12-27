"""The orchestrator tools of a run's stdio MCP server, relayed to the node
(ruling R8).

The agent's process tree (``claude``, every shell command it runs, and this
MCP server) never holds the node token. In run mode the MCP server therefore
has no ``NodeTransport``: :class:`RelayTransport` POSTs each tool call to the
run's loopback gate server (``/tool``, per-run key), which executes it on the
run's own ``OrchestratorTools`` inside the node process. The sender service
and the parent request are fixed there, by the node, not by anything the
agent's processes could change; only the eight tool calls (never
``authorize``, ``complete``, ``fail``, ...) can be relayed.

``submit_plan`` keeps its own wire contract (R5): validated here, then POSTed
to ``/plan``, where the gate server validates it again and normalises its
targets against the run's cwd. A 422 from ``/plan`` carries the refusal code
(``target_outside_service: <i>``, ...), which the tool returns to the agent.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit

import httpx

from src.orchestra.core.types import PlanStep
from src.orchestra.node.gate_protocol import (
    GATE_KEY_HEADER,
    GATE_PLAN_PATH,
    GATE_TOOL_PATH,
    RELAY_TIMEOUT_SECONDS,
    is_loopback_ip,
)
from src.orchestra.node.tools import PlanRejected, PlanSink, submit_plan_to


def _valid_gate_url(url: str) -> str | None:
    """`url` without a trailing slash if it is ``http://<loopback IP>:<port>``."""
    try:
        parts = urlsplit(url)
        host, port = parts.hostname or "", parts.port
    except ValueError:
        return None
    if (
        parts.scheme != "http"
        or port is None
        or not is_loopback_ip(host)
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
        or parts.username is not None
    ):
        return None
    return url.rstrip("/")


_MAX_CODE = 100


def _refusal_code(resp: httpx.Response) -> str:
    """The gate server's ``error`` code of a refused plan (bounded)."""
    try:
        doc = resp.json()
    except ValueError:
        return "plan_refused"
    code = doc.get("error") if isinstance(doc, dict) else None
    if not isinstance(code, str) or not code or len(code) > _MAX_CODE:
        return "plan_refused"
    return code


class RelayTransport:
    """POSTs relayed calls to the gate server; every failure is an
    ``error: <code>`` string (codes only, never bodies)."""

    def __init__(self, url: str, key: str, client: httpx.Client | None = None):
        self._base = _valid_gate_url(url)
        self._key = key
        self._client = client

    def __repr__(self) -> str:
        return "RelayTransport()"

    @property
    def usable(self) -> bool:
        return self._base is not None

    def _post(self, path: str, body: Mapping[str, Any]) -> httpx.Response:
        assert self._base is not None
        headers = {GATE_KEY_HEADER: self._key}
        url = self._base + path
        if self._client is not None:
            return self._client.post(
                url, json=body, headers=headers, timeout=RELAY_TIMEOUT_SECONDS
            )
        return httpx.post(
            url,
            json=body,
            headers=headers,
            timeout=RELAY_TIMEOUT_SECONDS,
            trust_env=False,
        )

    def call(self, tool: str, args: Mapping[str, object]) -> str:
        if self._base is None:
            return "error: gate_url_invalid"
        try:
            resp = self._post(GATE_TOOL_PATH, {"tool": tool, "args": dict(args)})
        except httpx.HTTPError as exc:
            return f"error: relay_{type(exc).__name__}"
        if resp.status_code != 200:
            return f"error: relay_{resp.status_code}"
        try:
            doc = resp.json()
        except ValueError:
            return "error: relay_bad_response"
        result = doc.get("result") if isinstance(doc, dict) else None
        return result if isinstance(result, str) else "error: relay_bad_response"

    def plan_sink(self) -> PlanSink | None:
        """A sink POSTing the plan to ``/plan`` (raises on a refusal); None if
        the gate URL is not usable."""
        if self._base is None:
            return None

        def sink(steps: tuple[PlanStep, ...], risk_notes: str) -> None:
            body = {
                "steps": [
                    {
                        "category": s.category.value,
                        "target": s.target,
                        "detail": s.detail,
                    }
                    for s in steps
                ],
                "risk_notes": risk_notes,
            }
            resp = self._post(GATE_PLAN_PATH, body)
            if resp.status_code == 422:
                raise PlanRejected(_refusal_code(resp))
            resp.raise_for_status()

        return sink


class RelayTools:
    """``ToolSurface`` over a :class:`RelayTransport`; ``submit_plan`` only
    when `plan` (the plan profile) and the gate URL is usable."""

    def __init__(self, relay: RelayTransport, *, plan: bool) -> None:
        self._relay = relay
        self._sink = relay.plan_sink() if plan else None

    @property
    def plan_enabled(self) -> bool:
        return self._sink is not None

    def list_services(self) -> str:
        return self._relay.call("list_services", {})

    def ask(self, service: str, question: str, context: str = "") -> str:
        args = {"service": service, "question": question, "context": context}
        return self._relay.call("ask", args)

    def request_change(self, service: str, task: str, reason: str) -> str:
        args = {"service": service, "task": task, "reason": reason}
        return self._relay.call("request_change", args)

    def notify(self, service: str, message: str) -> str:
        return self._relay.call("notify", {"service": service, "message": message})

    def handoff(self, service: str, task: str, summary: str) -> str:
        args = {"service": service, "task": task, "summary": summary}
        return self._relay.call("handoff", args)

    def search_memory(self, query: str, service: str | None = None) -> str:
        return self._relay.call("search_memory", {"query": query, "service": service})

    def record_decision(self, scope: str, text: str) -> str:
        return self._relay.call("record_decision", {"scope": scope, "text": text})

    def propose_contract(self, parties: Sequence[str], name: str, text: str) -> str:
        args = {"parties": list(parties), "name": name, "text": text}
        return self._relay.call("propose_contract", args)

    def submit_plan(
        self, steps: Sequence[Mapping[str, object]], risk_notes: str
    ) -> str:
        return submit_plan_to(self._sink, steps, risk_notes)
