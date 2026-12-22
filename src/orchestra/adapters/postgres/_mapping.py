"""Mapping helpers shared by the Postgres adapters."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from src.orchestra.core.types import Usage


def utc(value: datetime) -> datetime:
    """Normalise a timezone-aware datetime to UTC; ValueError if naive."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    return value.astimezone(UTC)


def utc_or_none(value: datetime | None) -> datetime | None:
    return None if value is None else utc(value)


def usage_to_json(u: Usage) -> dict[str, Any]:
    return {
        "input_tokens": u.input_tokens,
        "output_tokens": u.output_tokens,
        "cache_tokens": u.cache_tokens,
        "model": u.model,
        "cost_usd": u.cost_usd,
    }


def usage_from_json(d: Mapping[str, Any]) -> Usage:
    return Usage(
        input_tokens=int(d["input_tokens"]),
        output_tokens=int(d["output_tokens"]),
        cache_tokens=int(d["cache_tokens"]),
        model=str(d["model"]),
        cost_usd=float(d["cost_usd"]),
    )
