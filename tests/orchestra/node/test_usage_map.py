from __future__ import annotations

from src.orchestra.core.types import Usage
from src.orchestra.node.usage_map import estimate_cost_usd, to_usage


def test_cache_tokens_are_summed() -> None:
    raw = {
        "input_tokens": 10,
        "output_tokens": 20,
        "cache_read_input_tokens": 300,
        "cache_creation_input_tokens": 40,
    }
    assert to_usage(raw, "claude-x") == Usage(10, 20, 340, "claude-x", 0.0)


def test_missing_keys_count_as_zero() -> None:
    assert to_usage({}, "m") == Usage(0, 0, 0, "m", 0.0)
    assert to_usage({"output_tokens": 5}, "") == Usage(0, 5, 0, "", 0.0)


def test_cost_is_zero_hub_prices_it() -> None:
    assert to_usage({"input_tokens": 10**6}, "claude-opus").cost_usd == 0.0


def test_bad_values_count_as_zero() -> None:
    raw = {"input_tokens": "x", "output_tokens": -3, "cache_read_input_tokens": True}
    assert to_usage(raw, "m") == Usage(0, 0, 0, "m", 0.0)  # type: ignore[arg-type]


def test_estimate_is_conservative_and_never_negative() -> None:
    raw = {"input_tokens": 1_000_000, "output_tokens": 1_000_000}
    assert estimate_cost_usd(raw, "claude-haiku") < estimate_cost_usd(raw, "unknown")
    assert estimate_cost_usd({}, "m") == 0.0
    assert estimate_cost_usd(raw, "claude-sonnet") > 0
