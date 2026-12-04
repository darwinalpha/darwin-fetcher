# Massive 数据源抓取与清洗评估报告

日期：2026-12-04
范围：`stock_us_daily`（全市场日截面）+ `stock_us_hist`（逐 symbol 历史），3 个交易日；
并实测 massive `adjusted` 与 finzdata `adjust` 的复权语义，回答 `stock_us_adj_hist` /
`stock_us_adj_daily` 的取舍。

## 1. 执行摘要

- **抓取链路正常**：5 个单元（3 daily + 2 hist）全 done，队列 5 事件全 ack，pending/leased/failed=0。
- **数据合理**：daily 每日 12652/12732/12736 行，hist 各 3 行；OHLC 无违规、无重复 symbol；
  `stock_us_daily` 与 `stock_us_hist` 同日 5 字段完全一致。
- **复权语义实测**（关键）：
  - massive `adjusted=true` = **仅拆股前复权**（SNDK 1→8 拆股，前日 close 797.24→99.655=÷8；分红不调）
  - finzdata `adjust=all` = **分红+拆股全复权**（AAPL 2026-11-12 分红 0.27，11-10 close 348.51→348.2454）
  - 因此 massive **不能**单独提供美股完整 `adj_factor`；finzdata 已有 `stock_us_adj_daily`（`adjust=all`）但 clean 输出 `stk_ohlcv_us`，与原始价同契约，select 阶段无法区分 raw/adj。
- **结论**：建议新增 `stock_us_adj_hist`（finzdata，全复权）+ 独立契约 `stk_ohlcv_us_adj`；
  **不建议**新增 `stock_us_adj_daily`（理由见 §5）。

## 2. 复权语义实测（回答 Q1/Q2 的依据）

### 2.1 massive adjusted=true：只调拆股

SNDK 2026-11-20 执行 1→8 正向拆股（Polygon `/v3/reference/splits` 确认）：

| 日期 | adjusted=false close | adjusted=true close | 比值 |
|---|---|---|---|
| 2026-11-17 | 797.24 | 99.655 | 1/8 |
| 2026-11-18 | 776.22 | 97.0275 | 1/8 |
| 2026-11-19 | 755.16 | 94.395 | 1/8 |
| 2026-11-20（拆股日） | 79.24 | 79.24 | 1 |
| 2026-11-23 | 87.71 | 87.71 | 1 |

→ `adjusted=true` 是**拆股前复权**（历史价按拆股比例回溯调整），**分红完全不调**。

### 2.2 finzdata adjust=all：分红+拆股全复权

AAPL 2026-11-12 除息 $0.27（finzdata `actions` 确认）：

| adjust | 2026-11-10 close | 2026-11-11 close | 2026-11-12 close |
|---|---|---|---|
| none | 348.51 | 355.63 | 354.88 |
| splits | 348.51 | 355.63 | 354.88 |
| all | 348.2454 | 355.36 | 354.88 |

→ `adjust=all` 在除息前一日下调 0.2646（≈分红 0.27 的折现），是**全复权**；
`adjust=splits` 与 massive `adjusted=true` 等价。

### 2.3 现有 finzdata 配置的两个问题

1. **命名**：`stock_us_adj_daily` 实为 `merge ${this.fetch.defaults.hist}`（symbol+start/end），
   周期语义是 hist，非 daily（与 D27 刚修的 tushare `stock_index_daily` 同类问题）。
2. **契约冲突**：`cleaners/finzdata.json` 把 `stock_us_adj_daily` 映射到 `stk_ohlcv_us`，
   与 massive 原始价**同一契约**。select 阶段按 clean_type 或契约名无法区分 raw/adj，
   无法按 tickflow 方案（`stk_ohlcv_hk` vs `stk_ohlcv_hk_adj`）反推 `adj_factor`。

## 3. 抓取执行

隔离 root `.tmp_massive_eval`，真实 `MASSIVE_API_KEY`，批次脚本默认启用 clean consumer：

