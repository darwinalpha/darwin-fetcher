# FTShare 数据源抓取与清洗分析报告

日期：2026-12-03  
范围：仅 `ftshare`（不涉及其它源）  
环境：`darwin-fetcher` venv；`fetch_batch.sh` 默认开启 fetch-done 队列 + 内联 clean

## 1. 执行摘要

| 项目 | 内容 |
| --- | --- |
| 抓取类型 | `stock_snapshot`、`etf_hist`、`etf_adj_hist`（3 种，均为启用态） |
| 范围 | 快照 2026-11-24 / 11-25 / 11-26；ETF 历史 2026-11-23 ~ 11-28，10 只 ETF |
| 样本 ETF | 510300.SH / 510500.SH / 159919.SZ / 510050.SH / 588000.SH / 512480.SH / 512880.SH / 515030.SH / 159915.SZ / 159949.SZ |
| 抓取结果 | ETF 20/20 done；快照 11-24 首次 HTTP 503、重试后成功，11-25/11-26 成功 |
| 清洗结果 | 快照 3 × 6 类 = 18 份 parquet，每类 16,746 行；ETF 2 类 × 10 symbol = 20 份 parquet，每类 50 行 |
| 事件队列 | `data/queue/fetch-done/done/` 中 ftshare 事件 24 个；最终 `pending=0 / leased=0 / failed=0` |
| 核心结论 | 三类接口都能跑通，字段映射与清洗一致性校验全部通过；**但 `stock_snapshot` 接口返回的是调用时刻的实时快照，不是请求日期的历史数据**，当前被清洗层按请求日期落库，属于需要决策的 P0 数据正确性问题 |

执行方式（主批量命令内完成抓取 + 逐单元清洗，无需另跑 `clean_batch.sh`）：

```bash
export DARWIN_FETCHER_PYTHON="$PWD/.venv/Scripts/python.exe"
export DARWIN_FETCHER_BIN="$PWD/.venv/Scripts/python.exe -m darwin_fetcher.share.fetch"
export DARWIN_CLEAN_BIN="$PWD/.venv/Scripts/python.exe -m darwin_fetcher.share.clean"
bash scripts/fetch_batch.sh --source ftshare \
  --types stock_snapshot,etf_hist,etf_adj_hist \
  --symbols 510300.SH,510500.SH,159919.SZ,510050.SH,588000.SH,512480.SH,512880.SH,515030.SH,159915.SZ,159949.SZ \
  --start 2026-11-23 --end 2026-11-28 --root "$PWD" --overwrite
```

说明：批次首次运行超过单次命令时限被中断，留下 1 个 `leased/` 孤儿事件；用新加的
`dsh::queue::reap` 回收后完成清洗，随后补跑 11-24~11-26 快照批次补齐产物。

## 2. 配置变更对齐：`etf_single` 已删除

用户从 `config/adapters/ftshare.json` 删除 `etf_single`（原为 disabled 的 ETF 单日备用类型），
并从 `config/cleaners/ftshare.json` 删除对应映射 `etf_single → etf_hist`。本次已同步：

- `docs/HANDOFF.md`：D20b 改为"已删除（不再保留备用类型）"；D20 校验章节里提到该类型的历史缺陷说明加注"后者现已删除"；
- `README.cn.md` / `README.md`：ftshare 行改为"etf_single 已删除"；顺带修正 baostock 行为 8 种启用（`stock_hist_5m` 已启用、`code_meta` / `stock_single_5m` 已删除）；
- `tests/unit/test_config.py`、`tests/contract` 无 `etf_single` 断言，79 项全绿。

当前 ftshare 仅 3 种启用类型，全部参与本次实测。

## 3. 原始层（`data/raw/ftshare`）

### 3.1 stock_snapshot（截面，32 列）

`20261125/20261125.parquet`：`(5582, 32)`。列：

```
amplitude, avg, bid_ask_ratio, board, change, change_rate, change_rate_day5/10/20/60/120,
change_rate_ytd, close, float_a_shares, high, listing_date, low, market_cap, name, open,
pe_ttm, prev_close, shares, st, status, symbol, symbol_id, tradable_a_market_cap,
ts_millis, turnover, turnover_rate, volume
```

- 全市场 5,582 只，按 `symbol` 唯一；`board` 覆盖主板/创业板/科创板等；
- **数值列以字符串存储**（`open/high/low/close/volume/turnover/market_cap` 等均为 object），
  清洗引擎负责 `to_numeric` 转换；这是源端形态，非落盘缺陷；
