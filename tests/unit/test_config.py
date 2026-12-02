"""Unit tests for configuration loading and DSL merging."""

from __future__ import annotations

from darwin_fetcher import config_loader


def test_type_config_merges_daily_defaults():
    cfg = config_loader.type_config("baostock", "stock_daily")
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
    "stock_code_meta",
    "stock_daily",
    "stock_hist",
    "stock_hist_5m",
    "stock_index_hist",
    "stock_index_single",
    "stock_single_5m",
]


def test_list_types():
    assert config_loader.list_types("baostock") == EXPECTED_TYPES


def test_type_config_merges_hist_defaults():
    cfg = config_loader.type_config("baostock", "stock_hist")
    assert cfg["category"] == "hist"
    assert cfg["path_dir"] == "{source}/{type}/{start_date_c}_{end_date_c}"
    assert cfg["filename"] == "{symbol}"
    assert cfg["cli_args"] == ["symbol", "start_date", "end_date"]
    assert cfg["loop"] == "loop_symbols_from_stock_code_no_bj"
    assert cfg["item_arg"] == "symbol"
    assert cfg["enabled"] is True


def test_type_config_merges_single_defaults():
    cfg = config_loader.type_config("baostock", "stock_index_single")
    assert cfg["category"] == "single"
    assert cfg["path_dir"] == "{source}/{type}/{date_c}"
    assert cfg["filename"] == "{symbol}"
    assert cfg["loop"] == "loop_index_code"
    assert cfg["enabled"] is True


def test_type_config_merges_meta_defaults():
    cfg = config_loader.type_config("baostock", "stock_code_meta")
    assert cfg["category"] == "meta"
    assert cfg["path_dir"] == "{source}/{type}/{date_c}"
    assert cfg["filename"] == "{type}"
    assert cfg["kwargs"] == {"day": "{date}"}


def test_type_specific_overrides():
    assert config_loader.type_config("baostock", "etf_daily")["mindate"] == "2026-01-05"
    assert config_loader.type_config("baostock", "stock_index_hist")["mindate"] == "2005-01-01"
    assert config_loader.type_config("baostock", "stock_hist_5m")["enabled"] is False
    assert config_loader.type_config("baostock", "stock_single_5m")["enabled"] is False


def test_stock_calendar_not_migrated():
    assert "stock_calendar" not in config_loader.list_types("baostock")


def test_other_args_definitions():
    args = config_loader.other_args()
    assert set(args) == {"symbol", "start-date", "end-date"}
    assert all(arg["type"] == "str" for arg in args.values())


def test_sources():
    assert config_loader.sources() == [
        "baostock", "tushare", "ohlcvault", "tickflow", "ftshare",
        "massive", "finzdata", "yfinance",
    ]


def test_massive_types():
    assert config_loader.list_types("massive") == [
        "stock_us_code_meta",
        "stock_us_daily",
        "stock_us_hist",
    ]
    cfg = config_loader.type_config("massive", "stock_us_daily")
    assert cfg["method"] == "grouped"
    assert cfg["kwargs"]["adjusted"] is False
    assert cfg["kwargs"]["include_otc"] is False
    assert cfg["path_dir"] == "{source}/{type}/{date_c}"
    assert config_loader.setting("adapter.massive.fetch.rate_limit.interval") == 12


def test_finzdata_types():
    assert config_loader.list_types("finzdata") == [
        "stock_us_adj_daily",
        "stock_us_fundamentals",
        "stock_us_profile",
        "stock_us_valuation",
    ]
    cfg = config_loader.type_config("finzdata", "stock_us_adj_daily")
    assert cfg["method"] == "prices"
    assert cfg["kwargs"]["adjust"] == "all"
    assert config_loader.setting("adapter.finzdata.fetch.rate_limit.interval") == 0
    assert "stock_us_daily" not in config_loader.list_types("finzdata")
    # Static metadata types have no date dependency.
    profile = config_loader.type_config("finzdata", "stock_us_profile")
    assert profile["cli_args"] == ["symbol"]
    assert profile["path_dir"] == "{source}/{type}"
    assert profile["filename"] == "{symbol}"
    fundamentals = config_loader.type_config("finzdata", "stock_us_fundamentals")
    assert fundamentals["cli_args"] == ["symbol"]
    assert fundamentals["kwargs"]["ticker"] == "{symbol}"


def test_yfinance_types():
    assert config_loader.list_types("yfinance") == [
        "stock_us_1m",
        "stock_us_actions",
        "stock_us_daily",
        "stock_us_financials",
        "stock_us_hist",
        "stock_us_info",
    ]
    daily = config_loader.type_config("yfinance", "stock_us_daily")
    assert daily["method"] == "download"
    assert daily["kwargs"]["tickers"] == "{symbol}"
    # auto_adjust=false keeps both raw Close and Adj Close, so no separate adj type is needed.
    assert daily["kwargs"]["auto_adjust"] is False
    assert "stock_us_adj_daily" not in config_loader.list_types("yfinance")
    assert config_loader.setting("adapter.yfinance.fetch.rate_limit.interval") == 2
    # 1-minute bars are configured but disabled.
    assert config_loader.type_config("yfinance", "stock_us_1m")["enabled"] is False
    assert config_loader.type_config("yfinance", "stock_us_1m")["kwargs"]["interval"] == "1m"
    # Static metadata types have no date dependency.
    info = config_loader.type_config("yfinance", "stock_us_info")
    assert info["method"] == "info"
    assert info["cli_args"] == ["symbol"]
    assert info["path_dir"] == "{source}/{type}"
    assert info["filename"] == "{symbol}"


