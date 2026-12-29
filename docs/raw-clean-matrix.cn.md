# raw_type → clean_type 覆盖矩阵（配置驱动）

> 生成日期：2026-12-29 · 生成器：`scripts/utils/raw_clean_matrix.py` · 机读结果：`data/reports/raw_clean_matrix.json`

## 0. 结论摘要

原则：**每行每列已下载的数据都需要落到一个 `clean_type` 里，不能轻易遗漏**。

| 层级 | 口径 | 结果 |
| --- | --- | --- |
| L1 类型级 | `cron/fetch.cron.example` 实际调度的 `(source, raw_type)` | **55/55** 有 clean 映射；55/55 有有效契约列 |
| L2 字段级 | 已有实测 raw 列清单的类型（证据见附录） | **114/127** 列落地；0 列未落（待处置）；9 列暂缓裁决；4 列豁免 |
| L3 未落列实测值 | 真实采样得到列非空率与取值分布 | 未落 0 列中 **0** 列有真实非零变化值（需裁决落地）；3 列因恒为常量已登记豁免 |
| L2 待实测 | 尚未取得 raw parquet 列清单的类型 | 45/55（见 §4 抽样方案） |

类型级无遗漏：所有生产调度类型均映射到至少一个有效 `clean_type`。

## 1. L1 类型级覆盖矩阵（生产实际调度）

`raw_type` 为实际下载类型；`clean_type` 由 `config.clean_map_for()` 解析（含 DSL `import`/`merge` 继承）；
`契约列数` 为所有目标契约 `output` 的并集列数；`字段核对` 标注是否已有实测 raw 列证据。

