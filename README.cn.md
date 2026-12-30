# darwin-fetcher

[English](README.md)

数据管道的**采集（fetch）阶段**应用：三层 shell/python 链路把各数据源的原始数据采集为
parquet + manifest，并用四前缀断点文件支持断点续跑与失败重试。设计参考 `darwin-fetch`，
依赖 PyPI 上已发布的 `darwin-*` 库（ collector / cli / config / logger / calendar / symbols / shell ），
以及系统 PATH 上的 `jq`（批量检查点读写；可用 `DARWIN_SH_TOOL_JQ` 覆盖，仓库不再附带二进制）。

> **状态：fetch 阶段已收口。** 8 个数据源、50 种 type（40 启用 / 10 禁用）配置完成；
> 三层批量链路、断点契约、展开/执行解耦、done 出口事件均已落地并通过真实小批量验证。
> 权威决策与进度见 [HANDOFF.md](docs/HANDOFF.md) 第 10 节（D12–D25）。

---

## 范围

| 范围内 | 范围外 |
| --- | --- |
| 单任务 CLI（`darwin-fetch` / `darwin-clean` / `darwin-select`）：认证、限流、采集、清洗、select、derive、写 parquet + manifest | 入库阶段 |
| 配置驱动的类型注册表（8 源 / 50 type，per-source JSON + merge DSL）与 clean.d 契约 | 数据库模型 / 迁移 |
| 三层批量链路（fetch / clean / select / derive 各有独立 batch + wrapper）：shell 编排 → wrapper 断点/新鲜度 → python 单元 | 下游阶段的调度（出口只投递事件） |
| 四前缀断点契约（`done./empty./fail./skip.`）、纯 hash 新鲜度、退出码协议 | 为其他项目写配置文件 |

fetch 与 clean 的出口都只投递事件：clean 由 `scripts/utils/clean_consumer.sh`（drain-once 消费者）或
`clean_batch.sh`（对账兜底）触发；select 与 derive 是两个独立阶段，各有自己的 batch 脚本：
`scripts/select_batch.sh` + `scripts/select_wrapper.sh`（多源合并），
`scripts/derive_batch.sh` + `scripts/derive_wrapper.sh`（公式派生）。两者共用 `darwin-select`
引擎，由类型的 derive 契约自动路由。

---

## 架构（三层）

```
fetch_batch.sh        编排层：全局匹配 (source,type) → 按源分组并行、源内串行 → 汇总
  └─ fetch_wrapper.sh wrapper 层：四前缀断点判定/写入（唯一写入方）、exit 6 幂等补录、调 CLI
       └─ darwin-fetch python 层：单任务采集 → parquet + manifest → 退出码（无状态）
```

- **断点归属**：python 只写 manifest，不碰 `data/done`（D19）；wrapper 依据 manifest
  写 `done./empty./fail./skip.`，可从 raw/manifest 语义重建。
- **manifest vs done**：manifest 只记 fetch 事实（参数、行数、hash、状态，无路径字段——
  靠与 parquet 同目录同名推导，迁移免改）；done 记批次场景（路径、hash 快照、wrapper
  argv、`rebuilt` 标记）（D23）。
- **展开与执行解耦**：`batch.sh` 纯输出任务列表（不落盘/不执行），`worker.sh` 封装统一
  执行器（darwin-shell `dsh::process::parallel`，fetch 组 `max-parallel=1` 保源内串行）（D24）。
- **阶段常驻 worker**：clean/select/derive 批处理每批启动一个 `worker_server` 常驻进程
  （handler `darwin_fetcher.worker_stages:handle`），把约 2.5s 的 `pandas`/`duckdb` 导入成本
  从每单元一次摊薄到每批一次；handler 复用与 CLI 相同的 `run_clean`/`run_select`，输出与
  `data_hash` 完全一致。`--no-worker` 可退回一次性 CLI；`--worker-max-units` /
  `--worker-max-age` 控制进程自动回收。四个阶段（含 fetch）统一复用
  `scripts/lib/worker.sh` 的 `dfx::worker::start_stage`/`stop_stage` 管理生命周期；fetch
  另传 `darwin_fetcher.worker:shutdown` 作为退出钩子回收 SDK 会话。
