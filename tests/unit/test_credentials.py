#tests/unit/test_credentials.py
"""Runtime credential resolution: read keys from env, never print them."""

from __future__ import annotations

import pytest

from darwin_fetcher import config
from darwin_fetcher.constants import EXIT_CONFIG
from darwin_fetcher import fetcher as fetcher_module


def test_resolve_credentials_none_for_no_auth():
    assert fetcher_module._resolve_credentials("baostock") is None


def test_resolve_credentials_reads_env(monkeypatch):
    monkeypatch.setenv("MASSIVE_API_KEY", "key-one")
    creds = fetcher_module._resolve_credentials("massive")
    assert creds == {"api_key": "key-one"}


def test_resolve_credentials_multi_key_passthrough(monkeypatch):
    # Comma-separated keys are passed through verbatim; darwin-collector's
    # KeyPool splits and rotates them on rate-limit / auth errors.
    monkeypatch.setenv("FINZDATA_API_KEY", "key-a,key-b,key-c")
    creds = fetcher_module._resolve_credentials("finzdata")
    assert creds == {"api_key": "key-a,key-b,key-c"}


def test_resolve_credentials_env_list_fallback_and_precedence(monkeypatch):
    # auth.env accepts either a string or an ordered list of env names.
    # ftshare .env carries FTSHARE_API_KEY (legacy single key) while the
    # adapter prefers FTSHARE_API_KEYS (comma-separated key pool).
    assert config.auth_config("ftshare")["env"] == ["FTSHARE_API_KEYS", "FTSHARE_API_KEY"]
    monkeypatch.delenv("FTSHARE_API_KEYS", raising=False)
    monkeypatch.setenv("FTSHARE_API_KEY", "legacy-key")
    assert fetcher_module._resolve_credentials("ftshare") == {"api_key": "legacy-key"}
    monkeypatch.setenv("FTSHARE_API_KEYS", "key-a,key-b")
    assert fetcher_module._resolve_credentials("ftshare") == {"api_key": "key-a,key-b"}
    monkeypatch.delenv("FTSHARE_API_KEYS")
    assert fetcher_module._resolve_credentials("ftshare") == {"api_key": "legacy-key"}


def test_resolve_credentials_missing_env(monkeypatch):
    monkeypatch.delenv("MASSIVE_API_KEY", raising=False)
    assert fetcher_module._resolve_credentials("massive") is None


def test_build_request_carries_credentials():
    from darwin_fetcher.request import build_request

    req = build_request(
        source="massive",
        type_config={"method": "grouped", "kwargs": {"date": "2026-11-27"}},
        cli_args={"date": "2026-11-27"},
        credentials={"api_key": "k1,k2"},
    )
    assert req.credentials == {"api_key": "k1,k2"}


def test_required_key_missing_is_config_error(tmp_path, monkeypatch):
    monkeypatch.delenv("MASSIVE_API_KEY", raising=False)
    args = {
        "source": "massive",
        "type": "stock_us_daily",
        "date": "2026-11-27",
        "root": str(tmp_path),
        "overwrite": False,
        "dry-run": False,
        "csv": False,
        "outfile": None,
        "manifest": None,
        "list-types": False,
    }
    assert fetcher_module.run_fetch(args) == EXIT_CONFIG


def test_resolve_credentials_uses_cred_key(monkeypatch):
    # tushare/tickflow declare cred_key=token in their auth config.
    monkeypatch.setenv("TUSHARE_TOKEN", "tok-one")
    creds = fetcher_module._resolve_credentials("tushare")
    assert creds == {"token": "tok-one"}


def test_new_sources_registered(monkeypatch):
    from darwin_collector import AdapterManager

    manager = AdapterManager()
    fetcher_module._register_adapters(manager)
    assert set(manager.sources) >= {
        "baostock", "massive", "finzdata", "yfinance",
        "tushare", "ohlcvault", "tickflow",
    }
