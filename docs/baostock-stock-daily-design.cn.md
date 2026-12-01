# `baostock stock_daily` 抓取实现设计（待讨论稿）

[English](https://github.com/darwinalpha/darwin-fetcher/blob/main/docs/baostock-stock-daily-design.md)

> 状态：**设计草案，未写任何实现代码**。本文要回答的是：在 `darwin-fetcher` 中，
> 如何用已发布的 `darwin-*` 库，跑通一次真实的 `baostock stock_daily` 抓取。
> 交易日历（Q3）与目录布局规范化（Q6）作为独立议题在 §8、§9 单列讨论。

---

## 1. 本阶段目标与边界（已由用户确认）

| 项 | 决定 |
| --- | --- |
| Q1 范围 | **只做采集阶段**；本轮只跑通 **baostock 一种数据：`stock_daily`** |
| Q2 配置 | 只迁移本目标所需的最小配置集，用 `darwin-config` 新 DSL 改写 |
| Q3 交易日历 | **单独讨论**（见 §8），不在本轮设计里偷偷引入 |
| Q4 顺序 | 先 `scripts/fetch.py` 跑通一次抓取 → 再 `fetch_wrapper.sh` → 最后 `fetch_batch.sh` |
| Q5 冒烟 | 用 `baostock stock_daily`（无需 token）做真实抓取，SDK 交给 `darwin-collector` |
| Q6 布局 | 规范化布局，不照搬历史包袱（见 §9） |
| Python | `>=3.12` |

**本轮设计覆盖**：`scripts/fetch.py` 一条龙——配置加载、CLI 解析、参数渲染、调用
`darwin-collector`、写 parquet + manifest、返回退出码。

**本轮明确不做**：`fetch_wrapper.sh`、`fetch_batch.sh`、断点目录、重试/锁/通知、
其他四个数据源、其余 77 种类型、清洗/合并/入库、交易日历实现。

---

## 2. 已核实的技术事实（避免基于猜测的设计）

| 事实 | 核实方式 |
| --- | --- |
| `query_daily_history_k_AStock(date="")` 是 **baostock 0.9.4 官方方法**，签名只有 `date`（`YYYY-MM-DD`），返回全 A 股当日日 K | 下载 PyPI wheel，只读检查 `baostock/__init__.py` 与 `security/history.py` |
| `darwin-collector` 0.1.3 的 `BaostockAdapter.collect_once(method, **kwargs)` 用 `getattr(bs, method)` 直调；`pagination_mode=NONE`；`ensure_ready()` 会 `login()` 并抑制 SDK stdout | 读取 PyPI 0.1.3 wheel 与本地源码，两者一致 |
| `AdapterManager.collect(CollectRequest(source, method, params, options, credentials, policies, fake)) -> CollectResult`；`frames[0]` 或 `to_dataframe()` 得 DataFrame | 读 `manager.py` / `models.py` / `executor.py` |
| `fake=True` **仍会执行 `ensure_ready()`**（baostock 仍登录），只跳过 SDK 调用 | `executor.py: execute()` |
| `darwin-config` 0.3.3：`import`/`merge`/`mount`/`schema` 为裸关键字，`${this.x}` 文件内引用，`${root.x}` 全局引用；`merge` 源必须是 `${this.x}` 形式 | README §2/§4.3/§5.2 + 实测 |
| **文件内 `mount` 只在 `add_config()` 时生效**；`init_config(files=[...])` 会把所有文件合并到同一个挂载点（默认根），忽略文件内 `mount` | 实测：`init_config(files=["base.json","child.json"])` 得到根下的 `fetch.*`，`add_config()` 才得到 `adapter.baostock.fetch.*` |
| `import` 引入的对象可被同文件的 `merge: ${this.x}` 引用 | 实测通过 |
| `darwin-cli` 0.3.2：`CliApp.from_config(...)`, `run()` 返回 `CliResult(outcome/data/error/exit_code)`，Action 签名 `(value, ctx) -> ActionResult(values, params)` | README §3 |
| `darwin-logger` 0.1.3：`configure_logging(level=...)` + `get_logger(name)`，Python `>=3.12` | README |
| `darwin-collector` 本地是 0.1.2，PyPI 是 0.1.3；`darwin-fetcher` 依赖以 PyPI 为准 | PyPI JSON API + wheel 对比 |

> 结论：`query_daily_history_k_AStock` 不是私有方法，**可以原样作为
> `CollectRequest.method` 传给 collector**，无需自建 baostock 适配器。

---

## 3. 端到端调用链（本轮要实现的唯一链路）

```
darwin-fetch --source baostock --type stock_daily --date 2026-11-27
    │
    ├─ 1. configure_logging()                      [darwin-logger]
    ├─ 2. init_config(app.json) + add_config(fetcher.json, adapter.json, adapters/baostock.json)  [darwin-config]
    ├─ 3. CliApp.from_config(get_config("fetcher")) → app.run(argv)            [darwin-cli]
    │       └─ Action load_type_params：按 (source,type) 注入 `--date` 等动态参数
    ├─ 4. render_type_config(type_config, args)     [本地：参数规范化 + 模板渲染]
    ├─ 5. mindate / 已存在文件门禁                  [本地]
    ├─ 6. CollectRequest(source="baostock", method="query_daily_history_k_AStock",
    │                    params={"date": "2026-11-27"}, policies=...)          [darwin-collector]
    │       └─ manager.collect() → CollectResult.frames[0] (DataFrame)
    ├─ 7. 异常 → 退出码映射（0/1/2/3/4/5/6）        [本地]
    └─ 8. Writer.write() → parquet + manifest（无论成功/空/失败都写 manifest）
```

---

## 4. 最小配置集与 DSL 改写

### 4.1 文件布局（建议）

```
src/darwin_fetcher/
    config/
        app.json                      # 全局 app/log/storage 设置
        fetcher.json                  # CLI 参数定义（mount: fetcher）
        adapter.json                  # 共享 category 模板（mount: adapter）
        adapters/
            baostock.json             # 类型定义（mount: adapter.baostock）
```

配置随 wheel 分发（作为 package data），用户可在项目根用同名文件覆盖（分层加载顺序
见 §4.3）。此布局是 Q6「规范化」的具体落地：参考实现把配置散在 `fetchers/`、`adapters/`、`config/` 三处。

### 4.2 DSL 对照

| 参考 DSL（`darwin-common`） | 本应用 DSL（`darwin-config` 0.3.3） | 备注 |
| --- | --- | --- |
| `_mount: "adapter.baostock"` | `"mount": "adapter.baostock"` | 仅 `add_config()` 生效 |
| `_imports: ["../adapter.json"]` | `"import": ["../adapter.json"]` | 路径相对当前文件 |
| `_merge: "${_self.fetch.defaults.daily}"` | `"merge": "${this.fetch.defaults.daily}"` | 实测可用；`merge` 只接受 `${this.*}` |
| `${_root.storage.data_dir}` | `${root.storage.data_dir}` | 跨文件引用 |
| `${PROJECT_ROOT}` | 由 CLI `--root` 或 `Path.cwd()` 注入，**不写死在配置里** | 测试友好（tmp_path） |

### 4.3 加载顺序（关键，见 §2 实测）

```python
init_config(files=[settings_default, settings_override])  # 全局设置，mount=""
add_config(fetcher_json)                                    # 文件内 mount: fetcher
add_config(adapter_json)                                    # 文件内 mount: adapter
add_config(baostock_json)                                   # 文件内 mount: adapter.baostock
```

若用 `init_config(files=[...])` 一次性加载全部文件，文件内 `mount` 会被忽略，
`get_config("adapter.baostock.fetch.types.stock_daily")` 返回 `None`。**必须用 `add_config()`**。

### 4.4 最小配置草案

`app.json`（全局设置）：

```json
{
  "app": {"name": "darwin-fetcher", "timezone": "Asia/Shanghai"},
  "storage": {"data": "data"},
  "log": {"level": "INFO"}
}
```

`fetcher.json`（节选；静态 CLI 参数、动态 `other_args`、约束统一放在 `cli` 域）：

```json
{
  "mount": "fetcher",
  "sources": ["baostock"],
  "storage": {
    "raw_dir": "${root.storage.data}/raw",
    "done_dir": "${root.storage.data}/done/fetch"
  },
  "cli": {
    "cli_args": {
      "source": {"type": "str", "required": true},
      "type": {"type": "str", "action": "load_type_params", "depends_on": ["source"]},
      "date": {"type": "str"},
      "root": {"type": "str"},
      "overwrite": {"type": "bool"},
      "dry-run": {"type": "bool"},
      "csv": {"type": "bool"},
      "outfile": {"type": "str"},
      "manifest": {"type": "str"},
      "list-types": {"type": "bool"}
    },
    "other_args": {
      "symbol": {"type": "str"},
      "start-date": {"type": "str"},
      "end-date": {"type": "str"}
    },
    "constraints": [
      {"rule": "mutually_exclusive", "params": ["date", "list-types"]},
      {"rule": "together", "params": ["start-date", "end-date"]}
    ]
  }
}
```

> 说明：本版 `--date` 不做默认推导；基于交易日历的回退是后续工作（见 §8）。

`adapter.json`（节选；按 category 保存共享默认值）：

```json
{
  "mount": "adapter",
  "auth": {"type": "none", "required": false},
  "fetch": {
    "rate_limit": {"interval": 0},
    "defaults": {
      "daily": {"path_dir": "{source}/{type}/{date_c}", "filename": "{date_c}",
                "enabled": true, "cli_args": ["date"], "category": "daily", "exchange": "SSE"},
      "hist": {"path_dir": "{source}/{type}/{start_date_c}_{end_date_c}", "filename": "{symbol}",
               "enabled": true, "cli_args": ["symbol", "start_date", "end_date"],
               "loop": "loop_symbols_from_stock_code", "item_arg": "symbol", "category": "hist"},
      "meta": {"path_dir": "{source}/{type}/{date_c}", "filename": "{type}",
               "enabled": true, "cli_args": ["date"], "category": "meta"},
      "single": {"path_dir": "{source}/{type}/{date_c}", "filename": "{symbol}",
                 "enabled": true, "cli_args": ["date", "symbol"],
                 "loop": "loop_symbols_from_stock_code", "item_arg": "symbol", "category": "single"}
    }
  }
}
```

类型命名遵循 `类型 + data + region + cat + minute`：`stock` / `etf`，可选 data（`adj`、`index`），
可选 region（`us`、`hk`），category（`daily`、`hist`、`single`、`meta`），可选分钟后缀（`5m`）。
例如 `stock_adj_daily`、`stock_code_meta`。baostock 只有 A 股，故省略 region；
`stock_calendar` 不迁移，由 `darwin-calendar` 提供。

`adapters/baostock.json`（节选；已配置 10 种类型，`stock_calendar` 暂缓由 `darwin-calendar` 提供）：

```json
{
  "mount": "adapter.baostock",
  "import": ["../adapter.json"],
  "fetch": {
    "rate_limit": {"interval": 6},
    "types": {
      "stock_daily": {
        "merge": "${this.fetch.defaults.daily}",
        "method": "query_daily_history_k_AStock",
        "kwargs": {"date": "{date}"}
      },
      "stock_hist": {
        "merge": "${this.fetch.defaults.hist}",
        "method": "query_history_k_data_plus",
        "loop": "loop_symbols_from_stock_code_no_bj",
        "kwargs": {"code": "{symbol}", "start_date": "{start_date}",
                   "end_date": "{end_date}", "frequency": "d", "adjustflag": "3"}
      }
    }
  }
}
```

按作用域拆分：采集阶段参数在 `fetcher.json`，category 默认值在 `adapter.json`，
数据源特有方法与覆盖在 `adapters/baostock.json`。`loop` 目前只是声明，
未来的批量层负责展开 symbol；当前单任务 CLI 一次只接受一个显式 `--symbol`。

> `app.name`、`app.timezone`、`log.level`、`daily.category` / `daily.exchange` 放在各自作用域，
> 但当前采集链路尚未读取，属于后续阶段预留。

---

## 5. CLI 层设计（`darwin-cli`）

参数沿用采集阶段契约，实现使用 `darwin-cli`：

| 参数 | 来源 | 处理方式 |
| --- | --- | --- |
| `source` / `type` | 静态 `cli_args` | `type` 带 `load_type_params` Action + `depends_on=["source"]` |
| `date` | 由 `load_type_params` 按 category 注入 | Action `expand_date_to_range`（第一阶段建议改为必填，见 §8） |
| `overwrite` / `dry-run` / `csv` / `outfile` / `manifest` / `list-types` | 静态 | 无 Action |

Action 实现要点：

- `load_type_params(value, ctx)`：从 `ctx` 读 `source`、`type`；
  取 `get_config(f"adapter.{source}.fetch.types.{type}")`；检查 `enabled`；
  按 `type_config["cli_args"]` 从 `fetcher.other_args` 取出 Param 定义，
  返回 `ActionResult(params=[...])`。
  **API 差异**：参考实现的 Action 第二参数是 `current_args: Dict`（`current_args["source"].value`），
  `darwin-cli` 是 `ctx`（需要确认读取方式，见 §10 待确认 D3）。
- `print_types`：输出供后续 shell 层消费的机器行格式（本轮可先只打印人读表，
  机器行留到 `fetch_wrapper.sh` 阶段）。
- 用 `constraints` 表达 `date`/`year` 互斥，替代手写校验。

入口采用 console script `darwin-fetch`（用户 Q4 的顺序要求见开发计划），
同时提供一个薄的 `darwin_fetcher.cli:main` 供 console script 使用——**是否两者都要，待确认（D4）**。

---

## 6. 采集与结果层设计

### 6.1 参数规范化（顺序有语义）

1. `normalize_dates_in_params`：日期 → `YYYY-MM-DD`
2. `ensure_year_month_in_params`：派生 `year`/`month`
3. `compact_dates_in_params`：追加 `date_c`/`year_c` 等紧凑格式
4. 注入 `options.interval_ms`（仅当配置未给；由 rate_limit 配置换算）
5. 模板渲染 `kwargs`（`{date}` → 实际值）
6. `log_unrendered`：残留占位符 → 配置错误（退出码 2）

> 本轮只有 `stock_daily`，实际只用到 `date`/`year`/`date_c`，但保留完整顺序以免后续重构。

### 6.2 `CollectRequest` 构造

```python
CollectRequest(
    source="baostock",
    method="query_daily_history_k_AStock",
    params={"date": "2026-11-27"},
    options={},                       # baostock 无分页/切片
    credentials=None,                 # baostock 无需 token
    policies=Policies(
        rate_limit=RateLimitPolicy(interval_ms=6000),   # interval=6s
    ),
    fake=False,
)
```

`manager.collect(request)` → `CollectResult`：

- 正常：`result.frames[0]` 是 DataFrame（baostock `pagination_mode=NONE`，单次调用）
- 空数据：`frames[0]` 是空 DataFrame → **视为成功**，`empty=True`，退出码 0
- dry-run（映射为 `CollectRequest.fake=True`）：`frames[0]` 为空 DataFrame，但**仍会登录 baostock**（见 §2）

### 6.3 异常 → 退出码映射（采集阶段协议）

| collector 异常 | 退出码 | 说明 |
| --- | --- | --- |
| 无异常 | 0 | 含空结果（`empty=True`） |
| `AdapterRateLimitError` / `AdapterNetworkError` | 3 | 可重试（shell 层后续处理） |
| `AdapterAuthError` | 4 | 本源不会发生（无 token），保留映射 |
| `AdapterDataError` | 1 | 含 SDK 方法不存在、查询失败、数据异常 |
| `AdapterNotRegisteredError` / `MethodNotSupportedError` / 配置渲染失败 | 2 | 配置错误 |
| 文件已存在且非 overwrite | 6 | 预检查阶段 |
| `mindate` 不达标 | 5 | 本轮 stock_daily 无 mindate，保留逻辑 |
| `KeyboardInterrupt` | 130 | — |

### 6.4 `Writer`（本地薄实现，无 `darwin-common` 可用）

- parquet：用 `pandas.DataFrame.to_parquet(path, compression="zstd", index=False)`，
  走 `<path>.tmp.<pid>` → `rename` 原子写；失败清理临时文件。
- manifest：默认 `<parquet>.meta.json`，`--manifest` 可覆盖；成功/空/失败都写。
- manifest 字段：**沿用扁平契约**（`run_id`/`status`/`exit_code`/`rows`/`columns`/
  `data_path`/`data_hash`/`data_size_bytes`/`started_at`/`finished_at`/
  `duration_seconds`/`error`），`data_path` 为相对 root 的 POSIX 路径。
  规范化调整见 §9。
- 跳过场景（文件已存在）：从 parquet 重读 rows/columns/hash/size（pyarrow 优先）。
- `--dry-run`（映射为 `CollectRequest.fake=True`）：不写磁盘。

---

## 7. 目标路径示例

```
root/
  data/raw/baostock/stock_daily/20261127/20261127.parquet
  data/raw/baostock/stock_daily/20261127/20261127.parquet.meta.json   # 默认 manifest
```

其中 `path_dir = "baostock/stock_daily/20261127"`、`filename = "20261127"` 来自配置模板，
`root` 由 CLI `--root` 或 `Path.cwd()` 决定（见 §9）。

---

## 8. 交易日历（Q3，单独讨论）

**为什么它仍会出现在 stock_daily 链路里**：参考实现的 `--date` Action 在没有值时调用
`get_last_trading_day()`，该函数依赖 `exchange_calendars` + 静态 CSV，并有一个业务规则
「UTC 收盘 + 3 小时后才算今日数据就绪」。这不是通用日期工具，`darwin-shell` 明确排除。

**状态更新（2026-11-29）**：交易日历已独立为 `darwin-calendar` 0.1.0 并发布到 PyPI。
该库提供 `get_last_trading_day`（`cutoff_hours` 参数化，默认 3.0，`now` 可注入）、
`is_trading_day`、`previous_trading_days`、`trading_days_in_range`、`next_trading_day`
等函数；显式 `start="1990-12-19"` 覆盖全部历史区间，无需随包分发静态 CSV。
因此原方案 B/C 已被新库取代，本项目无需重建日历能力。

**四项方案（更新后）**：

| 方案 | 做法 | 优点 | 代价 |
| --- | --- | --- | --- |
| A. 显式日期 | `--date` 必填；无值 → 退出码 2 | 零日历依赖，冒烟确定性最高 | 调用方必须知道交易日 |
| B. 最小日历 | 本项目内移植 `get_last_trading_day` | 保留自动取最近交易日 | 已被 `darwin-calendar` 取代，属重复建设 |
| C. 原样移植 | `exchange_calendars` + 静态 CSV + 全部日期工具 | 行为与参考实现完全一致 | 819 行 + 数据文件，偏重且重复 |
| **D. 依赖 darwin-calendar（推荐）** | `--date` 缺省时调用 `darwin_calendar.get_trade_date()`；库负责日历判断 | 复用已发布库，单一事实来源；3h 就绪规则可配置 | 新增一个依赖（PyPI 已有 0.1.0） |

**建议**：采用 **D**；但本轮冒烟仍显式传 `--date 2026-11-27`，避免默认推导带来的不确定性。
`darwin-cli` 的日期 Action 委托 `darwin_calendar.get_trade_date()`，仅在 `--date` 缺省时触发。

**需要你拍板**：选 D（依赖 `darwin-calendar`）还是维持 A（本轮显式日期、暂不接库）？

---

## 9. 目录布局规范化（Q6，需要你拍板）

参考实现的历史包袱（从梳理文档与 shell 层观察）：

1. `manifest` 双轨：Python 写 `data/raw/.../<name>.meta.json`，shell 写
   `data/done/fetch/<src>/<type>/<date_c>/<name>.json`，两套内容近似但不同步。
2. `data_path` 相对 `PROJECT_ROOT`（全局隐含变量），测试与多项目并存时脆弱。
3. 配置散落三处（`config/`、`fetchers/`、`adapters/`），`_mount`/`_imports` 让路径难追踪。
4. 退出码 5 同时表示「源不支持」与「mindate 跳过」，语义重叠。
5. `--outfile` 覆盖路径时，manifest 默认仍按 outfile 位置生成，容易与断点目录脱节。

**建议的规范化调整（本轮只落地 1、2、3）**：

| # | 调整 | 理由 |
| --- | --- | --- |
| N1 | 配置集中到 `src/darwin_fetcher/config/`，随 wheel 分发；用户覆盖用 `add_config()` 分层 | 路径可追踪、可测试 |
| N2 | 用显式 `--root`（默认 `Path.cwd()`）替代隐含 `PROJECT_ROOT` | 测试可用 `tmp_path`，多项目隔离 |
| N3 | manifest 字段**沿用参考实现的名称**，但新增 `schema_version` 字段（`"1"`） | 未来演进有锚点；现有 reader 忽略新字段即可 |
| N4（后续 shell 阶段） | 统一 manifest 落点：Python 只写真实路径，shell 写 done 目录时复制/引用 | 消除双轨；需与 `fetch_wrapper.sh` 同步设计 |
| N5（后续） | 退出码 5 拆成 5（skip）与 8（unsupported）或明确文档化 | 需同步两层，风险高，放到第 5 步 |

**需要你拍板**：N1–N3 是否照此执行？N4/N5 是否同意延后？

---

## 10. 测试计划（本轮）

| 层 | 内容 | 是否联网 |
| --- | --- | --- |
| 单测 | 配置加载与 `add_config` 挂载、DSL 渲染、参数规范化顺序、`CollectRequest` 构造、异常→退出码、Writer 原子写与 manifest 字段 | 否（fake adapter） |
| 集成 | `darwin-fetch --dry-run --source baostock --type stock_daily --date 2026-11-27`：不写磁盘、返回 0 | 否（但注意 collector fake 仍 login） |
| 冒烟 | 真实 `--date 2026-11-27` 抓取，断言 parquet 存在、行数 > 0、manifest 状态为 success | 是，单独标记 `@pytest.mark.live` |

> `CollectRequest.fake=True` 仍登录的问题：若离线测试也要求零网络，需在测试里注入自定义 fake adapter
> 注册到 `AdapterManager`，而不是用 `CollectRequest(fake=True)`。是否引入该测试替身，待确认（D5）。

---

## 11. 待确认清单

| 编号 | 问题 | 我的建议 |
| --- | --- | --- |
| **D1** | 配置是否随 wheel 分发？用户覆盖文件的路径与优先级如何定？ | 随 wheel 分发；用户覆盖在 `./config/`，后加载、高优先级 |
| **D2** | `--root` 是否作为显式参数引入（替代 `PROJECT_ROOT`）？ | 是，默认 `Path.cwd()` |
| **D3** | ~~Action 的 `ctx` 如何读参数？~~ **已确认**：无 `ctx` 对象，Action 签名为 `(value, current_args: Dict[str, ParamInfo])`，读值用 `current_args[name].value`，来源判断用 `.from_source`（cli/default/action） | 无需再确认 |
| **D4** | 入口只要 `scripts/fetch.py`，还是同时提供 console script？ | 两者都提供，薄封装 |
| **D5** | 离线测试是否引入自定义 fake adapter（避免 collector fake 仍登录）？ | 是 |
| **D6** | 交易日历方案 A/B/C/D？ | **D**（依赖已发布的 `darwin-calendar` 0.1.0；本轮冒烟仍显式 `--date`） |
| **D7** | 布局规范化 N1–N3 是否照准？N4/N5 延后是否同意？ | 是 |
| **D8** | 冒烟测试日期用 `2026-11-27` 是否可接受？ | 是（也可用你指定的交易日） |

---

## 12. 决策记录（来自用户本轮答复）

- Q1 只做 fetch 阶段，先跑通 baostock 一种数据。
- Q2 只迁移所需配置，用 `darwin-config` DSL 改写。
- Q3 交易日历单独讨论。
- Q4 先 `scripts/fetch.py`，再 `fetch_wrapper.sh`，再 `fetch_batch.sh`。
- Q5 是：baostock stock_daily 冒烟，SDK 交给 `darwin-collector`。
- Q6 布局经过规范化，不照搬参考实现。
- Python `>=3.12`。

### 2026-11-29 补充决议

- D3 已核实：`darwin-cli` 0.3.1 的 Action 签名为 `(value, current_args: Dict[str, ParamInfo])`，
  无 `ctx` 对象；读值用 `current_args[name].value`，来源判断用 `.from_source`。
  `ActionResult(values=...)` 的 dict 会合并进 current_args。
- D6 因 `darwin-calendar` 0.1.0 已发布而更新：推荐方案 D（依赖该库），
  待用户最终确认。原 A/B/C 的取舍见 §8。

### 2026-11-29 架构定稿（详见 [项目结构与决策](project-structure.cn.md)）

- **构建后端统一为 `uv_build`**（与兄弟库一致）。硬约束：wheel 只打包 module root
  下的文件，因此根目录 `config/` 与 `scripts/` 无法随 wheel 分发。
- **单一配置树**：`src/darwin_fetcher/config/`，adapter 声明放其中；用户覆盖通过
  `add_config()` 分层加载，不设仓库内第二棵配置树。
- **脚本迁入包内**：`src/darwin_fetcher/share/`（`fetch_wrapper.sh`、`fetch_batch.sh`、`lib/*.sh`），
  与 `darwin-shell/share` 同范式；入口用 `[project.scripts]` console script。
- **src layout**：`src/darwin_fetcher/`，不设根目录 `darwin_fetcher/`。
- **Python adapter 层删除**：SDK 适配由 `darwin-collector` 提供，日历由 `darwin-calendar` 提供。
- **发布**：PyPI Trusted Publishing；GitHub 空仓库 `darwinalpha/darwin-fetcher` 已存在。