- **出口事件**：wrapper 仅在成功写 `done.` 后（含 exit 6 补录）向队列投递事件，其他场景
  都不投；只有生产者，暂无消费者（D25）。
- **配置驱动与职责单一**：交易所日历从 clean 契约的 `exchange` 读取（不写死 `SSE`），
  `derive` 的首行丢弃按 `lag > 0` 依赖动态判定（不写死 `close_prev`）；
  `selector.py` 只做 select 多源合并与路由，derive 编排在 `derive.py::run_derive_unit`，
  select/derive 共用的等价比较/排序/路径渲染收敛到 `equivalence.py`（无模块级全局状态）。
- **检查点零冷启动**：`done.sh` / `clean_done.sh` / `stage_done.sh` 统一用 jq（系统 PATH，
  可用 `DARWIN_SH_TOOL_JQ` 覆盖）原子写记录、统计 outputs 行数，`stage_done.sh` 是
  select/derive 的共用层。jq 是运行前置依赖，不再随仓库附带二进制。

权威断点契约见 [done-contract.cn.md](docs/done-contract.cn.md)，批量用法见
[batch-guide.cn.md](docs/batch-guide.cn.md)，环境与验证命令见 [HANDOFF.md](docs/HANDOFF.md) 第 8 节。

---

## 用法

```bash
# 列出某源支持的类型
darwin-fetch --source baostock --list-types

# 单任务：某日全 A 股日线
darwin-fetch --source baostock --type stock_daily --date 2026-11-27 --root /data

# 单任务：hist 类型逐 symbol（由编排层展开，此处手工指定）
darwin-fetch --source tushare --type stock_hist --symbol 600000.SH \
  --start-date 2026-01-01 --end-date 2026-01-31 --root /data

# 在 clone 的仓库中免安装运行
python -m darwin_fetcher.share.fetch --source baostock --type stock_daily --date 2026-11-27
```

批量链路（推荐入口）：

```bash
# 展开为任务列表（离线、无磁盘副作用），用于审阅
bash scripts/fetch_batch.sh --start-date 2026-11-25 --end-date 2026-11-27 --root /data --print-tasks

# 全量批量（匹配所有启用 (source,type)，按源并行、源内串行）
bash scripts/fetch_batch.sh --start-date 2026-11-25 --end-date 2026-11-27 --root /data

# 过滤器（逗号分隔）
bash scripts/fetch_batch.sh --source ftshare,tushare --types stock_snapshot,stock_daily \
  --start-date 2026-11-25 --end-date 2026-11-27 --root /data

# hist 类型：--symbols auto 从 darwin-symbols 取清单
bash scripts/fetch_batch.sh --source tushare --types stock_hist \
  --start-date 2026-12-01 --end-date 2026-12-31 --symbols auto --root /data
```

产物：日线 `<root>/data/raw/<source>/<type>/<YYYYMMDD>/<YYYYMMDD>.parquet`，hist 按
`<起>-<止>/<symbol>.parquet`；每份 parquet 旁有同名 `.meta.json` manifest。断点在
`<root>/data/done/fetch/<source>/<type>/<date_key>/`。

**fetch 默认带 clean**：`fetch_batch.sh` 默认设置 `DFX_EVENT_QUEUE_DIR=$ROOT/data/queue/fetch-done`
并在每个成功单元后调用 `utils/clean_consumer.sh`（drain-once），因此一批命令同时完成抓取与清洗，
无需另跑 `clean_batch.sh`。显式设 `DFX_EVENT_QUEUE_DIR` 可改投到共享 spool；`--no-clean`（或
`--dry-run`）恢复纯抓取：不投事件、不跑消费者，`clean_batch.sh` 仍作兜底对账。
消费者启动时会回收超过 `DFX_QUEUE_LEASE_MINUTES`（默认 15 分钟）的陈旧 lease：
崩溃消费者遗留的 job 退回 pending 重洗，仍在处理的租约不会被抢。

