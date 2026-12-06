# 非客观衍生字段与缺失清洗契约 — 调研与草案

> 生成时间：2026-12-06。状态：第一部分草案待确认；**第二部分（7 个清洗契约）已落地**。
> 口径（2026-12-06 用户修正）：**不剥离 clean 字段**。clean 契约保留源方给的全部字段；
> derive 从客观字段**独立计算**同一指标，用现有 `expect_zero` 机制与源字段对比确认
> （差值在容差内视为一致）。这是"双算校验"，不是搬家。
> 7 个无清洗契约的 fetch 类型**全部**给契约（含标注 superseded 的 stock_us_code_meta）。

---

## 第一部分：数据源给的衍生指标 → derive 契约草案

### 1.1 判据

字段满足以下任一条即为"源方加工的衍生指标"（非客观观测量）：
- 是**比率/倍数/百分比**，由两个及以上客观量计算得到（如换手率 = 成交量/流通股本）；
- 依赖**跨日期**或**跨 clean_type** 的数据才能客观得到（如复权价、真实涨跌幅、市值）；
- 源方虽直接给出，但不同源口径不一致，适合统一在一处派生。

**处理原则（用户修正）**：不从 clean output 剥离这些字段。derive 契约独立算一遍，
`expect_zero` 填 `派生值 - 源字段`（如 `total_mv - stk_scale.total_mv`），
`rel_diff`/`abs_diff` 容差沿用 stk_base 惯例。这样既保留源方数据，又能持续校验两条路径：
源数据有问题或派生逻辑有偏差时 `expect_zero` 不为零，可被 batch 显式发现。

不纳入：数据源直接观测的原始量（open/high/low/close/volume/amount/财务绝对额/代码/
名称/日期/状态枚举）、纯质量标记（trade_status/is_st/suspend_type）、事件描述类字段。

### 1.2 字段清单与依赖矩阵

| 字段 | 所在 clean 契约 | 客观依赖 | 依赖来源 clean_type | 派生可行性 |
|---|---|---|---|---|
| `change` | stk_ohlcv 族、etf_ohlcv、gold_sge、stk_index_ohlcv(_global) | close, close_adj(或 close_prev) | 同行 + stk_adj / 同行 | 可行 |
| `change_pct` | 同上 | close, close_adj/close_prev | 同行 + stk_adj / 同行 | 可行 |
| `amplitude` | stk_ohlcv 族、etf_ohlcv、stk_index_ohlcv(_global) | high, low, close_adj/close_prev | 同行 + stk_adj / 同行 | 可行 |
| `close_adj` | stk_ohlcv 族、etf_ohlcv | close, change_pct → 循环 | 源 pctChg（不可自洽） | **需 external 锚**：由 stk_adj(t)/adj(t-1) 客观派生（现有 stk_close 已做） |
| `turnover_rate` | stk_turnover、stk_index_basic、stk_market | volume, float_share | stk_ohlcv + stk_scale | 可行（A 股） |
| `turnover_rate_f` | stk_turnover、stk_index_basic | volume, free_share | stk_ohlcv + stk_scale | 可行（A 股） |
| `volume_ratio` | stk_turnover、etf_turnover | 近 5 日成交量 | stk_ohlcv lag0..5 | 可行（需 5 个 lag） |
| `total_mv` | stk_scale、stk_index_basic、stk_market | close, total_share | stk_ohlcv + stk_scale | 可行 |
| `circ_mv` | stk_scale、stk_index_basic、stk_market | close, float_share | stk_ohlcv + stk_scale | 可行 |
| `pe` / `pe_ttm` | stk_valuation、stk_index_basic、stk_market | close, eps/eps_ttm | stk_ohlcv + stk_valuation/财务 | 部分可行（eps 来自财务契约，非每日） |
| `pb` | stk_valuation、stk_index_basic | close, bvps | stk_ohlcv + stk_valuation | 部分可行 |
| `ps` / `ps_ttm` | stk_valuation | total_mv, revenue | stk_scale + 财务 | 部分可行 |
| `dv_ratio` / `dv_ttm` | stk_valuation | 每股分红, close | stk_adj_event + stk_ohlcv | 部分可行 |
| `roe_ttm` | stk_valuation | net_profit_ttm, equity | 财务契约 | 部分可行（纯财务派生） |