- `ts_millis` 只有 42 个不同值，范围 `2026-12-03 15:00:02 ~ 16:00:11 (UTC+8)`。

### 3.2 etf_hist（10 symbol × 5 交易日，8 列）

`20261123_20261128/510300.SH.parquet`：`(5, 8)`。列：
`close, high, low, open, ts_millis, ts_millis_open, turnover, volume`。

- 每只 ETF 5 行，交易日 11-23 / 24 / 25 / 26 / 27（11-28 为周六，无数据）；
- 原始层**没有 symbol / trade_date 列**：symbol 来自清洗上下文，trade_date 由
  `ftshare_fill_trade_date` middleware 从 `ts_millis`（UTC+8）推导；
- `ts_millis_open` 比 `ts_millis` 早约 5 小时（开盘时刻），保留在原始层。

### 3.3 etf_adj_hist（10 symbol × 5 交易日，4 列）

`20261123_20261128/510300.SH.parquet`：`(5, 4)`。列：`symbol, trade_date, adj_factor, ex_adj_factor`。

- 源端已带 `trade_date`（`YYYYMMDD` 字符串）；
- 本批次内每只 ETF 的 `adj_factor` 恒为 `1.0`、`ex_adj_factor` 为各 ETF 的固定值
  （如 510300.SH = 0.4700348684），5 个交易日无变化。

## 4. 清洗层（`data/clean/{clean_type}/ftshare/...`）

### 4.1 stock_snapshot → 6 类（各 16,746 行）

| clean_type | 列数 | 有值列 | 说明 |
| --- | --- | --- | --- |
| `stk_ohlcv` | 13 | 13/13 | symbol / trade_date / trade_status / OHLCV / amount / close_adj / change / change_pct / amplitude |
| `stk_valuation` | 14 | **3/14** | 仅 `symbol / trade_date / pe_ttm`；pb / ps / dv / roe 等源端无数据 |
| `stk_turnover` | 5 | **3/5** | 仅 `turnover_rate`；`turnover_rate_f` / `volume_ratio` 为空 |
| `stk_scale` | 7 | 6/7 | total_share / float_share / total_mv / circ_mv 有值；`free_share` 为空 |
| `stk_st` | 3 | 3/3 | `is_st`，源端 `st` 布尔映射为 0/1 |
| `stk_bidask` | 3 | 3/3 | `bid_ask_ratio` 透传 |

### 4.2 etf_hist → `etf_ohlcv`（13 列，50 行）

列与 `stk_ohlcv` 同构：`symbol / trade_date / trade_status / open / high / low / close /
volume / amount / close_adj / change / change_pct / amplitude`。

- `amount` = 源端 `turnover`；OHLCV 原样透传；
- `close_adj / change / change_pct / amplitude` **4 列全空**（源端没有前收盘价，无法推导）；
- `trade_status` 全为布尔 `True`，而 `stk_ohlcv` 是整数 `1` —— 同一字段跨 clean_type 类型不一致。

### 4.3 etf_adj_hist → `etf_adj`（4 列，50 行）

`symbol / trade_date / adj_factor / event_factor`：源端 `ex_adj_factor` → `adj_factor`，
源端 `adj_factor`（恒 1.0）→ `event_factor`。映射方向与契约一致。

## 5. 一致性校验（11-25 快照 + 510300.SH ETF）

全部按 `symbol` / `trade_date` 对齐后比较：

| 校验项 | 结果 |
| --- | --- |
| 快照 OHLCV 透传（open/high/low/close/volume） | max diff = **0** |
| 快照 `turnover` → `amount` | max diff = **0** |
| 快照 `change_rate × 100` → `change_pct` | max diff = **0** |
| 快照 `amplitude × 100` → `amplitude` | max diff = **0** |
| 快照 `turnover_rate × 100` → `turnover_rate` | max diff = **0** |
| 快照 `prev_close` → `close_adj`（公式） | max diff = 1.14e-13（浮点精度） |
| 快照 `status=Normal` → `trade_status=1` | 5582 / 5582 匹配 |
| 快照 `st=False` → `is_st=0` | 5582 / 5582 匹配 |
| ETF `ts_millis` → `trade_date`（UTC+8） | 5 / 5 匹配（排序后） |
| ETF OHLCV / `turnover` → `amount` 透传 | max diff = **0** |
| ETF 复权因子字段互换 | `ex_adj_factor→adj_factor`、`adj_factor→event_factor` 正确 |

## 6. 内容分析

