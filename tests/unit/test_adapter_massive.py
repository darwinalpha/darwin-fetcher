"""Behavior-lock tests for the Massive REST adapter (no network)."""

import io
import json
import urllib.error
import urllib.request

import pytest

from darwin_collector import (
    AdapterAuthError,
    AdapterDataError,
    AdapterNetworkError,
    AdapterRateLimitError,
)
from darwin_fetcher.adapters.massive import MassiveAdapter

GROUPED_PAYLOAD = {
    "status": "OK",
    "request_id": "req-1",
    "count": 2,
    "results": [
        {"T": "AAPL", "o": 1.0, "c": 2.0, "t": 1795813200000},
        {"T": "SPY", "o": 3.0, "c": 4.0, "t": 1795813200000},
    ],
}


class FakeResponse:
    def __init__(self, payload):
        self._body = payload if isinstance(payload, str) else json.dumps(payload)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self._body.encode("utf-8")


def install_fake(monkeypatch, payload=GROUPED_PAYLOAD):
    calls = []

    def fake_urlopen(request, timeout=None):
        calls.append({"request": request, "timeout": timeout})
        return FakeResponse(payload)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    return calls


# ----------------------------------------------------------------------
# Auth / lifecycle
# ----------------------------------------------------------------------


def test_requires_credentials_from_caller(monkeypatch):
    calls = install_fake(monkeypatch)
    monkeypatch.setenv("MASSIVE_API_KEY", "env_key")

    adapter = MassiveAdapter()
    with pytest.raises(AdapterAuthError) as exc:
        adapter.ensure_ready(None)
    assert exc.value.source == "massive"
    with pytest.raises(AdapterAuthError):
        adapter.ensure_ready({})
    assert not calls  # env var must never be used


def test_reauth_keeps_credentials(monkeypatch):
    calls = install_fake(monkeypatch)
    adapter = MassiveAdapter()
    adapter.ensure_ready({"api_key": "k1", "base_url": "https://example.test", "timeout": 7})

    adapter.collect_once("grouped", date="2026-11-27")
    adapter.reauth()
    adapter.collect_once("grouped", date="2026-11-27")

    assert len(calls) == 2
    assert calls[0]["timeout"] == 7
    assert "example.test" in calls[0]["request"].full_url
    assert calls[0]["request"].get_header("Authorization") == "Bearer k1"

    adapter.close()
    assert adapter._credentials == {}


# ----------------------------------------------------------------------
# Dispatch
# ----------------------------------------------------------------------


def test_grouped_defaults_to_raw_and_returns_attrs(monkeypatch):
    calls = install_fake(monkeypatch)
    adapter = MassiveAdapter()
    adapter.ensure_ready({"api_key": "k1"})

    frame = adapter.collect_once("grouped", date="20261127")

    url = calls[0]["request"].full_url
    assert "/v2/aggs/grouped/locale/us/market/stocks/2026-11-27" in url
    assert "adjusted=false" in url
    assert "include_otc=false" in url
    assert frame["T"].tolist() == ["AAPL", "SPY"]
    assert frame.attrs["count"] == 2
    assert frame.attrs["request_id"] == "req-1"
    assert frame.attrs["next_url"] is None


def test_tickers_defaults_and_cursor(monkeypatch):
    calls = install_fake(monkeypatch)
    adapter = MassiveAdapter()
    adapter.ensure_ready({"api_key": "k1"})

    adapter.collect_once("tickers", type="ETF", limit=1000, cursor="next-page")

    url = calls[0]["request"].full_url
    assert "/v3/reference/tickers" in url
    assert "market=stocks" in url
    assert "active=true" in url
    assert "type=ETF" in url
    assert "cursor=next-page" in url


def test_next_url_is_sanitized(monkeypatch):
    calls = install_fake(monkeypatch)
    adapter = MassiveAdapter()
    adapter.ensure_ready({"api_key": "secret"})

    adapter.collect_once(
        "tickers",
        next_url="https://api.polygon.io/v3/reference/tickers?cursor=abc&apiKey=leaked",
    )

    url = calls[0]["request"].full_url
    assert "cursor=abc" in url
    assert "apiKey" not in url
    assert "leaked" not in url


def test_next_url_rejects_unknown_host(monkeypatch):
    install_fake(monkeypatch)
    adapter = MassiveAdapter()
    adapter.ensure_ready({"api_key": "k1"})

    with pytest.raises(AdapterDataError) as exc:
        adapter.collect_once("tickers", next_url="https://evil.test/steal?cursor=abc")
    assert "主机不被允许" in str(exc.value)


def test_aggs_maps_chunk_keys_and_millis(monkeypatch):
    calls = install_fake(monkeypatch)
    adapter = MassiveAdapter()
    adapter.ensure_ready({"api_key": "k1"})

    adapter.collect_once(
        "aggs", ticker="MSFT", start_date="20250101", end_date="20250131"
    )
    url = calls[0]["request"].full_url
    assert "/v2/aggs/ticker/MSFT/range/1/day/2025-01-01/2025-01-31" in url
    assert "adjusted=false" in url
    assert "limit=5000" in url

    adapter.collect_once(
        "aggs",
        symbol="AAPL",
        since_ts_millis=1735689600000,
        until_ts_millis=1738368000000,
        multiplier=1,
        timespan="day",
    )
    assert "/v2/aggs/ticker/AAPL/range/1/day/2025-01-01/2025-02-01" in calls[1]["request"].full_url


def test_unknown_method_and_missing_params(monkeypatch):
    install_fake(monkeypatch)
    adapter = MassiveAdapter()
    adapter.ensure_ready({"api_key": "k1"})

    with pytest.raises(AdapterDataError):
        adapter.collect_once("not_a_method")
    with pytest.raises(AdapterDataError):
        adapter.collect_once("grouped")
    with pytest.raises(AdapterDataError):
        adapter.collect_once("aggs", ticker="AAPL")


# ----------------------------------------------------------------------
# Error classification
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "status,expected,available",
    [
        (401, AdapterAuthError, False),
        (403, AdapterDataError, True),
        (429, AdapterRateLimitError, True),
        (503, AdapterNetworkError, True),
        (400, AdapterDataError, True),
    ],
)
def test_http_error_classification(monkeypatch, status, expected, available):
    def fake_urlopen(request, timeout=None):
        raise urllib.error.HTTPError(
            request.full_url, status, "err", {}, io.BytesIO(b'{"error":"denied"}')
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    adapter = MassiveAdapter()
    adapter.ensure_ready({"api_key": "k1"})

    with pytest.raises(expected) as exc:
        adapter.collect_once("grouped", date="2026-11-27")
    assert exc.value.source == "massive"
    assert exc.value.method == "grouped"
    assert adapter.is_available() is available


def test_network_and_payload_errors(monkeypatch):
    def network_error(request, timeout=None):
        raise urllib.error.URLError("connection reset")

    monkeypatch.setattr(urllib.request, "urlopen", network_error)
    adapter = MassiveAdapter()
    adapter.ensure_ready({"api_key": "k1"})
    with pytest.raises(AdapterNetworkError):
        adapter.collect_once("grouped", date="2026-11-27")

    install_fake(monkeypatch, {"status": "ERROR", "error": "bad request"})
    with pytest.raises(AdapterDataError):
        adapter.collect_once("grouped", date="2026-11-27")
