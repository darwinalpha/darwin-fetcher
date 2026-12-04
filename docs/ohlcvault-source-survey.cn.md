# OHLCVault 数据源扩展调研报告

日期：2026-12-04
目标：盘点 SDK 能力，找出**现有两条 HK 配置之外值得抓的数据类型**，实测验证可用性与数据质量。
结论先行：值得抓 4 类——**A股/全球指数日线（最高价值）、CN/US 日截面、CN/US 单标的日线、
标的清单**；均**纯配置即可**（adapter 是通用 `getattr` 分发，无需改代码）。另有 2 类
（15分钟线、daily_many）存在实现障碍，不建议接。

## 1. 现状与 GAP

现有配置（`config/adapters/ohlcvault.json`）只接了 2 个类型，均为 HK：
- `stock_hk_daily`（cross_section）
- `stock_hk_hist`（daily）

SDK 0.3.1 提供 30+ 公开 API，覆盖 **cn / hk / us 三市场**（`MARKETS` 常量），
且 adapter 是通用分发（`collect_once` 用 `getattr(ov, method)`，下划线前缀参数转位置参数），
**任何 SDK 方法都能纯配置接入**。

对照全源类型清单（53 个 fetch type）发现的缺口：

| 数据缺口 | 现有供给 | ohlcvault 能力 |
|---|---|---|
| HK/US 指数日线 | **无源**（tushare/baostock 只供 A 股指数；HANDOFF D17 要求"世界各地主要指数"） | `index_daily` hk.HSI / us.SPX |
| A 股指数日线 | tushare + baostock（主备已足） | `index_daily` cn 597 个指数（可作第三源/backup） |
| CN 日截面 | tushare + baostock | `cross_section('cn')` 5218 行（可作 backup） |
| US 日截面 | massive（primary） | `cross_section('us')` 6373 行（可作 backup） |
| CN/US 单标的日线 | tushare/baostock / massive/yfinance | `daily` 三市场（可作 backup） |
| 标的清单/元数据 | darwin-symbols；massive `stock_us_code_meta`（disabled） | `symbols` cn 9067 / hk 2805 / us 13282（含 type/board/ipo/out） |
| 交易日历 | darwin-calendar 独立服务 | `calendar` 三市场（已有独立服务，无需重复） |
| 15分钟线 | tickflow `stock_hist_1m`（HK）；baostock `stock_hist_5m`（CN） | `min15_daily` V1 仅 cn 个股——**SDK bug 不可用**（见 §4） |
| 复权价/因子 | finzdata adjust=all / tickflow forward / baostock adj | `af` 复权因子 + `adjust(qfq/hfq)`——口径与现有不同（见 §4） |

## 2. SDK 能力实测

### 2.1 方法签名与返回结构

| SDK 方法 | 签名要点 | 返回 | 可用性 |
|---|---|---|---|
| `cross_section(market, date, sort_by, limit)` | 全市场一日截面 | list[dict]（symbol/d/open/high/low/close/volume/amount/af） | ✓ 三市场 |
| `daily(code, start, end, market)` | 单标的日线，跨月自动拼 | Bars（index=date，7 列 OHLCV+amount+af） | ✓ 三市场 |
| `index_daily(code, start, end, market)` | 指数日线（独立命名空间） | Bars（同 daily，7 列） | ✓ 三市场 |
| `min15_daily(code, start, end)` | 15 分钟线 | Bars | ✗ `to_pandas()` 解析 12 位 bar 日期报错 |
| `daily_many(codes, start, end)` | 批量多标的时间序列 | dict[code → Bars] | ✗ 与单文件契约冲突（同 tickflow klines.batch 结论） |
| `calendar(market, start, end)` | 交易日历 | list[int] YYYYMMDD | ✓ 但已有 darwin-calendar |
| `symbols(market, type, status, board)` | 标的清单 | list[dict]（s/api/code/exchange/name/type/board/ipo/out/status） | ✓ 三市场 |
| `coverage(market)` / `coverage_note(market)` | 覆盖度声明 | dict / str | ✓（只读，非抓取类型） |
| `adjust(obj, to)` / `apply_adjust` | 复权视图换算（none/qfq/hfq） | Bars / list | ✓（需新契约，见 §4） |
| `snapshot()` | 当前快照 id | str | ✓（数据可复现性用途） |

