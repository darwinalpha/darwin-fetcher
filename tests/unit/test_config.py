#tests/unit/test_config.py
"""Unit tests for configuration loading and DSL merging."""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from darwin_fetcher import config
from darwin_fetcher.errors import ConfigError

ROOT = Path(__file__).resolve().parents[2]


def test_type_config_merges_daily_defaults():
    cfg = config.type_config("baostock", "stock_daily")
    assert cfg["method"] == "query_daily_history_k_AStock"
    assert cfg["category"] == "daily"
    assert cfg["path_dir"] == "{source}/{type}/{date_c}"
    assert cfg["filename"] == "{date_c}"
    assert cfg["kwargs"] == {"date": "{date}"}
    assert cfg["enabled"] is True


EXPECTED_TYPES = [
    "etf_daily",
    "stock_adj_daily",
    "stock_adj_hist",
    "stock_daily",
    "stock_hist",
    "stock_hist_5m",
    "stock_index_hist",
    "stock_index_single",
]


def test_list_types():
    assert config.list_types("baostock") == EXPECTED_TYPES


def test_type_config_merges_hist_defaults():
    cfg = config.type_config("baostock", "stock_hist")
    assert cfg["category"] == "hist"
    assert cfg["path_dir"] == "{source}/{type}/{start_date_c}_{end_date_c}"
    assert cfg["filename"] == "{symbol}"
    assert cfg["cli_args"] == ["symbol", "start_date", "end_date"]
    assert cfg["loop"] == "loop_symbols_from_stock_code_no_bj"
    assert cfg["item_arg"] == "symbol"
    assert cfg["enabled"] is True


def test_type_config_merges_single_defaults():
    cfg = config.type_config("baostock", "stock_index_single")
    assert cfg["category"] == "single"
    assert cfg["path_dir"] == "{source}/{type}/{date_c}"
    assert cfg["filename"] == "{symbol}"
    assert cfg["loop"] == "loop_index_code"
    assert cfg["enabled"] is True


def test_type_config_merges_meta_defaults():
    # baostock stock_code_meta was dropped (darwin-symbols owns code tables);
    # massive keeps a disabled meta type that still exercises meta defaults.
    cfg = config.type_config("massive", "stock_us_code_meta")
    assert cfg["category"] == "meta"
    assert cfg["path_dir"] == "{source}/{type}/{date_c}"
    assert cfg["filename"] == "{type}"
    assert cfg["cli_args"] == ["date"]
    assert cfg["enabled"] is False


def test_type_specific_overrides():
    assert config.type_config("baostock", "etf_daily")["mindate"] == "2026-01-05"
    assert config.type_config("baostock", "stock_index_hist")["mindate"] == "2005-01-01"
    # stock_hist_5m is "manual, research use": disabled by default, resurrected
    # by an explicit --types stock_hist_5m (--cat never picks it up).
    assert config.type_config("baostock", "stock_hist_5m")["enabled"] is False


def test_stock_calendar_not_migrated():
    assert "stock_calendar" not in config.list_types("baostock")


def test_other_args_definitions():
    args = config.other_args()
    assert set(args) == {
        "symbol", "start-date", "end-date",
        "plate-type", "finance-table", "board-kind", "board-code",
    }
    assert all(arg["type"] == "str" for arg in args.values())


def test_sources():
    assert config.sources() == [
        "baostock", "tushare", "tufile", "ohlcvault", "tickflow", "ftshare",
        "massive", "finzdata", "yfinance", "zzshare", "fuyao",
    ]


def test_massive_types():
    assert config.list_types("massive") == [
        "stock_us_code_meta",
        "stock_us_daily",
        "stock_us_hist",
    ]
    cfg = config.type_config("massive", "stock_us_daily")
    assert cfg["method"] == "grouped"
    assert cfg["kwargs"]["adjusted"] is False
    assert cfg["kwargs"]["include_otc"] is False
    assert cfg["path_dir"] == "{source}/{type}/{date_c}"
    assert config.setting("adapter.massive.fetch.rate_limit.interval") == 12


