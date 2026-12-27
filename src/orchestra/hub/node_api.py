"""Node-facing API, mounted at ``/api/orchestra/node``.

Every route depends on the node token (``node_auth.py``) and acts only within
the authenticated node's scope:

- a request whose target service is on another node is answered 404
  ``unknown_request`` (its existence is not revealed); ``GET /requests/{id}``
  also shows requests *sent* by the node's services;
- speaking as a service of another node (``submit`` from, ``decisions``,
  ``contracts`` proposer, ``endorse``, ``docs``, ``external``, heartbeat
  sessions, or a decision ``scope`` naming another node's service) is 403
  ``foreign_service``.

Scope checks run inside the call's unit of work, so a refused call changes
no row and no trace. Each call is one unit of work: mutations on the write
path, reads on the read path; errors are mapped by the operator API's
:class:`OrchestraRoute`. Memory ingest (replies, decisions, agreed contracts)
runs after the write unit of work (``ingest.py``) and never fails the call.
Request and reply bodies appear only in JSON bodies, never in URLs or logs.

Resume refs (ruling R1): ``action-approval`` stores the node's runtime
``session_ref`` on the service's AgentSession row with ``request_id`` set to
the request; ``claim`` returns it as ``resume_session_ref`` when that
request is claimed again. ``escalate`` records its ``session_ref`` with
``request_id=None``: traceable, but never resumed, because the escalated
request comes back as a fresh read-only planning run.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
from dataclasses import replace
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, Response

from src.orchestra.core.commands import (
    has_shell_metachar,
    matches_any,
    normalize_command,
)
from src.orchestra.core.types import (
    AgentSession,
    AgentSessionState,
    NodeName,
    OrchestraError,
    PlanStep,
    Request,
    RequestId,
    RequestStatus,
    Service,
    ServiceName,
    Usage,
)
from src.orchestra.hub.api import OrchestraRoute, search_memory
from src.orchestra.hub.auth import ApiError
from src.orchestra.hub.composition import Hub, UnitOfWork
from src.orchestra.hub.ingest import (
    ingest_contract_if_agreed,
    ingest_decision,
    ingest_doc,
    ingest_reply,
)
from src.orchestra.hub.node_auth import (
    FOREIGN_SERVICE,
    current_node,
    make_require_node,
)
from src.orchestra.hub.node_claims import claim_once
from src.orchestra.hub.node_schemas import (
    ActionApprovalIn,
    AgentSessionIn,
    AuthorizeIn,
    AuthorizeOut,
    ChunksOut,
    ClaimIn,
    CompleteIn,
    ContractProposeIn,
    DocIn,
    EndorseIn,
    EscalateIn,
    ExternalIn,
    FailIn,
    HeartbeatIn,
    NodeDecisionIn,
    NodeRequestOut,
    NodeServiceOut,
    OkOut,
    PlanIn,
    SubmitIn,
    UsageIn,
    WorktreeNoticeIn,
)
from src.orchestra.hub.queue_waiter import POLL_SECONDS, QueueWaiter
from src.orchestra.hub.schemas import (
    ContractOut,
    DecisionOut,
    MemorySearchIn,
    MemorySearchOut,
    ReplyOut,
    RequestOut,
)

NodeDep = Annotated[NodeName, Depends(current_node)]
UNKNOWN_REQUEST = "unknown_request"
UNKNOWN_RUNTIME = "unknown"
# A stored resume ref is kept by heartbeats while its request still waits.
_RESUMABLE = (RequestStatus.AWAITING_APPROVAL, RequestStatus.QUEUED)


def _on_automatic_list(hub: Hub, req: Request, target: str) -> bool:
    """The hub's own verdict (never the node's) that `target` is on the
    target service's ``automatic_actions``: whole-string, case-sensitive
    fnmatch on the whitespace-normalised command; a command with shell
    metacharacters is never listed (``core/commands.py``)."""
    if has_shell_metachar(target):
        return False
    globs = hub.config_view.service_commands(req.to_service).automatic
    return matches_any(globs, normalize_command(target))


# -- scope -----------------------------------------------------------------------


def own_service(uow: UnitOfWork, node: NodeName, name: ServiceName) -> Service:
    """`name` if it is registered on `node`; 403 otherwise (unknown too)."""
    service = uow.registry.get(name)
    if service is None or service.node != node:
        raise ApiError(403, FOREIGN_SERVICE)
    return service


def _on_node(uow: UnitOfWork, node: NodeName, name: ServiceName) -> bool:
    service = uow.registry.get(name)
    return service is not None and service.node == node


def own_request(uow: UnitOfWork, node: NodeName, req_id: RequestId) -> Request:
    """A request whose target service runs on `node`; 404 otherwise."""
    req = uow.requests.get(req_id)
    if req is None or not _on_node(uow, node, req.to_service):
        raise OrchestraError(UNKNOWN_REQUEST)
    return req


def visible_request(uow: UnitOfWork, node: NodeName, req_id: RequestId) -> Request:
    """A request sent to or by a service on `node`; 404 otherwise."""
    req = uow.requests.get(req_id)
    if req is None or not (
        _on_node(uow, node, req.to_service) or _on_node(uow, node, req.from_service)
    ):
        raise OrchestraError(UNKNOWN_REQUEST)
    return req


# -- agent sessions ----------------------------------------------------------------


def _pending(uow: UnitOfWork, stored: AgentSession | None) -> AgentSession | None:
    """`stored` if it holds a resume ref whose request still waits to be
    claimed again (AWAITING_APPROVAL or QUEUED), else None."""
    if stored is None or stored.request_id is None:
        return None
    waiting = uow.requests.get(stored.request_id)
    if waiting is None or waiting.status not in _RESUMABLE:
        return None
    return stored


def record_session(
    uow: UnitOfWork,
    *,
    service: ServiceName,
    node: NodeName,
    session_ref: str,
    request_id: RequestId | None,
    now: datetime,
) -> None:
    """Store the run's session on the service's row (see module docstring).

    The row holds one session per service. If it already holds a pending
    resume ref of a *different* request (that request still waits to be
    claimed again), that ref is kept: overwriting it would make request A
    lose its resume. The new ref is then only traced
    (``agent_session.not_stored``) and request B, if it is an action
    approval, restarts with a fresh session when claimed again.
    """
    stored = uow.sessions.get(service)
    pending = _pending(uow, stored)
    if pending is not None and pending.request_id != request_id:
        uow.trace.append(
            "agent_session.not_stored",
            (service,) if request_id is None else (service, request_id),
            {
                "service": service,
                "request_id": request_id,
                "session_ref": session_ref,
                "kept_request_id": pending.request_id,
            },
            now,
        )
        return
    same = stored is not None and stored.session_ref == session_ref
    uow.sessions.upsert(
        AgentSession(
            service=service,
            node=node,
            runtime=UNKNOWN_RUNTIME if stored is None else stored.runtime,
            session_ref=session_ref,
            state=AgentSessionState.IDLE,
            started_at=stored.started_at if stored is not None and same else now,
            last_used_at=now,
            request_id=request_id,
        )
    )


def _beat_session(
    uow: UnitOfWork, node: NodeName, s: AgentSessionIn, now: datetime
) -> None:
    """Upsert a reported session, keeping a pending resume ref: while the
    request an action-approval named still waits, its session stays the one
    to resume."""
    stored = uow.sessions.get(s.service)
    pending = _pending(uow, stored)
    ref = s.session_ref if pending is None else pending.session_ref
    same = stored is not None and stored.session_ref == ref
    uow.sessions.upsert(
        AgentSession(
            service=s.service,
            node=node,
            runtime=s.runtime,
            session_ref=ref,
            state=s.state,
            started_at=stored.started_at if stored is not None and same else now,
            last_used_at=now,
            request_id=None if pending is None else pending.request_id,
        )
    )


def _usage(body: UsageIn | None) -> Usage | None:
    return None if body is None else body.to_usage()


# -- the router --------------------------------------------------------------------


def build_node_router(hub: Hub, waiter: QueueWaiter) -> APIRouter:
    digests = {n.name: hub.config_view.node_token_hash(n.name) for n in hub.nodes}
    api = APIRouter(
        route_class=OrchestraRoute,
        dependencies=[Depends(make_require_node(digests))],
    )

    # -- presence ----------------------------------------------------------------

    @api.post("/heartbeat", response_model=OkOut)
    def heartbeat(body: HeartbeatIn, node: NodeDep) -> OkOut:
        now = hub.clock.now()
        with hub.unit_of_work() as uow:
            for s in body.sessions:
                own_service(uow, node, s.service)
            current = uow.registry.get_node(node)
            if current is None:
                current = next(n for n in hub.nodes if n.name == node)
            uow.registry.upsert_node(
                replace(
                    current,
                    last_heartbeat=now,
                    capabilities=tuple(body.capabilities),
                )
            )
            for s in body.sessions:
                _beat_session(uow, node, s, now)
        return OkOut()

    # -- claiming (N7) -------------------------------------------------------------

    @api.post("/claim", response_model=None)
    async def claim(body: ClaimIn, node: NodeDep) -> Response:
        """Long poll: claim now, else wait on the node's queue event (or poll
        every POLL_SECONDS while the waiter is disconnected) and retry until
        `wait_seconds` pass; 204 if nothing came."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + body.wait_seconds
        event = waiter.event(node)
        while True:
            event.clear()  # before the check, so no wake-up is lost
            out = await run_in_threadpool(claim_once, hub, node)
            if out is not None:
                return JSONResponse(out.model_dump(mode="json", by_alias=True))
            remaining = deadline - loop.time()
            if remaining <= 0:
                return Response(status_code=204)
            timeout = remaining if waiter.connected else min(remaining, POLL_SECONDS)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(event.wait(), timeout)

    # -- reports on a claimed request ------------------------------------------------

    @api.post("/requests/{req_id}/lease", response_model=OkOut)
    def lease(req_id: str, node: NodeDep) -> OkOut:
        with hub.unit_of_work() as uow:
            own_request(uow, node, req_id)
            uow.orchestration.heartbeat(req_id)
        return OkOut()

    @api.post("/requests/{req_id}/plan", response_model=RequestOut)
    def attach_plan(req_id: str, body: PlanIn, node: NodeDep) -> RequestOut:
        steps = [PlanStep(s.category, s.target, s.detail) for s in body.steps]
        with hub.unit_of_work() as uow:
            own_request(uow, node, req_id)
            moved = uow.orchestration.attach_plan(
                req_id, steps, body.risk_notes, _usage(body.usage)
            )
        return RequestOut.from_request(moved)

    @api.post("/requests/{req_id}/authorize", response_model=AuthorizeOut)
    def authorize(req_id: str, body: AuthorizeIn, node: NodeDep) -> AuthorizeOut:
        with hub.unit_of_work() as uow:
            req = own_request(uow, node, req_id)
            check = uow.orchestration.authorize_action(
                req_id,
                body.category,
                body.target,
                automatic_allowed=_on_automatic_list(hub, req, body.target),
            )
        return AuthorizeOut(
            allowed=check.allowed, reason=str(check.reason), step_index=check.step_index
        )

    @api.post("/requests/{req_id}/action-approval", response_model=RequestOut)
    def action_approval(
        req_id: str, body: ActionApprovalIn, node: NodeDep
    ) -> RequestOut:
        with hub.unit_of_work() as uow:
            req = own_request(uow, node, req_id)
            moved = uow.orchestration.request_action_approval(
                req_id, body.step_index, _usage(body.usage)
            )
            record_session(
                uow,
                service=req.to_service,
                node=node,
                session_ref=body.session_ref,
                request_id=req_id,  # resumed when this request is claimed again
                now=hub.clock.now(),
            )
        return RequestOut.from_request(moved)

    @api.post("/requests/{req_id}/escalate", response_model=RequestOut)
    def escalate(req_id: str, body: EscalateIn, node: NodeDep) -> RequestOut:
        with hub.unit_of_work() as uow:
            req = own_request(uow, node, req_id)
            moved = uow.orchestration.escalate_to_plan(req_id, _usage(body.usage))
            record_session(
                uow,
                service=req.to_service,
                node=node,
                session_ref=body.session_ref,
                request_id=None,  # recorded for the trail, never resumed (R1)
                now=hub.clock.now(),
            )
        return RequestOut.from_request(moved)

    @api.post("/requests/{req_id}/complete", response_model=ReplyOut)
    def complete(
        req_id: str, body: CompleteIn, node: NodeDep, background: BackgroundTasks
    ) -> ReplyOut:
        with hub.unit_of_work() as uow:
            own_request(uow, node, req_id)
            reply = uow.orchestration.complete(
                req_id, body.body, body.usage.to_usage(), body.delivered_ref
            )
        background.add_task(ingest_reply, hub, req_id)
        return ReplyOut.from_reply(reply)

    @api.post("/requests/{req_id}/fail", response_model=RequestOut)
    def fail(req_id: str, body: FailIn, node: NodeDep) -> RequestOut:
        with hub.unit_of_work() as uow:
            own_request(uow, node, req_id)
            moved = uow.orchestration.fail(req_id, body.error, _usage(body.usage))
        return RequestOut.from_request(moved)

    # -- speaking as an own service ----------------------------------------------

    @api.post("/submit", response_model=RequestOut)
    def submit(body: SubmitIn, node: NodeDep) -> RequestOut:
        with hub.unit_of_work() as uow:
            own_service(uow, node, body.from_service)
            if body.parent_id is not None:
                parent = uow.requests.get(body.parent_id)
                if parent is None or not (
                    _on_node(uow, node, parent.to_service)
                    or _on_node(uow, node, parent.from_service)
                ):
                    raise OrchestraError("unknown_parent")  # as the core says
            req = uow.orchestration.submit(
                from_service=body.from_service,
                to_service=body.to_service,
                kind=body.kind,
                body=body.body,
                idempotency_key=body.idempotency_key,
                parent_id=body.parent_id,
            )
        return RequestOut.from_request(req)

    @api.get("/requests/{req_id}", response_model=NodeRequestOut)
    def get_request(req_id: str, node: NodeDep) -> NodeRequestOut:
        with hub.read_only() as uow:
            req = visible_request(uow, node, req_id)
            reply = uow.requests.get_reply(req_id)
        return NodeRequestOut(
            request=RequestOut.from_request(req),
            reply=None if reply is None else ReplyOut.from_reply(reply),
        )

    @api.get("/services", response_model=list[NodeServiceOut])
    def list_services(node: NodeDep) -> list[NodeServiceOut]:
        with hub.read_only() as uow:
            services = uow.registry.list()
        return [
            NodeServiceOut(
                name=s.name,
                node=s.node,
                description=s.description,
                policy=s.policy,
                path=s.path if s.node == node else None,
                docs=list(s.docs) if s.node == node else [],
            )
            for s in services
        ]

    @api.post("/memory/search", response_model=MemorySearchOut)
    def memory_search(body: MemorySearchIn, node: NodeDep) -> MemorySearchOut:
        return search_memory(hub, body)

    @api.post("/decisions", response_model=DecisionOut)
    def record_decision(
        body: NodeDecisionIn, node: NodeDep, background: BackgroundTasks
    ) -> DecisionOut:
        with hub.unit_of_work() as uow:
            own_service(uow, node, body.service)
            # A scope naming another node's service would land in that
            # service's claim context (decisions_for): refuse it. Scopes that
            # are not service names stay free text.
            scoped = uow.registry.get(body.scope)
            if scoped is not None and scoped.node != node:
                raise ApiError(403, FOREIGN_SERVICE)
            decision = uow.orchestration.record_decision(
                scope=body.scope, text=body.text, source=f"service:{body.service}"
            )
        background.add_task(ingest_decision, hub, decision, body.service)
        return DecisionOut.from_decision(decision)

    @api.post("/contracts", response_model=ContractOut)
    def propose_contract(body: ContractProposeIn, node: NodeDep) -> ContractOut:
        with hub.unit_of_work() as uow:
            own_service(uow, node, body.proposer)
            contract = uow.orchestration.propose_contract(
                name=body.name,
                parties=body.parties,
                text=body.text,
                proposer=body.proposer,
            )
        return ContractOut.from_contract(contract)

    @api.post("/contracts/{contract_id}/endorse", response_model=ContractOut)
    def endorse_contract(
        contract_id: str, body: EndorseIn, node: NodeDep, background: BackgroundTasks
    ) -> ContractOut:
        with hub.unit_of_work() as uow:
            own_service(uow, node, body.service)
            contract = uow.orchestration.endorse_contract(contract_id, body.service)
        background.add_task(ingest_contract_if_agreed, hub, contract_id)
        return ContractOut.from_contract(contract)

    @api.post("/docs", response_model=ChunksOut)
    def reindex_doc(body: DocIn, node: NodeDep) -> ChunksOut:
        with hub.read_only() as uow:
            own_service(uow, node, body.service)
        if hashlib.sha256(body.text.encode()).hexdigest() != body.sha256:
            raise OrchestraError("sha256_mismatch")
        chunks = ingest_doc(hub, body.service, body.path, body.text)
        if chunks is None:
            raise ApiError(503, "ingest_failed")
        return ChunksOut(chunks=chunks)

    @api.post("/external", response_model=OkOut)
    def external_message(body: ExternalIn, node: NodeDep) -> OkOut:
        payload: dict[str, object] = {
            "service": body.service,
            "target_label": body.target_label,
            "direction": body.direction,
            "at": body.at.isoformat(),
            "length": body.length,
            "sha256": body.sha256,
        }
        with hub.unit_of_work() as uow:
            own_service(uow, node, body.service)
            uow.trace.append(
                "external.message", (body.service,), payload, hub.clock.now()
            )
        return OkOut()

    @api.post("/worktree-notice", response_model=OkOut)
    def worktree_notice(body: WorktreeNoticeIn, node: NodeDep) -> OkOut:
        with hub.unit_of_work() as uow:
            own_request(uow, node, body.request_id)
            uow.trace.append(
                f"worktree.{body.kind}",
                (body.request_id,),
                {"request_id": body.request_id},
                hub.clock.now(),
            )
        return OkOut()

    return api
