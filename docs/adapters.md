# 数据源适配器总览（darwin-fetcher）

本目录文档对应 `src/darwin_fetcher/adapters/`。**适配器为什么在这里**：darwin-collector
只提供通用能力（执行器、重试、限流、翻页、key 轮换）与 `BaseAdapter` 契约；接口路由、
业务错误码、响应信封、认证头、base_url/timeout 默认值都是「只对一个源成立」的知识，
所以归消费者侧，也就是本仓库。判据见 darwin-collector `docs/development-guide.cn.md` §3.1。

注册方式对本仓库是统一的（`fetcher.py::_register_adapters`）：遍历
`fetcher.json` 的 `sources`，按约定导入 `darwin_fetcher.adapters.<source>` 并取
`<CamelCase>Adapter`（如 `tufile` → `TufileAdapter`）。导入发生在函数内部，
不影响 `--resolve-paths` 快路径；新增源无需改 `fetcher.py`。

## 1. 一览

| 源 | 模块 | 凭证（`credentials`） | 默认 pagination_mode |
| --- | --- | --- | --- |
| tushare | `adapters/tushare.py` | `{"token": ...}` | `FRAMEWORK`（`max_lines` 反向日期） |
| tufile | `adapters/tufile.py` | 无；目录来自 `TUFILE_DATA_DIR` | `NONE` |
| ftshare | `adapters/ftshare.py` | `{"api_keys": [...]}` / `{"api_key": ...}` | `ADAPTER`（SDK 内部翻页，可选 `FRAMEWORK` 分块） |
| tickflow | `adapters/tickflow.py` | `{"token": ...}` | `FRAMEWORK`（`chunk_ms` / `chunk_days`） |
| baostock | `adapters/baostock.py` | 无 | `NONE` |
| ohlcvault | `adapters/ohlcvault.py` | 可选 `{"mirrors": [...], "snapshot": ...}` | `NONE` |
| finzdata | `adapters/finzdata.py` | `{"api_key": ...}`（也接受 `token`） | `NONE`（可显式开 `FRAMEWORK`） |
| yfinance | `adapters/yfinance.py` | 无；可选 `{"session": ...}` | `NONE`（可显式开 `FRAMEWORK`） |
| massive | `adapters/massive.py` | `{"api_key": ...}`（也接受 `token`）；可选 `base_url` / `timeout` | `NONE`（`next_url` 手工翻页） |
| zzshare | `adapters/zzshare.py` | `{"token": ...}`；空 token 走 anonymous 免费层 | `NONE` |
| fuyao | `adapters/fuyao.py` | `{"api_key": ...}`（环境变量 `THS_TOKEN`） | `NONE` |

凭证由本仓库从环境变量解析后传入（`fetcher.py::_resolve_credentials`），适配器自身不读环境。

## 2. 各源的坑

**tushare** — token 含逗号时由基类拆成多 key 并轮换；认证是懒加载，实例可跨采集复用。

**tufile** — 本地文件源，不访问网络。source 级 `enabled: false`，只有显式 `--source tufile`
的 batch 才激活；数据结构目录由 `TUFILE_DATA_DIR` 提供，无默认值。type 的 `api` 是读取函数
白名单名（`parquet_file` / `parquet_in_tar`），`kwargs.archive` / `kwargs.member` 相对该目录。
tar.gz 只读取命中的 member，不落盘解包其他文件。

`tufile` 已按 185 个 Tushare API 全量配置。命名规则：与现有 fetch type 同类的直接复用
（`daily→stock_daily`、`adj_factor→stock_adj_daily`、`fina_indicator→stock_finance_indicator_hist`
等）；其余按域加前缀（`fund_*`、`stock_hk_*`、`stock_us_*`、`stock_index_*`、`futures_*`、
`options_*`、`gold_*`、`macro_*`、`stock_*`）。member 模板按归档分片派生：
`trade_date={date_c}`（daily）、`ts_code/exchange/…={symbol}`（keyed，需 `--symbols`）、
`start_date={start_date_c}_end_date={end_date_c}` 或裸日期区间（range）、静态 `all/none/...`（meta）。
`daily_basic` 的归档当前是 1.6 GB 全零损坏文件，配置按 `trade_date` 预置但不可实际读取。

**ftshare** — SDK 的「数据文件没有可用记录」与 `http 400` 是**空结果**而不是失败（`_EMPTY_DATA_KEYWORDS`），
否则分页器会把空片当故障。默认 `ADAPTER` 模式只调一次，因为 SDK 的 `fetch_all()` /
`get_paginated()` 自己翻页。

**tickflow** — 方法名可以是点号路径（`klines.get`），`symbol` 按位置参数传；框架翻页用
`chunk_ms`（值是天数）/`chunk_days` + `start_time`/`end_time` 毫秒参数。
`stock_us_hist` 已启用，作为 yfinance 无 VPN 时的美股历史替代源。