### 1.3 派生契约草案

遵循现有 `stk_close.json` 的 depends_on / formula / expect_zero / first_row_policy 语法。
每个契约的 `output` 只列派生字段（symbol/trade_date 由引擎自动带上）。

#### (a) `stk_change.json` — 行情三兄弟（A 股 / ETF / 指数 / 黄金 / 港美股）
以 `stk_ohlcv` 为基表，用真实复权基准（stk_adj）派生，供所有行情 ct 复用：

```json
{
  "help": "派生契约：真实涨跌额 / 涨跌幅 / 振幅（基于复权基准）",
  "import": ["./stk_base.json"],
  "mount": "selector.select_type",
  "stk_change": {
    "merge": "${this.base}",
    "depends_on": [
      { "clean_type": "stk_ohlcv", "lag": 0, "source": true },
      { "clean_type": "stk_ohlcv", "lag": 1 },
      { "clean_type": "stk_adj", "lag": 0 },
      { "clean_type": "stk_adj", "lag": 1 }
    ],
    "output": ["symbol", "trade_date", "close", "close_adj", "change", "change_pct", "amplitude", "is_first"],
    "fields": {
      "close_adj": {
        "formula": "stk_ohlcv.close * stk_adj.adj_factor / stk_adj(t-1).adj_factor",
        "expect_zero": "close_adj - stk_ohlcv.close_adj",
        "tolerance": 0.0001
      },
      "change":     { "formula": "close - close_adj" },
      "change_pct": { "formula": "(close - close_adj) / close_adj * 100" },
      "amplitude":  { "formula": "(stk_ohlcv.high - stk_ohlcv.low) / close_adj * 100" },
      "is_first":   { "type": "boolean", "formula": "close.isna()" }
    }
  }
}
```

港/美/ETF/指数变体：改 `depends_on` 的基表 clean_type（如 `stk_ohlcv_hk` +
`stk_ohlcv_hk_adj` 反推 adj_factor，`stk_ohlcv_us` + `stk_ohlcv_us_adj` 同理），
公式体相同。指数/黄金无 adj_factor 系列，用 `close_prev`(t-1 close) 作基准。

#### (b) `stk_scale_derived.json` — 股本 / 市值（A 股）
```json
{
  "help": "派生契约：总市值 / 流通市值 / 换手率（close × 股本）",
  "import": ["./stk_base.json"],
  "mount": "selector.select_type",
  "stk_scale_derived": {
    "merge": "${this.base}",
    "depends_on": [
      { "clean_type": "stk_ohlcv", "lag": 0, "source": true },
      { "clean_type": "stk_scale", "lag": 0 }
    ],
    "output": ["symbol", "trade_date", "total_mv", "circ_mv", "turnover_rate", "turnover_rate_f"],
    "fields": {
      "total_mv":       { "formula": "stk_ohlcv.close * stk_scale.total_share", "expect_zero": "total_mv - stk_scale.total_mv", "tolerance": 1.0 },
      "circ_mv":        { "formula": "stk_ohlcv.close * stk_scale.float_share", "expect_zero": "circ_mv - stk_scale.circ_mv", "tolerance": 1.0 },
      "turnover_rate":  { "formula": "stk_ohlcv.volume / stk_scale.float_share * 100", "expect_zero": "turnover_rate - stk_scale.turnover_rate", "tolerance": 0.01 },
      "turnover_rate_f":{ "formula": "stk_ohlcv.volume / stk_scale.free_share * 100" }
    }
  }
}
```

