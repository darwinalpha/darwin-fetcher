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