def test_finzdata_types():
    assert config.list_types("finzdata") == [
        "stock_us_adj_hist",
        "stock_us_fundamentals",
        "stock_us_profile",
        "stock_us_valuation",
    ]
    cfg = config.type_config("finzdata", "stock_us_adj_hist")
    assert cfg["method"] == "prices"
    assert cfg["kwargs"]["adjust"] == "all"
    assert config.setting("adapter.finzdata.fetch.rate_limit.interval") == 2
    assert "stock_us_daily" not in config.list_types("finzdata")
    # US snapshots are keyed by the explicit --date (path {date_c}) so a
    # monthly cron can accumulate them under the first-of-month directory.
    profile = config.type_config("finzdata", "stock_us_profile")
    assert profile["cli_args"] == ["date", "symbol"]
    assert profile["path_dir"] == "{source}/{type}/{date_c}"
    assert profile["filename"] == "{symbol}"
    assert profile["exchange"] == "NYSE"
    fundamentals = config.type_config("finzdata", "stock_us_fundamentals")
    assert fundamentals["cli_args"] == ["date", "symbol"]
    assert fundamentals["path_dir"] == "{source}/{type}/{date_c}"
    assert fundamentals["exchange"] == "NYSE"
    assert fundamentals["kwargs"]["ticker"] == "{symbol}"
    # The remaining US types keep the trading-day layout but run on the NYSE
    # calendar, so their default trading day follows the US session.
    assert config.type_config("finzdata", "stock_us_adj_hist")["exchange"] == "NYSE"
    assert config.type_config("finzdata", "stock_us_valuation")["exchange"] == "NYSE"


def test_yfinance_types():
    assert config.list_types("yfinance") == [
        "gold_us_hist",
        "stock_us_1m",
        "stock_us_actions",
        "stock_us_financials",
        "stock_us_hist",
        "stock_us_info",
    ]
    assert "stock_us_daily" not in config.list_types("yfinance")
    hist = config.type_config("yfinance", "stock_us_hist")
    assert hist["method"] == "history"
    assert hist["kwargs"]["symbol"] == "{symbol}"
    # auto_adjust=false keeps both raw Close and Adj Close, so no separate adj type is needed.
    assert hist["kwargs"]["auto_adjust"] is False
    assert "stock_us_adj_hist" not in config.list_types("yfinance")
    assert config.setting("adapter.yfinance.fetch.rate_limit.interval") == 2
    # 1-minute bars are configured but disabled.
    assert config.type_config("yfinance", "stock_us_1m")["enabled"] is False
    assert config.type_config("yfinance", "stock_us_1m")["kwargs"]["interval"] == "1m"
    # US snapshots inherit the single contract: cli_args=[date, symbol] and
    # path keyed by the explicit --date (date_c), not the run day.
    info = config.type_config("yfinance", "stock_us_info")
    assert info["method"] == "info"
    assert info["cli_args"] == ["date", "symbol"]
    assert info["path_dir"] == "{source}/{type}/{date_c}"
    assert info["filename"] == "{symbol}"
    assert info["exchange"] == "NYSE"
    financials = config.type_config("yfinance", "stock_us_financials")
    assert financials["cli_args"] == ["date", "symbol"]
    assert financials["path_dir"] == "{source}/{type}/{date_c}"
    assert financials["exchange"] == "NYSE"


def test_auth_config():
    assert config.auth_config("baostock") == {"type": "none", "required": False}
    assert config.auth_config("yfinance")["type"] == "none"
    assert config.auth_config("yfinance")["required"] is False
    massive_auth = config.auth_config("massive")
    assert massive_auth["env"] == "MASSIVE_API_KEY"
    assert massive_auth["required"] is True
    finz_auth = config.auth_config("finzdata")
    assert finz_auth["env"] == "FINZDATA_API_KEY"
    assert finz_auth["multi"] is True


def test_cli_args_contains_core_params():
    args = config.cli_args()
    for name in ("source", "type", "date", "root", "overwrite", "dry-run", "list-types"):
        assert name in args


