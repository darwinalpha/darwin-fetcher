# baostock 数据源抓取与清洗分析报告

- 生成时间：2026-12-03
- 范围：**仅 baostock 源**
- 链路：`fetch_batch.sh` → `fetch_wrapper.sh` → `darwin-fetch`（python）；随后 `clean_batch.sh` → `clean_wrapper.sh` → `darwin-clean`
- 数据根：`darwin-fetcher/data/`

---

## 1. 执行摘要

| 步骤 | 命令要点 | 结果 |
| --- | --- | --- |
| fetch stock_hist | `--source baostock --types stock_hist --symbols <10> --start 2026-11-23 --end 2026-11-28` | 10/10 `done.`（首轮 10 失败，修配置后全绿） |
| fetch stock_daily | `--source baostock --types stock_daily --start 2026-11-25 --end 2026-11-26` | 2/2 `done.` |
| clean | `clean_batch.sh --source baostock`（12 fetch 单元） | 12/12 `done.`，产出 4 类契约表共 **41,992** 行 |

清洗产出（每类 12 文件 = hist 10 + daily 2）：

| clean_type | 行数合计 | 列数 | 说明 |
| --- | --- | --- | --- |
| `stk_ohlcv` | 10,498 | 13 | OHLCV + 派生列 |
| `stk_valuation` | 10,498 | 14 | 估值 |
| `stk_turnover` | 10,498 | 5 | 换手 |
| `stk_st` | 10,498 | 3 | ST 标记 |

---

## 2. 关键发现：配置缺陷（已修复）

**现象**：首轮 stock_hist 10/10 失败，wrapper 返回 `fail.`（exit 1），CLI 无 stderr 输出；根因只写在 manifest 的 `error` 字段。

**根因**：`adapters/baostock.json` 的 `stock_hist` kwargs **缺失 `fields` 参数**，而 baostock `query_history_k_data_plus()` 签名要求该参数：

```
AdapterDataError: Baostock 数据异常: query_history_k_data_plus() missing 1 required positional argument: 'fields'
```

**修复**：为 `stock_hist` 补 `fields`（对齐 old-fetch）。同源同方法的 `stock_index_hist` / `stock_index_single` / `stock_hist_5m` 一并补齐，使 baostock 源整体可用。

**附带诊断短板（已修复）**：CLI 失败时 stdout/stderr 全空，错误只落 manifest。已在 `fetcher.py:run_fetch()` 补 stderr 回显（`FAIL/SKIP/CONFIG fetch:` 标签，与 clean 侧对称；exit 6 保持 manifest-only），后续失败无需再读 manifest 即可定位。

> **配置变更（用户确认）**：工作区的 `adapters/baostock.json` / `cleaners/baostock.json` 相对 HEAD 有用户的有意改动——删除 `stock_code_meta`（darwin-symbols 接管代码表）、删除 `stock_single_5m`、启用 `stock_hist_5m`，并为 5 分钟数据新增契约 `clean.d/stk_5m.json`（与通用契约 `stk_xm.json` 并存，后者仍供 tickflow 1m 使用）。`tests/unit/test_config.py` 已同步至新状态（20 项全绿）。**与本次抓取无关**。

---

## 3. 原始层（data/raw/baostock）

### 3.1 stock_hist（10 symbol × 5 日）

- 结构：`(5, 18)`，列：`date, code, open, high, low, close, preclose, volume, amount, turn, pctChg, peTTM, pbMRQ, psTTM, pcfNcfTTM, isST, tradestatus, adjustflag`
- `code` 为 baostock 格式 `sh.600519` / `sz.000001`；`date` 为 `YYYY-MM-DD` 字符串
- 区间 11-23~11-28 实为 **5 个交易日**（11-23/24/25/26/27；11-28 非交易日）
- 数值列已被适配器转 float64；`volume` 在 hist 中为 int64，在 daily 中为 float64（存在 NaN）

### 3.2 stock_daily（截面，11-25 / 11-26）

- 结构：各 `(5224, 18)`，同一列集合
- 每日 5224 只标的；11-25 有 8 行 `volume/amount/pctChg/turn` 缺失（当日停牌，`tradestatus=0`），11-26 有 3 行
- `date` 单值；`code` 唯一 5224

样本（000001.SZ，hist）：

