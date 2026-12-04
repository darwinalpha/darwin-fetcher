# tickflow HK 复权因子方案（调研 + 设计，select 阶段版）

日期：2026-12-04
状态：fetch/clean 层已实施并端到端实测通过（00700.HK）；select 派生契约待 select 引擎落地

## 0. 变更记录

| 版本 | 说明 |
|---|---|
| v1 | 早期方案：clean middleware 读兄弟 raw 反推（违反单文件边界，废弃） |
| **v2（本版）** | 按架构原则重写：fetch 单文件、clean 单文件、**select 阶段跨文件反推** |

## 1. 目标

用 tickflow 的 `stock_hk_hist` 下载 **adjust 过** 的数据，推算港股 `adjust_factor`，
产出可落 `stk_adj_hk` 契约的复权因子数据。

## 2. 调研结论（实测）

### 2.1 tickflow SDK 能力（`resources/klines.py`）

| 接口 | 签名 | 状态 |
|---|---|---|
| `klines.get` | `(symbol, period, start_time, end_time, count, adjust, as_dataframe)` | ✅ 可用 |
| `klines.batch` | `(symbols, period, ..., adjust, as_dataframe, max_workers, batch_size)` | ✅ 可用（批量） |
| `klines.ex_factors` | `(symbols, start_time, end_time, as_dataframe, batch_size, ...)` | ❌ 当前 token 无权限（`PermissionError 无除权因子查询权限`） |

- `adjust` 取值：`forward`（前复权，默认）/ `backward`（后复权）/ `forward_additive` / `backward_additive` / `none`
- 限流：**10/min**（很紧，实测连续请求会 `RateLimitError 请求频率超限 (10/min)`）
- 客户端参数名：`TickFlow(api_key=...)`（**不是** `token`）；token 从环境变量 `TICKFLOW_TOKEN` 读

### 2.2 adjust 参数实测（00700.HK，3 年窗口 2023-06-01 ~ 2026-06-01）

`adjust=forward` vs `adjust=none` 收盘价 ratio 在**除权日跳变**：

| 除权日 | fwd_close | raw_close | ratio |
|---|---|---|---|
| 2024-05-17 | 387.07 | 395.0 | 0.9799 |
| 2025-05-16 | 502.15 | 508.0 | 0.9885 |
| 2026-05-15 | 456.40 | 456.4 | 1.0000 |

→ 这 3 日正是腾讯的年度分红除权日（每年 5 月），**数据合理**。

### 2.3 select 语义反推实测（模拟 old-fetch derive）

用 `factor = close_fwd / close_raw` 反推，`event_factor = factor / factor.shift(1)`：

```
=== factor 描述（735 行）===
min 0.971537 / max 1.000000
factor 唯一值(未round)=10   round4唯一值=4   round6唯一值=4

=== 事件日（event_factor != 1）===
00700.HK  20230601  (首日基线, event_factor=NaN)
00700.HK  20240517  factor=0.979929  event_factor=1.008638
00700.HK  20250516  factor=0.988483  event_factor=1.008729
00700.HK  20260515  factor=1.000000  event_factor=1.011651

=== 重构校验 raw×factor==fwd ===
max_err=0.0000000000  all_zero=True
```

**结论**：
- 3 个事件日 = 腾讯年度分红除权日，**完全吻合**
- factor 在除权区间内恒定（round4 后干净收敛为 4 个值；未 round 的 10 个唯一值是浮点噪声，round(4~6) 即消除）
- `raw × factor = fwd` 重构误差 **0.000000**，反推完全成立
- 首日 `event_factor=NaN`（无前日基线），select 输出时置 1 或由下游处理

### 2.4 ex_factors 权限

HK 与 A 股（600519.SH / 000001.SZ）均返回 `PermissionError 无除权因子查询权限`。
→ 当前 token 走 `klines.get` 双拉反推；`ex_factors` 作为权限开通后的优化路径保留。

## 3. 架构约束（关键，v2 依据）

pipeline 三层边界（设计原则，不可改）：

1. **fetch** = 单次 collect → 单 parquet（单文件落盘）
2. **clean** = 单 raw 文件 → 引擎（`CleanRequest` 只接受单个 `data_path`，引擎看不到兄弟文件）
3. **select** = 跨文件计算（跨源合并、派生、跨文件公式求值）

**推论**：反推因子是跨文件计算（forward raw × none raw），**必须放 select 阶段**。
clean 层不碰兄弟文件；fetch 层只负责把两路数据（forward / none）分别落盘。

