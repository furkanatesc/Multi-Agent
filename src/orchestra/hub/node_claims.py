"""Claiming for nodes: the idle check, the claim and the ``ClaimOut`` it returns.

``claim_once`` first asks the read path whether the node has anything
claimable, so an idle node never takes the trace lock. Only then does a write
unit of work claim and build everything in ``ClaimOut`` that needs no
embedding (one consistent snapshot; a failure rolls the claim back). Memory
hits are searched afterwards on the read path, because searching embeds the
query and embedding never runs inside a write unit of work; a failed search
only leaves ``context.memory`` empty.

Context bounds: the thread holds up to ``THREAD_LIMIT`` ancestors of the
claimed request (the ``parent_id`` chain, with their replies), memory the
top ``MEMORY_K`` hits,
contracts the last ``CONTRACTS_LIMIT`` binding (agreed) contracts of the
target service, decisions the last ``DECISIONS_LIMIT`` decisions scoped to it
or recorded by it.
"""

from __future__ import annotations

from src.core.logging import logger
from src.orchestra.core.policy import needs_approval
from src.orchestra.core.types import (
    MemoryScope,
    NodeName,
    Request,
    RequestStatus,
    UnknownService,
)
from src.orchestra.hub.composition import Hub, UnitOfWork
from src.orchestra.hub.node_schemas import (
    CapOut,
    ClaimContextOut,
    ClaimOut,
    ClaimServiceOut,
    ContractBriefOut,
    DecisionBriefOut,
    Profile,
    ServiceCommandsOut,
    ThreadItemOut,
)
from src.orchestra.hub.schemas import MemoryHitOut, PlanOut, RequestOut

THREAD_LIMIT = 10
MEMORY_K = 5
CONTRACTS_LIMIT = 10
DECISIONS_LIMIT = 10


def profile_of(req: Request) -> Profile:
    """§6.3: from the claimed request's status and kind, never from text."""
    if req.status is RequestStatus.PLANNING:
        return "plan"
    return "change" if needs_approval(req.kind) else "read"


def _thread(uow: UnitOfWork, req: Request) -> list[ThreadItemOut]:
    """The claimed request's ancestor chain (``parent_id`` upward, at most
    THREAD_LIMIT bounded lookups) with each ancestor's reply, oldest first.

    Only ancestors: a sibling exchange between other services of the same
    conversation never reaches this node's agent (no cross-node leak)."""
    chain: list[Request] = []
    parent_id = req.parent_id
    while parent_id is not None and len(chain) < THREAD_LIMIT:
        parent = uow.requests.get(parent_id)
        if parent is None:
            break
        chain.append(parent)
        parent_id = parent.parent_id
    items: list[ThreadItemOut] = []
    for r in reversed(chain):
        reply = uow.requests.get_reply(r.id)
        items.append(
            ThreadItemOut(
                from_service=r.from_service,
                to_service=r.to_service,
                body=r.body,
                reply=None if reply is None else reply.body,
            )
        )
    return items


def _resume_ref(uow: UnitOfWork, req: Request) -> str | None:
    """The session to resume: only the one an action-approval stored under
    ``(service, this request)`` (an escalation records its session under
    ``(service, None)``, which is never resumed)."""
    session = uow.sessions.get(req.to_service, req.id)
    if session is None or session.request_id != req.id:
        return None
    return session.session_ref


def build_claim(hub: Hub, uow: UnitOfWork, req: Request) -> ClaimOut:
    """Everything but memory hits, inside the claiming unit of work."""
    service = uow.registry.get(req.to_service)
    if service is None:
        raise UnknownService(req.to_service)
    commands = hub.config_view.service_commands(service.name)
    cap = uow.orchestration.request_cap(req.id)
    contracts = uow.orchestration.binding_contracts(service.name)[-CONTRACTS_LIMIT:]
    decisions = uow.queries.decisions_for(service.name, DECISIONS_LIMIT)
    return ClaimOut(
        request=RequestOut.from_request(req),
        plan=None if req.plan is None else PlanOut.from_plan(req.plan),
        profile=profile_of(req),
        service=ClaimServiceOut(
            name=service.name, path=service.path, policy=service.policy
        ),
        commands=ServiceCommandsOut(
            read=list(commands.read),
            actions={str(k): list(v) for k, v in commands.actions.items()},
            automatic=list(commands.automatic),
        ),
        cap=CapOut(tokens=cap.tokens, usd=cap.usd),
        context=ClaimContextOut(
            thread=_thread(uow, req),
            memory=[],
            contracts=[
                ContractBriefOut(name=c.name, text=c.text, status=str(c.status))
                for c in contracts
            ],
            decisions=[DecisionBriefOut(scope=d.scope, text=d.text) for d in decisions],
        ),
        resume_session_ref=_resume_ref(uow, req),
    )


def memory_hits(hub: Hub, req: Request) -> list[MemoryHitOut]:
    """Top hits for the request body; none for an excluded target service
    (its text stays out of the memory machinery) or when the search fails."""
    try:
        with hub.read_only() as uow:
            service = uow.registry.get(req.to_service)
            if service is None or service.memory is MemoryScope.EXCLUDE:
                return []
            hits = uow.memory.search(req.body, k=MEMORY_K)
    except Exception as exc:
        logger.warning("orchestra.claim_memory_failed", error=type(exc).__name__)
        return []
    return [MemoryHitOut.from_hit(h) for h in hits]


def claim_once(hub: Hub, node: NodeName) -> ClaimOut | None:
    """One claim attempt for `node`: None if nothing was claimable."""
    with hub.read_only() as uow:
        if not uow.queries.has_claimable(node):
            return None
    with hub.unit_of_work() as uow:
        req = uow.orchestration.claim(node)
        if req is None:
            return None  # only stale entries, or another claimer won
        out = build_claim(hub, uow, req)
    out.context.memory = memory_hits(hub, req)
    logger.info(
        "orchestra.node_claimed", node=node, request_id=req.id, profile=out.profile
    )
    return out
