"""KnowledgeService: contracts and decisions (stdlib + core only)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace

from src.orchestra.core._request_rules import require_operator
from src.orchestra.core.ports import (
    ApprovalChannel,
    ApprovalStore,
    Clock,
    IdGenerator,
    KnowledgeRepository,
    ServiceRegistry,
    TraceStore,
)
from src.orchestra.core.types import (
    Approval,
    ApprovalSubject,
    Contract,
    ContractStatus,
    DecisionRecord,
    InvalidTransition,
    OrchestraError,
    RequestId,
    ServiceName,
    UnknownService,
    Verdict,
)

_C = ContractStatus


class KnowledgeService:
    """Cross-service contracts (operator-approved) and the decision log.

    Parties endorsing a contract never make it binding; only the operator's
    approval does. Persistent adapters must run each mutating method as one
    unit of work.
    """

    def __init__(
        self,
        *,
        registry: ServiceRegistry,
        knowledge: KnowledgeRepository,
        approval_store: ApprovalStore,
        trace: TraceStore,
        approvals: ApprovalChannel,
        clock: Clock,
        ids: IdGenerator,
    ) -> None:
        self._registry = registry
        self._knowledge = knowledge
        self._approval_store = approval_store
        self._trace = trace
        self._approvals = approvals
        self._clock = clock
        self._ids = ids

    def propose_contract(
        self,
        *,
        name: str,
        parties: Sequence[ServiceName],
        text: str,
        proposer: ServiceName,
        source_request_ids: Sequence[RequestId] = (),
    ) -> Contract:
        parties = tuple(dict.fromkeys(parties))
        if proposer not in parties:
            raise OrchestraError("not_a_party")
        if len(parties) < 2:
            raise OrchestraError("contract_needs_two_parties")
        for party in parties:
            if self._registry.get(party) is None:
                raise UnknownService(party)
        version = max((c.version for c in self._knowledge.contracts(name)), default=0)
        contract = Contract(
            id=self._ids.new_id("ctr"),
            name=name,
            parties=tuple(parties),
            text=text,
            version=version + 1,
            status=_C.PROPOSED,
            endorsed_by=frozenset({proposer}),
            source_request_ids=tuple(source_request_ids),
            created_at=self._clock.now(),
        )
        self._knowledge.add_contract(contract)
        self._approvals.notify_contract(contract)
        self._emit(
            "contract.proposed",
            contract,
            {
                "name": name,
                "version": contract.version,
                "proposer": proposer,
                "parties": tuple(contract.parties),
            },
        )
        return contract

    def endorse_contract(self, contract_id: str, service: ServiceName) -> Contract:
        contract = self._get(contract_id)
        if contract.status is not _C.PROPOSED:
            raise InvalidTransition(f"{contract.status} -> endorse")
        if service not in contract.parties:
            raise OrchestraError("not_a_party")
        moved = replace(contract, endorsed_by=contract.endorsed_by | {service})
        self._update(contract, moved)
        moved = self._bumped(moved)
        self._emit("contract.endorsed", moved, {"service": service})
        return moved

    def decide_contract(
        self, contract_id: str, verdict: Verdict, *, operator: str, note: str = ""
    ) -> Contract:
        require_operator(operator)
        contract = self._get(contract_id)
        if contract.status is not _C.PROPOSED:
            raise InvalidTransition(f"{contract.status} -> decide")
        if verdict is Verdict.APPROVE:
            status = _C.AGREED
        elif verdict is Verdict.REJECT:
            status = _C.SUPERSEDED
        else:
            raise OrchestraError("unknown_verdict")
        moved = replace(contract, status=status)
        self._update(contract, moved)
        moved = self._bumped(moved)
        if status is _C.AGREED:
            for old in self._knowledge.contracts(contract.name):
                if old.id != contract.id and old.status is _C.AGREED:
                    older = replace(old, status=_C.SUPERSEDED)
                    self._update(old, older)
                    self._emit("contract.superseded", older, {"by": contract.id})
        self._approval_store.add_approval(
            Approval(
                contract.id,
                ApprovalSubject.CONTRACT,
                verdict,
                note,
                self._clock.now(),
                operator,
            )
        )
        self._emit(
            "contract.decided",
            moved,
            {"verdict": str(verdict), "status": str(moved.status)},
        )
        return moved

    def binding_contracts(self, service: ServiceName) -> list[Contract]:
        return [
            c
            for c in self._knowledge.contracts()
            if c.status is _C.AGREED and service in c.parties
        ]

    def record_decision(self, *, scope: str, text: str, source: str) -> DecisionRecord:
        record = DecisionRecord(
            id=self._ids.new_id("dec"),
            scope=scope,
            text=text,
            source=source,
            created_at=self._clock.now(),
        )
        self._knowledge.add_decision(record)
        self._trace.append(
            "decision.recorded",
            (record.id,),
            {"scope": scope, "source": source},
            record.created_at,
        )
        return record

    def _update(self, read: Contract, moved: Contract) -> None:
        """Write `moved`, expecting the version `read` was loaded at."""
        self._knowledge.update_contract(moved, read.row_version)

    @staticmethod
    def _bumped(c: Contract) -> Contract:
        """`c` as stored after an update (every update increments row_version)."""
        return replace(c, row_version=c.row_version + 1)

    def _get(self, contract_id: str) -> Contract:
        contract = self._knowledge.get_contract(contract_id)
        if contract is None:
            raise OrchestraError("unknown_contract")
        return contract

    def _emit(
        self, type_: str, contract: Contract, payload: Mapping[str, object]
    ) -> None:
        self._trace.append(type_, (contract.id,), payload, self._clock.now())
