"""The ``orchestrator`` tools an agent gets inside a service folder (spec
§6.1). Pure: no MCP import. Every call goes through the node's
:class:`NodeTransport`; the request kind is fixed by the method, never by text.

Tool inputs are untrusted: service names are checked against the hub's
service list, texts are length-capped, and neither bodies nor tokens are ever
logged. Failures come back as short ``error: <code>`` strings.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import PurePath, PurePosixPath, PureWindowsPath
from typing import Any, Protocol

from src.orchestra.core.types import PlanStep, RequestKind, RequestStatus, StepCategory
from src.orchestra.node.models import ServiceInfo
from src.orchestra.node.ports import (
    HubConflict,
    HubError,
    HubRefused,
    HubUnavailable,
    NodeAuthError,
    NodeTransport,
)

MAX_TEXT = 20_000
POLL_INTERVAL = 2.0
POLL_TIMEOUT = 120.0
MAX_PLAN_STEPS = 50
SERVICES_TTL = 30.0
NOT_A_SERVICE = "not a registered service folder"

PlanSink = Callable[[tuple[PlanStep, ...], str], None]
_DONE = (RequestStatus.ANSWERED, RequestStatus.DELIVERED)
_DEAD = (RequestStatus.REJECTED, RequestStatus.FAILED, RequestStatus.EXPIRED)


def _err(code: str) -> str:
    return f"error: {code}"


class PlanRejected(ValueError):  # noqa: N818
    """A submitted plan the node refuses; ``code`` is the tool error text
    (e.g. ``target_outside_service: 2``), never step content."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _hub_error(exc: HubError) -> str:
    if isinstance(exc, (HubRefused, HubConflict)):
        return _err(exc.error)
    if isinstance(exc, NodeAuthError):
        return _err("node_unauthorized")
    if isinstance(exc, HubUnavailable):
        return _err("hub_unavailable")
    return _err("hub_error")


def resolve_service(
    cwd: str | PurePath,
    services: Sequence[ServiceInfo],
    *,
    windows: bool | None = None,
) -> str | None:
    """Name of the service on this node whose path is the longest ancestor of
    (or equal to) `cwd`; None if none. Path-part based, so ``C:\\svc`` never
    matches ``C:\\svc-other``. Case-insensitive on Windows."""
    if windows is None:
        windows = isinstance(PurePath(), PureWindowsPath)
    pure = PureWindowsPath if windows else PurePosixPath

    def parts(p: str | PurePath) -> tuple[str, ...]:
        raw = pure(str(p)).parts
        return tuple(x.casefold() for x in raw) if windows else tuple(raw)

    target = parts(cwd)
    best: tuple[int, str] | None = None
    for svc in services:
        if not svc.path:
            continue
        sp = parts(svc.path)
        if sp and target[: len(sp)] == sp and (best is None or len(sp) > best[0]):
            best = (len(sp), svc.name)
    return best[1] if best else None


# Salts the keys of calls without a parent request (standalone/user-scope
# mode): retries inside one MCP process still dedupe, but the same text in a
# later session (a new process) is a new request instead of a replay of the
# first one's answer forever.
_PROCESS_NONCE = secrets.token_hex(16)


def _scope(parent: str) -> str:
    return f"parent:{parent}" if parent else f"process:{_PROCESS_NONCE}"


