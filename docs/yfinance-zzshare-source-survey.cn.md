# yfinance + zzshare 新数据类型调研

日期：2026-12-04
状态：调研 + 方案（未实施代码，实施清单见文末）

## 0. 结论摘要

| 数据源 | SDK | 认证 | 现有类型 | 本次新增候选 |
|---|---|---|---|---|
| yfinance 1.8.0 | `Ticker` 属性/方法 | 无需 key | 6 类（US 日线/1m/info/actions/financials/daily 截面） | **4 类**：期权链、财报日历、机构持仓、实时快照 |
| zzshare 0.4.19 | `DataApi`（tushare 风格 REST） | token（匿名可试读） | 0 类（未接入） | **6 类**：涨停复盘、龙虎榜、板块体系、市场情绪、估值、PIT 财务 |

D20c 决策（zzshare 后置、候选六类新增）与本次实测结论一致；本报告即"阶段 3 完成后的评估"输入。

## 1. yfinance：现有配置没有的类型（实测）

### 1.1 现有类型（不重复）

`stock_us_daily`（截面+Adj Close）、`stock_us_hist`（单标的日线）、`stock_us_1m`（分钟）、`stock_us_info`（公司档案 189 字段）、`stock_us_actions`（分红+拆股）、`stock_us_financials`（年报三表）。

### 1.2 新增候选（全部实测通过，AAPL）

| 类型 | SDK 调用 | 返回 | 现契约对照 | 备注 |
|---|---|---|---|---|
| `stock_us_options` | `Ticker.option_chain(expiry)` | calls/puts DataFrame（69 行 × 14 列：strike/lastPrice/bid/ask/volume/openInterest/impliedVolatility/...） | 无 | 期权链；先 `options` 拿到期日列表再拉链。数据量大，建议 loop 单标的单到期日 |
| `stock_us_earnings_dates` | `Ticker.earnings_dates` | DataFrame（25 行：EPS Estimate/Reported EPS/Surprise%，index=财报时间） | 无 | 财报日历+历史业绩；darwin-calendar 相关 |
| `stock_us_holders` | `Ticker.institutional_holders` | DataFrame（10 行：Holder/pctHeld/Shares/Value/pctChange） | 无 | 机构持仓（quarterly）；`major_holders`/`mutualfund_holders`/`insider_*` 同族 |
| `stock_us_snapshot` | `Ticker.fast_info` | dict（lastPrice/marketCap/currency/exchange） | 无 | 实时快照（单标的一行）；盘中增量价值高 |

### 1.3 已在 `_TICKER_METHODS` 白名单，仅缺配置

collector 的 `YfinanceAdapter._TICKER_METHODS` 已包含 `option_chain`/`options`/`earnings_dates`/`institutional_holders`/`fast_info`——**无需改 adapter 代码**，只加 fetch 类型 + cleaner 映射 + 契约。注意：
- `option_chain` 需要 `expiration` 位置参数（ticker 方法带参调用，adapter 支持 callable target）
- `fast_info` 是属性（非 callable），adapter 已处理（`result = target(**kw) if callable(target) else target`）
- 期权链两次调用（options→chain）在单 fetch 类型里做不到——配置层用 `option_chain` 一个方法 + 模板传 `date`（到期日）作为参数

### 1.4 建议配置（adapters/yfinance.json 追加）

```json
"stock_us_options": {
  "merge": "${this.fetch.defaults.single}",
  "help": "One US ticker's option chain for one expiration date (calls+puts)",
  "method": "option_chain",
  "cli_args": ["symbol", "date"],
  "path_dir": "{source}/{type}",
  "filename": "{symbol}_{date_c}",
  "loop": "loop_symbols_from_stock_code",
  "kwargs": {
    "symbol": "{symbol}",
    "expiration": "{date}"
  }
},
"stock_us_earnings_dates": {
  "merge": "${this.fetch.defaults.single}",
  "help": "One US ticker's earnings dates with EPS estimates and surprises",
  "method": "earnings_dates",
  "cli_args": ["symbol"],
  "path_dir": "{source}/{type}",
  "filename": "{symbol}",
  "loop": "loop_symbols_from_stock_code",
  "kwargs": { "symbol": "{symbol}" }
},
"stock_us_holders": {
  "merge": "${this.fetch.defaults.single}",
  "help": "One US ticker's top institutional holders (quarterly snapshot)",
  "method": "institutional_holders",
  "cli_args": ["symbol"],
  "path_dir": "{source}/{type}",
  "filename": "{symbol}",
  "loop": "loop_symbols_from_stock_code",
  "kwargs": { "symbol": "{symbol}" }
},
"stock_us_snapshot": {
  "merge": "${this.fetch.defaults.single}",
  "help": "One US ticker's realtime fast_info snapshot (lastPrice/marketCap/currency/exchange)",
  "method": "fast_info",
  "cli_args": ["symbol"],
  "path_dir": "{source}/{type}",
  "filename": "{symbol}",
  "loop": "loop_symbols_from_stock_code",
  "kwargs": { "symbol": "{symbol}" }
}
```

