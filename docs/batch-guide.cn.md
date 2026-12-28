# 三层批量链路使用指南（fetch 三层）

> shell 编排 → wrapper 断点/重试 → python 单任务。权威断点契约见
> [done-contract.cn.md](done-contract.cn.md)；决策记录见 `docs/HANDOFF.md`
> 第 10 节（D12/D16/D19/D20）。英文版：[batch-guide.md](batch-guide.md)。

## 1. 三层职责

```
fetch_batch.sh        编排层：全局匹配 (source, type)，按源分组并行、源内串行，汇总统计
  └─ fetch_wrapper.sh wrapper 层：断点判定/写入（唯一写入方），调用 python CLI
       └─ darwin-fetch python 层：单任务采集 → parquet + manifest → 退出码（无状态，不碰 data/done）
```

| 层 | 职责 | 不做什么 |
|---|---|---|
| 编排 `scripts/fetch_batch.sh` | (source, type) 匹配、交易日展开（darwin-calendar）、symbol 清单（darwin-symbols）、按源分组并行、结果聚合 | 不读写断点内容、不懂 manifest |
| wrapper `scripts/fetch_wrapper.sh` | 断点四前缀判定与写入（互斥）、exit 6 幂等补录、调用 python | 不做循环/并发、不懂采集 |
| python `darwin-fetch` | 认证、限流、采集、落盘 parquet+manifest | 不读不写 `data/done`（D19） |

## 2. 快速上手

```bash
# 单单元（调试用）：日线截面
bash scripts/fetch_wrapper.sh --source baostock --type stock_daily --date 2026-11-27 --root /data

# 单单元：hist 类型（按 symbol + 区间）
bash scripts/fetch_wrapper.sh --source tushare --type stock_hist \
    --symbol 600000.SH --start-date 2026-01-01 --end-date 2026-01-31 --root /data

# 重跑一个已完成单元：读取 done 记录里的 cmd 原样重放（自动加 --overwrite）
bash scripts/fetch_wrapper.sh --run data/done/fetch/baostock/stock_daily/20261127/done.20261127.json \
    --root /data
# 同样适用于 clean/select/derive wrapper：
bash scripts/clean_wrapper.sh --run data/done/clean/baostock/stock_daily/20261127/done.20261127.json --root /data

# 批量：一条命令匹配所有启用的类型（跨源；按源并行、源内串行）
bash scripts/fetch_batch.sh --start-date 2026-11-25 --end-date 2026-11-27 --root /data

# 批量：过滤器缩小范围（--source/--no-source/--types/--no-types，逗号分隔）
bash scripts/fetch_batch.sh --source ftshare,tushare --types stock_snapshot,stock_daily \
    --start-date 2026-11-25 --end-date 2026-11-27 --root /data

# 批量：hist 类型（--symbols auto 从 darwin-symbols 取清单）
bash scripts/fetch_batch.sh --source tushare --types stock_hist,stock_adj_hist \
    --start-date 2026-12-01 --end-date 2026-12-31 --symbols auto --root /data
```

环境变量：`DARWIN_FETCHER_PYTHON`（解释器）、`DARWIN_FETCHER_BIN`
（CLI 调用方式，默认自动找 `darwin-fetch`，回退 `python -m darwin_fetcher.share.fetch`）、
`DARWIN_FETCHER_DONE_DIR`（默认 `data/done/fetch`）、`DARWIN_FETCHER_JOBS`、
`DARWIN_FETCHER_CALENDAR`（显式日历覆盖，默认按 type 区域自动推导）。

> 前提：`darwin-fetch` / `darwin-clean` 必须能被解析到（`pyproject.toml` 的
> `[project.scripts]`）。**装了代码却没重装包时，venv 里的 `.exe` 仍指向旧入口**，
> 表现为 `ModuleNotFoundError: No module named 'darwin_fetcher.cli'` 和
> `cannot resolve clean mapping`——改完入口点记得 `pip install -e . --no-deps`。
> venv 未激活时回退分支会用系统 `python`，同样 import 失败；先
> `export PATH="<repo>/.venv/Scripts:$PATH"`，或直接给
> `DARWIN_FETCHER_BIN` / `DARWIN_FETCHER_PYTHON`。

