"""Claude usage dicts (CLI stream-json / Agent SDK) → :class:`Usage`.

``to_usage`` never prices: ``cost_usd`` is 0 because the hub prices tokens
itself. ``estimate_cost_usd`` is only the runtime's own running estimate for
the node-side USD cap (api billing, ports module docstring); it uses
deliberately high list prices per model family, so the cap trips early rather
than late, and is replaced by the CLI's ``total_cost_usd`` once a run ends.
"""

from __future__ import annotations

from collections.abc import Mapping

from src.orchestra.core.types import Usage

# USD per million tokens: (input, output, cache read, cache write). Unknown
# models get the most expensive tier (fail closed on the USD cap).
_TIERS: tuple[tuple[str, tuple[float, float, float, float]], ...] = (
    ("haiku", (1.0, 5.0, 0.1, 1.25)),
    ("sonnet", (3.0, 15.0, 0.3, 3.75)),
)
_TOP_TIER = (15.0, 75.0, 1.5, 18.75)


def _count(raw: Mapping[str, object], key: str) -> int:
    value = raw.get(key, 0)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def to_usage(raw_usage: Mapping[str, int], model: str) -> Usage:
    """``cache_tokens = cache_read_input_tokens + cache_creation_input_tokens``;
    missing (or non-integer, negative) keys count as 0; ``cost_usd = 0``."""
    raw: Mapping[str, object] = raw_usage
    return Usage(
        input_tokens=_count(raw, "input_tokens"),
        output_tokens=_count(raw, "output_tokens"),
        cache_tokens=_count(raw, "cache_read_input_tokens")
        + _count(raw, "cache_creation_input_tokens"),
        model=model,
        cost_usd=0.0,
    )


def estimate_cost_usd(raw_usage: Mapping[str, int], model: str) -> float:
    raw: Mapping[str, object] = raw_usage
    name = model.lower()
    rates = next((r for key, r in _TIERS if key in name), _TOP_TIER)
    tokens = (
        _count(raw, "input_tokens"),
        _count(raw, "output_tokens"),
        _count(raw, "cache_read_input_tokens"),
        _count(raw, "cache_creation_input_tokens"),
    )
    return sum(t * r for t, r in zip(tokens, rates, strict=True)) / 1_000_000