契约（clean.d）与映射（cleaners/yfinance.json）：
- `stk_ohlcv_us_opt`（新契约：contract_symbol/strike/last_price/bid/ask/volume/open_interest/implied_vol/in_the_money/expiry/cp_flag）
- `stk_earnings`（新契约：symbol/earn_date/eps_estimate/eps_reported/surprise_pct）
- `stk_holders`（新契约：symbol/report_date/holder/pct_held/shares/value）
- `stk_snapshot`（新契约：symbol/last_price/market_cap/currency/exchange/ts）——也可先不落契约（参照 actions/financials/info 的"有类型无映射"模式）

## 2. zzshare：全源调研（实测）

### 2.1 SDK 形态

- `pip install zzshare`（PyPI 0.4.19），`DataApi(token)`，token 从 `ZZSHARE_TOKEN` 环境变量读，header 为 `sdk-key`；**未配 token 时自动降级 'anonymous'，免费接口可直接试读**（实测全部通过，除 `trend_minute` 返回 `ApiAuthError Not authenticated`）
- tushare 风格：`zzshare.daily(ts_code=, start_date=, end_date=)`、`zzshare.query(api_name, params)`
- GET + 内置重试（429/5xx 指数退避 3 次）；部分接口自带 post_process 转 DataFrame，其余返回 list[dict]/dict
- **数据 API 与 tushare pro 兼容命名**（daily/stock_basic 等），新 SDK 主要是情绪/涨停/板块等"盘后复盘"增量

### 2.2 SHORTCUTS 全景（60+ 接口）与实测结果