| source | raw_type | clean_type(s) | 契约列数 | 字段核对 |
| --- | --- | --- | ---: | --- |
| baostock | `etf_daily` | etf_ohlcv, etf_turnover | 16 | 待实测 |
|  | `stock_adj_daily` | stk_adj | 4 | 待实测 |
|  | `stock_adj_hist` | stk_adj | 4 | 待实测 |
|  | `stock_daily` | stk_ohlcv, stk_preclose, stk_valuation, stk_turnover, stk_st | 30 | 17/18 落 |
|  | `stock_hist` | stk_ohlcv, stk_preclose, stk_valuation, stk_turnover, stk_st | 30 | 17/18 落 |
|  | `stock_hist_5m` | stk_5m | 10 | 9/10 落 |
|  | `stock_index_hist` | stk_index_ohlcv | 12 | 10/10 落 |
|  | `stock_index_single` | stk_index_ohlcv | 12 | 10/10 落 |
| finzdata | `stock_us_adj_hist` | stk_ohlcv_us_adj | 13 | 待实测 |
|  | `stock_us_fundamentals` | stk_us_fundamentals | 10 | 待实测 |
|  | `stock_us_profile` | stk_us_profile | 14 | 待实测 |
|  | `stock_us_valuation` | stk_valuation | 14 | 待实测 |
| ftshare | `etf_adj_hist` | etf_adj | 4 | 4/4 落 |
|  | `etf_hist` | etf_ohlcv | 13 | 6/8 落 |
|  | `stock_em_flow_daily` | stk_flow | 12 | 待实测 |
|  | `stock_em_market_flow_daily` | stk_market_flow | 13 | 待实测 |
|  | `stock_index_global_hist` | stk_index_ohlcv_global | 12 | 待实测 |
|  | `stock_index_global_single` | stk_index_ohlcv_global | 12 | 待实测 |
|  | `stock_snapshot` | stk_ohlcv, stk_preclose, stk_change_rate, stk_valuation, stk_turnover, stk_scale, stk_st, stk_bidask | 42 | 26/32 落 |
| fuyao | `stock_adj_event_hist` | stk_adj_event | 4 | 待实测 |
|  | `stock_finance_balance_hist` | stk_balance | 13 | 待实测 |
|  | `stock_finance_cashflow_hist` | stk_cashflow | 12 | 待实测 |
|  | `stock_finance_income_hist` | stk_income | 19 | 待实测 |
|  | `stock_hot_daily` | stk_hot | 6 | 待实测 |
| massive | `stock_us_daily` | stk_ohlcv_us | 13 | 待实测 |
|  | `stock_us_hist` | stk_ohlcv_us | 13 | 待实测 |
| ohlcvault | `stock_hk_daily` | stk_ohlcv_hk | 13 | 8/9 落 |
|  | `stock_hk_hist` | stk_ohlcv_hk | 13 | 7/8 落 |
|  | `stock_us_daily` | stk_ohlcv_us | 13 | 待实测 |
| tickflow | `stock_hk_adj_hist` | stk_ohlcv_hk_adj | 13 | 待实测 |
|  | `stock_hk_hist` | stk_ohlcv_hk | 13 | 待实测 |
|  | `stock_us_hist` | stk_ohlcv_us | 13 | 待实测 |
| tushare | `gold_daily` | gold_sge | 9 | 待实测 |
|  | `gold_hist` | gold_sge | 9 | 待实测 |
|  | `stock_adj_daily` | stk_adj | 4 | 待实测 |
|  | `stock_adj_hist` | stk_adj | 4 | 待实测 |
|  | `stock_daily` | stk_ohlcv | 13 | 待实测 |
|  | `stock_fundamentals_daily` | stk_valuation, stk_turnover, stk_scale | 22 | 待实测 |
|  | `stock_fundamentals_hist` | stk_valuation, stk_turnover, stk_scale | 22 | 待实测 |
|  | `stock_hist` | stk_ohlcv | 13 | 待实测 |
|  | `stock_index_basic_daily` | stk_index_basic | 12 | 待实测 |
|  | `stock_index_basic_hist` | stk_index_basic | 12 | 待实测 |
|  | `stock_index_hist` | stk_index_ohlcv | 12 | 待实测 |
|  | `stock_index_single` | stk_index_ohlcv | 12 | 待实测 |
|  | `stock_limit_daily` | stk_limit | 4 | 待实测 |
|  | `stock_limit_hist` | stk_limit | 4 | 待实测 |
|  | `stock_market_daily` | stk_market | 14 | 待实测 |
|  | `stock_market_hist` | stk_market | 14 | 待实测 |
|  | `stock_suspend_daily` | stk_suspend | 4 | 待实测 |
|  | `stock_suspend_hist` | stk_suspend | 4 | 待实测 |
| zzshare | `stock_lhb_daily` | stk_lhb | 15 | 待实测 |
|  | `stock_sentiment_hist` | stk_sentiment | 6 | 待实测 |
|  | `stock_uplimit_daily` | stk_uplimit | 16 | 待实测 |
|  | `stock_uplimit_reason_daily` | stk_uplimit_reason | 4 | 待实测 |
|  | `stock_valuation_daily` | stk_valuation | 14 | 待实测 |

## 2. L2 字段级落点（已实测类型）

判定规则：raw 列经 `cleaner.<source>.field.mapping` 映射后，若目标列出现在任一目标 `clean_type` 的
`output` 中视为落地；否则列入 §3 缺口清单。派生列（`formula`）与上下文注入列（`symbol`/`trade_date`）
按契约直接判据处理。

### baostock/stock_daily → stk_ohlcv, stk_preclose, stk_valuation, stk_turnover, stk_st

- 证据：docs/baostock-fetch-clean-report.cn.md:58（与 stock_hist 同一列集合）；真实采样 2026-12-25（沙箱 5225 行；baostock/stock_daily/20261225/20261225.parquet）；采样日 `2026-12-25`
- 落地 17/18 列；未落 1 列

| raw 列 | 映射目标 | 落点 clean_type |
| --- | --- | --- |
| `amount` | `amount` | `stk_ohlcv` |
| `close` | `close` | `stk_ohlcv` |
| `code` | `symbol` | `stk_ohlcv`, `stk_preclose`, `stk_st`, `stk_turnover`, `stk_valuation` |
| `date` | `trade_date` | `stk_ohlcv`, `stk_preclose`, `stk_st`, `stk_turnover`, `stk_valuation` |
| `high` | `high` | `stk_ohlcv` |
| `isST` | `is_st` | `stk_st` |
| `low` | `low` | `stk_ohlcv` |
| `open` | `open` | `stk_ohlcv` |
| `pbMRQ` | `pb` | `stk_valuation` |
| `pcfNcfTTM` | `pcf_ncf_ttm` | `stk_valuation` |
| `pctChg` | `change_pct` | `stk_ohlcv` |
| `peTTM` | `pe_ttm` | `stk_valuation` |
| `preclose` | `close_prev` | `stk_preclose` |
| `psTTM` | `ps_ttm` | `stk_valuation` |
| `tradestatus` | `trade_status` | `stk_ohlcv` |
| `turn` | `turnover_rate` | `stk_turnover` |
| `volume` | `volume` | `stk_ohlcv` |
| `adjustflag` | `adjustflag` | 豁免 |

