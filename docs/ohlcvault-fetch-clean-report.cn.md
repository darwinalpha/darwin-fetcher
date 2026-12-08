# OHLCVault 数据源抓取与清洗分析报告

日期：2026-12-04
环境：darwin-fetcher venv（`ohlcvault[pandas]` SDK 0.3.1，快照 `8ca888aeed2aa77e`，镜像 2 个）
数据根：`/tmp/dfx_ohlcvault`（隔离，不污染工作区 `data/`）

## 1. 执行摘要

| 项 | 结果 |
|---|---|
| 链路 | `fetch_batch.sh` → wrapper → `darwin-fetch` → fetch-done 队列 → 消费者 → `darwin-clean`（默认开启，无手动 clean） |
| 截面 `stock_hk_daily` | 2026-11-30 / 12-01 两个交易日，各 2,178 / 2,163 只港股，2/2 done |
| 单标的 `stock_hk_hist` | 5 只港股 × 2026-11-23~11-27（5 交易日），5/5 done |
| 清洗产物 | `stk_ohlcv_hk` 契约 7 份 parquet（2 截面 + 5 单标的） |
| 事件队列 | 7 个 fetch-done 事件全部被消费者消费并 ack；最终 `pending=0 / leased=0 / done=7 / failed=0` |
| 数值一致性 | raw vs clean 全部列 maxdiff = 0；SDK 直查 vs pipeline 产出逐行一致 |
| 结论 | 两类接口 + 清洗消费者链路全部正确；两处设计观察（af 丢失、倒序）见第 7 节 |

## 2. 执行方式

```bash
export DARWIN_FETCHER_PYTHON="$PWD/.venv/Scripts/python.exe"
export DARWIN_FETCHER_BIN="$PWD/.venv/Scripts/python.exe -m darwin_fetcher.share.fetch"
export DARWIN_CLEAN_BIN="$PWD/.venv/Scripts/python.exe -m darwin_fetcher.share.clean"

# 批次 A：截面（全市场一日）
bash scripts/fetch_batch.sh --source ohlcvault --types stock_hk_daily \
  --start 2026-11-30 --end 2026-12-01 --root /tmp/dfx_ohlcvault

# 批次 B：单标的（5 只港股 × 5 交易日）
bash scripts/fetch_batch.sh --source ohlcvault --types stock_hk_hist \
  --symbols 00700.HK,09988.HK,03690.HK,00981.HK,00005.HK \
  --start 2026-11-23 --end 2026-11-27 --root /tmp/dfx_ohlcvault
```

说明：两个类型都无需 API key；`fetch_batch.sh` 默认开启 fetch-done 队列 + 内联 clean
消费者，无需另跑 `clean_batch.sh`。

## 3. 原始层（`data/raw/ohlcvault`）

### 3.1 stock_hk_daily（截面，cross_section）

- 9 列：`symbol / storage / d / open / high / low / close / volume / amount`
- `symbol` 格式 `xxxxx.HK`；`d` 为 int64 格式日期（`20261130`）；`storage` 为内部存储键（`hk.09988`）
- 11-30：2,178 只；12-01：2,163 只（两日交集 1,960，差异为停牌/新上市/退市标的的自然波动）
- 排序：按成交额降序（SDK `cross_section` 默认 `sort_by=amount, ascending=False`）

### 3.2 stock_hk_hist（单标的，daily）

- 8 列：`date / open / high / low / close / volume / amount / af`
- `date` 为 date 类型（正序 11-23 → 11-27）；**无 symbol 列**（symbol 编码在 unit 名中，由清洗中间件注入）
- `af`（复权因子）**全为 None**（SDK 未提供，见 7.2）

## 4. 清洗层（`data/clean/stk_ohlcv_hk/ohlcvault`）

- 13 列：`symbol / trade_date / trade_status / open / high / low / close / volume / amount / close_adj / change / change_pct / amplitude`
- 契约 `stk_ohlcv_hk`（merge `stk_ohlcv`，exchange=HKEX）
- `trade_date` 为 object 类型字符串（`'20261130'`），与 baostock/ftshare 跨源一致
- 截面 trade_date 全部正确打上请求日期；单标的由 raw `date` 转换

## 5. 一致性校验

### 5.1 单标的 raw vs clean 数值（按日期对齐）

| 标的 | open | high | low | close | volume | amount |
|---|---|---|---|---|---|---|
| 00005.HK | 0 | 0 | 0 | 0 | 0 | 0 |
| 00700.HK | 0 | 0 | 0 | 0 | 0 | 0 |
| 00981.HK | 0 | 0 | 0 | 0 | 0 | 0 |
| 03690.HK | 0 | 0 | 0 | 0 | 0 | 0 |
| 09988.HK | 0 | 0 | 0 | 0 | 0 | 0 |