| 类别 | 接口 | 实测 | 现契约对照 | 数据特征 |
|---|---|---|---|---|
| **涨停复盘** | `uplimit_stocks(date1)` | ✅ 4604 条 | 无 | 全市场涨停记录：up_limit_type(首板/连板)/up_limit_time/plate_code/next_open_pct/next_close_pct/竞价数据（auction_*）——**次日表现回填** |
| | `uplimit_hot(date1)` | ✅ dict | 无 | 涨停热点板块 + 连板梯队（嵌套 list） |
| | `review_uplimit_reason_open(date1)` | ✅ 4403 条 | 无 | 每只涨停股的涨停原因长文本（逻辑分析） |
| | `stock_uplimit_reason_history(code)` | — | 无 | 个股历史涨停记录 |
| | `uplimit_market_value(date1,date2)` | ✅ list | 无 | 涨停板市值分布统计 |
| **龙虎榜** | `lhb_list(date1)` | ✅ 74 条 | 无 | 上榜概览：buy_in/turnover/concepts(带码)/up_desc/d3(3日涨幅) |
| | `lhb_detail(date1,stock_code)` | — | 无 | 席位买卖明细 |
| | `lhb_trader_history(trader_name,...)` | — | 无 | 游资席位历史轨迹 |
| **板块体系** | `ths_boards(kind,date)` | ✅ dict(items=[]) | `stk_pool` 可承载 | 同花顺行业(kind=industry)/概念(concept) 多级列表：plate_code/plate_name/level/parent |
| | `ths_board_members(kind,code,date,history)` | — | `stk_pool_member` 可承载 | 成分股 + 调入调出历史（time_in/time_out）——**PIT 成分** |
| | `plates_rank(plate_type,date1,limit)` | ✅ list | 无 | 板块热度排名：score/rate/speed/trade_money/money_leader_buy/sell/volume_ration |
| | `plates_trend(plate_type,code,start,end)` | ✅ list | 无 | 板块日级走势+热度+主力资金 |
| | `plates_stocks(plate_type,code,date)` | ✅ 1136 条 | `stk_pool_member` 可承载 | 开盘啦板块成分（time_in/time_out） |
| | `plate_kline` / `topic_kline` | — | `stk_index_ohlcv` 可承载 | 板块/题材合成指数 K 线 |
| **市场情绪** | `market_sentiment(date1,date2)` | ✅ list | 无 | 情绪指数 OHLC（p_open/p_close/p_high/p_low） |
| | `market_hot_sentiment` | — | 无 | 热度情绪 K 线 |
| | `updown_distribution(date1)` | ✅ dict | 无 | 涨跌家数分布 + 涨停/跌停/炸板统计（嵌套 dict） |
| | `uplimit_trend(date1)` | — | 无 | 涨停家数趋势+赚钱效应 |
| | `sentiment_hot_day` / `ths_hot_top` | — | 无 | 人气热点排名 / 同花顺热搜 |
| | `market_style(date1)` | — | 无 | 市场风格评估 |
| **估值/财务** | `finance_valuation(date_value)` | ✅ 5224 行 DataFrame | **`stk_valuation` 部分对照**（pe/pe_ttm?/pb/ps/总市值/流通市值/换手率，但字段名不同：pe_ratio/pe_ratio_lyr/pb_ratio/ps_ratio/market_cap/circulating_market_cap/turnover_ratio） | 全市场单日估值截面 |
| | `finance_pit(table,trade_date)` | ✅ 5540 行 | 无（`stk_corp` 只有高管档案） | **PIT 财务**：income/balance/cash_flow/indicator 四表，pubDate+statDate，回测核心 |
| | `finance_indicator/income/balance/cash_flow(date)` | — | 无 | 按季度截面 |
| **日历** | `trade_days(day_start,day_end)` | ✅ list[str] | `trd_calendar` 已有（baostock 已供） | 可作备用源 |
| **行情** | `daily(ts_code,...)` | ✅ DataFrame | `stk_ohlcv` 已有（baostock/tushare/ftshare 已供） | 11 列，tushare 兼容命名 |
| | `trend_minute_date(code,date)` | ❌ ApiAuthError | `stk_1m` 已有 | 需付费权限 |

### 2.3 接入建议（对齐 D20c 六类：龙虎榜/涨停复盘/情绪/板块/资金流/PIT 财务）

**第一梯队（独特增量，匿名可用已验证，优先接）**：

| fetch 类型 | 方法 | 输出契约 | 日期参数形态 |
|---|---|---|---|
| `stock_uplimit` | `uplimit_stocks` | `stk_uplimit`（新） | `--date` 截面 |
| `stock_uplimit_reason` | `review_uplimit_reason_open` | `stk_uplimit_reason`（新） | `--date` 截面 |
| `stock_lhb` | `lhb_list` | `stk_lhb`（新） | `--date` 截面 |
| `stock_plate_rank` | `plates_rank` | `stk_plate_rank`（新） | `--date` 截面 |
| `stock_sentiment` | `market_sentiment` | `stk_sentiment`（新） | `--start-date/--end-date` 区间 |
| `stock_valuation` | `finance_valuation` | `stk_valuation`（**复用现有**，字段映射 pe_ratio→pe、pb_ratio→pb、ps_ratio→ps、market_cap→total_mv、circulating_market_cap→circ_mv、turnover_ratio→turnover_rate） | `--date` 截面 |
| `stock_finance_pit` | `finance_pit` | `stk_finance_pit`（新；table∈income/balance/cash_flow/indicator 四选一，进 filename） | `--date`（交易日）截面 |

**第二梯队（board/member 走池契约）**：
- `stock_ths_boards` → `stk_pool`（source=THS，pool_type=industry/concept，plate_code→pool_code，plate_name→pool_name，industry_level→pool_level，parent_plate_code→parent_code）
- `stock_ths_board_members` / `stock_plates_stocks` → `stk_pool_member`（source=THS/EM_KPL）

**暂缓**：`trend_minute*`（付费）、`lhb_detail`/`lhb_trader_history`（list 深嵌套，契约设计成本高）、AI 报告/题材库 topic_*（非结构化）、资金流 stock_moneyflow/market_mf（SDK 注释掉未开放）。

### 2.4 collector 需要**新增代码**：zzshare adapter

zzshare 未在 `darwin-collector` 注册——这是两个数据源里唯一需要写 adapter 的地方。方案：