### baostock/stock_hist → stk_ohlcv, stk_preclose, stk_valuation, stk_turnover, stk_st

- 证据：config/adapters/baostock.json kwargs.fields；docs/baostock-fetch-clean-report.cn.md:51；真实采样 2026-12-23..2026-12-25（沙箱 3 行；baostock/stock_hist/20261223_20261225/000001.SZ.parquet）；采样日 `2026-12-23..2026-12-25`
- 落地 17/18 列；未落 1 列

| raw 列 | 映射目标 | 落点 clean_type |
| --- | --- | --- |
| `amount` | `amount` | `stk_ohlcv` |
| `close` | `close` | `stk_ohlcv` |
| `code` | `symbol` | `stk_ohlcv`, `stk_preclose`, `stk_st`, `stk_turnover`, `stk_valuation` |
| `date` | `trade_date` | `stk_ohlcv`, `stk_preclose`, `stk_st`, `stk_turnover`, `stk_valuation` |
| `high` | `high` | `stk_ohlcv` |
| `isST` | `is_st` | `stk_st` |
| `low` | `low` | `stk_ohlcv` |
| `open` | `open` | `stk_ohlcv` |
| `pbMRQ` | `pb` | `stk_valuation` |
| `pcfNcfTTM` | `pcf_ncf_ttm` | `stk_valuation` |
| `pctChg` | `change_pct` | `stk_ohlcv` |
| `peTTM` | `pe_ttm` | `stk_valuation` |
| `preclose` | `close_prev` | `stk_preclose` |
| `psTTM` | `ps_ttm` | `stk_valuation` |
| `tradestatus` | `trade_status` | `stk_ohlcv` |
| `turn` | `turnover_rate` | `stk_turnover` |
| `volume` | `volume` | `stk_ohlcv` |
| `adjustflag` | `adjustflag` | 豁免 |

### baostock/stock_hist_5m → stk_5m

- 证据：config/adapters/baostock.json kwargs.fields；真实采样 2026-12-25（沙箱 48 行；baostock/stock_hist_5m/20261225_20261225/000001.SZ.parquet）；采样日 `2026-12-25`
- 落地 9/10 列；未落 1 列

| raw 列 | 映射目标 | 落点 clean_type |
| --- | --- | --- |
| `amount` | `amount` | `stk_5m` |
| `close` | `close` | `stk_5m` |
| `code` | `symbol` | `stk_5m` |
| `date` | `trade_date` | `stk_5m` |
| `high` | `high` | `stk_5m` |
| `low` | `low` | `stk_5m` |
| `open` | `open` | `stk_5m` |
| `time` | `trade_time` | `stk_5m` |
| `volume` | `volume` | `stk_5m` |
| `adjustflag` | `adjustflag` | 豁免 |

### baostock/stock_index_hist → stk_index_ohlcv

- 证据：config/adapters/baostock.json kwargs.fields
- 落地 10/10 列；未落 0 列

| raw 列 | 映射目标 | 落点 clean_type |
| --- | --- | --- |
| `date` | `trade_date` | `stk_index_ohlcv` |
| `code` | `symbol` | `stk_index_ohlcv` |
| `open` | `open` | `stk_index_ohlcv` |
| `high` | `high` | `stk_index_ohlcv` |
| `low` | `low` | `stk_index_ohlcv` |
| `close` | `close` | `stk_index_ohlcv` |
| `preclose` | `close_prev` | `stk_index_ohlcv` |
| `volume` | `volume` | `stk_index_ohlcv` |
| `amount` | `amount` | `stk_index_ohlcv` |
| `pctChg` | `change_pct` | `stk_index_ohlcv` |