**业务日志**：入口脚本（batch / wrapper / consumer）写分级日志（`[INFO]`/`[WARNING]`/`[ERROR]`）
到 stderr，并追加到 `$DFX_RUN_DIR/logs/<组件>.log`（默认 `<项目>/run/logs`；可用
`DFX_LOG_FILE` / `DARWIN_SH_LOG_FILE` / `DARWIN_SH_LOG_DIR` 覆盖；`--stderr-only`
关闭落盘）。Python 侧（`darwin-fetch` / `darwin-clean`）同样接入分级日志，并**与 shell
共用同一个文件**（wrapped 运行时 `DFX_LOG_FILE` 指向批次日志，`DFX_LOG_LEVEL` 控制级别），
因此一份 `run/logs/fetch-batch.log` 可串起完整链路：batch → wrapper → fetch → 事件 →
clean wrapper → clean → 消费者 → SUMMARY。日志只写 stderr 与文件，stdout 仅保留
`WRAPPER_RESULT` 等机器可读契约；`--print-tasks` 等纯路径不落盘。

**运行时目录**：`<项目>/run/logs/` 存业务日志，`<项目>/run/tmp/` 是**唯一**允许放临时测试目录
的位置。`run/` 已 gitignore；`DFX_RUN_DIR`（以及配套的 `DFX_RUN_TMP`）可让测试指向隔离沙箱。
不再向 `data/logs` 写入任何内容。

### 数据源与类型（40 启用 / 10 禁用）

| 源 | 启用类型 | 说明 |
| --- | --- | --- |
| **tushare** | stock_daily / hist / adj_daily / adj_hist、stock_fundamentals_daily / hist、stock_index_daily / basic_daily / basic_hist、stock_limit_daily / hist、stock_market_daily / hist、stock_suspend_daily / hist、gold_daily / hist | 17 种，A 股主源；指数代码来自 `darwin-symbols`（D21） |
| **baostock** | stock_daily / hist / adj_daily / adj_hist、stock_hist_5m、stock_index_hist / single、etf_daily | 8 种；code_meta / stock_single_5m 已删除 |
| **ohlcvault** | stock_hk_daily / hist | 港股主源（D12） |
| **ftshare** | stock_snapshot、etf_hist / etf_adj_hist、stock_index_global_hist / single、stock_em_flow_daily、stock_em_market_flow_daily、stock_em_boards_meta / stock_em_board_members_meta | 9 种；A 股快照 + ETF + 全球指数 + 东财资金流/板块 |
| **zzshare** | stock_finance_pit_daily、stock_valuation_daily、stock_uplimit_daily / stock_uplimit_reason_daily、stock_lhb_daily、stock_plate_rank_daily、stock_sentiment_hist、stock_ths_boards_meta / stock_ths_board_members_meta | 9 种；同花顺板块、涨停池、龙虎榜、估值 |
| **fuyao** | stock_finance_income_hist / stock_finance_balance_hist / stock_finance_cashflow_hist、stock_adj_event_hist、stock_hot_daily | 5 种；同花顺财报（20 财年）+ 复权事件 + 热榜 |
| **finzdata** | stock_us_adj_daily / profile / fundamentals / valuation | 美股复权与画像；复权优先走 MCP（D14） |
| **massive** | stock_us_daily / hist | 美股原始日线主源（grouped 一次取全市场） |
| **yfinance** | stock_us_hist / info / actions / financials | 美股补充（逐 symbol）；1m 禁用 |
| **tickflow** | （全部禁用，4 种） | 1m/5m 回测数据，启用时再开 |

主备优先级（D15）：A 股 `tushare > baostock > ohlcvault > tickflow > ftshare`；港股
`ohlcvault > tickflow`；美股 `massive > yfinance > finzdata`。主备只在 select 阶段裁决，
下载层全部抓取（D13）。命名规范见 [HANDOFF 10.4](docs/HANDOFF.md)。

### clean 阶段（清洗）

fetch 的 `done.` 产物可清洗为契约化标准表（引擎为 `darwin-cleaner`，契约在
`config/clean.d/`，映射在各源 `adapters/{src}_clean.json`）。新鲜度由
**纯 hash** 判定：raw 重抓会触发重洗；契约/规则变更**不会**自动使既有产物
失效——用 `clean_batch.sh --all` 或 `--overwrite` 手动重驱动。无 mtime 参与。
fetch 成功但回复 0 行时，清洗产出 0 行 parquet，断点记 `empty.`（预期状态
而非故障；empty 单元是否重试由下游逻辑决定）。

