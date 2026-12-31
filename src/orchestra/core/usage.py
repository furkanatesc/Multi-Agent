"""Usage pricing and per-billing-mode budget guard (stdlib + core only)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from types import MappingProxyType

from src.orchestra.core.types import BillingMode, RequestKind, RequestStatus, Usage


@dataclass(frozen=True)
class ModelPrice:
    input_per_mtok: float
    output_per_mtok: float
    cache_per_mtok: float


@dataclass(frozen=True)
class PriceTable:
    """Versioned per-model prices.

    Intentionally unhashable: `models` is a MappingProxyType (value equality kept).
    """

    version: str
    models: Mapping[str, ModelPrice]

    def __post_init__(self) -> None:
        # Keep frozen semantics: models is a read-only copy.
        object.__setattr__(self, "models", MappingProxyType(dict(self.models)))

    def price(self, usage: Usage) -> Usage:
        """Return `usage` with `cost_usd` computed; unknown model costs 0.0."""
        p = self.models.get(usage.model)
        if p is None:
            return replace(usage, cost_usd=0.0)
        cost = (
            usage.input_tokens * p.input_per_mtok
            + usage.output_tokens * p.output_per_mtok
            + usage.cache_tokens * p.cache_per_mtok
        ) / 1_000_000
        return replace(usage, cost_usd=round(cost, 6))


@dataclass(frozen=True)
class Budget:
    daily_tokens: int | None = None
    daily_usd: float | None = None
    per_request_tokens: int | None = None
    per_request_usd: float | None = None


@dataclass(frozen=True)
class RequestCap:
    """Per-request ceiling of the target node's billing mode (None: unlimited).
    `tokens` is compared with ``Usage.capped_tokens`` (input + output)."""

    tokens: int | None
    usd: float | None


@dataclass(frozen=True)
class BudgetCheck:
    over: bool
    reason: str


def check_budget(spent: Usage, budget: Budget, billing: BillingMode) -> BudgetCheck:
    """Compare spend against the cap of the node's billing mode only. A
    token cap counts ``Usage.capped_tokens`` (input + output, no cache)."""
    if billing is BillingMode.SUBSCRIPTION:
        cap = budget.daily_tokens
        if cap is not None and spent.capped_tokens >= cap:
            return BudgetCheck(True, "daily_token_cap")
    elif billing is BillingMode.API:
        usd = budget.daily_usd
        if usd is not None and spent.cost_usd >= usd:
            return BudgetCheck(True, "daily_usd_cap")
    else:
        return BudgetCheck(True, "unknown_billing_mode")  # fail closed
    return BudgetCheck(False, "")


def over_budget_status(kind: RequestKind) -> RequestStatus:
    """Status for a request that hit its cap (service sets reason `budget_exceeded`).

    Unknown kinds fail closed to REJECTED.
    """
    if kind in (RequestKind.CHANGE, RequestKind.HANDOFF):
        return RequestStatus.AWAITING_APPROVAL
    return RequestStatus.REJECTED
