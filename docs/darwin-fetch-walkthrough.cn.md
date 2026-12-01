# darwin-fetch（参考实现）采集阶段 —— 源码级梳理

[English](https://github.com/darwinalpha/darwin-fetcher/blob/main/docs/darwin-fetch-walkthrough.md)

> 状态：采集阶段实现的参考文档（项目计划第 3 步）。
> 以下内容全部来自 2026-11-29 对 `darwin-fetch/` 的阅读。该参考项目**只读**，未做任何修改。

---

## 1. 本文档范围

`darwin-fetch` 是一个包含四个阶段（**采集 → 清洗 → 合并 → 入库**）的单体项目。本文档只覆盖**采集阶段**，因为 `darwin-fetcher` 实现该阶段。清洗与合并阶段已在既往任务中拆分为已发布的库（`darwin-cleaner`、`darwin-merger`）；入库阶段（SQLAlchemy 模型 + loaders）不在范围内，除非用户另有决定（见待确认问题 Q1）。

研究的 fetch 相关文件：

| 区域 | 文件 |
| --- | --- |
| Python 入口 | `scripts/fetch.py`（84 行） |
| 采集核心 | `fetchers/fetcher.py`（382）、`result.py`（169）、`writer.py`（297）、`rate_limit.py`（72） |
| CLI 动作 | `fetchers/actions/{dates,load_type_params,print_types}.py`（175/85/97） |
| 适配器 | `adapters/{base_adapter,adapter_manager,adapter_chunk}.py`（141/163/519）+ 5 个 SDK 适配器 |
| 引导/工具 | `utils/{bootstrap,cli,dates,values}.py`（210/169/819/88） |
| 配置（JSON） | `fetchers/fetcher.json`、`adapters/adapter.json`、`adapters/<src>/adapter.json` ×5、`config/settings.json` |
| Shell 编排 | `scripts/fetch_batch.sh`（314）、`scripts/lib/{fetch_common,fetch_command,done,runner,batch,types,wrapper,proxy,stats,notify,lock,timeout}.sh`、`scripts/utils/{fetch_wrapper,check_fetch}.sh`（229/1571） |
| 测试 | `tests/unit/*`、`tests/integration/*` |

括号内为行数；fetch 相关代码含 shell 层合计约 8–9k 行。

---

## 2. 两层架构（最重要的结构性事实）

参考实现的采集阶段**不是**单个程序，而是两层协作：

```
┌──────────────────────────────────────────────────────────────────┐
│ 第 2 层：shell 批量调度（fetch_batch.sh）                          │
│   - 选择 (source, category, type) 三元组                           │
│   - 把日期展开为 3 层嵌套循环（outer × middle × inner）            │
│   - 预过滤 done / skip / fail 断点                                 │
│   - 重试、超时、锁、代理、统计、通知                               │
│   - 每个任务单元调用一次第 1 层                                    │
└───────────────────────────┬──────────────────────────────────────┘
                            │ 每个任务单元一个进程
                            ▼
┌──────────────────────────────────────────────────────────────────┐
│ 第 1 层：Python 单任务入口（fetch.py）                             │
│   - bootstrap 加载配置与日志                                       │
│   - 解析 CLI，含由 --type 派生的动态参数                            │
│   - 渲染类型配置，判断 mindate / 文件已存在                         │
│   - 调用一次 SDK 适配器（或其内部分页）                             │
│   - 写原始数据 + manifest，返回退出码                               │
└───────────────────────────┬──────────────────────────────────────┘
                            ▼
                    data/raw/<src>/<path_dir>/<filename>.parquet
                    data/done/fetch/.../<filename>.json
```

**对 `darwin-fetcher` 的含义**：两层都必须覆盖。只复刻 `fetch.py` 的库会丢失断点续跑、日期展开、数据源并行以及批量层依赖的退出码协议。反过来，shell 层大多是通用机制，已发布的 `darwin-shell` 已提供。

---

## 3. 第 1 层 —— `fetch.py` 控制流（逐步）

`scripts/fetch.py` 的 `main()`：

1. `bootstrap()` —— 加载 `.env`、库默认配置 `config/settings.json`、`conf.d/${APP_ENV}.json`、项目覆盖配置 `config/settings.json`，初始化日志。任何异常 → 退出码 1。
2. `BaseFetcher()` —— 加载 `fetchers/fetcher.json`，读取 `fetcher.sources`，创建 `AdapterManager` 并为每个源加载适配器配置。任何异常 → 1。
3. `parse_cli_safe(..., tolerate_unknown=True)` —— 按配置解析 CLI。未知参数**逐个告警并剔除后重试**；`--help` / `--list_types` 通过 `SystemExit` 退出，转换为返回码。
4. `fetcher.fetch(final_args)` —— **不抛异常**；所有错误变为 `FetchResult.exit_code`。`KeyboardInterrupt` → 130；意外异常 → 1。
5. `fetcher.write_result(result, final_args)` —— **无条件执行**：即使空数据/失败也写 manifest。此处失败只会把成功降级（退出码 0 → 1）。
6. 返回 `result.exit_code`。

### 3.1 `BaseFetcher.fetch()` —— 七个决策点

| # | 步骤 | 行为 | 退出码 |
| --- | --- | --- | --- |
| 1 | 渲染配置 | `render_type_config(source, type, args)`；经 `darwin_common.template.render_dict` 渲染；未渲染占位符 → 错误 | 失败 2 |
| 2 | `mindate` 门禁 | `end_date < mindate` → 跳过，置 `skipped_by_mindate` | 5 |
| 3 | 预检查 | 非 `fake`/`overwrite` 且目标文件已存在 → 跳过 API，置 `skipped` | 6 |
| 4 | 取适配器 | 找不到适配器 → 配置错误 | 2 |
| 5 | 调用适配器 | `adapter.fetch(type_config.method, fake, options=..., **kwargs)` | 0 / 3 / 4 / 1 |
| 6 | 空结果 | 视为**成功**，`empty=True` | 0 |
| 7 | 异常映射 | Auth→4、RateLimit→3、Network→3、Data→1、未知→1 | 见上 |

两个值得保留的细节：

- **配置在任何跳过判断之前渲染**，因为即使跳过 API，`Writer` 也需要渲染后的配置来算目标路径。
- **`interval_ms` 被注入 options**：仅当配置里没有时，由 `resolve_rate_limit()`（秒转毫秒）注入。这是 shell 层 `--sleep` 最终影响 SDK 分页间隔的路径。

### 3.2 `render_type_config()` —— 参数规范化顺序

顺序有语义，必须保留：

1. `normalize_dates_in_params(args)` —— `date/start_date/end_date` → `YYYY-MM-DD`。
2. `ensure_year_month_in_params(args)` —— 派生 `year`/`month` 供路径模板使用。
3. `compact_dates_in_params(args)` —— 追加 `YYYYMMDD` 紧凑变体（`date_c`、`year_c` 等）。
4. 注入 `options.interval_ms`（见上）。
5. `render_dict(type_config, args)` —— `${...}` / `{...}` 模板展开。
6. `log_unrendered()` —— 残留占位符 → `RuntimeError` → 退出码 2。

### 3.3 `FetchResult` 与 `FetchSummary`

`FetchResult` 字段：`success`、`empty`、`data_type`、`source`、`df`、`fake`、`files`、`errors`、`exit_code`、`metadata`。派生属性：`rows`、`status`、`failure_reason`。

`status` 映射：

- `metadata["skipped"]` → `skipped`
- `success=True` → `empty` / `success`
- 否则 `failure_reason` 按退出码：1→`data_error`、2→`config_error`、3→`rate_limited`、4→`auth_failed`、124→`timeout`、130→`interrupted`、其他→`unknown_error`。

`FetchSummary` 聚合多个 `FetchResult`（total/success/failed/empty/success_rate）。

### 3.4 `Writer` —— 数据与 manifest 语义

- Parquet 由 `darwin_common.store.parquet.ParquetStore(compression="zstd", write_metadata=False)` 写。**该库不写元数据**；manifest 由 `Writer` 负责。
- 原子写：`<path>.tmp.<pid>` → `rename(path)`；失败清理临时文件。
- `fake=True` 不写任何磁盘数据。
- CSV 模式用 `utf-8-sig`；后缀切换规则在 `add_suffix()`。
- 默认 manifest 路径：`<data_path>.meta.json`；`--manifest PATH` 覆盖。
- manifest 字段（扁平 JSON）：`run_id`、`status`、`exit_code`、`rows`、`columns`、`data_path`（相对 `PROJECT_ROOT`、POSIX 分隔符）、`data_hash`（`sha256:<hex>`）、`data_size_bytes`、`started_at`、`finished_at`、`duration_seconds`、`error`。
- **元数据来源规则**：新写 parquet 时 rows/columns/hash/size 来自内存结果；parquet 已存在（跳过场景）时**从文件重读**（先 pyarrow，回退 pandas）。
- `run_id` = 环境变量 `RUN_ID` 或生成 `<ts>-<pid>-<source>-<type>`。

`write_result()` 四个分支：

| 结果状态 | 数据文件 | manifest |
| --- | --- | --- |
| `skipped_by_mindate` | 无 | 无（shell 写 `skip.*`） |
| `skipped`（文件已存在） | 无 | 有，元数据从 parquet 重建 |
| 成功有数据 | parquet（原子写） | 有 |
| 空 / 失败 | 无 | 有（记录 error） |

---

## 4. 配置体系

### 4.1 分层（`bootstrap.py`）

```
1. src/darwin_fetch/config/settings.json      （默认值，_mount=""）
2. src/darwin_fetch/config/conf.d/${APP_ENV}.json
3. <项目>/config/settings.json                  （用户覆盖）
随后：add_config(fetchers/fetcher.json)、每个源 add_config(adapters/<src>/adapter.json)
```

参考实现的 `darwin-common.config` 的 DSL 指令为 `_mount`、`_imports`、`_merge`，引用为 `${...}` 并用 `_self` 限定作用域。示例：`"_merge": "${_self.fetch.defaults.daily}"`。

> **迁移风险**：已发布的 `darwin-config` 使用不同 DSL（`import` / `merge` / `mount` 裸关键字、`${this.x}` 引用）。参考实现的 JSON **不能**直接加载。见待确认问题 Q2。

### 4.2 `fetcher.json` —— CLI 契约

`fetcher.sources = ["tushare","ftshare","tickflow","baostock","ohlcvault"]`。

`cli_args`：`source`*、`type`*（带 `action=load_type_params`、`depends_on=["source"]`）、`overwrite`、`fake`、`csv`、`outfile`、`manifest`、`list_types`（动作 `print_types`）。

`other_args`（由 `--type` 动态选择）：`symbol`、`index`、`date`、`year`、`level`、`level3`、`start_date`、`end_date`、`publisher`、`board`。

### 4.3 `adapter.json` —— 类型注册表

`adapters/adapter.json` 的通用默认定义五个 **category**，每个是带 `category`、`exchange`、`path_dir`、`filename`、`cli_args`、`loop`、`item_arg` 的模板：

| Category | 含义 | `path_dir` 模板 | `filename` | CLI 参数 | 有内层循环 |
| --- | --- | --- | --- | --- | --- |
| `daily` | 全品种单日 | `{type}/{year}` | `{date_c}` | `date` | 否 |
| `hist` | 单品种历史区间 | `{type}/{start_date_c}_{end_date_c}` | `{symbol}` | `symbol,year,start_date,end_date` | 是（`loop`） |
| `single` | 单品种单日 | `{type}/{year}/{date_c}` | `{symbol}` | `date,symbol` | 是 |
| `meta` | 元数据快照 | `{type}/{date_c}` | `{type}` | `date` | 有时 |
| `realtime` | 实时快照 | `{type}/{date_x}` | `{time_x}` | 无 | 否 |

各源 `adapter.json` 增加 `fetch.types.<name>` 条目，通过 `_merge` 复用 category 默认，并给出 `method`、`kwargs`、可选 `mindate`、`enabled`、`loop`、`item_arg`、`exchange`。类型数量：tushare 27、ftshare 20、ohlcvault 12、baostock 11、tickflow 8（共 78，约 10 个禁用）。

限流解析顺序（逐字段）：类型级 → 源级 → 全局级 → 硬编码兜底 `{interval:2, retry_interval:5, max_retries:3, retry_backoff:2.0}`。

---

## 5. 适配器层 —— `darwin-collector` 已覆盖的部分

### 5.1 参考实现的契约

`BaseAdapter.get_source_name()` + `fetch(method, fake, options=None, **kwargs)` → DataFrame。
异常：`AdapterAuthError`、`AdapterRateLimitError`、`AdapterNetworkError`、`AdapterDataError`。认证失败时 `mark_unavailable()`。各适配器用关键字匹配对 SDK 错误分类。

### 5.2 分页 / 切片（`adapter_chunk.py`）

四个通用算法，均基于回调函数，且**只替换值、不增删键**（刻意的契约）：

| 函数 | 触发 | 算法 |
| --- | --- | --- |
| `fetch_paginated` | `options.max_lines` | 调 `[start,end]`；若 `len==max_lines`，取 `min(date_field)`，再调 `[start, min-1]`；当 `<max_lines`、空、或最早日期 ≤ start 时停止 |
| `fetch_all_pages` | `options.page_size` | `page=1..max_pages`；空或 `len<page_size` 时停止 |
| `fetch_chunked_days` | `options.chunk_days` | 切成 N 天片，**新→旧**遍历；连续 `max_empty_chunks`（默认 3）空片则停止 |
| `fetch_chunked_months` | `options.chunk_months` | 同上但按自然月对齐，替换 `since_ts_millis/until_ts_millis` |

使用方：tushare（`fetch_paginated`）、ftshare（四种全用）、tickflow（自有按天切片后用 `merge_chunks`）。

### 5.3 与已发布 `darwin-collector` 0.1.3 的重叠

`darwin-collector` 已实现：适配器注册、`CollectRequest`/`CollectResult`、重试/限流/换 key/分页策略，以及**全部五个数据源**加 finzdata、yfinance 的内置适配器。其分页模式（`none`/`adapter`/`framework`）与切片策略（`max_lines`、`chunk_months`、`chunk_ms`、`paginate`、`chunk_days`）与 `adapter_chunk.py` 几乎一一对应。

**结论**：第 1 层应把 SDK 调用委托给 `darwin-collector`，而不是移植 `adapters/*.py` 与 `adapter_chunk.py`。`darwin-fetcher` 只保留编排、结果模型、写入器与配置/CLI 层。

委托时需要桥接的差异：

| 参考实现 | darwin-collector |
| --- | --- |
| `adapter.fetch(method, fake, options, **kwargs)` | `manager.collect(CollectRequest(source, method, params, options, policies, credentials, fake))` |
| `FetchResult.df`（单个 DataFrame） | `CollectResult.frames` + `to_dataframe()` |
| 无上下文的异常类 | 带 `source`/`method`/`attempt` 上下文的类型化异常 |
| Token 在适配器内读环境变量 | 凭证由调用方传入（库从不读环境变量） |
| `fake=True` 跳过 SDK 调用 | `fake=True` 跳过 `collect_once()`，但**仍执行 `ensure_ready()`**（baostock 会登录） |
| 限流来自配置文件 | `RateLimitPolicy` 通过 `policies` 传入 |

---

## 6. 日期与交易日历（`utils/dates.py`，819 行）

- 使用 `exchange_calendars`（第三方），映射 SSE→XSHG、SZSE→XSHG、HKEX→XHKG、NASDAQ/NYSE/AMEX→XNYS、TSE→XTKS、KRX→XKRX，模块级缓存。
- 静态 CSV `scripts/conf/stock_calendar.csv`（列 `exchange,cal_date,is_open,pretrade_date`）补充 `exchange_calendars` 缺失的 2006 年前日期。
- `get_last_trading_day(exchange, cutoff_hours=3.0)`：若今日是交易日且当前 UTC 时间 ≥ 收盘 + 3 小时 → 今日；否则上一交易日。这个「数据就绪截止时间」是业务规则，不是通用日期工具。
- 公开 API：`get_last_trading_day`、`get_trade_date`、`is_trading_day`、`previous_sessions`、`sessions_in_range`、`next_session`、`normalize_date`、`compact_date`、`parse_date_range_from_year/date`、`normalize_dates_in_params`、`compact_dates_in_params`、`ensure_year_month_in_params`、`validate_date_params_mutually_exclusive`、`normalize_date_input`、`chunk_months_range`、`chunk_days_range`、`date_to_millis_start/end`。

> `darwin-shell` 的 `datetime.sh` 明确排除交易日历。因此交易日历逻辑必须由 `darwin-fetcher` 自己承担（待确认问题 Q3：原样移植还是简化）。

### CLI 日期动作（`fetchers/actions/dates.py`）

- `expand_date_to_range`：`--date` → `{date, start_date, end_date}`；无值时取上一交易日。
- `expand_year_to_range`：`--year YYYY` → 1 月 1 日 … 12 月 31 日。
- `handle_start_date` / `handle_end_date`：分别补缺失的另一端（默认上一交易日 / 默认 `1990-12-19`）。
- 四者都先跑 `validate_date_params_mutually_exclusive`：`date`/`year`/`start_date`+`end_date` 互斥。

---

## 7. 第 2 层 —— shell 批量调度

### 7.1 顶层流程（`fetch_batch.sh` → `fetch_common.sh`）

1. `fetch_init()` → `bootstrap_init()`；初始化统计与清理钩子（`notify_send`、`proxy_stop`）。
2. `fetch_load_types()` → 调 `fetch.py --list_types`，从 `---` 分隔线之后捕获机器可读行：
   `source:category:type:interval=,retry_interval=,max_retries=,retry_backoff=,loop=,item_arg=,exchange=,enabled=`
3. `fetch_match_types()` → 按 `--source`、`--no_source`、`--type`、`--no_type`、`--cat` 过滤。
4. `fetch_run_batch()` → `batch_parallel --groups "$SOURCES" --group-handler fetch_handle_group`。
5. `fetch_handle_group(source)` → 匹配类型按 `category` 再按 `exchange` 分组；每组按 category 解析日期；跑 `batch_run` 三层循环：
   - outer = 日期（`daily`/`single`/`realtime`）或 `start_end`（`hist`）或单个快照日期（`meta`）
   - middle = type
   - inner = 由 `loop` 函数给出的 symbol（仅 `hist`/`single`/`meta`）
6. `fetch_handle_task(a,b,c)` → 构造任务日期键与文件名，算 manifest 路径，查断点，组装参数，调 `run_task`，记统计，sleep `interval`。

`--limit` 映射依赖 category：`daily|single|realtime` → `limit_outer`；`hist|meta` → `limit_inner`。显式 `--limit_outer/middle/inner` 优先。

### 7.2 断点（`done.sh`）

```
data/done/<stage>/<source>/<type>/<date_c>/<filename>.json         成功 / 空
data/done/<stage>/<source>/<type>/<date_c>/fail.<filename>.json    失败（可重试）
data/done/<stage>/<source>/<type>/<date_c>/skip.<filename>.json    永久跳过
```

`date_c`：`daily`/`single` → `YYYYMMDD`；`hist` → `<start_c>_<end_c>`；`meta` → 运行日期。
`done_unit_is_complete()` 只检查普通文件或 `skip.` 文件；`fail.*` **不算**完成（因此会重试）。`get_items_for_type()` 用一次 `ls` done 目录 + 集合差找 pending symbol，避免逐文件 IO。

### 7.3 包装器与运行器（`fetch_wrapper.sh`、`runner.sh`、`wrapper.sh`）

- 包装器接收 `--manifest <真实路径>`，自行做幂等检查（存在 → 6、`skip.` → 5），然后按 **manifest 哈希**加锁——刻意按资源而非命令行参数加锁，因为同一目标可用不同参数表达。
- 写临时 manifest `<real>.tmp.<pid>`，调 `fetch.py --manifest <tmp>`。
- 结果处理：0/6 → 把 `cmd` 写进 manifest 并原子 `mv` 到真实路径；5 → 删 tmp + touch `skip.*`；130 → 删 tmp，不留标记；其他 → 把 tmp 移为 `fail.*`（含 `error`），或写最小 `fail.*`；`retry_count` 每次失败累加（供 `--fix_fail` 使用）。
- realtime 类型写 `cmd=""`（快照不可重放）。
- `run_task()` 追加 `--manifest`，处理超时/代理，**仅对退出码 3** 按 `retry_interval × backoff^n` 重试至 `max_retries`；0/5/6/130 立即返回。

### 7.4 退出码协议（两层共享契约）

| 码 | 含义 | 重试？ | 断点 |
| --- | --- | --- | --- |
| 0 | 成功或空 | 否 | 成功 manifest |
| 1 | 业务/数据失败 | 否 | `fail.*` |
| 2 | 配置错误 | 否 | `fail.*` |
| 3 | 临时错误（限流/网络） | **是** | 重试耗尽后 `fail.*` |
| 4 | 认证失败 | 否 | `fail.*` |
| 5 | 源不支持 / mindate | 否 | `skip.*` |
| 6 | 文件已存在 | 否 | 从 parquet 重建 manifest |
| 7 | 同资源锁忙 | 否 | 无 |
| 124 | 超时 | 否 | `fail.*` |
| 130 | 中断 | 否 | 无 |

> 该协议是 Python 入口与 shell 层之间的**集成契约**。若 `darwin-fetcher` 改变任何码的含义，两层必须同步修改。

---

## 8. 依赖缺口 —— `darwin-common` 不在 PyPI

参考实现的采集代码在 9 个模块中导入 `darwin_common`：

| 参考模块 | 需要的能力 | 已发布替代 |
| --- | --- | --- |
| `darwin_common.config` | 分层配置、`_mount`/`_imports`/`_merge` | `darwin-config` 0.3.3（DSL 不同） |
| `darwin_common.logging` | `configure_logging`、`get_logger` | `darwin-logger` 0.1.3 |
| `darwin_common.template` | `render_dict`、`log_unrendered` | `darwin-config` 引用（部分）或本地实现 |
| `darwin_common.cli` | `CliApp`、`Param`、动态 action | `darwin-cli` 0.3.2 |
| `darwin_common.store.parquet` | `ParquetStore`（zstd、不写元数据） | 无 —— 需基于 pyarrow/pandas 薄封装 |

参考实现采集阶段的其他第三方依赖：`pandas`、`pyarrow`、`baostock`、`tushare`、`ftshare`、`tickflow`、`ohlcvault`、`exchange_calendars`、`python-dotenv`、`dateutil`。`darwin-collector` 已把各 SDK 声明为可选 extra，因此 `darwin-fetcher` 应依赖 `darwin-collector[baostock]`（及其他可选 extra），而不是直接依赖 SDK。

---

## 9. `darwin-fetcher` 职责划分候选方案

| 关注点 | 归属 |
| --- | --- |
| SDK 调用、重试、限流、分页、换 key | `darwin-collector` |
| CLI 解析、动态参数、action、约束 | `darwin-cli` |
| 配置分层与引用 | `darwin-config` |
| 日志 | `darwin-logger` |
| 批量调度、锁、文件操作、JSON 编辑、通知 | `darwin-shell`（机制） |
| 类型注册表 / 配置文件（78 种类型） | `darwin-fetcher`（数据） |
| 交易日历 + 日期展开业务规则 | `darwin-fetcher` |
| 渲染配置 → 跳过判断 → 采集 → 写原始数据 + manifest | `darwin-fetcher` |
| FetchResult / FetchSummary / 退出码映射 | `darwin-fetcher` |
| 断点路径 / done / fail / skip 语义 | `darwin-fetcher`（基于 darwin-shell 文件操作的策略） |
| 清洗 / 合并 / 入库阶段 | 不在范围内（已有独立库） |

---

## 10. 待确认问题（第 2 步前需用户拍板）

- **Q1 —— 范围**：确认 `darwin-fetcher` 只覆盖采集阶段（Python 入口 + shell 批量），清洗/合并/入库交给 `darwin-cleaner`/`darwin-merger`/后续工作？
- **Q2 —— 配置 DSL**：把 78 个类型配置移植到 `darwin-config` 新 DSL，还是保留参考实现的 JSON 格式并本地实现小加载器？
- **Q3 —— 交易日历**：原样保留 `exchange_calendars` + 静态 CSV，还是简化为更小依赖？
- **Q4 —— shell 层**：第 2 步就和 Python 层一起建，还是先交付 Python、批量调度放后续步骤？
- **Q5 —— baostock 优先**：确认第 3 步用 `baostock stock_daily` 做真实冒烟测试（无需 token），SDK 调用由 `darwin-collector` 承担？
- **Q6 —— manifest 兼容性**：保持原有 manifest 字段名与 done 目录布局（让现有 `data/` 断点继续有效），还是定义新契约？
