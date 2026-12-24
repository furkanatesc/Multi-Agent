"""Pure mapping helpers of the Postgres adapters (no database needed)."""

from datetime import UTC, datetime, timedelta, timezone

import pytest

from src.orchestra.adapters.postgres._mapping import utc, utc_or_none


def test_utc_normalises_aware_datetimes() -> None:
    local = datetime(2026, 1, 1, 15, 0, tzinfo=timezone(timedelta(hours=3)))
    assert utc(local) == local
    assert utc(local).tzinfo is UTC
    assert utc_or_none(None) is None


def test_utc_rejects_naive_datetimes() -> None:
    with pytest.raises(ValueError):
        utc(datetime(2026, 1, 1))  # noqa: DTZ001
    with pytest.raises(ValueError):
        utc_or_none(datetime(2026, 1, 1))  # noqa: DTZ001