## 3. 并行模型（对齐 old-fetch）

- **匹配**：先枚举配置矩阵里全部启用的 `(source, type)`，再用
  `--source S1,S2` / `--no-source` / `--types t1,t2` / `--no-types` 过滤；
  不给过滤器就是全量。
- **源间并行**：每个 source 一个后台组进程，`--jobs N` 是并行组数上限。
- **源内串行**：同一 source 的单元逐个跑（一次只有一个 wrapper/CLI 进程），
  因此 python 侧的 `rate_limit.interval` 天然有效——这是与"单元并行"方案
  的关键差异：并行会放大请求速率 N 倍，串行则完全尊重源配额。实现上每个
  源组都经统一执行器 `dfx::worker::run`（darwin-shell `process::parallel`）
  以 `max-parallel=1` 运行；未来 clean 组复用同一执行器只调 `max`。
- **展开与执行解耦（D24）**：`dfx::batch::expand` 是纯函数——只向 stdout
  写 `task_id|source|type|args`，不落盘、不执行。`--print-tasks` 可直接查看
  任务列表（不会抓数据），便于离线核对过滤与日历展开是否正确。
- 日期/symbol 展开规则见下表；循环类型缺 `--symbols` 时报错退出（exit 2）。
- **批量执行（可选）**：`--fetch-batch` 把同一个日期的所有 symbol 交给**一个**
  `darwin-fetch --fetch-batch` 进程处理（协议 `id|type|date|symbol` →
  `id|exit_code|data_rel|...`），记录仍由 `dfx::done::commit_unit` 写，与默认路径
  逐字节一致。收益来自把 pandas 导入与适配器登录摊到整批（实测 5 个单元
  48.7s → 24.1s）。不加该旗标时行为与之前完全相同。

## 4. 单元展开规则（编排层）

| 类型形态 | 单元粒度 | 日期来源 | symbol 来源 |
|---|---|---|---|
| 截面（配置无 `loop` 键） | 1 类型 × 1 交易日 | `trading_days_in_range(start, end, calendar)` | 不需要 |
| loop 型（配置带 `loop` 键） | 1 类型 × 1 symbol × 1 区间（hist）/ 1 日（single） | hist：`--start-date/--end-date` **原样**作为一个 date_key（`S_E`），不按交易日拆；single：单日 | `--symbols auto`（loop 值作为 darwin-handler 引用分发到 loop handler，region 按 type 名前缀 cn/hk/us 推导；空 loop 用默认 auto 股票清单，`no_bj` 等函数过滤或切换 universe）/ 文件 / 逗号清单 |

日历按 type 区域自动推导：cn→SSE、hk→HKEX、us→NYSE、global→WEEKEND
（全球指数横跨 13 个市场，无单一交易日历，只按周六周日休市展开每个工作日，
`--calendar` 或 `DARWIN_FETCHER_CALENDAR` 可覆盖）。显式 `--date` 指到
非交易日时默认跳过（`--skip-non-trading-day` 默认开启，
`--no-skip-non-trading-day` 反向关闭；未知日历不会误判，只有日历明确
回答非交易日才跳——yfinance 的 `gold_us_hist` 是 COMEX 黄金，其整日休市
日与 NYSE 完全一致（CME 参照 NYSE/SIFMA），配置已映射为 `NYSE`）。disabled
类型自动跳过（`SKIP-TYPE`），
周末节假日无单元直接 `nothing to do`。

### 4.1 cli_args 前置校验

batch 展开只有两种供给形态：截面单元只带 `--date`，loop 单元只带
`--symbol --start-date --end-date`。展开时逐类型校验其 `cli_args` 能否被
对应形态满足，供给不了的类型**不展开成单元**，stderr 打
`SKIP-TYPE <source>/<type>: --<arg> is required but batch expansion cannot
supply it`（指引经 `fetch_wrapper.sh` 显式传参运行），并在 BATCH 行与
SUMMARY 中以 `config_skips` / `config_skip=N` 计数。这避免此类类型静默
进入批量、到 wrapper 才逐单元 exit 2。