| 批次 | 类型 | 单元 | 结果 |
|---|---|---|---|
| 1 | stock_us_daily | 2026-12-01 / 02 / 03 | 3 done，12652/12732/12736 行 |
| 2 | stock_us_hist | AAPL / SNDK（区间 12-01~12-03） | 2 done，各 3 行 |

- 单元态：5 done，0 empty/skip/fail/other
- 队列：fetch-done/done=5，pending/leased/failed=0
- fetch done=5，clean done=5
- 无 ERROR 日志（tushare 评估中发现的 `--date+--symbol` 误报已修，本次未复现）

## 4. clean consumer 与 log message 评估

- **consumer**：每次 fetch 后立即 EVENT→clean→ack，日志
  `CONSUMER max=1 reached, stopping` / `drained: consumed=1 acked=1 failed=0`；
  批次收尾 `consumed=0` 表示队列已空（已跟进消费完），非未消费。链路正常。
- **log message**：格式统一 `[时间] [级别] 组件: 事件 ...`；
  `RUN/DONE/EVENT/CLEAN-DONE` 四段齐全，clean 行带 `types=stk_ohlcv_us rows=N`。
  无 ERROR/异常栈，无需修复。
- **已知环境坑**（不影响结果）：`[safe-delete][SAFE_DELETE_INVALID_PATH] embedded drive prefix is not allowed`
  来自 `DARWIN_FETCHER_BIN` 带盘符路径的清理动作，与 tushare 评估一致。

## 5. 数据合理性与 `adj_daily` 取舍

### 5.1 数据质量

- raw → clean 行数全对齐（daily 12652/12732/12736，hist 3+3）
- clean 13 列：`symbol, trade_date, trade_status, open, high, low, close, volume, amount,
  close_adj, change, change_pct, amplitude`；后 4 列为契约列但源端无数据（None），符合契约预期
- OHLC 违规=0，重复 symbol=0，null close=0
- 异常值：`ZZZTS` close=1e6（vol=1）、`ZTEST`/`ZTST` vol=0——均为 Polygon 测试票，非源缺陷
- `stock_us_daily`(20261202) 与 `stock_us_hist`(同区间同日) 的 AAPL/SNDK 五字段完全一致

### 5.2 Q1：是否新增 `stock_us_adj_hist`？——建议新增，但**源选 finzdata 而非 massive**

- 若用 massive `adjusted=true`：只能得到**拆股因子**，分红缺失，无法推算完整 `adj_factor`，
  且 massive 的 `stock_us_hist` 主源定位是原始价，复权语义与 finzdata 重复。
- 若用 finzdata `adjust=all`：天然全复权（分红+拆股），与 tickflow HK 的 `adjust=forward`
  方案完全同构。落地形态：
  - 类型 `stock_us_adj_hist`（现有 `stock_us_adj_daily` 改名，D18/D27 语义对齐）
  - 契约 `stk_ohlcv_us_adj`（merge `stk_ohlcv_us`，字段同构，exchange=NYSE），
    与 `stk_ohlcv_us` 配对供 select 阶段按 symbol+trade_date 反推 `adj_factor
    = adj_close / raw_close`
  - cleaner 映射 `stock_us_adj_hist → stk_ohlcv_us_adj`
- 注：前复权（`adjust=all` 与 tickflow `forward` 同为前复权）下 `adj_factor` 最新=1、历史<1，
  与 ftshare `ex_adj_factor`（后复权，最新最大）方向相反，select 公式需统一口径。

### 5.3 Q2：是否新增 `stock_us_adj_daily`？——**不建议**

1. **因子语义不支持 daily 单点**：前复权因子依赖"最新价"锚点，任何新分红/拆股都会**回溯改变全历史**
   的复权价。只抓单日 adj_close 无法推算历史因子（必须配合全历史 raw 重算），
   与 tickflow HK 只做 `stock_hk_adj_hist`（无 daily）的设计一致。
2. **已有类型即 daily 之名、hist 之实**：finzdata 现在的 `stock_us_adj_daily` 就是
   `merge hist`（symbol+start/end），改名 `stock_us_adj_hist` 即可覆盖实际需求，
   再新增一个 daily 会造成语义重叠。
