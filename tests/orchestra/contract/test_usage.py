"""UsageLedger contract."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from src.orchestra.core import ports
from src.orchestra.core.types import Usage
from tests.orchestra import T0
from tests.orchestra.contract.conftest import Adapters


def test_satisfies_port(adapters: Adapters) -> None:
    assert isinstance(adapters.usage, ports.UsageLedger)


def test_usage_ledger_sums_per_service_per_day(adapters: Adapters) -> None:
    ledger = adapters.usage
    ledger.record("svc", Usage(input_tokens=10, cost_usd=0.5), T0)
    ledger.record("svc", Usage(input_tokens=5, cost_usd=0.25), T0 + timedelta(hours=1))
    ledger.record("svc", Usage(input_tokens=7), T0 + timedelta(days=1))
    assert ledger.total_for_day("svc", date(2026, 1, 1)) == Usage(
        input_tokens=15, cost_usd=0.75
    )
    assert ledger.total_for_day("svc", date(2026, 1, 2)).input_tokens == 7
    assert ledger.total_for_day("other", date(2026, 1, 1)) == Usage()


def test_usage_total_for_day_uses_utc_day(adapters: Adapters) -> None:
    ledger = adapters.usage
    istanbul = timezone(timedelta(hours=3))
    # 01:30 on Jan 2 in UTC+3 is 22:30 on Jan 1 UTC.
    ledger.record(
        "svc",
        Usage(input_tokens=1, output_tokens=2, cache_tokens=3, model="m"),
        datetime(2026, 1, 2, 1, 30, tzinfo=istanbul),
    )
    ledger.record("svc", Usage(output_tokens=4, model="n"), T0)
    assert ledger.total_for_day("svc", date(2026, 1, 1)) == Usage(
        input_tokens=1, output_tokens=6, cache_tokens=3, model="m"
    )
    assert ledger.total_for_day("svc", date(2026, 1, 2)) == Usage()
