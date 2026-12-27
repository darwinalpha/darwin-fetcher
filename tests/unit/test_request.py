#tests/unit/test_request.py
"""Unit tests for date normalization and template rendering."""

from __future__ import annotations

import pytest

from darwin_fetcher.errors import ConfigError
from darwin_fetcher.request import (
    build_request,
    canonicalize_param_keys,
    compact_dates_in_params,
    ensure_datex_in_params,
    ensure_default_date_in_params,
    ensure_exclusive_end_in_params,
    ensure_year_month_in_params,
    normalize_dates_in_params,
    normalize_params,
    render_template,
)


def test_ensure_default_date_when_missing():
    # Only types that declare --date get the default trading day; an injected
    # download_date keeps the test deterministic.
    params = ensure_default_date_in_params(
        {"symbol": "AAPL"}, cli_args=["date"], download_date="2026-12-04"
    )
    assert params["date"] == "2026-12-04"
    assert params["symbol"] == "AAPL"


def test_ensure_default_date_skipped_when_type_has_no_date():
    # A type that never declares --date (snapshot/meta) must not grow one:
    # its path is keyed by {datex_c} instead.
    params = ensure_default_date_in_params(
        {"symbol": "AAPL"}, cli_args=["symbol"], download_date="2026-12-04"
    )
    assert "date" not in params


def test_ensure_default_date_keeps_explicit_date():
    params = ensure_default_date_in_params(
        {"date": "2026-11-27", "symbol": "AAPL"},
        cli_args=["date"],
        download_date="2026-12-04",
    )
    assert params["date"] == "2026-11-27"


def test_ensure_default_date_is_exchange_aware():
    # The US session of a calendar day is not finished when the CN one is, so
    # the two markets legitimately report different latest-available days.
    cn = ensure_default_date_in_params({}, cli_args=["date"], exchange="SSE")
    us = ensure_default_date_in_params({}, cli_args=["date"], exchange="NYSE")
    assert len(cn["date"]) == len(us["date"]) == 10
    assert cn["date"] >= us["date"]


def test_ensure_datex_in_params_is_exchange_aware():
    params = ensure_datex_in_params({}, exchange="SSE")
    assert set(params) == {"datex", "datex_c", "datex_ms", "datex_ms_end"}
    # The millisecond bounds differ even when the calendar day coincides:
    # SSE starts the day at UTC+8, NYSE at UTC-5.
    assert params["datex_ms_end"] - params["datex_ms"] == 86_399_999
    nyse = ensure_datex_in_params({}, exchange="NYSE")
    assert nyse["datex_ms"] != params["datex_ms"]
    assert nyse["datex_ms_end"] - nyse["datex_ms"] == 86_399_999


def test_ensure_datex_in_params_honours_env_override(monkeypatch):
    monkeypatch.setenv("DFX_DATEX", "2026-01-02")
    params = ensure_datex_in_params({}, exchange="NYSE")
    assert params["datex"] == "2026-01-02"
    assert params["datex_c"] == "20260102"


def test_ensure_datex_in_params_ignores_unusable_env_override(monkeypatch):
    # A malformed override must not break the unit: it falls back to the clock.
    monkeypatch.setenv("DFX_DATEX", "not-a-date")
    params = ensure_datex_in_params({}, exchange="NYSE")
    assert len(params["datex"]) == 10
    assert params["datex_c"].isdigit()


def test_normalize_dates():
    assert normalize_dates_in_params({"date": "20261127"})["date"] == "2026-11-27"


def test_normalize_all_dates_list_keys():
    params = normalize_dates_in_params(
        {
            "date": "20261127",
            "start_date": "20260101",
            "end_date": "20260131",
            "year": "2026",
            "month": "2026-11",
        }
    )
    assert params["date"] == "2026-11-27"
    assert params["start_date"] == "2026-01-01"
    assert params["end_date"] == "2026-01-31"
    assert params["year"] == "2026"  # partial dates kept verbatim
    assert params["month"] == "2026-11"


def test_derive_year_month():
    params = ensure_year_month_in_params({"date": "2026-11-27"})
    assert params["year"] == "2026"
    assert params["month"] == "2026-11"
    assert params["day"] == "27"


