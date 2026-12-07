# 适配器调研（2026-12）：初始化成本 & 多标的合一能力

> 目的：为"方案 A（`--fetch-batch`）之后还要不要做合批/daemon"提供证据。
> 结论先行：**能合批的只有少数源，且最大的杠杆不是合批，而是"回补走截面类型"**。

## 0. 方法与限制

- 环境里**没有任何 API key**（`TUSHARE_TOKEN` / `TICKFLOW_TOKEN` / `FTSHARE_API_KEYS` /
  `MASSIVE_API_KEY` / `FINZDATA_API_KEY` / `THS_TOKEN` / `ZZSHARE_TOKEN` 全未设置），
  所以这 7 个源**无法实测**（`run_fetch` 直接 `CONFIG: requires an API key`，0 ms）。
- 能实测的只有：**baostock / ohlcvault / yfinance**（免密钥）。
- 初始化成本用两种口径互相印证：
  1. `adapter.ensure_ready(credentials)` 直接计时（隔离登录本身）；
  2. `--dry-run` 整进程计时（= python 启动 + pandas 导入 + config + ensure_ready）。
     注意 `--dry-run` **仍然会调用 ensure_ready**（`darwin_collector/executor.py:32`），
     只是把 `collect_once` 短路成空 DataFrame，所以它包含真实登录。
- 多标的合一能力以**代码证据**为准（`file:line`），未实测的标注"待验证"。

## 1. 初始化 / 登录成本

| source | ensure_ready（实测） | --dry-run 整进程 | 差额归因 | 备注 |
| --- | --- | --- | --- | --- |
| baostock | **2047 ms** | 4500–4850 ms | 登录（TCP 握手 + 服务端鉴权） | 免费源，登录是真实网络往返 |
| ohlcvault | **1187 ms** | 3380–3780 ms | 本地库初始化（打开 vault/db） | 无网络 |
| yfinance | **1032 ms** | 2600–3700 ms | 导入 SDK + 建 session | 无登录 |
| zzshare | **0 ms** | 待验证（无 key） | 客户端构造 | token 源 |
| tushare / tickflow / ftshare / massive / finzdata / fuyao | 无法测（无 key） | — | 代码看是 `pro_api(token)` 之类的本地构造 | 默认 **≈0**，需 key 复核 |

固定开销（与源无关，每个进程都要付）：

| 项 | 实测 |
| --- | --- |
| `import pandas`（经 darwin_collector） | **~2000 ms** |
| python 启动 + config 加载 | **~300 ms** |
| 合计基线 | **~2.3 s / 进程** |

两个可选总数（实测，稳定值）：
- baostock `stock_daily`：**4.5–4.8 s** ≈ 2.3（基线）+ 2.0（登录）+ 0.2
- ohlcvault `stock_hk_daily`：**3.4–3.8 s** ≈ 2.3 + 1.2

> 早前一次 8.9 s 的读数是冷缓存异常值，已用 3 次重测取代。

## 2. 多标的合一能力（能否一次请求拿多个 symbol）

| source | 结论 | 证据 | 说明 |
| --- | --- | --- | --- |
| **yfinance** | ✅ **可以** | `adapters/yfinance.py:177-191`（`tickers` → `sdk.download(tickers)`）；配置 `yfinance.json:21` 已写 `"tickers": "{symbol}"` | 传 `AAPL,MSFT,...` 即可；但返回的是 **MultiIndex 列**，要按 ticker 拆成 N 份 parquet（见 §4） |
| **finzdata** | ⚠️ **部分可以** | `adapters/finzdata.py:185-196`（`download(tickers)`） | 只有 `download` 路径接受 tickers；配置里 `prices/profile/fundamentals/valuation` 用单 `symbol`/`ticker`（`finzdata.json`），需查 SDK 是否也接受列表 |
| **ohlcvault** | ✅ 本地天然可行 | `method: cross_section`（全市场一次） | 本地库，一条查询可带多 code；**没有 HTTP 配额**，合批只省进程开销（已被 `--fetch-batch` 覆盖） |
| **massive** | ◐ 只有截面 | `method: grouped`（grouped daily = 某日全市场）；`aggs` 单标的 | 截面已是一请求全市场；hist 类不能合批 |
| **tushare** | ◐ 只有截面 | `daily(trade_date=…)` 全市场；`daily(ts_code=…)` 单标的 | 积分制按"调用次数"计费，能合的只有 `trade_date` 形态 |
| **baostock** | ◐ 只有截面 | `query_all_stock(day)` 全市场；`query_history_k_data_plus(code)` 单标的 | 实测 `stock_daily` 一次返回 **5224 行**（全市场），但单标的历史接口无法合批 |
| **ftshare / zzshare / tickflow / fuyao** | ❓ 待验证 | 配置里全是单 `symbol` 参数 | 东财/THS 类接口通常单标的；需查文档确认是否有批量端点 |