| date | code | open | high | low | close | preclose | volume | turn | pctChg |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 2026-11-23 | sz.000001 | 12.20 | 12.51 | 12.15 | 12.34 | 12.22 | 244403608 | 1.2594 | 0.9820 |
| 2026-11-24 | sz.000001 | 12.28 | 12.34 | 12.16 | 12.30 | 12.34 | 167581236 | 0.8636 | -0.3241 |
| 2026-11-25 | sz.000001 | 12.29 | 12.47 | 12.13 | 12.40 | 12.30 | 166796660 | 0.8595 | 0.8130 |
| 2026-11-26 | sz.000001 | 12.38 | 12.51 | 12.33 | 12.45 | 12.40 | 154393556 | 0.7956 | 0.4032 |
| 2026-11-27 | sz.000001 | 12.45 | 12.47 | 12.13 | 12.23 | 12.45 | 212240760 | 1.0937 | -1.7671 |

---

## 4. 清洗层（data/clean/{clean_type}/baostock/...）

`stock_hist` 与 `stock_daily` 均映射到 4 个 clean_type（见 `cleaners/baostock.json`）：

```
stock_daily → stk_ohlcv, stk_valuation, stk_turnover, stk_st
stock_hist  → merge(stock_daily) 同 4 类
```

### 4.1 stk_ohlcv（13 列）

`symbol, trade_date, trade_status, open, high, low, close, volume, amount, close_adj, change, change_pct, amplitude`

- `symbol` 已标准化：`sh.600519` → `600519.SH`
- `trade_date` 已紧凑化：`2026-11-27` → `20261127`，排序 `trade_date desc, symbol asc`
- 派生列（引擎 formula_compute）：
  - `close_adj = close / (1 + change_pct/100)` —— 语义为**调整后前收盘价**（契约 `stk_base.json` 定义为 `close(t-1)`）
  - `change = close - close_adj`；`change_pct = (close-close_adj)/close_adj*100`
  - `amplitude = (high-low)/close_adj*100`
  - `trade_status = close>0 and volume>0`（bool→int）
- 一致性校验（11-25 截面，raw vs clean 逐行）：
  - `close_adj ≈ preclose`：最大绝对差 **0.00055**（浮点误差量级，13/5224 行 >1e-4，源于 `change_pct` 的百分数精度）
  - `change_pct == pctChg`：最大绝对差 **0.0**（完全一致）
  - `change == close - preclose`：最大绝对差 0.00055
  - `amplitude == (high-low)/preclose*100`：最大绝对差 **0.0**
  - OHLCV/amount 直通列：最大绝对差 **0.0**
  - `trade_status == (close>0 & volume>0)`：5224/5224 全匹配
- 停牌行（8 行，`tradestatus=0`，无成交）：`close_adj/change/change_pct/amplitude/volume/amount` 均为 NaN，`trade_status=0`

样本（600519.SH，hist）：

| symbol | trade_date | trade_status | open | high | low | close | volume | close_adj | change | change_pct | amplitude |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 600519.SH | 20261127 | 1 | 1469.99 | 1481.41 | 1452.99 | 1472.36 | 3980835 | 1469.00 | 3.36 | 0.2287 | 1.9346 |
| 600519.SH | 20261126 | 1 | 1470.00 | 1473.00 | 1456.00 | 1469.00 | 3240848 | 1474.84 | -5.84 | -0.3960 | 1.1527 |
| 600519.SH | 20261125 | 1 | 1458.00 | 1480.00 | 1447.00 | 1474.84 | 4667446 | 1460.00 | 14.84 | 1.0164 | 2.2603 |

### 4.2 stk_valuation（14 列）

`symbol, trade_date, pe, pe_ttm, pb, ps, ps_ttm, dv_ratio, dv_ttm, pcf_ncf_ttm, eps_ttm, bvps, roe_ttm, revenue_ttm`

- **仅 4 列有值**：`pe_ttm, pb, ps_ttm, pcf_ncf_ttm`（映射自 raw 的 peTTM/pbMRQ/psTTM/pcfNcfTTM）
- 其余 8 列（`pe, ps, dv_ratio, dv_ttm, eps_ttm, bvps, roe_ttm, revenue_ttm`）**全为空**——baostock 该接口不提供
- 样本（000001.SZ）：`pe_ttm=5.46`, `pb=0.50`, `ps_ttm=1.77`, `pcf_ncf_ttm=2.09`（11-27）

### 4.3 stk_turnover（5 列）

`symbol, trade_date, turnover_rate, turnover_rate_f, volume_ratio`

- **仅 `turnover_rate` 有值**（映射自 raw `turn`）；`turnover_rate_f`、`volume_ratio` 全空
- 长表：非空 5216/5224（= 剔除 8 只停牌）

### 4.4 stk_st（3 列）

