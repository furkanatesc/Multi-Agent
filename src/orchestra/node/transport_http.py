"""``NodeTransport`` over HTTP (httpx) against ``/api/orchestra/node``.

- Bearer token header on every call; the token lives in a ``SecretStr`` and
  never reaches a log, an exception message or a repr.
- Bodies travel only as JSON; URLs carry route names and request/contract
  ids (path-quoted), never data.
- 401 → :class:`NodeAuthError`; 409 → :class:`HubConflict` (``{"error":
  "retry"}`` is retried up to ``RETRIES`` times first: the hub rolled back a
  serialization failure, so a repeat is safe); other 4xx →
  :class:`HubRefused`; 5xx and every httpx error (connection, timeout,
  decoding, redirects) →
  :class:`HubUnavailable`; unreadable JSON → :class:`HubBadResponse`.
- Timeouts: ``DEFAULT_TIMEOUT``; the long-poll claim ``CLAIM_TIMEOUT``;
  ``authorize`` has a total budget of ``AUTHORIZE_BUDGET_SECONDS`` (4 s,
  retries included, below the 5 s hook budget): no attempt starts after it
  and a reply that arrives after it raises :class:`HubUnavailable`
  (``late_reply``), so the gate denies instead of using a stale verdict.
- ``trust_env=False``: no proxy from the environment ever sees the token.
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from types import MappingProxyType
from typing import Any, Literal, TypeVar
from urllib.parse import quote

import httpx

from src.orchestra.core.types import (
    PlanStep,
    Policy,
    RequestKind,
    RequestStatus,
    StepCategory,
    Usage,
)
from src.orchestra.node.gate_protocol import AUTHORIZE_BUDGET_SECONDS
from src.orchestra.node.models import (
    Authorization,
    Claim,
    ClaimContext,
    ClaimPlan,
    ClaimRequest,
    ClaimService,
    ContractBrief,
    ContractInfo,
    DecisionBrief,
    DecisionInfo,
    MemoryHit,
    RequestCap,
    RequestInfo,
    RequestView,
    ServiceCommands,
    ServiceInfo,
    SessionReport,
    ThreadItem,
)
from src.orchestra.node.ports import (
    HubBadResponse,
    HubConflict,
    HubRefused,
    HubUnavailable,
    NodeAuthError,
)
from src.orchestra.node.settings import NodeSettings

API_PREFIX = "/api/orchestra/node"
DEFAULT_TIMEOUT = 10.0
CLAIM_TIMEOUT = 30.0
RETRIES = 2
_PROFILES = ("read", "plan", "change")
_T = TypeVar("_T")


def _usage(u: Usage) -> dict[str, Any]:
    return {
        "input_tokens": u.input_tokens,
        "output_tokens": u.output_tokens,
        "cache_tokens": u.cache_tokens,
        "model": u.model,
    }


def _opt_usage(u: Usage | None) -> dict[str, Any] | None:
    return None if u is None else _usage(u)


def _rid(request_id: str) -> str:
    return quote(request_id, safe="")


def _error_code(resp: httpx.Response) -> str:
    """The hub's ``{"error": code}``; never pydantic's ``detail`` (it may
    echo body values)."""
    try:
        data = resp.json()
    except ValueError:
        return "unreadable"
    if isinstance(data, dict) and isinstance(data.get("error"), str):
        return str(data["error"])[:200]
    return "invalid_body" if resp.status_code == 422 else "no_code"


# -- JSON → node models -------------------------------------------------------------


def _request_info(d: Mapping[str, Any]) -> RequestInfo:
    return RequestInfo(
        id=str(d["id"]),
        from_service=str(d["from_service"]),
        to_service=str(d["to_service"]),
        kind=RequestKind(d["kind"]),
        status=RequestStatus(d["status"]),
        reason=str(d.get("reason", "")),
    )


def _hit(d: Mapping[str, Any]) -> MemoryHit:
    return MemoryHit(
        service=str(d["service"]),
        kind=str(d["kind"]),
        source_ref=str(d["source_ref"]),
        text=str(d["text"]),
        score=float(d["score"]),
    )


def _contract(d: Mapping[str, Any]) -> ContractInfo:
    return ContractInfo(
        id=str(d["id"]),
        name=str(d["name"]),
        parties=tuple(str(p) for p in d["parties"]),
        version=int(d["version"]),
        status=str(d["status"]),
    )


def parse_claim(d: Mapping[str, Any]) -> Claim:
    """A ``ClaimOut`` JSON object (aliases ``from``/``to`` in the thread)."""
    r = d["request"]
    plan = d.get("plan")
    ctx = d["context"]
    cmds = d["commands"]
    cap = d["cap"]
    profile = d["profile"]
    if profile not in _PROFILES:
        raise ValueError("unknown profile")
    return Claim(
        request=ClaimRequest(
            id=str(r["id"]),
            from_service=str(r["from_service"]),
            to_service=str(r["to_service"]),
            kind=RequestKind(r["kind"]),
            body=str(r["body"]),
            status=RequestStatus(r["status"]),
            conversation_id=str(r["conversation_id"]),
            parent_id=None if r.get("parent_id") is None else str(r["parent_id"]),
            depth=int(r.get("depth", 0)),
        ),
        profile=profile,
        service=ClaimService(
            name=str(d["service"]["name"]),
            path=str(d["service"]["path"]),
            policy=Policy(d["service"]["policy"]),
        ),
        commands=ServiceCommands(
            read=tuple(str(c) for c in cmds["read"]),
            actions=MappingProxyType(
                {
                    StepCategory(k): tuple(str(p) for p in v)
                    for k, v in cmds["actions"].items()
                }
            ),
            automatic=tuple(str(c) for c in cmds["automatic"]),
        ),
        cap=RequestCap(
            tokens=None if cap.get("tokens") is None else int(cap["tokens"]),
            usd=None if cap.get("usd") is None else float(cap["usd"]),
        ),
        context=ClaimContext(
            thread=tuple(
                ThreadItem(
                    from_service=str(t["from"]),
                    to_service=str(t["to"]),
                    body=str(t["body"]),
                    reply=None if t.get("reply") is None else str(t["reply"]),
                )
                for t in ctx["thread"]
            ),
            memory=tuple(_hit(h) for h in ctx["memory"]),
            contracts=tuple(
                ContractBrief(str(c["name"]), str(c["text"]), str(c["status"]))
                for c in ctx["contracts"]
            ),
            decisions=tuple(
                DecisionBrief(str(x["scope"]), str(x["text"])) for x in ctx["decisions"]
            ),
        ),
        plan=None
        if plan is None
        else ClaimPlan(
            steps=tuple(
                PlanStep(
                    StepCategory(s["category"]), str(s["target"]), str(s["detail"])
                )
                for s in plan["steps"]
            ),
            risk_notes=str(plan.get("risk_notes", "")),
        ),
        resume_session_ref=None
        if d.get("resume_session_ref") is None
        else str(d["resume_session_ref"]),
    )


# -- the adapter --------------------------------------------------------------------


class HttpNodeTransport:
    """The node's only way to the hub."""

    def __init__(
        self,
        settings: NodeSettings,
        client: httpx.Client | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._base = settings.HUB_URL.rstrip("/") + API_PREFIX
        self._token = settings.TOKEN
        self._client = client if client is not None else httpx.Client(trust_env=False)
        self._clock = clock

    def __repr__(self) -> str:
        return f"HttpNodeTransport({self._base!r})"

    def close(self) -> None:
        self._client.close()

    def _call(
        self,
        method: str,
        path: str,
        body: Mapping[str, Any] | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        budget: float | None = None,
    ) -> httpx.Response:
        """`budget`: total seconds for every attempt together (see module)."""
        headers = {"Authorization": f"Bearer {self._token.get_secret_value()}"}
        deadline = None if budget is None else self._clock() + budget
        for attempt in range(RETRIES + 1):
            per_attempt = timeout
            if deadline is not None:
                remaining = deadline - self._clock()
                if remaining <= 0:
                    raise HubUnavailable("budget_exhausted")
                per_attempt = min(timeout, remaining)
            try:
                resp = self._client.request(
                    method,
                    self._base + path,
                    json=body,
                    headers=headers,
                    timeout=per_attempt,
                )
            except httpx.HTTPError as exc:  # transport, decoding, redirects
                raise HubUnavailable(type(exc).__name__) from None
            if deadline is not None and self._clock() > deadline:
                raise HubUnavailable("late_reply")
            if resp.status_code < 400:
                return resp
            code = _error_code(resp)
            if resp.status_code == 409 and code == "retry" and attempt < RETRIES:
                continue
            break
        if resp.status_code == 401:
            raise NodeAuthError()
        if resp.status_code == 409:
            raise HubConflict(code)
        if resp.status_code >= 500:
            raise HubUnavailable(f"http_{resp.status_code}")
        raise HubRefused(resp.status_code, code)

    def _json(
        self,
        method: str,
        path: str,
        body: Mapping[str, Any] | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        budget: float | None = None,
    ) -> Any:
        resp = self._call(method, path, body, timeout, budget)
        try:
            return resp.json()
        except ValueError:
            raise HubBadResponse("unreadable_json") from None

    def _parsed(self, parse: Callable[[Any], _T], data: Any) -> _T:
        try:
            return parse(data)
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise HubBadResponse(f"bad_response:{type(exc).__name__}") from None

    # -- presence and claiming -----------------------------------------------------

    def heartbeat(
        self, capabilities: Sequence[str], sessions: Sequence[SessionReport]
    ) -> None:
        self._call(
            "POST",
            "/heartbeat",
            {
                "capabilities": list(capabilities),
                "sessions": [
                    {
                        "service": s.service,
                        "runtime": s.runtime,
                        "session_ref": s.session_ref,
                        "state": str(s.state),
                    }
                    for s in sessions
                ],
            },
        )

    def claim(self, wait: float) -> Claim | None:
        resp = self._call(
            "POST",
            "/claim",
            {"wait_seconds": wait},
            timeout=max(CLAIM_TIMEOUT, wait + DEFAULT_TIMEOUT),
        )
        if resp.status_code == 204:
            return None
        try:
            data = resp.json()
        except ValueError:
            raise HubBadResponse("unreadable_json") from None
        claim: Claim = self._parsed(parse_claim, data)
        return claim

    # -- reports on a claimed request ------------------------------------------------

    def lease(self, request_id: str) -> None:
        self._call("POST", f"/requests/{_rid(request_id)}/lease", {})

    def attach_plan(
        self,
        request_id: str,
        steps: Sequence[PlanStep],
        risk_notes: str,
        usage: Usage | None = None,
    ) -> None:
        self._call(
            "POST",
            f"/requests/{_rid(request_id)}/plan",
            {
                "steps": [
                    {
                        "category": str(s.category),
                        "target": s.target,
                        "detail": s.detail,
                    }
                    for s in steps
                ],
                "risk_notes": risk_notes,
                "usage": _opt_usage(usage),
            },
        )

    def authorize(
        self, request_id: str, category: StepCategory, target: str
    ) -> Authorization:
        data = self._json(
            "POST",
            f"/requests/{_rid(request_id)}/authorize",
            {"category": str(category), "target": target},
            budget=AUTHORIZE_BUDGET_SECONDS,
        )

        def parse(d: Any) -> Authorization:
            idx = d["step_index"]
            return Authorization(
                bool(d["allowed"]), str(d["reason"]), None if idx is None else int(idx)
            )

        auth: Authorization = self._parsed(parse, data)
        return auth

    def request_action_approval(
        self,
        request_id: str,
        step_index: int,
        session_ref: str,
        usage: Usage | None = None,
    ) -> None:
        self._call(
            "POST",
            f"/requests/{_rid(request_id)}/action-approval",
            {
                "step_index": step_index,
                "session_ref": session_ref,
                "usage": _opt_usage(usage),
            },
        )

    def escalate(
        self, request_id: str, session_ref: str, usage: Usage | None = None
    ) -> None:
        self._call(
            "POST",
            f"/requests/{_rid(request_id)}/escalate",
            {"session_ref": session_ref, "usage": _opt_usage(usage)},
        )

    def complete(
        self, request_id: str, body: str, usage: Usage, delivered_ref: str = ""
    ) -> None:
        self._call(
            "POST",
            f"/requests/{_rid(request_id)}/complete",
            {"body": body, "usage": _usage(usage), "delivered_ref": delivered_ref},
        )

    def fail(self, request_id: str, error: str, usage: Usage | None = None) -> None:
        self._call(
            "POST",
            f"/requests/{_rid(request_id)}/fail",
            {"error": error, "usage": _opt_usage(usage)},
        )

    # -- speaking as a service of this node ------------------------------------

    def submit(
        self,
        from_service: str,
        to_service: str,
        kind: RequestKind,
        body: str,
        idempotency_key: str,
        parent_id: str | None = None,
    ) -> RequestInfo:
        data = self._json(
            "POST",
            "/submit",
            {
                "from_service": from_service,
                "to_service": to_service,
                "kind": str(kind),
                "body": body,
                "idempotency_key": idempotency_key,
                "parent_id": parent_id,
            },
        )
        info: RequestInfo = self._parsed(_request_info, data)
        return info

    def get_request(self, request_id: str) -> RequestView:
        data = self._json("GET", f"/requests/{_rid(request_id)}")

        def parse(d: Any) -> RequestView:
            reply = d.get("reply")
            return RequestView(
                request=_request_info(d["request"]),
                reply_body=None if reply is None else str(reply["body"]),
                delivered_ref="" if reply is None else str(reply["delivered_ref"]),
            )

        view: RequestView = self._parsed(parse, data)
        return view

    def services(self) -> list[ServiceInfo]:
        data = self._json("GET", "/services")

        def parse(items: Any) -> list[ServiceInfo]:
            return [
                ServiceInfo(
                    name=str(s["name"]),
                    node=str(s["node"]),
                    description=str(s["description"]),
                    policy=Policy(s["policy"]),
                    path=None if s.get("path") is None else str(s["path"]),
                    docs=tuple(str(g) for g in s.get("docs") or ()),
                )
                for s in items
            ]

        out: list[ServiceInfo] = self._parsed(parse, data)
        return out

    def search_memory(
        self,
        query: str,
        service: str | None = None,
        kind: str | None = None,
        k: int = 5,
    ) -> list[MemoryHit]:
        body: dict[str, Any] = {"q": query, "k": k}
        if service is not None:
            body["service"] = service
        if kind is not None:
            body["kind"] = kind
        data = self._json("POST", "/memory/search", body)
        hits: list[MemoryHit] = self._parsed(
            lambda d: [_hit(h) for h in d["hits"]], data
        )
        return hits

    def record_decision(self, service: str, scope: str, text: str) -> DecisionInfo:
        data = self._json(
            "POST", "/decisions", {"service": service, "scope": scope, "text": text}
        )
        info: DecisionInfo = self._parsed(
            lambda d: DecisionInfo(str(d["id"]), str(d["scope"])), data
        )
        return info

    def propose_contract(
        self, proposer: str, name: str, parties: Sequence[str], text: str
    ) -> ContractInfo:
        data = self._json(
            "POST",
            "/contracts",
            {
                "proposer": proposer,
                "name": name,
                "parties": list(parties),
                "text": text,
            },
        )
        info: ContractInfo = self._parsed(_contract, data)
        return info

    def endorse_contract(self, contract_id: str, service: str) -> ContractInfo:
        data = self._json(
            "POST", f"/contracts/{_rid(contract_id)}/endorse", {"service": service}
        )
        info: ContractInfo = self._parsed(_contract, data)
        return info

    def post_doc(self, service: str, path: str, text: str) -> int:
        data = self._json(
            "POST",
            "/docs",
            {
                "service": service,
                "path": path,
                "sha256": hashlib.sha256(text.encode()).hexdigest(),
                "text": text,
            },
        )
        chunks: int = self._parsed(lambda d: int(d["chunks"]), data)
        return chunks

    def post_external(
        self,
        service: str,
        target_label: str,
        direction: str,
        at: datetime,
        length: int,
        sha256: str,
    ) -> None:
        self._call(
            "POST",
            "/external",
            {
                "service": service,
                "target_label": target_label,
                "direction": direction,
                "at": at.isoformat(),
                "length": length,
                "sha256": sha256,
            },
        )

    def post_worktree_notice(
        self, request_id: str, kind: Literal["warning", "removed"]
    ) -> None:
        self._call("POST", "/worktree-notice", {"request_id": request_id, "kind": kind})