只能手工运行的枚举参数类型一律配 `enabled: false`（`enabled` = 是否参与 `--cat`
通配），因此不会在 `--cat` 里产生 `config_skip`：

- `zzshare/stock_plate_rank_daily`、`stock_finance_pit_daily`、
  `stock_ths_boards_meta`、`stock_ths_board_members_meta`、
  `ftshare/stock_em_board_members_meta`：需要 `--plate-type` /
  `--finance-table` / `--board-kind` / `--board-code`，批量展开无法替调用方取值。

枚举类类型的日常跑法是外层 for 循环逐值调 `fetch_wrapper.sh`；注意 wrapper 只透传
`--symbol/--start-date/--end-date/--date`，`--board-code` 这类参数要走
`darwin-fetch` 直跑（或扩展 wrapper 的透传白名单），否则无法写断点。

新增配置时若 `cli_args` 超出上述供给集，配置契约测试
`test_every_enabled_type_is_batch_expandable`（tests/unit/test_config.py）会拦截：
必须设 `enabled: false` 或调整配置，不再允许通过白名单豁免 enabled 类型。

## 5. wrapper 的断点判定与写入（D19 契约的实现）

1. **路径解析**：wrapper 调 `darwin-fetch --resolve-paths`（TSV：data_path、
   manifest_path、date_key、filename）——路径模板只在 python 一处定义；
2. **入口门**：`done./skip.` 任一存在，或 `empty./fail.` 累计共享尝试预算
   已满 3 次（或当日 `empty.` 隔日）→ 直接返回 exit 6（`processed`）；
   `--overwrite` 先清单元全部断点再抓，计数重置为 1；
3. **调用 python**：透传退出码；`started_at/finished_at` 由 wrapper 记录；
4. **写断点 = (退出码, manifest) 的纯函数**：
   - 0 + rows>0 → `done.`；0 + rows=0 → `empty.`（rows 读 manifest）；
   - 5 → `skip.`；1/2/3/4/7/未知 → `fail.`；130 → 不写；
   - **exit 6**：校验 manifest `status` 为 success/empty → 补录 `done.`
     （幂等重建），否则告警不写；
   - 记录字段：`stage/unit/source/type/exit_code/status/rows/error/started_at/
     finished_at/attempts/manifest`——rows/status/error 取自 manifest，`manifest`
     存相对路径引用；`attempts` 为跨日累计、`fail.`/`empty.` 共享的尝试次数；
5. **最后一行 stdout** 是机器可读汇总：`WRAPPER_RESULT\t<exit>\t<prefix>\t<unit>`。

## 6. 定时调度（D16 双抓 + D22 空结果重试 + 累计预算）

见 `cron/fetch.cron.example`：常规抓取每天两抓——首抓尽早拿数据，+2h 第二抓补前几天数据。
覆盖五组：global/gold 08:45→10:45、美股 10:00→12:00、A 股快照 15:15→17:15、
A 股 daily/single 15:45→17:45、港股 daily 16:45→18:45。
首抓用 `--date`（A/HK/snapshot 取当天，美股/global/gold 取昨天）；第二抓用
`--start-date "$(date -d "$(date +\%Y-\%m-01) -1 month" +\%F)" --limit 3`。
A/HK 组与美股 12:00（snapshot 17:15、daily/single 17:45、HK daily 18:45、
US daily 12:00）显式加 `--end-date "$(date +\%F)"`，范围含当天，可补救首抓时
数据未就绪的单元（美股 12:00 时当天尚未开盘，空结果由次日 10:00 首抓按跨日
预算重试）；global/gold 10:45 不加 `--end-date`，默认上界为 WEEKEND
前一工作日、**不含当天**（北京 10:45 时海外当天数据尚未就绪）。
`--limit 3` 对 daily/single/snapshot 映射为日期数（`limit-outer`），日期最新在前，
`done.`/`skip.` 不计入，因此补最近 3 个仍有未完成工作的日期。
第二抓依赖断点协议：`done.`/`skip.` 跳过，`fail.` 与 `empty.`
共享 **3 次总尝试预算**（默认 `DFX_DONE_MAX_ATTEMPTS=3`，跨日累计不重置），
未耗尽自动重试，耗尽后永久不再重抓（batch、prefilter、`repair_fetch` 全链路一致）；
`empty.` 另按 D22 隔日转终态。重试时 wrapper 会强制注入 `--overwrite`
（否则 python 因数据文件已存在 exit 6，重试永远不真正重查上游，
见 `docs/done-contract` §2）。日历按 type 区域自动推导，
`DARWIN_FETCHER_CALENDAR` 可覆盖。