def test_exchange_declares_the_market_of_each_type():
    # The exchange selects the trading calendar (default trading day) and the
    # timezone the {datex} run day is expressed in.
    for source, fetch_type in [
        ("ohlcvault", "stock_us_daily"),
        ("massive", "stock_us_daily"),
        ("massive", "stock_us_hist"),
        ("yfinance", "stock_us_info"),
        ("yfinance", "stock_us_hist"),
        ("finzdata", "stock_us_adj_hist"),
    ]:
        assert config.type_config(source, fetch_type)["exchange"] == "NYSE", fetch_type
    for source, fetch_type in [
        ("ohlcvault", "stock_hk_daily"),
        ("ohlcvault", "stock_hk_hist"),
        ("tickflow", "stock_hk_hist"),
        ("tickflow", "stock_hk_adj_hist"),
    ]:
        assert config.type_config(source, fetch_type)["exchange"] == "HKEX", fetch_type
    # CN sources keep the SSE default.
    assert config.type_config("baostock", "stock_daily")["exchange"] == "SSE"
    assert config.type_config("tushare", "stock_daily")["exchange"] == "SSE"
    assert config.type_config("zzshare", "stock_uplimit_daily")["exchange"] == "SSE"


def test_snapshot_types_key_their_path_by_explicit_date():
    # US monthly snapshots (info/financials/profile/fundamentals) use the
    # single/meta contract so cron can pin --date to the first of each month.
    for source, fetch_type in [
        ("finzdata", "stock_us_profile"),
        ("finzdata", "stock_us_fundamentals"),
        ("yfinance", "stock_us_info"),
        ("yfinance", "stock_us_financials"),
    ]:
        cfg = config.type_config(source, fetch_type)
        assert "date" in (cfg.get("cli_args") or []), fetch_type
        assert "symbol" in (cfg.get("cli_args") or []), fetch_type
        assert cfg["path_dir"] == "{source}/{type}/{date_c}", fetch_type
        assert cfg["filename"] == "{symbol}", fetch_type


def test_ftshare_global_index_type():
    """D28: the old ``stock_index_hist_global`` name cannot pass D18 (period
    must be the trailing segment) and its region is not cn/hk/us, so it is
    renamed and kept on its own contract."""
    cfg = config.type_config("ftshare", "stock_index_global_hist")
    assert cfg["category"] == "hist"
    assert cfg["path_dir"] == "{source}/{type}/{start_date_c}_{end_date_c}"
    assert cfg["filename"] == "{symbol}"
    assert cfg["cli_args"] == ["symbol", "start_date", "end_date"]
    assert cfg["loop"] == "loop_global_index_code"
    assert cfg["method"] == "global_index_daily_kline"
    assert cfg["mindate"] == "2008-01-01"
    # The endpoint throttles far harder than the rest of ftshare: nine
    # consecutive calls exhausted all four keys at the source-wide 0.3s.
    assert cfg["rate_limit"] == {"interval": 2}
    assert cfg["kwargs"]["secid"] == "{symbol}"
    assert cfg["kwargs"]["limit"] == 5000
    # D26: one region per contract, so the global feed never joins the CN one.
    assert config.clean_map_for("ftshare", "stock_index_global_hist") == [
        "stk_index_ohlcv_global"
    ]


def test_ftshare_global_index_single_type():
    """D28: the daily job takes one trading day per index. Same contract and
    clean rules as hist (the row shape does not change with the window), but
    a fetch shape keyed by --date, so batch expansion cannot supply it."""
    cfg = config.type_config("ftshare", "stock_index_global_single")
    assert cfg["category"] == "single"
    assert cfg["path_dir"] == "{source}/{type}/{date_c}"
    assert cfg["filename"] == "{symbol}"
    assert cfg["cli_args"] == ["date", "symbol"]
    assert cfg["loop"] == "loop_global_index_code"
    assert cfg["method"] == "global_index_daily_kline"
    assert cfg["mindate"] == "2008-01-01"
    # Same endpoint as hist, so the same hard throttle applies.
    assert cfg["rate_limit"] == {"interval": 2}
    # limit=10 rather than 1: harmless for a one-day window, and tolerant if
    # the endpoint reads limit as "latest N rows" instead of a range cap.
    assert cfg["kwargs"] == {
        "secid": "{symbol}",
        "start_date": "{date_c}",
        "end_date": "{date_c}",
        "limit": 10,
    }
    assert config.clean_map_for("ftshare", "stock_index_global_single") == [
        "stk_index_ohlcv_global"
    ]


