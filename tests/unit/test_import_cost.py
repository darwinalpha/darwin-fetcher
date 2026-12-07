#tests/unit/test_import_cost.py
"""Import-cost guards for the per-unit fast path.

The wrapper tier runs one process per fetch unit twice: once to resolve the
unit's paths (string work only) and once to fetch. Path resolution must not
drag in pandas/darwin-collector/vendor SDKs -- measured at ~2.4s per unit on
this machine -- so these tests pin the boundary instead of trusting comments.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

_RESOLVE_SCRIPT = """
import contextlib
import io
import sys

from darwin_fetcher.share.fetch import main

out = io.StringIO()
with contextlib.redirect_stdout(out):
    rc = main([
        "--source", "baostock", "--type", "stock_daily",
        "--date", "2026-12-04", "--root", ".",
        "--resolve-paths",
    ])
print(rc, int("pandas" in sys.modules), out.getvalue().split("\\t")[0])
"""


def test_resolve_paths_does_not_import_pandas():
    """``--resolve-paths`` answers from config + string math alone."""
    result = subprocess.run(
        [sys.executable, "-c", _RESOLVE_SCRIPT],
        cwd=str(REPO), capture_output=True, text=True, timeout=180,
    )
    assert result.returncode == 0, result.stderr
    rc, pandas_loaded, first_field = result.stdout.split()
    assert rc == "0"
    assert first_field.startswith("data/raw/baostock/stock_daily/")
    assert pandas_loaded == "0", "path resolution must not import pandas"


def test_importing_the_fetch_entry_point_does_not_import_pandas():
    """Importing the entry module is cheap; heavy deps load on real use."""
    code = (
        "import sys; import darwin_fetcher.share.fetch;"
        " print(int('pandas' in sys.modules))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=str(REPO),
        capture_output=True, text=True, timeout=180,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "0"


def test_items_stdin_resolve_does_not_import_pandas():
    """The batch pre-filter resolves thousands of symbols; keep it light too."""
    script = """
import io
import sys

import darwin_fetcher.fetcher as fetcher
from darwin_fetcher import config

config.load_config()
sys.stdin = io.StringIO("600000.SH\\n600004.SH\\n")
rc = fetcher.run_fetch({
    "source": "baostock", "type": "stock_hist",
    "start-date": "2026-12-01", "end-date": "2026-12-04",
    "root": ".", "resolve-paths": True, "items-stdin": True,
})
print(rc, int("pandas" in sys.modules))
"""
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=str(REPO),
        capture_output=True, text=True, timeout=180,
    )
    assert result.returncode == 0, result.stderr
    rc, pandas_loaded = result.stdout.split()[-2:]
    assert rc == "0"
    assert pandas_loaded == "0"