**`enabled` 与 crontab 的分工（2026-12-26）**：`enabled: true|false` 的语义是
"是否参与 `--cat` 通配抓取"，而不是"该类型能否运行"。cron 命令只用一种选择器，
两类互斥：`--cat <category>`（通配，仅命中 `enabled: true`，不带 `--types`）
与 `--types <type>`（显式点名，可唤醒 `enabled: false` 的类型，不带 `--cat`）。
`--source` 只是额外的源过滤器，不参与 enabled 门控；`--no-types` 不再需要。
因此单独 cron 调度的类型（如 `stock_snapshot`、`stock_hist_5m`、US/HK daily、
global 指数与黄金）一律配 `enabled: false`，由各自的 `--types` 行负责；
`yfinance` 因无 VPN 全源及全部类型禁用，待 VPN 就绪后再逐项激活。
crontab 无需 `bash`（脚本均有 +x）与 `--root`（`cd /opt/darwin &&` 已设定
工作目录，batch 会给内部 wrapper 自动传 `--root`）。

**节流归属（2026-12-27）**：两层节流互不叠加，均在 python 侧执行——
`rate_limit.interval`（秒）控制**同一 source 两个抓取单元之间**的间隔，
由 `fetcher.run_fetch` 按上次 collect 结束时间计时（常驻 worker 因此不受请求耗时
叠加影响）；`rate_limit.page_interval`（秒，默认 0）控制**一个单元内分页调用之间**
的间隔，映射到 `RateLimitPolicy.interval_ms`。`--sleep SEC` 显式覆盖 `interval`
（`0` 关闭），由 batch 透传 wrapper 到 python（含 worker payload 第 14 字段），
shell 不再自行 sleep。`finzdata` 配 `interval=2`：meta 行周一~周五 03:10 跑
`--limit 300 --date "$(date -d "$(date +\%Y-\%m-01) -1 month" +\%F)" --no-skip-non-trading-day`，
每 type 每天 600 次（2×300）与周六 hist 错开，单 key 1000 次/日留 400 额度。

## 7. 故障排查

- **重跑失败单元**：直接重跑 batch 即可，预算内的 `fail.`/`empty.` 单元自动重试；
  累计已尝试 3 次仍要强制重抓加 `--overwrite`；
- **重建 done 目录**：删掉 `data/done/fetch` 后重跑一遍 batch——所有单元经
  exit 6 幂等补录按 manifest 重建抓取事实；`cmd` 与调用时刻属于批次场景，
  重建时记为 `cmd: []` / `rebuilt: true`，不承诺逐字节一致；
- **单单元卡死**：wrapper 不安装 trap，Ctrl-C 时 python 返回 130，wrapper 不写断点；
- **batch 输出**：wrapper 的完整输出按单元存于临时目录（运行结束后删除）。
  每条失败单元只报一次 `[WARNING] FAIL <unit> (exit=...)`（fetch 由 wrapper 报，
  clean/select 由编排层报），编排层只汇总 `SUMMARY` 计数，不再逐条转述或追加
  `FAILED UNITS`；仅当 wrapper 未产出任何 DONE/FAIL 行时，编排层才以 `NO-RESULT`
  兜底报告；调试时可单独运行 wrapper。

## 8. clean 阶段（三层 + 双入口）

clean 阶段把 fetch 产物加工成契约化的标准表，结构与 fetch 完全同构，
汇聚到同一个单元路径：