参考实现：`old-fetch/src/darwin_fetch/selectors/`（`derive.py` + `select.d/stk_close.json`）。
darwin-fetcher 当前未实现 select 阶段（规划中），v2 方案按 old-fetch 的 derive 范式设计，
待 select 落地后配置即可。

## 4. 方案设计（v2：select 阶段反推）

### 4.1 数据层（`adapters/tickflow.json`）

新增类型 `stock_hk_adj_hist`（与 `stock_hk_hist` 同结构，仅 `adjust` 不同）：

```json
"stock_hk_adj_hist": {
  "merge": "${this.fetch.defaults.hist}",
  "help": "One HK instrument's forward-adjusted daily history, for adj_factor derivation",
  "method": "klines.get",
  "kwargs": {
    "symbol": "{symbol}",
    "period": "1d",
    "start_time": "{start_date_ms}",
    "end_time": "{end_date_ms}",
    "count": 10000,
    "as_dataframe": true,
    "adjust": "forward"
  }
}
```

数据流：`stock_hk_hist`（adjust=none）与 `stock_hk_adj_hist`（adjust=forward）
各自作为**独立 fetch 类型**落盘，互不依赖。

### 4.2 清洗层（`cleaners/tickflow.json`）

两个独立映射，各自只处理自己的单文件，**无跨文件逻辑**：

| fetch 类型 | clean 类型 | 说明 |
|---|---|---|
| `stock_hk_hist` | `stk_ohlcv_hk`（已有） | none 原始 OHLCV |
| `stock_hk_adj_hist` | `stk_ohlcv_hk_adj`（新建） | forward 复权 OHLCV |

### 4.3 契约层（`clean.d/`）

**新建 `stk_ohlcv_hk_adj.json`**（复用 `stk_ohlcv` 结构，仅 exchange 不同）：

```json
{
  "help": "OHLCV HK 复权清洗契约",
  "stk_ohlcv_hk_adj": {
    "merge": "${this.stk_ohlcv}",
    "help": "OHLCV HK 复权契约（tickflow adjust=forward；供 select 反推 adj_factor）",
    "exchange": "HKEX"
  },
  "mount": "cleaner.clean_type",
  "import": ["./stk_ohlcv.json"]
}
```

**新建 `stk_adj_hk.json`（select 派生契约，参考 `old-fetch select.d/stk_close.json` 范式）**：

```json
{
  "help": "港股复权因子派生契约（select 阶段跨文件反推）",
  "stk_adj_hk": {
    "depends_on": [
      { "clean_type": "stk_ohlcv_hk", "lag": 0, "source": true },
      { "clean_type": "stk_ohlcv_hk_adj", "lag": 0 }
    ],
    "output": ["symbol", "trade_date", "adj_factor", "event_factor"],
    "sort": { "trade_date": "descending", "symbol": "ascending" },
    "fields": {
      "adj_factor": {
        "formula": "stk_ohlcv_hk_adj.close / stk_ohlcv_hk.close",
        "help": "前复权缩放因子（最新=1，历史<1）"
      },
      "event_factor": {
        "formula": "adj_factor / stk_adj_hk(t-1).adj_factor",
        "help": "除权事件因子（除权日≠1，其余=1）"
      }
    }
  }
}
```

注意：
- `event_factor` 用 `stk_adj_hk(t-1).adj_factor`（lag1 依赖同契约自身），或等价地
  `stk_ohlcv_hk_adj.close / stk_ohlcv_hk.close` 的环比（两者结果一致，见 2.3 验证）
- 首日 `event_factor` 为 NaN → 契约内 `fillna(1)` 或下游处理（old-fetch 用首行策略，`keep_with_flag`/`drop`）
- `stk_adj`（A 股）语义是**累计后复权因子**；`stk_adj_hk` 保留 tickflow **前复权缩放因子**（最新=1）。
  两者同表不同列，不混用，契约 help 注明语义差异

### 4.4 数据流（v2）

```
fetch_batch.sh --source tickflow --types stock_hk_hist,stock_hk_adj_hist
  → stock_hk_hist@SYMBOL    (adjust=none)   raw/.../SYMBOL.parquet
  → stock_hk_adj_hist@SYMBOL (adjust=forward) raw/.../SYMBOL.parquet
  → clean: stock_hk_hist → stk_ohlcv_hk        (单文件，已有)
  → clean: stock_hk_adj_hist → stk_ohlcv_hk_adj (单文件，新建)
  → select: stk_adj_hk = derive(stk_ohlcv_hk × stk_ohlcv_hk_adj)  ← 跨文件反推
```

fetch/clean 各自单文件、互不感知；只有 select 层做合并反推——符合三层边界。