3. **全市场 daily 复权不经济**：massive `grouped` 一次调用可取全市场 raw，
   但 `adjusted=true` 仍只调拆股；finzdata 逐 symbol 全市场 daily=5000+ 请求/日，
   多 key 轮转也代价高。每日增量应通过"重跑 hist 窗口"或 select 阶段增量派生实现。
4. 若未来确需**拆股事件日频检测**，应走 `/v3/reference/splits` 公司行动类型（一次调用全市场），
   而非 `adj_daily` 语义。

## 6. 结论与后续

| 项 | 结论 |
|---|---|
| massive 数据抓取/清洗 | 正常，可直接使用 |
| massive `stock_us_adj_hist`（adjusted=true） | **不建议**——只调拆股，缺分红 |
| finzdata `stock_us_adj_hist`（adjust=all） | **建议**——改名现有 `stock_us_adj_daily` + 独立契约 `stk_ohlcv_us_adj` |
| `stock_us_adj_daily` | **不建议新增**——语义不成立，见 §5.3 |
| 临时数据 | `.tmp_massive_eval` 已在验证后清理 |

## 7. 落地与 adj_factor 端到端验证（2026-12-04，用户确认后）

用户确认采用 finzdata 方案（不在 massive 额外下载 adj）。已落地：
- `adapters/finzdata.json`：`stock_us_adj_daily` → **`stock_us_adj_hist`**（merge hist，`adjust=all`）
- 新契约 `clean.d/stk_ohlcv_us_adj.json`（merge `stk_ohlcv_us`，exchange=NYSE）
- `cleaners/finzdata.json`：映射改指 `stk_ohlcv_us_adj`（不再与 raw 同契约）
- 测试断言同步（test_config.py 3 处、test_cleaner.py 1 处）；unit+contract 94 绿

**端到端验证**（隔离 root `.tmp_adj_eval`，真实 key，走 fetch→queue→clean 全链路）：

抓取 finzdata `stock_us_adj_hist` + massive `stock_us_hist`，同窗口 2026-11-10~11-24，
symbol AAPL/SNDK。4 单元全 done，clean 产物正确分离到两个契约：

| 契约 | 来源 | 文件 | 行数 |
|---|---|---|---|
| `stk_ohlcv_us` | massive（raw） | massive/20261110_20261124/{AAPL,SNDK}.parquet | 11 + 11 |
| `stk_ohlcv_us_adj` | finzdata（全复权） | finzdata/20261110_20261124/{AAPL,SNDK}.parquet | 11 + 11 |

按 `symbol + trade_date` join，反推 `adj_factor = close_adj / close_raw`，结果：

| 校验项 | SNDK（1→8 拆股，11-20） | AAPL（$0.27 分红，11-12） |
|---|---|---|
| 事件日前因子 | 0.125（=1/8，11-10~11-19 恒 8 日） | 0.999241（11-10~11-11） |
| 事件日及之后因子 | 1.000（11-20~11-24） | 1.000（11-12~11-24） |
| `event_factor` = 当日/前日 | 8.000000（预期 8.0，✓） | 1.000760（预期 1/(1−0.27/354.88)=1.000761，✓） |
| 单调非递减（按日升序） | ✓ | ✓ |
| 最新日因子 | 1.000 ✓ | 1.000 ✓ |
| OHLC 四字段缩放一致 | ✓（均为同一因子） | ✓ |
| 成交量口径 | 拆股前 ×8（与价格 ÷8 对应，标准前复权） | ×1（分红不动量） |

**结论**：该思路可得到**正确的 `adj_factor`**——已用两个真实公司行动事件
（拆股比例、分红除息价）独立校验数值与跳变点，全部吻合。

**口径提示**：前复权（adjust=all / forward）下最新=1、历史<1，与 ftshare
`ex_adj_factor`（后复权，最新最大）方向相反，select 派生公式需统一。
select 引擎尚未实现，`adj_factor` 派生公式待 select 阶段落地（与 tickflow HK 同批）。