### 2.2 覆盖度与实测规模

| 市场 | symbols 总数 | 类型分布 | cross_section 行数（2026-12-02） |
|---|---|---|---|
| cn | 9067 | stock 5567 / etf 1751 / bond 1152 / **index 597** | 5218 |
| hk | 2805 | stock 2804 / index 1（仅 HSI） | 2150 |
| us | 13282 | stock 7426 / etf 5855 / index 1（仅 SPX） | 6373 |

**指数覆盖**：cn 597 个（上证/深证/中证系列），hk 仅 hk.HSI，us 仅 us.SPX。
`coverage()` 三市场均 `complete=False`（明确残缺声明：cn 无北交所、hk/us 无退市标的/上市日）。

### 2.3 指数数据质量交叉验证（关键）

`index_daily('sh.000300', 20261201, 20261203)` 与 tushare `index_daily('000300.SH')` 对比：

| 日期 | ohlcvault close | tushare close | 一致 |
|---|---|---|---|
| 2026-12-01 | 4082.2679 | 4082.2679 | ✓ |
| 2026-12-02 | 4076.0921 | 4076.0921 | ✓ |
| 2026-12-03 | 4059.9323 | 4059.9323 | ✓ |

OHLC 四字段全一致；volume 口径不同（ohlcvault 股数 21047734500 vs tushare 手数 210477345，×100），
需在 cleaner 归一化（或契约注明口径）。cn 597 指数抽样 8 个：7 个有数据，1 个
（sz.399946）返回 0 行——符合残缺声明。

hk.HSI / us.SPX 均有 3 日完整数据；us.SPX 的 amount/af 为 None。

### 2.4 `symbols` 数据

三市场 `symbols()` 均可用，字段 `s`（存储式）/ `api`（展示式）/ `code` / `exchange` /
`name` / `type` / `board` / `ipo` / `out` / `status`。
cn 有 ipo 日期，hk/us 的 ipo/out 恒 null（覆盖声明已注明）。
cn 597 指数可直接作为 `index_daily` 的 symbol 来源（loop）。

## 3. 建议接入（纯配置，待确认后落地）

按价值排序：

### 3.1 第一优先：指数日线（填补 HK/US 指数空白）

| 类型名（D18） | method | kwargs | loop | 输出契约 |
|---|---|---|---|---|
| `stock_index_hist`（hk） | `index_daily` | `_code: "{symbol}"`, `start/end` | loop_index_code（HSI） | `stk_index_ohlcv` |
| `stock_index_hist`（us） | `index_daily` | `_code: "{symbol}"`, `start/end` | loop_index_code（SPX） | `stk_index_ohlcv` |
| `stock_index_hist`（cn） | `index_daily` | `_code: "{symbol}"`, `start/end` | loop_index_code（597 指数） | `stk_index_ohlcv` |

- D18 合规：`stock_{region cn省略|hk|us}_index_hist`（stock_index_hist 为 cn 形态）
- 与 baostock/tushare 的同名类型**按 source 区分**（现有配置已支持多源同名类型）
- 需要 single 变体？指数只有十几个（cn 597 偏多但按 loop 可行）——参照 D27 决策，
  若需单日截面可加 `stock_index_single`（`index_daily` start=end={date_c}）
- 契约已存在（`stk_index_ohlcv`），cleaner 映射新增 3 条 `outputs: [stk_index_ohlcv]`

**风险**：cn 597 指数全量 loop 会触发 597 次本地快照读取（非网络，速度快）；
hk/us 仅 1 个指数，`loop_index_code` 需确认 darwin-symbols 是否含 hk.HSI/us.SPX
（若不含，需加 manual-only 或补符号表）。

### 3.2 第二优先：CN/US 日截面 + 日线（备份源）

| 类型名 | method | 说明 |
|---|---|---|
| `stock_daily`（cn） | `cross_section` | `_market: "cn"`, `_date: "{date_c}"` → `stk_ohlcv` |
| `stock_us_daily` | `cross_section` | `_market: "us"` → `stk_ohlcv_us` |
| `stock_hist`（cn） | `daily` | `_code: "{symbol}"` → `stk_ohlcv` |
| `stock_us_hist` | `daily` | `_code: "{symbol}"` → `stk_ohlcv_us` |