### baostock/stock_index_single → stk_index_ohlcv

- 证据：config/adapters/baostock.json kwargs.fields
- 落地 10/10 列；未落 0 列

| raw 列 | 映射目标 | 落点 clean_type |
| --- | --- | --- |
| `date` | `trade_date` | `stk_index_ohlcv` |
| `code` | `symbol` | `stk_index_ohlcv` |
| `open` | `open` | `stk_index_ohlcv` |
| `high` | `high` | `stk_index_ohlcv` |
| `low` | `low` | `stk_index_ohlcv` |
| `close` | `close` | `stk_index_ohlcv` |
| `preclose` | `close_prev` | `stk_index_ohlcv` |
| `volume` | `volume` | `stk_index_ohlcv` |
| `amount` | `amount` | `stk_index_ohlcv` |
| `pctChg` | `change_pct` | `stk_index_ohlcv` |

### ftshare/etf_adj_hist → etf_adj

- 证据：docs/ftshare-fetch-clean-report.cn.md:75
- 落地 4/4 列；未落 0 列

| raw 列 | 映射目标 | 落点 clean_type |
| --- | --- | --- |
| `symbol` | `symbol` | `etf_adj` |
| `trade_date` | `trade_date` | `etf_adj` |
| `adj_factor` | `event_factor` | `etf_adj` |
| `ex_adj_factor` | `adj_factor` | `etf_adj` |

### ftshare/etf_hist → etf_ohlcv

- 证据：docs/ftshare-fetch-clean-report.cn.md:65；真实采样 2026-12-25（沙箱 1 行；ftshare/etf_hist/20261225_20261225/158000.SZ.parquet）；采样日 `2026-12-25`
- 落地 6/8 列；未落 2 列

| raw 列 | 映射目标 | 落点 clean_type |
| --- | --- | --- |
| `close` | `close` | `etf_ohlcv` |
| `high` | `high` | `etf_ohlcv` |
| `low` | `low` | `etf_ohlcv` |
| `open` | `open` | `etf_ohlcv` |
| `turnover` | `amount` | `etf_ohlcv` |
| `volume` | `volume` | `etf_ohlcv` |
| `ts_millis` | `ts_millis` | 暂缓裁决 |
| `ts_millis_open` | `ts_millis_open` | 暂缓裁决 |

### ftshare/stock_snapshot → stk_ohlcv, stk_preclose, stk_change_rate, stk_valuation, stk_turnover, stk_scale, stk_st, stk_bidask

- 证据：docs/ftshare-fetch-clean-report.cn.md:49-55；真实采样 2026-12-28 (realtime; --date ignored)（沙箱 5585 行；ftshare/stock_snapshot/20261225/20261225.parquet）；采样日 `2026-12-28 (realtime; --date ignored)`
- 落地 26/32 列；未落 6 列

| raw 列 | 映射目标 | 落点 clean_type |
| --- | --- | --- |
| `amplitude` | `amplitude` | `stk_ohlcv` |
| `bid_ask_ratio` | `bid_ask_ratio` | `stk_bidask` |
| `change` | `change` | `stk_ohlcv` |
| `change_rate` | `change_pct` | `stk_ohlcv` |
| `change_rate_day10` | `change_rate_day10` | `stk_change_rate` |
| `change_rate_day120` | `change_rate_day120` | `stk_change_rate` |
| `change_rate_day20` | `change_rate_day20` | `stk_change_rate` |
| `change_rate_day5` | `change_rate_day5` | `stk_change_rate` |
| `change_rate_day60` | `change_rate_day60` | `stk_change_rate` |
| `change_rate_ytd` | `change_rate_ytd` | `stk_change_rate` |
| `close` | `close` | `stk_ohlcv` |
| `float_a_shares` | `float_share` | `stk_scale` |
| `high` | `high` | `stk_ohlcv` |
| `low` | `low` | `stk_ohlcv` |
| `market_cap` | `total_mv` | `stk_scale` |
| `open` | `open` | `stk_ohlcv` |
| `pe_ttm` | `pe_ttm` | `stk_valuation` |
| `prev_close` | `close_prev` | `stk_preclose` |
| `shares` | `total_share` | `stk_scale` |
| `st` | `is_st` | `stk_st` |
| `status` | `trade_status` | `stk_ohlcv` |
| `symbol` | `symbol` | `stk_bidask`, `stk_change_rate`, `stk_ohlcv`, `stk_preclose`, `stk_scale`, `stk_st`, `stk_turnover`, `stk_valuation` |
| `tradable_a_market_cap` | `circ_mv` | `stk_scale` |
| `turnover` | `amount` | `stk_ohlcv` |
| `turnover_rate` | `turnover_rate` | `stk_turnover` |
| `volume` | `volume` | `stk_ohlcv` |
| `avg` | `avg` | 暂缓裁决 |
| `board` | `board` | 暂缓裁决 |
| `listing_date` | `listing_date` | 暂缓裁决 |
| `name` | `name` | 暂缓裁决 |
| `symbol_id` | `symbol_id` | 暂缓裁决 |
| `ts_millis` | `ts_millis` | 暂缓裁决 |