**baostock** — 不需要 token，但 `login()` 会开一条进程级 TCP 连接：`ensure_ready()` 里建一次，
`close()` 释放。SDK 会往 stdout 打日志，适配器内部把它屏蔽掉。

**ohlcvault** — `connect()` 在 `ensure_ready()` 里调用一次并返回状态对象；kwargs 里 `_` 前缀的键
按插入顺序作为**位置参数**传。`Bars.to_pandas()` 的命名索引只在转换时 `reset_index()` 保留，
字段映射属于 clean 层。

**finzdata** — `403` 是「套餐不含该数据集」，按数据错误处理、不重试也**不禁用 key**（同一 key
可能能访问别的数据集）；只有 `401` 才算认证失败。免费层每 key 每日 1000 次，
配置 `rate_limit.interval=2`（同一 source 两个抓取单元之间至少 2 秒，由 python
层执行，可被 `--sleep` 覆盖）；429 由 `KeyPool` 轮换多 key。

**yfinance** — 空 DataFrame 是正常结果而非异常；反向日期分页要用
`options={"date_field": "Date"}`（yfinance 的日期列名是大写 `Date`）。
`adapter.yfinance.vpn` 控制是否走 VPN：为 `true` 时 `ensure_ready` 读取环境变量
`VPN_PROXY_URL`（裸 `host:port` 自动补 `socks5://`，已有协议则原样保留）并设到
`yf.config.network.proxy`，使 curl_cffi 会话走代理且保留 TLS 指纹伪装；未设
`VPN_PROXY_URL` 只告警不中断，也不影响其他源与企业微信 webhook。
`enabled: false` 同时设在 source 级与全部 6 个 type 上，通配 `--cat` 不会触发，
待 VPN 验证通过后再逐项激活（显式 `--source yfinance --types <type>` 仍可单点唤醒）。

**massive** — 直接用标准库 `urllib` 调 REST，无 SDK 依赖（所以无 extra）。一次
`collect_once` = 一次 HTTP 请求，`next_url` / `count` / `request_id` 放在 `DataFrame.attrs`
里，把 `next_url` 当参数传回去翻下一页；`next_url` 的 host 走白名单，内嵌的 `apiKey`
查询参数会被剥掉。免费层 5 请求/分钟，翻页时建议配置
`rate_limit.page_interval=12`（映射到 `RateLimitPolicy.interval_ms`，
只间隔同一单元内的分页调用，不影响跨单元 `rate_limit.interval`）。

**zzshare** — 空 token 合法，SDK 落到 `anonymous` 免费层（覆盖涨停池 / 龙虎榜 / 板块 / 情绪 /
财务等端点）。方法名是 `DataApi` 的顶层快捷方式，点号路径回退到模块命名空间。SDK 自身
带重试，框架只施加 0.5s 请求间隔。

**fuyao** — 同花顺 REST：统一信封 `{code, message, request_id, data}`，**业务失败也是 HTTP 200**，
只有 `code` 有意义（`2001/2003` 认证、`4001` 限流、`1xxx` 参数、`5xxx` 上游）。没有 SDK，
官方 Python 客户端是 monorepo 脚本、且从全局凭证解析器取 key，会绕过库级 key 池，所以直连
REST。响应里没有时间戳，日期类字段只能由采集单元注入（见 `middlewares/fuyao.py`）。

## 3. finzdata 方法映射

需要 key，无登录往返。`ensure_ready()` 用传入的 `api_key`（或 `token`）构造 `finzdata.Client`。

三类方法：

- `Client` 原生方法按原名调用：`prices`、`minutes`、`cot`、`futures`、`macro`、`gex`、
  `fundamentals`、`valuation`、`datasets`、`me` 等，白名单在 `adapters/finzdata.py`；
- yfinance 风格别名：`history` / `ticker_history` → `Ticker(symbol).history()`，`download` → `finzdata.download()`；
- `Ticker` 成员：`ticker.info`、`ticker.actions`、`ticker.facts`、`ticker.dividends`、`ticker.splits`。

两条约定：`start_date`/`end_date` 与 `since_ts_millis`/`until_ts_millis` 会转成 SDK 的
`start`/`end`，所以 `FRAMEWORK` 分块能直接复用分页器；`FinzError.status` 按语义分类
（`401` 认证、`403` 套餐限制、`429` 限流、`5xx` 网络）。

## 4. yfinance 方法映射

无 key、无登录。`ensure_ready()` 只 import SDK 并保留可选的 `session`。