`symbol, trade_date, is_st`（映射自 raw `isST`，0/1）

- 11-25：ST=193，非 ST=5031；11-26：ST=194

---

## 5. 内容分析（stock_hist 10 只样本）

区间 11-23~11-27（5 个交易日），10 只蓝筹/成长标的涨跌：

| symbol | 名称 | 首收盘 | 末收盘 | 区间涨跌% |
| --- | --- | --- | --- | --- |
| 600519.SH | 贵州茅台 | 1439.00 | 1472.36 | **+2.32** |
| 601318.SH | 中国平安 | 53.70 | 55.01 | **+2.44** |
| 000002.SZ | 万科A | 2.83 | 2.84 | +0.35 |
| 000858.SZ | 五粮液 | 72.49 | 72.55 | +0.08 |
| 000001.SZ | 平安银行 | 12.34 | 12.23 | -0.89 |
| 000651.SZ | 格力电器 | 40.65 | 40.26 | -0.96 |
| 600036.SH | 招商银行 | 43.26 | 42.58 | -1.57 |
| 600000.SH | 浦发银行 | 10.75 | 10.55 | -1.86 |
| 002415.SZ | 海康威视 | 35.15 | 34.26 | -2.53 |
| 300750.SZ | 宁德时代 | 227.39 | 215.89 | **-5.06** |

截面市场宽度（5224 只）：

| 日期 | 上涨 | 下跌 | 平盘 | ST 数 | 成交额(亿) |
| --- | --- | --- | --- | --- | --- |
| 2026-11-25 | 567 | 4588 | 61 | 193 | 13,829 |
| 2026-11-26 | 1683 | 3375 | 163 | 194 | 13,172 |

两日均为普跌格局，11-26 较 11-25 明显收敛（下跌家数 4588→3375）。

---

## 6. 数据质量小结

| 检查项 | 结论 |
| --- | --- |
| 字段命名/标准化（symbol、trade_date） | 通过 |
| 直通列（OHLCV/amount）无损 | 通过（差 0.0） |
| 派生列与源 pctChg 一致 | 通过（差 0.0） |
| 一致性规则（high≥low/open/close 等） | 无告警 |
| 停牌行处理 | 正确（trade_status=0，价量为 NaN） |
| 空列 | valuation 8/14、turnover 2/5 为空（源不含，非缺陷） |
| 断点/幂等 | fetch 10+2 done、clean 12 done，可安全重跑 |

---

## 7. 结论与建议

1. **baostock 源可用**：stock_hist（loop）与 stock_daily（截面）均端到端跑通，raw→clean 字段映射、派生公式、一致性校验全部正确。
2. **修复已落地**：`stock_hist` 等 4 个类型补 `fields` 参数；CLI 失败已回显到 stderr（`FAIL/SKIP/CONFIG fetch:`，与 clean 侧对称）；baostock 配置变更已对齐测试与文档。
3. **可选改进**：将"`query_history_k_data_plus` 类型必须提供 `fields`"固化为配置契约测试，防止回归；`stk_valuation` / `stk_turnover` 的空列若下游无需求可在契约中裁剪。

---

## 8. 复测：默认启用 fetch→queue→clean（2026-12-03，新日期）

背景：首轮实测的 clean 是显式跑 `clean_batch.sh` 完成的，并未走设计中的
fetch-done 事件队列。根因：`fetch_batch.sh` 从未设 `DFX_EVENT_QUEUE_DIR`，消费者
也没在跑 → `dfx::event::emit_done` 因开关未设直接 no-op。已按用户拍板把这条链路
**默认启用**（见 HANDOFF 10.13）。

复测用**未使用过的新日期**，且**不调用任何 clean 命令**：

| 批次 | 范围 | 结果 |
| --- | --- | --- |
| `stock_daily` | 2026-12-01 ~ 12-02 | 1 done（12-02，12-01 因单测预置为 processed） |
| `stock_hist` | 2026-12-01 ~ 12-02 × 3 symbol（600000.SH / 000001.SZ / 300750.SZ） | 3/3 done |

- 队列：`data/queue/fetch-done/done/` 新增 4 个事件（1 daily + 3 hist），无 pending 残留；
- 清洗：自动产出 `stk_ohlcv/stk_valuation/stk_turnover/stk_st`，daily 各 5225 行，
  hist 3 symbol × 2 交易日各 6 行，字段/行数与前轮一致；
- 结论：一条 `fetch_batch.sh` 命令即可完成抓取+逐单元清洗；`--no-clean` 可恢复纯抓取。