def test_auth_config():
    assert config_loader.auth_config("baostock") == {"type": "none", "required": False}
    assert config_loader.auth_config("yfinance")["type"] == "none"
    assert config_loader.auth_config("yfinance")["required"] is False
    massive_auth = config_loader.auth_config("massive")
    assert massive_auth["env"] == "MASSIVE_API_KEY"
    assert massive_auth["required"] is True
    finz_auth = config_loader.auth_config("finzdata")
    assert finz_auth["env"] == "FINZDATA_API_KEY"
    assert finz_auth["multi"] is True


def test_cli_args_contains_core_params():
    args = config_loader.cli_args()
    for name in ("source", "type", "date", "root", "overwrite", "dry-run", "list-types"):
        assert name in args


def test_unknown_type_returns_empty():
    assert config_loader.type_config("baostock", "not_a_type") == {}


def test_source_defaults_are_inherited_and_overridden():
    assert config_loader.setting("adapter.auth") == {"type": "none", "required": False}
    assert config_loader.setting("adapter.fetch.rate_limit.interval") == 0
    assert config_loader.setting("adapter.baostock.auth") == {"type": "none", "required": False}
    assert config_loader.setting("adapter.baostock.fetch.rate_limit.interval") == 6


def test_setting_defaults():
    assert config_loader.setting("fetcher.storage.raw_dir") == "data/raw"
    assert config_loader.setting("nonexistent.key", "fallback") == "fallback"


# Types that can only be run via fetch_wrapper.sh with explicit args: batch
# expansion has no shape that supplies their full cli_args. Every entry here
# must be a conscious decision, documented in docs/batch-guide.cn.md.
MANUAL_ONLY_TYPES = frozenset({
    # cli_args=[date, symbol] without loop: --symbol is a comma-separated
    # ticker list (wide table), not a per-symbol loop expansion shape.
    ("yfinance", "stock_us_daily"),
    # cli_args=[date, symbol] with loop: loop units carry --symbol and the
    # start/end range but no --date (single-snapshot-per-symbol type).
    ("baostock", "stock_index_single"),
})

# What batch expansion can supply for each expansion shape.
BATCH_SUPPLIED_ARGS = {
    False: {"date"},                             # cross-section units
    True: {"symbol", "start_date", "end_date"},  # loop units
}


def test_every_enabled_type_is_batch_expandable_or_manual_only():
    """Config contract: a type's cli_args must be fully supplyable by one of
    the two batch expansion shapes, or the type must be explicitly listed in
    MANUAL_ONLY_TYPES. Guards against configs that silently expand into units
    which can only fail at the wrapper tier (exit 2)."""
    config_loader.load_config()
    problems = []
    for source in config_loader.sources():
        for ftype in config_loader.list_types(source):
            cfg = config_loader.type_config(source, ftype) or {}
            if not cfg.get("enabled", True):
                continue
            supplied = BATCH_SUPPLIED_ARGS[bool(cfg.get("loop"))]
            cli_args = cfg.get("cli_args") or []
            unsatisfied = [a for a in cli_args if a not in supplied]
            if unsatisfied and (source, ftype) not in MANUAL_ONLY_TYPES:
                problems.append(
                    f"{source}/{ftype}: cli_args={cli_args} "
                    f"unsatisfied={unsatisfied} (loop={bool(cfg.get('loop'))})"
                )
    assert not problems, (
        "enabled types whose cli_args batch expansion cannot supply "
        "(add to MANUAL_ONLY_TYPES only as a documented decision):\n"
        + "\n".join(problems)
    )


def test_manual_only_types_exist_and_are_unsatisfiable():
    """The allowlist must stay honest: every entry exists, is enabled, and
    really cannot be supplied by batch expansion (no stale exceptions)."""
    config_loader.load_config()
    for source, ftype in MANUAL_ONLY_TYPES:
        cfg = config_loader.type_config(source, ftype)
        assert cfg, f"MANUAL_ONLY_TYPES entry {source}/{ftype} does not exist"
        assert cfg.get("enabled", True), f"{source}/{ftype} is disabled; remove from allowlist"
        supplied = BATCH_SUPPLIED_ARGS[bool(cfg.get("loop"))]
        cli_args = cfg.get("cli_args") or []
        unsatisfied = [a for a in cli_args if a not in supplied]
        assert unsatisfied, (
            f"{source}/{ftype} is now batch-expandable; remove it from MANUAL_ONLY_TYPES"
        )


def test_clean_mappings_reference_existing_contracts():
    """Every clean mapping output must name a real clean.d contract; every
    contract must build (imports/merges resolve) after the full migration."""
    config_loader.load_config()
    contracts = config_loader.list_clean_types()
    assert len(contracts) >= 30, f"expected the full old-fetch migration, got {len(contracts)}"
    problems = []
    for source in config_loader.sources():
        for ftype in config_loader.list_types(source):
            for output in config_loader.clean_map_for(source, ftype):
                if output not in contracts:
                    problems.append(f"{source}/{ftype} -> unknown clean type {output}")
    assert not problems, "mappings reference missing contracts:/n" + "\n".join(problems)