def test_unknown_type_returns_empty():
    assert config.type_config("baostock", "not_a_type") == {}


def test_source_defaults_are_inherited_and_overridden():
    assert config.setting("adapter.auth") == {"type": "none", "required": False}
    assert config.setting("adapter.fetch.rate_limit.interval") == 0
    assert config.setting("adapter.baostock.auth") == {"type": "none", "required": False}
    assert config.setting("adapter.baostock.fetch.rate_limit.interval") == 6


def test_setting_defaults():
    assert config.setting("fetcher.storage.base_dir") == "data/raw"
    assert config.setting("nonexistent.key", "fallback") == "fallback"


def test_app_storage_paths_and_env_override(monkeypatch):
    monkeypatch.setenv("DFX_DATA_DIR", "sandbox-data")
    config.load_config()
    assert config.setting("storage.data") == "sandbox-data"
    assert config.setting("storage.run") == "run"
    assert config.setting("storage.logs") == "run/logs"
    assert config.setting("storage.tmp") == "run/tmp"
    assert config.setting("storage.queue") == "run/queue/fetch-done"
    assert config.setting("storage.locks") == "run/locks"
    assert config.setting("storage.worker") == "run/worker"
    assert config.setting("fetcher.storage.base_dir") == "sandbox-data/raw"
    assert config.setting("fetcher.storage.done_dir") == "sandbox-data/done/fetch"
    assert config.setting("cleaner.storage.done_dir") == "sandbox-data/done/clean"
    assert config.setting("selector.storage.cache_dir") == "sandbox-data/cache"


def test_selector_arbitration_is_grouped_and_complete():
    arbitration = config.select_arbitration_config()
    assert set(arbitration) >= {
        "help",
        "source_priority",
        "on_conflict",
        "weights",
        "tolerance",
        "intra_penalty",
        "min_lineages_for_consensus",
    }
    assert config.setting("selector.filters.exclude_clean_types") == ["stk_xm"]
    assert config.select_excluded_clean_types() == ["stk_xm"]
    assert config.select_source_priority() == [
        "tushare",
        "baostock",
        "ftshare",
        "tickflow",
        "ohlcvault",
        "massive",
        "finzdata",
        "yfinance",
        "zzshare",
        "fuyao",
    ]
    assert config.select_on_conflict() == "take_priority_and_flag"
    assert config.select_tolerance() == {"abs": 0.01, "rel": 0.0001}
    assert config.select_intra_penalty() == 0.5
    assert config.select_min_lineages_for_consensus() == 2
    # No flat leftovers: all arbitration knobs live under one group.
    assert config.setting("selector.source_priority") is None
    assert config.setting("selector.weights") is None
    assert config.setting("selector.on_conflict") is None


def test_dump_config_export_honours_env():
    env = os.environ.copy()
    env["DFX_DATA_DIR"] = "exported-data"
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "utils" / "dump_config.py"),
            "--export",
            "--root",
            str(ROOT),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    values = {}
    for line in result.stdout.splitlines():
        key, raw = line.split("=", 1)
        values[key] = shlex.split(raw)[0]
    assert values["DFX_DATA_DIR"].replace("\\", "/").endswith("/exported-data")
    assert values["DFX_FETCH_BASE_DIR"].replace("\\", "/").endswith("/exported-data/raw")
    assert values["DFX_WORKER_DIR"].replace("\\", "/").endswith("/run/worker")
    assert values["DFX_EVENT_QUEUE_DIR"].replace("\\", "/").endswith(
        "/run/queue/fetch-done"
    )


# Types that can only be run via fetch_wrapper.sh with explicit args. Since
# 2026-12-26 such types are simply enabled: false (enabled means "participates
# in --cat wildcard"), so no allowlist exception is needed for batch expansion
# and the contract below requires every enabled type to be batch-expandable.
# Keep this set only to assert that any future manual-only entry is disabled.
MANUAL_ONLY_TYPES = frozenset({
    # zzshare enum-parameter types (stock_plate_rank_daily,
    # stock_finance_pit_daily, stock_ths_boards_meta,
    # stock_ths_board_members_meta) and ftshare/stock_em_board_members_meta
    # are all enabled: false; run via fetch_wrapper.sh / darwin-fetch with
    # explicit --plate-type / --finance-table / --board-kind / --board-code.
})