## 5. 语义说明（关键）

| 字段 | 反推公式 | 语义 |
|---|---|---|
| `adj_factor` | `fwd_close(t) / raw_close(t)` | 前复权缩放因子：当日价相对最新价的比率（最新=1，历史<1） |
| `event_factor` | `factor(t) / factor(t-1)` | 除权事件因子：除权日 ≠1（<1 表示分红除权），其余 =1 |

与现有源对齐：
- ftshare `ex_adj_factor → adj_factor`（除权后累计因子）语义接近，但方向相反（ftshare 是后复权最新最大，tickflow 前复权最新=1）
- baostock `backAdjustFactor`（后复权累计）同样相反
- **建议**：`stk_adj_hk` 保留 tickflow 原生前复权语义（最新=1），在契约 help 里注明，避免强行转换引入误差；下游如需后复权可自行 `1/factor`

## 6. 风险与权衡

| 项 | 说明 |
|---|---|
| 限流 10/min | 双拉使请求数翻倍。批量时用 `klines.batch`（`max_workers=5`）缓解；单标的逐次 `get` 需串行等待 |
| `ex_factors` 权限 | 权限开通后可改为直拉（省一半请求、无反推误差），本方案预留该路径 |
| select 阶段未实现 | darwin-fetcher 尚无 select 引擎；本方案按 old-fetch derive 范式设计契约，待 select 落地后配置即可运行。在此之前可用一次性脚本验证（已做，见 2.3） |
| 首日因子基线 | 窗口起始日 `event_factor=NaN`（无前日因子）；select 输出时 `fillna(1)` 或按首行策略处理 |
| float 噪声 | factor 未 round 时同区间内有第 6~7 位浮点抖动（唯一值=10）；round(4~6) 后收敛为 4 个真实值（0.9715/0.9799/0.9885/1.0000），输出前应 round |
| amount=0 | tickflow HK 的 `amount` 全 0（实测），不影响 OHLCV/volume/因子反推 |

## 7. 实施清单

1. ✅ `adapters/tickflow.json`：新增 `stock_hk_adj_hist`（adjust=forward）——已实施
2. ✅ `cleaners/tickflow.json`：新增 `stock_hk_adj_hist → stk_ohlcv_hk_adj` 映射——已实施
3. ✅ `clean.d/stk_ohlcv_hk_adj.json`：新建清洗契约（exchange=HKEX，merge stk_ohlcv）——已实施
4. ⬜ `select.d/stk_adj_hk.json`：新建派生契约（depends_on 双依赖，formula 反推）——待 select 引擎落地后启用
5. ⬜ 测试（select 引擎落地后）：单标的（00700.HK）实测反推 → 校验事件日 = 分红除权日、`raw×factor=fwd` 误差 0
6. ⬜ 文档：HANDOFF / README 同步

### 7.1 实施记录（2026-12-04）

- 1~3 落地后 unit+contract 92 全绿；消费者集成测试 15 绿；clean_scripts 17 绿；scripts 52/53（1 个 worker 并发 flaky，单跑通过，与本改动无关）。
- **端到端实测**（00700.HK，2026-11-23~27，隔离根）：fetch 429 限流重试后 200 OK → rows=5 → done. → EVENT 发出 → 消费者 consumed=1 acked=1 → `data/clean/stk_ohlcv_hk_adj/tickflow/.../00700.HK.parquet` 13 列与 stk_ohlcv_hk 完全一致。raw 层同窗口 forward vs none ratio=1.0（窗口内无除权日，符合预期）。
- 实测环境注意：`DARWIN_FETCHER_BIN` 需指向 `<venv>/Scripts/darwin-fetch`（或直接 `python -m darwin_fetcher.share.fetch`）；consumer 需 `DARWIN_FETCHER_PYTHON` 指向 venv python，且 PYTHONPATH 必须绝对路径（clean_wrapper 内部换 cwd）。**历史坑（已修，见 HANDOFF §11.17）**：当时 venv 里的 console script 还是旧版 0.1.0 入口，引用已不存在的 `darwin_fetcher.cli`，必须绕开它；重装后 `darwin-fetch` / `darwin-clean` 均可用。

## 8. 验证脚本（临时，供复现）

`/tmp/dfx_select_verify.py`（Windows 下为 `$TEMP/dfx_select_verify.py`）：
模拟 select derive 语义，双拉 forward/none 反推 factor/event_factor，
输出事件日、round 收敛、重构误差。运行方式：

```bash
cd darwin-fetcher
set -a && source .env && set +a
.venv/Scripts/python.exe $TEMP/dfx_select_verify.py
```