```
fetch_batch.sh ─────┐     （默认设 DFX_EVENT_QUEUE_DIR 并在每单元后 drain；
                    ├──> clean_consumer.sh（lease fetch-done 事件，低延迟触发）
                    │
utils/clean_consumer.sh ─┤──> clean_wrapper.sh（新鲜度门 -> darwin-clean -> 写断点
                    │     -> 投 event_kind=clean 事件）
clean_batch.sh ─────┘     └-> darwin-clean / clean.py（单元层：fetch done ->
                              darwin-cleaner 引擎 -> data/clean 产物）
```

`fetch_batch.sh` **默认启用** `utils/clean_consumer.sh`：每成功抓取一个单元即投
fetch-done 事件并在本进程内 drain（`--max 1`），批次末尾再 sweep 一次兜底；
`--no-clean` / `--dry-run` 恢复纯抓取。显式设 `DFX_EVENT_QUEUE_DIR` 可改投共享 spool。
`clean_batch.sh` 保留为对账兜底。消费者启动时先回收超过
`DFX_QUEUE_LEASE_MINUTES`（默认 15 分钟）的陈旧 lease，崩溃遗留的 job 会自动退回
pending；新鲜租约不抢。

### 8.1 布局

- 输入单元 = 1 个 fetch done 记录（`done.` 前缀，含 `data_hash`）；
- raw 输入 = 该记录 `manifest_path` 指向的 raw parquet；
- clean 产物 = `data/clean/{clean_type}/{source}/{date_key}/{filename}.parquet`
  （对齐 old-fetch：clean_type 为顶层主键，select 层是去源的——同一
  clean_type 的多源数据在同一目录树内统一处理；date_key 镜像 raw 树。
  filename 与 raw 同名：截面 `{date_c}`，hist `{symbol}`）；
- sidecar 清单 = 产物旁 `{...}.parquet.meta.json`（rows/columns/data_hash/params）；
- clean 断点 = `data/done/clean/{source}/{type}/{date_key}/{prefix}{filename}.json`
  （镜像 fetch done 树、仅阶段段替换），记录 `source_data_hash`、`outputs[]`。

### 8.2 新鲜度（mtime 扫描 + wrapper hash 门，两级）

batch 扫描要支撑几十万级记录，新鲜度判定分两级（与 old-fetch 的
`--newer` 预筛 + `--change` hash 仲裁同构）：

1. **scan 级（stat-only）**：`find -printf '%T@'` 列出 fetch done 与 clean
   done 两棵树，一次 awk join——clean 断点缺失，或其 mtime 早于 fetch done
   记录的 mtime → 待洗。此级全树遍历但零 JSON 解析，是唯一随全林规模
   增长的环节；
2. **wrapper 级（权威门）**：`done.`/`empty.` 断点仅在
   `source_data_hash` == fetch done 的 `data_hash` 时终态；不一致即过期
   重洗（自动 `--overwrite`）。`fail.` 始终重试；`skip.` 恒终态。hash 只对
   本级（被 scan 选中的少量单元）生效，避免时钟与拷贝竞态。

约定与推论：门是**纯 hash 比较，不比指纹（设计取舍）**——比指纹意味着每
个单元起一次 python（import pandas 约 1–2 秒），大 sweep 成本失控。契约/
规则变更因此**不会**自动使既有产物失效：用 `clean_batch.sh --all` 或
`--overwrite` 手动重驱动受影响单元。幂等重写的 fetch done（内容相同、
mtime 更新）由 wrapper 判 hash 相同后 exit 6，并 touch 断点收敛 mtime，
后续扫描不再选中。

空数据语义：fetch 成功但回复 0 行（如非交易日），清洗产出 0 行 parquet
（darwin-cleaner `allow_empty`），断点记 `empty.`——是预期状态而非故障。
empty 单元是否重试由下游逻辑决定，不在 fetcher 考虑范围。