# What batch expansion can supply for each expansion shape.
BATCH_SUPPLIED_ARGS = {
    # Non-loop range units are expanded once from --start-date/--end-date (the
    # shell's unsatisfied_arg check already supplies both).
    False: {"date", "start_date", "end_date"},   # cross-section / range units
    # loop units also carry --date: the batch outer loop expands it per date
    # and hands it to each per-symbol wrapper (mirrors unsatisfied_arg_into).
    True: {"date", "symbol", "start_date", "end_date"},
}


def test_every_enabled_type_is_batch_expandable():
    """Config contract: every enabled type's cli_args must be fully supplyable
    by one of the two batch expansion shapes. Manual-only enum types must set
    enabled: false rather than being exempted via an allowlist, otherwise every
    --cat run emits SKIP-TYPE and config_skip>0."""
    config.load_config()
    problems = []
    for source in config.sources():
        for ftype in config.list_types(source):
            cfg = config.type_config(source, ftype) or {}
            if not cfg.get("enabled", True):
                continue
            supplied = BATCH_SUPPLIED_ARGS[bool(cfg.get("loop"))]
            cli_args = cfg.get("cli_args") or []
            unsatisfied = [a for a in cli_args if a not in supplied]
            if unsatisfied:
                problems.append(
                    f"{source}/{ftype}: cli_args={cli_args} "
                    f"unsatisfied={unsatisfied} (loop={bool(cfg.get('loop'))})"
                )
    assert not problems, (
        "enabled types whose cli_args batch expansion cannot supply "
        "(set enabled: false and run via fetch_wrapper.sh with explicit args):\n"
        + "\n".join(problems)
    )


def test_manual_only_types_exist_are_disabled_and_unsatisfiable():
    """The manual-only allowlist must stay honest: every entry exists, is
    disabled from --cat, and really cannot be supplied by batch expansion."""
    config.load_config()
    for source, ftype in MANUAL_ONLY_TYPES:
        cfg = config.type_config(source, ftype)
        assert cfg, f"MANUAL_ONLY_TYPES entry {source}/{ftype} does not exist"
        assert not cfg.get("enabled", True), f"{source}/{ftype} must be enabled: false"
        supplied = BATCH_SUPPLIED_ARGS[bool(cfg.get("loop"))]
        cli_args = cfg.get("cli_args") or []
        unsatisfied = [a for a in cli_args if a not in supplied]
        assert unsatisfied, (
            f"{source}/{ftype} is now batch-expandable; remove it from MANUAL_ONLY_TYPES"
        )


def test_clean_mappings_reference_existing_contracts():
    """Every clean mapping output must name a real clean.d contract; every
    contract must build (imports/merges resolve) after the full migration."""
    config.load_config()
    contracts = config.list_clean_types()
    assert len(contracts) >= 30, f"expected the full old-fetch migration, got {len(contracts)}"
    problems = []
    for source in config.sources():
        for ftype in config.list_types(source):
            for output in config.clean_map_for(source, ftype):
                if output not in contracts:
                    problems.append(f"{source}/{ftype} -> unknown clean type {output}")
    assert not problems, "mappings reference missing contracts:/n" + "\n".join(problems)


# ---- naming conventions (D18 fetch types / D26 clean types) ----

# D18: {asset}_{region?}_{data}_{period?} — region sits right after asset;
# ohlcv data is elided; static profile types omit the period tail;
# 1m/5m are valid periods; cn region is elided.
_FETCH_ALLOWED_ASSETS = {"stock", "etf", "gold"}
_FETCH_ALLOWED_REGIONS = {"hk", "us"}
_FETCH_ALLOWED_PERIODS = {"daily", "hist", "snapshot", "meta", "single", "1m", "5m"}
# Data kinds that are static profiles (period tail omitted by design).
_FETCH_PROFILE_DATA = {
    "info", "actions", "financials", "profile", "fundamentals", "code",
    "valuation",
}
# Data kinds that may appear with a period tail (time series).
_FETCH_TIMESERIES_DATA = {
    "ohlcv", "adj", "fundamentals", "limit", "suspend", "market", "index",
    "index_basic", "valuation",
}
# clean.d contracts whose file stem deliberately differs from the clean_type
# key (shared field bases, not data contracts).
_CLEAN_D_STEM_EXEMPT = {"stk_base", "stk_meta"}


