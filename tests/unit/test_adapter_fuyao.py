"""Behavior-lock tests for the Fuyao adapter (fake HTTP layer, no network).

The adapter lives in darwin-fetcher (vendor glue stays on the consumer side);
the engine it plugs into is darwin-collector.

The upstream service answers HTTP 200 for business errors, so almost every
assertion here is about the ``code`` -> exception mapping: getting it wrong
turns a rate-limit into a data error (no retry) or an auth failure into a
silent empty frame.
"""

import sys
from types import SimpleNamespace

import pytest

from darwin_collector import (
    AdapterAuthError,
    AdapterDataError,
    AdapterNetworkError,
    AdapterRateLimitError,
)
from darwin_fetcher.adapters.fuyao import FuyaoAdapter


class FakeResponse:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self):
        self.headers = {}
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append({"url": url, "params": dict(params or {})})
        return self._dispatch()

    def _dispatch(self):
        raise AssertionError("test must set session.next_response")


class FakeRequests(SimpleNamespace):
    def __init__(self, session):
        super().__init__(Session=lambda: session)


def _adapter(payload=None, status=200, exc=None):
    session = FakeSession()

    def dispatch():
        if exc is not None:
            raise exc
        return FakeResponse(payload, status)

    session._dispatch = dispatch
    adapter = FuyaoAdapter()
    previous = sys.modules.get("requests")
    sys.modules["requests"] = FakeRequests(session)  # type: ignore[assignment]
    try:
        adapter.ensure_ready({"api_key": "test-key"})
    finally:
        if previous is not None:
            sys.modules["requests"] = previous
        else:
            sys.modules.pop("requests", None)
    return adapter, session


def _envelope(items, code=0, message="success"):
    return {"code": code, "message": message, "request_id": "rid", "data": {"item": items}}


def test_collect_once_maps_item_rows_to_dataframe():
    adapter, session = _adapter(_envelope([{"a": 1}, {"a": 2}]))
    df = adapter.collect_once("income_statements", thscode="600519.SH", period="annual")

    assert list(df.columns) == ["a"]
    assert len(df) == 2

    call = session.calls[0]
    assert call["url"] == "https://fuyao.aicubes.cn/api/a-share/financials/income-statements"
    assert call["params"] == {"thscode": "600519.SH", "period": "annual"}
    # The key travels as a header, never as a query parameter.
    assert "api_key" not in call["params"]


def test_collect_once_drops_empty_kwargs():
    adapter, session = _adapter(_envelope([]))
    adapter.collect_once("trading_days", start_date="20261101", end_date=None)
    assert session.calls[0]["params"] == {"start_date": "20261101"}


def test_nested_sub_lists_are_flattened():
    """Dragon-tiger responses carry `stock_items` / `hot_money_items` instead
    of `item`; returning an opaque one-row blob would silently break the
    clean stage."""
    payload = {
        "code": 0,
        "message": "success",
        "request_id": "rid",
        "data": {"trade_date": "2026-12-03", "stock_items": [{"x": 1}, {"x": 2}]},
    }
    adapter, _ = _adapter(payload)
    df = adapter.collect_once("dragon_tiger_list", date="2026-12-03")
    assert len(df) == 2
    assert list(df.columns) == ["x"]


def test_unknown_capability_is_a_data_error():
    adapter, _ = _adapter(_envelope([]))
    with pytest.raises(AdapterDataError):
        adapter.collect_once("does_not_exist")


@pytest.mark.parametrize(
    "code, expected",
    [
        (2001, AdapterAuthError),
        (2003, AdapterAuthError),
        (4001, AdapterRateLimitError),
        (1001, AdapterDataError),
        (1002, AdapterDataError),
        (5001, AdapterNetworkError),
    ],
)
def test_business_codes_map_to_error_types(code, expected):
    adapter, _ = _adapter(_envelope([], code=code, message="boom"))
    with pytest.raises(expected):
        adapter.collect_once("trading_days")


@pytest.mark.parametrize("status, expected", [(429, AdapterRateLimitError), (403, AdapterAuthError)])
def test_http_status_is_mapped(status, expected):
    adapter, _ = _adapter(_envelope([]), status=status)
    with pytest.raises(expected):
        adapter.collect_once("trading_days")


def test_transport_failure_is_a_network_error():
    adapter, _ = _adapter(exc=RuntimeError("connection reset"))
    with pytest.raises(AdapterNetworkError):
        adapter.collect_once("trading_days")


def test_requires_a_key():
    adapter = FuyaoAdapter()
    with pytest.raises(AdapterAuthError):
        adapter.ensure_ready({"api_key": ""})


def test_no_adjustment_events_is_an_empty_frame_not_a_fail():
    """code=3002 'No adjustment events' means the thscode never had a
    corporate action; the fetch tier must write `empty.` rather than burn
    the cross-day fail budget on a permanently eventless symbol."""
    payload = _envelope(
        [],
        code=3002,
        message="No adjustment events for thscode=001239.SZ",
    )
    adapter, _ = _adapter(payload)
    df = adapter.collect_once("adjustment_factors", thscode="001239.SZ")
    assert df.empty


@pytest.mark.parametrize(
    "method, message",
    [
        ("trading_days", "No adjustment events"),
        ("adjustment_factors", "some other business error"),
    ],
)
def test_unrelated_3002_still_raises(method, message):
    """Keep the business-empty carve-out narrow: any other 3002 must stay
    a visible AdapterDataError."""
    adapter, _ = _adapter(_envelope([], code=3002, message=message))
    with pytest.raises(AdapterDataError):
        adapter.collect_once(method)
