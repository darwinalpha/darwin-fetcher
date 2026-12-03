#tests/integration/test_live_baostock.py
"""Live smoke test: real baostock stock_daily collection.

Run with: pytest -m live
This test hits the network and is excluded from the default test run.
"""

from __future__ import annotations

import json

import pytest

from darwin_fetcher.constants import EXIT_OK
from darwin_fetcher.fetcher import run_fetch

SMOKE_DATE = "2026-11-27"


@pytest.mark.live
def test_live_stock_daily(tmp_path):
    args = {
        "source": "baostock",
        "type": "stock_daily",
        "date": SMOKE_DATE,
        "root": str(tmp_path),
        "overwrite": False,
        "dry-run": False,
        "csv": False,
        "outfile": None,
        "manifest": None,
        "list-types": False,
    }
    assert run_fetch(args) == EXIT_OK

    date_compact = SMOKE_DATE.replace("-", "")
    data = tmp_path / f"data/raw/baostock/stock_daily/{date_compact}/{date_compact}.parquet"
    assert data.is_file()
    manifest = json.loads(data.with_name(data.name + ".meta.json").read_text(encoding="utf-8"))
    assert manifest["status"] in ("success", "empty")
    assert manifest["rows"] > 0