def test_derive_year_month_from_start_date():
    params = ensure_year_month_in_params({"start_date": "2026-01-01"})
    assert params["year"] == "2026"
    assert params["month"] == "2026-01"
    assert params["day"] == "01"


def test_compact_dates():
    params = compact_dates_in_params(
        {
            "date": "2026-11-27",
            "start_date": "2026-01-01",
            "end_date": "2026-01-31",
            "year": "2026",
        }
    )
    assert params["date_c"] == "20261127"
    assert params["start_date_c"] == "20260101"
    assert params["end_date_c"] == "20260131"
    assert params["year_c"] == "2026"


def test_compact_all_dates_list_keys():
    params = compact_dates_in_params(
        {"date": "2026-11-27", "year": "2026", "month": "2026-11", "start_date": "2026-01-01"}
    )
    assert params["date_c"] == "20261127"
    assert params["year_c"] == "2026"
    assert params["month_c"] == "202611"
    assert params["start_date_c"] == "20260101"


def test_canonicalize_param_keys():
    params = canonicalize_param_keys({"start-date": "2026-01-01", "end-date": "2026-01-31"})
    assert params == {"start_date": "2026-01-01", "end_date": "2026-01-31"}


def test_render_template_nested():
    result = render_template(
        {"date": "{date}", "nested": ["{year}"]},
        {"date": "2026-11-27", "year": "2026"},
    )
    assert result == {"date": "2026-11-27", "nested": ["2026"]}


def test_render_template_unresolved_raises():
    with pytest.raises(ConfigError):
        render_template("{missing}", {})


def test_ensure_exclusive_end():
    params = ensure_exclusive_end_in_params({"end_date": "2026-11-27"})
    assert params["end_date_next"] == "2026-11-28"
    # Month/year boundary rolls over correctly.
    assert ensure_exclusive_end_in_params({"end_date": "2026-12-31"})["end_date_next"] == "2027-01-01"
    # Non-date end values are left untouched without a derived key.
    assert "end_date_next" not in ensure_exclusive_end_in_params({"end_date": "latest"})


def test_build_request_exclusive_end_template():
    request = build_request(
        source="yfinance",
        type_config={"method": "download", "kwargs": {"start": "{start_date}", "end": "{end_date_next}"}},
        cli_args={"date": "2026-11-27"},
    )
    assert request.params == {"start": "2026-11-27", "end": "2026-11-28"}


def test_build_request_method_and_params():
    request = build_request(
        source="baostock",
        type_config={"method": "query_daily_history_k_AStock", "kwargs": {"date": "{date}"}},
        cli_args={"date": "2026-11-27", "dry-run": False},
        rate_limit={"interval": 6},
    )
    assert request.source == "baostock"
    assert request.method == "query_daily_history_k_AStock"
    assert request.params == {"date": "2026-11-27"}
    assert request.policies.rate_limit.interval_ms == 0  # page_interval defaults to 0


def test_build_request_maps_retry_knobs_to_the_policy():
    """Retry lives in this tier: the policy sees the error type and backs off.

    Re-running the unit from bash would multiply attempts and pay a fresh
    adapter login on every attempt.
    """
    request = build_request(
        source="baostock",
        type_config={"method": "m", "kwargs": {}},
        cli_args={"date": "2026-11-27"},
        rate_limit={
            "interval": 0.5,
            "max_retries": 5,
            "retry_interval": 2,
            "retry_backoff": 1.5,
        },
    )
    policy = request.policies.retry
    # max_retries=5 means 5 retries after the first -> 6 total attempts.
    assert policy.max_attempts == 6
    assert policy.base_delay_ms == 2000
    assert policy.backoff == 1.5
    # Pagination pacing is off unless page_interval is configured; unit-level
    # interval is applied once per unit by run_fetch.
    assert request.policies.rate_limit.interval_ms == 0


