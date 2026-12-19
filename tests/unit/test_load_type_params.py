#tests/unit/test_load_type_params.py
"""Regression tests for the disabled-type gate in ``load_type_params``.

A type declared ``enabled:false`` must stay invisible to the batch/cron tier
and to normal CLI calls. The migration backfill (migrate_old_data.py) sets
``DFX_ALLOW_DISABLED_TYPE=1`` in its own wrapper subprocess to land legacy
parquet; these tests pin both halves of that contract.
"""

from __future__ import annotations

import pytest
from darwin_cli import ActionError, ParamInfo

from darwin_fetcher import config
from darwin_fetcher.actions import load_type_params


@pytest.fixture(autouse=True)
def _load_config():
    config.load_config()


def _args(fetch_type: str):
    return {
        "source": ParamInfo("yfinance"),
        "type": ParamInfo(fetch_type),
    }


def test_disabled_type_rejected_by_default(monkeypatch):
    monkeypatch.delenv("DFX_ALLOW_DISABLED_TYPE", raising=False)
    assert config.type_config("yfinance", "stock_us_1m")["enabled"] is False
    with pytest.raises(ActionError, match="is disabled"):
        load_type_params("stock_us_1m", _args("stock_us_1m"))


def test_disabled_type_accepted_with_migration_optin(monkeypatch):
    monkeypatch.setenv("DFX_ALLOW_DISABLED_TYPE", "1")
    # Must not raise; the action injects the type's dynamic params.
    result = load_type_params("stock_us_1m", _args("stock_us_1m"))
    assert result.values["type"] == "stock_us_1m"


def test_optin_does_not_accept_unknown_type(monkeypatch):
    monkeypatch.setenv("DFX_ALLOW_DISABLED_TYPE", "1")
    with pytest.raises(ActionError, match="Unsupported type"):
        load_type_params("no_such_type", _args("no_such_type"))
