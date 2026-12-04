"""Behavior-lock tests for the Zzshare adapter (fake SDK, no network)."""

import sys
from types import SimpleNamespace

import pandas as pd
import pytest

from darwin_collector import (
    AdapterAuthError,
    AdapterDataError,
    AdapterNetworkError,
    AdapterRateLimitError,
)
from darwin_fetcher.adapters.zzshare import ZzshareAdapter
from darwin_collector import PaginationMode


class FakeDataApi:
    def __init__(self, token="", error=None):
        self.token = token
        self.error = error
        self.calls = []

    def uplimit_stocks(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return pd.DataFrame({"stock_code": ["000001"], "date1": ["20261201"]})

    def ths_boards(self, **kwargs):
        self.calls.append(kwargs)
        return {"date": "2026-12-01", "items": [{"plate_code": "881101"}], "coverage": {}}


def inject(monkeypatch, error=None):
    created = []

    def pro_api(token=""):
        client = FakeDataApi(token, error)
        created.append(client)
        return client

    monkeypatch.setitem(sys.modules, "zzshare", SimpleNamespace(pro_api=pro_api))
    return created


def test_empty_token_allowed(monkeypatch):
    created = inject(monkeypatch)
    adapter = ZzshareAdapter()
    adapter.ensure_ready({})
    assert created[0].token == ""
    frame = adapter.collect_once("uplimit_stocks", date1="20261201", blank=None)
    assert frame["stock_code"].tolist() == ["000001"]
    # Warm-up and all anonymous calls share one SDK client under key "".
    assert len(created) == 1
    assert created[0].calls == [{"date1": "20261201"}]
    adapter.collect_once("uplimit_stocks", date1="20261202")
    assert len(created) == 1
    assert created[0].calls[-1] == {"date1": "20261202"}


def test_token_passed_to_sdk(monkeypatch):
    created = inject(monkeypatch)
    adapter = ZzshareAdapter()
    adapter.ensure_ready({"token": "tok"})
    assert created[0].token == "tok"


def test_items_dict_extracted_to_rows(monkeypatch):
    inject(monkeypatch)
    adapter = ZzshareAdapter()
    adapter.ensure_ready({"token": "tok"})
    frame = adapter.collect_once("ths_boards", kind="industry")
    assert frame["plate_code"].tolist() == ["881101"]


def test_unknown_method_raises_data_error(monkeypatch):
    inject(monkeypatch)
    adapter = ZzshareAdapter()
    adapter.ensure_ready({"token": "tok"})
    with pytest.raises(AdapterDataError):
        adapter.collect_once("no.such.method")


def test_module_level_method_fallback(monkeypatch):
    created = inject(monkeypatch)
    module = sys.modules["zzshare"]
    module.daily = lambda **kw: pd.DataFrame({"close": [1.0]})
    adapter = ZzshareAdapter()
    adapter.ensure_ready({"token": "tok"})
    frame = adapter.collect_once("daily", ts_code="000001.SZ")
    assert frame["close"].tolist() == [1.0]


@pytest.mark.parametrize(
    "error,expected",
    [
        (RuntimeError("not authenticated"), AdapterAuthError),
        (RuntimeError("ApiRateLimitError: rate limit"), AdapterRateLimitError),
        (RuntimeError("connection timeout"), AdapterNetworkError),
        (RuntimeError("ApiParameterError: bad date"), AdapterDataError),
        (RuntimeError("other"), AdapterDataError),
    ],
)
def test_error_classification(monkeypatch, error, expected):
    inject(monkeypatch, error=error)
    adapter = ZzshareAdapter()
    adapter.ensure_ready({"token": "tok"})
    with pytest.raises(expected):
        adapter.collect_once("uplimit_stocks")


def test_none_mode_declared():
    assert ZzshareAdapter.pagination_mode == PaginationMode.NONE