```python
# darwin-collector/src/darwin_collector/adapters/zzshare/adapter.py
"""Zzshare adapter (tushare-style REST, sdk-key auth, env ZZSHARE_TOKEN)."""

from typing import Any, Dict, Optional
import pandas as pd

from ...exceptions import (
    AdapterAuthError, AdapterDataError, AdapterNetworkError, AdapterRateLimitError,
)
from ...types import PaginationMode
from ..base import BaseAdapter

__all__ = ["ZzshareAdapter"]


class ZzshareAdapter(BaseAdapter):
    pagination_mode = PaginationMode.NONE  # SDK 内置重试；单次返回完整数据
    key_fields = ("token",)

    def __init__(self) -> None:
        super().__init__()
        self._sdk = None
        self._token = None

    def get_source_name(self) -> str:
        return "zzshare"

    def ensure_ready(self, credentials=None) -> None:
        if self._initialized:
            return
        try:
            import zzshare  # type: ignore
        except ImportError as exc:
            raise AdapterDataError(
                "zzshare SDK 未安装，请安装 .[zzshare] extra",
                source="zzshare", context={"error": str(exc)},
            ) from exc
        token = (credentials or {}).get("token") or ""  # 空则 SDK 内部降级 anonymous
        self._sdk = zzshare
        self._token = token
        self._warm_client(self._build_client)
        self._initialized = True
        self._available = True

    def _build_client(self, key: str) -> Any:
        return self._sdk.pro_api(token=key or "")

    def reauth(self) -> None:
        self._initialized = False
        self._sdk = None
        self._reset_key_state()
        if self._token is not None:
            self.ensure_ready({"token": self._token})

    def close(self) -> None:
        self._client = None
        self._sdk = None
        self._token = None
        self._initialized = False
        self._reset_key_state()

    def _resolve_method(self, method: str) -> Any:
        obj = self._client
        for part in method.split("."):
            obj = getattr(obj, part, None)
            if obj is None:
                break
        if obj is None or not callable(obj):
            # 顶层模块级 shortcut 兜底（zzshare.daily 等）
            obj = getattr(self._sdk, method, None)
        if obj is None or not callable(obj):
            raise AdapterDataError(
                f"zzshare API 方法不存在: {method}", source="zzshare", method=method
            )
        return obj

    def collect_once(self, method: str, **kwargs: Any) -> pd.DataFrame:
        if not self._initialized or self._sdk is None:
            raise AdapterAuthError("zzshare 未初始化", source="zzshare", method=method)
        cleaned = {k: v for k, v in kwargs.items() if v not in (None, "", [])}
        try:
            result = self._resolve_method(method)(**cleaned)
        except Exception as exc:
            raise self._to_adapter_error(method, exc) from exc
        return self._to_dataframe(result)

    def _to_dataframe(self, data: Any) -> pd.DataFrame:
        if data is None:
            return pd.DataFrame()
        if isinstance(data, pd.DataFrame):
            return data
        if isinstance(data, pd.Series):
            return data.to_frame()
        if isinstance(data, dict):
            # updown_distribution / uplimit_hot 等嵌套 dict 摊平成单行
            return pd.DataFrame([data])
        if isinstance(data, (list, tuple)):
            return pd.DataFrame(list(data))
        try:
            return pd.DataFrame([{"value": data}])
        except Exception:
            return pd.DataFrame()

    def _to_adapter_error(self, method: str, exc: Exception) -> Exception:
        name = type(exc).__name__
        text = str(exc).lower()
        if name == "ApiAuthError" or "auth" in text or "not authenticated" in text:
            self.mark_unavailable()
            return AdapterAuthError(f"zzshare 认证失败: {exc}", source="zzshare", method=method)
        if name == "ApiRateLimitError" or "rate" in text or "频率" in text:
            self.mark_unavailable()
            return AdapterRateLimitError(f"zzshare 限流: {exc}", source="zzshare", method=method)
        if name in ("ApiNetworkError", "ApiTimeoutError") or "network" in text or "timeout" in text:
            return AdapterNetworkError(f"zzshare 网络异常: {exc}", source="zzshare", method=method)
        if name == "ApiParameterError":
            return AdapterDataError(f"zzshare 参数错误: {exc}", source="zzshare", method=method)
        return AdapterDataError(f"zzshare 数据异常: {exc}", source="zzshare", method=method)
```