```bash
# 通常无需手动清洗：fetch_batch.sh 默认在抓取后经消费者逐单元清洗（见上）
# 批量对账（默认只洗过期/未洗的；--all 全量重洗）
scripts/clean_batch.sh [--source baostock] [--date 20261127] [--all] [--print-tasks]

# 手动清洗一个 fetch done 单元
scripts/clean_wrapper.sh --fetch-done data/done/fetch/baostock/stock_daily/20261127/done.20261127.json

# 手动跑消费者：drain-once，lease fetch-done 事件队列，逐单元清洗，队列空即退出
# 可选 DFX_QUEUE_LEASE_MINUTES=15 调整陈旧租约回收阈值（最小值 1）
scripts/utils/clean_consumer.sh --queue "${DFX_EVENT_QUEUE_DIR:-data/queue/fetch-done}"
```

产物：`<root>/data/clean/<clean_type>/<source>/<date_key>/<filename>.parquet`
（对齐 old-fetch：clean_type 顶层主键，select 层去源视图）；clean 断点在
`<root>/data/done/clean/<source>/<type>/<date_key>/`。clean 完成（`done.`）后向
`DFX_CLEAN_EVENT_QUEUE_DIR`（独立队列，未设即关闭）投递 `event_kind=clean` 事件。
batch 与消费者并发安全：后到者经新鲜度门跳过，无需锁。新鲜度两级判定：
`find -mtime` 统计扫描选待洗单元，wrapper 以纯 hash 终裁（详见
batch-guide 8.2）。clean 事件由 `scripts/utils/clean_event_consumer.sh`（drain-once）消费，
维护 `data/done/clean/_watermark/{clean_type}/{source}.json` 水位索引，
下游查进度免扫描。契约已从 old-fetch 全量迁移（30 个 clean type +
`stk_base`/`stk_meta` 两个共享基座），映射覆盖 baostock/tushare/ftshare/
ohlcvault/tickflow；US 三源（massive/finzdata/yfinance）契约待建。
详见 [batch-guide 第 8 节](docs/batch-guide.cn.md)。

### 凭据

运行时从环境变量读取，绝不打印；逗号分隔多 key 由 `darwin-collector` 的 key pool 在限流/认证
失败时轮转：

```bash
export TUSHARE_TOKEN="..."
export MASSIVE_API_KEY="..."
export FINZDATA_API_KEY="key1,key2,key3"   # 可选：多 key 轮转
```

测试：`.venv/Scripts/python.exe -m pytest -m "not live" -q`（离线，543 项）与
`.venv/Scripts/python.exe -m pytest -m live`（真实下载，1 项）；合计 544 项。
Windows 下集成测试须用 `--basetemp=run/tmp/<name>` 规避宿主 safe-delete 阈值。

---

## 文档

- [HANDOFF（权威决策与进度）](docs/HANDOFF.md) · 第 10 节 D12–D25
- [三层批量链路指南](docs/batch-guide.cn.md) · [English](docs/batch-guide.md)
- [数据源适配器总览](docs/adapters.md)（十个源：凭证、翻页模式、踩坑）
- [断点契约](docs/done-contract.cn.md) · [English](docs/done-contract.md)
- [项目结构](docs/project-structure.cn.md) · [开发计划（历史草案）](docs/development-plan.cn.md)
- [参考实现梳理（历史）](docs/darwin-fetch-walkthrough.cn.md)

---

## 规范

- 全程 UTF-8 + LF（`.gitattributes`、`.editorconfig`，并有测试断言）。
- 双语文档与注释；公开 API 写 docstring。
- 快速、独立的单元测试；联网测试 opt-in。
- 带上下文的类型化异常；退出码协议集中文档化；决策记入 HANDOFF。
- 密钥不进代码；凭证由调用方注入。

---

## 许可

MIT。见 [LICENSE](LICENSE)。