### ohlcvault/stock_hk_daily → stk_ohlcv_hk

- 证据：docs/ohlcvault-fetch-clean-report.cn.md:43；真实采样 2026-12-24（沙箱 1960 行；ohlcvault/stock_hk_daily/20261224/20261224.parquet）；采样日 `2026-12-24`
- 落地 8/9 列；未落 1 列

| raw 列 | 映射目标 | 落点 clean_type |
| --- | --- | --- |
| `amount` | `amount` | `stk_ohlcv_hk` |
| `close` | `close` | `stk_ohlcv_hk` |
| `d` | `trade_date` | `stk_ohlcv_hk` |
| `high` | `high` | `stk_ohlcv_hk` |
| `low` | `low` | `stk_ohlcv_hk` |
| `open` | `open` | `stk_ohlcv_hk` |
| `symbol` | `symbol` | `stk_ohlcv_hk` |
| `volume` | `volume` | `stk_ohlcv_hk` |
| `storage` | `storage` | 暂缓裁决 |

### ohlcvault/stock_hk_hist → stk_ohlcv_hk

- 证据：docs/ohlcvault-fetch-clean-report.cn.md:50；af 全 None，见 7.2
- 落地 7/8 列；未落 1 列

| raw 列 | 映射目标 | 落点 clean_type |
| --- | --- | --- |
| `date` | `trade_date` | `stk_ohlcv_hk` |
| `open` | `open` | `stk_ohlcv_hk` |
| `high` | `high` | `stk_ohlcv_hk` |
| `low` | `low` | `stk_ohlcv_hk` |
| `close` | `close` | `stk_ohlcv_hk` |
| `volume` | `volume` | `stk_ohlcv_hk` |
| `amount` | `amount` | `stk_ohlcv_hk` |
| `af` | `adj_factor` | 豁免 |

## 3. 字段缺口清单与处置

无待处置字段。

### 暂缓裁决（deferred）

已有真实值但暂不落盘，待元数据契约定稿或自算基准核实后再裁决：

- `ftshare/etf_hist:ts_millis`：暂缓：真实时间戳（09:30 开市），待元数据契约 stk_meta 定稿后裁决
- `ftshare/etf_hist:ts_millis_open`：暂缓：真实时间戳（15:00 收盘），待元数据契约 stk_meta 定稿后裁决
- `ftshare/stock_snapshot:avg`：暂缓：可由 turnover/volume 自算交叉验证（5575/5575 误差≤0.01），暂不进主契约
- `ftshare/stock_snapshot:board`：暂缓：静态属性，待 stk_code 元数据契约定稿
- `ftshare/stock_snapshot:listing_date`：暂缓：静态属性，待 stk_code 元数据契约定稿
- `ftshare/stock_snapshot:name`：暂缓：静态属性，待 stk_code 元数据契约定稿
- `ftshare/stock_snapshot:symbol_id`：暂缓：可由 symbol 推导，待 stk_code 元数据契约定稿
- `ftshare/stock_snapshot:ts_millis`：暂缓：实时快照时间戳（2026-12-28 15:59），且快照忽略 --date，待元数据契约定稿
- `ohlcvault/stock_hk_daily:storage`：暂缓：1960/1960 与 symbol 一一对应（hk.00100），可由 symbol 推导，暂不落盘

### 已确认豁免