- 与现有 HK 两类型完全同构，映射照抄即可
- cn `cross_section` 字段名为 `symbol`（非 HK 的 `api`），cleaner 映射需注意
- us `cross_section` 的 `amount` 全 None（massive 有 vw），clean 后 amount=None——可接受但需注明

### 3.3 第三优先：标的清单（元数据）

- `stock_code_meta`（cn/hk/us）或沿用 `stock_us_code_meta`（现有 massive 有 disabled 同名类型）
- `symbols` 返回 list[dict]，直接落 parquet（无需复杂映射）
- 需要新契约 `stk_code_meta`（字段 s/api/code/exchange/name/type/board/ipo/out/status）
- 价值：D17 标的清单 + `index_daily` 的 symbol 来源（当前 darwin-symbols 为基准但无 type/ipo 细粒度）

## 4. 不建议接入 / 需谨慎的点

1. **`min15_daily`**：SDK 0.3.1 的 `to_pandas()` 无法解析 12 位 bar 日期
   （`ValueError: unconverted data remains ... "0945"`），cn 个股 sh.600000/sz.000001 均复现。
   即使修复，V1 仅 cn 个股，与 baostock `stock_hist_5m` 粒度不同。等 SDK 修好再评估。
2. **`daily_many`**：返回 `dict[code → Bars]`（N 标的一次返回），与 fetch 层"一次 collect =
   一个 parquet"契约冲突，且会破坏断点续传/事件队列/clean 消费者按文件 ack。
   与 tickflow `klines.batch` 结论一致——**不引入**。批量由 shell 层 symbol 循环实现。
3. **`calendar`**：已有 darwin-calendar 独立服务（HANDOFF D3），不重复建。
4. **复权口径**：ohlcvault 的 `af` 是**后复权**因子（raw close × af = hfq close，实测
   sh.600000 af=13.367，hfq close=137.146=10.26×13.367），与 tickflow forward /
   finzdata adjust=all 的**前复权**（最新=1）方向相反，与 ftshare `ex_adj_factor` 同向。
   若要接复权，需明确契约口径（建议后复权因子单列 `adj_factor_hfq`），避免与
   `stk_ohlcv_us_adj`（前复权价）混用。当前 `stock_hk_daily/hist` 的 `af→adj_factor`
   映射因契约无该列而被丢弃（旧报告 §7.2 已记录），非缺陷。
5. **覆盖残缺**：三市场 `complete=False`——cn 无北交所、hk/us 无退市标的且 ipo/out 恒 null。
   作为 backup 源可接受，作为主源需标注限制。

## 5. 用户决策与落地记录（2026-12-04）

用户确认："同意 1. cn 指数 daily 是截面还是要 loop，如果是截面则要，如果要 loop 则不要。
2. us daily 截面要的。"

**cn 指数 daily：不接**。实测 `cross_section('cn', 20261202)` 5218 行**不含任何指数**
（000001.SH/000300.SH/399001.SZ 命中 0），`index_daily` 必须逐 code 调用（loop）。
按用户规则（loop 则不要），放弃 cn 指数 daily。
另：hk/us 指数各只有 1 个基准（HSI/SPX），darwin-symbols 的 `index` 类型只含 A 股，
`loop_index_code` 不覆盖 hk/us，若要接需 manual-only 或补符号表——本轮未落地。

**us daily 截面：已落地**。
- `adapters/ohlcvault.json` 新增 `stock_us_daily`（`cross_section`，`_market: us`，
  `_date: {date_c}`，merge daily default）
- `cleaners/ohlcvault.json` 新增映射 → `stk_ohlcv_us`（`d→trade_date`，
  date_to_compact；symbol 保持 `A.US` 口径，与 HANDOFF §84 主键规范一致）
- 端到端实测（.tmp_ov_us，2026-12-02）：raw 6373 行 9 列 → clean 6373 行 13 列，
  队列 1 done/0 failed；A=183.92、AAPL=350.95 与 massive 同日**完全一致**；
  OHLC 违规=0、重复 symbol=0、null close=0；amount 全 None（源端无，契约列保留）
- unit+contract 94 绿

**仍未落地**（用户未要求）：3.2 中的 cn 截面/cn-us 日线、3.3 标的清单契约、
hk/us 指数（需先解决 loop 符号来源）。