注册点：
- `darwin-collector/pyproject.toml`：`zzshare = ["zzshare"]`（optional-dependencies）+ all
- `darwin-collector/src/darwin_collector/adapters/zzshare/__init__.py`：`from .adapter import ZzshareAdapter`
- `darwin-fetcher/src/darwin_fetcher/fetcher.py::_register_adapters`：`manager.register("zzshare", ZzshareAdapter)`

### 2.5 zzshare fetch 配置（adapters/zzshare.json，新建）

```json
{
  "mount": "adapter.zzshare",
  "import": ["../adapter.json"],
  "auth": {
    "type": "token",
    "required": false,
    "env": "ZZSHARE_TOKEN",
    "cred_key": "token",
    "help": "Zzshare token (sdk-key header). Empty falls back to 'anonymous' free tier — verified working for uplimit/lhb/plates/sentiment/finance endpoints"
  },
  "fetch": {
    "rate_limit": { "interval": 0.5 },
    "types": {
      "stock_uplimit": {
        "merge": "${this.fetch.defaults.daily}",
        "help": "All A-share up-limit records for one date (incl. next-day performance backfill)",
        "method": "uplimit_stocks",
        "kwargs": { "date1": "{date}" }
      },
      "stock_uplimit_reason": {
        "merge": "${this.fetch.defaults.daily}",
        "help": "Full-market up-limit reasons and logic analysis for one date",
        "method": "review_uplimit_reason_open",
        "kwargs": { "date1": "{date}" }
      },
      "stock_lhb": {
        "merge": "${this.fetch.defaults.daily}",
        "help": "Dragon-tiger list overview for one date",
        "method": "lhb_list",
        "kwargs": { "date1": "{date}" }
      },
      "stock_plate_rank": {
        "merge": "${this.fetch.defaults.daily}",
        "help": "Hot-plate ranking (plate_type 17=题材, one plate_type per run; cli --plate-type)",
        "method": "plates_rank",
        "kwargs": { "plate_type": "{plate_type}", "date1": "{date}", "limit": 100 }
      },
      "stock_sentiment": {
        "merge": "${this.fetch.defaults.hist}",
        "help": "Market sentiment index OHLC over a date range",
        "method": "market_sentiment",
        "cli_args": ["start_date", "end_date"],
        "kwargs": { "date1": "{start_date}", "date2": "{end_date}" }
      },
      "stock_valuation": {
        "merge": "${this.fetch.defaults.daily}",
        "help": "Whole-market daily valuation cross-section (PE/PB/PS/market caps/turnover)",
        "method": "finance_valuation",
        "kwargs": { "date_value": "{date}" }
      },
      "stock_finance_pit": {
        "merge": "${this.fetch.defaults.daily}",
        "help": "Point-in-time financials for one trading date (cli --finance-table income|balance|cash_flow|indicator)",
        "method": "finance_pit",
        "kwargs": { "table": "{finance_table}", "trade_date": "{date}" }
      },
      "stock_ths_boards": {
        "merge": "${this.fetch.defaults.meta}",
        "help": "THS industry/concept boards snapshot (kind=industry|concept; cli --board-kind)",
        "method": "ths_boards",
        "kwargs": { "kind": "{board_kind}", "date": "{date}" }
      },
      "stock_ths_board_members": {
        "merge": "${this.fetch.defaults.meta}",
        "help": "THS board members with in/out history (PIT membership)",
        "method": "ths_board_members",
        "kwargs": { "kind": "{board_kind}", "code": "{board_code}", "date": "{date}", "history": true }
      }
    }
  }
}
```

> `plate_type`/`finance_table`/`board_kind` 这类"枚举 CLI 参数"是现有 adapter.json 默认模板没覆盖的新参数形态：参照 `stock_plate_rank` 在类型里显式写 `cli_args: ["date", "plate_type"]`（进 fetcher CLI 校验与 path 模板）。如不想扩 CLI，可拆成固定类型（`stock_plate_rank_p17`）或先固定默认值。

### 2.6 zzshare clean 配置（cleaners/zzshare.json，新建）