- `baostock/stock_daily:adjustflag`：真实采样 2026-12-25：全列非空但恒为常量 3（不复权标志），无逐行信息量；仅作清洗上下文，不落 clean 契约
- `baostock/stock_hist:adjustflag`：真实采样 2026-12-25：全列非空但恒为常量 3（不复权标志），无逐行信息量；仅作清洗上下文，不落 clean 契约
- `baostock/stock_hist_5m:adjustflag`：真实采样 2026-12-25：全列非空但恒为常量 3（不复权标志），无逐行信息量；仅作清洗上下文，不落 clean 契约
- `ohlcvault/stock_hk_hist:af`：SDK 全 None；cleaner 映射 af→adj_factor 但 stk_ohlcv_hk output 无 adj_factor（docs/ohlcvault-fetch-clean-report.cn.md:131），无实际数据可落

处置原则（**先有真实采样证据，再裁决落地**）：
1. 源端全空或恒为单一常量的字段 → 登记豁免并注明真实采样证据，不补空列（如 `adjustflag` 恒 3、`af` 全 None）；
2. 源端有真实非零变化值且下游有明确语义的字段 → 补进对应 `clean.d/*.json` 的 `output` 并补字段类型/契约测试；
3. 有值但暂不采纳的字段（如 `ts_millis`、`name`、`avg`、`storage`）→ 在 `known_deferred` 登记暂缓原因，与豁免、待处置区分；后续按元数据契约定稿或自算基准核实结果再逐列裁决。

## 4. 待实测类型与批量抽样方案

以下 45 个调度类型尚未取得 raw parquet 列清单，不能断言字段级无遗漏：

| source | raw_type | 目标 clean_type(s) |
| --- | --- | --- |
| baostock | `etf_daily` | `etf_ohlcv`, `etf_turnover` |
| baostock | `stock_adj_daily` | `stk_adj` |
| baostock | `stock_adj_hist` | `stk_adj` |
| finzdata | `stock_us_adj_hist` | `stk_ohlcv_us_adj` |
| finzdata | `stock_us_fundamentals` | `stk_us_fundamentals` |
| finzdata | `stock_us_profile` | `stk_us_profile` |
| finzdata | `stock_us_valuation` | `stk_valuation` |
| ftshare | `stock_em_flow_daily` | `stk_flow` |
| ftshare | `stock_em_market_flow_daily` | `stk_market_flow` |
| ftshare | `stock_index_global_hist` | `stk_index_ohlcv_global` |
| ftshare | `stock_index_global_single` | `stk_index_ohlcv_global` |
| fuyao | `stock_adj_event_hist` | `stk_adj_event` |
| fuyao | `stock_finance_balance_hist` | `stk_balance` |
| fuyao | `stock_finance_cashflow_hist` | `stk_cashflow` |
| fuyao | `stock_finance_income_hist` | `stk_income` |
| fuyao | `stock_hot_daily` | `stk_hot` |
| massive | `stock_us_daily` | `stk_ohlcv_us` |
| massive | `stock_us_hist` | `stk_ohlcv_us` |
| ohlcvault | `stock_us_daily` | `stk_ohlcv_us` |
| tickflow | `stock_hk_adj_hist` | `stk_ohlcv_hk_adj` |
| tickflow | `stock_hk_hist` | `stk_ohlcv_hk` |
| tickflow | `stock_us_hist` | `stk_ohlcv_us` |
| tushare | `gold_daily` | `gold_sge` |
| tushare | `gold_hist` | `gold_sge` |
| tushare | `stock_adj_daily` | `stk_adj` |
| tushare | `stock_adj_hist` | `stk_adj` |
| tushare | `stock_daily` | `stk_ohlcv` |
| tushare | `stock_fundamentals_daily` | `stk_valuation`, `stk_turnover`, `stk_scale` |
| tushare | `stock_fundamentals_hist` | `stk_valuation`, `stk_turnover`, `stk_scale` |
| tushare | `stock_hist` | `stk_ohlcv` |
| tushare | `stock_index_basic_daily` | `stk_index_basic` |
| tushare | `stock_index_basic_hist` | `stk_index_basic` |
| tushare | `stock_index_hist` | `stk_index_ohlcv` |
| tushare | `stock_index_single` | `stk_index_ohlcv` |
| tushare | `stock_limit_daily` | `stk_limit` |
| tushare | `stock_limit_hist` | `stk_limit` |
| tushare | `stock_market_daily` | `stk_market` |
| tushare | `stock_market_hist` | `stk_market` |
| tushare | `stock_suspend_daily` | `stk_suspend` |
| tushare | `stock_suspend_hist` | `stk_suspend` |
| zzshare | `stock_lhb_daily` | `stk_lhb` |
| zzshare | `stock_sentiment_hist` | `stk_sentiment` |
| zzshare | `stock_uplimit_daily` | `stk_uplimit` |
| zzshare | `stock_uplimit_reason_daily` | `stk_uplimit_reason` |
| zzshare | `stock_valuation_daily` | `stk_valuation` |

