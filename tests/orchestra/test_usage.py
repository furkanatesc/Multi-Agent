from __future__ import annotations

from typing import cast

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
        Usage(input_tokens=70, output_tokens=30, cache_tokens=10),
        Budget(daily_tokens=100),
        BillingMode.SUBSCRIPTION,
    )
    assert check.over
    assert check.reason == "daily_token_cap"


def test_token_cap_ignores_cache_tokens() -> None:
    spent = Usage(input_tokens=60, output_tokens=30, cache_tokens=900_000)
    assert spent.capped_tokens == 90
    assert spent.total_tokens == 900_090  # still recorded and shown
    check = check_budget(spent, Budget(daily_tokens=100), BillingMode.SUBSCRIPTION)
    assert not check.over


def test_over_budget_status_by_kind() -> None:
    assert over_budget_status(RequestKind.CHANGE) == RequestStatus.AWAITING_APPROVAL
    assert over_budget_status(RequestKind.HANDOFF) == RequestStatus.AWAITING_APPROVAL
    assert over_budget_status(RequestKind.ASK) == RequestStatus.REJECTED
    assert over_budget_status(RequestKind.NOTIFY) == RequestStatus.REJECTED


def test_price_table_is_unhashable() -> None:
    with pytest.raises(TypeError):
        hash(_table())


def test_price_cache_tokens() -> None:
    priced = _table().price(Usage(cache_tokens=1_000_000, model="m"))
    assert priced.cost_usd == 0.3


def test_price_rounds_to_six_decimals() -> None:
    # 1 token at $X per Mtok costs X * 1e-6, rounded to 6 decimals.
    one = Usage(input_tokens=1, model="m")
    exact = PriceTable(version="v", models={"m": ModelPrice(1.0, 0.0, 0.0)})
    rounds_down = PriceTable(version="v", models={"m": ModelPrice(1.4, 0.0, 0.0)})
    rounds_up = PriceTable(version="v", models={"m": ModelPrice(1.6, 0.0, 0.0)})
    assert exact.price(one).cost_usd == 0.000001
    assert rounds_down.price(one).cost_usd == 0.000001  # 1.4e-6
    assert rounds_up.price(one).cost_usd == 0.000002  # 1.6e-6


@pytest.mark.parametrize("billing", list(BillingMode))
def test_no_caps_never_over(billing: BillingMode) -> None:
    spent = Usage(input_tokens=10**9, cost_usd=10**6)
    assert not check_budget(spent, Budget(), billing).over


def test_api_without_usd_cap_not_over_even_with_large_spend() -> None:
    spent = Usage(cost_usd=10**6)
    assert not check_budget(spent, Budget(daily_tokens=1), BillingMode.API).over


def test_subscription_without_token_cap_not_over() -> None:
    spent = Usage(input_tokens=10**9)
    budget = Budget(daily_usd=1.0)
    assert not check_budget(spent, budget, BillingMode.SUBSCRIPTION).over


def test_unknown_billing_mode_fails_closed() -> None:
    bad = cast("BillingMode", "bogus")
    check = check_budget(Usage(), Budget(), bad)
    assert check.over
    assert check.reason == "unknown_billing_mode"


def test_over_budget_status_unknown_kind_fails_closed() -> None:
    assert over_budget_status(cast("RequestKind", "bogus")) == RequestStatus.REJECTED