```json
{
  "mount": "adapter.zzshare",
  "help": "Zzshare fetch type -> clean type mapping. List-returning endpoints already normalized to DataFrames by the adapter's _to_dataframe; snake_case columns pass field_mapping.",
  "clean": {
    "field": {
      "mapping": {
        "stock_code": "symbol",
        "code": "symbol",
        "date1": "trade_date",
        "date": "trade_date"
      },
      "transform": {
        "trade_date": { "action": "date_to_compact" }
      }
    },
    "types": {
      "stock_uplimit": {
        "outputs": ["stk_uplimit"],
        "mapping": { "merge": "${this.clean.field.mapping}" },
        "context": { "trade_date": "unit" }
      },
      "stock_uplimit_reason": {
        "outputs": ["stk_uplimit_reason"],
        "mapping": { "merge": "${this.clean.field.mapping}" },
        "context": { "trade_date": "unit" }
      },
      "stock_lhb": {
        "outputs": ["stk_lhb"],
        "mapping": { "merge": "${this.clean.field.mapping}" },
        "context": { "trade_date": "unit" }
      },
      "stock_plate_rank": {
        "outputs": ["stk_plate_rank"],
        "mapping": { "merge": "${this.clean.field.mapping}" },
        "context": { "trade_date": "unit" }
      },
      "stock_sentiment": {
        "outputs": ["stk_sentiment"],
        "mapping": { "merge": "${this.clean.field.mapping}" }
      },
      "stock_valuation": {
        "outputs": ["stk_valuation"],
        "mapping": {
          "merge": "${this.clean.field.mapping}",
          "pe_ratio": "pe",
          "pe_ratio_lyr": "pe_lyr",
          "pb_ratio": "pb",
          "ps_ratio": "ps",
          "market_cap": "total_mv",
          "circulating_market_cap": "circ_mv",
          "turnover_ratio": "turnover_rate",
          "capitalization": "total_share",
          "circulating_cap": "float_share"
        },
        "transform": { "trade_date": { "action": "date_to_compact" } }
      },
      "stock_finance_pit": {
        "outputs": ["stk_finance_pit"],
        "mapping": { "merge": "${this.clean.field.mapping}", "pubDate": "pub_date", "statDate": "stat_date" }
      },
      "stock_ths_boards": {
        "outputs": ["stk_pool"],
        "mapping": {
          "plate_code": "pool_code",
          "plate_name": "pool_name",
          "industry_level": "pool_level",
          "parent_plate_code": "parent_code"
        },
        "context": { "source": "value:THS" }
      },
      "stock_ths_board_members": {
        "outputs": ["stk_pool_member"],
        "mapping": { "merge": "${this.clean.field.mapping}", "time_in": "date_in", "time_out": "date_out" }
      }
    }
  }
}
```

### 2.7 新契约（clean.d，第一梯队）

- `stk_uplimit`：symbol/trade_date/up_limit_type/up_limit_desc/up_limit_time/plate_code/next_open_pct/next_close_pct/next_gt9_pct/auction_*（竞价 4~6 字段）
- `stk_uplimit_reason`：symbol/trade_date/reason（长文本）
- `stk_lhb`：symbol/trade_date/quote_change/buy_in/turnover/turnover_ratio/amplitude/concepts/up_desc/d3
- `stk_plate_rank`：trade_date/plate_type/plate_code/plate_name/score/rate/speed/trade_money/money_leader_buy/money_leader_sell/volume_ration
- `stk_sentiment`：trade_date/sent_open/sent_close/sent_high/sent_low/sent_close_prev
- `stk_finance_pit`：symbol/pub_date/stat_date + 全财务列（宽表，field 白名单放行）
- `stk_pool`/`stk_pool_member`：**已有契约，仅新 source=THS**

## 3. 实施顺序建议

1. **zzshare adapter 代码**（collector）+ 注册 + 测试（fake SDK 模式，参照 test_tickflow.py）
2. zzshare fetch/clean 配置 + 第一梯队契约（uplimit/uplimit_reason/lhb/plate_rank/sentiment）
3. `stock_valuation`（复用契约）+ `stock_finance_pit`（新契约，宽表）
4. 池类（ths_boards → stk_pool / members → stk_pool_member）
5. yfinance 四类型（纯配置，无代码）+ 契约
6. 每步照 tickflow 模式端到端实测（隔离根 + fetch_wrapper + 消费者）

## 4. 风险与注意