全部 maxdiff = 0（float 精确相等）。

### 5.2 截面 raw vs clean

- symbol 集合完全一致（raw-only / clean-only 均为空）
- close / volume 逐 symbol 一致率 100%
- trade_date 唯一值 = 请求日期

### 5.3 SDK 直查交叉验证（00700.HK）

| 日期 | SDK 直查 close | pipeline clean close |
|---|---|---|
| 2026-11-23 | 344.0 | 344.0 |
| 2026-11-24 | 341.6 | 341.6 |
| 2026-11-25 | 337.4 | 337.4 |
| 2026-11-26 | 341.0 | 341.0 |
| 2026-11-27 | 352.0 | 352.0 |

逐行一致，pipeline 无篡改。

### 5.4 symbol 注入（stock_hk_hist）

5 只标的 clean 的 `symbol` 列全部等于 unit 名（`ohlcvault_fill_symbol` 中间件工作正确）。

## 6. 清洗消费者使用核查

日志抓取（`run/logs/fetch-batch.log`，单文件贯穿全链路）：

```
BATCH sources=[ohlcvault] 2026-11-30..2026-12-01: 2 units
RUN ohlcvault/stock_hk_daily@2026-11-30
fetch ohlcvault/stock_hk_daily: rows=2178 empty=False -> ...20261130.parquet
DONE ohlcvault/stock_hk_daily@2026-11-30: done.
EVENT ohlcvault/stock_hk_daily@2026-11-30: emitted fetch to queue
clean-wrapper: RUN clean 20261130
darwin_fetcher.cleaner: clean 20261130: types=stk_ohlcv_hk rows=2178
clean-wrapper: CLEAN-DONE 20261130: done.
clean-consumer: CONSUMER max=1 reached, stopping
clean-consumer: CONSUMER drained: consumed=1 acked=1 failed=0
```

- 每个 fetch 单元 → 投递事件 → 消费者领取 → clean 执行 → ack，链路完整
- 两个批次各 7 个事件全部 ack；最终 drain `consumed=0` 是队列已清空的正常表现
- 队列终态：`pending=0 / leased=0 / done=7 / failed=0`
- done 标记齐全：fetch 7 份 + clean 7 份，均 `status: success, rebuilt: false`（实时消费，非重建）
- clean done 含 source_data_hash，输出 sidecar 含 data_hash，可审计

## 7. 数据质量与设计观察

### 7.1 截面数据合理性（通过）

- OHLC 逻辑率 100%（low ≤ open/close ≤ high 全部成立）
- 无负价格；volume 全部非零；trade_status 全部 True
- 两日价格波动正常（如 00700 11-30=359.2 → 12-01=350.0，-2.6%）

### 7.2 观察：`af`（复权因子）不落 clean

- raw `stock_hk_hist` 有 `af` 列，但 SDK 返回**全 None**（OHLCVault HK 不提供复权因子）
- cleaner 配置有 `af → adj_factor` 映射，但 `stk_ohlcv_hk` 契约 output 无 `adj_factor` 列 → 引擎按契约裁剪时丢弃
- 结论：当前契约设计不输出复权因子；`close_adj` 依赖 `change_pct` 公式（两者均为 None → close_adj=None）。若后续需要复权价，需上游 SDK 提供 af 或切换数据源
- 非缺陷：映射冗余（`af: adj_factor` 指向不存在的契约列），可清理但无行为影响

### 7.3 观察：hist 清洗后按 trade_date 倒序

- 契约 `stk_ohlcv` 声明 `sort: trade_date descending`，是**设计行为**（最新日期在前），非 bug
- 截面数据本身按成交额降序，清洗后保持

### 7.4 与 SDK 覆盖说明一致

- SDK 明确 HK 仅含当前在售标的（新浪源不提供已退市/停牌摘牌港股，ipo/out 恒 null）
- 截面 2,178 只覆盖合理；指数仅含日历基准 hk.HSI（不在截面中）

## 8. 结论

1. **两类接口均正确**：截面（全市场一日）与单标的（区间历史）抓取、清洗、落盘全链路通过
2. **清洗消费者正确使用**：fetch-done 队列默认启用，7 个事件实时消费 ack，无残留、无失败
3. **数据质量达标**：数值一致性 maxdiff=0，SDK 直查交叉验证逐行一致，OHLC 逻辑率 100%
4. **两处设计观察**（非缺陷）：`af` 复权因子不落 clean（上游不提供 + 契约不输出）；hist 倒序为契约指定的设计行为
5. 隔离目录 `/tmp/dfx_ohlcvault` 可随时删除；如需并入工作区 `data/` 可 `--root "$PWD"` 重跑