def _fire_key(kind: str, from_service: str, to: str, body: str, parent: str) -> str:
    """sha256 of the JSON-encoded ``[kind, from, to, body, scope]`` (no
    ambiguous separators). `body` is the full request body (an ask's question
    *and* context). `scope` is the parent request, or without one the
    per-process nonce: the same call repeated under the same parent (or in
    the same process) dedupes to one request."""
    raw = json.dumps([kind, from_service, to, body, _scope(parent)], ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


FromService = str | Callable[[], str | None] | None


class OrchestratorTools:
    """`from_service` is fixed per instance (None: not in a registered
    service folder, every tool says so). `parent_id` is the request the agent
    is currently serving."""

    def __init__(
        self,
        transport: NodeTransport,
        from_service: FromService,
        parent_id: str | None = None,
        submit_plan_sink: PlanSink | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._t = transport
        self._from_src = from_service
        self._from: str | None = from_service if isinstance(from_service, str) else None
        self._svcs: list[ServiceInfo] | None = None
        self._svcs_at = 0.0
        self._parent = parent_id
        self._sink = submit_plan_sink
        self._clock = clock
        self._sleep = sleep

    @property
    def plan_enabled(self) -> bool:
        return self._sink is not None

    # -- helpers --

    def _services(self) -> list[ServiceInfo]:
        now = self._clock()
        if self._svcs is None or now - self._svcs_at >= SERVICES_TTL:
            self._svcs = self._t.services()
            self._svcs_at = now
        return self._svcs

    def _known(self) -> set[str]:
        return {s.name for s in self._services()}

    def _who(self) -> str | None:
        """Our service name, or an error/refusal string via ``_refusal``.
        Resolved lazily and retried while unresolved."""
        if self._from is None and callable(self._from_src):
            self._from = self._from_src()  # may raise HubError
        return self._from

    def _gate(self) -> str | None:
        """None if we may act, else the string every tool must return."""
        try:
            return None if self._who() is not None else NOT_A_SERVICE
        except HubError as exc:
            return _hub_error(exc)

    def _check_texts(self, *texts: str) -> str | None:
        for t in texts:
            if len(t) > MAX_TEXT:
                return _err("too_long")
            if not t.strip():
                return _err("empty")
        return None

    def _send(
        self, service: str, kind: RequestKind, body: str, key: Callable[[], str]
    ) -> Any:
        """RequestInfo, or an error string."""
        refused = self._gate()
        if refused:
            return refused
        bad = self._check_texts(body)
        if bad:
            return bad
        try:
            if service not in self._known():
                return _err("unknown_service")
            return self._t.submit(
                self._from or "", service, kind, body, key(), parent_id=self._parent
            )
        except HubError as exc:
            return _hub_error(exc)

    # -- tools --

    def list_services(self) -> str:
        refused = self._gate()
        if refused:
            return refused
        try:
            svcs = self._services()
        except HubError as exc:
            return _hub_error(exc)
        return "\n".join(f"{s.name} ({s.node}): {s.description}" for s in svcs)

    def ask(self, service: str, question: str, context: str = "") -> str:
        if not question.strip():
            return _err("empty")
        if len(context) > MAX_TEXT:
            return _err("too_long")
        body = question if not context.strip() else f"{question}\n\nContext:\n{context}"
        info = self._send(
            service,
            RequestKind.ASK,
            body,
            lambda: _fire_key(
                "ask", self._from or "", service, body, self._parent or ""
            ),
        )
        if isinstance(info, str):
            return info
        deadline = self._clock() + POLL_TIMEOUT
        while True:
            try:
                view = self._t.get_request(info.id)
            except HubError:
                return f"pending: {info.id}"
            status = view.request.status
            if status in _DONE:
                if view.reply_body is None:
                    return _err("no_reply")
                return view.reply_body
            if status in _DEAD:
                return _err(f"request_{status.value}")
            if self._clock() >= deadline:
                return f"pending: {info.id}"
            self._sleep(POLL_INTERVAL)

    def _fire(self, service: str, kind: RequestKind, body: str) -> str:
        info = self._send(
            service,
            kind,
            body,
            lambda: _fire_key(
                kind.value, self._from or "", service, body, self._parent or ""
            ),
        )
        if isinstance(info, str):
            return info
        return f"{info.id} {info.status.value}"

    def request_change(self, service: str, task: str, reason: str) -> str:
        bad = self._check_texts(task, reason)
        if bad:
            return bad
        return self._fire(service, RequestKind.CHANGE, f"{task}\n\nReason:\n{reason}")

    def notify(self, service: str, message: str) -> str:
        return self._fire(service, RequestKind.NOTIFY, message)

    def handoff(self, service: str, task: str, summary: str) -> str:
        bad = self._check_texts(task, summary)
        if bad:
            return bad
        return self._fire(
            service, RequestKind.HANDOFF, f"{task}\n\nSummary:\n{summary}"
        )

    def search_memory(self, query: str, service: str | None = None) -> str:
        refused = self._gate()
        if refused:
            return refused
        bad = self._check_texts(query)
        if bad:
            return bad
        try:
            if service is not None and service not in self._known():
                return _err("unknown_service")
            hits = self._t.search_memory(query, service=service)
        except HubError as exc:
            return _hub_error(exc)
        if not hits:
            return "no results"
        return "\n\n".join(
            f"[{h.service}/{h.kind}] {h.source_ref}\n{h.text}" for h in hits
        )

    def record_decision(self, scope: str, text: str) -> str:
        refused = self._gate()
        if refused:
            return refused
        bad = self._check_texts(scope, text)
        if bad:
            return bad
        try:
            d = self._t.record_decision(self._from or "", scope, text)
        except HubError as exc:
            return _hub_error(exc)
        return f"decision {d.id} recorded"

    def propose_contract(self, parties: Sequence[str], name: str, text: str) -> str:
        refused = self._gate()
        if refused:
            return refused
        bad = self._check_texts(name, text)
        if bad:
            return bad
        if not parties:
            return _err("empty")
        try:
            known = self._known()
            if any(p not in known for p in parties):
                return _err("unknown_service")
            c = self._t.propose_contract(self._from or "", name, list(parties), text)
        except HubError as exc:
            return _hub_error(exc)
        return f"contract {c.id} v{c.version} {c.status}"

    def submit_plan(
        self, steps: Sequence[Mapping[str, object]], risk_notes: str
    ) -> str:
        return submit_plan_to(self._sink, steps, risk_notes)


def parse_plan(
    steps: Sequence[Mapping[str, object]], risk_notes: str
) -> tuple[PlanStep, ...] | str:
    """The plan steps, or an ``error: <code>`` string. Inputs are untrusted."""
    if not steps:
        return _err("empty")
    if len(steps) > MAX_PLAN_STEPS:
        return _err("too_many_steps")
    if len(risk_notes) > MAX_TEXT:
        return _err("too_long")
    parsed: list[PlanStep] = []
    for s in steps:
        try:
            cat = StepCategory(str(s.get("category", "")))
        except ValueError:
            return _err("unknown_category")
        target = str(s.get("target", ""))
        detail = str(s.get("detail", ""))
        if not target.strip():
            return _err("empty_target")
        if len(target) > MAX_TEXT or len(detail) > MAX_TEXT:
            return _err("too_long")
        parsed.append(PlanStep(cat, target, detail))
    return tuple(parsed)


def submit_plan_to(
    sink: PlanSink | None, steps: Sequence[Mapping[str, object]], risk_notes: str
) -> str:
    """``submit_plan`` over `sink` (None: the tool is not available). The
    sink normalises the targets against the run's cwd
    (``gate.normalize_plan``) and raises :class:`PlanRejected` for a plan
    the gate could never authorise; that comes back as ``error: <code>``."""
    if sink is None:
        return _err("plan_not_available")
    parsed = parse_plan(steps, risk_notes)
    if isinstance(parsed, str):
        return parsed
    try:
        sink(parsed, risk_notes)
    except PlanRejected as rejected:
        return _err(rejected.code)
    except Exception as exc:  # noqa: BLE001 - class name only, never content
        return _err(f"plan_failed_{type(exc).__name__}")
    return f"plan submitted ({len(parsed)} steps)"


class ToolSurface(Protocol):
    """What the MCP servers expose: ``OrchestratorTools`` in-process, or
    ``relay.RelayTools`` in a run's stdio MCP server."""

    @property
    def plan_enabled(self) -> bool: ...

    def list_services(self) -> str: ...

    def ask(self, service: str, question: str, context: str = "") -> str: ...

    def request_change(self, service: str, task: str, reason: str) -> str: ...

    def notify(self, service: str, message: str) -> str: ...

    def handoff(self, service: str, task: str, summary: str) -> str: ...

    def search_memory(self, query: str, service: str | None = None) -> str: ...

    def record_decision(self, scope: str, text: str) -> str: ...

    def propose_contract(self, parties: Sequence[str], name: str, text: str) -> str: ...

    def submit_plan(
        self, steps: Sequence[Mapping[str, object]], risk_notes: str
    ) -> str: ...