| 项 | 说明 |
|---|---|
| zzshare 匿名额度 | 实测可用但无 SLA；token 免费/付费档位未知。建议 auth.required=false + 大批量前实测限流 |
| next_day 回填 | uplimit_stocks 的 next_* 字段是 T+1 回填——同一天抓两次结果不同，需注意幂等（重跑会覆盖） |
| 嵌套结构 | updown_distribution/uplimit_hot 返回嵌套 dict（list-of-list），摊平策略需在 cleaner field_mapping/middleware 决定，或暂不接入 |
| yfinance 期权链参数 | `option_chain(expiration=...)` 的到期日列表要先拉 `options` 属性——单 fetch 类型拿不到；可先只做"指定到期日"（人工/外部给 date） |
| zzshare daily/1m | 与现有 baostock/tushare/ftshare 重复，D20c 定位 zzshare 为**增量源**（情绪/涨停/龙虎榜），日线不接入 |
| BIG list | review_uplimit_reason_open 单日 4403 条、uplimit_stocks 4604 条、plates_stocks 1136 条——单文件几百 KB~几 MB，parquet 无压力 |

## 5. 实施记录（2026-12-04，zzshare 已落地）

**与方案差异（按实测修正）**：

| 项 | 方案文档 | 实际落地 | 原因 |
|---|---|---|---|
| fetch type 名 | `stock_uplimit` / `stock_lhb` 等无周期后缀 | `stock_uplimit_daily` / `stock_lhb_daily` / `stock_plate_rank_daily` / `stock_valuation_daily` / `stock_finance_pit_daily` / `stock_sentiment_hist` / `stock_ths_*_meta` | D18 守门测试要求 period 后缀（region-after-asset 语序） |
| rate_limit 位置 | fetch 下（方案示例正确） | `fetch.rate_limit.interval: 0.5` | 用户指定 sleep 0.5；Executor 的 `rate_limit.before_call()` 消费 |
| ths_boards 返回 | 假设 list | 实测 `{date, items, coverage}`，adapter `_to_dataframe` 提取 `items` | SDK 实际返回嵌套 dict |
| stock_code | 假设带后缀 | 实测纯 6 位数字（如 000062） | 下游 join 需注意补交易所后缀 |
| stock_sentiment_hist | merge hist default | 显式覆盖 `filename: {start_date_c}_{end_date_c}` | hist default 的 `{symbol}` 占位符在无 symbol 区间类型下无法解析 |
| 枚举参数类型 | 方案建议 cli_args | `stock_plate_rank_daily` / `stock_finance_pit_daily` / `stock_ths_*_meta` 登记 MANUAL_ONLY_TYPES | batch 展开无法提供枚举值（plate_type/finance_table/board_kind/board_code） |
| 认证 | 建议匿名降级 | `.env` 已有 ZZSHARE_TOKEN，auth.required=false（空值仍可匿名） | 用户已注册 key |

**代码与配置**：
- collector：`adapters/zzshare/{adapter,__init__}.py` + pyproject extra + 9 个 fake-SDK 单测（其中 1 个 token/匿名缓存 lane 用例）
- fetcher：注册 ZzshareAdapter + fetcher.sources 加 zzshare + config._MOUNTED_FILES 加 adapters/zzshare.json + other_args 加 4 个枚举参数 + fetch/clean 配置 + 6 个新契约（stk_uplimit / stk_uplimit_reason / stk_lhb / stk_plate_rank / stk_sentiment / stk_finance_pit）
- rate_limit.interval=0.5（每次请求 500ms）

**端到端实测（隔离 root，真实 token）**：
- `stock_sentiment_hist` 2026-11-20~12-03：raw 10 行 7 列 → clean `stk_sentiment` 10 行 6 列（p_open/p_close/p_high/p_low/p_close_pre1d → sent_*）
- `stock_uplimit_daily` 2026-12-03：raw 1141 行 → clean `stk_uplimit` 1141 行 16 列（stock_code→symbol、date1→trade_date 映射生效）
- 期间遇到 SDK 临时失败自重试 1 次，最终成功

**测试**：collector unit 142 绿；fetcher unit+contract 94 绿；fetcher integration 112 绿（live 排除）。

**未做（下轮）**：yfinance 4 新类型纯配置；`stock_valuation_daily` 与 finzdata `stock_us_valuation` 共用 `stk_valuation` 契约（D26 登记的跨市场拆分）；THS 池类 `stk_pool`/`stk_pool_member` 实际数据落地；PIT 四表完整字段（当前契约仅覆盖 income 表主要列 + 公共列）。