def _parse_fetch_type(t: str):
    """Return (asset, region, data, period) per D18; None on hard failure.

    Region (hk/us) must be the segment right after the asset. cn is elided.
    """
    parts = t.split("_")
    if len(parts) < 2 or parts[0] not in _FETCH_ALLOWED_ASSETS:
        return None
    rest = parts[1:]
    region = "cn"
    if rest and rest[0] in _FETCH_ALLOWED_REGIONS:
        region = rest[0]
        rest = rest[1:]
    elif any(seg in _FETCH_ALLOWED_REGIONS for seg in rest):
        return None  # region appears but not right after asset -> D18 violation
    period = None
    if rest and rest[-1] in _FETCH_ALLOWED_PERIODS:
        period = rest[-1]
        rest = rest[:-1]
    data = "_".join(rest) if rest else "ohlcv"
    if not data:
        return None
    return region, data, period


def test_fetch_types_follow_d18_region_after_asset():
    """D18 locks region right after the asset: stock_us_daily / stock_hk_hist
    / stock_us_info are all in this order (14/14 as of D26); the inverse
    order (stock_adj_hk_hist) must not come back."""
    config.load_config()
    problems = []
    # tufile mirrors 185 raw Tushare archive APIs. It reuses D18 names where a
    # market-facing equivalent exists, but fund/futures/options/macro archives
    # have no D18 asset slot, so their domain-prefixed API names are exempt.
    naming_exempt_sources = {"tufile"}
    for source in config.sources():
        if source in naming_exempt_sources:
            continue
        for ftype in config.list_types(source):
            parsed = _parse_fetch_type(ftype)
            if parsed is None:
                problems.append(f"{source}/{ftype}: not parseable as D18")
                continue
            region, data, period = parsed
            if period is None and data not in _FETCH_PROFILE_DATA:
                problems.append(
                    f"{source}/{ftype}: no period tail and '{data}' is not a "
                    "static profile data kind"
                )
    assert not problems, "fetch types violate D18:\n" + "\n".join(problems)


def test_clean_d_file_stem_matches_contract_key():
    """D26: clean.d/{name}.json declares contract(s) keyed by name, except
    the shared field bases (stk_base/stk_meta, which mount 'base')."""
    import json

    import darwin_fetcher.constants as constants

    contract_dir = constants.CONFIG_DIR / "clean.d"
    problems = []
    for path in sorted(contract_dir.glob("*.json")):
        if path.stem in _CLEAN_D_STEM_EXEMPT:
            continue
        doc = json.loads(path.read_text(encoding="utf-8"))
        keys = [k for k in doc if k not in ("help", "mount", "import")]
        if keys != [path.stem]:
            problems.append(f"{path.name}: top-level keys {keys} != ['{path.stem}']")
    assert not problems, "clean.d file/key drift:/n" + "\n".join(problems)


def test_fuyao_auth_uses_ths_token():
    """The key is a long-lived .env entry (THS_TOKEN); the REST header is
    X-api-key, so the credential field is `api_key`, not `token`."""
    auth = config.auth_config("fuyao")
    assert auth["env"] == "THS_TOKEN"
    assert auth["cred_key"] == "api_key"
    assert auth["required"] is True


def test_fuyao_finance_types_fetch_full_history_per_symbol():
    """Statements are per-symbol full-history pulls, not per-date slices: the
    range in path_dir is only a storage key. limit=20 is the upstream ceiling
    (default 4, max 20); range mode exists but caps at a 10-year window."""
    for ftype in (
        "stock_finance_income_hist",
        "stock_finance_balance_hist",
        "stock_finance_cashflow_hist",
    ):
        cfg = config.type_config("fuyao", ftype)
        assert cfg["category"] == "hist"
        assert cfg["loop"] == "loop_symbols_from_stock_code"
        assert cfg["kwargs"]["thscode"] == "{symbol}"
        assert cfg["kwargs"]["period"] == "annual"
        assert cfg["kwargs"]["limit"] == 20


