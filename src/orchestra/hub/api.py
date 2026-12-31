"""Operator and dashboard API, mounted at ``/api/orchestra``.

Every HTTP route depends on the operator token (``auth.py``); the WebSocket
authenticates with its first frame (``stream.py``). The operator recorded on
approvals is always ``HubSettings.OPERATOR_NAME``, never a client value.
Each call is one unit of work: GETs and memory search use the read-only
path (``Hub.read_only``), every mutating route the write path
(``Hub.unit_of_work``). Errors are mapped in one place,
:class:`OrchestraRoute` (the node router reuses it), after the unit of work
has rolled back:

- ``UnknownService`` and ``OrchestraError("unknown_request" |
  "unknown_contract")`` -> 404;
- ``InvalidTransition``, ``ConcurrentUpdate`` and any other
  ``OrchestraError`` -> 409 ``{"error": str(exc)}``;
- a ``DBAPIError`` whose driver error is ``DeadlockDetected``,
  ``SerializationFailure`` or ``LockNotAvailable`` (``lock_timeout``) -> 409
  ``{"error": "retry"}``: nothing was written and the call can be repeated.
  Other database errors propagate (the hub engine hides their parameters).

``ConfigError`` never reaches a route: ``build_hub`` raises it at startup.
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

import psycopg.errors
from fastapi import APIRouter, BackgroundTasks, Depends, Query, WebSocket
from fastapi.routing import APIRoute
from sqlalchemy.exc import DBAPIError
from starlette.requests import Request as HttpRequest
from starlette.responses import JSONResponse, Response

from src.core.logging import logger
from src.orchestra.core.types import (
    MemoryScope,
    Node,
    OrchestraError,
    Policy,
    RequestStatus,
    Service,
    UnknownService,
)
from src.orchestra.hub.auth import ApiError, make_require_operator
from src.orchestra.hub.composition import Hub, UnitOfWork, db_error_name
from src.orchestra.hub.ingest import ingest_contract_if_agreed
from src.orchestra.hub.schemas import (
    ApprovalOut,
    CancelIn,
    ContractDecisionIn,
    ContractOut,
    DecisionIn,
    DecisionOut,
    EdgeOut,
    MemoryHitOut,
    MemorySearchIn,
    MemorySearchOut,
    NodeOut,
    NodeServicesOut,
    OverviewOut,
    PairUsageOut,
    PlanOut,
    ReplyOut,
    RequestDetailOut,
    RequestOut,
    ServiceDayUsageOut,
    ServiceOut,
    ServicePatch,
    TilesOut,
    TraceEventOut,
    UsageReportOut,
)
from src.orchestra.hub.stream import serve_stream

_NOT_FOUND = frozenset({"unknown_request", "unknown_contract"})


def _error_response(exc: ApiError | OrchestraError) -> JSONResponse:
    if isinstance(exc, ApiError):
        return JSONResponse({"error": exc.code}, exc.status, headers=exc.headers)
    if isinstance(exc, UnknownService):
        return JSONResponse({"error": "unknown_service"}, 404)
    status = 404 if str(exc) in _NOT_FOUND else 409
    return JSONResponse({"error": str(exc)}, status)


_RETRYABLE = (
    psycopg.errors.DeadlockDetected,
    psycopg.errors.SerializationFailure,
    psycopg.errors.LockNotAvailable,
)
RETRY = "retry"


class OrchestraRoute(APIRoute):
    """Maps auth, domain and retryable DB errors to JSON responses (the one
    error handler)."""

    def get_route_handler(
        self,
    ) -> Callable[[HttpRequest], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def handle(request: HttpRequest) -> Response:
            try:
                return await handler(request)
            except (ApiError, OrchestraError) as exc:
                return _error_response(exc)
            except DBAPIError as exc:
                if not isinstance(exc.orig, _RETRYABLE):
                    raise
                logger.warning("orchestra.retry", error=db_error_name(exc))
                return JSONResponse({"error": RETRY}, 409)

        return handle


def group_by_node(nodes: list[Node], services: list[Service]) -> list[NodeServicesOut]:
    """Registered nodes by name, then nodes only services name (``unknown``),
    so no service ever drops out of the overview."""
    known = {n.name for n in nodes}
    groups = [
        NodeServicesOut(
            name=n.name,
            status="registered",
            os=n.os,
            billing=str(n.billing),
            last_heartbeat=n.last_heartbeat,
            services=[ServiceOut.from_service(s) for s in services if s.node == n.name],
        )
        for n in sorted(nodes, key=lambda n: n.name)
    ]
    for name in sorted({s.node for s in services} - known):
        groups.append(
            NodeServicesOut(
                name=name,
                status="unknown",
                os=None,
                billing=None,
                last_heartbeat=None,
                services=[
                    ServiceOut.from_service(s) for s in services if s.node == name
                ],
            )
        )
    return groups


def apply_service_patch(
    uow: UnitOfWork,
    name: str,
    *,
    policy: Policy | None,
    memory: MemoryScope | None,
    operator: str,
    now: datetime,
) -> Service:
    """Change only the given toggles of service `name`, traced, inside the
    caller's write unit of work.

    The row is read FOR UPDATE, so a concurrent change to the other toggle
    is never overwritten, and the purge decision uses the stored value.
    """
    current = uow.registry.get_for_update(name)
    if current is None:
        raise UnknownService(name)
    updated = replace(
        current,
        policy=policy or current.policy,
        memory=memory or current.memory,
    )
    uow.registry.set_toggles(name, policy=policy, memory=memory)
    uow.trace.append(
        "service.updated",
        (name,),
        {
            "name": name,
            "policy": str(updated.policy),
            "memory": str(updated.memory),
            "operator": operator,
        },
        now,
    )
    if (
        updated.memory is MemoryScope.EXCLUDE
        and current.memory is not MemoryScope.EXCLUDE
    ):
        uow.memory.forget_service(name)
    return updated


def search_memory(hub: Hub, body: MemorySearchIn) -> MemorySearchOut:
    """Memory search on the read path (operator and node routes alike)."""
    with hub.read_only() as uow:
        hits = uow.memory.search(body.q, service=body.service, kind=body.kind, k=body.k)
    return MemorySearchOut(
        query=hub.redactor.redact(body.q).text,
        hits=[MemoryHitOut.from_hit(h) for h in hits],
    )


def build_orchestra_router(hub: Hub) -> APIRouter:
    settings = hub.settings
    operator = settings.OPERATOR_NAME
    api = APIRouter(
        route_class=OrchestraRoute,
        dependencies=[Depends(make_require_operator(settings))],
    )

    # -- services and nodes ----------------------------------------------------

    @api.get("/services", response_model=list[ServiceOut])
    def list_services() -> list[ServiceOut]:
        with hub.read_only() as uow:
            return [ServiceOut.from_service(s) for s in uow.registry.list()]

    @api.get("/nodes", response_model=list[NodeOut])
    def list_nodes() -> list[NodeOut]:
        with hub.read_only() as uow:
            return [NodeOut.from_node(n) for n in uow.queries.nodes()]

    @api.patch("/services/{name}", response_model=ServiceOut)
    def patch_service(name: str, body: ServicePatch) -> ServiceOut:
        with hub.unit_of_work() as uow:
            updated = apply_service_patch(
                uow,
                name,
                policy=body.policy,
                memory=body.memory,
                operator=operator,
                now=hub.clock.now(),
            )
            return ServiceOut.from_service(updated)

    # -- requests ---------------------------------------------------------------

    @api.get("/requests", response_model=list[RequestOut])
    def list_requests(
        status: RequestStatus | None = None,
        service: str | None = None,
        conversation_id: str | None = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ) -> list[RequestOut]:
        with hub.read_only() as uow:
            found = uow.queries.requests(
                status=status,
                service=service,
                conversation_id=conversation_id,
                limit=limit,
            )
            return [RequestOut.from_request(r) for r in found]

    @api.get("/requests/{req_id}", response_model=RequestDetailOut)
    def get_request(req_id: str) -> RequestDetailOut:
        with hub.read_only() as uow:
            req = uow.requests.get(req_id)
            if req is None:
                raise OrchestraError("unknown_request")
            reply = uow.requests.get_reply(req_id)
            return RequestDetailOut(
                request=RequestOut.from_request(req),
                plan=None if req.plan is None else PlanOut.from_plan(req.plan),
                reply=None if reply is None else ReplyOut.from_reply(reply),
                approvals=[
                    ApprovalOut.from_approval(a)
                    for a in uow.queries.approvals_for(req_id)
                ],
                trace=[TraceEventOut.from_event(e) for e in uow.trace.list(req_id)],
            )

    @api.post("/requests/{req_id}/decision", response_model=RequestOut)
    def decide_request(req_id: str, body: DecisionIn) -> RequestOut:
        with hub.unit_of_work() as uow:
            moved = uow.orchestration.decide(
                req_id,
                body.verdict,
                operator=operator,
                note=body.note,
                step_index=body.step_index,
            )
            return RequestOut.from_request(moved)

    @api.post("/requests/{req_id}/cancel", response_model=RequestOut)
    def cancel_request(req_id: str, body: CancelIn) -> RequestOut:
        with hub.unit_of_work() as uow:
            moved = uow.orchestration.cancel(req_id, operator=operator, note=body.note)
            return RequestOut.from_request(moved)

    # -- contracts and decisions ---------------------------------------------------

    @api.get("/contracts", response_model=list[ContractOut])
    def list_contracts(name: str | None = None) -> list[ContractOut]:
        with hub.read_only() as uow:
            return [ContractOut.from_contract(c) for c in uow.queries.contracts(name)]

    @api.post("/contracts/{contract_id}/decision", response_model=ContractOut)
    def decide_contract(
        contract_id: str, body: ContractDecisionIn, background: BackgroundTasks
    ) -> ContractOut:
        with hub.unit_of_work() as uow:
            moved = uow.orchestration.decide_contract(
                contract_id, body.verdict, operator=operator, note=body.note
            )
        # An agreed contract enters memory after the unit of work (it embeds).
        background.add_task(ingest_contract_if_agreed, hub, contract_id)
        return ContractOut.from_contract(moved)

    @api.get("/decisions", response_model=list[DecisionOut])
    def list_decisions(scope: str | None = None) -> list[DecisionOut]:
        with hub.read_only() as uow:
            return [DecisionOut.from_decision(d) for d in uow.queries.decisions(scope)]

    # -- dashboard aggregates ----------------------------------------------------------

    @api.get("/usage", response_model=UsageReportOut)
    def usage(days: Annotated[int, Query(ge=1, le=366)] = 7) -> UsageReportOut:
        """`days` UTC days ending today: per service per day, and per pair."""
        since = hub.clock.now().astimezone(UTC).date() - timedelta(days=days - 1)
        with hub.read_only() as uow:
            by_service = uow.queries.usage_by_service_day(since)
            by_pair = uow.queries.usage_by_pair(since)
        return UsageReportOut(
            days=days,
            since=since,
            by_service=[
                ServiceDayUsageOut(
                    service=row.service,
                    day=row.day,
                    input_tokens=row.usage.input_tokens,
                    output_tokens=row.usage.output_tokens,
                    cache_tokens=row.usage.cache_tokens,
                    total_tokens=row.usage.total_tokens,
                    cost_usd=row.usage.cost_usd,
                )
                for row in by_service
            ],
            by_pair=[
                PairUsageOut(
                    from_service=row.from_service,
                    to_service=row.to_service,
                    requests=row.requests,
                    total_tokens=row.usage.total_tokens,
                    cost_usd=row.usage.cost_usd,
                )
                for row in by_pair
            ],
        )

    @api.post("/memory/search", response_model=MemorySearchOut)
    def memory_search(body: MemorySearchIn) -> MemorySearchOut:
        return search_memory(hub, body)

    @api.get("/overview", response_model=OverviewOut)
    def overview() -> OverviewOut:
        now = hub.clock.now()
        with hub.read_only() as uow:
            tiles = uow.queries.tiles(now)
            edges = uow.queries.edges(now)
            nodes = uow.queries.nodes()
            services = uow.registry.list()
        return OverviewOut(
            tiles=TilesOut(
                requests_today=tiles.requests_today,
                awaiting_approval=tiles.awaiting_approval,
                cost_today_usd=tiles.cost_today_usd,
                failed_today=tiles.failed_today,
            ),
            edges=[
                EdgeOut(
                    from_service=e.from_service,
                    to_service=e.to_service,
                    count_24h=e.count,
                )
                for e in edges
            ],
            nodes=group_by_node(nodes, services),
        )

    # -- stream (authenticates with its first frame, not the header) -----------------

    router = APIRouter()
    router.include_router(api)

    @router.websocket("/stream")
    async def trace_stream(websocket: WebSocket) -> None:
        await serve_stream(websocket, hub)

    return router
