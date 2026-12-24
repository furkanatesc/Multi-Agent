"""Production clock, id generator and the dashboard-inbox approval channel."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import uuid4

from src.core.logging import logger
from src.orchestra.core.types import Contract, Request


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class UuidIds:
    def new_id(self, prefix: str) -> str:
        return f"{prefix}_{uuid4().hex}"


class InboxApprovalChannel:
    """The dashboard inbox reads pending items from the requests and trace
    tables, so this only logs ids (never bodies or texts)."""

    def notify_pending(self, req: Request) -> None:
        logger.info(
            "orchestra.pending",
            request_id=req.id,
            to_service=req.to_service,
            status=str(req.status),
        )

    def notify_contract(self, contract: Contract) -> None:
        logger.info("orchestra.pending", contract_id=contract.id)


if TYPE_CHECKING:
    from src.orchestra.core import ports as _p

    def _conforms() -> tuple[_p.Clock, _p.IdGenerator, _p.ApprovalChannel]:
        return SystemClock(), UuidIds(), InboxApprovalChannel()