### 6.1 快照市场宽度（11-24 / 11-25 / 11-26）

三日统计完全一致：5,582 只，上涨 3,533 / 下跌 1,866 / 平盘 183，中位数 +0.554%，
最大 +29.90%、最小 -11.33%，停牌 7 只。**这不是市场三天真的相同，而是同一份实时快照
被复制成三份**（见 6.3）。样本行：000001.SZ 收 12.10（-0.083%）、000002.SZ 收 2.98（-3.560%）。

### 6.2 ETF 样本（11-23 ~ 11-27，10 只）

每只 5 个交易日，收盘价区间 0.696 ~ 6.404；`volume` / `amount` 50/50 有值。
510300.SH 从 11-23 的 4.023 涨到 11-27 的 4.162，其中 11-24 成交额 55.7 亿、
11-27 放大到 123.7 亿。10 只 ETF 的 `etf_ohlcv` 派生列均为空，无法直接做涨跌幅比较。

### 6.3 P0 发现：`stock_snapshot` 返回实时数据而非历史

三个请求日期的 raw parquet **字节完全相同**（SHA-256 前 16 位均为 `0ceec3c74e657ff8`），
`ts_millis` 全部落在 `2026-12-03 15:00~16:00 (UTC+8)`，即本次运行时刻。

根因：`stock_daec_stocks` 是实时行情接口，配置 kwargs 只有 `board / all_pages /
max_pages`，**没有日期参数**；`--date` 只被 batch 用来切分单元并作为 clean 的
`trade_date` 上下文。于是三次请求拿到同一份实时快照，被分别写成 11-24 / 11-25 / 11-26
的历史数据。仓库里更早的 11-23 / 11-27 / 11-30 快照也是同类产物（其中两次 clean 失败）。

影响：以 `stock_snapshot` 作为历史日线源会产出**错误标注日期**的数据，且无法从
manifest 或 clean 记录发现（hash 一致、行数一致、校验全通过）。建议三选一：

1. 把 `stock_snapshot` 明确为**实时快照**类型，按实际采集时间落 `date_key`，不再接受 `--date` 回溯；
2. 为 ftshare 换成支持历史日期的快照接口（若 SDK 提供）；
3. 在 wrapper 增加校验：raw `ts_millis` 推导的日期与请求 `--date` 不一致时置 `fail.`，阻断错误入库。

在决策前，**不要将现有 `stk_*` 的 ftshare 快照产物当作历史数据使用**。

## 7. 数据质量小结

| 级别 | 问题 | 状态 |
| --- | --- | --- |
| P0 | 快照实时数据被标注为历史日期（6.3） | 待决策 |
| P1 | `etf_ohlcv` 的 close_adj / change / change_pct / amplitude 全空 | 源端无前收盘价，需确认下游是否接受 |
| P1 | `trade_status` 在 `etf_ohlcv` 为 bool、`stk_ohlcv` 为 int | 类型不一致，建议统一 |
| P2 | `etf_adj` 5 日因子恒定，疑似返回当前因子而非历史序列 | 需与 SDK 语义确认 |
| P2 | `stk_valuation` 3/14、`stk_turnover` 3/5 有值 | 源端字段有限，非清洗缺陷 |
| P2 | 原始数值列以字符串存储 | 引擎已转换，仅提示 |
| 运行 | 11-24 首次 HTTP 503，重试成功 | 上游瞬时故障 |
| 运行 | 批次中断留下 1 个 leased 孤儿事件 | 已由 `dsh::queue::reap` 回收并确认 |
| 环境 | 消费者若缺少 `DARWIN_FETCHER_PYTHON`，`dfx::py` 失败会被当作"无 clean mapping"写 `skip.` 终态断点 | 本次手工补跑时遇到；**已修复**：`clean_wrapper.sh` 现在把 python 层失败按 exit 1 返回，不写终态断点；新增回归用例 |

## 8. 结论

- ftshare 三条链路（快照 / ETF K 线 / ETF 复权因子）均可实际抓取并自动清洗；字段映射、
  单位换算、日期推导、事件队列和孤儿租约回收全部验证通过；
- 清洗产物规模：快照 6 类 × 16,746 行，ETF 2 类 × 50 行；
- 唯一阻塞性问题是快照接口不具备历史能力（6.3）。在决定处理方式前，ftshare 快照不应
  作为历史日线源接入下游；ETF 两类数据可以正常使用，但 `etf_ohlcv` 的派生列为空、
  `etf_adj` 的因子序列是否历史需进一步确认。