**跨日目录的交易所日历**：scan 级由 `scripts/utils/clean_parquet_scan.py` 展开
`{start}_{end}` 这类日期范围目录。展开按 clean type 契约里的 `exchange` 字段走对应交易所
日历（`config.clean_type_config(ct)["exchange"]`，如 `stk_ohlcv_us` 为 `NYSE`），
不再写死 `SSE`——否则像复活节星期一（SSE/HKEX 休市、NYSE 开市）这类日期会漏扫。
配置读取失败才回退到 `DEFAULT_EXCHANGE`。

### 8.3 契约与映射

- 契约在 `config/clean.d/*.json`（自 old-fetch 迁移，DSL 键名适配为
  darwin-config 的 `mount`/`import`/`merge`/`this`），共享基础契约
  `stk_base.json` 由应用侧合并；引擎为 **darwin-cleaner** 独立库；
- fetch type → clean type 的映射在各源 `config/cleaners/{source}.json`
  的 `clean.types`（含 `clean.field.mapping`/`transform`/`value_map`/
  `filter`/`json_extract`/`context` 字段规则）；`config/clean.d/` 仍放契约；
- `clean.context` 声明 `目标列 ← fetch done 记录字段`，实际值由
  `cleaner.resolve_context()` 解析后作为 middleware params 传入（对齐
  old-fetch `cleaners/middlewares/{ftshare,ohlcvault}.py` 的 source 专属
  middleware 做法）：`src/darwin_fetcher/middlewares/{source}.py`（与
  `actions/` 并列；通用 filler 在 `_common.py`，`__init__.py` 按固定顺序聚合
  `SOURCE_MIDDLEWARES`）在引擎 order=16（field_transform 后、type_conversion 前）
  补缺列，已有列则
  early-return。覆盖 ftshare `stock_snapshot`(trade_date←unit)、
  `etf_hist`(symbol←unit，trade_date 由 `ts_millis` 经 UTC+8 推导)、
  ohlcvault `stock_hk_hist`(symbol←unit)、massive `stock_us_hist`(t 毫秒→date、
  symbol←unit)、yfinance hist/daily(Date→date、daily 元组列名展平)、
  finzdata valuation(symbol←unit)。`ReadOptions.columns` 额外读
  `ts_millis`/`t`（middleware 用，不在契约输出里）；yfinance 读全 schema。
- 契约已全量迁移：32 个契约（含 `stk_base`/`stk_meta` 共享基座）；
  映射覆盖 baostock/tushare/ftshare/ohlcvault/tickflow + US 三源
  （massive/finzdata/yfinance 只映射有现成契约的类型，profile/info/
  financials/fundamentals 等无契约的跳过）；
  配置契约测试（tests/unit/test_config.py）守卫映射与契约的一致性。

### 8.4 命令

```bash
# 单元（手动清洗一个 fetch done）
clean_wrapper.sh --fetch-done data/done/fetch/baostock/stock_daily/20261127/done.20261127.json [--root DIR]

# 批量对账（默认只洗过期/未洗的；--all 全量）
clean_batch.sh [--source S1,S2] [--types T1,T2] [--date 20261127,...]
               [--clean-type stk_ohlcv] [--limit N] [--jobs N] [--all] [--print-tasks]

# 消费者（drain-once：lease fetch-done 事件 -> 清洗 -> ack/fail，队列空即退出）
scripts/utils/clean_consumer.sh --queue data/queue/fetch-done [--root DIR] [--max N]

# clean 事件消费者（drain-once：lease clean 事件 -> 维护水位索引 -> ack/fail）
scripts/utils/clean_event_consumer.sh --queue data/queue/clean [--root DIR] [--max N]

# 水位索引兜底：不消费队列，从 clean 断点树重建（清陈旧 pair、重算 total_done）
scripts/utils/clean_event_consumer.sh --rebuild [--root DIR]
```

### 8.4.1 阶段常驻 worker（clean / select / derive）

`clean_batch.sh`、`select_batch.sh`、`derive_batch.sh` 每次运行启动一个常驻
`worker_server` 进程（handler `darwin_fetcher.worker_stages:handle`）。wrapper 通过共享的
文件 spool 通道发送 `clean|…` / `select|…` / `derive|…` 请求，不再为每单元拉起一个
`python -m`，因此约 2.5s 的 `pandas`/`duckdb` 导入成本从每单元一次降为每批一次。
19 单元冒烟实测 125s → 94s（约 1.33x），单日大批次收益更明显。

