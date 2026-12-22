from __future__ import annotations

import pytest

from src.orchestra.core import (
    BillingMode,
    Budget,
    ModelPrice,
    PriceTable,
    RequestKind,
    RequestStatus,
    Usage,
    check_budget,
    over_budget_status,
)


def _table() -> PriceTable:
    return PriceTable(version="v1", models={"m": ModelPrice(3.0, 15.0, 0.3)})


def test_price_known_model() -> None:
    priced = _table().price(
        Usage(input_tokens=1_000_000, output_tokens=500_000, model="m")
    )
    assert priced.cost_usd == 10.5
    assert priced.input_tokens == 1_000_000


def test_price_unknown_model_is_zero_and_keeps_tokens() -> None:
    priced = _table().price(
        Usage(input_tokens=10, output_tokens=5, model="nope", cost_usd=7.0)
    )
    assert priced.cost_usd == 0.0
    assert priced.total_tokens == 15


def test_price_table_models_immutable() -> None:
    src = {"m": ModelPrice(1.0, 1.0, 1.0)}
    table = PriceTable(version="v", models=src)
    src["x"] = ModelPrice(2.0, 2.0, 2.0)
    assert "x" not in table.models
    with pytest.raises(TypeError):
        table.models["y"] = ModelPrice(1.0, 1.0, 1.0)  # type: ignore[index]


def test_subscription_ignores_usd_cap_uses_tokens() -> None:
    check = check_budget(
        Usage(input_tokens=5, cost_usd=999.0),
        Budget(daily_tokens=None, daily_usd=1.0),
        BillingMode.SUBSCRIPTION,
    )
    assert not check.over


def test_api_ignores_token_cap_uses_usd() -> None:
    spent = Usage(input_tokens=1_000, cost_usd=0.5)
    budget = Budget(daily_tokens=10, daily_usd=1.0)
    assert not check_budget(spent, budget, BillingMode.API).over
    over = check_budget(Usage(cost_usd=1.0), budget, BillingMode.API)
    assert over.over
    assert over.reason == "daily_usd_cap"


def test_cap_reached_at_equality() -> None:
    check = check_budget(
        Usage(input_tokens=60, output_tokens=30, cache_tokens=10),
        Budget(daily_tokens=100),
        BillingMode.SUBSCRIPTION,
    )
    assert check.over
    assert check.reason == "daily_token_cap"


def test_over_budget_status_by_kind() -> None:
    assert over_budget_status(RequestKind.CHANGE) == RequestStatus.AWAITING_APPROVAL
    assert over_budget_status(RequestKind.HANDOFF) == RequestStatus.AWAITING_APPROVAL
    assert over_budget_status(RequestKind.ASK) == RequestStatus.REJECTED
    assert over_budget_status(RequestKind.NOTIFY) == RequestStatus.REJECTED