def test_fuyao_adj_event_has_no_date_window():
    """The event stream endpoint takes no start/end; passing the hist range
    would be silently ignored upstream, so the kwargs must stay symbol-only."""
    cfg = config.type_config("fuyao", "stock_adj_event_hist")
    assert cfg["kwargs"] == {"thscode": "{symbol}"}


def test_fuyao_hot_snapshot_keeps_filename_date_c():
    """filename must stay {date_c}. The clean stage injects trade_date from
    `unit`, which is the file stem: naming the file {type} made the middleware
    write trade_date='stock_hot_daily' and the contract then failed."""
    cfg = config.type_config("fuyao", "stock_hot_daily")
    assert cfg["filename"] == "{date_c}"
    assert cfg["cli_args"] == ["date"]
    assert "loop" not in cfg
    assert cfg["kwargs"] == {"period": "day", "limit": 100}


def test_rate_limit_resolves_per_key_across_type_source_and_common(monkeypatch):
    """A type that sets only `interval` must inherit the source's retry knobs.

    Per-source files replace the whole rate_limit block, so block-level
    precedence would drop every field the type does not repeat.
    """
    blocks = {
        "adapter.baostock.fetch.rate_limit": {
            "interval": 6, "page_interval": 0.3, "max_retries": 5,
        },
        "adapter.fetch.rate_limit": {"interval": 0, "retry_interval": 1.5},
    }
    monkeypatch.setattr(config, "get_config", lambda path, default=None: blocks.get(path, default))
    resolved = config.rate_limit("baostock", {"rate_limit": {"interval": 2}})
    assert resolved["interval"] == 2.0          # type wins
    assert resolved["page_interval"] == 0.3     # from the source
    assert resolved["max_retries"] == 5         # from the source
    assert resolved["retry_interval"] == 1.5    # from the common block
    assert resolved["retry_backoff"] == 2.0     # fallback


def test_rate_limit_falls_back_when_nothing_is_configured(monkeypatch):
    monkeypatch.setattr(config, "get_config", lambda path, default=None: default)
    resolved = config.rate_limit("unknown_source", None)
    assert resolved == {
        "interval": 0.0,
        "page_interval": 0.0,
        "max_retries": 3,
        "retry_interval": 0.5,
        "retry_backoff": 2.0,
    }


def test_rate_limit_ignores_junk_values(monkeypatch):
    blocks = {"adapter.x.fetch.rate_limit": {"max_retries": "many", "interval": "1.5"}}
    monkeypatch.setattr(config, "get_config", lambda path, default=None: blocks.get(path, default))
    resolved = config.rate_limit("x", None)
    assert resolved["max_retries"] == 3   # unparseable -> fallback
    assert resolved["interval"] == 1.5    # numeric string still works


def test_validate_loop_names_rejects_unknown_handler(monkeypatch):
    monkeypatch.setattr(config, "sources", lambda: ["demo"])
    monkeypatch.setattr(config, "list_types", lambda source: ["bad"])
    monkeypatch.setattr(config, "type_config", lambda source, ftype: {"loop": "loop_missing"})
    with pytest.raises(ConfigError, match="loop_missing"):
        config.validate_loop_names()


def test_validate_loop_names_accepts_empty_known_and_import_refs(monkeypatch):
    monkeypatch.setattr(config, "sources", lambda: ["demo"])
    monkeypatch.setattr(config, "list_types", lambda source: ["empty", "known", "external"])
    loops = {
        "empty": "",
        "known": "loop_symbols_from_stock_code",
        "external": "my_pkg.loops:drop_bj",
    }
    monkeypatch.setattr(config, "type_config", lambda source, ftype: {"loop": loops[ftype]})
    config.validate_loop_names()


