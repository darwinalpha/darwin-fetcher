# Tushare 抓取与清洗链路评估报告

日期：2026-12-04
范围：`stock_daily`（截面 3 日）、`stock_hist`（loop 2 symbol）、
`stock_index_hist`（loop 2 指数，D27 改名后）、`stock_index_single`（手工单跑，D27 新增）
重点：clean consumer 自动消费、log message、数据合理性

## 1. 执行摘要

| 项 | 结论 |
|---|---|
| 抓取 | 8 单元全部 done（3 daily + 2 hist + 2 index_hist + 1 index_single），无 fail/empty |
| clean consumer | batch 内自动消费正常：事件→clean→ack，队列 7 事件全部 done、无 pending/leased/failed 残留 |
| log message | 三层日志分级清晰；**发现 1 处误报 ERROR**：wrapper 单跑 `single` 类型时打出"--date 与 --symbol 互斥"，但抓取实际成功 |
| 数据合理性 | 行数与源一致（5573/5575/5576、3、3、1）；OHLC 无违规、无重复 symbol；`stock_index_single` 与 `stock_index_hist` 同日 6 字段逐一相等 |
| D27 改名 | `stock_index_hist` + `stock_index_single` 均实测可用，clean 映射正确 |

## 2. 类型改名（D27，本次一并完成）

tushare 原 `stock_index_daily` 名不副实：merge `defaults.hist`、kwargs 为
`ts_code={symbol} + start_date/end_date`、loop_index_code —— 语义是历史区间。
按用户建议改为：

- `stock_index_hist`：原类型改名，保持 hist 语义（3 日区间 × 2 指数实测通过）；
- `stock_index_single`：新增，merge `defaults.single`、kwargs `ts_code={symbol} +
  start_date/end_date={date_c}`（tushare YYYYMMDD）、loop_index_code。
  指数代码量级十几条，per-index single 可行。

与 baostock 的 `stock_index_hist`/`stock_index_single` 两类型布局对齐。
两者均登记 MANUAL_ONLY_TYPES（single+loop 需 --date，batch 展开无法提供）。

## 3. 抓取执行

隔离 root `.tmp_ts_eval`，分项执行：

| 类型 | 方式 | 范围 | 结果 | 耗时 |
|---|---|---|---|---|
| stock_daily | fetch_batch（自动 clean） | 12-01~12-03 | 3/3 done | ~2min |
| stock_hist | fetch_batch（自动 clean） | 12-01~12-03 × 600000.SH/000001.SZ | 2/2 done | ~45s |
| stock_index_hist | fetch_batch（自动 clean） | 12-01~12-03 × 000001.SH/000300.SH | 2/2 done | ~60s |
| stock_index_single | fetch_wrapper 单跑 | 12-02 × 000300.SH | 1/1 done | ~30s |

## 4. clean consumer 评估

**结论：链路完整、幂等、无残留。**

- batch 运行日志显示每个 done 单元后立即 `EVENT ... emitted fetch to queue`，
  随后 `clean-wrapper: RUN clean` → `darwin_fetcher.cleaner: clean ... rows=N`
  → `clean-wrapper: CLEAN-DONE ...: done.` → `clean-consumer: CONSUMER drained:
  consumed=1 acked=1 failed=0`。
- 批次末尾再 sweep 一次 `consumed=0`（队列已空）——不是"没消费"，而是
  inline 消费已跟进完成。
- 最终队列四态：pending=0 / leased=0 / done=7 / failed=0；
  fetch done=8、clean 产物=8（7 自动 + 1 手工）。
- `stock_index_single` 单跑未设 `DFX_EVENT_QUEUE_DIR`，按设计不投递事件，
  其 clean 由手工 `--fetch-done` 完成（1 行 stk_index_ohlcv）。

## 5. log message 评估

**结论：分级与格式清晰，但发现 1 处误报 ERROR。**

正常样例（fetch-batch.log）：

```
2026-12-04 16:43:19 [INFO] darwin_fetcher.fetcher: fetch tushare/stock_index_hist: rows=3 empty=False -> ...parquet
2026-12-04 16:43:20 [INFO] fetch-wrapper: DONE tushare/stock_index_hist@000300.SH: done.
2026-12-04 16:43:21 [INFO] fetch-wrapper: EVENT tushare/stock_index_hist@000300.SH: emitted fetch to queue
2026-12-04 16:43:28 [INFO] clean-wrapper: RUN clean 000300.SH
2026-12-04 16:43:31 [INFO] clean-wrapper: CLEAN-DONE 000300.SH: done.
2026-12-04 16:43:32 [INFO] clean-consumer: CONSUMER drained: consumed=1 acked=1 failed=0
```