#### (c) `stk_volume_ratio.json` — 量比（需 5 个 lag）
```json
{
  "help": "派生契约：量比（今日每分钟均量 / 过去 5 日每分钟均量）",
  "import": ["./stk_base.json"],
  "mount": "selector.select_type",
  "stk_volume_ratio": {
    "merge": "${this.base}",
    "depends_on": [
      { "clean_type": "stk_ohlcv", "lag": 0, "source": true },
      { "clean_type": "stk_ohlcv", "lag": 1 }, { "clean_type": "stk_ohlcv", "lag": 2 },
      { "clean_type": "stk_ohlcv", "lag": 3 }, { "clean_type": "stk_ohlcv", "lag": 4 },
      { "clean_type": "stk_ohlcv", "lag": 5 }
    ],
    "output": ["symbol", "trade_date", "volume_ratio"],
    "fields": {
      "volume_ratio": {
        "formula": "stk_ohlcv.volume / ((stk_ohlcv(t-1).volume + stk_ohlcv(t-2).volume + stk_ohlcv(t-3).volume + stk_ohlcv(t-4).volume + stk_ohlcv(t-5).volume) / 5)"
      }
    }
  }
}
```
> **lag2..5 归属（2026-12-06 讨论）**：当前 derive 引擎的 dep key 只生成 lag0/lag1
> 两种（`{ct}@lag0`/`{ct}@lag1`），扩展到 lag2..5 是**机制改动**，不擅自做。
> 量比本质是滚动窗口（今日每分钟均量 / 过去 5 日每分钟均量），在数据库层用
> `AVG(volume) OVER (PARTITION BY symbol ORDER BY date ROWS BETWEEN 5 PRECEDING AND 1 PRECEDING)`
> 表达更自然，也不需要为 5 个 lag 各扫一个 done 目录。但 `darwin-fetcher` **没有入库阶段**
> （HANDOFF §0：入库不在范围；`marketdb` 只是 fuyao 调研工具），目前没有承载层。
> 因此 **P2 暂缓**：待确定数据库/分析层归属后再在那里计算；在此之前不改 derive 引擎。

#### (d) `stk_valuation_derived.json` — 估值指标（部分依赖财务快照）
依赖 `stk_valuation`（源给的 eps_ttm/bvps/revenue_ttm）+ `stk_ohlcv.close` + `stk_scale.total_mv`，
派生 pe/pe_ttm/pb/ps/ps_ttm/dv_ratio/roe_ttm。因 eps/bvps 等本身也是源给的衍生量，
建议**保留在 clean，不剥离**（避免派生链过长、依赖财务Reporting期错位）。

### 1.4 建议落地范围（结论）

| 优先级 | 契约 | 理由 |
|---|---|---|
| P0 | stk_change（含 A/HK/US/ETF/指数/黄金变体） | 现有 stk_close 已验证可行；覆盖最广 |
| P1 | stk_scale_derived | 依赖字段齐备（stk_ohlcv + stk_scale），expect_zero 可自检 |
| 暂缓 | stk_volume_ratio（量比） | 需 lag2..5；更适合入库后用 SQL 窗口函数计算，当前无入库层 |
| 暂缓 | 估值类（pe/pb/ps/dv/roe） | 依赖财务快照期错位，派生链过长，弊大于利 |

**字段不剥离**：P0/P1 涉及的源字段继续留在 clean output；derive 独立派生同名指标，
通过 `expect_zero` 与源字段做差值对比确认。新增 derive 契约对现有链路**无破坏性**，
可独立落地。

---

## 第二部分：7 个无清洗契约的 fetch 类型 — 清洗契约草案

### 2.1 总原则（仿照现有 clean.d）
- 每个契约 `mount: cleaner.clean_type`，`import: ["./stk_base.json"]`（复用 type 定义）；
- `output` 按数据源返回字段列全，`sort` 按主键；
- 主键：行情类 `(symbol, trade_date)`；快照类 `(symbol, datex_c)`（run day）；
- 元数据类 `(symbol)` 或 `(market, type)`；
- 源端若在 `clean.context.symbol` 声明了 symbol，用 `unit_fill_symbol` 中间件补列；
- 字段类型从 base.types 选（str/date/price/float/positive/timestamp_ms 等）。

### 2.2 已落地的契约（6 个文件，7 个 fetch type）

**字段命名原则**：clean 输出用规范 snake_case 名，源字段名由 cleaner 映射
（与既有 `Open→open`、`T→symbol` 一致）。字段名依据：真实 `stock_us_info` parquet
（实测 189 列）、finzdata 包内 `Ticker.info` 的字段映射、massive `/v3/reference/tickers`
原始字段。