## 3. 限流配置（`adapter.fetch.rate_limit` 解析结果）

| source | interval | 含义 |
| --- | --- | --- |
| baostock | **6.0 s** | 每次请求之间的硬间隔——这也是为什么"每单元 9.7 s"里一大半是节流 |
| massive | **12.0 s** | 最严 |
| yfinance | 2.0 s | 非官方限流，偏保守 |
| tushare / zzshare | 0.5 s | 真实配额在服务端（积分/分钟） |
| ftshare / fuyao | 0.3 s | |
| tickflow | 0.2 s | |
| ohlcvault / finzdata | 0.0 s | 本地 / 无限流 |

注意：`--fetch-batch` **不会**改变这个间隔（它仍在一次进程内逐请求 sleep），
所以"合批收益"只体现在**减少请求次数**，而不是取消节流。

## 4. 结论

### 4.1 合批的可行性排序

1. **yfinance**（唯一"免费源 + 明确多 ticker 接口 + 2 s 限流"的组合）。但需要：
   `collect_many(request, symbols) -> dict[symbol, DataFrame]` + writer 支持一次调用写
   N 份 parquet + N 份 manifest。**这是契约变化，不建议在骨架阶段做。**
2. **finzdata**（若 `prices` 也支持列表，则与 yfinance 同理）。
3. **ohlcvault**（本地，无收益，跳过）。

### 4.2 比合批更大的杠杆：回补走截面，而不是 hist

对**每天全市场**这类需求，截面接口本来就是"一次请求 = 全市场"：

- baostock `stock_daily`：1 请求/天，实测 5224 行；
- tushare `daily(trade_date=…)`、massive `grouped`、ohlcvault `cross_section` 同理。

所以 6 年 A 股回补，三条路线的请求数差三个数量级：

| 路线 | 请求数 | 6 s 节流下的墙钟 |
| --- | --- | --- |
| hist 类型走批处理（当前 `--start/--end` 会按交易日拆成单元） | 17k 标的 × 1460 日 ≈ **2480 万** | 数年 |
| hist 类型单次跑整段（`fetch_wrapper.sh --start-date --end-date --symbol`，一标的整段一个请求） | 约 **17k** | ~28 小时 |
| 截面类型（`stock_daily`，1 请求/天 = 全市场 5224 行） | **1460** | **~2.4 小时** |

结论：
1. `stock_hist` 这类 per-symbol 历史应当只用于"补几只票"；全市场历史回补请用截面类型。
2. **更重要的是**：批处理把 hist 的整段拆成按日单元（§11.24 决策 3 的实现），
   对 hist 回补是 1000 倍的放大。如果确实要跑 hist 回补，应当让 hist 行以
   "一标的整段"为一个单元，而不是按日展开——这是比合批更该先修的东西（我把它列为
   待确认项，取决于你们实际是否用批处理跑 hist 回补）。

### 4.3 下一步（按证据推荐）

1. **不要**先做通用合批：能合批的源只有 2–3 个，且需要动 collector/writer 契约。
2. 若要提升增量吞吐，先确认**实际跑法**是"截面回补"还是"hist 回补"——
   如果是后者，改跑法比改代码收益大得多。
3. 真要合批，从 yfinance 单点做起（`stock_us_daily/hist`），
   用 `--fetch-batch` 已有的进程内循环做容器，adapter 增加 `collect_many`。

## 5. 需要凭据才能补完的部分

| 项 | 需要的 env | 补完后要回答的问题 |
| --- | --- | --- |
| tushare 登录/调用成本 | `TUSHARE_TOKEN` | `pro_api()` 是否纯本地构造（预期是） |
| ftshare / zzshare / tickflow / fuyao | 各自 token | 是否有批量端点；单次请求平均耗时 |
| massive | `MASSIVE_API_KEY` | `aggs` 是否支持多 ticker |
| finzdata | `FINZDATA_API_KEY` | `prices/profile` 是否接受列表 |

补完之后把上表 §1 的"无法测"两栏填实即可，不需要改代码。