抽样方法（优先从生产 `data/raw/` 直接取最近一个 parquet；无生产样本时用 `--test` 沙箱 + 极小 limit 真实抓取，不污染生产断点预算）：

```bash
# 1) 只读已有 parquet 的列清单与非空统计（Linux 用 .venv/bin/python，Windows 用 .venv/Scripts/python.exe）
python -c "import pyarrow.parquet as pq,sys; print(sys.argv[1], pq.read_schema(sys.argv[1]).names)" <raw.parquet>
# 2) 沙箱小样本真实抓取（--test 目录须在项目根之外，.env 仍由 DFX_PROJECT_DIR 加载）
scripts/fetch_batch.sh --test /tmp/dfx-matrix-sample --source <src> --types <ft> --date <trade_date> --limit-inner 1
# 3) 把列清单与 column_stats 追加到 scripts/utils/raw_clean_matrix_evidence.json，再重跑：
python scripts/utils/raw_clean_matrix.py --check
```

## 5. 数据完整性、正确性与可靠性保障

覆盖矩阵只保证「不遗漏」，还需以下三类验证保证「不错、不漏行、可持续」：

### 5.1 主备数据源互校

- 同源主备：A 股日线 `baostock/stock_daily` 与 `tushare/stock_daily` 同日按 `symbol` 对齐 `open/high/low/close/volume/amount`，容差沿用 `selector.json` 的 `abs=0.01 / rel=1e-4`；
- 跨形态主备：`stock_daily`（截面）与 `stock_hist`（单标的区间）同日同标的逐字段比对（massive 报告已验证 AAPL/SNDK 五字段一致、tushare 报告已验证 6 字段一致），纳入每日自动校验；
- 复权链：`tushare/stock_adj_daily` 与 `baostock/stock_adj_daily` 对齐 `adj_factor`；`tickflow/stock_hk_adj_hist` 与 `ohlcvault/stock_hk_hist` 对齐前复权价；`finzdata/stock_us_adj_hist` 与 `massive/stock_us_hist` 对齐原始价与复权价。

### 5.2 截面与历史比对

- 同一 `(source, type)` 的截面日与历史区间重叠日必须逐行相等（例如 `stock_snapshot` 16:15 首抓 vs 17:15 补抓、global/gold 08:45 vs 10:45、美股 10:00 vs 12:00）；
- `select` 阶段按 `(date, clean_type)` 合并时，校验 `data/select/.../_manifest.json` v2 的 `rows` 与 `source_rows`、`conflicts`、`intra_source_inconsistent`，行数变化必须可解释；
- 每日与上一交易日比对行数与标的集合，异常波动（如全市场行数骤降、symbol 集合缺头部标的）触发告警而非静默入库。

### 5.3 交叉计算验证

- 沿用 `docs/derived-and-clean-contracts-proposal.md` 的「双算校验」：clean 保留源方字段，derive 从客观量独立计算，`expect_zero` 用 `abs=0.01 / rel=1e-4` 判定；当前 `stk_preclose`（双源 `preclose`/`prev_close` → `close_prev`，语义为 `close(t-1)`，与 `close_adj` 复权口径不同）已接入 `derive.d/stk_close.json` 的 `close_prev.expect_zero`；`stk_change_rate` 仅沉淀 6 列多周期涨跌幅源值，待复权/YTD 基准口径核实后再加双算断言；
- 逐行一致性校验（`clean.d/stk_base.json` 的 `consistency`）：`high >= max(low, open, close)`、`low <= min(open, close)`、`trade_status` 与 `volume/close` 一致；
- 指标间恒等式：`amount ≈ volume × avg_price`、`change = close - close_adj`、`change_pct = (close - close_adj) / close_adj × 100`、`total_mv = close × total_share`、`circ_mv = close × float_share`；
- 覆盖率对账：`data/done/fetch` → `data/done/clean` → `data/done/select` → `data/done/load` 四段断点按日核对，配合 `SUSPICIOUS-EMPTY` 与 complete marker 阻塞 slice 的检测，形成每日只读对账报告。