| clean.d 契约 | 对应 fetch type | output 字段 | 依据 |
|---|---|---|---|
| `stk_us_profile.json` | finzdata.stock_us_profile + yfinance.stock_us_info | symbol, trade_date, name, short_name, sector, industry, country, state, exchange, currency, website, employees, market_cap, description | yfinance 189 列取稳定子集；`longName→name`、`fullTimeEmployees→employees` 等由 cleaner 映射 |
| `stk_us_fundamentals.json` | finzdata.stock_us_fundamentals | symbol, trade_date, cik, concept, value, unit, form, fiscal_year, fiscal_period, filed_date | SEC XBRL 长表，一个 concept 一行 |
| `stk_us_code_meta.json` | massive.stock_us_code_meta | symbol, name, market, locale, type, active, primary_exchange, currency, cik, composite_figi, share_class_figi | Polygon tickers 原始字段，`ticker→symbol`、`currency_name→currency`；fetch 中默认 disabled |
| `stk_1m_us.json` | yfinance.stock_us_1m | symbol, trade_date, trade_time, trade_duration, open, high, low, close, volume | 仿 stk_5m；Yahoo 仅近 30 天，fetch 中默认 disabled |
| `stk_us_actions.json` | yfinance.stock_us_actions | symbol, ex_date, dividend, split_ratio, capital_gain | `Date→ex_date`、`Dividends→dividend`、`Stock Splits→split_ratio` |
| `stk_us_financials.json` | yfinance.stock_us_financials | symbol, trade_date, report_date, statement, concept, value, currency | 年报三表长表 |

### 2.3 配套 cleaner 映射（已落地）

3 个 `cleaners/*.json` 已加 `clean.types.<fetch_type>.outputs` + `context`/`mapping`；
所有配置的 fetch type 现在都有清洗映射（此前 7 个缺失）。

### 2.4 快照日期补列（已实现的小机制扩展）

快照类 parquet 无 `trade_date` 列，run day 编码在 done 记录的 `data_path`
（如 `data/raw/yfinance/stock_us_info/20261204/AAPL.parquet`）。按用户确认新增：

- `middlewares/_common.py`：`unit_fill_trade_date`（通用，仿 `unit_fill_symbol`，
  已存在列则 no-op），注册到 `SOURCE_MIDDLEWARES` 末尾；
- `cleaner.resolve_context`：支持特殊来源 `data_path_run_day`，从 data_path /
  manifest_path 中提取 8 位 YYYYMMDD 路径段；
- 4 个快照类型（finzdata.fundamentals/profile、yfinance.financials/info）的
  cleaner 映射声明 `context.trade_date = data_path_run_day`。

**真实数据验证**：`stock_us_info` 的 AAPL parquet（189 列）经 `--check` 清洗，
输出 `stk_us_profile` 1 行 14 列，trade_date 正确为 20261204，`degraded=false`。

### 2.5 仍待源端确认（不影响契约结构）
- finzdata.fundamentals / yfinance.financials 的真实返回列名尚未实抓样本核对
  （当前字段按 SDK 方法语义 + XBRL/报表惯例推断）；实抓后可能微调 mapping。
- `stk_us_profile` 的 `state` 等 str 字段在部分标的上可能为空，类型校验会过滤，
  届时需按实际缺失率决定是否放宽。

---

## 落地建议与状态

1. **第二部分（7 个清洗契约）已落地**（2026-12-06）：新增 6 个 `clean.d` 契约 +
   3 个 `cleaners/*.json` 映射，字段依据真实 `stock_us_info` parquet（189 列）与
   finzdata 包内 `Ticker.info` 的字段映射；不改任何现有契约或机制。
2. 第一部分 P0/P1 的 derive 契约可按草案新增（不影响现有链路），用 `expect_zero`
   与源字段双算校验；**不剥离 clean 字段**。
3. P2（量比）暂缓：更适合入库后的 SQL 窗口函数；当前项目无入库层，不扩展 derive 引擎。
4. 估值类暂缓：财务快照期错位，派生链过长。
