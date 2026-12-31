"""Memory ingest triggers: replies, decisions, agreed contracts and docs.

Every trigger has the same shape, so embedding never runs while a write unit
of work (and with it the trace lock) is held:

1. the read path (``Hub.read_only``: READ ONLY, no lock) loads the source and
   runs ``MemoryService.prepare_*``, which redacts, chunks and embeds;
2. a write unit of work (``Hub.unit_of_work``) runs ``MemoryService.store``,
   which re-checks the exclusion gate and writes in the same transaction, so
   a service switched to ``exclude`` in between is never stored.

A source excluded at prepare time is traced as ``memory.skipped`` in step 2.
An ingest failure is logged with its error class name only (never the text)
and reported as ``None``; it never fails the call that triggered it.
"""

from __future__ import annotations

from sqlalchemy.exc import DBAPIError

from src.core.logging import logger
from src.orchestra.core.memory import MemoryKind
from src.orchestra.core.types import ContractStatus, DecisionRecord, RequestId
from src.orchestra.hub.composition import Hub, db_error_name


def _failed(source: str, exc: Exception) -> None:
    error = db_error_name(exc) if isinstance(exc, DBAPIError) else type(exc).__name__
    logger.warning("orchestra.ingest_failed", source=source, error=error)


def ingest_reply(hub: Hub, req_id: RequestId) -> int | None:
    """Chunks stored for the request's Q/A pair; 0 if none; None on failure."""
    try:
        with hub.read_only() as uow:
            req = uow.requests.get(req_id)
            reply = uow.requests.get_reply(req_id)
            if req is None or reply is None:
                return 0
            prepared = uow.memory.prepare_reply(req, reply)
        with hub.unit_of_work() as uow:
            if prepared is None:
                return uow.memory.skip(req.to_service, MemoryKind.REPLY, req.id)
            return uow.memory.store(prepared)
    except Exception as exc:
        _failed("reply", exc)
        return None


def ingest_text(
    hub: Hub, service: str, kind: MemoryKind, source_ref: str, text: str
) -> int | None:
    """Re-index one source of `service`; None on failure."""
    try:
        with hub.read_only() as uow:
            prepared = uow.memory.prepare(service, kind, source_ref, text)
        with hub.unit_of_work() as uow:
            if prepared is None:
                return uow.memory.skip(service, kind, source_ref)
            return uow.memory.store(prepared)
    except Exception as exc:
        _failed(str(kind), exc)
        return None


def ingest_doc(hub: Hub, service: str, path: str, text: str) -> int | None:
    return ingest_text(hub, service, MemoryKind.DOC, path, text)


def ingest_decision(hub: Hub, decision: DecisionRecord, service: str) -> int | None:
    return ingest_text(hub, service, MemoryKind.DECISION, decision.id, decision.text)


def ingest_contract_if_agreed(hub: Hub, contract_id: str) -> int | None:
    """One copy per party, only while the contract is AGREED; None on failure."""
    try:
        with hub.read_only() as uow:
            contract = uow.queries.contract(contract_id)
            if contract is None or contract.status is not ContractStatus.AGREED:
                return 0
            prepared = uow.memory.prepare_contract(contract)
        with hub.unit_of_work() as uow:
            current = uow.queries.contract(contract_id)
            if current is None or current.status is not ContractStatus.AGREED:
                return 0  # superseded in between
            if not prepared:
                for party in contract.parties:
                    uow.memory.skip(party, MemoryKind.CONTRACT, contract.id)
                return 0
            return sum(uow.memory.store(p) for p in prepared)
    except Exception as exc:
        _failed("contract", exc)
        return None