### 5.4 真实采样实证与边界

> 采样日：2026-12-28 · --test /tmp/dfx-matrix-sample 沙箱真实采样（沿用项目 .env；不污染生产断点）

1. 主备互校：baostock/stock_daily@2026-12-25（5225 行）与 ftshare/stock_snapshot 实测 2026-12-28 15:59 实时截面（5585 行）按标准代码对齐 5225 对；ftshare.prev_close 与 baostock.close(12-25) 匹配 5220/5225（中位绝对误差 0），证明两源价格准确但**快照的 --date 不约束实际行情日**。
2. 交叉计算验证：ftshare avg 与 turnover/volume 在 5575/5575 行内绝对误差 ≤0.01（中位数 0）；baostock preclose 与 close/(1+pctChg/100) 在 5217/5217 行内误差 ≤0.02（中位 2.6e-6）。
3. 可靠性边界：ftshare/stock_snapshot 为实时快照，任何按 --date 补历史日的调用都会把执行时刻行情写入历史日期路径；只允许在当日交易时段/收盘后抓取当日快照，不得用于历史日截面回放或跨日主备比对。
4. 新契约落地实证：baostock:preclose 与 ftshare:prev_close 统一映射为 close_prev（close(t-1)，与 close_adj 复权口径语义不同），洗入 stk_preclose；真实清洗产出 baostock 5225 行、ftshare 5585 行，000001.SZ 两源 close_prev 同为 12.06。derive.d/stk_close.json 增加 stk_preclose@lag0 依赖与 close_prev.expect_zero = close_prev - stk_preclose.close_prev（容差 0.01）。
5. 新契约落地实证：ftshare:change_rate_day5/10/20/60/120、change_rate_ytd 共 6 列洗入 stk_change_rate（5585 行全非空，小数比例），仅沉淀源值，待复权与 YTD 基准口径核实后再接自算 expect_zero；其余 9 列标记 deferred。

## 6. 被矩阵引用的 clean_type（供落库 DDL 派生）

共 37 类：

| clean_type | 来源 raw_type 数 |
| --- | ---: |
| `etf_adj` | 1 |
| `etf_ohlcv` | 2 |
| `etf_turnover` | 1 |
| `gold_sge` | 2 |
| `stk_5m` | 1 |
| `stk_adj` | 4 |
| `stk_adj_event` | 1 |
| `stk_balance` | 1 |
| `stk_bidask` | 1 |
| `stk_cashflow` | 1 |
| `stk_change_rate` | 1 |
| `stk_flow` | 1 |
| `stk_hot` | 1 |
| `stk_income` | 1 |
| `stk_index_basic` | 2 |
| `stk_index_ohlcv` | 4 |
| `stk_index_ohlcv_global` | 2 |
| `stk_lhb` | 1 |
| `stk_limit` | 2 |
| `stk_market` | 2 |
| `stk_market_flow` | 1 |
| `stk_ohlcv` | 5 |
| `stk_ohlcv_hk` | 3 |
| `stk_ohlcv_hk_adj` | 1 |
| `stk_ohlcv_us` | 4 |
| `stk_ohlcv_us_adj` | 1 |
| `stk_preclose` | 3 |
| `stk_scale` | 3 |
| `stk_sentiment` | 1 |
| `stk_st` | 3 |
| `stk_suspend` | 2 |
| `stk_turnover` | 5 |
| `stk_uplimit` | 1 |
| `stk_uplimit_reason` | 1 |
| `stk_us_fundamentals` | 1 |
| `stk_us_profile` | 1 |
| `stk_valuation` | 7 |