**问题（误报 ERROR）**：`scripts/fetch_wrapper.sh:76` 硬编码
`--date` 与 `--symbol/--start-date/--end-date` 互斥，但 `single` 类型
（`baostock/stock_index_single`、`tushare/stock_index_single`）的 cli_args
恰为 `[date, symbol]`。本次单跑 `stock_index_single --date 2026-12-02
--symbol 000300.SH` 时先打出：

```
2026-12-04 16:43:43 [ERROR] dsh: --date and --symbol/--start-date/--end-date are mutually exclusive
```

但 `dfx::die` 只 `return 1`（脚本未 `set -e`），配合 `&& exit 2` 未生效，
抓取实际成功（rows=1、done.）。该 ERROR 只在 stderr、未落盘到日志。
**影响**：误导排障（看似失败实则成功）；不影响数据。
**已修复（评估当场）**：`scripts/fetch_wrapper.sh:76` 校验改为只禁止
`--date` 与 `--start-date/--end-date` 同给；`--date + --symbol` 放行
（single 类型合法形态），usage 同步补该形态。新增 2 个集成测试锁定：
`test_date_plus_symbol_is_legal_for_single_type`（无 ERROR、done）、
`test_date_plus_start_date_is_rejected`（区间组合仍拒绝）。

次要观察：`[safe-delete][SAFE_DELETE_INVALID_PATH] embedded drive prefix is
not allowed` 在 batch 结束时出现 2 次——env 的 `DARWIN_FETCHER_BIN` 带盘符
触发临时文件清理守卫，不影响结果（已知环境坑）。

## 6. 数据合理性

### 6.1 raw 与 clean 行数对齐

| 文件 | raw 行 | clean 行 | clean 类型 |
|---|---|---|---|
| stock_daily 12-01 / 12-02 / 12-03 | 5573 / 5575 / 5576 | 同 | stk_ohlcv（13 列） |
| stock_hist 600000.SH / 000001.SZ | 3 / 3 | 同 | stk_ohlcv（13 列） |
| stock_index_hist 000001.SH / 000300.SH | 3 / 3 | 同 | stk_index_ohlcv（12 列） |
| stock_index_single 000300.SH 12-02 | 1 | 1 | stk_index_ohlcv（12 列） |

### 6.2 值域与一致性

- stk_ohlcv 12-02：trade_date 唯一值 = 20261202，symbol 无重复；
  close 范围 0.79~1481.78、无空值；OHLC 违规（high<low / high<close /
  low>close）= 0。
  样例：000001.SZ open=12.11 high=12.16 low=12.04 close=12.11
  change_pct=-0.4112%、amplitude=0.986842%。
- stk_index_ohlcv 000300.SH：3 个交易日 close 依次 4082.27→4076.09→
  4059.93，close_prev 与前一日 close 逐一衔接（4082.27/4076.09），
  change=close-close_prev 一致。
- **single vs hist 交叉验证**：000300.SH 12-02 的 ts_code/trade_date/open/
  high/low/close/vol/amount 共 8 字段逐一相等（4076.0921 / 4080.881 /
  4093.5503 / 4053.87 / 183203426.0 / 482426181.9042）——新增的 single
  类型与既有 hist 语义一致。

## 7. 结论与建议

1. D27 类型改名与新增实测成立，可保留；文档 HANDOFF 11.8 已记录。
2. clean consumer 事件链路在真实多类型、多日期批次下稳定，幂等与收尾 sweep
   符合设计。
3. 数据层面未发现异常；single/hist 一致性验证了新类型语义正确。
4. wrapper 对 single 类型的 `--date+--symbol` 误报 ERROR 已当场修复并加测试
   （第 5 节）；修复后 single 单跑日志干净。
5. **注意**：tushare 偶发 API 抖动返回空结果（历史 HANDOFF 10.8 发现 6），
   本次未复现；`empty.` 终态语义仍建议后续支持当日重试。