```bash
# 关闭：回到每单元一个 python 进程
clean_batch.sh --no-worker ...
select_batch.sh --no-worker ...
derive_batch.sh --no-worker ...

# 调整回收策略（默认 500 单元 / 1800 秒；连续 5 次真实失败回收）
clean_batch.sh --worker-max-units 200 --worker-max-age 600 ...
select_batch.sh --worker-handler darwin_fetcher.worker_stages:handle ...
```

注意：

- 四个阶段的 worker 生命周期统一走 `scripts/lib/worker.sh` 的
  `dfx::worker::start_stage` / `stop_stage`。fetch 另传
  `--on-exit darwin_fetcher.worker:shutdown`，把 SDK 会话回收放在 worker 退出时做一次；
  启动失败则整批降级为一次性 CLI。
- handler 复用 `cleaner.run_clean` / `selector.run_select`，捕获 `CLEAN_RESULT` /
  `SELECT_RESULT` 机器行，返回 `<code>\t<line>`。失败语义由 server 单点持有：
  `start_stage` 传 `--fail-codes 1,2,3,4,7,130`，只有真实失败计入连续失败熔断；
  连续 0/5/6（OK/SKIP/EXISTS）业务结果不会回收 worker，无需 handler 加前缀、
  也无需 client 剥前缀。
- 设置 `DARWIN_CLEAN_BIN` / `DARWIN_SELECT_BIN` / `DARWIN_DERIVE_BIN`（测试 stub）会绕过
  worker；derive 优先解析 `DARWIN_DERIVE_BIN`，缺省才回退到 `DARWIN_SELECT_BIN`，因此可分别
  给 select/derive 注入不同桩。worker 请求失败时一律回退到一次性 CLI，保证批次不会因
  传输问题丢单元。
- **检查点写入零 Python 冷启动**：`lib/done.sh` / `lib/clean_done.sh` / `lib/stage_done.sh`
  统一用 `dfx::done::jq_bin`（优先 `$DARWIN_SH_TOOL_JQ`，否则系统 PATH 的 jq）
  以 `jq -n` 原子写盘。`stage_done.sh` 是 select/derive 共用层，提供
  `is_fresh` / `clear` / `write` / `sum_outputs_rows`；三个 wrapper 的 outputs 行数统计也走
  jq，不再为一次 `json.loads` 拉起解释器。故障注入测试因此改用假 jq（`DARWIN_SH_TOOL_JQ`）。
- MSYS/Git Bash 下 payload 里的 `ROOT` 经 `cygpath -w` 转为 Windows 路径——shell 不会
  自动转换拼接在单个管道分隔字符串中的 POSIX 路径。

### 8.5 事件

- fetch 侧：`DFX_EVENT_QUEUE_DIR` 队列投 `event_kind=fetch|backfill`
  （D25）；payload 含 `done_path`（done 记录的相对路径），消费者据此定位
  清洗单元；
- clean 侧：wrapper 完成 `done.` 后向 `DFX_CLEAN_EVENT_QUEUE_DIR`（独立
  队列，未设即关闭）投 `event_kind=clean`，payload 携带 outputs 摘要；
- clean 事件消费者 `scripts/utils/clean_event_consumer.sh`（drain-once）维护水位索引
  `data/done/clean/_watermark/{clean_type}/{source}.json`（latest_date_key/
  latest_unit/latest_rows/total_done/updated_at）：每条事件把它产出的每个
  clean_type 水位 +1。下游查进度读一个小 JSON，无需扫断点树；外来
  event_kind 直接 ack；索引丢失或停滞后用 `--rebuild` 从断点树重算
  （按 finished_at 回放 done./empty./skip.，失败单元不计），见 8.4；
- 幂等：batch 与消费者可并存——后到者经新鲜度门 exit 6 跳过，无需锁。