def test_build_request_maps_page_interval_and_keeps_resolved_rate_limit():
    """page_interval spaces calls within one unit; type block must not shadow
    the already-resolved four-level rate_limit chain passed by run_fetch."""
    request = build_request(
        source="ftshare",
        type_config={"method": "m", "kwargs": {}, "rate_limit": {"interval": 9}},
        cli_args={"date": "2026-11-27"},
        rate_limit={"interval": 0.3, "page_interval": 0.25, "max_retries": 4},
    )
    assert request.policies.rate_limit.interval_ms == 250
    assert request.policies.retry.max_attempts == 5


def test_build_request_renders_hist_params():
    request = build_request(
        source="baostock",
        type_config={
            "method": "query_history_k_data_plus",
            "kwargs": {
                "code": "{symbol}",
                "start_date": "{start_date}",
                "end_date": "{end_date}",
                "frequency": "d",
            },
        },
        cli_args={
            "symbol": "600000.SH",
            "start-date": "20260101",
            "end-date": "20260131",
        },
        rate_limit={"interval": 6},
    )
    assert request.params == {
        "code": "600000.SH",
        "start_date": "2026-01-01",
        "end_date": "2026-01-31",
        "frequency": "d",
    }


def test_ensure_millis_bounds():
    from darwin_fetcher.request import ensure_millis_in_params

    out = ensure_millis_in_params({"start_date": "2026-01-01", "end_date": "2026-01-31"})
    # UTC+8 midnight / end-of-day epoch milliseconds.
    assert out["start_date_ms"] == 1767196800000
    assert out["end_date_ms"] == 1769875199999


def test_ensure_millis_partial_dates_ignored():
    from darwin_fetcher.request import ensure_millis_in_params

    out = ensure_millis_in_params({"year": "2026"})
    assert "start_date_ms" not in out and "end_date_ms" not in out


def test_build_request_renders_millis_template():
    request = build_request(
        source="tickflow",
        type_config={
            "method": "klines.get",
            "kwargs": {
                "symbol": "{symbol}",
                "period": "1d",
                "start_time": "{start_date_ms}",
                "end_time": "{end_date_ms}",
            },
        },
        cli_args={"symbol": "00700.HK", "start-date": "2026-01-01", "end-date": "2026-01-31"},
    )
    # render_template produces strings (old-fetch parity); the tickflow SDK
    # accepts numeric-string millisecond bounds.
    assert int(request.params["start_time"]) == 1767196800000
    assert int(request.params["end_time"]) == 1769875199999


def test_normalize_params_is_the_single_chain_for_all_placeholders():
    # The whole ensure*/normalize*/expand* chain runs once, so every template
    # placeholder exists up front -- path templates ({source}/{type}/{date_c})
    # and SDK kwargs ({start_date_ms}/{end_date_next}) both resolve from the
    # same context. Nothing is deferred to the point of use.
    tc = {
        "exchange": "SSE",
        "cli_args": ["date", "symbol"],
        "kwargs": {"code": "{symbol}"},
        "path_dir": "{source}/{type}/{date_c}",
        "filename": "{symbol}",
    }
    params = normalize_params(
        {"date": "20261127", "symbol": "600000.SH"},
        type_config=tc,
        source="baostock",
        fetch_type="stock_daily",
    )
    # Path-side keys and request-side keys are present in one dict.
    assert params["source"] == "baostock"
    assert params["type"] == "stock_daily"
    assert params["date_c"] == "20261127"
    assert params["end_date_next"] == "2026-11-28"
    assert params["start_date_ms"] == 1795708800000
    assert params["datex_c"].isdigit()
    # Path templates render from it without an unresolved-placeholder error.
    assert render_template(tc["path_dir"], params) == "baostock/stock_daily/20261127"
    assert render_template(tc["filename"], params) == "600000.SH"


def test_normalize_params_source_type_overrides_cli_values():
    # {source}/{type} come from the caller, never from an arg of the same name.
    tc = {"exchange": "SSE", "cli_args": ["date"]}
    params = normalize_params(
        {"date": "20261127", "source": "spoofed", "type": "spoofed"},
        type_config=tc,
        source="massive",
        fetch_type="stock_us_daily",
    )
    assert params["source"] == "massive"
    assert params["type"] == "stock_us_daily"
