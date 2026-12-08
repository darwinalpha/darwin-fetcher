# 适配器调研（2026-12）：初始化成本 & 多标的合一能力

> 目的：为"方案 A（`--fetch-batch`）之后还要不要做合批/daemon"提供证据。
> 结论先行：**能合批的只有少数源，且最大的杠杆不是合批，而是"回补走截面类型"**。

## 0. 方法与限制

- 凭据来自 `darwin-fetcher/.env`（已 gitignore，值不落盘、不进日志、不出现在本文档里）。
  加载方式：`set -a; . ./.env; set +a`——只导出变量，不打印。
- 初始化成本两个口径互相印证：
  1. `adapter.ensure_ready(credentials)` 直接计时（隔离登录本身，每源独立进程 + 40s 超时）；
  2. `--dry-run` 整进程计时（= python 启动 + pandas 导入 + config + ensure_ready）。
     注意 `--dry-run` **仍然会调用 ensure_ready**（`darwin_collector/executor.py:32`），
     只是把 `collect_once` 短路成空 DataFrame，所以它包含真实登录。
- 多标的合一能力用**真实探针**验证（2 个标的、1 个短窗口），而不是只看文档；
  探针只打印行数/列名/去重后的标的数，不打印任何请求参数。

## 1. 初始化 / 登录成本（带 key 实测）

| source | ensure_ready 首次 | 第二次 | 归因 |
| --- | --- | --- | --- |
| tickflow | **1532 ms** | 0 ms | 客户端/token 校验 |
| ohlcvault | **1531 ms** | 0 ms | 本地库初始化（无网络） |
| baostock | **1250 ms** | 0 ms | 真实 TCP 登录（多次测量 1.2–2.0s） |
| tushare | **1156 ms** | 0 ms | `pro_api(token)` + 服务端校验 |
| yfinance | **1031 ms** | 0 ms | 导入 SDK + 建 session |
| finzdata | **718 ms** | 0 ms | 客户端构造 |
| ftshare | **328 ms** | 0 ms | 客户端构造 |
| zzshare | **219 ms** | 0 ms | 客户端构造 |
| fuyao | **203 ms** | 0 ms | 客户端构造 |
| massive | **0 ms** | 0 ms | 纯惰性，首次请求才建连 |

**所有源第二次调用都是 0 ms**——这正是 `--fetch-batch` 能拿到的收益：只要进程活着，
初始化只付一次。

固定开销（与源无关，每个进程都要付）：

| 项 | 实测 |
| --- | --- |
| `import pandas`（经 darwin_collector） | **~2000 ms** |
| python 启动 + config 加载 | **~300 ms** |
| 合计基线 | **~2.3 s / 进程** |

整进程对照（`--dry-run`，3 次重测的稳定值）：
- baostock `stock_daily`：**4.5–4.8 s** ≈ 2.3（基线）+ 1.3–2.0（登录）
- ohlcvault `stock_hk_daily`：**3.4–3.8 s** ≈ 2.3 + 1.5

> 早前一次 8.9 s 的读数是冷缓存异常值，已用 3 次重测取代。

带 key 的源同样受益（tushare `stock_hist`，3 标的同日期，`--dry-run`）：

| 模式 | 3 单元墙钟 | 每单元 |
| --- | --- | --- |
| 默认（每单元一 wrapper） | 23.2 s | 7.7 s |
| `--fetch-batch` | **11.5 s** | **3.8 s** |

即"每单元一次的基线 + 登录"被摊掉一半以上，和 baostock 的结论一致（2× 左右）。

带 key 的源同样受益（tushare `stock_hist`，3 标的同日期，`--dry-run`）：

| 模式 | 3 单元墙钟 | 每单元 |
| --- | --- | --- |
| 默认（每单元一 wrapper） | 23.2 s | 7.7 s |
| `--fetch-batch` | **11.5 s** | **3.8 s** |

即"每单元一次的基线 + 登录"被摊掉一半以上，和 baostock 的结论一致（2× 左右）。

## 2. 多标的合一能力（含真实探针）

| source | 结论 | 证据 |
| --- | --- | --- |
| **yfinance** | ✅ **可以（实测通过）** | 探针 `download(tickers="AAPL,MSFT")` 一次返回 4 行，列是 MultiIndex `('Close','AAPL') / ('Close','MSFT') …`；代码 `yfinance.py:177-191`，配置已写 `"tickers": "{symbol}"` |
| **finzdata** | ✅ **download 可以（实测通过）** | 探针 `download(tickers="AAPL,MSFT")` 的列同时出现 AAPL 与 MSFT（单标的对照只有 AAPL）；`finzdata.py:185-196`。其余 `prices/profile/fundamentals/valuation` 仍是单 `symbol`，未验证 |
| **tushare** | ❌ **不行，且会静默失败** | 探针 `daily(ts_code="600000.SH,000001.SZ")` 返回 **0 行**（不报错），单标的对照返回 1 行。**多 code 必须自己拆**，否则会静默丢数据 |
| **baostock** | ❌ 单标的 | `query_history_k_data_plus(code)`；`query_all_stock(day)` 才是"一次全市场"（实测 `stock_daily` 一次 5224 行） |
| **massive** | ◐ 只有截面 | `aggs` 取单个 `ticker`；`grouped` = 某日全市场（`massive.py:205-220`） |
| **tickflow** | ❌ 单标的 | `api_method(symbol, **kwargs)` 位置参数单个 symbol（`tickflow.py:104-110`） |
| **ohlcvault** | ✅ 本地天然可行 | `cross_section` 一条查询全市场；无 HTTP 配额，合批只省进程开销（已有） |
| ftshare / zzshare / fuyao | ❓ 疑似单标的 | 适配器不解析 symbol，直接 **透传** 给 SDK（`ftshare.py:110+`、`zzshare.py:107+`、`fuyao.py:163+`），配置层只有单 `symbol`；SDK 是否接受列表需查各自文档，未做探针 |

**探针给出的最重要一条**：tushare 对"逗号多 code"是**静默 0 行**，不是报错。任何
"把 N 个标的合并成一个参数"的写法都必须先做这种对照探针，否则会安静地少数据。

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
| hist 类型走批处理（当前 `--start-date/--end-date` 会按交易日拆成单元） | 17k 标的 × 1460 日 ≈ **2480 万** | 数年 |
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

| 项 | 状态 | 待回答 |
| --- | --- | --- |
| tushare | ✅ 已测 | ~~登录成本~~ 1156ms；多 code 静默 0 行 |
| ftshare / zzshare / fuyao | ✅ 已测登录；❓ 批量端点 | 1156→328/219/203ms；SDK 是否接受列表 |
| massive / tickflow | ✅ 已测 | ~~登录~~ 0/1532ms；`aggs`、`klines.get` 均单标的 |
| finzdata | ✅ download 已测 | `prices/profile` 是否接受列表 |

（已完成：凭据来自 `.env`，§1 与 §2 已用真实调用填实。仍待验证的只有
ftshare / zzshare / fuyao 的 SDK 是否接受标的列表。）