def test_every_matrix_exchange_is_a_known_calendar():
    """The adapter matrix's exchange field is a calendar-name contract.

    yfinance/gold_us_hist used to carry "COMEX", which darwin_calendar cannot
    resolve: is_trading_day raised UnknownExchangeError and exchange_timezone
    silently fell back to UTC+08:00, stamping manifests with the wrong zone.
    COMEX metals share NYSE's full-day holidays exactly (CME defers to
    NYSE/SIFMA) and sit in America/New_York, so the config maps COMEX -> NYSE.
    This contract test keeps any future exchange value honest.
    """
    from darwin_calendar import EXCHANGE_MAP, is_trading_day

    for src in config.sources():
        for ftype in config.list_types(src):
            tc = config.type_config(src, ftype) or {}
            exchange = (tc.get("exchange") or "").strip()
            if not exchange:
                continue
            assert exchange in EXCHANGE_MAP, f"{src}/{ftype}: unknown calendar {exchange}"

    # The mapping must actually resolve: NYSE timezone for the COMEX gold type.
    from darwin_fetcher.dates import exchange_tz_for

    tz = exchange_tz_for("yfinance", "gold_us_hist")
    assert str(tz) == "America/New_York"
    # Christmas 2026 is an NYSE (and therefore COMEX) full holiday.
    assert not is_trading_day("20261225", "NYSE")


def test_tushare_index_dailybasic_renders_trade_date():
    """index_dailybasic requires trade_date or ts_code; an empty kwargs sends
    no arguments and fails with exit 1 (AdapterDataError)."""
    from darwin_fetcher.request import build_request

    tc = config.type_config("tushare", "stock_index_basic_daily")
    req = build_request(
        source="tushare",
        type_config=tc,
        cli_args={"date": "2026-12-16"},
        fetch_type="stock_index_basic_daily",
    )
    assert req.method == "index_dailybasic"
    assert req.params.get("trade_date") == "20261216"


def test_preclose_and_change_rate_contracts():
    """Source preclose and multi-period returns land in dedicated clean
    contracts used as downstream comparison baselines."""
    config.load_config()

    pre = config.clean_type_config("stk_preclose")
    assert pre["enabled"] is True
    assert pre["output"] == ["symbol", "trade_date", "close_prev"]
    assert pre["fields"]["close_prev"]["type"] == "price"

    cr = config.clean_type_config("stk_change_rate")
    assert cr["enabled"] is True
    assert cr["output"] == [
        "symbol",
        "trade_date",
        "change_rate_day5",
        "change_rate_day10",
        "change_rate_day20",
        "change_rate_day60",
        "change_rate_day120",
        "change_rate_ytd",
    ]
    for col in cr["output"][2:]:
        assert cr["fields"][col]["type"] == "float"

    # Both sources normalize to close_prev = close(t-1), distinct from close_adj.
    assert config.clean_field_rules("baostock", "stock_daily")["mapping"]["preclose"] == "close_prev"
    assert config.clean_field_rules("ftshare", "stock_snapshot")["mapping"]["prev_close"] == "close_prev"
    assert "stk_preclose" in config.clean_map_for("baostock", "stock_daily")
    assert "stk_preclose" in config.clean_map_for("baostock", "stock_hist")
    assert "stk_preclose" in config.clean_map_for("ftshare", "stock_snapshot")
    assert "stk_change_rate" in config.clean_map_for("ftshare", "stock_snapshot")

    # derive compares its self-computed close_prev against the source contract.
    close_cfg = config.get_config("selector.select_type.stk_close")
    assert {"clean_type": "stk_preclose", "lag": 0} in close_cfg["depends_on"]
    assert close_cfg["fields"]["close_prev"]["expect_zero"] == (
        "close_prev - stk_preclose.close_prev"
    )
    assert close_cfg["fields"]["close_prev"]["tolerance"] == 0.01


def test_suspicious_empty_exempt_and_lhb_trade_date_context():
    exempt = config.suspicious_empty_exempt()
    assert "tushare/stock_suspend_hist" in exempt
    assert "baostock/stock_adj_hist" in exempt
    assert "finzdata/stock_us_valuation" in exempt
    assert "fuyao/stock_adj_event_hist" in exempt
    # Current-day market data must stay as WARNING readiness signals.
    assert "baostock/stock_daily" not in exempt
    assert "zzshare/stock_lhb_daily" not in exempt
    assert "tushare/stock_index_single" not in exempt
    # zzshare LHB lacks trade_date in the raw payload; fill from the unit date.
    assert config.get_config(
        "cleaner.zzshare.clean.types.stock_lhb_daily.context"
    ) == {"trade_date": "unit"}
