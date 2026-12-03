#tests/unit/test_request.py
"""Unit tests for date normalization and template rendering."""

from __future__ import annotations

import pytest

from darwin_fetcher.errors import ConfigError
from darwin_fetcher.request import (
    build_request,
    canonicalize_param_keys,
    compact_dates_in_params,
    ensure_exclusive_end_in_params,
    ensure_year_month_in_params,
    normalize_dates_in_params,
    render_template,
)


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
    assert request.policies.rate_limit.interval_ms == 6000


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
