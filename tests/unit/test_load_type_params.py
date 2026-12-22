#tests/unit/test_load_type_params.py
"""Regression tests for the type-validation action.

``enabled`` is a batch/cron-tier visibility flag ONLY: the batch layer skips
disabled types unless the caller names both --source and --types. By the time
a unit reaches the CLI it has already passed that gate, so load_type_params
validates that the (source, type) pair exists but does NOT re-check `enabled`.
This lets migration/backfill invoke restored hist types directly without any
opt-in flag or environment variable.
"""

from __future__ import annotations

import pytest
from darwin_cli import ActionError, ParamInfo

from darwin_fetcher import config
from darwin_fetcher.actions import load_type_params


@pytest.fixture(autouse=True)
def _load_config():
    config.load_config()


def _args(fetch_type: str, source: str = "yfinance"):
    return {
        "source": ParamInfo(source),
        "type": ParamInfo(fetch_type),
    }


def test_disabled_type_accepted_without_any_optin(monkeypatch):
    """CLI trusts the batch gate; a disabled type is valid once selected."""
    monkeypatch.delenv("DFX_ALLOW_DISABLED_TYPE", raising=False)
    assert config.type_config("yfinance", "stock_us_1m")["enabled"] is False
    result = load_type_params("stock_us_1m", _args("stock_us_1m"))
    assert result.values["type"] == "stock_us_1m"


def test_disabled_us_daily_accepted_without_any_optin(monkeypatch):
    """US daily types are disabled in batch/cron but still loadable by CLI."""
    monkeypatch.delenv("DFX_ALLOW_DISABLED_TYPE", raising=False)
    assert config.type_config("massive", "stock_us_daily")["enabled"] is False
    # No exception is the assertion: massive daily declares only the static
    # `date` arg, so there are no injected dynamic values to inspect.
    load_type_params("stock_us_daily", _args("stock_us_daily", "massive"))


def test_unknown_type_still_rejected(monkeypatch):
    """Removing the enabled gate must not weaken (source, type) validation."""
    monkeypatch.delenv("DFX_ALLOW_DISABLED_TYPE", raising=False)
    with pytest.raises(ActionError, match="Unsupported type"):
        load_type_params("no_such_type", _args("no_such_type"))


def test_source_still_required():
    with pytest.raises(ActionError, match="--source is required"):
        load_type_params("stock_us_daily", {"type": ParamInfo("stock_us_daily")})
