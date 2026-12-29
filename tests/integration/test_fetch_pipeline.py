#tests/integration/test_fetch_pipeline.py
"""Integration tests for the full fetch pipeline using an offline adapter."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from darwin_fetcher import fetcher as fetcher_module
from darwin_fetcher.constants import EXIT_EXISTS, EXIT_OK, EXIT_SKIP


@pytest.fixture
def offline_manager(monkeypatch):
    """Register a fake adapter that performs no network I/O."""
    from tests.fakes.fake_adapter import FakeAdapter

    captured = {}

    def fake_register(manager):
        adapter = FakeAdapter()
        manager.register("baostock", lambda: adapter)
        captured["adapter"] = adapter

    monkeypatch.setattr(fetcher_module, "_register_adapters", fake_register)
    return captured


def _args(root: Path, **overrides):
    args = {
        "source": "baostock",
        "type": "stock_daily",
        "date": "2026-11-27",
        "root": str(root),
        "overwrite": False,
        "dry-run": False,
        "csv": False,
        "outfile": None,
        "manifest": None,
        "list-types": False,
    }
    args.update(overrides)
    return args


def test_full_pipeline_writes_data_and_manifest(tmp_path, offline_manager):
    exit_code = fetcher_module.run_fetch(_args(tmp_path))
    assert exit_code == EXIT_OK

    data = tmp_path / "data/raw/baostock/stock_daily/20261127/20261127.parquet"
    manifest_path = data.with_name("20261127.parquet.meta.json")
    assert data.is_file()
    assert manifest_path.is_file()

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["status"] == "success"
    assert manifest["rows"] == 1
    assert manifest["schema_version"] == "1"
    # baostock has no explicit exchange -> app default Asia/Shanghai (+08:00).
    assert manifest["timezone"] == "Asia/Shanghai"
    assert manifest["started_at"].endswith("+08:00")
    assert manifest["finished_at"].endswith("+08:00")
    assert manifest["started_at_utc"].endswith("Z")
    assert manifest["finished_at_utc"].endswith("Z")
    assert manifest["duration_seconds"] >= 0

    method, kwargs = offline_manager["adapter"].calls[0]
    assert method == "query_daily_history_k_AStock"
    assert kwargs == {"date": "2026-11-27"}


def test_existing_file_returns_exit_6(tmp_path, offline_manager):
    fetcher_module.run_fetch(_args(tmp_path))
    exit_code = fetcher_module.run_fetch(_args(tmp_path))
    assert exit_code == EXIT_EXISTS


def test_overwrite_existing_file(tmp_path, offline_manager):
    fetcher_module.run_fetch(_args(tmp_path))
    exit_code = fetcher_module.run_fetch(_args(tmp_path, overwrite=True))
    assert exit_code == EXIT_OK


def test_unsupported_source(tmp_path, offline_manager):
    assert fetcher_module.run_fetch(_args(tmp_path, source="unknown")) == 7


def test_unsupported_type(tmp_path, offline_manager):
    assert fetcher_module.run_fetch(_args(tmp_path, type="unknown")) == 7


def test_dry_run_does_not_write(tmp_path, offline_manager):
    assert fetcher_module.run_fetch(_args(tmp_path, **{"dry-run": True})) == EXIT_OK
    assert not (tmp_path / "data").exists()


def test_hist_pipeline_renders_range_path(tmp_path, offline_manager):
    args = _args(
        tmp_path,
        type="stock_hist",
        date=None,
        symbol="600000.SH",
        **{"start-date": "2026-01-01", "end-date": "2026-01-31"},
    )
    assert fetcher_module.run_fetch(args) == EXIT_OK

    data = tmp_path / "data/raw/baostock/stock_hist/20260101_20260131/600000.SH.parquet"
    assert data.is_file()
    method, kwargs = offline_manager["adapter"].calls[0]
    assert method == "query_history_k_data_plus"
    assert kwargs["code"] == "600000.SH"
    assert kwargs["start_date"] == "2026-01-01"
    assert kwargs["end_date"] == "2026-01-31"


def test_mindate_gate_uses_end_date(tmp_path, offline_manager):
    # Single-date type: end_date is derived from date, then compared to mindate.
    args = _args(
        tmp_path,
        type="etf_daily",
        date="2026-01-01",
    )
    assert fetcher_module.run_fetch(args) == EXIT_SKIP
    assert not offline_manager["adapter"].calls


def test_existing_file_wins_over_mindate(tmp_path, offline_manager):
    """A materialised parquet is a settled unit: exit 6, not a mindate skip.

    The exists gate runs before the mindate gate so the wrapper can backfill
    done. + emit the clean event even for migrated/old dates. A real fetch with
    no file still honours mindate (see test_mindate_gate_uses_end_date).
    """
    args = _args(tmp_path, type="etf_daily", date="2026-01-01")
    data = tmp_path / "data/raw/baostock/etf_daily/20260101/20260101.parquet"
    data.parent.mkdir(parents=True, exist_ok=True)
    data.write_bytes(b"settled")

    assert fetcher_module.run_fetch(args) == EXIT_EXISTS
    assert not offline_manager["adapter"].calls


def test_mindate_gate_hist_uses_end_date(tmp_path, offline_manager):
    # Range type: only end_date decides; a low start_date must not trigger skip.
    args = _args(
        tmp_path,
        type="stock_index_hist",
        date=None,
        symbol="000001.SH",
        **{"start-date": "2000-01-01", "end-date": "2004-12-31"},
    )
    assert fetcher_module.run_fetch(args) == EXIT_SKIP
    assert not offline_manager["adapter"].calls


def test_single_path_has_no_year_level(tmp_path, offline_manager):
    args = _args(
        tmp_path,
        type="stock_index_single",
        date="2026-11-27",
        symbol="000001.SH",
    )
    assert fetcher_module.run_fetch(args) == EXIT_OK
    data = tmp_path / "data/raw/baostock/stock_index_single/20261127/000001.SH.parquet"
    assert data.is_file()


def test_snapshot_path_keys_by_explicit_date(tmp_path, monkeypatch, capsys):
    """US snapshots take --date (single contract) so a monthly cron can pin
    the archive directory; DFX_DATEX no longer decides their path."""
    monkeypatch.setenv("DFX_DATEX", "2026-12-22")  # run day differs from --date
    args = _args(
        tmp_path,
        source="finzdata",
        type="stock_us_profile",
        date="2026-12-01",
        symbol="AAPL",
        **{"resolve-paths": True},
    )
    assert fetcher_module.run_fetch(args) == EXIT_OK
    tsv = capsys.readouterr().out.rstrip("\n")
    # data_rel  manifest_rel  date_key(=parent dir)  filename(=stem)  datex  date
    assert tsv == (
        "data/raw/finzdata/stock_us_profile/20261201/AAPL.parquet\t"
        "data/raw/finzdata/stock_us_profile/20261201/AAPL.parquet.meta.json\t"
        "20261201\tAAPL\t2026-12-22\t2026-12-01"
    )


def test_daily_path_defaults_to_exchange_trading_day(tmp_path, monkeypatch, capsys):
    """A type that declares --date falls back to the last trading day of its
    own market; the resolved date is reported so the wrapper can pin it."""
    monkeypatch.setattr(
        "darwin_fetcher.request.last_trading_day",
        lambda exchange=None: "2026-12-04",
    )
    args = _args(
        tmp_path,
        source="baostock",
        type="stock_daily",
        date=None,
        **{"resolve-paths": True},
    )
    assert fetcher_module.run_fetch(args) == EXIT_OK
    tsv = capsys.readouterr().out.rstrip("\n").split("\t")
    assert tsv[0] == "data/raw/baostock/stock_daily/20261204/20261204.parquet"
    assert tsv[2] == "20261204"
    assert tsv[5] == "2026-12-04"


def test_python_tier_never_writes_done_tier(tmp_path, offline_manager):
    """Checkpoint ownership belongs to the shell wrapper, not Python.

    The wrapper rebuilds done records from the exit code + manifest, so the
    Python tier must leave ``data/done`` untouched in every outcome.
    """
    assert fetcher_module.run_fetch(_args(tmp_path)) == EXIT_OK
    assert not (tmp_path / "data/done").exists()
    # Failure outcomes leave no done record either.
    assert fetcher_module.run_fetch(_args(tmp_path, source="unknown")) == 7
    assert not (tmp_path / "data/done").exists()


@pytest.fixture
def failing_manager(monkeypatch):
    """Register an adapter whose collect raises an AdapterDataError."""

    def fake_register(manager):
        from tests.fakes.failing_adapter import FailingAdapter

        manager.register("baostock", lambda: FailingAdapter())

    monkeypatch.setattr(fetcher_module, "_register_adapters", fake_register)


def test_adapter_error_is_echoed_to_stderr(tmp_path, failing_manager, capsys):
    """A data error must reach stderr, not only the sidecar manifest.

    Mirrors the clean tier (``FAIL clean: ...``); without this the CLI is
    silent on failure and the only evidence is the manifest's ``error`` field.
    """
    assert fetcher_module.run_fetch(_args(tmp_path)) == 1
    err = capsys.readouterr().err
    assert "FAIL fetch:" in err
    assert "AdapterDataError" in err

    manifest = tmp_path / "data/raw/baostock/stock_daily/20261127/20261127.parquet.meta.json"
    assert manifest.is_file()
    assert json.loads(manifest.read_text(encoding="utf-8"))["status"] == "failed"


def test_skip_error_is_echoed_to_stderr(tmp_path, offline_manager, capsys):
    """SKIP (mindate gate) is labelled on stderr, matching the clean tier."""
    args = _args(tmp_path, type="etf_daily", date="2026-01-01")
    assert fetcher_module.run_fetch(args) == EXIT_SKIP
    assert "SKIP fetch:" in capsys.readouterr().err


def test_exists_error_stays_manifest_only(tmp_path, offline_manager, capsys):
    """Exit 6 is the designed idempotency signal: no stderr noise in batches."""
    assert fetcher_module.run_fetch(_args(tmp_path)) == EXIT_OK
    capsys.readouterr()  # drop the first (successful) run's output
    assert fetcher_module.run_fetch(_args(tmp_path)) == EXIT_EXISTS
    assert capsys.readouterr().err == ""


# ------------------------------------------------------------------- logging


def test_entry_point_persists_to_the_shared_log_file(
    tmp_path, offline_manager, monkeypatch, capsys
):
    """The CLI entry point appends to DFX_LOG_FILE (the shell tier's sink).

    This is the whole point of wiring darwin-logger in: when the wrapper owns
    the run it exports DFX_LOG_FILE, and the Python child's narrative must land
    in that same batch log rather than vanishing with the wrapper's captured
    stderr.
    """
    from darwin_fetcher.share.fetch import main

    shared = tmp_path / "logs" / "fetch-wrapper.log"
    monkeypatch.setenv("DFX_LOG_FILE", str(shared))
    monkeypatch.setenv("DFX_LOG_LEVEL", "DEBUG")

    rc = main(["--source", "baostock", "--type", "stock_daily",
               "--date", "2026-11-27", "--root", str(tmp_path)])
    assert rc == EXIT_OK

    body = shared.read_text(encoding="utf-8")
    assert "[DEBUG] darwin_fetcher.fetcher: ATTEMPTS baostock/stock_daily: 1" in body
    assert "[DEBUG] darwin_fetcher.fetcher: fetch baostock/stock_daily: rows=1" in body
    # The machine-readable contract keeps stdout to itself.
    assert capsys.readouterr().out == ""


def test_routine_fetch_details_are_debug_and_retries_stay_info(
    tmp_path, offline_manager, monkeypatch
):
    """INFO stays quiet on clean runs but still surfaces real retries."""
    from darwin_fetcher.share.fetch import main

    monkeypatch.setenv("DFX_LOG_LEVEL", "INFO")

    # 1) A clean single-attempt run writes no ATTEMPTS / parquet-path line.
    clean_log = tmp_path / "logs" / "clean.log"
    monkeypatch.setenv("DFX_LOG_FILE", str(clean_log))
    clean_root = tmp_path / "clean"
    assert main(["--source", "baostock", "--type", "stock_daily",
                 "--date", "2026-11-27", "--root", str(clean_root)]) == EXIT_OK
    body = clean_log.read_text(encoding="utf-8")
    assert "ATTEMPTS" not in body
    assert "rows=1" not in body
    assert ".parquet" not in body

    # 2) A retried collect is still visible at INFO, while the write stays DEBUG.
    retry_log = tmp_path / "logs" / "retry.log"
    monkeypatch.setenv("DFX_LOG_FILE", str(retry_log))
    import darwin_collector
    from tests.fakes.fake_adapter import FakeAdapter

    class _RetryingManager:
        def register(self, name, factory):
            pass

        def close(self):
            pass

        def collect(self, request):
            return darwin_collector.CollectResult(
                source="baostock",
                method="query_daily_history_k_AStock",
                frames=[FakeAdapter().frame],
                attempts=3,
            )

    monkeypatch.setattr(darwin_collector, "AdapterManager", lambda: _RetryingManager())
    retry_root = tmp_path / "retry"
    assert main(["--source", "baostock", "--type", "stock_daily",
                 "--date", "2026-11-27", "--root", str(retry_root)]) == EXIT_OK
    body = retry_log.read_text(encoding="utf-8")
    assert "[INFO] darwin_fetcher.fetcher: ATTEMPTS baostock/stock_daily: 3" in body
    assert "rows=1" not in body


def test_print_helpers_keep_stdout_clean(tmp_path, monkeypatch, capsys):
    """--list-types writes machine data to stdout; logging must not intrude."""
    from darwin_fetcher.share.fetch import main

    monkeypatch.setenv("DFX_LOG_FILE", "")
    rc = main(["--source", "baostock", "--list-types", "--root", str(tmp_path)])
    assert rc == EXIT_OK
    out = capsys.readouterr().out
    assert "stock_daily" in out
    assert "INFO" not in out and "darwin_fetcher" not in out


def test_resolve_paths_items_stdin_resolves_each_item(tmp_path, monkeypatch, capsys):
    """Batch helper: one TSV line per loop item, resolved in one process.

    The shell pre-filter needs each item's date_key and filename (both
    python-owned path facts), so it feeds the whole symbol list to one
    ``--resolve-paths --items-stdin`` call instead of one process per item.
    """
    import io
    import sys

    monkeypatch.setattr(sys, "stdin", io.StringIO("600000.SH\n600004.SH\n"))
    monkeypatch.setenv("DFX_DATEX", "2026-12-04")
    args = _args(
        tmp_path,
        type="stock_index_hist",
        date=None,
        symbol=None,
        **{
            "start-date": "2026-12-01",
            "end-date": "2026-12-04",
            "resolve-paths": True,
            "items-stdin": True,
        },
    )
    assert fetcher_module.run_fetch(args) == EXIT_OK
    lines = capsys.readouterr().out.strip().splitlines()
    assert [line.split("\t")[0] for line in lines] == ["600000.SH", "600004.SH"]
    first = lines[0].split("\t")
    # item, data_rel, manifest_rel, date_key, filename, datex, date
    assert first[1] == "data/raw/baostock/stock_index_hist/20261201_20261204/600000.SH.parquet"
    assert first[3] == "20261201_20261204"
    assert first[4] == "600000.SH"
    assert first[5] == "2026-12-04"
    # Blank lines in the pipe are ignored, never resolved as an empty symbol.
    assert all(line.split("\t")[0] for line in lines)


def test_resolve_paths_units_stdin_resolves_date_item_plane(tmp_path, monkeypatch, capsys):
    """Unified pre-filter: one TSV line per (date, item) unit in ONE process."""
    import io
    import sys

    monkeypatch.setenv("DFX_DATEX", "2026-12-04")
    # single: both date and symbol vary
    monkeypatch.setattr(
        sys, "stdin", io.StringIO("2026-12-01\t000300.SH\n2026-12-04\t000905.SH\n")
    )
    args = _args(
        tmp_path,
        type="stock_index_single",
        date=None,
        symbol=None,
        **{"resolve-paths": True, "units-stdin": True},
    )
    assert fetcher_module.run_fetch(args) == EXIT_OK
    lines = capsys.readouterr().out.strip().splitlines()
    assert [(l.split("|")[0], l.split("|")[1]) for l in lines] == [
        ("2026-12-01", "000300.SH"),
        ("2026-12-04", "000905.SH"),
    ]
    first = lines[0].split("|")
    # date, item, data_rel, manifest_rel, date_key, filename, datex, date
    assert first[2] == "data/raw/baostock/stock_index_single/20261201/000300.SH.parquet"
    assert first[4] == "20261201"
    assert first[5] == "000300.SH"
    assert first[7] == "2026-12-01"

    # daily: date only, empty item column
    monkeypatch.setattr(sys, "stdin", io.StringIO("2026-12-01\t\n"))
    args = _args(
        tmp_path,
        type="stock_daily",
        date=None,
        symbol=None,
        **{"resolve-paths": True, "units-stdin": True},
    )
    assert fetcher_module.run_fetch(args) == EXIT_OK
    lines = capsys.readouterr().out.strip().splitlines()
    first = lines[0].split("|")
    assert first[:2] == ["2026-12-01", ""]
    assert first[2] == "data/raw/baostock/stock_daily/20261201/20261201.parquet"
    assert first[4:6] == ["20261201", "20261201"]


# NOTE: the old --fetch-batch (one python process serving a date's symbols via
# stdin/TSV) was removed in bb8036e when the resident worker took over that
# role. `worker.py` + fetch_wrapper.sh now provide the same adapter-login reuse
# without a second in-python batch protocol. Its two integration tests were
# left behind and kept failing on fetcher.py's unconditional --type check;
# they are deleted rather than "fixed" -- reviving the mode would restore the
# duplicate protocol the worker was introduced to remove.


def test_adapter_manager_caches_one_instance_per_source():
    """The batch mode's premise: the manager owns the adapter (and its login).

    If upstream ever drops this cache, --fetch-batch silently degrades to one
    login per unit, so pin it here.
    """
    from darwin_collector import AdapterManager

    made = []

    class Dummy:
        pass

    manager = AdapterManager()
    manager.register("x", lambda: made.append(1) or Dummy())
    assert manager.get_adapter("x") is manager.get_adapter("x")
    assert len(made) == 1


def test_empty_result_writes_suspicious_empty_marker(tmp_path, monkeypatch):
    import pandas as pd
    from tests.fakes.fake_adapter import FakeAdapter

    def fake_register(manager):
        adapter = FakeAdapter(pd.DataFrame())
        manager.register("baostock", lambda: adapter)

    monkeypatch.setattr(fetcher_module, "_register_adapters", fake_register)
    marker = tmp_path / "suspicious.marker"
    monkeypatch.setenv("DFX_SUSPICIOUS_EMPTY_MARKER", str(marker))
    assert fetcher_module.run_fetch(_args(tmp_path)) == EXIT_OK
    assert marker.read_text(encoding="utf-8").strip() == "1"


def test_exempt_event_type_empty_logs_info_without_marker(tmp_path, monkeypatch, caplog):
    import pandas as pd
    from tests.fakes.fake_adapter import FakeAdapter
    from darwin_fetcher import config

    config.load_config()
    assert "baostock/stock_adj_hist" in config.suspicious_empty_exempt()

    def fake_register(manager):
        manager.register("baostock", lambda: FakeAdapter(pd.DataFrame()))

    monkeypatch.setattr(fetcher_module, "_register_adapters", fake_register)
    marker = tmp_path / "suspicious.marker"
    monkeypatch.setenv("DFX_SUSPICIOUS_EMPTY_MARKER", str(marker))
    args = _args(
        tmp_path,
        type="stock_adj_hist",
        symbol="000001.SZ",
        **{"start-date": "2026-11-01", "end-date": "2026-11-30"},
    )
    with caplog.at_level("INFO", logger="darwin_fetcher.fetcher"):
        assert fetcher_module.run_fetch(args) == EXIT_OK
    assert not marker.exists()
    matches = [r for r in caplog.records if "SUSPICIOUS-EMPTY" in r.getMessage()]
    assert len(matches) == 1
    assert matches[0].levelname == "INFO"
    assert "expected empty" in matches[0].getMessage()