- `download` → `yf.download()`；`tickers`/`symbols`/`symbol` 都可作标的参数；
- `history` / `ticker_history` → `Ticker(symbol).history()`；
- `Ticker` 白名单含 `info`、`fast_info`、`financials`、`income_stmt`、`balance_sheet`、
  `cash_flow`、`earnings`、`earnings_dates`、`actions`、`dividends`、`splits`、
  `recommendations`、`institutional_holders`、`option_chain`、`news`，
  `ticker.<name>` / `<name>` / `get_<name>` 三种写法都接受。

异常映射：`YFRateLimitError` → 限流；`YFPricesMissingError` / `YFTickerMissingError` /
`YFInvalidPeriodError` / `YFDataException` → 数据错误；连接/超时/DNS → 网络错误。

## 5. massive 方法映射

Massive（Polygon.io 的新品牌）走 REST：

| 方法 | 端点 | 说明 |
| --- | --- | --- |
| `tickers` | `/v3/reference/tickers` | 默认 `market=stocks`、`active=true`、`limit=1000`；`type=CS`/`ETF` 选品种 |
| `grouped` | `/v2/aggs/grouped/locale/us/market/stocks/{date}` | 一次取全美市场；默认 `adjusted=false`、`include_otc=false` |
| `aggs` | `/v2/aggs/ticker/{ticker}/range/{multiplier}/{timespan}/{from}/{to}` | `start_date`/`end_date` 与毫秒分块键映射到 `from`/`to` |

字段保留原始单字母（`T,o,h,l,c,v,vw,n,t`），重命名与时间戳转换属于 clean 层。
HTTP `403` 是套餐限制（数据错误、不重试），`401` 认证，`429` 限流，`5xx` 网络。

## 6. 新加一个源

在本仓库建 `src/darwin_fetcher/adapters/<source>.py`，继承 `BaseAdapter`，然后：

1. `fetcher.py::_register_adapters` 里 `manager.register("<source>", XAdapter)`；
2. `config/fetcher.json` 的 `sources` 加 `<source>`（配置加载对 `config/adapters/*.json` 是 glob，不用改代码）；
3. `config/adapters/<source>.json` 写类型、路径模板、`cli_args`、`kwargs`；
4. 依赖写进本仓库 `pyproject.toml`（vendor SDK 是消费者的依赖，不是 collector 的）；
5. 测试放 `tests/unit/test_adapter_<source>.py`，用假 HTTP/SDK 层锁住错误映射。

若新源的原始行缺少契约要的标识列（`symbol` / `trade_date`），在 `config/cleaners/<source>.json`
里用 `clean.context` 声明 `列 -> 采集单元的 done 记录字段`（如 `{"symbol": "unit"}`），
通用的 `unit_fill_symbol` 会在 order=16 填好；只有该源自己的时间戳单位/时区（`ts_millis`、
Polygon `t`、`Date`）才需要写 `middlewares/<source>.py`。常量列（如池的 `source`）用
`transform: {"<列>": {"value": ...}}`，不要写 `context`——`context` 只表达「值来自采集单元」，
且 `source` 是 middleware 参数里的保留名。

契约细节（`pagination_mode`、`key_fields`、异常映射、key 轮换写法）见 darwin-collector
`docs/development-guide.cn.md` §3、§5。

## 7. 复用边界：抽什么、不抽什么

**日期/时间戳转换**归 `dates.py`：它们是日期工具，不是适配器胶水。原先散在
`adapters/_util.py`（`millis_to_iso` / `date_window_kwargs`）与 `massive.py`
（私有 `_iso_date`）的副本已统一收敛到那里，成为 `iso_date` / `millis_to_iso` /
`date_window_kwargs`，多个适配器共用。

`adapters/_util.py` 只放**非日期**的、对多源成立的小工具：

| 函数 | 位置 | 为什么可共享 | 反例（留在各源模块） |
| --- | --- | --- | --- |
| `clean_kwargs` | `adapters/_util.py` | 所有 SDK 都不喜欢 `None` / `""` / `[]` 占位 | — |
| `iso_date` | `dates.py` | 紧凑 `YYYYMMDD` → ISO 日期，与厂商无关 | 端点自己的路径格式 |
| `millis_to_iso` | `dates.py` | 毫秒时间戳 → UTC 日期，与厂商无关 | 时区换算（ftshare 要 UTC+8） |
| `date_window_kwargs` | `dates.py` | 框架分块参数 → SDK 的 `start` / `end` | 端点自己的参数名（massive 的 `from`/`to`） |

**故意不抽**：每个适配器的 `_to_adapter_error`。它们的结构相似，但关键词表、SDK 异常类名和
判定顺序（有的先看 HTTP 状态码、有的先看异常类型、ohlcvault 还先判数据错误）都是**只对一个源成立**
的知识。硬抽成一个「规则表 + 求值器」会得到一个比现状更难读的小框架，而且合并关键词表会改变分类
结果（例如把 yfinance 的数据错误翻成认证错误，退出码从 1 变 4）。因此保持每源一份、就近维护。
