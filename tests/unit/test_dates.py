#tests/unit/test_dates.py
"""Unit tests for the exchange-timezone run-date helpers.

``date`` is a trading day (reproducible, back-testable); ``datex`` is the run
day in the exchange's timezone. These tests pin the difference between the two
and the timezone each exchange resolves to. The source-agnostic adapter
conversions (``iso_date`` / ``millis_to_iso`` / ``date_window_kwargs``) also
live in this module and are covered at the bottom.
"""

from __future__ import annotations

from datetime import datetime, timezone

from darwin_calendar import exchange_timezone

from darwin_fetcher.dates import (
    date_window_kwargs,
    iso_date,
    last_trading_day,
    millis_to_iso,
    run_date,
    run_date_params,
)


def test_exchange_timezone_per_market():
    assert str(exchange_timezone("SSE")) == "Asia/Shanghai"
    assert str(exchange_timezone("HKEX")) == "Asia/Hong_Kong"
    assert str(exchange_timezone("NYSE")) == "America/New_York"


def test_exchange_timezone_falls_back_to_utc8():
    # A missing or unknown label must not raise: it degrades to the zone the
    # legacy millisecond helpers use.
    assert str(exchange_timezone(None)) == "UTC+08:00"
    assert str(exchange_timezone("NOT_A_MARKET")) == "UTC+08:00"


def test_run_date_follows_exchange_timezone():
    # 2026-12-04 20:00 UTC is 2026-12-05 in Shanghai and 2026-12-04 in New York.
    moment = datetime(2026, 12, 4, 20, 0, tzinfo=timezone.utc)
    assert run_date("SSE", now=moment) == "2026-12-05"
    assert run_date("HKEX", now=moment) == "2026-12-05"
    assert run_date("NYSE", now=moment) == "2026-12-04"


def test_run_date_params_shape():
    params = run_date_params("NYSE", day="2026-12-04")
    assert params["datex"] == "2026-12-04"
    assert params["datex_c"] == "20261204"
    # 2026-12-04 00:00 in New York == 05:00 UTC
    assert params["datex_ms"] == 1796360400000
    assert params["datex_ms_end"] == params["datex_ms"] + 86_399_999


def test_run_date_params_ms_is_exchange_local():
    # The same calendar day, different zones -> different epoch bounds.
    cn = run_date_params("SSE", day="2026-12-04")
    us = run_date_params("NYSE", day="2026-12-04")
    assert cn["datex_c"] == us["datex_c"]
    assert cn["datex_ms"] != us["datex_ms"]
    # Shanghai midnight happens 13 hours earlier in absolute UTC terms.
    assert us["datex_ms"] - cn["datex_ms"] == 13 * 3600 * 1000


def test_last_trading_day_is_exchange_aware():
    # 2026-12-04 19:30 Beijing time: the CN session is done, the US one is not.
    moment = datetime(2026, 12, 4, 11, 30, tzinfo=timezone.utc)
    assert last_trading_day(exchange="SSE", now=moment) == "2026-12-04"
    assert last_trading_day(exchange="NYSE", now=moment) == "2026-12-03"


def test_iso_date_expands_compact_and_passes_through():
    assert iso_date("20261204") == "2026-12-04"
    assert iso_date("2026-12-04") == "2026-12-04"
    # Non-8-digit / partial values are stringified unchanged.
    assert iso_date(2026) == "2026"
    assert iso_date("2026-12") == "2026-12"


def test_millis_to_iso_returns_utc_date_or_none():
    assert millis_to_iso(0) == "1970-01-01"
    # 2026-12-04 00:00 UTC
    assert millis_to_iso(1796342400000) == "2026-12-04"
    # Unparseable input degrades to None instead of raising.
    assert millis_to_iso("not-a-number") is None
    assert millis_to_iso(None) is None


def test_single_date_normalizer_is_the_library_one():
    """No local shell may shadow ``darwin_calendar.normalize_date``.

    ``dates`` used to re-export ``normalize_date_input`` as a *single-value*
    normalizer while darwin-calendar exports a different function under that
    name (a date-range resolver). Deleting the forwarding shell means the two
    semantics can never be confused again: one date -> ``normalize_date``,
    a range -> ``normalize_date_input``.
    """
    import darwin_calendar

    from darwin_fetcher import dates

    assert not hasattr(dates, "normalize_date_input")
    assert "normalize_date_input" not in dates.__all__
    # ...and the two library names really are different things.
    assert darwin_calendar.normalize_date_input is not darwin_calendar.normalize_date


def test_date_window_kwargs_maps_and_respects_explicit_sdk_keys():
    # Framework chunk keys land on the SDK's start/end; str dates pass through,
    # millisecond bounds are converted.
    mapped = date_window_kwargs({"start_date": "20261204", "until_ts_millis": 0})
    assert mapped == {"start": "20261204", "end": "1970-01-01"}
    # An explicit start/end wins over a chunk-derived value (setdefault).
    explicit = date_window_kwargs({"since_ts_millis": 0, "start": "keep"})
    assert explicit == {"start": "keep"}
    # A failed millisecond conversion is skipped, not written as None.
    assert date_window_kwargs({"since_ts_millis": "bad"}) == {}
