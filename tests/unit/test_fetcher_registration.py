"""Adapter registration must follow the configured source matrix."""

from __future__ import annotations

import importlib
from types import SimpleNamespace

import pandas as pd
import pytest
from darwin_collector import AdapterManager
from darwin_collector.adapters import BaseAdapter

from darwin_fetcher import config, fetcher


class FakeSourceAdapter(BaseAdapter):
    def get_source_name(self) -> str:
        return "fake_source"

    def collect_once(self, method: str, **kwargs: object) -> pd.DataFrame:
        return pd.DataFrame()


def test_registered_sources_match_config():
    manager = AdapterManager()
    fetcher._register_adapters(manager)
    assert manager.sources == sorted(config.sources())
    for source in config.sources():
        assert manager.get_adapter(source).get_source_name() == source
    manager.close()


def test_registration_is_config_driven_not_hardcoded(monkeypatch):
    monkeypatch.setattr(config, "sources", lambda: ["fake_source"])

    def fake_import(name: str, package: str | None = None):
        assert name == ".adapters.fake_source"
        assert package == "darwin_fetcher"
        return SimpleNamespace(FakeSourceAdapter=FakeSourceAdapter)

    monkeypatch.setattr(importlib, "import_module", fake_import)
    manager = AdapterManager()
    fetcher._register_adapters(manager)
    assert manager.sources == ["fake_source"]
    manager.close()


@pytest.mark.parametrize(
    "source,expected",
    [
        ("tufile", "TufileAdapter"),
        ("tushare", "TushareAdapter"),
        ("ohlcvault", "OhlcvaultAdapter"),
        ("zzshare", "ZzshareAdapter"),
    ],
)
def test_adapter_class_name_convention(source, expected):
    assert fetcher._adapter_class_name(source) == expected
