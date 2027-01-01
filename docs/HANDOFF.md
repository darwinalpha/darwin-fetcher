# darwin 数据抓取体系重构 — 交接文档

> 生成时间：2026-11-30。适用对象：接手本任务的另一台机器上的 WorkBuddy。
> 本文自包含：不需要阅读历史对话即可继续工作。
> **最新更新：2026-12-22（美股 23/5 与 exchange_calendars 更新见对应小节；fetch 对账/修复工具见「fetch 对账与修复工具」小节；log rotate 见「日志轮转」；migrate 生产 3 项修复见 §17 末）。第 0/6/9 节为早期快照，现状以 §10–§14 为准。**

## 接手导读（2026-12-18，新机器迁移后首次通读）

> 本节是一次完整代码通读后的速览与**环境告警**；权威决策仍以 §10–§17 为准。

**代码现状（通读确认，与文档一致）**：fetch / clean / select / derive 四阶段均已收口，
`main` 分支干净（HEAD `da4063c`，yfinance 新增 GC=F 黄金期货 `gold_us_hist` 类型）。
Python 分层清晰：`share/{fetch,clean,select}.py` → `_entry.run_cli`（配置加载 + darwin-cli 解析 + 日志）
→ 四个无状态引擎 `fetcher.py` / `cleaner.py` / `selector.py` / `derive.py`（只落 parquet + manifest、
返回退出码，从不碰 `data/done`）；断点由 shell wrapper 依退出码 + manifest 推导。
常驻 worker 有两套 handler：`worker.py`（fetch，缓存 SDK 登录）与 `worker_stages.py`（clean/select/derive，
共享 pandas/duckdb 导入）。配置树单一来源在 `src/darwin_fetcher/config/`，`config.py::load_config`
按 `app.json → _MOUNTED_FILES → adapters/ → clean.d/ → cleaners/ → derive.d/` 顺序挂载。
11 源 / 52 clean type / 1 derive type（`stk_base` 基线）当前可加载。`derive.py` 的公式用
占位符替换 + `eval`（`__builtins__` 清空，仅 pd/np/abs）后经拓扑排序逐字段求值。

**✅ 环境已自包含（2026-12-18 解决；原 sibling 阻塞已消除）**：新机 `C:\coding` 不再需要任何
sibling 库。用户已把 `darwin-calendar 0.1.1` 与 `darwin-cleaner 0.5.1` 发布到 PyPI，至此 9 个
`darwin-*` 依赖全部可从 registry 解析。改造内容：
- `pyproject.toml`：删除 `[tool.uv.sources]` 的 6 个 editable sibling path，改为纯 PyPI 解析；
  `uv.lock` 已重生成，全部 darwin-* 来源均为 `registry = https://pypi.org/simple`。
- `.venv` 已用 uv 重建（CPython 3.12.16）并 `uv sync --frozen --extra test` 装齐依赖含 pytest。
- **shell 层路径适配**：`scripts/lib/common.sh::dfx::dsh_dir()` 与 `scripts/lib/done.sh::
  dfx::done::load_json()` 增加 darwin-shell 定位 fallback：`DARWIN_SH_LIB_DIR` 显式覆盖 →
  sibling checkout（旧布局不变）→ **项目自身 `.venv/Lib/site-packages/darwin_shell/share`**
  （由 `BASH_SOURCE` 推导 root，无 env 依赖）→ python 探测。纯增量，旧机器行为不变。
- **前置系统依赖 `jq`**（HANDOFF §17 约定）：本机 Git Bash 原缺 jq，已安装 jq 1.8.2 到
  `C:\Users\admin\bin\jq.exe`（在 PATH 中）。装其它机器时须确保 `jq` 在 PATH（见 §17）。
> uv 重建坑：直接用 `.venv/Scripts/uv.exe` 执行 `uv sync` 会因 Windows 不允许删除自身所在
> `Scripts` 目录而报 `os error 5`；先把 `uv.exe` 复制到仓库内临时目录（如 `run/tmp/uvtool/`）再执行。
> 常规回归：`.venv/Scripts/python.exe -m pytest -m "not live" -q --basetemp=run/tmp/<name>`（基线 543 passed）。

### 旧数据迁移脚本（2026-12-19）

把旧版 `data/raw` 的 30G parquet 迁入新版布局、免重新下载的脚本在
`scripts/utils/migrate_old_data.py`。设计要点（用户已确认）：

- **skip 判据 = 新 fetch done 是否存在**（`done.`/`empty.`/`skip.` 任一），无状态、天然幂等，
  每日重跑时新落盘的旧文件自动进入。
- **每单元 copy 后立刻调 `fetch_wrapper.sh`**：写最小新 manifest → wrapper 的 python tier 见
  parquet 已存在 → exit 6 → `lib/done.sh` 验 manifest 补 `done.` 并 emit clean 事件。完全复用引擎契约。
- **引擎前置改动**：`fetcher.py` 把 exists gate 提到 mindate gate **之前**（回归测试
  `test_existing_file_wins_over_mindate`）。否则旧历史日期（如 2024）会先命中新版 mindate
  （如 etf_daily=2026-01-05）写 `skip.`，数据进不了 clean。真实抓取（无文件）仍受 mindate 约束。
- **type 映射**：`BUILTIN_TYPE_MAP` 内置已知改名（stock_basic_daily→stock_fundamentals_daily、
  gold_sge_daily→gold_daily、stock_flow_daily_eastmoney→stock_em_flow_daily …），`--type-map FILE`
  可覆盖；映射后新版不存在的 type 按 source/type 聚合进汇总表并跳过，不猜测。`tufile` 恒排除。
- **旧 single 数据显式跳过**：`SKIP_TYPES` 列出旧 single-category 类型（tickflow/stock_single_hk、
  tickflow/stock_single_us、ftshare/etf_single 等），以 `obsolete_single` 理由汇总跳过，不做
  single→daily 合并。新版无 single 布局，HK/US 日线由 ohlcvault/massive/yfinance/baostock 的
  活跃源覆盖；生产 scan 中 stock_single_hk / stock_single_us 各有约 20 万 / 18 万文件、
  etf_single 约 3.3 万，显式跳过可避免误入 `missing_tokens` / `unmapped_type`。
- **最小 manifest**：只写新管线实际读取的字段（status/rows/error/data_hash 被 done.sh 投影；
  schema_version/params/timestamps 属新契约），不搬运旧 meta 的额外字段。
- **CLI**：`--old-root`（默认 `<root>/data/old`，仅旧数据在别处时才要传）、`--root`（默认 cwd）、
  `--data-dir`（测试隔离）、`--source`/`--types`（过滤）、`--scan`（打印前 10 个转换、不落盘）、
  `--apply`（真正执行，默认 dry-run）、`--limit`（小批验证）、`--detail N`（汇总里每类跳过原因显示 N 条样例源路径）。
- **clean 触发**：迁出的 `done.` 由 `clean_batch.sh`（扫 `data/done/fetch` 的 mtime）在常规 cron 中接管，
  脚本本身不编排 clean。
- **最终统计**：`try/finally` 保证正常结束、dry-run、`--scan`、Ctrl-C、异常都输出同一份汇总：
  旧文件总数 / 可转换 / 之前已转换 / 本次计划 / 本次完成（复制数单列）/ 不可转换 / 失败。
  不可转换与失败按「原因 + source/type」聚合成表（含理由，如 no source / no type / 缺 token），
  逐单元明细只在实际运行时打印，不逐条刷屏。Ctrl-C 退出码 130。

用法（`--root` 默认 `/opt/darwin`（若存在）否则 cwd；10 条明细需显式 `--preview`）：
```
python scripts/utils/migrate_old_data.py --scan              # 仅汇总
python scripts/utils/migrate_old_data.py --scan --preview    # 汇总 + 前 10 条明细
python scripts/utils/migrate_old_data.py --apply --limit 20
python scripts/utils/migrate_old_data.py --apply
```

**三项新改进（2026-12-20）**：

1. **统一时间戳字段契约（D26）**：所有 manifest 与 done 记录都带同一组 6 字段，由
   `dates.py::stamp_fields(source, fetch_type)` 单一生成：
   - `timezone`：IANA 区名（如 `Asia/Shanghai` / `America/New_York`；无 exchange 的
     type 用 `app.timezone`，不再是裸偏移），供数据重建还原时区；
   - `started_at`/`finished_at`：该时区的墙钟 ISO（带偏移），便于人工阅读；
   - `started_at_utc`/`finished_at_utc`：同一时刻的规范 UTC `Z` 串，**排序/比较只用这两个**；
   - `duration_seconds`：按 UTC 时刻相减，不受显示时区影响。
   
   **为什么必须有 UTC 副本**：带不同偏移的 ISO 串字典序 ≠ 时间序
   （`13:42+08:00` = 05:42Z 却 > `06:00-05:00` = 11:00Z）。`watermark.sh` 排序与
   `done.sh` 的 `empty.` 重试比较都改用 `*_utc`，并对旧数据回退解析 `finished_at`。
   
   落地：Python 侧 `writer.manifest()` 接收 source/type 调 `stamp_fields`；fetcher/
   cleaner/migrate 都传 type 坐标。Shell 侧 `done.sh::stamp_json` 从新鲜 manifest 用 jq
   读出同一组字段注入 done 记录（零额外 fork）；无 manifest 的失败路径回退 wrapper UTC
   时钟 + `timezone:UTC`。clean done 从 `outputs[0].path` 推导 clean manifest 取戳。
   回归：`test_writer.py`、`test_stamp_shell.py`、`test_migrate_clean_queue.py`、
   `test_fetch_pipeline.py`；夹具端到端验证四种产物字段一致。

2. **CLI 小调整（2026-12-20）**：新增 `--preview` 显式打印前 10 条转换明细
   （`--scan` 不再默认打印，只出最终汇总；可与 `--scan`/`--apply` 组合）；
   `--root` 默认值改为 `/opt/darwin`（该目录存在时）否则 cwd，容器内裸跑即用正确根目录。

3. **migrate 驱动 clean queue（D25，与 fetch_batch 一致）**：`--apply` 时脚本导出
   `DFX_EVENT_QUEUE_DIR`（默认 `<root>/run/queue/fetch-done`，遵循 `DFX_RUN_DIR` 与显式
   env），每个 wrapper 的 done. 回填因此发出 fetch-done 事件。**默认后台常驻 consumer**
   （见第 5 项）：clean 在后台持续排空，与 copy 并行，不再有每 N 个的同步停顿。
   `--no-background-clean` 回退到旧式每 `--clean-every N`（默认 10）内联 drain + 末尾
   sweep（Ctrl-C 也 sweep 尾部）；`--clean-every 0` 在该模式下只留末尾 sweep。
   `--no-clean` 恢复纯抓取（不发事件、不排空）。summary 的
   `clean queue drained: consumed/acked/failed` 为多次 drain 的**累计**。
   回归：`test_migrate_clean_queue.py`（22 例）；夹具验证 copy→done→事件→clean 全链路打通。

4. **路径相对化 + 入口 cd root（D26）**：四个 wrapper 在解析 `--root` 后统一
   `dfx::cd_root "$ROOT"`（cd 到解析后的根，容器里即 `/opt/darwin`），所有相对路径
   共享同一基准。`done.sh::command_json` 生成**可移植 cmd**：脚本与 path 标志
   （`--fetch-done`/`--run`/`--manifest`/`--outfile`）的值相对化，`normalize_rel` 折叠
   `..`（`scripts/utils/../clean_wrapper.sh` → `scripts/clean_wrapper.sh`）；
   **`--root` 及其值完全不写入 cmd**（环境相关，不可移植，且曾是悬空 bug 的根源）。
   `replay_args` 相应删掉 `--root` 覆盖分支；四个 wrapper 的 `--run` 路径各自从调用
   参数 `EXTRA+=(--root ...)` 重新注入 root，故重放仍带正确 root。consumer 现在给
   wrapper 传相对 `--fetch-done`。回归：`test_stamp_shell.py`（含"cmd 无 --root +
   重放仍正确"）；夹具验证 done 记录 cmd 全相对且无 `--root`。

   注：测试容器 out2.tar 里仍见到悬空 `--root`，是镜像未重建（scripts 烘焙进镜像，
   git pull 只更新了 Python 包）导致 shell 脚本是旧版；重建镜像即可对齐。

5. **migrate 提速三件套（2026-12-21）**：migrate 原本纯串行、每单元冷启动 python、
   每 10 个同步 drain（停顿）。对齐 fetch_batch 的 worker/并发模型：
   - **常驻 worker（默认开，`--no-worker` 关）**：apply 前调 `dfx::worker::start_stage`
     （fetch handler），把 `DFX_WORKER_DIR/NAME` 注入每个 wrapper env；resolve+fetch 走
     热进程，省掉每单元 ~0.5s 冷启动。worker 不可用时 wrapper 自动 one-shot 回退。
   - **`--jobs N` 并行（默认 2，copy/fetch 侧）**：worker 是串行的，jobs 并行化它
     盖不到的 copy(I/O) + wrapper shell 工作（启动/source/jq/done/事件）。
     ThreadPoolExecutor 并行 copy+wrapper（I/O/子进程密集，线程足够）。`_apply_one`
     在线程里不碰 report，主线程按提交顺序 fold，计数无竞态、输出稳定；
     `atomic_copy` 临时名加 thread id 防碰撞。`--jobs 1` 可回退串行。
   - **clean 侧对称提速（否则积压）**：fetch 侧 jobs×worker 产能远高于单 consumer 的
     串行冷启动（~1.6s/job），队列会无限增长。修复：① 再起一个 clean 常驻 worker
     （`darwin_fetcher.worker_stages:handle`，`--no-clean-worker` 关），经 `child_env`
     传给 `drain_clean_queue` → `clean_wrapper` 走热进程；② `BackgroundCleaner` 用
     `--clean-jobs N`（默认 4）个 daemon 线程并发跑 `clean_consumer.sh`（queue lease
     原子 `mv`，多消费者不重复领 job），`stop()` join 所有线程再 sweep 尾部；
     ③ `Report.merge_clean` 用 Lock 保护 clean_* 计数，多线程 fold 不丢数。
     **两个旋钮独立**：copy 默认 2、clean 默认 4 —— clean 更重且要吃掉 fetch 产能，
     故意给更多并发。`--no-background-clean` 回退旧式每 N 内联 drain；
     `--clean-poll SEC`（默认 0.5）控制空闲轮询。drain 日志只在**失败**时输出
     （`CLEAN QUEUE drain FAILED`，到 stderr）；成功/空闲 drain 静默，累计总数见
     summary 的 `clean queue drained`（4 consumer 线程下逐次成功日志是纯噪音）。
   共用层：`child_env()` 统一 wrapper/consumer/worker 的 venv/data/queue/worker env；
   `worker_start/stop` 经 handler/on_exit/name 参数同时服务 fetch 与 clean worker。
   回归：`test_migrate_clean_queue.py`（27 例）；夹具验证双 worker 就绪、clean worker
   服务 20 个 res、clean 多 consumer 同秒 RUN、pending/leased/failed 全 0（无积压）、
   产物 fetch done 20 + clean done 20 + clean parquet 40、无 tmp 残留。

#### 旧 hist 类型恢复（2026-12-19，48012 个）

生产 scan 里 `unmapped_type` 中 4 个 hist 类型共 **48012** 个文件，按"绝对不跨 source"原则
在**原 source** 下恢复为 `enabled:false` 的 fetch type（只用于历史落地，cron 永不抓）：

| 旧路径 source/type | 数量 | 新增 fetch type（enabled:false） | clean 输出 |
| --- | --- | --- | --- |
| tickflow/stock_hist | 22186 | `tickflow.stock_hist` | stk_ohlcv |
| tickflow/stock_hist_us | 21324 | `tickflow.stock_us_hist`（BUILTIN 已改名） | stk_ohlcv_us |
| ftshare/stock_hist | 4485 | `ftshare.stock_hist` | stk_ohlcv + stk_turnover |
| ftshare/stock_index_hist | 17 | `ftshare.stock_index_hist` | stk_index_ohlcv |

改动文件：`config/adapters/{tickflow,ftshare}.json`（method/kwargs 照抄 old-fetch）、
`config/cleaners/{tickflow,ftshare}.json`（clean 映射照抄 old-fetch adapter_clean.json）。
`enabled:false` 生效机制：`config.list_types()` 不过滤 enabled → migrate scan 判为可转换；
`scripts/lib/batch.sh:662` 按 type enabled 过滤 → cron 不抓。

**CLI disabled 逃逸开关**：`load_type_params`（`actions/load_type_params.py`）默认拒绝
`enabled:false` 的 type，会让 migrate 调 wrapper 时 resolve-paths rc=2。新增 env 开关
`DFX_ALLOW_DISABLED_TYPE=1`，**仅** `migrate_old_data.py::invoke_wrapper` 在子进程里设置，
让 exists→exit-6 回填链路走通；正常 CLI/cron 不设，disabled 仍然拒绝。回归测试
`tests/unit/test_load_type_params.py`。**single/adj 不恢复、board_code 放弃的判定不变。**

### 日志轮转工具（2026-12-22）

`scripts/utils/rotate_logs.sh`：每天凌晨把前一天的日志归档到 `<log_dir>/old/<date>/`，
由 cron 单点调用（脚本单次执行、不常驻）。设计要点（用户已确认）：

- **归档方式 = mv + touch**，不用 copytruncate：`wrapper` 日志单文件可达 100 MB+，
  rename 是瞬时操作，避免大文件拷贝与截断撕裂半行。代价是持有旧 fd 的常驻 writer
  会继续写归档 inode 直到它重开——管线里多数 writer 是每次调用即退出的短进程，影响很小。
- **默认日期 = 昨天**（`date -d yesterday`，BSD 回退 `-v-1d`），`--date YYYY-MM-DD` 可
  手动补跑；日期格式严格校验，非法值 exit 2。
- **幂等标记 = `old/<date>/` 目录存在即整批跳过**（含手动跑过的情况），空日志日也会
  创建该目录作标记。归档前用 `dfx::lock::acquire_unit` 排除并发；无 flock 时降级为无锁（INFO 级，非告警）。
- **只处理顶层非空 `*.log`**：0 字节日志与 `.txt`/子目录（如 `old/`、`cron/`）都不动；
  归档后在原路径 `: > file` 重建空文件，次日写入路径不变。
- **日志目录**：`--log-dir` 显式指定优先，否则 `$DFX_LOG_DIR` → `$DFX_RUN_DIR/logs`；
  脚本自身用 `dfx::log::init --stderr-only --name rotate-logs`，不落 rotate.log 以免被自己归档。
- **调度（写在脚本头部注释）**：`5 0 * * * /opt/darwin/scripts/utils/rotate_logs.sh --root /opt/darwin`。
- 回归：`tests/integration/test_scripts.py::TestRotateLogs`（5 项：正常归档+重建、目录存在跳过、
  dry-run 不落盘、空日建标记、非法日期拒绝）及 `TestSyntax` 增加该脚本的语法检查。

### fetch 对账与修复工具（2026-12-22）

旧 `old-fetch/scripts/utils/check_fetch.sh`（1571 行 shell，`--fix_*` 直接改
done/raw）不移植；分层结论见 §15.16。新工具链分三层，职责单一：

- **`scripts/utils/check_fetch.py`（只读对账，保留/加固）**：done/raw/easy 一致性报告 +
  `.expect` 覆盖（§22 已升级为实时 universe 覆盖率）+ attempts 直方图。原实现 `raw_no_done` 是 O(raw×done) 嵌套读盘
  （300×300=5.3 s，Y 盘 29 万×29 万实测不可行），现改为**各树扫一次、按 data_path
  建索引、内存 join**，O(raw+done)；`--jobs`（默认 4）并行 stat/json 读网络盘；补
  `#!/usr/bin/env python` shebang。`--json` 输出 `{summary, repair:{backfill,retry_fail}}`
  全量修复清单（含 data_path/manifest_path/status/rows/cmd/filename/date_key）。
  `--since/--until` 现在同时过滤 done 与 raw 两侧（旧版只过滤 done）。退出码 1 =
  结构不一致（仍在报告，不是错误）。
- **`scripts/utils/repair_fetch.sh`（新增，唯一修复编排者）**：内部调 `check_fetch.py
  --json` 一次，**无条件打印汇总**（无论是否 `--apply`），默认只读；`--apply` 才写。
  两类修复各走既定写入路径，绝不直接改 done/raw（§22 新增第三类 `missing_symbols`）：
  - `backfill`（raw 在、done 丢）：校验 manifest `status∈{success,empty}` 且 `rows>0`，
    在**本进程**调 `dfx::done::write(...,rebuilt=1)` 补 done，并 `dfx::event::emit_done`
    喂 clean 队列；无 SDK、无 worker、无 per-unit python/jq 链。短代码（`C`/`AAC`）按
    filename 独立处理。
  - `retry_fail`（有 fail.*）：`fetch_wrapper.sh --run <fail记录> --root`（replay 原始
    argv + 注入 `--overwrite`，真下载）。起**一个**常驻 fetch worker
    （`dfx::worker::start_stage`，on_exit=worker:shutdown），全部 fail 单元复用同一
    SDK 登录态；`--no-worker` 可强制 one-shot。
  - `--max-backfill/--max-retry` 限流；python 解释器优先用显式 `DARWIN_FETCHER_PYTHON`
    （容器已设），dev 下探测 `$ROOT/.venv` 与脚本项目 checkout 的 `.venv`，避免
    common.sh 预设的裸 `python` 起 worker 失败。
- 验证：`tests/unit/test_check_fetch.py`（8 项，含修复清单字段、短代码独立、时间窗双侧）
  + `tests/integration/test_scripts.py::TestRepairFetch`（4 项：只读不落盘、apply 补
  done+emit 事件、fail 走 wrapper --run、checker 失败 exit 2）；`TestSyntax` 纳入新脚本。

### 美股 23/5 交易与 exchange_calendars 更新（2026-12-22）

**背景**：2026-12-06 起 Nasdaq/NYSE Arca 等五家交易所启动 23/5（每日 23 小时），
ET 21:00–次日 4:00 为夜盘段，20:00–21:00 为维护窗口。行业共识（Nasdaq ETA2026-46、
Cboe、Massive/Polygon、FactSet 一致）：

- **交易日 = 前一日 21:00 ET → 当日 20:00 ET，以结束日命名**；21:00–24:00 成交归次日，
  00:00–20:00 归当日。SIP 21:00 切换，FINRA TRF 20:00 切换（边界不同但归属结论一致）。
- **官方 OHLC/收盘价仍锚定 9:30–16:00 常规时段**；夜盘带 Form T 条件码，不进 last-sale、
  high/low、收盘价；**日成交量含全部 23 小时**；VWAP 口径各家不一（Massive 仅限常规时段）。
- **日期字段打标各家不统一**：Massive 自 12-07 起 date 语义改为 21:00 前夜→当日 20:00，
  日线 `t` 对齐 trade date；yfinance 不覆盖夜盘（`prepost` 只到 20:00）；LSEG/Bloomberg 未公开。
- **对本项目**：主源 massive 已按新语义调整，传 `{date}` 自动解释为 trade date；yfinance/
  ohlcvault 仅能当官方日线源。不要按 ET 自然日自行切分（会把 21:00–24:00 错标一天）。

**关键结论**：升级 `exchange_calendars` 拿不到 23/5 时段——该库 FAQ 明确只把常规时段视为
open，且 4.13.4（2026-11-29）早于 23/5 生效日。`session_close` 仍是 21:00 UTC（16:00 ET）。
**ET 20:15 的数据就绪判定须自行实现，不依赖库升级**（尚未实现，见下方待办）。

**依赖更新策略（两层，已落地）**：

1. **build 基线**：`uv.lock` 中 `exchange-calendars` 由 4.13.3 升到 4.13.4（`darwin-calendar`
   约束 `>=4.13,<5` 兼容；4.13.4 新增 `python-dateutil` 依赖）。Dockerfile 用
   `uv export --frozen` 从 lock 导出精确版本，故**重建镜像后才生效**——frozen 与"最新"天然
   冲突，更新 lock 是持久方案。
2. **cron 运行期补丁**：`cron/fetch.cron.example` 加每周日 04:30（北京，= 周六 16:30 ET 休市
   窗口）一行 `.venv/bin/python -m pip install --upgrade exchange_calendars`，用
   `${PIP_INDEX_URL:-腾讯源}` 兜底（cron 不继承容器 ENV）。长期运行不重建的容器靠它升级；
   重建会退回 lock 版本，故它不能替代方案 1。

**待办**：若需精确对齐 23/5，自行实现就绪判定（ET 20:15 后取数）与夜盘成交归属，
不依赖 `exchange_calendars` 的 session 时间。

## 0. 一句话现状与接手第一动作

**现状（2026-12-06，权威）**：**fetch、clean、select、derive 四个阶段已各自收口，编排脚本一一对应**。
8+ 数据源、50 种 type 完成配置；三层批量链路（shell 编排 → wrapper 断点 → python 单任务）、
四前缀断点契约、manifest/done 边界（D23）、展开/执行解耦（D24）、done 出口事件生产者
（D25）均已落地；切片缓存（duckdb 按日期切片）、`darwin-select` 引擎（多源合并 +
`_confidence`）、`select_batch.sh` 编排（E/D 单遍 awk diff + 全局扁平调度 + ct quarantine）
均已实现并真实验证；derive 作为独立阶段新增 `derive.py` 公式引擎、`derive.d/` 契约路由、
derive done 契约、`derive_batch.sh` + `derive_wrapper.sh` 差异集与串行编排，真实数据及合成数据均冒烟通过；
分批离线回归 410 项全绿（unit+contract+select_batch 284、clean 集成 41、scripts 64、
其余 21；不含 live 标记）。接手第一动作：阅读第 10–13 节（D12–D28 与 §13），下一步按 D20 盘点推进。硬约定不变：
**每一步先讨论、确认后再编码**。

<details>
<summary>早期快照（2026-11-30，已过时，仅作追溯）</summary>

**结论**：单任务采集链路已完成并验证（4 个数据源、20 个启用类型全部真实下载冒烟通过），**唯一阻塞项是批量 `loop` 尚未实现**——配置里已声明 `loop`/`item_arg`，但 `run_fetch` 完全忽略它们。

接手第一动作：向用户确认第 6 节的 4 个决策点，然后实现 `run_loop`。**在用户确认前不要写实现代码**（该项目的硬约定：每一步先讨论、确认后再编码）。

</details>

---

## 1. 任务背景与目标

### 1.1 起源

用户要求重写旧 `darwin-fetch/`（只读参考实现），构建独立的 `darwin-fetcher`。旧实现是 shell 编排 + 内嵌 Python 适配器，新实现改为 Python 应用 + 已发布的 `darwin-*` 库依赖。

### 1.2 范围边界（必须遵守）

- 只做 **fetch（采集）阶段**；清洗/合并已是独立库 `darwin-cleaner` / `darwin-merger`，入库不在范围。
- 旧 `darwin-fetch/` 及其他所有项目目录**只读**，只允许修改 `darwin-fetcher/`（以及单独发布的 `darwin-calendar` / `darwin-collector` / `darwin-symbols`）。
- 不做 shell 批量层（早期计划曾打算用 `darwin-shell` 写 `fetch_batch.sh`，后续决策改为在 fetcher 的 Python 层实现 loop）。
- Python `>=3.12`，CLI 参数统一 kebab-case（`--dry-run`、`--list-types`），旧名 `--fake` 已废弃。
- 密钥永不进代码/文档/日志；运行时从环境变量读取。

### 1.3 工作方式约定（用户明确要求）

- **先讨论、明确后再写代码**；有歧义就列出问，不替用户做假设。
- 简洁回答：先结论，后解释；需要时再给推理。
- 一个对话里已允许的操作无需再问；临时文件可直接删，其他文件删除需确认。
- 外科手术式修改；DRY 但不过度抽象；依赖越少越好；关键路径必须有测试；公开接口写 docstring；注释解释"为什么"。
- 所有新决策记入文档。

---

## 2. 项目地图

| 目录 | 角色 | 本地版本 | PyPI 最新（2026-11-30 核实） | git 状态 |
| --- | --- | --- | --- | --- |
| `darwin-fetcher/` | **主战场**：单任务采集应用 | 0.1.0 | **未发布（404）** | 仅 Initial commit，全部新文件 untracked，**未提交** |
| `darwin-collector/` | SDK 调用、策略、类型化异常 | 0.1.4 | 0.1.4 ✅ | clean，已发布 |
| `darwin-calendar/` | 交易日查询与日期工具 | 0.1.0 | 0.1.0 ✅ | clean，已发布 |
| `darwin-symbols/` | 缓存式 A/港/美股代码表 | 0.1.0 | 0.1.0 ✅ | clean，已发布 |
| `darwin-fetch/` | 旧参考实现，**只读** | — | — | — |
| `darwin-cli` / `darwin-config` / `darwin-logger` / `darwin-shell` | 已发布依赖 | — | 0.3.2 / 0.3.3 / 0.1.4 / 0.1.0 | — |

> `darwin-common`（旧实现使用）**未发布到 PyPI**，其能力由 `darwin-config`/`darwin-cli`/`darwin-logger` + 本地薄 parquet 写入器替代。

---

## 3. 已完成工作（按库）

### 3.1 darwin-calendar 0.1.0（已发布）

- 文件：`src/darwin_calendar/{__init__,constants,exceptions,core,format,chunks,ranges}.py`。
- 公共 API：`is_trading_day`、`previous_trading_days`、`trading_days_in_range`、`next_trading_day`、`get_last_trading_day`、`get_calendar`、`compact_date`、`normalize_date_input`、`parse_flexible_date`、`chunk_days_range`、`chunk_months_range`、常量 `CST` / `DATES_LIST` / `DATES_SINGLE` / `DATES_RANGE`。
- 基于 `exchange_calendars>=4.13`，不分发静态日历数据；XSHG 覆盖自 1990-12-03 起。

### 3.2 darwin-collector 0.1.4（已发布）

- 适配器子包：`baostock` / `massive` / `finzdata` / `yfinance` / `tushare` / `ftshare` / `tickflow` / `ohlcvault`。
- 新增 `MassiveAdapter`（需 `from darwin_collector.adapters.massive import MassiveAdapter`）。
- `CollectRequest(method, params, policies, credentials, fake)`；`AdapterManager`；`DataFrame.attrs`；KeyPool 支持逗号分隔多 key 轮转。
- 全量测试 150 passed。`option_chain` 有参数/返回值缺陷（应传 `date` 且返回 `Options` 对象），**用户明确要求先忽略**。

### 3.3 darwin-symbols 0.1.0（已发布）

- 公共 API：`get_symbols(region=None, exchange=None, type=None, symbol=None)`、`lookup`、`snapshot_info`、`update`、`get_static_codes`。
- `region`：`cn`/`us`/`hk`；`type`：`stock`/`etf`/`index`/`commodity`。
- `symbol` 主键是**源原生代码**：A股 `600000.SH`、港股 `00005.HK`、美股 `AAPL.US`、指数 `100.DJIA`。这是 loop 映射的关键输入（见 6.5）。
- `get_symbols` 首次调用自动下载并缓存（7 天 TTL），缓存位置 `platformdirs.user_cache_dir("darwin-symbols")`。
- 默认不按 `list_date`/`delist_date` 过滤（避免幸存者偏差），由调用方显式决定。
- **重要**：`darwin-fetcher/pyproject.toml` 目前**尚未声明** `darwin-symbols` 依赖，实现 loop 前必须补上。

### 3.4 darwin-fetcher 0.1.0（本地未提交、未发布）

四源配置与真实下载均已验证：

| 源 | 启用类型 | 说明 |
| --- | --- | --- |
| baostock | 8 | `stock_daily`、`stock_adj_daily`、`stock_hist`、`stock_adj_hist`、`stock_index_hist`、`stock_index_single`、`stock_hist_5m`、`etf_daily`（`stock_code_meta`、`stock_single_5m` 已删除） |
| massive | 3 | `stock_us_daily`（grouped，一次取全市场原始 OHLCV）、`stock_us_hist`（逐 symbol）、`stock_us_code_meta` |
| finzdata | 4 | `stock_us_adj_daily`（`adjust=all` 含分红+拆股复权，REST 逐 symbol，多 key）、`stock_us_profile`、`stock_us_fundamentals`、`stock_us_valuation` |
| yfinance | 5 | `stock_us_daily`（`download(auto_adjust=false)`，保留 `Close`+`Adj Close`）、`stock_us_hist`、`stock_us_info`、`stock_us_actions`、`stock_us_financials`；`stock_us_1m` 禁用 |

合计 **23 个配置类型（20 启用、3 禁用）**。真实下载验证：Massive 12,468 行、FinzData adj `282.117`、yfinance 各启用类型 exit=0；离线测试历史记录 60 passed。

---

## 4. darwin-fetcher 代码结构

### 4.1 文件职责

```
src/darwin_fetcher/
├── __init__.py           版本号
├── constants.py          退出码协议、SCHEMA_VERSION="1"、CONFIG_DIR、SHARE_DIR
├── errors.py             FetchError 层次 + exit_code_for_exception()
├── dates.py              darwin-calendar 薄封装 + 跨源日期转换（iso_date/millis_to_iso/date_window_kwargs）
├── config.py      darwin-config DSL 加载 + 配置访问器
├── request.py            参数唯一入口 normalize_params()（全链 walk） + build_request()
├── fetcher.py            run_fetch()：单任务编排（核心）
├── writer.py             parquet + manifest 原子写
├── actions/
│   └── load_type_params.py   校验 source/type，动态注入参数
│                              （--list-types 在 run_fetch 内联处理，见 §7）
├── adapters/             十个 vendor 适配器 + _util.py（clean_kwargs）
├── middlewares/          source 专属 clean middleware（按 {source}.py 分文件）
│   ├── _common.py            unit_fill_symbol（从采集单元填 symbol）
│   └── __init__.py           SOURCE_MIDDLEWARES 固定顺序 + read_options_for()
├── share/                三层第三层：可直接运行的 Python 入口
│   ├── __init__.py
│   ├── _entry.py             两个入口共用的 run_cli()（配置/日志/退出码顺序）
│   ├── fetch.py              CliApp 构建、main()（darwin-fetch）
│   └── clean.py              clean 阶段 main()（darwin-clean）
└── config/
    ├── app.json                  mount="" 全局设置
    ├── fetcher.json              mount="fetcher"：sources/storage/cli
    ├── adapter.json              mount="adapter"：公共 defaults + auth
    ├── adapters/*.json           十个源（glob 加载，加源不用改代码）
    ├── cleaner.json              mount="cleaner"：clean 输出布局 + cli_args
    ├── clean.d/*.json            clean 契约（glob）
    └── cleaners/*.json           mount="cleaner.<source>"：fetch type -> clean type 映射（glob）
tests/
├── conftest.py, fakes/fake_adapter.py
├── unit/{test_config,test_credentials,test_errors,test_request,test_writer}.py
├── integration/{test_fetch_pipeline,test_live_baostock}.py
└── contract/test_contracts.py
```

### 4.2 配置 DSL（关键坑）

- 加载顺序**必须**是两步：`init_config(files=[str(app.json)])` → 再对每个带 `mount` 的文件 `add_config(str(path))`。用 `init_config(files=[...])` 加载全部会静默忽略 in-file `mount`。
- `init_config(files=...)` 只接受 `str`，不接受 `pathlib.Path`（会报错）。
- 加载顺序：`fetcher.json`、`adapter.json`、`cleaner.json`（三者固定），随后 `adapters/*.json`、`clean.d/*.json`、`cleaners/*.json` 三组按文件名排序 glob。每个 `adapters/<source>.json` 自己 `import ../adapter.json` 并 `mount` 自己的子树；每个 `cleaners/<source>.json` `mount` 到 `cleaner.<source>`，所以组内顺序无关，加源/加契约都不用改 `config.py`。
- DSL 支持 `mount`、`import`、`merge: ${this...}`、`${root...}`；用户配置文件最后加载以覆盖默认值。
- 访问器：`config.type_config()` / `list_types()` / `sources()` / `setting()` / `auth_config()` / `cli_args()` / `other_args()` / `cli_constraints()`。

### 4.3 日期预处理链（`request.py`）

顺序不可随意调整：`canonicalize_param_keys`（kebab→snake）→ `normalize_dates_in_params` → `expand_date_range_in_params`（由 `date` 派生 start/end）→ `ensure_year_month_in_params` → `compact_dates_in_params` → `ensure_exclusive_end_in_params`（派生 `end_date_next`，供 yfinance 的 exclusive end）→ `render_template`。

`DATES_KEYS` 来自 `darwin_calendar.DATES_LIST`。未解析的占位符抛 `ConfigError`。

### 4.4 数据契约

- 路径：`{raw_dir}/{source}/{path_dir}/{filename}.parquet`，`raw_dir = ${root.storage.data}/raw`。
- `path_dir` 公共模板含 `{source}`，**不含 `{year}`**：
  - daily/single/meta（声明 `--date`）：`{source}/{type}/{date_c}`
  - hist：`{source}/{type}/{start_date_c}_{end_date_c}`
  - 快照类（不声明 `--date`，meta/single）：`{source}/{type}/{datex_c}`
- `filename`：daily=`{date_c}`、hist/single=`{symbol}`、meta=`{type}`。
- **日期占位符分两组**（详见 §11.11）：`date` 系列是**交易日**（`date`/`date_c`/
  `start_date`/`end_date`/`start_date_ms`/`end_date_ms`，UTC+8 毫秒界）；`datex`
  系列是**运行日**（`datex`/`datex_c`/`datex_ms`/`datex_ms_end`，交易所当地时区）。
- 每个 parquet 旁有 `<parquet>.meta.json`（manifest 扁平字段 + `schema_version="1"`），字段含 `run_id`、`status`、`exit_code`、`rows`、`columns`、`params`（仅 fetch 参数）、`data_hash`、`data_size_bytes`、`started_at`、`finished_at`、`duration_seconds`；**不存路径、不存 wrapper 参数**（D23）。
- writer 通用修复：非默认索引先 `reset_index()`；列名写盘/manifest 前统一 `str(c)`（解决 yfinance financials 的 `Timestamp` 列名导致 JSON 序列化失败）。

### 4.5 凭据

- `auth_config(source)` 读取 `adapter.{source}.auth`；`env` 字段给出环境变量名；运行时 `os.environ.get()`；**绝不打印 key 值**。
- `required=true` 但无 key → `ConfigError`。
- 逗号分隔多 key 原样传 `credentials={"api_key": value}`，由 collector KeyPool 拆分轮转（FinzData 免费层每 key 每天 1000 次）。
- `.env` 文件位置：`darwin-fetcher/.env`，含 `TUSHARE_TOKEN` / `TICKFLOW_TOKEN` / `FTSHARE_API_KEY` / `FINZDATA_API_KEY` / `MASSIVE_API_KEY`（**值不得写入任何文档或代码**）。

### 4.6 CLI

- console script：`darwin-fetch = darwin_fetcher.share.fetch:main`、
  `darwin-clean = darwin_fetcher.share.clean:main`；与 `*_batch.sh` /
  `*_wrapper.sh` 构成三层结构，第二层通过这两个入口执行单任务。
- 参数在 `fetcher.json` 的 `cli.cli_args` / `cli.other_args` 定义；`--type` 用 `load_type_params` action 动态注入 `symbol`/`start-date`/`end-date`。
- `--list-types` 在 `run_fetch()` 内处理而非 Action：`darwin-cli 0.3.2` 中 bool Action 默认 False 会阻止 `--help` 短路。`--type` 也非必填（否则与 `--list-types` 冲突），由 `run_fetch` 校验。
- 退出码：`0` OK、`1` 错误、`2` 配置、`3` 网络/限流、`4` 认证、`5` skip(mindate)、`6` exists、`7` unsupported、`130` 中断。

---

## 5. 关键决策记录（含理由）

1. **只做 fetch，先 baostock；再逐个源真实下载验证**。避免一次性迁移全部类型导致不可验证。
2. **配置由 `darwin-config` DSL 表达**，不沿用旧实现的 JSON 加载器（半兼容会成维护陷阱）。
3. **交易日历独立为 `darwin-calendar` 并发布**，不迁旧 `stock_calendar` 类型。
4. **Python ≥3.12**；CLI 统一 kebab-case；`--fake` 改名 `--dry-run`。
5. **公共 `path_dir` 含 `{source}`、去掉 `{year}`**；保留 parquet + manifest 契约以便现有 `data/` 断点可读。
6. **Massive 一次拿全市场原始 OHLCV**；`adjusted=true` 只调拆股、不调分红，因此全复权价交给 FinzData。
7. **FinzData 不设 `stock_us_daily`**（原始日线由 Massive 提供）；用多 key 采集 `adjust=all` 复权价。MCP `get_bars` 不返回复权价且忽略 `adjust`，故用 REST。
8. **yfinance 按优先级接入单日截面/adj/日线/画像/actions/financials；禁用 1m**；后按用户反馈删除 `stock_us_adj_daily`——`stock_us_daily` 已同时保留 `Close` 与 `Adj Close`。
9. **MCP 调研结论**：MCP 作为独立数据服务，不融入 collector 的采集链路。
10. **三市场收盘后最早全市场截面**：A股/港股东财快照，美股 Massive grouped EOD；无单一源覆盖三市场。AKShare 确实自动翻页但依赖重，建议自写轻量分页（尚未实现）。
11. **不做 shell 批量层**；loop 在 fetcher 的 Python 层实现（与早期 `darwin-shell` 计划不同，以本条为准）。

---

## 6. 【已解决·历史记录】原阻塞项：loop 未实现

> ✅ **已作废**：D12 决定 Python 层不做 loop，批量循环改在 shell 编排层实现；D21 指数代码
> 来自 `darwin-symbols`，D24 完成展开/执行解耦（`batch.sh` 纯输出 + `worker.sh` 统一执行器）。
> 本节的 6.3 实现方案与 6.4 四个决策点均已被第 10 节取代，保留仅作追溯。

### 6.1 旧 fetch 的 loop 机制（可参考的语义）

只读参考实现的以下文件：

- `darwin-fetch/scripts/lib/loop.sh`：定义 `loop_*` 函数，从 `scripts/conf/*.csv` 读代码表。关键函数：
  - `loop_symbols_from_stock_code` / `loop_stock_code`：A股全部股票
  - `loop_symbols_from_stock_code_no_bj`：排除 BJ（baostock 不支持）
  - `loop_index_code`、`loop_us_stock_code`、`loop_hk_stock_code`、`loop_etf_code`、`loop_trade_date` 等
- `darwin-fetch/scripts/lib/fetch_common.sh:get_items_for_type()`（约 447 行）：解析类型的 `loop` 函数名 → 取全量 items → 读 `data/done/fetch/{source}/{type}/{date_key}` 下的 `*.json` / `skip.*.json`（排除 `fail.*`）作为 done_set → 输出差集 pending。
- `darwin-fetch/scripts/lib/batch.sh:batch_run()`（约 212 行）：三层循环 outer(日期) × middle(type) × inner(symbol)，支持 `--limit_outer/middle/inner`、`--max_failures`、`--inner-provider`。
- `darwin-fetch/scripts/fetch_batch.sh`（约 154 行）：用 `types_parse_param "$line" item_arg`，把 inner 项注入 `--$item_arg $item`。
- `darwin-fetch/src/darwin_fetch/fetchers/actions/print_types.py`：机器行格式含 `loop=FUNC,item_arg=ARG`。

### 6.2 新 fetcher 现状

- 配置里**已声明但未实现**：`config/adapter.json` 的 `defaults.hist` 与 `defaults.single` 含 `"loop": "loop_symbols_from_stock_code"`、`"item_arg": "symbol"`；各源类型也声明了具体 loop 名（如 baostock `stock_hist` 用 `loop_symbols_from_stock_code_no_bj`，`stock_index_hist` 用 `loop_index_code`）。
- `fetcher.py:run_fetch()` 完全忽略 `loop`/`item_arg`，只做单任务；`README.cn.md` 第 55 行仍写"由调用方逐 symbol 跑"；设计文档明确"future batch tier will expand symbols"。
- 已具备可复用基础：`run_fetch()` 单任务编排、退出码协议、`EXIT_EXISTS`（文件存在即跳过，可作幂等/断点）、writer 的 manifest。

### 6.3 建议实现方案（待用户确认后执行）

1. 在 `darwin-fetcher/pyproject.toml` 增加 `darwin-symbols>=0.1.0,<0.2`。
2. 新增 `src/darwin_fetcher/loop.py`：`run_loop(args)` 读取 `type_config` 的 `loop`/`item_arg` → 用 `darwin_symbols.get_symbols()` 取列表 → 逐 symbol 调 `run_fetch({**args, item_arg: symbol})` → 汇总 exit code。
3. CLI 增 `--loop`（bool）；`share/fetch.py:main()` 分派到 `run_loop`。
4. loop 名 → 查询映射（放 fetcher 层，不放 darwin-symbols）：
   - `loop_symbols_from_stock_code` → `get_symbols(region="cn", type="stock")`
   - `loop_symbols_from_stock_code_no_bj` → 同上，过滤 `.BJ` 后缀
   - `loop_us_stock_code` → `get_symbols(region="us", type="stock")`
   - `loop_hk_stock_code` → `get_symbols(region="hk", type="stock")` （港股暂无源，可先不接）
   - `loop_index_code` → `get_symbols(type="index")` 或 `get_static_codes("index")`
5. 单测用 fake adapter（不联网），覆盖：列表展开、`.BJ` 过滤、格式映射、exit code 汇总、`--dry-run` 不写盘。
6. 真实小批量验证：每源 1–3 个 symbol。
7. 补 README、发布 `darwin-fetcher 0.1.x`（当前 PyPI 404）。

### 6.4 待用户拍板的 4 个决策（上一轮已提出，用户尚未回答）

| # | 问题 | 推荐 |
| --- | --- | --- |
| 1 | 批量如何触发？ | `--loop` 显式 flag；保持单次 CLI 不变 |
| 2 | 首期展开维度？ | 只展开 symbol；date/start-date/end-date 用单值 |
| 3 | 某 symbol 失败如何处理？ | 继续并汇总 exit code，便于一次看全失败集 |
| 4 | 首期覆盖哪些类型？ | baostock A股 + 美股四源（已验证的源）；不含禁用类型 |

### 6.5 symbol 格式映射（关键坑）

`darwin-symbols` 的主键带后缀（`600000.SH`、`AAPL.US`、`00005.HK`），而各源适配器期望不同：

- baostock：README 与 live 测试使用 `600000.SH`（与 symbols 输出一致）。
- Massive / FinzData / yfinance：README 示例使用 `AAPL`（无 `.US`），yfinance 截面用逗号分隔 `AAPL,MSFT,SPY,QQQ`。

因此美股 loop 必须**剥离 `.US` 后缀**；A股 `.SH`/`.SZ` 保持不变。**不要改 darwin-symbols 的输出格式**，映射放在 fetcher 层。

落地（§20）：`loop_strip_region_suffix` 按 `ctx["region"]` 通用去后缀
（`us → .US`、`hk → .HK`，可由 `ctx["strip_suffix"]` 覆盖），仅美股类型接入；
港股两个源（OHLCVault / TickFlow）以及 clean 契约都要求 `xxxxx.HK`，**港股配置不去后缀**。
clean 侧由 `cleaner.<source>.clean.types.<ft>.symbol_suffix = ".US"` 驱动
`unit_fill_symbol` 幂等补回 `.US`，保证 clean 输出仍是 `A.US` 口径
（`yfinance/gold_us_hist` 的 `GC=F` 是期货代码，不补后缀）。

---

## 7. 已知问题与注意事项

> 状态更新（2026-12-02）：第 1–4 条已处理（见下），第 5–7 条仍适用。

1. ~~未 git add/commit~~ **已提交**：最近提交 `16de892`（darwin-fetcher，D23–D25）、
   `b354966`（darwin-shell queue 模块）。9 个库的 `代码库指南.md` 为早期任务产物，未跟踪、不属本流水线。
2. ~~缺 `darwin-symbols` 依赖~~ **已补**：`pyproject.toml` 含 `darwin-symbols` 与 `darwin-shell`
   及本地 `uv.sources` 映射。
3. ~~文档口径陈旧~~ **已同步（2026-12-02）**：两份 README 重写到 fetch 阶段收口现状；
   `development-plan` / `project-structure` 中英加权威横幅并保留历史正文；本文第 0/6/9 节标注过时。
4. ~~60 passed / 超时~~ **现为 115 项离线测试全绿**（`pytest -m "not live"`，1 live 跳过）。
   Windows 下 pytest 清理系统 Temp 会触发批量删除拦截，用项目内 `--basetemp` 绕开。
5. `darwin-collector` 的 `option_chain` 缺陷用户要求忽略，不要顺手修。
6. `.env` 中的 key 已可用（用户此前激活了 FinzData 邮箱）；不要输出 key 值。
7. 三市场全市场截面调研已完成但尚未落地代码；AKShare 自动翻页已实测确认（此前 grep 误判已纠正）。

---

## 8. 环境与验证命令

- venv：`darwin-fetcher/.venv`（Windows 下解释器在 `.venv/Scripts/python.exe`）。
- 外部依赖：`jq` 必须在 PATH（Git Bash 为 `/usr/bin/jq`）；检查点读写与通知 JSON 组装
  都依赖它，可用 `DARWIN_SH_TOOL_JQ` 显式覆盖。仓库不再附带二进制（§17）。
- 离线测试：`cd darwin-fetcher && .venv/Scripts/python.exe -m pytest -m "not live" -q --basetemp=run/tmp/<name>`
  （Windows 下必须指定项目内临时目录，避免宿主 safe-delete 阈值）
- 真实冒烟：`.venv/Scripts/python.exe -m pytest -m live --basetemp=run/tmp/<name>`
- CLI 示例：
  ```bash
  darwin-fetch --source baostock --type stock_daily --date 2026-11-27 --root /path/to/project
  darwin-fetch --source baostock --type stock_hist --symbol 600000.SH \
    --start-date 2026-01-01 --end-date 2026-01-31 --root /path/to/project
  darwin-fetch --source massive --type stock_us_daily --date 2026-11-27 --root /path/to/project
  darwin-fetch --source finzdata --type stock_us_adj_daily --symbol AAPL \
    --start-date 2025-12-01 --end-date 2025-12-05 --root /path/to/project
  darwin-fetch --source yfinance --type stock_us_daily --symbol "AAPL,MSFT,SPY,QQQ" \
    --date 2026-11-27 --root /path/to/project
  darwin-fetch --source baostock --list-types
  ```
- 编码约定：UTF-8 + LF；Windows 下 Python `write_text` 必须 `newline="\n"`。

---

## 9. 【已作废·历史记录】建议执行顺序（接手后）

> ✅ **已被 10.5 节覆盖**：以下为早期顺序，当前执行顺序见第 10.5 节及其后各阶段记录。

1. 向用户确认 6.4 的 4 个决策点；确认前不写实现代码。
2. 补 `darwin-symbols` 依赖；按 6.3 实现 `run_loop` + `--loop` + 单测。
3. 每源 1–3 个 symbol 真实小批量验证。
4. 更新 README / development-plan 的陈旧口径，补 loop 用法。
5. `darwin-fetcher` 提交 git，按用户指示构建并发布 `0.1.x`（**不自动发布**）。
6. 可选后续：港股源接入、done 统计/调度层、轻量东财分页截面。

---

## 附录 A：退出码协议

| 码 | 含义 |
| --- | --- |
| 0 | 成功或空结果 |
| 1 | 通用/数据错误 |
| 2 | 配置错误（参数、未渲染模板） |
| 3 | 网络/限流，可重试 |
| 4 | 认证失败 |
| 5 | mindate 跳过 |
| 6 | 目标文件已存在 |
| 7 | 不支持的 source/type |
| 130 | KeyboardInterrupt |

### 错误可见性（stderr）

失败原因**同时**写到 stderr 与 sidecar manifest 的 `error` 字段，两侧对称：

| 层 | stderr 标签 | 触发 |
| --- | --- | --- |
| fetch | `FAIL fetch: <Type>: <msg>` | 数据/通用错误、未映射异常 |
| fetch | `SKIP fetch: <msg>` | mindate 跳过 |
| fetch | `CONFIG fetch: <msg>` | 配置错误 |
| fetch | `INTERRUPT fetch: KeyboardInterrupt` | 中断 |
| clean | `FAIL clean:` / `SKIP clean:` / `CONFIG clean:` | 同上（`cleaner.run_clean`）|

例外：**exit 6（exists）不打 stderr** —— 它是设计内的幂等信号，wrapper 据此走 D19 backfill；大批量重跑时打日志会淹没控制台，故保持 manifest-only。

## 附录 B：关键文件速查

- 单任务入口：`darwin-fetcher/src/darwin_fetcher/fetcher.py:run_fetch()`
- 配置加载：`darwin-fetcher/src/darwin_fetcher/config.py:load_config()`
- 请求构造：`darwin-fetcher/src/darwin_fetcher/request.py:build_request()`（参数归一化统一走 `request.normalize_params()`）
- 写盘：`darwin-fetcher/src/darwin_fetcher/writer.py:Writer.write()`
- loop 声明：`darwin-fetcher/src/darwin_fetcher/config/adapter.json`（defaults.hist/single）
- 旧 loop 参考：`darwin-fetch/scripts/lib/loop.sh`、`fetch_common.sh:get_items_for_type()`、`batch.sh:batch_run()`、`fetch_batch.sh`
- 代码表：`darwin-symbols/src/darwin_symbols/api.py:get_symbols()`

---

## 10. 2026-12-01 用户拍板：批量架构、数据源策略与命名规范（权威更新）

> 本节为用户最新决策。**与前文冲突处以本节为准**；第 6.3 节 run_loop 方案作废；development-plan 第 5 步（darwin-shell 批量调度）重新生效。

### 10.1 架构与调度

- **D12（覆盖决策 11）**：Python 层不做 loop，批量循环只在 **shell 编排层**实现。三层架构固定为：shell 编排循环 → wrapper 断点/重试/调 CLI → python 单任务（认证/限流走 collector）。
- **D13**：主备源**不在下载层体现**（主备都抓），主备裁决只在 select 阶段处理数据时做（对应 darwin-merger 的谱系/权重机制）。
- **D16**：`realtime` 改名 **`snapshot`**；daily 与 snapshot 每天抓**两次**：闭市后尽早一次 + 1 小时后一次（保证数据可靠）。

### 10.2 数据源策略

- **D15**：每种数据类型**至少一个主源**，备用源属于推荐；某源仅当提供其他源没有的字段时才有抓取必要。核心原则：**稳定、数据互补**。
- 主源优先级：A股 `tushare > baostock > ohlcvault > tickflow > ftshare`；港股 `ohlcvault > tickflow`；美股 `massive > yfinance > finzdata`。
- **D14**：美股日截面用 massive 拉取；复权数据拟从 finzdata 的 **MCP 接口**获取，用于计算美股 `adj_factor`。
  - ⚠️ **待验证**：决策 7 曾调研「MCP get_bars 不返回复权价且忽略 adjust」。若实测 MCP 无 adj 能力，回落 REST `adjust=all`（现 `stock_us_adj_daily` 方案）。

### 10.3 核心数据清单（D17）

A股/ETF/港股/美股的 daily + hist OHLCV；A股重要指数；世界各地主要指数；A股个股基本面；回测用 1m/5m 数据；`stock_index_single` 保留。

### 10.4 type 命名规范（D18；语序 2026-12-04 按 11.6 修订）

格式（**region 紧跟 asset**，实测 14/14 存量唯一语序，守门已锁定）：
`{交易类型 stock|etf|gold}_{区域 cn省略|hk|us}_{数据类型（ohlcv 省略）}_{周期 daily|hist|snapshot|meta}`

- 周期枚举按 D17 补充：`single`（stock_index_single 保留）、`5m`/`1m`（回测数据，最终写法待确认）。

现有 23 类型对照（阶段 2 盘点基线；**2026-12-01 已落实**）：

| 现名 | 判定与处置 |
| --- | --- |
| stock_daily / stock_adj_daily / stock_hist / stock_adj_hist / etf_daily | ✓ 合规 |
| stock_index_hist / stock_index_single | ✓（single 进周期枚举） |
| stock_us_daily / stock_us_hist / stock_us_adj_daily / stock_us_profile / stock_us_fundamentals / stock_us_valuation / stock_us_info / stock_us_actions / stock_us_financials | ✓ 合规 |
| stock_code_meta（已删除）、stock_us_code_meta（禁用） | darwin-symbols 接管代码表 |
| stock_hist_5m | **已启用**（5 分钟 K 线，输出契约 `stk_5m`）；stock_single_5m 已删除 |

按 D17/D16/D14 待新增类型（源均为 collector 已有适配器，fetcher 需新增配置）：

| 新类型 | 主源 | 状态 |
| --- | --- | --- |
| stock_hk_daily / stock_hk_hist | ohlcvault | **已接入**（启用）；tickflow 备用 disabled |
| stock_hk_snapshot | 东财类快照源 | 待选型 |
| stock_snapshot（A 股） | ftshare `stock_daec_stocks` | **已接入**（D20a，改名自 stock_realtime） |
| etf_snapshot / stock_us_snapshot | 各市场快照源 | 待选型 |
| tushare 系 A 股类型（stock_daily/hist、adj、fundamentals、market、limit、suspend、index_daily、index_basic、gold_daily/hist 共 17 个） | tushare | **已接入**（全部启用；`.env` 已有 TUSHARE_TOKEN） |
| stock_hist_1m / stock_single_1m | tickflow | **已接入**（disabled，回测启用时开） |
| index_*（国际主要指数） | 待选型 | 待选型 |

### 10.5 新执行顺序（覆盖第 9 节）

1. git 提交现有全部工作（含本节决策）。
2. 路径/断点契约：`data/done/[fetch|clean|select|derive|load]` 五段规范成文，先实现 fetch 段。
3. type 盘点：按 10.4 落实重命名/禁用/新增；接入 tushare、ohlcvault、tickflow 配置。
4. shell 三层：wrapper（断点/重试/调 CLI/写 done）→ 编排层（darwin-shell loop / process::parallel / checkpoint / stats / notify + snapshot 双抓取时刻表）。
5. 验证：离线测试 → 每源小批量 → 单日全市场切片；文档同步；（可选）发布。

### 10.6 断点写入归属（D19，2026-12-01 补充）

- **D19**：`data/done` 断点文件的**判定与写入全部归 shell wrapper 层**；
  Python 层（`run_fetch()`）无状态——只负责采集、落盘 parquet+manifest、
  返回退出码，不读不写 `data/done`（`src/darwin_fetcher/done.py` 已删除）。
- 推导规则：断点记录的**抓取事实**是 **(退出码, manifest) 的纯函数**——
  rows/status/exit_code/error/data_hash 取自 manifest（成功、空结果、失败
  均落 manifest-only 记录），断点路径由 manifest 自身定位（manifest 名去掉
  `.meta.json` = 数据文件名，父目录 = date_key）。wrapper 补充
  stage/source/type/data_path/manifest_path/hash 快照/cmd/调用时刻。
  仅有 raw/manifest 而断点丢失时只能**语义等价**重建：`cmd` 与调用时刻属
  批次场景，重建记为 `cmd: []`、`rebuilt: true`（D23 修正了 D19 的
  "逐字节一致"口径）。
- 无 manifest 的早期失败（配置/类型错误）由 wrapper 依自身调用坐标记录，
  前缀恒为 `fail.`。
- 权威规范：`docs/done-contract.cn.md`（已按 D19 重写第 4/5 章）。

### 10.7 阶段 2 缺口盘点拍板（D20，2026-12-01）

对照 old-fetch 全部 52 个类型与新 fetcher 的盘点结论，用户拍板：

- **D20a**：`stock_realtime` 改名 **`stock_snapshot`** 并保留。已落地为
  `config/adapters/ftshare.json`（主源 ftshare `stock_daec_stocks` 全市场快照，
  cross-section/daily 类）。snapshot 双抓时刻表见阶段 3。
- **D20b**：`etf_hist` / `etf_adj_hist` 保留，落地 ftshare
  （`etf_candlesticks` / `etf_adjust_factor`，loop=`loop_symbols_from_etf_code`）；
  `etf_single` 已删除（2026-12-03 用户清理；不再保留备用类型）。
- **D20c**：zzshare 接入**后置**——待阶段 3 完成后再评估（候选：snapshot 主源
  替代 ftshare、龙虎榜/涨停复盘/情绪/板块/资金流/PIT 财务六类新增）。
- 其余旧有新无类型处置：`stock_calendar*` → darwin-calendar（不迁移）；
  `stock_code*` / `etf_code` → darwin-symbols（不迁移）；`stock_corp`、
  `stock_sw/stock_sw_member`、`fund_code/fund_corp` **待后续拍板**，未接入；
  国际指数旧 `stock_index_hist_global` / `stock_index_single_global`
  **均已接入**（D28，见 §11.12），新名 `ftshare.stock_index_global_hist`
  与 `ftshare.stock_index_global_single`，同用 `stk_index_ohlcv_global`：
  hist 负责回补，single 负责每日增量。
- 10.5 第 2 步相应调整：fetch 段断点写入随第 4 步 wrapper 实现一起交付，
  Python 侧仅保留契约文档与测试。

### 10.8 阶段 4：真实小批量验证（2026-12-01）

**验证矩阵**（wrapper 单元级，`--root .`，全部经 uv 环境）：

| 源 | 类型 | 结果 |
| --- | --- | --- |
| tushare | stock_daily@2026-11-30 | `done.` 5578 行 / 250 KB |
| tushare | stock_hist@600000.SH (11-20~11-30) | `done.` |
| tushare | stock_index_daily@2026-11-30 | exit 2（见发现 4） |
| ohlcvault | stock_hk_daily@2026-11-27 | `done.` 2188 行 |
| ohlcvault | stock_hk_daily@2026-11-30 | `empty.`（当日数据尚未发布，见发现 5） |
| ohlcvault | stock_hk_hist@00700.HK | `done.` |
| ftshare | stock_snapshot@2026-11-30 | `done.` 5581 行 / 1 MB |
| ftshare | etf_hist@510300、etf_adj_hist@510300 | `done.` |
| batch 双抓 | stock_snapshot@2026-11-27 两轮 | 第一轮 done=1，第二轮 skip=1（断点零重复抓） |

**发现与修复**（均已落地）：

1. **shell 不加载 .env**（旧项目 common.sh 有、新项目缺失）。已在
   `scripts/lib/common.sh` 增加 `dfx::load_env_file`（不覆盖已有环境变量、
   跳过注释/空行/export 前缀、去引号），common.sh 加载时自动执行。
2. **SDK 依赖缺失**：fetcher 主依赖补齐 `tushare>=1.2`、`ftshare`、
   `ohlcvault[pandas]`、`tickflow`、`six>=1.16`（tushare 1.4.x 隐式依赖
   six 未声明，ImportError 被适配器统一报成"SDK 未安装"，易误导）。
3. **内嵌 python 环境不一致**：`fetch_batch.sh` 三处 heredoc 与 done.sh 的
   manifest 字段读取原先用裸 `$DFX_PYTHON`（全局 python 无项目依赖）。
   新增 `dfx::py`：当 `DARWIN_FETCHER_BIN` 为 `<前缀> darwin-fetch` 包装
   形式时自动继承前缀（如 `python -m uv run python`）；显式
   `DARWIN_FETCHER_PYTHON` 仍最高优先。测试覆盖三种分支。
4. **stock_index_daily 是 per-index loop 型**：kwargs 含 `ts_code={symbol}`，
   而传 `--date` 单跑因 symbol 缺失直接 exit 2（早期配置失败，符合协议）。
   batch 展开需提供指数代码表（`--symbols-file`），不能用
   `--symbols auto`（darwin-symbols 的 stock 列表不含指数）。**待拍板**：
   指数代码表来源（darwin-symbols 新增 index 类型 vs 手工清单）。
5. **ohlcvault 港股日线存在发布延迟**：同日 19:21 抓 11-30 得 0 行（交易所
   11-30 为交易日），11-27 正常 2188 行。快照式抓取应对近期日期容忍
   `empty.` 并在次日重抓（empty. 是终态，需 `--overwrite` 或清断点）。
6. **tushare 偶发空结果**：一次运行 API 抖动返回 0 行（exit 0 → `empty.`），
   同参数重试得 5578 行。与发现 5 同理：`empty.` 终态语义对"上游临时无
   数据"与"上游抖动"不可区分，双抓调度靠 fail. 补抓覆盖不到这种情况。
   备选方案（未实施）：snapshot 类型的 empty. 允许当日重试。

**测试**：87 项离线 + 新增 3 项 common.sh 用例（.env 加载/dfx::py 前缀/
dfx::py 回退）= 90 项全绿。真实网络验证依赖本机代理状态，代理对部分
域名（api.tushare.pro）间歇性故障时会出现连接超时，属环境问题非代码问题。

### 10.9 阶段 4 拍板落地（D21/D22，2026-12-01）

- **D21**：`stock_index_daily` 的指数代码**从 darwin-symbols 获取**。
  配置改为 loop 型（`loop: loop_index_code`，merge `defaults.hist`，
  kwargs `ts_code/{symbol} + start/end`）；`fetch_batch.sh` 的
  `symbol_type_for_loop` 对含 `index` 的 loop 名返回 `index`，
  `--symbols auto` 即 `get_symbols(region='cn', type='index')`
  （12 支：上证指数/沪深300/中证500/中证1000/上证50/创业板指等）。
  真机验证：12/12 单元 `done.`（11-20~11-30，每支 7 行）。
- **D22**：单日重抓 `empty.` 与 `fail.` **都重试**。`empty.` 语义改为：
  当日（UTC）可重试、隔日自动终态——适配上游数据发布延迟
  （ohlcvault 港股日线当日晚发布、tushare 偶发空抖动）。
  `is_processed` 按 `finished_at` 日期判定；`done-contract` 双语已同步。

**过程中发现并修复的两个结构性 bug**：

1. **断点作用域泄漏（严重）**：hist/loop 类型全部单元共享同一
   `{date_key}/` 目录，而 `is_processed`/`clear`/`write` 互斥清理均为
   目录级 glob——首个单元落 `done.` 后其余单元全部被误挡、`--overwrite`
   会清掉兄弟单元断点、写入会删光兄弟断点。daily 类型每单元独占目录
   故阶段 3 离线测试未暴露。修复：三者均按 `{filename}` 精确作用域；
   新增 2 个回归测试（共享目录兄弟互不干扰、写入保留兄弟断点）。
2. **exit 6 覆写 manifest**：存在性门（parquet 已存在）触发时，
   `run_fetch` 的 FetchError 分支把已有成功/空 manifest 覆写成
   `failed`，破坏 D19 幂等补录的证据链。修复：exit 6 且 manifest 已存在
   时**不写** manifest-only 记录。

**配套变更**：

- darwin-symbols `normalize_tickflow` 补 symbol 去重（上游 universe 重叠
  导致 `01541.HK` 重复、整个 symbols 加载失败）；fetcher 的 pyproject 增
  `[tool.uv.sources]` 将 darwin-symbols 指向本地 checkout（editable），
  以便修复即时生效——后续可将该模式推广到其余 darwin-* 库。
- `fetch_batch.sh` 的 symbols heredoc：按 DataFrame 列迭代（原按 dict
  迭代拿到的是列名），并用 `redirect_stdout` 隔离冷缓存时 tickflow/
  ohlcvault 客户端打到 stdout 的横幅，避免污染 symbol 列表。
- 测试：96 项离线全绿（+2 作用域回归用例）。

### 10.10 batch 编排语义对齐 old-fetch（2026-12-01）

用户指出新 `fetch_batch.sh` 的编排模型与旧版不符：旧版是**全局匹配所有
`(source, cat, type)`、按 source 分组并行（`batch_parallel --groups $SOURCES`）、
源内 category/exchange/type 串行**；新实现却是"单 source + 显式 types +
源内单元 `--jobs` 并行"。源内并行会放大请求速率 N 倍（`rate_limit.interval`
是进程内的，每个并行单元各持一个实例），与源配额语义冲突。

**重写后的编排模型**：

- 匹配：`dfx::py` 枚举配置矩阵全部 `(source, type, loop, enabled)`，
  经 `--source S1,S2` / `--no-source` / `--types t1,t2` / `--no-types`
  逗号列表过滤（不传 = 全量，与旧版 `--cat/--source/--type` 同构）；
- 源间并行：每 source 一个后台组进程，`--jobs N`（默认 4）= 并行组数上限；
- 源内串行：组内逐单元调用 wrapper，单进程 ⇒ interval 精确生效；
- 日历按 type 区域自动推导（cn→SSE / hk→HKEX / us→NYSE），
  `--calendar` / `DARWIN_FETCHER_CALENDAR` 可覆盖；
- 汇总：每源一行 `SUMMARY source=<s> ...` + 全局 `SUMMARY total=...`；
  无 WRAPPER_RESULT 行的单元落合成 NO-RESULT 记录（wrapper 崩溃可见）。

**重写过程中修复的三个隐蔽 bug**：

1. **Windows CRLF**：python 文本模式 stdout 在 Windows 管道下把 `\n` 翻译成
   `\r\n`，`read` 后最后字段带 `\r` 永不匹配（如 enabled 永远 ≠ "1"）。
   修复：三处 heredoc 统一 `sys.stdout.reconfigure(newline="\n")`。
2. **IFS 空白折叠**：`IFS=$'\t' read` 中 tab 属于 IFS 空白字符，连续 tab
   折叠成一个分隔符（`a\t\t1` 只读出两个字段，空 loop 字段丢失）。旧版用
   `cut -f` 不受影响；新版 TSV 全部改用 `|` 分隔符 + `IFS='|' read`。
3. **`$GROUPS` 是 bash 特殊变量**（当前用户补充组 ID 数组，MSYS 下
   Administrator 主组 GID=197121），赋值被 bash 忽略——变量改名
   `GROUP_COUNT`。症状曾是日志里恒定打印 197121。

**测试**：+3 用例（跨源匹配两个组各自 done、`--source` 白名单、
`--no-source` 黑名单）= 97 项离线全绿。`cron/fetch.cron.example` 重写：
A股收盘抓合并为单条跨源命令（3 源并行），日历默认自动推导。

### 10.11 manifest / done 边界重划（D23，2026-12-02）

- **manifest（python 拥有）**：只记录 fetch 参数与抓取前后事实——
  `params`（source/type/date/symbol/start-end/overwrite/csv，不含 root/
  outfile/manifest/cmd）、rows/columns、parquet `data_hash`/size、
  status/exit_code/error、run_id/时间戳；**删除 `data_path`**。manifest
  与 parquet 同目录同名（`<parquet>.meta.json`），整对迁移无需改写。
- **done（wrapper 拥有）**：记录批次场景——root-relative `data_path` /
  `manifest_path`、`data_hash` 快照、当时 wrapper 调用的 `cmd`（JSON argv
  数组，脚本路径与项目内 `--root` 相对化）、stage/source/type/date_key/
  unit、wrapper 调用时刻；rows/status/exit_code/error/hash 是从 manifest
  投影的快照。冲突时 fetch 事实以 manifest 为准，批次决策以 done 为准。
- **hash 漂移**：done 的 hash 快照与 manifest 权威 hash 非空且不等 ⇒
  断点失效并重抓；旧记录无 hash 或 manifest 缺失按未知处理。
- **D19 口径修正**：`cmd` 属批次场景，不能从 manifest 反推；重建（exit 6
  补录）写 `cmd: []`、`rebuilt: true`，只承诺**语义等价**，不再承诺
  "逐字节一致"。权威规范 `docs/done-contract.cn.md` 第 4/5 章已同步。
- **实现**：`writer.py` / `fetcher.py` / `scripts/lib/done.sh` /
  `scripts/fetch_wrapper.sh`；`common.sh` 导出 `DFX_PROJECT_DIR` 供 argv
  相对化；单测与集成测试同步。
- **manifest 路径依赖清除（D23 收尾）**：`Writer.manifest()` 不再接收任何
  路径参数，改收 `data_hash`/`data_size_bytes` 标量；新增模块级
  `hash_data_file()` 由写入流程算出事实后注入；`write_manifest_only()`
  删除 `data_path`（失败/跳过场景 hash 恒空）。测试用 `inspect.signature`
  固化"构造函数无 path 参数"。

### 10.12 展开与执行解耦（D24，2026-12-02）

- **纯输出展开**：`scripts/lib/batch.sh` 的 `dfx::batch::expand` 只向 stdout
  写 `task_id|source|type|args`，不落盘、不执行 wrapper；`fetch_batch.sh`
  新增 `--print-tasks` 直接打印任务列表并退出，展开结果可脱离网络/磁盘单测。
  `task_id` 与 wrapper 的 `UNIT_TAG` 同源（`source/type@date|symbol`）。
- **统一执行器**：`scripts/lib/worker.sh` 的 `dfx::worker::run` 封装
  darwin-shell `dsh::process::parallel`；fetch 组 `max-parallel=1`（源内串行，
  守住 `rate_limit.interval`），`skip-codes=5,6`（skip/processed 不计失败），
  不开 `max-failures`。未来 clean 组复用同一函数只改 `max`。
- **darwin-shell 加载三坑（MSYS/Git Bash）**：① `DARWIN_SH_TMPDIR=/tmp`
  绕开 safe-delete 对混合 Windows 路径的 `rm -rf` 拦截；② 调用方须先
  `declare -A` 声明 `--into` 数组，否则 nameref 赋值静默失败；③ parallel
  必须直接调用（不能包 `$(...)`），否则统计留在子 shell。库目录由
  `DFX_PROJECT_DIR/../darwin-shell` 推导，`DARWIN_SH_LIB_DIR` 可覆盖。
- **已知限制**：darwin-shell 的 `wait -n` 在 MSYS 下要等整批同一波次结束
  才返回，并发度仍是 `max`（曾有界 2 路重叠已验证），但波次切换有延迟；
  不影响正确性与源内串行语义。
- **测试**：+6 用例（golden 任务列表、过滤/loop、无磁盘副作用、skip 分类、
  有界并发、新库语法）= 105 项离线全绿（1 live 跳过）。SUMMARY 日志格式与
  退出码保持兼容，现有 batch/cron 行为不变。

### 10.13 wrapper 出口事件：生产者能力（D25，2026-12-02）

- **darwin-shell 新增 `queue.sh`**（已提交到 darwin-shell 仓库）：通用文件
  队列 `init/push/lease/ack/fail/count/prune/reap`，四态 pending/leased/done/failed，
  lease 用原子 `mv` 抢单并刷新 mtime，`reap --age-minutes N` 把超时租约退回
  pending（崩溃消费者自愈）；payload 原样存储不解释 schema；注册 MODULES /
  bootstrap 白名单 / README 中英 / tests/test_queue.py（darwin-shell 全套绿）。
- **darwin-fetcher 新增 `scripts/lib/events.sh`**：`dfx::event::emit_done` 从
  刚写的 done 记录 + manifest 构造事件 JSON（python 转义），经 dsh::queue::push
  原子发布为独立 spool 文件；job id = 清洗后的 task_id + UUID。
- **投递矩阵（用户拍板）**：仅写 `done.` 后投递（正常 done 与 exit 6 补录的
  done，后者 `event_kind=backfill`）；`empty./fail./skip./processed/`130/崩溃/
  dry-run 全不投。未设 `DFX_EVENT_QUEUE_DIR` 则完全 no-op。
- **容错**：队列故障只 `WARN event`，绝不影响 fetch 退出码；消费者按
  `(task_id, data_hash)` 幂等。
- **2026-12-03 用户拍板：默认启用**：`fetch_batch.sh` 默认设
  `DFX_EVENT_QUEUE_DIR=$ROOT/data/queue/fetch-done`（显式 env 优先），每成功单元
  后调 `utils/clean_consumer.sh --max 1`，批次末尾再 sweep 兜底 → 一条命令完成
  抓取+清洗。`--no-clean` / `--dry-run` 恢复纯抓取；`clean_batch.sh` 仍是对账兜底。
  此前实测未触发清洗的根因即 batch 从未设置该变量、也没有消费者在跑。
- **测试**：+10 用例（成功/backfill 投递、5 类非 done 不投、processed 不重复
  投、禁用 no-op、队列不可写不影响 fetch），darwin-fetcher 115 项离线全绿。

### 10.14 fetch 阶段深度验证：单日全市场切片（2026-12-02）

- **范围**：交易日 2026-11-27，隔离 root，15 个日频截面任务 / 6 源 / 12 类型
  （tushare 8 + baostock 3 + ftshare/massive/ohlcvault/yfinance 各 1），
  `--jobs 6` 源间并行、源内串行；设 `DFX_EVENT_QUEUE_DIR` 观察事件。
  全量 `--symbols auto` 展开达 190,056 任务（hist/loop × 逐 symbol），
  不适合切片压测，故按 `--types` 过滤为 daily 类型。
- **首轮结果**：done=6 / empty=7 / fail=2，耗时约 2 分钟。6 个 done 全部
  从真实源取到数据（baostock 3、ftshare 1、massive 1、ohlcvault 1），
  事件队列恰好 6 条（每个 done 一条），投递矩阵成立。
- **断点/重试压测**：
  - 重跑：`skip=6`（done 全跳过），empty 当日可重试被重抓（D22），事件数不变；
  - 删 done 保留 raw/manifest 重跑：exit 6 幂等补录成功，新增
    `event_kind=backfill` 事件（rows 与首次一致）；
  - fail 记录重跑：`finished_at` 每次更新，验证 fail 始终重试、不被 skip。
- **两个 fail 的归因**（均非断点/编排缺陷）：
  - tushare `stock_index_basic_daily`：exit 3，本机代理连接被重置
    （`127.0.0.1:54633` → api.waditu.com）——网络环境问题，非代码缺陷。
  - yfinance `stock_us_daily`：exit 2，`cli_args=[date,symbol]` 需 `--symbol`
    但无 `loop`，batch 只给 `--date` 故缺参。带 `--symbol AAPL,MSFT` 时
    CLI dry-run 正常。HANDOFF/README 一贯将其定位为"手工指定 symbol 的
    截面类型"，非可自动展开类型——此为**展开阶段未校验 cli_args 必需参数**
    的可改进点，不是 fetch 阶段阻塞缺陷；未擅自改配置。
- **结论**：三层链路、断点四态、D22 重试语义、exit 6 补录、事件投递矩阵
  均在真实批量下验证成立。fetch 阶段可收口。遗留改进点：batch 展开阶段
  应对 `cli_args` 必需参数做前置校验，避免缺参类型静默进入批量到 wrapper
  才 exit 2（新功能，待拍板，不在本次修复范围）。
  → **已落地（2026-12-02）**：展开期前置校验 + 配置契约测试 + 文档，见 10.15。

### 10.15 batch 展开期 cli_args 前置校验（2026-12-02）

- **动机**：10.14 发现 yfinance `stock_us_daily`（cli_args=[date,symbol]、无 loop）
  在批量下静默展开、到 wrapper 才逐单元 exit 2。实施前置校验时实测确认这是
  **一类缺陷**：5 个 `['date','symbol']` 的 loop 单点类型（baostock
  stock_index_single/stock_single_5m、tickflow stock_hk_single/stock_single_1m、
  ftshare etf_single；后者现已删除）在 loop 展开下同样缺 `--date` 必然 exit 2——批量此前
  从未运行过这些类型，故未暴露。
- **实现**（`scripts/lib/batch.sh`）：
  - `match_types` 输出增加第 5 列 cli_args（逗号连接）；
  - 新增 `dfx::batch::unsatisfied_arg`：给定 cli_args 与展开形态，返回第一个
    供给不了的参数。供给集：截面单元 `{date}`、loop 单元
    `{symbol,start_date,end_date}`；
  - `expand` 对每个类型先校验，不满足则不展开，stderr 打
    `SKIP-TYPE src/type: --<arg> ... cannot supply it`，并以
    `DFX_CONFIG_SKIPS`/`DFX_CONFIG_SKIPPED` 回传计数；
  - `fetch_batch.sh` 在 BATCH 行显示 `config_skips=N`，SUMMARY 增加
    `config_skip=N`。
- **配置契约测试**（tests/unit/test_config.py）：`MANUAL_ONLY_TYPES`
  登记只能手工运行的启用类型（yfinance stock_us_daily、baostock
  stock_index_single），双向守卫——新配置缺参会被拦截，allowlist 条目
  失效（类型删除/禁用/变为可展开）也会被拦截。
- **测试**：新增 TestExpandConfigValidation（skip 场景 ×3 + 纯函数决策表），
  全套离线测试通过；batch-guide 中英新增 4.1 节。

### 10.16 业务日志：分级 + 落盘（2026-12-04）

- **定位**：darwin-\* 库刻意不依赖 logger（保持轻量），但 darwin-fetcher 是
  **业务代码**，必须有分级、可落盘的日志。
- **实现**：`scripts/lib/common.sh` 新增 `dfx::log::{debug,info,warn,error}`，
  惰性加载 darwin-shell 的 `log` 模块并委派 `dsh::log::*`；darwin-shell 不可用时
  回退到带级别标记的 `printf`（裸 checkout 仍可跑）。`dfx::log` 保留为 info 别名，
  `dfx::die` 走 error。新增 `dfx::log::init [--root DIR] [--name N] [--level L]
  [--stderr-only]`：幂等配置 name/level 与文件 sink。
- **落盘**：入口脚本（batch / wrapper / consumer）在解析出 `ROOT` 后调用
  `dfx::log::init`，当时默认写 `$ROOT/logs/<name>.log`（`DFX_LOG_FILE` /
  `DARWIN_SH_LOG_FILE` / `DARWIN_SH_LOG_DIR` 优先；`logs/` 已 gitignore）；
  现已迁到 `$DFX_RUN_DIR/logs`，见 §15.21。
  文件惰性创建 → `--print-tasks` 等纯路径不落盘。batch 导出 `DFX_LOG_FILE`，
  使每个子进程 wrapper（stderr 被 batch 捕获）仍追加到同一文件。
- **不变量**：日志**只写 stderr + 文件**，绝不写 stdout —— `WRAPPER_RESULT`
  等机器可读契约不受影响。
- **测试**：`TestLogging` 5 用例（级别标记 + 组件名、落盘、无 darwin-shell 回退、
  wrapper 落盘、`--print-tasks` 不落盘）。

#### 10.16.1 Python 侧接入（2026-12-04 续）

- **单一接缝**：新增 `src/darwin_fetcher/logconfig.py`，是**唯一** import
  darwin-logger 的文件（契约测试 `test_darwin_logger_is_confined_to_one_seam`
  强制；darwin-collector 适配器仍保持"零日志"，只抛异常）。
- **两个入口**：`share/fetch.py` / `share/clean.py` 在解析出 `--root` 后调用
  `configure_business_logging(root=..., component=...)`；`fetcher.py` /
  `cleaner.py` 改用 `get_logger(__name__)` 输出分级日志（`INFO` 成功叙事 /
  `WARNING` SKIP / `ERROR` 失败）。`run_fetch` / `run_clean` 起手调用
  `ensure_business_logging`，保证直接调用（单测、库嵌入）也有 handler。
- **共用同一个文件**：sink 归一化——`DFX_LOG_FILE`（shell 导出，wrapped 运行时
  即批次日志；**存在但为空 = `--stderr-only`**）> `LOG_FILE` >
  `$ROOT/logs/<component>.log` > 无（仅 stderr；该默认值已在 §15.21 改为
  `$DFX_RUN_DIR/logs`）。实测一次 baostock 批次，
  `logs/fetch-batch.log` 单文件串起完整链路：
  `BATCH → wrapper RUN → fetcher rows=5224 → DONE → EVENT → clean-wrapper RUN
  → cleaner types=... rows=20896 → CLEAN-DONE → CONSUMER → SUMMARY`。
- **两个上游坑（已在 darwin-logger 上游修复，接缝内的规避代码已撤除）**：
  1. **文件 sink 全坏**：darwin-logger 0.1.3 用普通 `logging.Formatter` 渲染
     文件，但默认文本格式串含只有 `ConsoleFormatter` 认识的 `%(log_color)s`
     / `%(reset)s` → 首条记录即 `KeyError: 'log_color'`，**文件一个字写不进**
     （上游测试用自定义 `fmt` 恰好绕开）。接缝一度固定传入无占位符格式串
     `TEXT_FORMAT` 规避。
  2. **handler 绑定创建时的 `sys.stderr`**：一旦发生流重定向（pytest `capsys`、
     CI 捕获）就写向已关闭的旧流。接缝一度在 configure 后把自己新装的 console
     handler 换成 `_LiveStderr`（写时转发现任 `sys.stderr`）；**只动自己新增的
     handler**，不碰 pytest 的 `LogCaptureHandler`（否则 `caplog` 崩）。
  - **上游修复**（darwin-logger `d1742a7`，发布 `0.1.4`）：文件 sink 改用
    `ConsoleFormatter.for_file()`（强制 `use_color=False`，颜色占位符展开为空串，
    文件不含 ANSI）；console handler 改走写时解析 `sys.stderr` 的代理流，且吞掉
    写入异常（stdlib 的 `handleError` 只防 `OSError`，关闭的流抛 `ValueError`
    会从错误处理里逃逸并崩溃调用方）。上游补了 7 条回归用例（80 全绿）。
  - **本项目随之撤除**：`logconfig.py` 的 `TEXT_FORMAT`、`_LiveStderr`、
    `_bind_console_to_live_stderr()` 与 handler id 差集重绑逻辑全部删除，
    直接用 darwin-logger 默认格式；`pyproject.toml` 依赖提到 `darwin-logger>=0.1.4`。
    输出行与此前逐字节一致（`2026-12-04 03:22:35 [INFO] darwin_fetcher.fetcher: ...`）。
- **不变量**：日志仍只写 stderr + 文件；stdout 仅承载机器可读行
  （`WRAPPER_RESULT` / `CLEAN_RESULT` / `--resolve-paths` TSV / `--list-types`），
  已用 `cat -A` 逐字节验证。
- **测试**：`tests/unit/test_logconfig.py` 12 用例（sink 优先级、`--stderr-only`
  空值、环境级别、缺库降级、默认格式可落盘、文件纯文本、context 字段）；pipeline
  新增 2 用例（入口落盘到 `DFX_LOG_FILE`、`--list-types` 不污染 stdout）；
  `conftest.py` 增加 `isolated_logging` autouse fixture 复位进程级 logging。

## 11. clean 阶段设计与实现（2026-12-02，权威更新）

用户拍板：三层结构沿用 fetch（clean_batch 调度 / clean_wrapper 断点 /
clean.py 单元）；借鉴 old-fetch clean 思路；引擎换 darwin-cleaner 独立库；
batch + 事件消费者双入口；clean 完成后对称投递 `event_kind=clean` 事件。
初版新鲜度为纯 hash+指纹，同日修订为 mtime 扫描 + wrapper hash/指纹门
两级（见 11.1 修订）。

### 11.1 布局与新鲜度（2026-12-02 修订，用户拍板）

- clean 产物 `data/clean/{clean_type}/{source}/{date_key}/{filename}.parquet`
  （**对齐 old-fetch**：clean_type 顶层主键——select 层是去源的，同一
  clean_type 的多源数据在一个目录树内统一处理；date_key 镜像 raw 树；
  filename 与 raw 同名）；sidecar 清单随产物；
- clean 断点 `data/done/clean/{source}/{type}/{date_key}/{prefix}{filename}.json`
  镜像 fetch done 树，记录 `source_data_hash` + `fingerprint`（契约+规则+
  middleware 组合指纹，由 darwin-cleaner 签名函数计算）+ `outputs[]`；
- **新鲜度两级判定**（batch 扫描需支撑几十万级，逐条读 hash 不可取）：
  1. scan 级（stat-only）：`find -printf '%T@'` 两棵树 + awk join——clean
     断点缺失或 mtime 早于 fetch done 记录 → 待洗。全树遍历零 JSON 解析；
  2. wrapper 级（权威门）：done./empty. 仅在 hash 相同 AND 指纹相同时
     终态；任一不同即过期重洗（wrapper 自动 --overwrite）。fail. 始终
     重试；skip. 恒终态；hash 只作用于被选中的少量单元。
  推论：契约/规则变更不触碰 mtime，scan 不感知——由 wrapper 指纹门拦截
  被选中单元，其余靠 `--all` 对账（规则变更后的标准动作）。幂等重写的
  fetch done 由 wrapper exit 6 并 touch 断点收敛 mtime。与 old-fetch 的
  `--newer` 预筛 + `--change` 仲裁同构。

### 11.2 实现（5 笔提交，逐步合入）

1. `23f5bf5` python 单元层：`cleaner.py`（fetch done -> 引擎 -> 产物 +
   sidecar + CLEAN_RESULT 机器行）、`clean_cli.py`（console script
   `darwin-clean`）、契约迁移（clean.d/stk_base+stk_ohlcv，DSL 键名适配
   mount/import/merge/this；`_self` 不被 darwin-config 支持）、映射
   （baostock/tushare_clean.json）、config 增 clean 访问器、
   darwin-cleaner 加入依赖（workspace editable）；
2. `261a6fe` 断点层：`lib/clean_done.sh` + `clean_wrapper.sh`（新鲜度门/
   WRAPPER_RESULT 聚合行与 fetch 同标记/`DFX_CLEAN_EVENT_QUEUE_DIR` 独立
   队列投 clean 事件）；修复 `set -e/pipefail` 下 grep 空结果杀脚本；
3. `a56244f` 调度层：`clean_batch.sh`（纯扫描展开：选"需要清洗"的 done.
   记录；过滤 source/types/date/clean-type/limit；--all/--dry-run/
   --print-tasks；源间并行源内串行，聚合同 fetch_batch）；
4. `f8be5da` 消费者：`clean_consumer.sh`（drain-once：lease -> 外来
   event_kind 直接 ack -> done_path 双基准解析（--root 或 DFX_PROJECT_DIR）
   -> clean_wrapper -> ack/fail；队列空退出）；events.sh payload 增补
   `done_path`（向后兼容）；
5. 文档与全套测试（本节）。

### 11.3 契约与映射范围（2026-12-02 全量迁移）

- 契约已从 old-fetch 全量迁移：30 个 clean type + `stk_base`/`stk_meta`
  两个共享基座（基座不作为独立 clean type，list_clean_types 排除）；
  DSL 适配：`_self`→`this`、`_merge`→`merge`、`_imports`→`import`、
  `_mount`→`mount`（clean.d 使用新键名）；
- 映射覆盖 5 源 34 对：baostock（含 stock_code_meta 的三路 regex 行分叉）、
  tushare（改名对齐：stock_basic_*→stock_fundamentals_*、gold_sge_*→gold_*、
  stock_index_hist→stock_index_daily）、ftshare（stock_realtime→stock_snapshot）、
  ohlcvault（stock_daily_hk→stock_hk_daily）、tickflow（stock_hist_hk→
  stock_hk_hist 等）；US 三源（massive/finzdata/yfinance）映射已补齐，
  只映射有现成契约的类型（见下）；
- **裁剪决策**：old-fetch 中 fetch 类型已不存在的映射条目不迁移
  （如 baostock/tushare 的 stock_calendar、tushare 的 stock_code/stock_corp/
  fund_*）；
- **source middleware 动态补列（已建，对齐 old-fetch）**：old-fetch 的
  `cleaners/middlewares/{ftshare,ohlcvault}.py` 在 order=16 用 source 专属
  middleware 补 raw 缺的列；新架构引擎 `CleanContext` 不带业务标识，故
  `src/darwin_fetcher/middlewares/{source}.py` 用 `@middleware(order=16)` +
  声明式 params（source + 解析后的单元列值）实现同样语义，已有列 early-return。
  布局与 `actions/` 并列：每个 source 一个文件，通用 filler 在 `_common.py`，
  `__init__.py` 以固定顺序聚合 `SOURCE_MIDDLEWARES`（顺序进指纹，新 source 追加而非插入）。
  `clean.context` 声明 `目标列 ← done 记录字段`，`resolve_context()` 按记录
  解析，经 `middleware_overrides()` 传给 middleware。已覆盖 ftshare
  `stock_snapshot` (trade_date←unit, 5581 行验证)、`etf_hist` (symbol←unit,
  7 行验证；trade_date 由 ts_millis 经 UTC+8 推导)、ohlcvault
  `stock_hk_hist` (symbol←unit, 6 行验证)。`ReadOptions.columns` 额外读
  `ts_millis`。US 三源扩展：massive `t`(epoch ms UTC)→trade_date、symbol←unit；
  yfinance `Date`→trade_date 且 daily 的 `('Field','TICKER')` 元组列名在
  order=8 展平 + 提取 symbol；finzdata valuation symbol←unit。指纹用声明
  字段名做占位：配置变→指纹变，单元值变→指纹不变；middleware 注册进
  registry，函数对象不进指纹（跨进程稳定已验证）。
- **配置目录调整**：per-source clean 映射从 `adapters/{source}_clean.json`
  迁到 `config/cleaners/{source}.json`（改名），`clean.d/` 契约目录不变；
  `load_config()` 改为 glob `cleaners/*.json`。US 三源 6 个类型真实数据
  验证通过（massive hist/daily、finzdata adj/valuation、yfinance daily/hist；
  API key 从 .env 读取，未外传）。
- `build_rules` 已接线 mapping/transform/value_map/filter/json_extract/
  RowForkSpec；`load_config` 对 clean.d/*.json 与 cleaners/*.json 改为
  glob 挂载，新增契约零代码改动。

### 11.4 关键实现事实

- 引擎调用：`darwin_cleaner.clean()`（默认 12 middleware）；公式列
  （close_adj/change/change_pct/amplitude）由引擎 formula_compute/validate
  处理；consistency 规则名（high_ge_low 等）与 old-fetch 契约同名兼容；
- CLEAN_RESULT 行：`CLEAN_RESULT\t<exit>\t<unit>\t<fingerprint>\t<outputs_json>`，
  wrapper 解析为 done 记录 outputs[]（data_hash 从 sidecar 清单回填）；
- consumer 的 payload 解析、queue lease/ack/fail/reap 均复用 darwin-shell；
  消费者启动时回收超过 `DFX_QUEUE_LEASE_MINUTES`（默认 15 分钟）的 leased
  作业（新租约会刷新 mtime，仍在处理的作业不会被抢）；batch 仍是对账兜底；
- 幂等性：batch 与消费者并发安全——后到者经新鲜度门 exit 6，无需锁；
- clean 事件链路收口：`scripts/utils/clean_event_consumer.sh`（drain-once）消费
  `event_kind=clean`，维护水位索引 `data/done/clean/_watermark/{clean_type}/
  {source}.json`（latest_date_key/latest_unit/latest_rows/total_done/
  updated_at）；一个单元产出 N 个 clean_type 则 N 个水位各 +1；
  外来 event_kind 直接 ack；水位是聚合索引，崩溃只是停滞，下个成功单元
  会继续推进；权威兜底是 `--rebuild`（不消费队列，从 clean 断点树按
  finished_at 回放 done./empty./skip.，重算 total_done 并清陈旧 pair，
  失败单元不计）。水位按事件累加、不幂等去重——断点树才是权威明细。

### 11.5 测试

- 单元：tests/unit/test_cleaner.py（13：契约合并/规则/端到端/退出码协议/
  check 模式/exists 门）+ test_config.py 契约一致性守卫；
- 集成：test_clean_scripts.py（16：wrapper 门/记录/事件）、
  test_clean_batch.py（8：扫描/过滤/聚合）、test_clean_consumer.py
  （5：事件→清洗端到端/外来与遗留 payload/失败驻留）、
  test_clean_event_consumer.py（5：clean 事件→水位端到端/累计/外来/
  遗留 payload/队列空）。

### 11.6 type 命名规范修订与守门（D18 修订 + D26 新增，2026-12-04）

- **D18 修订（fetch type 语序锁定）**：第 10.4 节格式串
  `{asset}_{data}_{region}_{period}` 书写顺序有歧义，曾据其把 tickflow 新类型
  误改为 `stock_adj_hk_hist`。实测盘点 46 个存量 fetch type：
  **region 紧跟 asset 是 14/14 带 region 类型的唯一语序**
  （`stock_us_daily` / `stock_hk_hist` / `stock_us_info`…），
  即规范原意是 `{asset}_{region cn省略|hk|us}_{data（ohlcv 省略）}_{period}`。
  处置：tickflow 新类型定名 **`stock_hk_adj_hist`**（撤销误改）；
  本节格式串按实测语序修正；**守门测试**
  `test_fetch_types_follow_d18_region_after_asset` 断言 region 必须紧跟 asset、
  周期尾部缺失时 data 必须属静态档案类（`_FETCH_PROFILE_DATA`）。
- **D26 新增（clean_type 命名规范）**：格式
  `stk_{data}[_{region}][_{variant}]`，每契约只服务一个区域；
  豁免：`gold_sge`（{标的}_{交易所}）、`trd_calendar`、`stk_base`/`stk_meta`
  （共享字段基座）。落地：**`stk_hkcode` → `stk_code_hk`**
  （clean.d 文件同步 `git mv`，对齐 `stk_code`）；该契约 0 cleaners 引用，
  影响最小。**登记下轮**：`stk_valuation` 跨市场混用（tushare A 股 +
  finzdata 美股），应拆为 `stk_valuation`（A 股）+ `stk_valuation_us`。
- **clean.d 文件名守门**：`test_clean_d_file_stem_matches_contract_key`
  断言文件 stem == 顶层契约 key（豁免 stk_base/stk_meta 挂 base）。
- **测试**：unit 22 全绿（含 2 个新守门）、contract 6、integration 112
  （live 排除）无回归。
- **教训**：命名规范落笔前先实测存量全集——46 个类型里 14 个带 region 的
  全部是 region-after-asset，规范文本的书写顺序不等于语序定义。


### 11.7 zzshare 增量源接入（2026-12-04）

- **定位**：D20c 增量源（涨停复盘/龙虎榜/板块排名/市场情绪/PIT 财务），不接日线（baostock/tushare/ftshare 已供）。token 在 `.env` 的 `ZZSHARE_TOKEN`；auth.required=false，空值仍可匿名试读。
- **collector 新增**：`adapters/zzshare/{adapter,__init__}.py`（tushare 风格 REST，`pro_api(token=...)`，key_fields=("token",)，pagination=NONE，模块级 shortcut 兜底，`{date,items,coverage}` 提取 items，错误分类）；pyproject `zzshare` extra + all；9 个 fake-SDK 单测。
- **fetcher 新增**：注册 ZzshareAdapter；sources/config 加载清单；`rate_limit.interval=0.5`（sleep 500ms/请求）；`other_args` 加 plate-type/finance-table/board-kind/board-code；`adapters/zzshare.json` 9 类型；`cleaners/zzshare.json` 映射；6 个新契约（stk_uplimit / stk_uplimit_reason / stk_lhb / stk_plate_rank / stk_sentiment / stk_finance_pit）。
- **D18 命名**：类型名带周期后缀（`stock_uplimit_daily` 等），4 个枚举参数类型登记 MANUAL_ONLY_TYPES（batch 展开无法提供枚举值）。
- **端到端实测**：`stock_sentiment_hist` raw 10 行→clean `stk_sentiment` 10 行 6 列；`stock_uplimit_daily` raw 1141 行→clean `stk_uplimit` 1141 行 16 列；stock_code→symbol、date1→trade_date 映射生效。
- **测试**：collector unit 142、fetcher unit+contract 94、integration 112（live 排除）全绿。
- **注意**：zzshare `stock_code` 是纯 6 位数字，下游 join 需补交易所后缀；`stock_valuation_daily` 与 finzdata 美股估值共用 `stk_valuation`（D26 拆分待办）；PIT 契约当前覆盖 income 表主要列。
- **环境坑**：fetcher venv 的 darwin-collector 是普通安装，新 adapter 需同步复制进 venv site-packages（或用 PYTHONPATH 指向 collector/src）；zzshare SDK 装在 `$TEMP/zzshare_pkg/extracted`，实测用 PYTHONPATH 挂载。

### 11.8 tushare 指数类型改名与 single 补齐（D27，2026-12-04）

- **问题**：tushare `stock_index_daily` 名不副实——merge `defaults.hist`、
  kwargs `ts_code={symbol} + start_date/end_date`（per-index loop），
  语义实为历史区间而非单日截面（与 baostock `stock_index_hist` 一致）。
  旧名源自阶段 2 迁移时 `stock_index_hist→stock_index_daily` 的反向改名，
  与 D18 周期语义相悖。
- **D27 拍板**：保留 `stock_index_hist`（hist 语义）+ 新增 `stock_index_single`
  （single 语义：单指数单日快照，指数代码量级十几条，per-index loop 可行），
  去掉 `stock_index_daily`。与 baostock 的两类型布局对齐。
- **落地**：adapters/tushare.json（hist 改名 + single 新增，kwargs 用
  `{date_c}` 对齐 tushare YYYYMMDD）；cleaners/tushare.json（hist 映射沿用，
  single merge hist）；测试引用（test_scripts.py 展开用例改用 hist）；
  `stock_index_single` 登记 MANUAL_ONLY_TYPES（single+loop 需 --date，
  batch 展开无法提供，与 baostock 同形态）。
- **验证**：`config.type_config('tushare','stock_index_single')` category=single /
  path_dir={source}/{type}/{date_c} / filename={symbol} / loop_index_code；
  clean_map_for→stk_index_ohlcv；unit+contract 94 绿。

- **评估当场修复（log message）**：`scripts/fetch_wrapper.sh` 原硬编码
  `--date` 与 `--symbol/--start-date/--end-date` 互斥，导致 single 类型
  合法单跑（`--date + --symbol`）误报 ERROR（但抓取实际成功，dfx::die
  只 return 1 未退出）。改为只禁止 `--date` vs 区间组合，usage 同步；
  +2 集成测试锁定两种形态。详见 `docs/tushare-fetch-clean-report.cn.md`。

### 11.9 美股 adj_factor 方案落地与端到端验证（2026-12-04）

- **用户确认**：采用 finzdata `adjust=all` 提供美股全复权价，不在 massive 额外下载 adj
  （massive `adjusted=true` 实测仅拆股、缺分红，见 `docs/massive-fetch-clean-report.cn.md`）。
- **D14 修订**：原"复权数据拟从 finzdata MCP 获取"改为"finzdata REST `adjust=all`
  （MCP `get_bars` 不返回复权价且忽略 adjust，决策 7 已验证）"。
- **落地**：`stock_us_adj_daily` → `stock_us_adj_hist`（merge hist，周期语义对齐 D18）；
  新契约 `stk_ohlcv_us_adj`（merge `stk_ohlcv_us`，与 tickflow `stk_ohlcv_hk_adj` 同构）；
  cleaner 映射改指新契约（此前误指 `stk_ohlcv_us`，与 raw 同契约无法区分）；测试断言同步；
  unit+contract 94 绿。
- **端到端验证**（.tmp_adj_eval，AAPL/SNDK，2026-11-10~11-24，4 单元 fetch→clean 全绿）：
  `adj_factor = close_adj / close_raw` 反推——SNDK 拆股前 0.125（=1/8）、事件日 1.0，
  `event_factor`=8.000000 ✓；AAPL 分红前 0.999241、事件日 1.0，`event_factor`=1.000760
  （预期 1.000761）✓；两者单调非递减、最新=1、OHLC 缩放一致。量：SNDK 拆股前 ×8、
  AAPL ×1（标准前复权）。**证明该思路可得正确 adj_factor**。
- **口径**：前复权最新=1、历史<1，与 ftshare 后复权 `ex_adj_factor` 方向相反，select 需统一。
- **待办**：select 引擎实现 + `adj_factor` 派生（与 tickflow HK 同批）。

### 11.10 meta 类型 path_dir 对齐（2026-12-04，方案已被 §11.11 取代）

- **问题**：`adapters/finzdata.json`（profile/fundamentals）与 `adapters/yfinance.json`
  （info/financials）4 个 meta 类型在 `fa47eab` 起把 `path_dir` 覆盖成
  `{source}/{type}`，丢了日期目录，与 §4.4 公共契约
  `{source}/{type}/{date_c}` 不一致；clean 侧 `date_key = data_path.parent.name`
  会取到类型名而非日期。
- **修正（2026-12-04 初版）**：删除 4 处覆盖，恢复继承 `defaults.meta`/`defaults.single`。
  该版本让这 4 个类型共用 `{date_c}`，等于把"抓取时刻的快照"当成"某交易日的数据"，
  **语义错配**——已在 §11.11 改为 `{datex_c}`（运行日）。
- **保留结论**：这 4 个类型 `cli_args` 仅 `["symbol"]`，不声明 `--date`，因此不应
  拥有默认交易日；缺 `--date` 时给默认日期的逻辑改为按 `cli_args` 门控（§11.11）。

### 11.11 `date` 与 `datex` 的语义分工（2026-12-04）

**两个正交的日期概念**，配置里各司其职：

| 概念 | 占位符 | 语义 | 何时由谁决定 |
|---|---|---|---|
| `date` | `date` / `date_c` / `start_date` / `end_date` / `start_date_ms` / `end_date_ms` | **交易日**：可复现、可回测的数据切片 | 用户显式传 `--date`；类型在 `cli_args` 声明了 `date` 且用户省略时，取该交易所**最近可用交易日** |
| `datex` | `datex` / `datex_c` / `datex_ms` / `datex_ms_end` | **运行日**：脚本执行那一刻的交易所当地日期 | 永远有值，与命令行无关；按交易所时区计算 |

- **为什么需要 `datex`**：profile / info / financials 这类快照描述的是"我们去看的那
  一刻世界长什么样"，不是"某个交易日的数据"。用 `date_c` 会把两种语义混在一起。
  `datex` 与命令行解耦、恒有值、每天一份，天然适合做幂等的快照目录键。
- **默认日期按 `cli_args` 门控**：`ensure_default_date_in_params(params, *,
  cli_args=..., exchange=..., download_date=...)` 只在类型 `cli_args` 含 `date`
  时注入 `last_trading_day(exchange=exchange)`（对齐 old-fetch 把默认日期挂在
  `date` 参数 Action 上的设计）。hist 类型 `cli_args` 是
  `["symbol","start_date","end_date"]`，不会被塞进一个多余的 `date`。
- **交易所决定交易日与时区**：`adapters/{source}.json` 每个类型的 `exchange` 字段
  （`SSE` / `HKEX` / `NYSE`）此前只是声明、无人消费；现在它有两个消费方：
  1. `last_trading_day(exchange=...)`——同一时刻 CN 已收盘而 US 仍在交易，
     两地"最近可用交易日"本就不同（2026-12-04 19:30 北京时间：SSE=12-04，
     NYSE=12-03，因为美股当日 05:00 CST 才收盘+3h 就绪）。
  2. `datex` 的时区——`datex_ms` 是交易所当地 00:00:00.000，与恒定 UTC+8 的
     `start_date_ms`/`end_date_ms` 不同（12 月纽约与上海相差 13 小时）。
  美股类型统一 `exchange: "NYSE"`，港股 `HKEX`，A 股沿用 `SSE`。
- **4 个快照类型改用 `{datex_c}`**：`finzdata.stock_us_profile`、
  `finzdata.stock_us_fundamentals`、`yfinance.stock_us_info`、
  `yfinance.stock_us_financials`——它们不声明 `--date`，路径改为
  `{source}/{type}/{datex_c}`，`filename` 仍为 `{symbol}`。
- **两端一致性**：wrapper 的 `resolve-paths` 与真正的 fetch 是两个进程。TSV 扩展为
  6 列（`data_rel  manifest_rel  date_key  filename  datex  resolved_date`），
  wrapper 把 `datex` 通过环境变量 `DFX_DATEX` 传给 fetch 进程，并在用户省略
  `--date` 时采用解析出的 `resolved_date` 重新传参。这样即便运行跨越当地零点，
  文件目录、checkpoint 与 manifest 也不会错位。
- **验证**：unit 102 绿（新增 `tests/unit/test_dates.py`）；
  `stock_us_profile --symbol AAPL` 无 `--date` → `.../20261204/AAPL.parquet`
  （datex=2026-12-04，NYSE 当地日）；`massive stock_us_daily` 无 `--date` →
  `.../20261203/...`（NYSE 最近可用交易日，与 CN 的 12-04 不同）。

### 11.12 国际主要指数接入（D28，2026-12-04）

**背景**：旧实现有 `stock_index_hist_global` / `stock_index_single_global`
（ftshare `global_index_daily_kline`），迁移时标为"待拍板"未接。本次**两者都接**：
hist 负责历史回补，single 负责每日增量（single 若靠 hist 聚合，就得每天重抓整段
历史，而该端点 `limit=5000` 已接近上限，见下）。

- **类型名必须改**：旧名 `stock_index_hist_global` 过不了 D18 守门——period
  必须在尾段，而它的 `rest[-1]='global'` 不在 `_FETCH_ALLOWED_PERIODS` 里，
  同时 `data='index_hist_global'` 不在 `_FETCH_PROFILE_DATA` 里，直接判违规。
  定名 **`stock_index_global_hist`**（解析为 region=cn/data=index_global/period=hist）。
  `global` 不是合法 region（D18 只认 hk/us），故落在 data 段。
- **契约必须独立**：D26 是"每契约只服务一个区域"，`stk_index_ohlcv` 是 A 股
  （baostock/tushare）。全球指数横跨 13 个市场，混进去会让下游按 A 股语义误读。
  新建 **`stk_index_ohlcv_global`**（`_global` 落在 D26 的 variant 槽位），
  output 与 CN 版一致但独立演进。
- **符号来源**：`darwin-symbols` 早已内置 16 个全球指数
  （`GLOBAL_INDEX_ROWS`，secid 即 ftshare 的 `100.DJIA` 格式）。但 batch 的
  `region_for_type` 原本只认 `stock_us_*`/`stock_hk_*`，global 类型会 fallback 到
  `cn`，`load_symbols` 于是取到 12 个 A 股指数。修法：新增 `*_global_*` →
  `global` 伪区域，`load_symbols` 对 `global` 走 `get_static_codes(type="index")`
  再按 `100.` 前缀筛（零网络、零缓存）。**这是个静默错误源**——换成 CN 指数后
  数据能跑通、能清洗，只是内容全错。
- **`close_prev` 需派生**：ftshare 给的是 `change_amount`（涨跌额），不给前收盘。
  契约里 `close_prev` 用 `formula: "close - change"`；`change` 由
  `change_amount` 映射而来，有源值，`formula_compute` 只填空列，不冲突。
  实测 `close_prev` 与前一交易日 `close` 逐行完全相等（16/16 指数）。
- **`clean.field` 是 source 级默认，会误伤新类型**：它是
  `dict.update` 叠加、**没有删除语法**，且按 `stock_snapshot` 定制：
  - `turnover → amount`（把换手率当成交额）
  - `change_pct` / `amplitude` 各 `factor: 100`（fshare 已是百分数，再乘就是 3400%）
  处置：type 级用同值覆盖抵消 —— `"turnover": "turnover"`（同名列 rename 等于不变）、
  `change_pct`/`amplitude` 覆盖成 `{"action": "to_numeric"}`。
- **ftshare 把数值序列化成字符串**：`global_index_daily_kline` 返回的
  OHLC/amount/amplitude/change_pct/change_amount 全是 `object`（只有 volume 是
  int64；`etf_hist` 同样如此）。这会让 `factor` 变换直接抛
  `can't multiply sequence by non-int of type 'float'`。
  给 `darwin-cleaner` 新增通用 action **`to_numeric`**（`pd.to_numeric(errors="coerce")`），
  一箭双雕：既撤销 `factor: 100`，又完成字符串→数值归一。
- **单个类型可覆盖 source 级限流**：`request.build_request` 原写
  `rate_limit = rate_limit or type_config.get("rate_limit")`，fetcher 总会传入
  source 级配置，`or` 短路使 type 级**永远不生效**。改为 type 级优先
  （most-specific-wins）。实测该端点远比 ftshare 其余端点苛刻：source 级 0.3s
  连发 9 个请求即"4 个 key 全部冷却"，故 `stock_index_global_hist` 单独设
  `rate_limit.interval = 2`。
- **`limit=5000` 的硬顶**：2008-01-01 至今每个指数约 4600–4850 行（FTSE 4784、
  FCHI 4846）。按每年约 250 个交易日算，FCHI 只剩 154 行 ≈ **7 个月**余量
  （约 2027 年年中触顶），FTSE 约 2027 年年底。超过后单次请求会**静默截断**：
  exit 0、manifest 写 success、clean 正常落盘，只有把行数与日历对照才能发现。
  已设 `mindate: "2008-01-01"` 并在 help 里写明；真正需要更长历史时应改为按
  年度分片抓取（`darwin-collector` 已有 `fetch_chunked_days`，但 fetcher 尚未
  把 type 级 `chunk_days` 透传到 `CollectRequest.options`，需先接线）。
- **数据质量分化**（16 个指数，2008 至今实测）：`close`/`change_pct` 全部完整；
  **成交额 12/16 全空**（仅 HSI/GDAXI/KS11/TWII 有值）；**成交量 5/16 全空**
  （N225/GDAXI/FCHI/SENSEX/RTS）。清洗时 0 一律转 null（`zero_to_nan`），
  不用 0 冒充"无成交"。
- **E2E 验证**（2026-11-20..12-04，16/16 成功）：
  `fetch_batch.sh --source ftshare --types stock_index_global_hist --symbols auto`
  → raw `{start_date_c}_{end_date_c}/{secid}.parquet`，
  clean `stk_index_ohlcv_global/ftshare/{date_key}/{secid}.parquet`
  （16 个文件 × 12 列 × 9–11 行）。四项自洽全部通过：
  `close_prev == 前一日 close`、`change == close - close_prev`、
  `change_pct/amplitude` 与源值同尺度（未被二次放大）。
- **测试**：fetcher unit 107 绿（新增 `test_ftshare_global_index_type`、
  `test_build_contract_index_ohlcv_global`、`test_build_rules_ftshare_global_index`、
  `test_run_clean_ftshare_global_index`）、`TestBatch` 7 绿（新增
  `test_batch_expands_global_index_symbols` 断言 16 个 `100.*` 且不含 `.SH/.SZ`）、
  darwin-cleaner 42 绿（新增 `test_field_transform_to_numeric`）。

### 11.13 全球指数单日增量 `stock_index_global_single`（D28 续，2026-12-04）

§11.12 当时只接了 hist，理由是"single 可由 hist + select 聚合"。这个判断不成立：
那个聚合方式要求**每天重抓整段历史**，而该端点 `limit=5000` 已只剩约 7 个月余量
（见 §11.12），是主动往截断上撞。故补 single，形成 hist 回补 + single 增量的配对。

- **类型名** `stock_index_global_single`（解析 region=cn / data=index_global /
  period=single），与 hist 同段，过 D18 守门。
- **契约复用**：同 `stk_index_ohlcv_global`。单日窗口不改变行形态，另立契约只会
  制造第二个 `close_prev` 派生规则。
- **clean 规则用配置层 `merge` 指令而非复制**：`clean.types.stock_index_global_single`
  只写 `outputs` + `"merge": "${this.clean.types.stock_index_global_hist}"`，由
  darwin-config 在装载期展开（同文件内 `this.` 引用），`clean_field_rules` 读到的是
  已展开的完整声明，代码侧无需任何继承逻辑。意义在于那份 mapping 承载了三个已踩过的
  坑（`turnover→amount` 误伤、`factor: 100` 二次放大、SDK 把数值序列化成字符串），
  复制一份后只要有人修正一边，另一边就静默走错。
  同一份文件里 `etf_adj_hist.mapping` 早已这样用 `${this.clean.field.mapping}`，
  `extends` 是本项目自己发明的重复机制，已删除（配置层的事不应写在 fetcher 里）。
  唯一无法用 `merge` 表达的是**跨文件**复用：`this.` 只在本文件内解析，而
  `cleaner.clean_type.base` 在 `cleaner.json`、契约在 `clean.d/*.json`，故
  `clean_type_config` 的 base 合并保留在代码里。
- **`limit: 10` 而非 1**：单日窗口正常返回 1 行，10 行是留给"端点把 limit 当
  '最新 N 条'解释"的容错，不影响正确性。
- **`rate_limit.interval = 2` 必须显式写**：同一端点，source 级 0.3s 会耗尽 key 池；
  type 级只有写出来才生效（§11.12 的 most-specific-wins 修正）。
- **必须进 `MANUAL_ONLY_TYPES`**：`cli_args = [date, symbol]`，而 batch 的 loop 单元
  只供 `--symbol/--start/--end`（`dfx::batch::unsatisfied_arg`）。实测 batch 对该类型
  输出 `SKIP-TYPE ... --date is required but batch expansion cannot supply it`，
  与 baostock/tushare 的 `stock_index_single` 完全同形。
  **日常跑法**：逐符号调 wrapper（16 个指数一条 for 循环），或显式传 `--date`。
  若要 batch 一把展开，需正经设计 "loop × date" 双层展开（unit_tag 要带日期），
  不宜靠"缺 date 时填默认交易日"隐式兜底——那样 `--start/--end` 与 `--date`
  可能指向不同日子，且无法回补指定历史日。
- **跨形态一致性验证**（2026-12-03，HSI + NDX）：single 与 hist 对同一天产出的
  **12 个字段逐一相等**，证明两条抓取路径落到同一行；两项自洽通过
  （`change == close - close_prev`、`change_pct/amplitude` 未被二次放大）。
  NDX 的 `amount` 为空，与 §11.12 记录的"12/16 指数无成交额"一致。
- **测试**：unit 110 绿（新增 `test_ftshare_global_index_single_type`、
  `test_build_rules_ftshare_global_single_merges_hist`、
  `test_clean_type_merge_is_resolved_before_read`）。

### 11.14 ftshare 未迁移类型清单（2026-12-04）

对照 `old-fetch/src/darwin_fetch/adapters/ftshare/adapter.json`（20 个类型）与
`config/adapters/ftshare.json`（5 个类型）求差：同名 2 个（`etf_hist` /
`etf_adj_hist`），改名 3 个（`stock_realtime→stock_snapshot`、
`stock_index_hist_global→stock_index_global_hist`、
`stock_index_single_global→stock_index_global_single`），**剩余 15 个未在 ftshare 侧出现**。
其中 4 个是 `enabled:true` 且 darwin-fetcher 无任何源等价（两个资金流 + 公司信息
+ 股票基础信息），是真正的功能缺口；其余 11 个或为 `enabled:false` 的备用形态，
或职责已划归 darwin-symbols，或另有源覆盖（详见 §10.7 的 D20 拍板）。
**表内 4 个东财类型已于同日迁入**（§11.15），`stock_corp` 仍待拍板。

| old 类型 | 用途 | old 启用 | 产出契约 | 新侧等价能力 | 判定 |
| --- | --- | --- | --- | --- | --- |
| `stock_hist` | 单股历史日线（按月切片） | ✗ | stk_ohlcv / stk_turnover | baostock/tushare `stock_hist` | 无需迁移 |
| `stock_index_hist` | A股指数日线 | ✗ | stk_index_ohlcv | baostock/tushare `stock_index_hist` | 无需迁移 |
| `stock_index_single` | A股指数单日K | ✓ | stk_index_ohlcv | baostock/tushare `stock_index_single`（clean 输出为空） | 已有，契约未接 |
| `stock_adj_daily` | 全市场单日复权因子 | ✓ | stk_adj | baostock/tushare `stock_adj_daily` | 无需迁移 |
| `stock_adj_hist` | 单股复权因子历史 | ✗ | stk_adj | baostock（空）/tushare `stock_adj_hist` | 无需迁移 |
| `stock_code` | 全市场股票基础信息（含退市） | ✓ | stk_code / stk_valuation / stk_scale / stk_st | 无（stk_code 无生产者） | 划归 darwin-symbols（D20） |
| `stock_corp` | 公司信息（主营/产品/经营范围/概念） | ✓ | stk_corp / stk_valuation / stk_scale | 无（stk_corp 无生产者） | 待拍板 |
| `stock_dapan_daily_eastmoney` | 东财大盘资金流 | ✓ | stk_market_flow | `stock_em_market_flow_daily` | 已迁移（§11.15） |
| `stock_flow_daily_eastmoney` | 东财个股资金流 | ✓ | stk_flow | `stock_em_flow_daily` | 已迁移（§11.15） |
| `stock_concept_boards_eastmoney` | 东财概念板块列表 | ✓ | stk_pool | `stock_em_boards_meta` | 已迁移（§11.15） |
| `stock_board_constituents_eastmoney` | 东财板块成分股 | ✓ | stk_pool_member | `stock_em_board_members_meta` | 已迁移（§11.15） |
| `stock_code_us` | 全市场美股列表 | ✗ | stk_code | massive `stock_us_code_meta`（无 clean 映射） | 半接 |
| `stock_hist_us` | 美单股日K（3 天切片） | ✗ | stk_ohlcv_us | massive/yfinance/ohlcvault 均有 | 无需迁移 |
| `stock_single_us` | 美单股单日K | ✗ | stk_ohlcv_us | massive/yfinance `stock_us_daily` | 无需迁移 |
| `etf_single` | 单只 ETF 单日K | ✗ | etf_ohlcv | baostock `etf_daily`（全市场单日） | 已拍板删除（12-03） |

**注意**：`stock_index_single` 虽在新侧有同名类型，但 baostock/tushare 两处
`clean.types.*.stock_index_single` 的 `outputs` 都是空的，即"能抓不能洗"，
与 ftshare 侧未迁移等价——要真用指数单日，先补这两条 clean 映射。

### 11.15 东财四类资金流/板块迁入 + `em` 命名（2026-12-04）

§11.14 盘点出的东财四类（两个资金流 + 概念板块 + 板块成分股）全部迁入 ftshare 侧，
无需新 collector——两者都走已装的 ftshare SDK（`eastmoney_dapan_flow` /
`eastmoney_stock_flow` / `eastmoney_concept_boards` / `eastmoney_board_constituents`）。

**命名**：D18 尾段周期保留，源标识放在 data 段（同 `stock_ths_boards_meta` 的
`ths`）。东方财富的行业简写取 **`em`**——既有数据 `stk_pool.source` 早已写
`EM`，与 zzshare 的 `THS` 对称。

| 旧名（old-fetch） | 新名（darwin-fetcher） | 契约 |
| --- | --- | --- |
| `stock_flow_daily_eastmoney` | `stock_em_flow_daily` | stk_flow |
| `stock_dapan_daily_eastmoney` | `stock_em_market_flow_daily` | stk_market_flow |
| `stock_concept_boards_eastmoney` | `stock_em_boards_meta` | stk_pool |
| `stock_board_constituents_eastmoney` | `stock_em_board_members_meta` | stk_pool_member |

- **`stock_em_flow_daily`**：`all_pages: true` + `max_pages: 60`（SDK 原生翻页，
  比旧项目的 `options.paginate` 循环少一层）；实测 5295 行。
- **`stock_em_market_flow_daily`**：单行、无翻页。金额单位是**亿元**（个股是元），
  与 `stk_market_flow` 字段说明一致，不做换算。
- **`stock_em_boards_meta`**：端点无参数、477 行概念板块；`source/pool_type/pool_level`
  三个常量列靠 transform `value` 补。
- **`stock_em_board_members_meta`**：`filename` 必须写 `{board_code}`，否则 477 个板块
  互相覆盖，而断点还显示已完成。登记 MANUAL_ONLY（枚举参数批量供不了）。
- **`change_pct` 陷阱（复现即报错）**：ftshare 源级 `transform` 给 `change_pct` 配了
  `factor: 100`（为 snapshot 定制），东财资金流的 `change_pct` 是字符串列，
  transform 直接抛 `can't multiply sequence by non-int of type 'float'`。
  修法与全球指数一致：type 级写 `to_numeric` 覆盖掉 factor（action 与 factor 互斥，
  不会二次放大）。**"投影会丢掉这一列" 不成立**——transform 在投影之前跑。
- **`--board-code` 透传**：`fetch_wrapper.sh` 原先只认 symbol/日期区间，手工类型
  连断点都写不了。新增 `--board-code`，同时进 `--resolve-paths` 与 fetch
  （前者必需，否则 `filename={board_code}` 解析不出），并进 UNIT_TAG。
- **实测（2026-12-03）**：四类全部 `done.` + 清洗通过——
  `stk_flow` 5295 行 12 列（`000001.SZ` / `20261203` / `main_net=12,647,383` 元）、
  `stk_market_flow` 1 行（`CN_ALL` / 沪深全市场 / `-252.1015` 亿元）、
  `stk_pool` 477 行（`EM` / concept / level 1）、
  `stk_pool_member` 38 行（BK0477 酿酒概念）；后者两次独立运行 data_hash 一致。
- **环境遗留（非本次改动引入）**：`.venv` 里的 `darwin-fetch` / `darwin-clean`
  console script 仍指向已废弃的 `darwin_fetcher.cli`，且 `dfx::py` 落到系统 python，
  导致 `clean_wrapper.sh` 对**所有**类型（含 baostock）都报
  `cannot resolve clean mapping`。需 `uv pip install -e .` 刷新入口后重验。

### 11.16 接入同花顺金融数据（fuyao）：第 10 个源（2026-12-04）

**数据源**：`https://fuyao.aicubes.cn`（同花顺官方 A 股 REST API + MCP），统一信封
`{code, message, request_id, data}`，业务错误也走 HTTP 200，鉴权头 `X-api-key`。

**关于「安装库」**：官方 Python 子项目不是可 pip 安装的 SDK——`python/` 装出来的包叫
`marketdb`（DuckDB 本地库 + CLI），远程取数客户端 `toolkit/fuyao/scripts/fuyao_client.py`
不在包内、只能按路径 import，而且它的 key 来自全局 credential resolver（不接受参数）。
如果 collector 直接用它，等于绕过库级 key pool。所以：

- 按用户要求装了官方库（`git clone` → `.vendor/Financial-API`，`pip install --no-deps -e python`
  + `duckdb/typer/rich/python-dotenv`），`marketdb` CLI 可用于人工调研；
- **采集侧不依赖它**：适配器按 REST 直调，key 从 `ensure_ready(credentials)` 注入，
  与 `ftshare`/`zzshare` 一致地走 key pool 轮换。

**凭据**：`.env` 里早有 `THS_TOKEN`（一直没有任何代码读它）。实测该值就是 fuyao 的
API Key（`/api/meta/tickers/search` 返回 `code=0`），直接接上，未新增密钥。

**适配器位置**：初版按 darwin-collector 开发指南 §3 写进了 collector 的
`adapters/fuyao/`，随后按用户对边界的定义搬回本仓库 —— 现在在
`src/darwin_fetcher/adapters/fuyao.py`，collector 侧完全不残留（见 §11.18）。

**新增 5 个类型**（D18：`stock` + data 段 + 周期尾；全部 A 股，无 region）：

| 类型 | 端点 | 契约 | 形状 |
| --- | --- | --- | --- |
| `stock_finance_income_hist` | `/api/a-share/financials/income-statements` | `stk_income` | 逐 symbol 全历史（annual） |
| `stock_finance_balance_hist` | `.../balance-sheets` | `stk_balance` | 同上 |
| `stock_finance_cashflow_hist` | `.../cash-flow-statements` | `stk_cashflow` | 同上 |
| `stock_adj_event_hist` | `/api/a-share/corporate-actions/adjustment-factors` | `stk_adj_event` | 逐 symbol 事件流 |
| `stock_hot_daily` | `/api/a-share/special-data/hot-stock-list` | `stk_hot` | 按抓取日的快照 |

此前 `stk_income`/`stk_balance`/`stk_cashflow` 三个契约在库里根本不存在（`stk_finance_pit`
是 zzshare 的 PIT 宽表，只有利润表口径的 25 列），所以这是补白而不是换源。

**落地要点**

- **财报不是「按日切片」而是「按 symbol 拉全历史」**：`limit` 默认 4、上限 20；
  区间模式（`start`/`end` 毫秒戳）单次只能 10 年，取满 30 年要多次窗口。
  因此 `limit=20` 是单次上限，也是它不做按年循环的原因；`path_dir` 沿用 `defaults.hist`
  的 `{start_date_c}_{end_date_c}` 只是存储键，与 API 语义无关。
- **`stk_adj_event` 只有分红和送股**：`llms.txt` 的概览写「分红/送股/配股」，实际响应字段
  只有 `dividend_per_share` + `per_share_bonus`，且不含 `event_type`/股权登记日/复权因子。
  配股请勿指望此源；已算好的因子仍走 `stk_adj`。
- **`stock_hot_daily` 的坑（会静默写错日期）**：热榜不返回任何日期，`trade_date` 必须由
  采集单元注入。`clean.context` 取的是 done 记录里的 `unit`，而 `unit` **等于文件名主干**，
  不是日期——最初把 `filename` 写成 `{type}`，注入值变成 `stock_hot_daily`，契约报
  `Required column missing: trade_date`。保持 `defaults.daily` 的 `filename={date_c}` 才对。
- **`heat` 是字符串**（`"1941909"`），必须 `to_numeric`，否则 `positive` 校验失败。
- **新增 `fuyao_fill_trade_date` 中间件**：ftshare 能从 `ts_millis` 推导日期，fuyao 的行里
  没有任何时间戳（`data.timestamp` 是响应时刻），只能用 unit。按约定**追加在
  `SOURCE_MIDDLEWARES` 末尾**——这会改变中间件指纹，使既有 clean done 记录判定为过期并重建。
- **`.venv` 里 collector 原本是拷贝安装**，改动不生效；已改 `pip install -e ../darwin-collector`。

**实测（600519.SH / 2026-12-03）**：利润表 20 财年（2025→2006，2025 年营收 1688.4 亿、
归母净利 823.2 亿、EPS 65.66），资产负债表 20 行、现金流 20 行、复权事件 30 条，
热榜 100 行（含 `000158.SZ` / `rank=1` / `heat=10835695`）。四类全部 done. + clean 通过。

**本轮刻意不接的类型及原因**（供下一轮挑）：

| 能力 | 阻塞点 |
| --- | --- |
| `abnormal-monitor-list` | 无日期参数，只有 `state=current/history` + 分页（size≤30），需分页支持 |
| `auction/snapshot` | `thscodes` 必填且单次 ≤10 只，全市场需 chunked loop（当前 loop 只能一只一调） |
| `valuations/snapshot` | 同上（`thscodes` 必填）；zzshare 已有全市场日估值 |
| `ipo/calendar-list` | `market`+`status` 两个枚举必填，6 种组合，需新增 CLI 其他参数（同 `--board-code` 模式） |
| 涨停/跌停/炸板池、连板天梯 | 与 zzshare `stk_uplimit` 重叠，且分页口径未核 |
| 龙虎榜机构/营业部 | 前者按 thscode 单查，后者要 `department_id` 枚举 |
| 同花顺指数目录/成分 | zzshare `stock_ths_boards_meta` 已覆盖同花顺板块 |
| 交易日历 | `trd_calendar` 契约需要 `is_open`/`trade_date_prev`/交易时段毫秒界，上游只给日期数组，需派生逻辑 |
| 期货/期权/基金 | 全新资产类别，D18 的 asset 白名单只有 `stock/etf/gold`，要先拍板 |
| 全市场 Parquet dump | 不是 type，是另一条「批量下载」通路，值得单独设计 |

### 11.17 修复失效的 console script 入口（2026-12-04）

**症状**：shell 层所有类型都报 `cannot resolve clean mapping`，`darwin-fetch --help`
直接 `ModuleNotFoundError: No module named 'darwin_fetcher.cli'`。

**根因**：入口点在 `0d0487d`（cli → share 拆分）已改成
`darwin_fetcher.share.fetch:main` / `share.clean:main`，但 venv 里的安装元数据还是
重构前那一版——`darwin_fetcher-0.1.0.dist-info/entry_points.txt` 写着
`darwin-fetch = darwin_fetcher.cli:main`，且根本没有 `darwin-clean`。`.exe` 只是
按 dist-info 里的字符串去 import，所以代码改了、脚本没跟着变。

**修复**：`pip install -e . --no-deps` 重新生成入口点（`uv_build` 后端，--no-deps
避免重下重依赖）。现在 `entry_points.txt` 两条都指向 `share.*`，
`darwin-fetch.exe` / `darwin-clean.exe` 均可用。

**顺带修掉的第二处漂移**：`--source` 的 help 是写死在 `fetcher.json` 里的字符串，
`fuyao` / `zzshare` 加进来后一直没列全（只写到 `yfinance`）。改为
`share/fetch.py::_source_help()` 从 `fetcher.sources` 现渲染，JSON 里只留一句
指向该行为的通用说明——加源不会再让 help 过期。

**回归**：新增 `tests/unit/test_cli.py`（5 项）——锁定两条入口点等于
`share.*:main`、目标可调用、`--help` 覆盖每个已配置源、`_cli_args()` 不改动
已加载配置。unit 125 全绿（原 120 + 5）。

**顺带修的第三个问题：行尾污染**。`test_utf8_lf_source_files` 报 7 个 CRLF：其中
`docs/HANDOFF.md`、`scripts/fetch_wrapper.sh`、`middlewares/__init__.py`、
`test_cleaner.py` 是本轮前几次编辑时整文件被改写成 CRLF（HEAD 是 LF），已统一回 LF；
另外 3 个是 `data/done/fetch/ftshare/.../20261203` 下的运行时记录（writer 早已
`newline="\n"`，属更早版本残留），一并归一。contract + unit 131 全绿。
这类问题不会自己暴露——`git diff` 也照常显示，只有 contract 的行尾用例能抓。

**端到端复验**（venv 在 PATH 上，`darwin-fetch` 走 console script）：

- `fetch_wrapper.sh --source fuyao --type stock_hot_daily --overwrite` →
  `rows=100` → `done.` → `WRAPPER_RESULT 0`
- `clean_wrapper.sh --fetch-done .../done.20261204.json` → `CLEAN-DONE done.`

**仍存在（不是本次引入）**：wrapper 的 `DFX_PYTHON` 默认是裸 `python`，
venv 未进 PATH 时会落到系统解释器并报 import error（`dfx::py` 同样）。当前靠
`export PATH="<repo>/.venv/Scripts:$PATH"` 或 `DARWIN_FETCHER_PYTHON` 规避；
若要让 wrapper 开箱即用，可在 `scripts/lib/common.sh` 加「优先探测
`<repo>/.venv/{Scripts,bin}/python`」的默认解析（尚未实现，待拍板）。

### 11.18 边界修正：vendor 适配器归 darwin-fetcher（2026-12-05）

**用户对边界的定义**：darwin-collector 只负责通用能力；某个适配器提出的、**别人没有但
可以通用**的能力，才该加进 collector；而具体适配器的配置、常数、异常映射属于
darwin-fetcher（`config/` + `adapters/`）。

**因此 fuyao 适配器搬回本仓库**（初版写在 collector，属误判——见 §11.16）：

| 原位置（collector） | 现位置（fetcher） |
| --- | --- |
| `adapters/fuyao/adapter.py` | `src/darwin_fetcher/adapters/fuyao.py` |
| `defaults.py::DEFAULT_FUYAO_BASE_URL/_TIMEOUT` | 同文件模块常量 `DEFAULT_BASE_URL` / `DEFAULT_TIMEOUT` |
| `pyproject` 的 `fuyao = ["requests>=2.31"]` extra + `all` 里的 requests | 删；改由本仓库直接依赖 `requests>=2.31` |
| `tests/unit/adapters/test_fuyao.py` | `tests/unit/test_adapter_fuyao.py`（14 项，导入路径改 `darwin_fetcher.adapters.fuyao`） |

collector 侧不动引擎：`BaseAdapter`、`AdapterManager.register()`、key 轮换的
`_run_with_keys` / `_cached_client` 都是公开契约，包外子类照样能用，所以搬走不需要
改 collector 一行代码。collector 的三个被改文件（`pyproject.toml`、`defaults.py`、
`adapters/__init__.py`）已 `git checkout` 回退，`git status` 干净。

**判断口诀**（已写进 collector `docs/development-guide{,.cn}.md` §3.1）：

- 这条知识**只对一个源成立**（路由、业务错误码、信封、认证头、base_url/timeout 默认值）
  → 消费者侧，也就是本仓库；
- **对任意源都成立**（新翻页策略、通用重试规则、key 池、chunk 切分）→ 才进 collector。

**遗留判断（已解决）**：collector 里另外 9 个内置适配器（baostock/tushare/ftshare/
tickflow/ohlcvault/finzdata/yfinance/massive/zzshare）按同一口诀同样"越界"。这些已在
§11.19 整体搬入本仓库，collector 升 0.2.0 后退回纯引擎。

**验证**：fetcher contract+unit 145 绿（含搬过来的 14 项）；collector 全套 161 绿
（175 − 14）；`fetch_wrapper.sh --source fuyao --type stock_hot_daily --overwrite`
→ rows=100 → `done.`；`clean_wrapper.sh` → `CLEAN-DONE done.`。

### 11.19 九个内置适配器迁入 + collector 0.2.0 退回纯引擎（2026-12-05）

按用户拍板「一样搬回来，版本升级 0.2.0」，把 darwin-collector 里剩下的 9 个内置适配器
全部搬进本仓库，collector 只留引擎与 `BaseAdapter` 契约。

**fetcher 侧新增**（`src/darwin_fetcher/adapters/`，扁平模块，一个源一个文件）

| 源 | 迁移要点 |
| --- | --- |
| tushare / tickflow / baostock / ohlcvault / yfinance / zzshare | 仅导入改写（`...exceptions`/`...types`/`..base` → `darwin_collector` 公开 API） |
| ftshare | 另把 `DEFAULT_FTSHARE_BASE_URL` / `_TIMEOUT` 就地定义为模块常量 |
| finzdata | 另把 `DEFAULT_FINZDATA_TIMEOUT` 就地定义 |
| massive | 另把 `DEFAULT_MASSIVE_BASE_URL` / `_TIMEOUT` 就地定义 |

`fetcher.py` 的 9 行 `from darwin_collector.adapters.* import` 换成一行
`from .adapters import (...)`；`_register_adapters` 的 docstring 从「provided by
darwin-collector」改成「with the darwin-collector engine」。

**测试迁入**：9 个 `test_<src>.py` → `tests/unit/test_adapter_<src>.py`（导入改
`darwin_fetcher.adapters.<src>`）；`test_key_rotation.py` 也搬来（它用 tushare/ftshare 当
载体，属适配器耦合）；3 个 `test_*_collect.py` 集成测试同样迁入。

**collector 侧（0.2.0）**

- 删 `adapters/<source>/` 九个目录、`adapters/__init__.py` 只导出 `BaseAdapter`；
- `defaults.py` 删掉 ftshare / finzdata / massive 的 vendor 常量，以及两个死常量
  （`DEFAULT_FTSHARE_MAX_TOKENS_RETRIES`、`FTSHARE_SDK_PAGINATES`，全库无引用）；
- `pyproject.toml` 删掉 8 个 SDK extra 与 `all`（只剩 `test`），版本 0.2.0，
  `__init__.__version__` 同步；
- 文档：README（中英）安装段去掉 extras、Quick start 改成「你自己的适配器」、
  §4 从「支持的数据源」改成「接一个数据源」（判据 + 可运行的最小适配器）、删掉
  逐源附录；开发指南（中英）§3 改成「在你的项目里写适配器」、删掉 §7/8/9 的
  FinzData / yfinance / Massive 方法映射、§10 顺延为 §7 并加一条「不得把 vendor 知识加进本包」；
  `代码库指南.md` 按 0.2.0 全面校对（边界表、extras 表、目录表、常量表、6.1/7.6 改为指向本仓库）。

**内容没丢**：被删掉的逐源细节（凭证字段、翻页模式、方法映射、踩坑）整理进本仓库新文档
`docs/adapters.md`，并把各 adapter docstring 里「library 不读环境变量」改成
「adapter 不读环境变量」（现在读环境的是 fetcher 的 `_resolve_credentials`）。

**依赖**：本仓库 `pyproject.toml` 增加 `zzshare>=0.4.19`（原来漏了）、`requests>=2.31`
（fuyao 需要，§11.18 已加），`darwin-collector` 约束改为 `>=0.2.0,<0.3`。

**验证**：见 §11.19 之后的测试段（fetcher unit+contract、collector 全套、wrapper 冒烟）。

### 11.20 收尾：提交、发版、zzshare 实跑（2026-12-05）

**collector**：`1f6cc93 refactor!: ship the engine only, move built-in adapters to the
consumer (0.2.0)`，41 项（含 20 删）。已推 `main`，并推 annotated tag `v0.2.0`
触发 `.github/workflows/publish.yml`（`push: tags: v*` → `uv build` → `uv publish`
trusted publishing）。PyPI 上 0.2.0 已可见，下载 wheel 校验：

- 18 个模块，`darwin_collector/adapters/` 只剩 `__init__.py` + `base.py`（无 vendor 子包）；
- `Requires-Dist: pandas>=2.0`，仅 `test` 一个 extra。

**fetcher**：`1959193 feat(adapters): own all ten vendor adapters; add fuyao and
eastmoney types`，53 项（含 10 个 adapter、10 个 adapter 测试、3 个 collect 集成测试）。
已推 `main`（连此前积压的 4 个 commit 一起，`be01371..1959193`）。

**zzshare 从"依赖已声明但没装"到实跑**：`pip install zzshare>=0.4.19` 装到 venv
（0.4.19），空 token 走 anonymous 免费层：

- `fetch_wrapper.sh --source zzshare --type stock_valuation_daily --date 2026-12-03`
  → `rows=5225` → `done.` → `WRAPPER_RESULT 0`
- 同单元 `clean_wrapper.sh` → `CLEAN-DONE done.`

**最终回归**：fetcher contract+unit **249 passed**（53.5s）；integration **122 passed**
（1178s / 19m38s，`test_scripts` 占大头）；collector **54 passed**。

**顺带**：`.gitignore` 增 `.pytest-tmp/`（原先只有 `.pytest_*` 下划线形式，
`--basetemp=.pytest-tmp` 会漏进 `git add -A`）。

**唯一仍未解决**：`baostock` 端到端冒烟卡在 socket 登录（连接超时，属环境网络，
非本轮改动）；其适配器单测与集成测试均绿。

### 11.21 按审查结论瘦身：删死码、收敛重复、跨库补公开能力（2026-12-05）

上一轮「是否有重复造轮子/过度设计」的审查结论按顺序落地。**原则**不变：darwin-* 只装通用能力，
fetcher 装业务；三层分工不变（编排=参数/分组，wrapper=断点/队列，python 层=单任务），
action 与 middleware 各自负责具体逻辑。

**第 0 步：zzshare `clean.context` 是错的（真 bug，实跑修复）**

`cleaners/zzshare.json` 里 `stock_ths_boards_meta` / `stock_ths_board_members_meta` 写了
`"context": {"source": "value:THS"}`。`resolve_context()` 只做 `record.get(field)`，于是：
`source` 变成 `None`（既丢契约列，又让所有按 `params["source"]` 判断的 middleware 失效），
而 `"value:THS"` 这个写法本身是**把常量当成了采集单元字段**。改成 `transform` 常量：

```json
"transform": { "merge": "${this.clean.field.transform}", "source": { "value": "THS" } }
```

实跑验证（anonymous 免费层）：`stock_ths_boards_meta` 353 行 / `stock_ths_board_members_meta`
39 行，`data/clean/stk_pool/...` 与 `stk_pool_member/...` 两处 `source` 列均为 `THS`。
**已决定（2026-12-05）**：`pool_type` 暂时留空。它的真实值是 `--board-kind`，而 done 记录里
没有这个字段（unit 名 `20261204.industry` 只是拼接字符串，不应被解析）。契约该字段可空、不影响
其它源，所以先不补；等 wrapper 层把 `board_kind` 写进 done 记录，再在
`cleaners/zzshare.json` 用 `"context": {"pool_type": "board_kind"}` 接上（约 2 行）。

**批 1：纯清理（不改行为）**

- `errors.py` 删 `UnsupportedError` / `AuthError` / `RetryableError`：退出码 7/4/3 由
  `exit_code_for_exception()` 按 collector 异常**类名**映射，这三个类从来没人抛；测试同步。
- `constants.py` 删 `DEFAULT_SOURCE` / `DEFAULT_TYPE` / `DEFAULT_ROOT`（无引用）；`EXIT_INTERRUPTED`
  反过来**启用**——`fetcher.py` / `cleaner.py` 里两处裸 `130` 换成它。
- `config.py`：`adapters/*.json` 改为 glob（原来硬编码 10 个文件名）。每个源文件自己
  `import ../adapter.json`，组内顺序无关，加源不再需要改代码。
- 删 `actions/print_types.py`（`list-types` 参数没有 `action` 字段，永远不触发；`run_fetch`
  早已内联处理）。
- `adapters/_util.py`：`clean_kwargs`（3 份拷贝）合到一处。
- **日期/时间戳函数归 `dates.py`**（不是 `_util.py`）：`millis_to_iso`（原 2 份）、
  `date_window_kwargs`（原 finzdata/yfinance 各一份）迁入 `dates.py`，并把 `massive.py`
  的私有 `_iso_date` 提升为共用的 `iso_date`；`_util.py` 现在只剩非日期的 `clean_kwargs`。
  三个适配器改从 `..dates` 导入。

**批 2：收敛（唯一会动指纹的改动）**

- `share/_entry.py::run_cli()`：`fetch.py` / `clean.py` 的 `main()` 从「加载配置 → 解析 →
  配日志 → 跑 → 退出码」四步重复，改为共用一处（参数是 `build_app` / `run_unit` / `component`）。
- middlewares：删 `ftshare_fill_symbol` 与 `ohlcvault_fill_symbol`——它们与 `unit_fill_symbol`
  逐字相同，只多一个 `source` 守卫，而一次运行只有一个 source，`params["symbol"]` 也只在该类型
  声明了 `context.symbol` 时才存在。`middlewares/ohlcvault.py` 因此整个删除（该源没有自己的
  middleware）。`SOURCE_MIDDLEWARES` 由 8 项变 6 项，`for_fingerprint` 改名 `declaration`（原来
  参数没用上，行为差异其实由调用方传 `declared` 还是 `resolved` 决定）。
- **注意**：middleware 集合进指纹，既有 clean done 记录会被判为过期并重建（设计如此，
  不是数据丢失）。

**批 3：跨库（darwin-cleaner 0.5.0）**

- `ReadOptions` 新增 `extra_columns`（只有 middleware 读的列）与 `derive_columns`（`False` =
  不裁剪）；`_derive_columns` 并入 `extra_columns`。fetcher 因此删掉 `cleaner.py` 里那份
  复制引擎的列推导（它漏了 `rules.filters` 的字段，也漏了 middleware 私有列）以及
  `if source == "yfinance": import pyarrow` 的源特例——现在由 `middlewares.read_options_for(source)`
  返回 `ReadOptions`，yfinance 用 `READ_ALL_SOURCES` 声明「列名要等 flatten 之后才成立」。
- 新增公开 `CleaningEngine.fingerprint(request)`，与写入 `meta.rule_signature` 的是同一个值；
  fetcher 的 `fingerprint_for()` 不再连调 `_contract_signature` / `_rules_signature` /
  `_registry.signature` 三个私有成员。
- 版本：pyproject / `__version__` / `ENGINE_VERSION` 三处**统一到 0.5.0**（此前 0.4.5/0.4.4/0.4.3
  三处不一致，见 `代码库指南.md` §9）。fetcher 依赖改 `darwin-cleaner>=0.5.0,<0.6`，`uv lock` 已重算。

**明确不做**：不把 8 个 `_to_adapter_error` 抽成公共分类器。它们结构像，但关键词表、SDK 异常
类名、判定顺序（状态码优先 / 异常类型优先 / 数据错误优先）都是**只对一个源成立**的知识；
硬抽要引入「规则表 + 求值器」的小框架，且合并关键词表会改变分类结果（例如 yfinance 的数据
错误会被判成认证错误，退出码 1→4）。理由写进 `docs/adapters.md` §7。
同样不动 `logconfig.py` 的三级优先级：`DFX_LOG_FILE` 为空串表示「只打 stderr」是 **shell 层
契约**，不是 darwin-logger 的能力，`from_env=True` 已经负责 `LOG_*` 兜底。

### §11.22 参数处理收敛为唯一入口 `request.normalize_params()`

**问题**：参数归一化此前有**两条链**——`fetcher.py::_params_for_paths`（路径用，6 步）与
`request.py::build_request`（请求用，8 步），前者是后者的子集（少 `ensure_exclusive_end` /
`ensure_millis`），`run_fetch` 一次运行**两条都跑**。风险不是"重复"，而是**正确性**：
`render_template` 对未解析占位符抛 `ConfigError`（不静默），而路径模板（`{source}` /
`{type}` / `{date_c}`）与 SDK kwargs 模板（`{start_date_ms}` / `{end_date_ms}` /
`{end_date_next}`）原本各只有一条链能解析——一旦有人把 kwargs 用的键写进路径模板，
或反之，运行时会直接崩。

**改法**：新增 `request.normalize_params(cli_args, *, type_config, source, fetch_type)`
为**唯一参数处理入口**，一次性跑完整条链（canonicalize → default_date → normalize_dates →
expand_range → year_month → compact → datex → exclusive_end → millis），返回**超集**上下文；
`source`/`fetch_type` 作为 `{source}`/`{type}` 注入并覆盖同名 CLI 值。`build_request` 改为
内部调用它；`fetcher.py::_params_for_paths` 整个删除，`run_fetch` 与 `--resolve-paths` 都调
`normalize_params`。**任何 `ensure*`/`normalize*`/`expand*` 都无条件跑一遍**，不等到使用点
再 call——配置模板无论引用哪个键都能解析，两条上下文不可能再漂移。

### §11.23 clean 新鲜度改为纯 hash、0 行记 empty.（2026-12-05，用户拍板）

**决策 1（去指纹）**：clean freshness gate 只比 `source_data_hash` == fetch done 的
`data_hash`，**不再计算或比较任何契约/规则/middleware 指纹**。契约变更后由用户手动
`clean_batch.sh --all` 或 `--overwrite` 重驱动。理由：

- gate 原先每个单元要起一次 python 算当前指纹（import pandas 约 1–2 秒），
  大 sweep（几十万记录）成本由它主导；hash 比较是纯字符串操作，零成本；
- 同一 clean done 记录里两种口径的指纹（顶层 declaration 口径 vs engine meta 的
  resolved 值口径）必然不一致，是审计消费者的混淆源；
- 指纹的"规则变更自动失效"收益被 --all 手动对账覆盖（本来就是规则变更后的标准动作）。

改动：`cleaner.fingerprint_for()` 删除；CLEAN_RESULT 行减为
`CLEAN_RESULT\t<exit>\t<unit>\t<outputs_json>`；`outputs[].fingerprint`（resolved 口径）
删除；clean done 记录不再存 `fingerprint` 字段（旧记录里的残留字段被 gate 无视，兼容）；
`dfx::clean::is_fresh` 去掉指纹比较参数；`dfx::clean::write` 签名同步减参；
clean_wrapper 不再启动映射/指纹 python 调用（每单元省 1 次 pandas import）。
注意：middleware 注册顺序约定（`SOURCE_MIDDLEWARES` 只追加不插入）**保留**——它仍决定
清洗行为，只是不再被指纹感知。

**决策 2（0 行 = empty.）**：数据源没错但回复 0 行（如非交易日）时，清洗产出 0 行
parquet 并正常写产物，断点由 wrapper 记 `empty.`（`prefix_for_exit(0, rows=0)` 现有
逻辑自然落到 empty. 分支）。实现：darwin-cleaner `CleanOptions` 新增 `allow_empty`
（默认 False 保持引擎原语义），fetcher `run_clean` 传 `allow_empty=True`；引擎对
输入 0 行与输出 0 行都不再抛 `CleanerDataEmptyError`。empty 单元之后是否重试由下游
逻辑决定，**不在 fetcher 考虑范围**。darwin-cleaner 版本 0.5.0 → 0.5.1。

测试：fetcher `test_cleaner.py` 加 `test_run_clean_empty_data_writes_empty_output`；
集成 `test_fingerprint_staleness_retriggers` 反转为
`test_gate_is_hash_only_fingerprint_not_compared`（旧指纹不触发重洗）；
darwin-cleaner 加 `test_allow_empty_keeps_zero_row_output_as_success`。
文档：README(en/cn)、batch-guide 8.2(en/cn，并修掉英文版重复的 8.2 标题)、
HANDOFF §4/§11 相应表述。

### §11.24 fetch 任务表改造：分组级展开 + 执行器运行时展开（2026-12-05，用户拍板）

**背景**：当前 `fetch_batch.sh` 的 `expand` 把配置矩阵（source×type）直接展开成扁平任务
列表，hist/loop 类型按 symbol 展开、截面类型按交易日展开，导致 baostock 单日任务表高达
17787 行（5924 股票 × 3 个 loop 类型 + 指数 + 截面）。用户判定：**任务表展开粒度错误**，
日期与 loop（symbol）两个维度不应在规划期展开，应各算一条，到执行器运行时再展开。

**决策 1（任务行格式）**：任务表输出为 `source|cat|type|date_args|item_args|exchange`
（2026-12-06 用户拍板增加第 6 列 exchange；此前为五列）。其中：

- `cat`：daily|hist|single|meta|snapshot（来自配置 `defaults.*.category`，该字段已存在于
  `adapter.json`，只是 `match_types` 之前没带出来）；
- `date_args`：**不展开**，是区间/单日描述（`--date D` 或 `--start-date X --end-date Y`），
  且每个 type 的 exchange 不同、交易日历不同（SSE/HKEX/NYSE），不能在任务表阶段展开；
- `item_args`：**不展开**，只放 loop 参数名（`--symbol`/`--index`/`--board-code`），值由
  执行器运行时 provider 填充；命令行若给了列表（如 `--symbol A,B`）则原样带上；
- `exchange`：**交易日历名**（SSE/HKEX/NYSE），从配置 `defaults.*.exchange` 取得，
  `--calendar` 显式值优先；`match_types` 带出该字段（`exchange` 早就在 adapter.json 里，
  之前 `match_types` 未携带）。执行器 `fetch_expand_dates` 直接用第 6 列，不再从 type
  名前缀推测——避免新增不按 `stock_us_*`/`stock_hk_*` 命名的 type 静默用错日历；
  仅在任务行缺第 6 列（旧任务表）时回退到 `calendar_for_type`；
- snapshot 类型无 loop、无额外参数（数据文件带 `{datex_c}` 时间戳路径，天然唯一），
  item_args 为空。

行示例：`baostock|hist|stock_hist|--start-date 1990-12-19 --end-date 2026-12-04|--symbol|SSE`。

**决策 2（日期逻辑）**：任务表展开前统一处理日期。

- `--date D` 与 `--start-date/--end-date` **互斥**（wrapper 已有检查）；
- `--date` 默认最近交易日（按 type 的交易所日历）；
- `--start-date` 默认 **1990-12-19**（上证开盘日）；
- `--end-date` 默认**上一个交易日**；
- 区间日期**从最新往旧排**（limit-outer 要取最新 N 个）；
- `--date D[,D2,...]` 逗号列表合法：**原样透传**进 date_args（`--date D1,D2`），
  不经过日历展开——显式日期是用户已确认的，逗号列表不是日历可解析的单日期
  （实现时发现并修复：此前会把整个列表当单日期传给 calendar 崩溃）。hist 类型
  配 `--date` 同样透传，执行器按单日 outer 逐日展开。

**决策 3（执行器运行时展开）**：`fetch_batch.sh` 执行器**逐条按任务行展开**（按 source
分组、组内 type 串行），对每行：

```
dates = 展开 date_args（按任务行 exchange 日历 / --date 列表，最新→旧）
outer_cnt = 0
for date in dates:                    # ── outer 循环 ──
  items = 展开 item_args（provider / 命令行列表）
  date_hit = 0; inner_cnt = 0
  for item in items:                  # ── inner 循环 ──
    if item 已 done: continue         # done 检查只在 inner 层
    inner_cnt += 1
    if inner_cnt > limit_inner: break
    wrapper 执行（--date D [--item]）
    if 结果不是 skip/processed: date_hit += 1
  if date_hit > 0: outer_cnt += 1     # outer 计数在循环底部
  if outer_cnt >= limit_outer: break
```

**outer 计数放循环底部、以 inner 实际抓取过为准**——这样已抓完的日期自动不占
`limit-outer` 额度，「数着数着」就被跳过（用户两次修正：先改为无 done 检查只计数，
再改为底部计数+date_hit 判定）。done 检查**只在 inner 层**。

**决策 4（--limit 映射，对齐 old-fetch）**：

- `--limit N` 按 cat 默认映射：daily/single/snapshot → **outer**（最新 N 个交易日，
  跳过不计）；hist/meta → **inner**（loop 次数）；
- 显式 `--limit-outer N`（日期数）/ `--limit-inner N`（loop 次数）**优先于** `--limit`
  默认映射（old-fetch `cli_resolve_limits` 同款：显式 > 默认）；
- **skip（已 done）一律不计入 limit**。

**决策 5（其他）**：

- `--cat`/`--no-cat` 过滤：复用 `comma_has`/`comma_rejects` 机制，取值
  daily|hist|single|meta|snapshot；
- `--board-code` **不是** fetch_batch 的静态参数——它是 adapter/type 级动态参数，由
  配置 `cli_args` 声明（如 zzshare `stock_ths_board_members_meta` 的
  `cli_args=["date","board_kind","board_code"]`），fetch_batch 只把配置 `cli_args`
  透传进 item_args 列，不硬编码；wrapper 已支持 `--board-code`；
- snapshot 的 `--moment` **不存在**（用户原先记忆有误）：新代码 snapshot 是带 `--date`
  的截面类型（`stock_snapshot` merge defaults.daily、无 loop）；真正带动态参数的是
  zzshare board 系列（`--board-kind`/`--board-code`）；
- 边界（待用户确认）：inner 结果 **fail.** 也算 date_hit（失败也是尝试过），只有
  skip./processed 不算——避免持续失败的日期永远卡住 outer 额度。

**决策 6（SUMMARY 计数语义，2026-12-05 实现时拍板）**：`SUMMARY total` 统计的是
**执行器实际执行的单元数**（= done + empty + skip + fail + other），不是任务表行数——
任务行是分组级的（一行含多个日期/多个 item），而 done/skip/fail 是单元级的，total 必须
与它们同维度才能对得上账。per-source 的 `SUMMARY source=...` 与全局 `SUMMARY` 均为
单元口径。

**改动文件**：`scripts/lib/batch.sh`（match_types 加 cat/exchange 列、expand 改六列分组级
输出、日期默认值、calendar_for_exchange）；`scripts/fetch_batch.sh`（加 --date/--cat/
--no-cat/--limit/--limit-outer/--limit-inner；执行器改逐行运行时展开：按第 6 列 exchange
日历/列表、done 跳过 inner、limit 计数；SUMMARY total 改单元口径）；
`scripts/fetch_wrapper.sh` **不改**（已支持全部参数）；`tests/`（--print-tasks 断言改六列
格式；执行器展开/limit/skip/日历用例）。

### 11.25 clean_batch 改为全局扁平调度（2026-12-06，用户拍板）

用户判定：clean_batch 按 source 分组、组内串行**不必要**，old-fetch 的扁平
`worker_run --max-parallel N` 全局并行更好。已实施：

- 删除 `run_group` / 组循环；整个 `TASKS_FILE` 直接交给 `dfx::worker::run`，
  `--jobs` = **全局并行单元数**（不再是每源一个串行组）；
- handler 写 per-unit `unit.<task_id>.out` + `.meta` 旁路文件，不再多 worker 并发
  写同一 `$src.agg`；主进程 wait 后统一聚合，保留 `SUMMARY source=...` 与全局
  `SUMMARY`（口径不变）；缺 WRAPPER_RESULT 的崩溃单元计入 `other`；
- 取舍：rate_limit 是进程本地的，全局并行下同 source 不再严格串行（old-fetch
  同款行为）；`fetch_batch` 仍按 source 分组串行，不受影响；
- 澄清（重要）：此前报告的 `clean_batch.sh` L127「管道退出码 bug」**不成立**——
  脚本 `set -uo pipefail`，`grep` 无匹配时管道状态为 1，fallback 正常写入；
  bash 实测确认。clean_batch 无需为该结论改代码。
- 验证：`test_clean_batch.py` 9 passed（新增 `test_batch_runs_units_in_flat_global_pool`，
  复制脚本树 + stub wrapper 时间线证明 3 单元在 `--jobs 3` 下真实重叠）。

## 12. select 阶段实现（2026-12-06）

### 12.1 范围与机制（用户拍板，逐项确认）

- **范围**：当时仅 select（多源合并 → `data/select/{date}/{ct}/`）。derive 未实现：
  引擎拒绝 `--stage 2`，`config/derive.d/` 仅作骨架（原 `select.d/` 改名而来），batch 留好
  独立阶段接口。**（此节为 2026-12-06 上午快照；derive 当日下午已实现，现状见 §13。）**
- **复用**：切片缓存读取（duckdb 按日期切片，先 `slice_hist.sh`，缺缓存 exit 7）；
  多源合并用 darwin-merger 加权语义；输出含 `_confidence` 列；dtype 照 duckdb 规范化
  （converter 从 clean 契约 `types` 表查，`cleaner.clean_type.base.types`）。
- **机制不变**：select 只吃缓存不回退 symbol 文件；done 前缀四元组
  done./empty./skip./fail.；`--overwrite` 下输出字节相同则不重写（result-comparison
  suppression，旧版语义）；输出存在且无 `--overwrite` → exit 6。

### 12.2 Python 引擎层（`src/darwin_fetcher/selector.py` + `share/select.py`）

- `darwin-select` 控制台入口（镜像 `share/clean.py`），249 项离线单测全绿。
- `_unify_dtypes` 改从合并契约 `types` 表读 converter（`type_def.converter or spec.converter
  or "numeric"`），不再类型名推断——修过一处名字错位（`CacheUnavailableError` →
  `UnsupportedError`，exit 7）与一处恒假 stage 守卫。
- 输出列序：symbol / trade_date 为 object，trade_status int8，数值 float64，`_confidence`
  object；manifest 含 sources / field_source_usage / conflicts / confidence_counts /
  lineage_count / cache 块。

### 12.3 切片缓存（`scripts/utils/slice_parquet.py` + `slice_hist.sh`）

- duckdb 排序（可溢出到 `SLICE_SCRATCH_DIR`，默认 `/tmp`）→ 每日期流式写出 +
  `_slice.json` marker（schema v2：`src_max_mtime_ns` + `rows_by_date`）。新鲜度=严格相等：
  max 文件 mtime == `src_max_mtime_ns` 则跳过。
- 退出码：0 成功 / 1 自检失败 / 2 参数错误 / 4 快照移动 / 5 无输入 / 7 锁被占 / 130 中断。
- 实测：真实 clean 数据 2 个 range 目录 → 5+2 日期缓存；重跑 `nothing to slice (2 already
  up to date)`。
- **MSYS 坑**：`TMPDIR` 是 Windows 路径，`rm` 会触发宿主 safe-delete 钩子；scratch 一律
  走 POSIX `/tmp`（`SLICE_SCRATCH_DIR` / `DARWIN_SH_TMPDIR` / `TMPDIR` 三处）。

### 12.4 Shell 编排层（select_batch / select_wrapper / select_done / 两个 scan）

- `select_batch.sh`：E 侧 `clean_parquet_scan.py`（date DESC, ct ASC，range date_key 按
  SSE 日历展开）+ D 侧 `select_done_scan.py`（fail.→0、skip.→SKIP_MTIME 哨兵）→ 单遍
  awk diff → `dfx::worker::run` 全局扁平调度（对齐 clean_batch §11.25，`--jobs` = 全局
  并行单元数）。
- **关键 bug 与修复**（本阶段踩坑，务必保留）：
  - awk 变量名 `END` 与 gawk 内置冲突 → 改 `E_END`；
  - Git Bash `/d/...` 路径 Windows Python 解析成 `D:\d\...` → `ROOT` 转 `D:/...`；
  - **D 侧为空时 `NR==FNR` 失效**（空文件不消耗 NR，第二文件上仍相等，diff 静默全空）
    → 改用 `FILENAME == DFILE` 分发；
  - Windows Python stdout CRLF 混入 TSV → `sed 's/\r$//'` 清洗。
- `select_wrapper.sh`：fresh gate（`input_latest_mtime` == 当前 max clean mtime）→ 调
  `darwin-select --overwrite`（stale 必重跑）→ 按退出码写 done./empty./skip./fail.；
  exit 7 → 该 ct 拉黑（quarantine），本批剩余 date 直接 skip，避免逐日撞同一堵墙。
- `select_done.sh`：checkpoint 契约与 clean 同构；`dfx::select::is_fresh` 对
  done./empty. 做 mtime 严格相等、skip. 恒终态、fail. 恒重试。
- Stage 0：跑 worker 前先对涉及 ct 跑一次 `slice_hist.sh --clean_type ...`（up-to-date
  时只是扫目录；缺缓存不阻断，由 exit 7 + quarantine 兜底）。

### 12.5 测试与验证

- 新增 `tests/integration/test_select_batch.py`（7 用例，stub darwin-select）：
  print-tasks 全列 / 建 done + 幂等 / check / --all --limit / newer 仅重跑旧单元 /
  fail 落盘 exit 1 / exit 7 quarantine。
- 全量离线：unit+contract+select_batch = 261 passed；clean 集成 41 passed；
  contract `test_utf8_lf_source_files` 修一处 `slice_parquet.py` marker 缺 `newline="\n"`
  （Windows 下写出 CRLF 被扫到）。
- 真实验证：`select_batch.sh --clean-type stk_ohlcv` 9 单元全 done（含 `_confidence`、
  manifest 完整）；幂等重跑 `nothing to do`；`--all --limit 1` / `--date` 组合正确。
- **测试偶发**：stub 用 `>>` 追加共享 calls 文件，Windows 并行丢行 → 相关用例 `--jobs 1`。

## 13. derive 阶段实现（2026-12-06，权威）

### 13.1 范围与机制（沿用 §12 用户拍板，未改机制）

- **目标**：从 Stage 1 的 `data/select/{date}/{ct}/` 派生 `stk_close` 等类型，输出仍落
  `data/select/{date}/{ct}/`（与 Stage 1 同目录结构，manifest 中标注来源）。
- **配置**：原 `select.d/` 已改名 `config/derive.d/`，作为 derive 阶段配置；
  `config.derive_contract(ct)` 依据 `depends_on` 判定路由：非空 → derive，否则 select。
- **路由门禁**：`darwin-select --stage N` 传入值必须与契约实际 stage 一致，否则 exit 2；
  不传 `--stage` 时由契约自动选择。Stage 1 行为不受影响。
- **用户约束**：复用 pypi 发布的 `darwin-*` 库，不轻易改机制，改前先问，避免冗余代码。

### 13.2 Python 引擎层（`src/darwin_fetcher/derive.py` + `selector.py`）

- **公式编译**：三段正则替换 + 占位符（长占位符优先展开，避免短名前缀误替换）→
  受限 `eval`；globals 白名单 `{"__builtins__": {}, "pd", "np", "abs"}`，
  局部变量只有 `_self` / `_deps`。字段依赖顺序由 `topo_sort_fields` 拓扑排定。
- **依赖对齐**：`_resolve_prev_trade_date` 用 `darwin_calendar` 把 lag1 映射到前一交易日；
  `_align_deps` 按 symbol 对齐 lag0/lag1，symbol 级缺失 → NaN + `is_first` 标记。
- **异常语义（对齐 old-fetch，实测修正）**：
  - `FormulaError(FetchError)` → **exit 1**（业务失败，可重跑）；
  - `DeriveSkipError(SkipError)` → **exit 5**（无可用基表，跳过）；
  - 对照 old-fetch：SelectorConfigError→2、DataNotFound→5、OutputExists→6、
    CacheUnavailable→7、其他→1。
- **`DeriveResult`** 返回 `formula_map` / `expect_zero_map` / `first_row_policy` /
  `on_prev_missing`，供 manifest 与诊断使用。
- **`selector._run_derive`**（引擎内部分支，对外统一称 derive）：`--check` 输出
  `{"is_derived": true, ...}` 的契约 JSON；正常路径 derive() → 排序 → manifest →
  输出抑制（--overwrite 下字节相同不重写）→ 打印 `SELECT_RESULT ... {"stage": 2, ...}`；
  select check JSON 加 `"is_derived": false`。

### 13.3 derive done 契约（`scripts/lib/derive_done.sh` + 两个 scan）

- 路径 `data/done/derive/{date}/{prefix}{ct}.json`，四前缀 done./empty./skip./fail.，
  镜像 `select_done.sh`；记录中 `"stage": "derive"`。
- **freshness 基准是 deps 的 max mtime（不是 clean 输入 mtime）**，字段名仍为
  `input_latest_mtime`，由 `derive_deps_scan.py` 提供。
- `derive_deps_scan.py` 输出 `{ct}\t{exchange}\t{dep_ct}\t{lags}\t{source}`；
  实测 `stk_close SSE stk_adj 0,1 0` + `stk_close SSE stk_ohlcv 0,1 1`。
- `derive_done_scan.py`：fail.→0、skip.→SKIP_MTIME 哨兵（253402300799）、done.→记录值；
  date DESC + ct ASC。

### 13.4 Shell 编排（`derive_batch.sh` + `derive_wrapper.sh` + `derive_task_scan.py`）

- `derive_task_scan.py`：derive 差异集。候选日期 = **source 基表的 select-done 日期覆盖**
  （派生 ct 的 domain 由基表定义）；`max_dep_mtime` = 所有 `(dep_ct, lag)` 的 select-done
  mtime 最大值（lag1 经 `darwin_calendar` prev-trade-date 映射，首交易日无 lag1 则该项
  不贡献 mtime）；对比 derive-done 记录，无记录或 deps 更新则列入差异集。
  注意：必须先 `fetcher_config.load_config()` 才有依赖配置。
- **derive 串行执行**：派生 ct 的依赖可能是另一个派生 ct 的输出，存在 DAG 依赖；
  `derive_batch.sh` 的 ct-ASC 任务扫描是一级 DAG 的弱拓扑序，因此 derive 不用全局并行
  池，按 diff 顺序逐个跑；单个 fail 继续、累计到 130 中断。
- `derive_wrapper.sh`：镜像 `select_wrapper.sh`，门禁变量换成
  `DEPS_LATEST_MTIME`（对比 done 的 `input_latest_mtime`，相等 → fresh，exit 6）；
  共用 `DARWIN_SELECT_BIN`。
- **`select_batch.sh` 与 `derive_batch.sh` 各自独立**（2026-12-06 重构）：select batch
  只做多源合并，derive batch 单独调度；去掉 `--no-derive` / `--derive-only`。
  SUMMARY 分别为 `SUMMARY (select)` / `SUMMARY (derive)`；`--check` 各自输出 diff set。

### 13.5 测试与验证

- `tests/unit/test_derive.py`（18 用例）：`TestCompileFormula`（6）+ `TestEvaluateFormula`（4）
  + `TestTopoSort`（2）+ `TestDeriveEndToEnd`（6），全绿。
- `tests/integration/test_select_batch.py` 含 `TestDeriveBatch` 4 用例：
  derive 落盘 / 幂等 / deps 移动重跑 / fail 路径；select 7 用例 + derive 4 用例共 11 项，
  分别调用 `select_batch.sh` / `derive_batch.sh`。
- 真实数据冒烟：`stk_adj` 缺失时 exit 1（FormulaError），无基表 exit 5；合成数据验证
  11-30 fail（lag1 的 11-27 缺）、12-01/12-02 done，重跑被 done 门禁拦住（exit 6）；
  wrapper fresh/mismatch 语义正确；真实 derive 输出 5225 行。
- **分批离线回归 410 项全绿**（Windows 全量会超时，按批跑）：
  unit+contract+select_batch=284、clean_batch+clean_consumer=18、
  clean_event_consumer=6、clean_scripts=17、test_scripts=64（9m22s）、
  fetch_pipeline+三个 collect 测试=21；`test_live_baostock` 带 live 标记未跑。

### 13.6 踩坑（保留，勿踩第二遍）

- **空 dep 与文档不符**：old-fetch `_align_deps` 对整文件缺失的依赖返回**无列** DataFrame
  （不是"全 NaN"），formula 引用该列必然 KeyError → FormulaError（exit 1）。
  `on_prev_missing` 文档写"均为 NaN"与实现不符；symbol 级缺失才是 NaN + `is_first`。
  单元测试据此拆成两个用例：整 t-1 目录缺失 → FormulaError（消息含 `stk_ohlcv@lag1`）；
  部分 symbol 缺失 → NaN + is_first。
- **fixture 必须构造恒等式**：`stk_close(t0) = close_prev * adj0 / adj1`，不是
  `close(t0) * adj(t0)`；早期 fixture 数学写错导致"正确代码测出错误结果"。
- `config.load_config()` 不接受 root 参数；`derive_task_scan.py` 的 `main()` 内必须先加载
  配置，否则依赖表为空。
- `deps_fingerprint` 由公开名改为私有 `_deps_fingerprint` 时须同步从 `__all__` 移除。
- Windows safe-delete 钩子会拦 `mktemp` 生成的临时路径，测试改用项目相对路径
  （`.tmp_dtest/`）。
- SUMMARY 文案：`SUMMARY (select) total=...` / `SUMMARY (derive) total=...`，
  与旧 `SUMMARY total=...` 不同，断言需同步。

---

## 14. 清洗契约补全与快照日期补列（2026-12-06，权威）

> 详细调研与字段矩阵：`docs/derived-and-clean-contracts-proposal.md`。

### 14.1 用户拍板的两个原则

1. **衍生字段不剥离**：derive 从客观字段**独立计算**同一指标，用现有 `expect_zero`
   与源字段做差值对比确认（双算校验），不删 clean output 的源字段。
2. **量比 lag2-5 暂缓**：滚动窗口更适合入库后用 SQL
   `AVG(volume) OVER (... ROWS BETWEEN 5 PRECEDING AND 1 PRECEDING)` 计算；
   `darwin-fetcher` 无入库阶段（`marketdb` 只是 fuyao 调研工具），不扩展 derive 引擎。

### 14.2 新增 6 个 clean.d 契约（覆盖 7 个此前无映射的 fetch type）

| 契约 | fetch type | 字段依据 |
|---|---|---|
| `stk_us_profile` | finzdata.stock_us_profile + yfinance.stock_us_info | 真实 189 列 parquet 取稳定子集 |
| `stk_us_fundamentals` | finzdata.stock_us_fundamentals | SEC XBRL 长表 |
| `stk_us_code_meta` | massive.stock_us_code_meta | Polygon tickers 字段（fetch 中 disabled） |
| `stk_1m_us` | yfinance.stock_us_1m | 仿 stk_5m（fetch 中 disabled） |
| `stk_us_actions` | yfinance.stock_us_actions | Date/Dividends/Stock Splits/Capital Gains |
| `stk_us_financials` | yfinance.stock_us_financials | 年报三表长表 |

3 个 `cleaners/*.json` 同步加 `outputs`/`mapping`/`context`；所有配置的 fetch type
现在都有清洗映射。字段用规范 snake_case，源字段名由 cleaner 映射
（`longName→name`、`T→symbol`、`Dividends→dividend` 等）。

### 14.3 快照类 trade_date 补列（用户确认的小机制扩展）

快照 parquet 无 `trade_date` 列，run day 在 done 记录 `data_path` 的日期目录里。
- `_common.py` 新增 `unit_fill_trade_date`（通用，仿 `unit_fill_symbol`），
  最初追加到 `SOURCE_MIDDLEWARES` 末尾（**不改既有注册顺序**）——该位置已在 §14.5 调整；
- `cleaner.resolve_context` 支持特殊来源 `data_path_run_day`，从 data_path /
  manifest_path 提取 8 位 YYYYMMDD 段；
- 4 个快照类型声明 `context.trade_date = data_path_run_day`。

真实数据验证：`stock_us_info/AAPL.parquet`（189 列）`--check` 输出
`stk_us_profile` 1 行 14 列，trade_date=20261204，`degraded=false`。
公式字段（change/change_pct/amplitude）因 base 继承产生 6 条 warning（缺 close 等列），
不影响输出正确性。

### 14.4 验证与踩坑

- `tests/unit` + `tests/contract` + `tests/integration/test_select_batch.py`：284 passed；
- clean 集成：clean_batch+clean_consumer 18、clean_event_consumer+clean_scripts 23；
- 测试预期同步：`test_clean_scripts.py::test_no_mapping_writes_skip` 与
  `test_cleaner.py::test_run_clean_skips_unmapped_type` 原用 `stock_us_profile` 测无映射，
  现改用一个**故意不存在的 type**（如 `stock_us_unmapped_type`），因为所有配置 type 都有映射了。

### 14.5 trade_date 填充合并（消除重复，用户确认「最干净方案」）

审查发现 `unit_fill_trade_date` 与两个源专属 filler 重复：
`fuyao_fill_trade_date` 与其逻辑完全相同且排在它**之后**（order=16 组内按注册先后），
是死代码；`ftshare_fill_trade_date` 的「从 unit 取日期」分支也由通用 filler 覆盖。
按用户确认的最干净方案合并（本次**改了注册顺序**，属用户明确授权的机制调整）：

- `unit_fill_trade_date` 成为**唯一的 unit 常量入口**，与 `unit_fill_symbol` 一起
  注册在 order=16 组**最前**，声明 unit 日期的来源（fuyao/ftshare 的 `unit`、
  yfinance/finzdata 快照的 `data_path_run_day`）全部由它填；
- `ftshare_fill_trade_date` 只保留 `ts_millis`（UTC+8）派生，hist 类型用；列已存在即
  no-op，于是 snapshot 的 unit 日期（而非采集时刻 ts_millis）胜出；
- **删除整个 `middlewares/fuyao.py`**（文件里仅那一个冗余 filler）；
  `fuyao.json` 的 `context.trade_date = unit` 保留，由通用 filler 消费；
- `__init__.py` 文档/注册/`__all__`/`EXTRA_READ_COLUMNS` 同步；`cleaner.py` 的注释同步。

执行顺序（实测 registry）：`unit_fill_symbol` → `unit_fill_trade_date` →
`ftshare_fill_trade_date` → `massive_fill_trade_date` → `yfinance_fill_trade_date`，
`yfinance_flatten_columns`(order=8) 仍最先。验证：`test_cleaner.py` 31 passed。

### 14.6 复用 darwin-shell 消除 shell 层重复轮子（用户确认逐项改造）

针对 fetcher shell 层与 darwin-shell 重复的能力，按"改造一个测试一个"逐项处理：

**#1 JSON 字段读取**：`done.sh` 的 `record_field`/`manifest_field` 两段 inline Python
（~28 行）改为 `dsh::json::get`（2 行）；`dfx::done::load_json` 自动发现 vendored
jq（`tools/jq.exe`，jq 1.7.1），通过 `DARWIN_SH_TOOL_JQ` 覆盖，显式环境变量优先。
验证：新增 RED/GREEN 守卫测试，`test_scripts.py` 66 passed。提交 `5037bf8`。

**#2 CLI 参数解析**：`fetch_batch.sh` 手写 `while/case`（27 行）迁到 `dsh::cli` 声明式
spec——自动生成 help、值校验、互斥组、`--` 透传。同时新增 `--month YYYY-MM` /
`--last-month`，接 `dsh::datetime::{month_range,add,today}`（无 GNU-only `date -d`）。

关键实现点（踩坑记录）：
- `dsh::cli::flag` 只写字面 `true`，每个布尔参数需独立 target 变量再折成 int；
  直接写 `OVERWRITE/DRY_RUN` 等会产生 `[: true: integer expected`；
- `if ! cmd; then rc=$?` 取到的是 `!` 的返回码 0，须先 `cmd; rc=$?` 再判断；
- `--start/--end` 是区间的两端、必须能共存，互斥组只能拆成 `date|start` 与
  `date|end`，不能放同一个组；
- 未知参数在 `dsh::cli` 落入 `DSH_CLI_REMAINING` 而非报错，需显式检查并拒绝，
  否则拼写错误会静默降级成全量抓取；
- `--help` 在 `dsh::cli` 返回 USAGE=2，解析前拦截以保留原来的 exit 0；
- old-fetch 的下划线别名（`--last_month`/`--no_source` 等）在解析前归一化为 kebab。
- 2026-12-08 更新：下划线别名层已按"CLI 一律 kebab"约定移除——下划线拼写直接按
  unknown argument 拒绝；本段以下 `--start/--end` 等旧参数名已统一为
  `--start-date`/`--end-date`（历史段落中的旧名保留原样以忠实记录当时行为）。

`common.sh` 新增 `dfx::dsh_dir` / `dfx::dsh::use` 统一加载入口。
验证：`test_scripts.py` **70 passed**（含 4 个新增 RED/GREEN 测试）。

### 14.7 全部 shell 脚本统一声明式 CLI（公共层）

把 #2 的模板抽到 `common.sh` 的 `dfx::cli` 层，并改造剩余 9 个脚本：
- `dfx::cli::begin/value/flag/mutex/finish` 薄封装 `dsh::cli`；
  `finish` 统一处理 help(exit 0)、下划线别名归一化、未知参数拒绝、flag 折叠
  （`CSV_FLAG -> CSV=1`，调用方显式列出 flag 变量，不碰库私有状态）；
- 改造：`fetch_batch`（迁到公共层）、`clean_batch`/`select_batch`/`derive_batch`、
  `fetch_wrapper`/`clean_wrapper`/`select_wrapper`/`derive_wrapper`、
  `clean_consumer`/`clean_event_consumer`；
- `slice_hist.sh` 未动（`_save_arg` 重建命令逻辑与 dsh::cli remaining 语义不同，
  且无测试覆盖）；`common.sh` 的 while 是 .env 解析，非参数解析；
- 2026-12-08 更新：`slice_hist.sh` 已迁 `dfx::cli`（未迁的理由随迁移消除；顺带修复
  `--no-require-complete` 这类 flag 误用 `_save_arg` 会吞下一个选项的问题），
  补 `TestSliceHistCli` 守卫测试；下划线别名层整体移除（见 §14.2 更新注记）。
- 公共层新增 4 个测试（TestCliHelper）：别名归一化、help exit 0、未知参数拒绝、
  flag 折叠。

验证：全量 shell 集成测试 **116 passed + 1 flaky**
（`test_worker_run_bounded_concurrency` 在 17 分钟高负载下 overlap 窗口被调度抖没，
单独重跑通过；worker.sh 未改，属已知时序敏感测试）。

### 14.8 stats 汇总 + 企业微信通知（用户确认，跳过 checkpoint 内核）

复用 darwin-shell 的 stats/notify，替代 4 个 batch 手写汇总计数器；notify 渠道
按 old-fetch 实现为企业微信机器人 webhook。

**#3 stats**：新增 `scripts/lib/stats.sh`，`dfx::stats::summary/record_only`
把 stage 计数写入 `dsh::stats`，并生成全局 `RESULT` 数组供 notify 消费。
SUMMARY 文本**保持原格式**（测试断言不变）；derive 的 `ok=` 行保留原文，
只用 `record_only` 记录。踩坑：`dfx::stats::result --into RESULT` 必须显式调用，
否则 notify 拿不到数组。

**#4 notify**：新增 `scripts/lib/notify.sh`，注册 `wecom` transport：
- `WX_ROBOT_KEY` → `https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=...`
  （照 old-fetch `send_wx_notification`），curl POST，校验 HTTP 200 + `errcode:0`；
- JSON 用 vendored jq（`tools/jq.exe`）构造，避免 old-fetch 字符串拼接缺陷；
- `dsh::notify::configure --max-chars 4096`（企业微信上限）；
- 4 个 batch 加 `--notify`（默认关，经 `dfx::cli`），结束时 `dfx::notify::send_result`；
- **best-effort**：未设 key / curl 失败 / API 错误只记日志，不影响 batch 退出码；
- 测试用 `DARWIN_NOTIFY_CURL` stub，不发真实网络请求。

踩坑：`dfx::cli::finish` 把 `NOTIFY_FLAG` 折叠为 `NOTIFY=1`（去 `_FLAG` 后缀），
batch 里须检查 `NOTIFY` 而非 `NOTIFY_FLAG`；条件末尾加 `|| true` 防止未触发时
影响脚本退出码。

验证：新增 TestStatsLib(3) + TestNotifyLib(3) + TestBatchNotify(3) 共 9 个测试。

### 14.9 三处小重复清理（P1/P2/P3，含 darwin-calendar 0.1.1）

来源：`docs/perf-audit-2026-12.cn.md` 的 Python 重复轮子小节（P1–P3）。

**P1 删除单值转发壳**：`dates.normalize_date_input` 是 `darwin_calendar.normalize_date`
的一行转发，而库里**同名函数是区间解析器**（`start/end/ms -> (start_c, end_c)`），
单值/区间两种语义共用一个名字极易误读。删掉本地壳，`request.normalize_dates_in_params`
直接调库的 `normalize_date`；测试 `test_single_date_normalizer_is_the_library_one`
把"不得再出现该本地名"钉住（同时断言库里两名不是同一对象）。
`dates.date_to_compact` 保留（无命名冲突，作为 compact 动词别名）。

**P2 库加 `tz` 参数 + `millis_to_date`（darwin-calendar 0.1.0 → 0.1.1）**：
- `date_to_millis_start(date_c, tz=CST)` / `date_to_millis_end(date_c, tz=CST)`：
  原来硬编码 UTC+8，现按传入时区解释当天。默认值保持旧行为，库内 `chunks.py` 调用不变。
- 新增 `millis_to_date(value, tz=UTC) -> Optional[str]`：`date_to_millis_*` 的反向
  （epoch ms → 日期），无法解析返回 `None`。fetch 的 `dates.millis_to_iso` 改为委托它。
- fetcher 侧 `_millis_for_day` 删除，`run_date_params` 直接调库；
  `tests/unit/test_dates.py` 里钉死的 NYSE `1796360400000` 与「NYSE−SSE=13h」断言原样通过，
  即等价性证明。
- **接线**：`pyproject.toml` 依赖下限提到 `darwin-calendar>=0.1.1,<0.2`，并把
  `darwin-calendar` 加进 `[tool.uv.sources]`（editable path）——此前它只是
  site-packages 的拷贝，改库不会生效。本机无 uv，用
  `pip install -e ../darwin-calendar --no-deps` 落地；`uv.lock` 待有 uv 的环境再 `uv lock`。
- 发版顺序：darwin-calendar 0.1.1 需先发布，fetcher 才能从 PyPI 装到。

**P3 原子写收敛到一处**：`writer.write_parquet_atomic(frame, path, *, csv, mkdir, compression)`
成为唯一 parquet 落盘点；`Writer.write` 与 `selector`（原 `_write_parquet_atomic`，两处调用）
共用它。`selector` 因此不再 `import os`。
CSV 临时文件从 `<stem>.csv.tmp` 改为 `<stem>.csv.tmp.<pid>`（同目录、仍原子）。

验证：unit 271 passed（含新增 test_writer 3 个、test_dates 1 个）；
darwin-calendar 自身 63 passed（含新增 tz / millis_to_date 3 个）。

### 14.10 连带修复：`fetch_batch.sh --no-clean` 从未生效（既有 bug）

§14.9 全量回归时 `test_clean_consumer::test_batch_no_clean_skips_consumer` 失败，
在**未带本次改动**的 HEAD 上复现，故为既有缺陷。

根因：`dfx::cli::finish` 把列出的 flag 变量从 dsh 字面量 `true` 折叠为 `1`
（名字无 `_FLAG` 后缀时**原地**改写），而 `fetch_batch.sh` 折叠后仍比较
`[ "$CLEAN_ON" = true ]` / `[ "$CLEAN_OFF" = true ]`，两个判断恒假
→ `CLEAN` 保持默认 1：`--no-clean` 被静默忽略（`--clean` 因默认即为真，看不出差别）。
这与 §14.8 notify 踩的坑同源（折叠后名字变了 / 值变了），已改成比较 `= 1`。

影响面：仅 fetch 阶段；修复后 clean-as-you-fetch 才能真正关闭，`--no-clean` +
后续 `clean_batch.sh` 的用法恢复预期。其他脚本都按 `X_FLAG → X=1` 的约定写，未受影响
（`grep -rn '= true \]' scripts/` 已确认只剩 common.sh 内部对折叠前值的检查）。

### 14.11 性能整改 B2/B3/B4（展开 95s → 7.9s，单次 resolve-paths 3.0s → 0.5s）

来源 `docs/perf-audit-2026-12.cn.md` B2/B3/B4，用户确认后按 TDD 实施。

**B2 让 `--resolve-paths` 不再拖 pandas**（3.0s → 0.50s，实测六倍）
- darwin-calendar 0.1.1 把 core/pandas 相关符号改成 PEP 562 惰性再导出，
  `import darwin_calendar` 2.4s → 0.22s；新增静态 `exchange_timezone()`（zone 表，
  不构建日历对象），fetcher 的 `dates.exchange_timezone` 薄壳删除、直接调库。
- `dates.last_trading_day` 内部按需 import `get_last_trading_day`。
- `fetcher.py`：适配器与 `darwin_collector`/`Writer` 改为函数内 import，只在实际抓取前加载。
- `request.py`：`darwin_collector`（CollectRequest/Policies）改为 `build_request` 内 import。
- 回归守卫：`tests/unit/test_import_cost.py`（两个子进程断言：import 入口包与跑
  `--resolve-paths` 时 `pandas` 不在 `sys.modules`；已验证在改动前的 HEAD 上会失败）。

**B3 展开阶段的日历计算：每行一次 → 每批一次**（95s → 7.9s，实测 12 倍）
- `dfx::batch::trading_days_into <var>`：缓存键 `start|end|calendar`。
  要点是**不能**用 `$(...)` 捕获——子 shell 会让缓存失效；用 `printf -v`
  在当壳赋值，并在 `expand` 内不再产生子 shell。
- 踩坑：函数内不能有同名 `local days`，bash 动态作用域会让 `printf -v` 写进
  局部副本（表现为日期全变空）。
- `dfx::batch::days_prefetch <start> <end> <cal...>`：一次 python 进程算完所有
  需要的日历，提前灌缓存；`expand` 改两遍：先 `mapfile` 读 `match_types`，
  预扫非 hist 行收集日历集合，prefetch，再逐行展开。
- 每行原本的 5 处子 shell（comma_has/rejects 的 `printf|tr|grep`、
  `calendar_for_exchange`、`item_arg_for_type`、`region_for_type`、`paste`）
  全部换成纯 bash / `printf -v` 的 `_into` 形式；冷展开 6.2s → 0.59s。
- `comma_has` 改为 `case ",$list," in *",$item,"*` 前后加逗号围栏，避免
  "a" 命中 "ab"，且 `$item` 里的正则/通配字符不再有特殊含义。

**B4 loop 名随任务行走**（去掉每行一次配置读取的 python 进程）
- 任务行格式：`source|cat|type|date_args|item_args|exchange|loop`（新增第 7 列），
  `--print-tasks` 同格式，已同步更新 6 处金标测试与两处文档注释。
- 新增纯函数 `dfx::batch::items <type> <item_args> <loop> <symbols_spec>`，
  执行器（`fetch_unit_handler`）直接调它，不再为了拿 `loop` 去 `dfx::py` 读配置。

**顺带记录（未做，留给 B1）**：`fetch_wrapper.sh` 的 bash 侧固定开销实测
≈2.2s/单元（`dfx::done::command_json` 每次起一个 python 进程、`dfx::log::init`、
done 路径推导），加上 resolve 0.5s + fetch 3.9s，单单元仍约 7.6s；
B1（合并 resolve+fetch）与 command_json 批量化应在下一轮处理。

### 14.12 性能整改 B5：已完成标的预过滤（§11.24 决策 3 的 inner 层 done 检查）

§11.24 决策 3 的伪码里写着 `if item 已 done: continue`，但执行器一直没实现：
每轮增量要把每个已完成 symbol 也起一个 wrapper（实测 ~7.6s/单元，resolve 0.5s +
fetch 3.9s + bash 2.2s）才拿到 exit 6 跳过。全市场 1.7 万标的时这是小时级浪费。

**做法**（`scripts/lib/batch.sh` + `scripts/lib/done.sh` + `fetcher.py`）
- `dfx::batch::pending_items <root> <overwrite> <src> <type> <date> <item...>`：
  在 inner 层展开前过滤已终态的 symbol；`--overwrite` 时不过滤。
- **date_key/filename 是 python 侧路径事实**（hist 是 `D_D`、datex 类型是 run day），
  bash 猜不出，所以新增 `--resolve-paths --items-stdin`：读 stdin 每行一个 item，
  一次进程输出每 item 一行
  `item / data_rel / manifest_rel / date_key / filename / datex / date`。
  一个 (source,type,date) 只花一次 resolve（≈0.5s，且已无 pandas）。
- 终态判定用新加的 `dfx::done::is_processed_fast`（与 `is_processed` 同规则：
  `skip.` 恒终态、`done.` 恒终态、`empty.` 仅非当日终态——当日 empty 可重试），
  **唯一差异是不做 manifest hash 快照校验**（那要逐条读 manifest，正是要避免的开销）。
  wrapper 对自己真正执行的单元仍走完整 `is_processed`；`--no-prefilter` 提供严格路径。
- 安全网：resolve 失败、或返回行数与 item 数不一致，一律退回全量列表（绝不静默丢活）。
- 汇总：每源 SUMMARY 增加 `prefilter=N`，另打印一行总计（测试原断言用子串匹配，不受影响）。

**实测**（`stock_index_single`，20 个 symbol，其中 19 个已 `skip.` 终态）
- 开预过滤：16.2s（1 个真单元 + 一次批量 resolve）
- `--no-prefilter`：63.8s（20 个 wrapper 全部起来）
- 即每个已终态 symbol 省 ~2.5s（dry-run 口径；真实抓取时省得更多）。

**连带修复：index 类 loop 的 item 槽位**（§11.24 决策 1 的 `--index` 与实现不符）
`item_args` 之前对 `loop_index_*` 输出 `--index`，但 fetch CLI 只有动态 `--symbol`
一个槽位，wrapper 直接把 `--index` 当未知参数拒绝（实测 `Unknown parameter: --index`）
→ baostock/tushare 的 `stock_index_single`、ftshare `stock_index_global_*` 通过批处理
根本跑不起来。现统一输出 `--symbol`（loop 名只决定 symbol 宇宙，不影响参数名），
6 处金标测试同步。

### 14.13 连带修复：`--help` 退出码 2 → 0，帮助文本不再泄漏实现注释

做 B5 时加 `--no-prefilter` 才发现：**所有 10 个脚本的 `--help` 都退出 2**。
`dfx::cli::finish` 命中 `-h/--help` 后 `return 0`，调用方 `|| exit $?` 见 0 便继续
往下跑，最终撞到"参数不全 → usage; exit 2"，帮助还会打印两遍。

- `scripts/lib/common.sh`：help 分支改为 `exit 0`（help 是终止状态，不是"继续"）。
  所有调用方都受益，且错误路径仍返回 2。
- `usage()` 原来是 `grep '^#' "$0"`——把文件里所有以 `#` 开头的**实现注释**也打进帮助。
  改成只取首个非注释行之前的注释块（awk），fetch_batch / clean_batch / select_batch /
  derive_batch / clean_consumer / clean_event_consumer 六处同步。
- 新增 `TestHelp`（2 个测试）：`--help` 退出 0、只打印头部、不出现 `set -uo pipefail`
  之类的实现细节、Usage 只出现一次。

### 14.14 B7（--end 默认按各自日历）+ B8（单元级锁）

**B7：`--end` 的默认值是分市场的**
旧逻辑在 `fetch_batch.sh` 里用 SSE 的上一交易日算出**一个** END 应用到所有行，于是
美/港股类型的区间末端由上海日历决定：2026-10-05（A 股国庆休市、美股照常）时，
美股行会被截到 09-30，静默漏掉 10-01、10-02 两个 session。
- 新增 `dfx::batch::last_trading_day_into <var> <calendar>`（按日历缓存），
  "今天"取交易所本地 run day，`DFX_DATEX` 可钉住（测试与 wrapper 共用同一语义）。
- `days_prefetch` 现在同时算出每个日历的 row_end（输出 `cal<TAB>end<TAB>csv`），
  写进 `_DFX_BATCH_END_CACHE`；`expand` 的 hist/非 hist 分支都按行日历取 end。
- `--end` 显式给出时依旧一视同仁（`test_explicit_end_applies_to_every_calendar`）。
- 踩坑：bash 的 `local a="$1" b="$a"` 会**先展开所有词再赋值**，`b` 拿到调用方的空值；
  必须拆成两行（`last_trading_day_into` 里踩了一次，表现为 key 为空 + bad array subscript）。

**B8：单元级互斥锁**
old-fetch 有"同参数正在运行"的单元锁（rc=7）并在批头清理陈旧锁；新管线没有，
cron 与手工重跑撞车时会各自 resolve、各自发现无断点、各自抓一遍。
- `dfx::lock::acquire_unit <root> <stage> <name>`：包装 darwin-shell 的
  `dsh::lock::acquire`（flock，进程退出内核自动释放，崩溃不会留死锁），
  锁目录 `$ROOT/data/locks/<stage>`。返回 0 拿到 / 8 被占 / 3 锁不可用。
- `fetch_wrapper.sh` 在**断点 gate 之前**拿锁，锁名 `source.type.date_key.filename`
  （非法字符替换为 `_`）；被占则写 `WRAPPER_RESULT\t8\tprocessed` 并 exit 8，
  不写任何断点、不抓数据。
- 新增退出码 **8 = locked**（口径写进 `docs/done-contract.md` §3）：与前缀 `none`
  对应，batch 把 8 当"没真跑"（`5|6|8`），worker skip 码也加上 8，因此并发撞车
  计为 `skip=` 而不是失败。
- 锁不可用（Git Bash 没有 flock、锁目录不可写）→ 打 WARN 后按原样继续，不失败。
- 测试用 `DFX_LOCK_ACQUIRE` 桩（同 notify 的 `DARWIN_NOTIFY_CURL` 模式）覆盖
  0/7/3 三种返回：正常跑、exit 8 且无断点、降级继续。

### 14.15 B1（路径计划复用）+ B6（clean 触发粒度）

**实测先做，再改**（Git Bash，stub fetch 排除网络；每秒开销用单步计时）：

| 组成 | 实测 |
| --- | --- |
| `--resolve-paths` 单次 | 546 ms |
| `clean_consumer.sh` 空转启动 | 2180 ms |
| `clean_wrapper.sh` 单次（含 python 清洗层导入） | ~1600 ms |
| 一个 daily 单元的 wrapper 总时长（stub） | ~2.5 s |

结论：**每单元两次 python 启动（resolve+fetch）里，resolve 只占 0.55s；真正的浪费在
clean 侧——每个成功单元都要付一次 2.18s 的 consumer 启动 + 一次 1.6s 的清洗层导入，
即使那个清洗单元已经被清过了。** 所以 B6 的收益远大于 B1。

**B1：路径计划复用**
- `dfx::batch::pending_items` 在解析 item 列表时把每行（item/data_rel/manifest_rel/
  date_key/filename/datex/date）写进 `$RESULTS_DIR/<src>.<type>.<date>.plan`。
- `fetch_run_unit` 对带 symbol 的单元追加 `--plan <file> --plan-item <symbol>`；
  wrapper 用 `awk` 精确匹配取行，命中就不再启动 python 解析；未命中/无 plan 回退原路径。
- 效果：一个日期的 N 个 symbol，resolve 进程从 N 次降到 1 次（每 symbol 省 0.55s）。
  daily 单元（每日期 1 个）不受影响——除非改成整批一次解析，否则没有可省的重复。

**B6：clean 触发粒度 + 廉价预检**
- 之前：每个成功单元 inline `clean_consumer.sh --max 1`。现在：**每个日期一次**
  （inner 循环结束后 drain，`--max` 取该日单元数 + 1），consumer 启动 2.18s 摊到整日。
- `clean_consumer.sh` 增加预检：按 `clean_wrapper` 相同的投影（manifest_path 决定
  date_key/filename）先调 `dfx::clean::is_fresh`，命中就直接 ack，不启动 python 清洗层。
  一个 drain 里同一清洗单元重复出现 N 次时，只付 1 次 1.6s。
- 效果（3 symbol 同日）：consumer 3→1 次、清洗层 3→1 次，合计约 **13s → 4.7s**
  （约 2.7s/symbol）；17k symbol 的日增量按此推算省 ~11 小时。

**踩坑：** `set -u` 下新增的 `--plan/--plan-item` 变量忘了初始化，`[ -n "$PLAN" ]`
直接 `unbound variable` 退出 1；更坑的是这会让 wrapper 秒退，基准测试因此"变快"，
差点把假数据当收益。补 `PLAN=""; PLAN_ITEM=""` 后重测：daily 单元 2.5s（before 2.6s），
符合"B1 只对 loop 单元生效"的预期。

验证：新增 `test_plan_row_skips_the_resolve_process`（stub 拒绝 resolve 仍成功）、
`test_loop_units_reuse_the_batch_plan`（3 单元只 1 次 resolve）、
`test_repeated_events_for_one_unit_are_acked_without_cleaning_again`
（3 事件只启动 1 次清洗层；该测试在旧 consumer 上会失败）。

### 14.16 B8 的运维开关：--sleep / --max-failures / --skip-non-trading-day / --proxy

对齐 old-fetch 的四个运维参数（语义取自 `old-fetch/scripts/lib/batch.sh`）。

- **`--sleep SEC`**：两次"真正执行"的单元之间至少间隔 SEC 秒（5/6/8 这类没真跑的
  不算，否则重跑已完成标的会被无谓拖慢）。sleep 放在 `fetch_run_unit` 末尾。
- **`--max-failures N`**：每个日期（old-fetch 的 middle 层）累计失败达 N 次后，
  跳过该日期剩余 symbol 并记 `MAX-FAILURES` 警告——上游炸了不该继续烧配额。
  只统计 rc ∉ {0,5,6,8}。
- **`--skip-non-trading-day`**：仅对显式 `--date` 生效（日历展开出来的日期本来就是
  交易日）。按任务行的 exchange 判断，命中非交易日就 `SKIP-DATE` 跳过、不计入
  unit；`dfx::batch::is_trading_day_into` 按 (date, calendar) 记忆化。
- **`--proxy URL`**：导出 `HTTP_PROXY/HTTPS_PROXY/ALL_PROXY`（含小写），交给各 SDK
  自己的 requests/urllib 客户端，避免为 10 个适配器各改一遍参数。

**踩坑（第二次）**：`set -u` 下 `PROXY` 没初始化，`--skip-non-trading-day` 也会在
导出块炸 `PROXY: unbound variable`（值 flag 未给时变量不存在）。新增值 flag 必须
在默认值行里显式置空，测试正好覆盖到。

验证：新增 4 个测试（sleep 生效+非法值 rc=2、max-failures 只跑 2 个单元、
skip-non-trading-day 周六跳过/不加 flag 照跑、proxy 导出到子进程）。

### 14.17 retry 配置（source/type 两级）+ 中断通知 + uv.lock 更新

**retry：配置在 fetch.rate_limit，执行在 python 层（不学 old-fetch 的 shell 重试）**
- old-fetch 的做法是 `run_task` 在 **shell** 里重跑整个 wrapper（rc=3 才重试，
  `retry_interval * backoff^n` 退避），配置按 type → source → 通用 → 兜底 逐字段回落。
- 我们有更好的位置：`darwin-collector` 的 `RetryPolicy(max_attempts, base_delay_ms,
  backoff, reauth_once)` 就在请求上下文里，能看异常类型、能退避、能重认证一次。
  shell 层再重跑一遍会**乘法放大**（3×3=9 次）并每次重新登录。所以：
  - 配置面沿用 old-fetch 的形态（`adapter.<source>.fetch.rate_limit` /
    type 级 `rate_limit`），新增三个键：`max_retries`、`retry_interval`(秒)、
    `retry_backoff`；`interval` 保持原义。
  - `config.rate_limit(source, type_config)` 做**逐字段**回落（type → source →
    adapter.json 通用 → 库默认）。逐字段是重点：源配置文件是整块替换，
    某个 type 只写 `interval` 时若按整块回落，会丢掉源的 `max_retries`。
  - `build_request` 映射成 `Policies(rate_limit=..., retry=RetryPolicy(...))`；
    顺手修了 `interval` 的 `int()` 截断（`0.5` 曾变成 0ms）。
  - 取舍：**不做** shell 级整单元重试（避免与进程内重试重复计数）；若将来确需
    "换一次登录再试"，应加显式 `--retry-units N`，而不是复用 max_retries。

**中断通知**
- `dfx::stats::on_signal <SIG>`：记日志 + `NOTIFY=1` 时发一条（部分）结果 + `exit 130`；
  四个 batch（fetch/clean/select/derive）都注册 `trap ... INT/TERM`。
- 与 EXIT trap 不冲突：`exit 130` 仍会触发临时文件清理。
- 3 个测试：发送/退出码、NOTIFY=0 不发送、四个脚本都已注册。

**uv.lock**
- 本机 uv 就在 `darwin-fetcher/.venv/Scripts/uv.exe`（0.13.13）。执行 `uv lock`：
  darwin-calendar 0.1.0 → 0.1.1、darwin-cleaner 0.5.0 → 0.5.1、补上 darwin-merger
  与 duckdb（pyproject 早就声明了 path source，只是 lock 落后）。

**发布（blocked）**
- `uv build` 已产出 `darwin_calendar-0.1.1-py3-none-any.whl`；`uv publish` 报
  `Missing credentials for https://upload.pypi.org/legacy/`（也没有 OIDC/受信发布环境）。
  需要 `UV_PUBLISH_TOKEN`（PyPI API token）或先在 CI 里配 trusted publishing。

### 14.18 方案 A 骨架：`--fetch-batch`（一进程服务一个日期的全部 symbol）

**背景**：`AdapterManager` 本来就按 `(source, key)` 缓存适配器实例（`get_adapter`），
所以"每单元一次 login"完全是"一单元一进程"造成的。方案 A 让一个进程服务整个
(source, type, date)，把 import 与登录摊薄，不改任何适配器。

**形态（纯增量，默认不启用）**
- `darwin-fetch --fetch-batch`：stdin 读 `id|type|date|symbol`，stdout 每单元一行
  `id|exit_code|data_rel|manifest_rel|date_key|filename|elapsed_ms|started_at|finished_at|error`；
  日志走 stderr/日志文件，stdout 只有协议。单单元路径 `run_fetch(args)` 行为不变，
  只多了一个 `manager=` 关键字参数（默认 None → 照旧自建）。
- `fetch_batch.sh --fetch-batch`：对每个日期一次调用，逐行读结果，然后用
  **`dfx::done::commit_unit`** 写记录——这个函数是从 wrapper 里原样抽出来的
  （`lib/done.sh`），wrapper 现在也调它，所以两条路径的记录**逐字节一致**，
  checkpoint 规则只有一份。
- 没启 `--fetch-batch` 时：`FETCH_BATCH=0`，代码路径与之前完全相同（有测试守着
  "不加旗标仍然是每 symbol 一个 wrapper"）。

**实测（baostock / stock_index_hist / 同一日期 / --dry-run，排除网络与落盘）**

| 单元数 | 默认（每单元一 wrapper） | `--fetch-batch` |
| --- | --- | --- |
| 3 | 29.0 s | 15.3 s |
| 5 | 48.7 s | 24.1 s |

每单元边际成本 9.7 s → 4.4 s（省 ~5.3 s）。剩下的 4.4 s 里约 6 s 是 baostock 自己配的
`rate_limit.interval`（同一天内的串行节流，两条路径都要付），所以真正的节省来自
"登录 + 解释器启动"被摊到整批。

**踩的两个坑**
1. `set -u` + `export`：worker 是**新进程**（`export -f fetch_unit_handler`），
   所以 `FETCH_BATCH` 与 `BATCH_CMD_JSON` 都必须 `export`，否则 handler 里
   `unbound variable` 会让整批静默变成 other=。
2. **不要用 TAB 当协议分隔符**：bash 的 `read` 把 TAB 当 IFS 空白，连续 TAB 会被
   折叠，空字段（fail 单元的 data_rel/manifest_rel）会让后面所有字段左移——
   记录写到了 `.../7/fail.S.json` 这种鬼路径。改成 `|`（也契合任务表的既有约定）。

**尚未做（下一步）**
- 跨 section 单元（daily/meta/snapshot）仍走每单元一 wrapper；它们一天只有 1 个单元，
  批量意义不大，若要覆盖需要把 `--fetch-batch` 的粒度从"日期"提到"类型"。
- 合批（一个 HTTP 请求带多个标的）属于 adapter 层（`collect_many`），需要逐源验证。
- 常驻 daemon（方案 B）暂不做：`--fetch-batch` 已经覆盖 loop 类的主要收益。

### 14.19 hist 的区间不再按交易日展开（修正单元粒度，2026-12-07 用户拍板）

**问题**：配置声明 `path_dir = {source}/{type}/{start_date_c}_{end_date_c}`、
`filename = {symbol}`，即"一个区间 × 一个 symbol 一个文件"；但执行器（§11.24 决策 3
的伪码）把 `--start-date/--end-date` 按交易日拆成单元。结果：
`--start 12-01 --end 12-04 --symbols 2 个` 实际执行 **8 个单元**（2 × 4），
落盘成 8 个 `D_D/` 目录，且请求数被放大 N 天倍。§11.24 决策 4（hist 的 `--limit`
映射到 inner）本来就假设 hist 没有日期维——决策 3 与决策 4 自相矛盾，代码照了决策 3。

**修正**
- 执行器按任务行的 `cat` 分支：`hist` 行**只产生一个"日期维度"**，其值就是区间
  argv（`--start-date S --end-date E`），单元标签写成 `S..E`；
  daily/single/meta/snapshot 仍按日展开（单日或日期列表）。
- `fetch_run_unit <src> <ftype> <date_label> <date_args> [unit args...]`：日期维
  以"标签 + argv"显式传入，不再从 argv 反解，所以 unit tag / plan 文件名 / 日志
  都读得出是区间还是单日。
- `dfx::batch::pending_items` 增加 `label` 参数，date 维改为 argv（`$date_spec`）。
- `--fetch-batch` 协议行扩成 `id|type|date|symbol|start|end`（hist 的 date 为空，
  区间在 start/end）；`_run_fetch_batch` 据此组装 `--date` 或区间参数。
- `--skip-non-trading-day` 对 hist 不适用（没有单日可判），显式跳过。

**实测（baostock stock_hist，2 symbol，2026-12-01..04）**
- 修正前：`total=8`，落盘 `.../20261204_20261204/600000.SH.parquet`（按日 × 8）
- 修正后：`total=2`，落盘 `.../20261201_20261204/600000.SH.parquet`（区间 × 2）
- 单 symbol 6 年区间一次请求返回 1678 行（已验证无服务端截断，日线量级）。

**数据**：开发期数据不可信，已按用户要求清空 `data/{raw,done,clean,select,cache,queue}`
（`data/logs` 保留），旧 `D_D` 目录不再存在，无需迁移。

### 14.20 常驻 worker：架构不变，只把 wrapper 里的 python 调用换成请求

**为什么不是"batch 直接调 python"**：那条路我做过一版，被否了——batch 的 A×B 循环
调 wrapper，wrapper 负责断点；让 batch 直接调 python 并自己 commit，等于在 wrapper
之外又造一个单元编排者，done 的决定权变成了两份。正确的位置是 **wrapper 与 python
之间**：wrapper 逻辑、任务、产物都不变，只是"起一个进程"变成"问一个已经热着的进程"。

**库侧（darwin-shell v0.2.0，可被 clean/select/derive 复用）**
- `darwin_shell/worker_server.py`：通用请求循环，handler 用 `module:function` 注入，
  与业务无关；spool 文件传输（`req/<id>.req` → `res/<id>.res`），不监听端口
  （沙箱/CI 常禁）；先响应再消费请求、原子写；`--max-units/--max-age/--idle-timeout`
  自回收。
- `share/worker.sh`：`dsh::worker::start/request/stop/alive/base`；超时 7、handler
  异常 8、worker 不在 9。
- 坑：Windows 上 bash 的 `$!` 与 python 的 `os.getpid()` 不是同一套 pid，混用会让
  存活检查永远为假（表现：start 成功、立刻"死"）。改为 launcher 写 `pid`、服务端写
  `pid.python` 只作诊断。

**fetcher 侧**
- `darwin_fetcher/worker.py`：`handle(payload)` 支持 `resolve` / `fetch` 两个 op，
  都走同一个 `run_fetch`，因此 worker 与一次性路径不会漂移。
- **关键修复**：`run_fetch` 以前无条件 `manager.close()`，于是每单元都 logout
  （baostock 实测 logout 1.68 s、下次还要再 login 1.46 s）。现在只有"自己创建的
  manager"才关闭；借用来的（worker 传入）保持存活。
- `fetch_wrapper.sh`：`DFX_WORKER_DIR/DFX_WORKER_NAME` 存在且 alive 时，resolve 与
  fetch 都走请求；任何失败（超时/异常/worker 死）**回落到原来的一次性路径**并告警。
- `fetch_batch.sh`：每个 source 组起停一个 worker（`WORKER=1` 默认，`--no-worker`
  关闭，`DFX_FETCH_NO_WORKER=1` 供测试），起点失败只告警并回落；INT/TERM trap 也会
  停 worker。`--fetch-batch` 那条错路径连同 python 侧实现已删除。

**实测（baostock etf_daily，4 个日期，--dry-run）**
| 模式 | 墙钟 |
| --- | --- |
| `--no-worker`（每单元一个 python） | 51.1 s |
| worker（默认） | **40.1 s** |

后台单测层面更明显：同一进程内连续三次 `fetch` 由 5.3 s → **0 ms**（第二次开始不再
登录、不再关连接）。批处理端剩余的开销主要落在 wrapper 自身（bash+dsh ~3.4 s/单元，
其中 `command_json` 0.38 s、`done::write` 0.30 s）与 spool 轮询（Git Bash 的
`sleep 0.02` 实际 ~0.16 s）——这是下一步要压缩的地方，与 worker 无关。

### 14.21 压 wrapper 自身开销：2.9 s → 1.25 s/单元

wrapper 曾经每单元固定 ~2.9 s（stub 封死 CLI 后测的），大头全是可以零成本消掉的
进程 fork。逐项（Git Bash，单次 fork 约 40–75 ms）：

| 项 | 之前 | 之后 | 做法 |
| --- | --- | --- | --- |
| `.env` 解析 | **~0.6 s** | ~0 | 每行 `printf \| awk` 去空格 → 纯参数扩展；顺带剥 CRLF 的 `\r` |
| `command_json` | 244 ms | **50–85 ms** | python heredoc → jq（NUL 连接 + `split("\u0000")`，兼容 jq 1.6/1.7） |
| `done::write` | 236 ms | **~60 ms** | python heredoc → jq（`--arg` 建对象、`fromjson?` 处理 cmd、tmp+mv 原子写） |
| `manifest_field` | 144 ms | **~40 ms** | 走 dsh::json（多一层）→ 直接 jq |
| `dfx::now_iso` ×2 | 2×45 ms | ~0 | `date -u` → `TZ=UTC0 printf '%(%FT%TZ)T'` |
| 路径相对化 | — | 0 fork | `_dfx_done_rel_into` 用 `printf -v`，并把 `/d/a` 与 `D:/a` 两种写法归一 |

**等价性**：jq 版 `done::write` 写出的记录与 python 版**逐字节一致**（除 root 路径与
时间戳），先用 python 版产出样本、再 diff 验证。`WRAPPER_RESULT`、事件、退 6 回填、
锁、dry-run 语义全部不变（TestWrapper/TestEvents/TestPrefilter/TestLock 30 项通过）。

**连带影响**：batch 端 4 个日期（baostock etf_daily, --dry-run）由 51.1 s 降到
**32.9 s**（worker）/ 47.9 s（--no-worker）；worker 与一次性路径的差距从 11 s 拉到 15 s，
因为一次性路径每单元要付两次 CLI 启动。

**剩下的**（下一轮）：`dsh::use cli` ~68 ms、`dfx::log::load_dsh` ~50 ms、
日志目录 `mkdir -p` ~50 ms、`dsh::lock` ~50 ms、bash 启动 ~300 ms；以及 spool 轮询
在 Git Bash 上的 `sleep` 粒度（~0.16 s）。

### 14.22 阶段优先级（2026-12-07 用户拍板）：正确性 → 代码质量 → 性能

1. **先确保各阶段顺利、正确完成，数据没有问题**；
2. 然后整理代码：职责清晰、边界清晰、不留技术债；
3. 最后才优化 clean / select / derive 的用时。

**明确的否决**：不再考虑"全 python"重写（fetch 阶段性能也不再优化——瓶颈是源限流，
fetch 的 KPI 是完成率/可恢复/不静默少数据，不是秒数）。

**端到端正确性基线（2026-12-07 实测，tushare 真实数据）**
链条：fetch → clean → slice_hist → select → derive，两个交易日、两个标的全部通过：

| 阶段 | 命令 | 结果 |
| --- | --- | --- |
| fetch | `fetch_batch --types stock_hist --date D --symbols A,B` | done=2/2（每个日期） |
| clean | `darwin-clean --fetch-done <rec> --clean-type stk_ohlcv` | 4 个 parquet + manifest |
| slice | `slice_hist.sh --clean_type stk_ohlcv` | ok=2 failed=0 |
| select | `darwin-select --clean-type stk_ohlcv --date D` | rows=2，无 NaN |
| derive | `darwin-select --clean-type stk_close --date D2 --stage 2` | rows=2，deps=4 |

数据校核：`close_prev` 等于前一交易日 `close`（9.75=9.75）；`change`/`change_pct`
与之一致；`is_first=False`；`close_adj` 用 `stk_adj` 的 adj_factor 链式调整。

**两条隐含依赖（错误信息会指出来，但值得写进文档）**
1. `select` 的输入是**按交易日的切片缓存**，hist 的区间 clean 目录必须先跑
   `scripts/utils/slice_hist.sh`，否则 select 直接报 "no usable time-slice cache"。
2. 派生 `stk_close` 需要 `stk_adj`（复权因子）在 t 与 t-1 的 select 结果；
   只抓 `stock_hist` 会在 derive 阶段失败（FormulaError: adj_factor），失败是显式的。

### 14.23 slice 闸门：末尾水位标记（tail watermark），v2 取代计数规则

**问题**：hist 回补在 symbol 抓完之前，clean 目录只是部分市场；此时 slice 出的
"当日全市场"看起来合法但少了标的，下游无法察觉。

**v1（已废弃）**：要求 `ok == expected 且 fail == 0`。**理想化，实际不可用**：
退市/改名 symbol 永远返回 0 行、`--limit` 会主动限制组大小、几个永久失败就会
让 slice 永久阻塞；而且它还会删旧标记，分片跑时后一片会抹掉前一片的证据。

**v2（现行）**：判断"循环有没有走到末尾"，而不是"数量凑没凑齐"。
- `fetch_batch.sh` 每组的**有效 item 列表**（含 `--limit`，因为有限的 run 只走这么远）
  取最后两项；只要其中**任一项**留下了记录（`done./empty./skip./fail.` 都算"处理过"），
  就写 `data/done/fetch/<src>/<ftype>/<date_key>/_complete.json`
  `{"marker_version":2,"scope":"tail","planned":N,"ok":n,"fail":m,"tail_item":"..."}`。
- 两条都没记录 → 只打 `TAIL-PENDING`，**不写也不删**（别的分片可能已经写过）。
- 计数只用于日志/观察，不参与判定。
- `slice_hist.sh` 默认只切有标记的目录（`--no-require-complete` 可关），跳过时 WARN
  并列出前 5 个；即使本轮无目录可切也先报这条 WARN。
- 判定在 `share/slice_gate.py`，一次进程判全部候选；只对**本轮真正跑过**的 producer
  要求标记（`stk_ohlcv` 有 `stock_daily`/`stock_hist` 两个 producer，全要求会让
  hist-only 回补永远不可切）；无 done 目录（fixture/手工 clean）不判。

**为什么"末尾水位"够用**：slice 本身有 freshness 判据——`filter_stale_dirs` 比较
缓存标记里的 `src_max_mtime_ns` 与目录当前最大 mtime，不等就重切。所以"先切了部分、
后来补上/纠正了失败"这种情形会被自动重切，不需要闸门去证明完整性。闸门只回答
"这一轮走完了吗"，最终一致性交给 freshness。

**空结果告警**：`run_fetch` 在非 dry-run 且 rows=0 时打
`SUSPICIOUS-EMPTY <src>/<type>: 0 rows for params=...`（仅日志，不改 exit/记录/重试）。

**验证**：`tests/unit/test_slice_gate.py` 6 项（无标记→拦、标记齐→放、完成数不足→拦、
未参与的 producer 不拦、无 fetch 记录→不判）；手工端到端：无标记时 slice 报
"skipped 1 directory(ies): fetch group incomplete"，补标记后 `ok: 1 failed: 0`。
TestBatch + TestSlice 25 项通过。

### 14.24 slice 闸门 v2：末尾水位（tail watermark）取代计数规则（2026-12-07 用户拍板）

§14.23 的计数规则（`ok == expected 且 fail == 0`）**已废弃**——理想化：退市/改名
symbol 永远 0 行、`--limit` 主动限制组大小、永久失败会让 slice 永久阻塞；而且它在
不满足时**删旧标记**，分片跑时后一片会抹掉前一片的证据。

现行规则：
- 取该组**有效 item 列表**（含 `--limit`，有限的 run 只走这么远）的**最后两项**；
  任一项留下记录（`done.`/`empty.`/`skip.`/`fail.` 都算"处理过"）即写
  `data/done/fetch/<src>/<ftype>/<date_key>/_complete.json`：
  `{"marker_version":2,"scope":"tail","planned":N,"ok":n,"fail":m,"tail_item":"..."}`
- 两项都无记录 → 只打 `TAIL-PENDING`，**不写也不删**（别的分片可能已写过）；幂等。
- 计数仅供观察，不参与判定。
- `slice_gate` 接受 v2（存在即完整）；v1 计数标记继续兼容（读取时不报错）。

**完整性不再由闸门证明**：slice 自己有 freshness 判据（缓存标记里的
`src_max_mtime_ns` vs 目录当前最大 mtime，不等则重切），所以"先切部分、后补数据或
纠错"会被自动重切。闸门只回答"这一轮走完了吗"，最终一致性交给 freshness。

### 14.25 闸门两处收紧：分片不标记；mtime 未变不重切（2026-12-07）

1. **tail 用全量 item 列表**（不是 `--limit` 截断后的）。`--limit` 的 run 是分片，
   循环停在 item N，**永远到不了尾部**，因此**不写标记**。反过来说：只有真正走到底
   的 run 才会开启 slice——否则第一片就会切出部分市场，而下游是按 mtime 判更新的，
   会跟着每一片反复重算，浪费巨大。
   - 实测：`--limit-inner 2` / 共 4 个 symbol → `TAIL-PENDING ... of the 4-item list`，
     0 个标记；完整跑 4 个 → `COMPLETE ... tail reached (CCC)`，1 个标记。
2. **mtime 不变就不重切**：`filter_stale_dirs` 用缓存标记里的 `src_max_mtime_ns`
   与目录当前最大 mtime **相等**判"已最新"。实测：第一次切片 ok=1 → 第二次
   `nothing to slice (1 already up to date)` → `touch` 一个输入文件后才重切 ok=1。
   这正是"补数据/纠错后自然重切，其余情况不重复切"的机制。

### 14.25 闸门两处收紧：分片不标记；mtime 未变不重切（2026-12-07）

1. **tail 用全量 item 列表**（不是 `--limit` 截断后的）。`--limit` 的 run 是分片，
   循环停在 item N，**永远到不了尾部**，因此**不写标记**。反过来说：只有真正走到底
   的 run 才会开启 slice——否则第一片就会切出部分市场，而下游是按 mtime 判更新的，
   会跟着每一片反复重算，浪费巨大。
   - 实测：`--limit-inner 2` / 共 4 个 symbol → `TAIL-PENDING ... of the 4-item list`，
     0 个标记；完整跑 4 个 → `COMPLETE ... tail reached (CCC)`，1 个标记。
2. **mtime 不变就不重切**：`filter_stale_dirs` 用缓存标记里的 `src_max_mtime_ns`
   与目录当前最大 mtime **相等**判"已最新"。实测：第一次切片 ok=1 → 第二次
   `nothing to slice (1 already up to date)` → `touch` 一个输入文件后才重切 ok=1。
   这正是"补数据/纠错后自然重切，其余情况不重复切"的机制。

### 14.26 未切片的目录不再报错：继续 select/derive（2026-12-07 用户拍板）

**决定**：slice 仍在 select 之前（Stage 0）。这里要区分两件事——"什么时候切"
（不变：走到底部两条才切）与"没切时怎么办"（改了）。

**改法**（`selector.py` `_cache_lookup`）：把"没有 `_slice.json`"从 `unusable`
（→ exit 7）拆成新的 `unsliced` 状态：
- `unsliced`（从没切过，回补还在进行中）→ **排除该目录，继续 select**，并打
  `EXCLUDED <ct> @ <date>: N (source/date_key) not sliced yet` 告警；
- `unusable`（标记在但坏了：读不出、登记的日文件没了）→ 仍然 exit 7（这是损坏，
  不是进度）。

**为什么这样是对的**：hist 是**验证用**输入，不是必需。daily 每天进来就能持续
select/derive；等 hist 补齐、切片出现后，input fingerprint 变化会让 select 自动重跑
一次——**如果结果没变，下游不会更新；如果补的是哪天缺漏的数据，结果变，链路跟着修**。
这正是自动修复的设计意图。而"没有缓存"在回补期间是常态，把它当错误会让 daily 的
正常更新被 hist 阻塞。

**边界**：`single` 类 clean 也是"一天 N 个 symbol 文件"，同样需要缓存，因此回补期间
也会被排除。若某天只有它覆盖市场，会得到 `SkipError: no clean data covers this date`
（跳过而不是报错）——这是可接受的降级，但值得知道。

**验证**：`tests/unit/test_selector_cache.py` 3 项（无缓存的区间目录被排除且当日仍
可 select；有缓存则命中；标记在但日文件丢失仍算 unusable）。

### 14.26 未切片的目录不再报错：继续 select/derive（2026-12-07 用户拍板）

**决定**：slice 仍在 select 之前（Stage 0）。这里要区分两件事——"什么时候切"
（不变：走到底部两条才切）与"没切时怎么办"（改了）。

**改法**（`selector.py` `_cache_lookup`）：把"没有 `_slice.json`"从 `unusable`
（→ exit 7）拆成新的 `unsliced` 状态：
- `unsliced`（从没切过，回补还在进行中）→ **排除该目录，继续 select**，并打
  `EXCLUDED <ct> @ <date>: N (source/date_key) not sliced yet` 告警；
- `unusable`（标记在但坏了：读不出、登记的日文件没了）→ 仍然 exit 7（这是损坏，
  不是进度）。

**为什么这样是对的**：hist 是**验证用**输入，不是必需。daily 每天进来就能持续
select/derive；等 hist 补齐、切片出现后，input fingerprint 变化会让 select 自动重跑
一次——**如果结果没变，下游不会更新；如果补的是哪天缺漏的数据，结果变，链路跟着修**。
这正是自动修复的设计意图。而"没有缓存"在回补期间是常态，把它当错误会让 daily 的
正常更新被 hist 阻塞。

**边界**：`single` 类 clean 也是"一天 N 个 symbol 文件"，同样需要缓存，因此回补期间
也会被排除。若某天只有它覆盖市场，会得到 `SkipError: no clean data covers this date`
（跳过而不是报错）——这是可接受的降级，但值得知道。

**验证**：`tests/unit/test_selector_cache.py` 3 项（无缓存的区间目录被排除且当日仍
可 select；有缓存则命中；标记在但日文件丢失仍算 unusable）。

## §15 今日共识（2026-12-07）：管线分层、hist 单元语义、闸门与"自动修复"

### 15.1 分层职责（用户定义，代码须遵守）

- `*_batch.sh`：**列工作列表**（筛选、日期），起停常驻 worker；
- `*_wrapper.sh`：**管工作记录**（做过没有、成功与否），写 done/fail、发出事件；
- `*.py`：**做实际工作**（下载、处理限流与网络抖动、清洗、选择、派生）。

任何一层的越界都算债：python 不碰 done 树，batch 不自己写记录，wrapper 不实现业务。

### 15.2 数据互为验证（这是设计目的，不是冗余）

多源、截面、历史三类数据互相校验，派生数据也参与交叉验证——任何遗漏都由其他来源兜住，
降低"数据错了/丢了还不知道"的风险。因此：**hist 是验证输入，不是必需输入**（见 15.5）。

### 15.3 单元粒度（A×B 必有一维为 1）

| 类别 | date 维 | item 维 | 单元 |
| --- | --- | --- | --- |
| daily | N 个交易日 | 1（截面） | 一天一个文件 `{date_key}.parquet` |
| hist | **1 个区间**（`S..E`，**不按日展开**） | N 个 symbol | 一 symbol 一区间一文件，`{S}_{E}/{symbol}.parquet` |
| single | 1 天 | N 个 symbol | 一 symbol 一天一文件 |

实测依据：单 symbol 6 年区间**一次请求**返回 1678 行（无服务端截断）。

### 15.4 常驻 worker：只在 wrapper 与 python 之间

- batch 的 A×B 循环不变，每个单元仍走一个 wrapper（断点逻辑不可绕过）；
- wrapper 原来"起一个 python"，现在改成"问一个热着的进程"（`darwin_shell.worker_server`，
  spool 文件传输，不需要监听端口）；失败/超时/worker 死 → 自动回落直调；
- 关键修复：`run_fetch` 曾无条件 `manager.close()`，导致每单元 logout + 重新 login
  （baostock 实测 1.68s + 1.46s）；现在只关"自己创建"的 manager。

### 15.5 优先级：正确性 → 代码质量 → 性能（不再考虑全 python）

fetch 的墙钟由**源限流**决定，继续压进程启动收益有限。fetch 的 KPI 改为：完成率、
可恢复（按 done 续跑）、**不静默少数据**。性能优化只针对 clean / select / derive。

### 15.6 slice 何时被激发，切不切由谁决定

- **激发点**：`select_batch.sh` 的 Stage 0（select 之前扫一次），不是事件驱动；
- **切不切**：`_complete.json`（末尾水位）+ freshness（`src_max_mtime_ns` vs 目录最大
  mtime）共同决定；相等即 "already up to date"，不重复切；
- **末尾水位**：取该组全量 item 列表的**最后两项**，任一项留下记录即标记；`--limit`
  分片永远到不了尾部 → 不标记（分片切会让下游按 mtime 反复重算）。

### 15.7 未切片不报错：走"自动修复"而不是"阻塞"

`selector` 把"没有 `_slice.json`"从 exit 7 拆成 `unsliced`：排除该目录、继续 select，
打 `EXCLUDED ...not sliced yet`；标记存在但损坏仍 exit 7。效果：

1. daily 每天持续 select/derive，不被 hist 进度阻塞；
2. hist 补齐 → slice 出现 → input fingerprint 变 → select 自动重跑；
3. 结果不变则下游不动；补的是缺漏那天 → 结果变 → 整链自动修复。

### 15.8 空结果要看得见

`run_fetch` 在非 dry-run 且 rows=0 时打 `SUSPICIOUS-EMPTY ...`（仅日志）。这次真源跑
中，payload 路径 bug 就是以 `empty.` 形态出现的——"这天没数据"与"配错了"都长这样。

### 15.9 本轮真源实测（tushare `stock_hist` 2024-12-04，4 只，真网络）

| 步骤 | 结果 |
| --- | --- |
| 分片 `--limit-inner 2` | `TAIL-PENDING`，**0 个标记** |
| 完整跑 4 只 | `COMPLETE ... tail reached (600006.SH)`，1 个标记（同轮 prefilter=2 复用前片） |
| clean | 4 个 parquet |
| slice 第一次 | `to slice: 1` → `ok: 1` |
| slice 第二次 | `nothing to slice (1 already up to date)` |
| select | `rows=4` |
| touch 一个 clean 文件 | 重新 `to slice: 1` → `ok: 1`（freshness 生效） |

注意第二行的 `ok=2 of 4 planned`：本轮的 ok 只数了新抓的 2 个（另 2 个被 prefilter 跳过），
**按计数规则会永远不满足**——这正是改用末尾水位的原因。

### 15.10 已知遗留

- `single` 类 clean 也是"一天 N 个 symbol"，回补期间同样被 `unsliced` 排除；若某天只有它
  覆盖市场 → `SkipError`（跳过，不报错）。是否给它加"直读 N 个文件"的降级未定。
- `quarantine` 粒度仍是 ct 级（一个 date_key 坏了，本轮该 ct 全部日期跳过）；现已在告警
  里带上具体 `source/date_key`。
- spool 轮询在 Git Bash 上受 `sleep` 粒度影响（~0.1s/次）；Linux 上应为 10ms。
- 提交历史曾因重复 message 被拆成 6 段，已重整为 4 个逻辑提交（force push）。

### 15.11 `single` = `slice` 的特例（2026-12-08 用户指出并拍板）

`single` 类 clean 是"**一天 N 个 symbol 文件**"，select 需要的是"一天一个截面文件"，
所以它在 select 前也要合并——**这跟 hist 把一个区间切成按日文件是同一个操作**，只是
domain 从"区间内多个交易日"缩成"一天"。因此：

- 不新增专门的合并代码：走同一个 `slice_hist.sh --mode single`、同一个 `_slice.json`
  缓存、同一个 freshness 判据；
- 完成信号也相同：`single` 的 loop 组同样写 `_complete.json`（末尾水位），
  **gate 现在覆盖 single**（`slice_hist.sh` 不再只对 `MODE=hist` 生效）；
- 更新逻辑相同：输入文件变新 → 重切；没变 → `already up to date`。

一句话：**daily 无缓存（单文件直读）；hist 与 single 都有缓存，差别只在 date_key 的
形状（区间 vs 单日）**。

### 15.12 关于 ct 级 quarantine 的讨论（待定）

现象：任一 date_key 的切片缓存 `unusable`（exit 7）→ `select_batch` 把整个 ct 拉黑，
本轮该 ct 的全部日期都跳过。

当初的理由（两条，都成立但都已弱化）：
1. **避免"撞同一面墙"**：`unsliced` 还被视为 exit 7 的时候，同 ct 的每个日期都会重复
   失败，一轮下来刷满日志却毫无进展；
2. **时间序列完整性**：派生 `stk_close` 依赖 t-1，缺一天会让"前一天"错位（`is_first`
   误判、涨跌幅跨洞计算）。

现在的变化：
1. `unsliced`（没切过）已经**非致命**，只剩"缓存损坏"才会 exit 7——损坏的范围通常是
   一个 `(source, date_key)` 目录，而不是整个 ct；
2. 单元级失败已经被记录并汇总，不存在"静默继续"；
3. ct 级拉黑会把"3 个日期不支持"放大成"0 个日期处理"，SUMMARY 反而失真。

倾向的替代方案：**按日期失败 + 收尾汇总 + 有界熔断**
- 每个 exit 7 的单元照常记为 other/fail，批处理继续；
- 收尾时按 ct 汇总打印"哪些 date_key 因缓存损坏被跳过"（每 ct 一条 WARN，不刷屏）；
- 保留熔断，但改成阈值：同一 ct 连续 N 次（如 5）exit 7 才停它——既挡住撞墙，又不
  因为单点损坏放弃整轮。

### 15.11 `single` = `slice` 的特例（2026-12-08 用户指出并拍板）

`single` 类 clean 是"**一天 N 个 symbol 文件**"，select 需要的是"一天一个截面文件"，
所以它在 select 前也要合并——**这跟 hist 把一个区间切成按日文件是同一个操作**，只是
domain 从"区间内多个交易日"缩成"一天"。因此：

- 不新增专门的合并代码：走同一个 `slice_hist.sh --mode single`、同一个 `_slice.json`
  缓存、同一个 freshness 判据；
- 完成信号也相同：`single` 的 loop 组同样写 `_complete.json`（末尾水位），
  **gate 现在覆盖 single**（`slice_hist.sh` 不再只对 `MODE=hist` 生效）；
- 更新逻辑相同：输入文件变新 → 重切；没变 → `already up to date`。

一句话：**daily 无缓存（单文件直读）；hist 与 single 都有缓存，差别只在 date_key 的
形状（区间 vs 单日）**。

### 15.12 关于 ct 级 quarantine 的讨论（待定）

现象：任一 date_key 的切片缓存 `unusable`（exit 7）→ `select_batch` 把整个 ct 拉黑，
本轮该 ct 的全部日期都跳过。

当初的理由（两条，都成立但都已弱化）：
1. **避免"撞同一面墙"**：`unsliced` 还被视为 exit 7 的时候，同 ct 的每个日期都会重复
   失败，一轮下来刷满日志却毫无进展；
2. **时间序列完整性**：派生 `stk_close` 依赖 t-1，缺一天会让"前一天"错位（`is_first`
   误判、涨跌幅跨洞计算）。

现在的变化：
1. `unsliced`（没切过）已经**非致命**，只剩"缓存损坏"才会 exit 7——损坏的范围通常是
   一个 `(source, date_key)` 目录，而不是整个 ct；
2. 单元级失败已经被记录并汇总，不存在"静默继续"；
3. ct 级拉黑会把"3 个日期不支持"放大成"0 个日期处理"，SUMMARY 反而失真。

倾向的替代方案：**按日期失败 + 收尾汇总 + 有界熔断**
- 每个 exit 7 的单元照常记为 other/fail，批处理继续；
- 收尾时按 ct 汇总打印"哪些 date_key 因缓存损坏被跳过"（每 ct 一条 WARN，不刷屏）；
- 保留熔断，但改成阈值：同一 ct 连续 N 次（如 5）exit 7 才停它——既挡住撞墙，又不
  因为单点损坏放弃整轮。

### 15.13 闸门判据改为"该 type 有 loop func"；缓存失败按日期处理；t-1 缺口降级（2026-12-08）

1. **闸门判据**：只看 producer **有没有 `loop`**。有 loop 才会"一天 N 个 symbol 文件"，
   才可能出现"半市场"；截面类型（无 loop）一次写完整天，没有可等待的状态，也就没有
   marker 可查。`slice_gate.producers()` 因此先过滤 `type_config(...).get("loop")`。
   ——比原来"映射到该 clean type 的 fetch 类型"更本质，也解释了为什么 daily 永远不需要 gate。

2. **缓存失败不再拉黑整个 ct**：`exit 7`（缓存损坏）按**日期**处理——
   - 单元照常记 other/fail，批处理继续下一个日期；
   - 收尾按 ct 汇总一行 `CACHE-SKIPPED <ct>: N date(s) unusable -- <前5个 date_key>`；
   - **有界熔断**：同一 ct **连续** `--max-cache-fails`（默认 5）次 exit 7 才停该 ct，
     并打 `BREAKER tripped for: <ct>`。"连续"是关键：散布的失败是局部损坏，值得继续；
     连续的失败说明整 ct 缓存坏了。任何非 7 的结论都会重置计数。

3. **派生 t-1 缺口降级为 skip（GAP）**：`prev_date` 存在但其 select 输出为空/缺失时，
   以前会以 `FormulaError`（exit 1）失败；现在抛 `DeriveSkipError`（exit 5）并写明
   `GAP -- t-1 (D) has no rows for <ct>@lag1`。理由：那不是公式错误，是**某天没被
   select 过**（fetch/clean/slice 尚未完成）；跳过让批次继续，补齐后 fingerprint 变化
   会自动重算。这是相对 old-fetch 的**有意偏离**（旧行为是公式失败），已在测试注释里写明。

### 15.13 闸门判据改为"该 type 有 loop func"；缓存失败按日期处理；t-1 缺口降级（2026-12-08）

1. **闸门判据**：只看 producer **有没有 `loop`**。有 loop 才会"一天 N 个 symbol 文件"，
   才可能出现"半市场"；截面类型（无 loop）一次写完整天，没有可等待的状态，也就没有
   marker 可查。`slice_gate.producers()` 因此先过滤 `type_config(...).get("loop")`。
   ——比原来"映射到该 clean type 的 fetch 类型"更本质，也解释了为什么 daily 永远不需要 gate。

2. **缓存失败不再拉黑整个 ct**：`exit 7`（缓存损坏）按**日期**处理——
   - 单元照常记 other/fail，批处理继续下一个日期；
   - 收尾按 ct 汇总一行 `CACHE-SKIPPED <ct>: N date(s) unusable -- <前5个 date_key>`；
   - **有界熔断**：同一 ct **连续** `--max-cache-fails`（默认 5）次 exit 7 才停该 ct，
     并打 `BREAKER tripped for: <ct>`。"连续"是关键：散布的失败是局部损坏，值得继续；
     连续的失败说明整 ct 缓存坏了。任何非 7 的结论都会重置计数。

3. **派生 t-1 缺口降级为 skip（GAP）**：`prev_date` 存在但其 select 输出为空/缺失时，
   以前会以 `FormulaError`（exit 1）失败；现在抛 `DeriveSkipError`（exit 5）并写明
   `GAP -- t-1 (D) has no rows for <ct>@lag1`。理由：那不是公式错误，是**某天没被
   select 过**（fetch/clean/slice 尚未完成）；跳过让批次继续，补齐后 fingerprint 变化
   会自动重算。这是相对 old-fetch 的**有意偏离**（旧行为是公式失败），已在测试注释里写明。

### 15.14 重试/节流/清理的边界与可观测性（2026-12-08）

**1. 两层 sleep 不是重复，但会叠加（口径写死）**
- `rate_limit.interval`（按 type，来自 config 的 type→source→common→default 链）
  由 `darwin-collector` 的 `RateLimitPolicy.before_call()` 在**每次 SDK 调用前**执行；
- `fetch_batch --sleep SEC` 在 **wrapper 返回之后**按单元 sleep（5/6/8 未真正请求的
  不算）。它是 batch 的跨单元节流旋钮，默认 0。
- 两者作用域不同、owner 不同；worker 化**没有改变任何一层**。但如果两者都设成同一个
  值，间隔会变成约 2×——**默认只用按 type 的 interval；`--sleep` 是给没配 interval
  的源做粗粒度兜底的手动旋钮**。不需要把 sleep 搬进 worker（搬进去反而会与配置里的
  interval 重复）。

**2. 重试链路（worker 与一次性路径完全相同）**
worker handler 直接调同一个 `run_fetch`，所以策略一致：
`RetryPolicy.run()` 只对 `AdapterRateLimitError` / `AdapterNetworkError` 重试，
第 n 次等 `retry_interval × backoff^(n-1)`，认证错误最多 reauth 一次；
SDK 全失败 → exit 3 + `fail.` 记录 → 下一轮 batch 的 prefilter 重新收编。
worker 额外一条：handler 自身抛异常（非 SDK 错误）→ 服务器写 `.err`，wrapper 打 WARN
并回落成一次性 CLI，相当于再多一次尝试（`run_fetch` 原子写，风险低）。

**3. `max_retries` 差一已修**：config 注释说它是"首次之外的重试次数"，但
`RetryPolicy(max_attempts=...)` 数的是**总尝试次数**。现在传 `max_retries + 1`
（默认 3 → 共 4 次尝试，即 1 首发 + 3 重试）。

**4. 重试可观测**：`CollectResult.attempts` 写进 `fetch_params` → manifest
`params.attempts`，并打 `ATTEMPTS <src>/<type>: n (max_retries=...)` 日志
（§34 起 `attempts=1` 为 DEBUG，`attempts>1` 为 INFO）。
看到 `fail.` 时能区分"一次就失败"和"退避重试 N 次都失败"。

**5. worker 退出时清理会话**：`worker_server` 新增通用 `--on-exit module:function`
钩子（服务端仍不认识业务）；batch 传 `darwin_fetcher.worker:shutdown`，它关闭共享
`AdapterManager`（baostock logout ~1.7s，每批一次而不是每单元一次）。

**6. `SUSPICIOUS-EMPTY` 进汇总**：wrapper 输出里的日志行被 batch 统计成
`suspicious_empty=N`（每个 source 一行 + 全局一条 WARN），不用翻单元日志。

**7. 记录=真相，队列=加速器（口径）**：`clean_batch` 扫 `data/done/fetch` 树找待清洗
单元（对账兜底），`clean_consumer` 消费 fetch-done 事件（低延迟触发）——两者最终都调用
**同一个 `clean_wrapper`**，是否该做由 wrapper 自己的 freshness gate 唯一判定。
队列事件丢了不影响正确性（下一轮 batch 对账补上），重复了被 exit 6 挡住。
**不要给 consumer 增加任何判定逻辑**：一旦它开始自己决定"该不该做"，就出现第二份真相。

**8. worker / 一次性路径数据一致性**：`tests/unit/test_worker_parity.py` 用 fake adapter
把同一单元各跑一遍，逐字段比 manifest（status/rows/columns/data_hash/error/params）。
它抓到一个真差异：worker 的 `_args_from` 以前只把为真的 flag 放进 args，导致
`csv/dry-run/overwrite` 在 manifest 里缺席；现在始终显式传 false，两条路径逐字段相同。

**9. `marker/gate` 的归属**：`write_complete_marker` 与 `slice_gate` 都已在 `lib/`
和 `share/slice_gate.py`，`fetch_batch.sh` 里只剩"算 date_key + 取 item 列表 + 调用"，
属于编排职责，不再内联业务。

### 15.14 重试/节流/清理的边界与可观测性（2026-12-08）

**1. 两层 sleep 不是重复，但会叠加（口径写死）**
- `rate_limit.interval`（按 type，来自 config 的 type→source→common→default 链）
  由 `darwin-collector` 的 `RateLimitPolicy.before_call()` 在**每次 SDK 调用前**执行；
- `fetch_batch --sleep SEC` 在 **wrapper 返回之后**按单元 sleep（5/6/8 未真正请求的
  不算）。它是 batch 的跨单元节流旋钮，默认 0。
- 两者作用域不同、owner 不同；worker 化**没有改变任何一层**。但如果两者都设成同一个
  值，间隔会变成约 2×——**默认只用按 type 的 interval；`--sleep` 是给没配 interval
  的源做粗粒度兜底的手动旋钮**。不需要把 sleep 搬进 worker（搬进去反而会与配置里的
  interval 重复）。

**2. 重试链路（worker 与一次性路径完全相同）**
worker handler 直接调同一个 `run_fetch`，所以策略一致：
`RetryPolicy.run()` 只对 `AdapterRateLimitError` / `AdapterNetworkError` 重试，
第 n 次等 `retry_interval × backoff^(n-1)`，认证错误最多 reauth 一次；
SDK 全失败 → exit 3 + `fail.` 记录 → 下一轮 batch 的 prefilter 重新收编。
worker 额外一条：handler 自身抛异常（非 SDK 错误）→ 服务器写 `.err`，wrapper 打 WARN
并回落成一次性 CLI，相当于再多一次尝试（`run_fetch` 原子写，风险低）。

**3. `max_retries` 差一已修**：config 注释说它是"首次之外的重试次数"，但
`RetryPolicy(max_attempts=...)` 数的是**总尝试次数**。现在传 `max_retries + 1`
（默认 3 → 共 4 次尝试，即 1 首发 + 3 重试）。

**4. 重试可观测**：`CollectResult.attempts` 写进 `fetch_params` → manifest
`params.attempts`，并打 `ATTEMPTS <src>/<type>: n (max_retries=...)` 日志
（§34 起 `attempts=1` 为 DEBUG，`attempts>1` 为 INFO）。
看到 `fail.` 时能区分"一次就失败"和"退避重试 N 次都失败"。

**5. worker 退出时清理会话**：`worker_server` 新增通用 `--on-exit module:function`
钩子（服务端仍不认识业务）；batch 传 `darwin_fetcher.worker:shutdown`，它关闭共享
`AdapterManager`（baostock logout ~1.7s，每批一次而不是每单元一次）。

**6. `SUSPICIOUS-EMPTY` 进汇总**：wrapper 输出里的日志行被 batch 统计成
`suspicious_empty=N`（每个 source 一行 + 全局一条 WARN），不用翻单元日志。

**7. 记录=真相，队列=加速器（口径）**：`clean_batch` 扫 `data/done/fetch` 树找待清洗
单元（对账兜底），`clean_consumer` 消费 fetch-done 事件（低延迟触发）——两者最终都调用
**同一个 `clean_wrapper`**，是否该做由 wrapper 自己的 freshness gate 唯一判定。
队列事件丢了不影响正确性（下一轮 batch 对账补上），重复了被 exit 6 挡住。
**不要给 consumer 增加任何判定逻辑**：一旦它开始自己决定"该不该做"，就出现第二份真相。

**8. worker / 一次性路径数据一致性**：`tests/unit/test_worker_parity.py` 用 fake adapter
把同一单元各跑一遍，逐字段比 manifest（status/rows/columns/data_hash/error/params）。
它抓到一个真差异：worker 的 `_args_from` 以前只把为真的 flag 放进 args，导致
`csv/dry-run/overwrite` 在 manifest 里缺席；现在始终显式传 false，两条路径逐字段相同。

**9. `marker/gate` 的归属**：`write_complete_marker` 与 `slice_gate` 都已在 `lib/`
和 `share/slice_gate.py`，`fetch_batch.sh` 里只剩"算 date_key + 取 item 列表 + 调用"，
属于编排职责，不再内联业务。

### 15.15 单一节流层 + worker 连续失败自回收（2026-12-08）

**节流只保留一层**：`fetch_batch --sleep SEC` 在**每个 wrapper 返回后**执行（worker 与
非 worker 路径都适用）。SDK 层 `RateLimitPolicy.before_call()` 的 interval sleep **停掉**
（`Request` 里 `interval_ms=0`），否则两套间隔叠加。
- 按 type 的 `rate_limit.interval` 不再直接生效于 SDK，而是成为 batch 的默认 sleep：
  未显式给 `--sleep` 时，batch 一次性解析所选 (source,type) 的 interval 最大值作为
  `--sleep` 默认值；显式 `--sleep 0` 关闭节流。
- 反应式 `on_rate_limit()` cooldown 保留（那是限流错误发生后的退避，与主动节流不同）。
- 测试：`test_build_request` 断言 `interval_ms == 0`；batch 用例断言 baostock
  stock_hist 默认 `SLEEP default from type interval: 6s`。

**worker 连续失败自回收**：`worker_server` 新增 `--max-consecutive-failures N`
（batch 固定传 5）。约定：handler 返回 `FAIL\t<code>` 表示单元失败——响应**照常送达**
客户端（wrapper 剥掉前缀取 exit code），服务端只累计连续计数，达到 N 就退出，
exit reason 写 `max-consecutive-failures`。这样 SDK 会话僵死时只会写 5 条 `fail.`，
而不是 500 条，下一轮 batch 会重建 worker 并重跑失败单元。
- `darwin_shell` 测试：handler 连续返回 3 次 FAIL → worker 在第三次后退出；
- fetcher 测试：`run_fetch` 返回 3 时 `worker.handle` 返回 `FAIL\t3`。

### 15.15 单一节流层 + worker 连续失败自回收（2026-12-08）

**节流只保留一层**：`fetch_batch --sleep SEC` 在**每个 wrapper 返回后**执行（worker 与
非 worker 路径都适用）。SDK 层 `RateLimitPolicy.before_call()` 的 interval sleep **停掉**
（`Request` 里 `interval_ms=0`），否则两套间隔叠加。
- 按 type 的 `rate_limit.interval` 不再直接生效于 SDK，而是成为 batch 的默认 sleep：
  未显式给 `--sleep` 时，batch 一次性解析所选 (source,type) 的 interval 最大值作为
  `--sleep` 默认值；显式 `--sleep 0` 关闭节流。
- 反应式 `on_rate_limit()` cooldown 保留（那是限流错误发生后的退避，与主动节流不同）。
- 测试：`test_build_request` 断言 `interval_ms == 0`；batch 用例断言 baostock
  stock_hist 默认 `SLEEP default from type interval: 6s`。

**worker 连续失败自回收**：`worker_server` 新增 `--max-consecutive-failures N`
（batch 固定传 5）。约定：handler 返回 `FAIL\t<code>` 表示单元失败——响应**照常送达**
客户端（wrapper 剥掉前缀取 exit code），服务端只累计连续计数，达到 N 就退出，
exit reason 写 `max-consecutive-failures`。这样 SDK 会话僵死时只会写 5 条 `fail.`，
而不是 500 条，下一轮 batch 会重建 worker 并重跑失败单元。
- `darwin_shell` 测试：handler 连续返回 3 次 FAIL → worker 在第三次后退出；
- fetcher 测试：`run_fetch` 返回 3 时 `worker.handle` 返回 `FAIL\t3`。

### 15.16 sleep 对齐 type、check_fetch 替代、参数命名统一（2026-12-08）

1. **sleep 按单元对应 type**：batch 启动时把所选 (source,type) 的 `rate_limit.interval`
   一次性解析到 `$RESULTS_DIR/type_interval.tsv`，每个单元按自己的 type 取 gap
   （可以混合 6s 源与 0.5s 源），显式 `--sleep` 仍然覆盖全部。Windows 下 Python 的
   CRLF 会在文件里留下 `\r`，已在写出侧 `reconfigure(newline="\n")` 与读取侧双重剥除。

2. **check-fetch 移植结论：不移植旧脚本，改成只读的 `scripts/utils/check_fetch.py`**。
   old-fetch 的 `check_fetch.sh` 有 1571 行，其中大部分是 jq 索引与 mtime join，另有
   `--fix_*` **直接改 done/raw**——那会绕过 wrapper，形成第二个写检查点的入口，违反
   §15.1 的分层。新工具只做对账报告（done/empty/fail/skip、done_no_raw、raw_no_done、
   empty_with_raw、suspicious_empty、attempts 直方图、`.expect` 的 symbols.expected），
   `--json` 可机读。**修复只有一条路径：重跑 fetch_batch，由 prefilter 依记录补单元。**
   结构不一致时退出 1；`fail.` 是业务结果，不算检查器失败。

3. **命令行参数统一为连字符**：`--clean-type / --no-clean-type / --skip-clean-type /
   --no-source / --date-key / --base-dir / --memory-limit / --input-dir / --out-dir /
   --src-max-mtime-ns / --derive-base-dir / --allow-intraday / --keep-out-of-range` 等。
   下划线拼写曾保留为兼容别名；同日按"CLI 一律 kebab、不兼容 old-fetch"的约定整体移除——
   下划线拼写一律按 unknown argument 拒绝，权威写法只有连字符。

### 15.17 执行流程总览（判断 → 动作，不展开实现）

```
fetch_batch         列工作列表（筛选/日期），每组起停 worker
  └─ prefilter      done 终态存在 → skip，不产生请求
      └─ wrapper    有 worker 且 alive → 请求；否则/失败 → 一次性 CLI
          └─ run_fetch  SDK 内退避重试（网络/限流）；attempts 写 manifest
              └─ 记录  exit 0/3/5/6 → done./fail./skip./processed
          └─ sleep   按本单元 type 的 interval（或 --sleep 覆盖）

clean_batch / consumer   扫 fetch done（对账）或消费事件（快路径）→ 同一个 clean_wrapper
  └─ clean done 比 fetch done 旧 → 重洗；事件丢了对账补，重复被 exit 6 挡住

select_batch Stage 0 → slice_hist
  └─ gate：loop 走到尾部（最后两项之一有记录）→ 才有 _complete.json
      └─ freshness：缓存 src_max_mtime_ns == 目录最大 mtime → 不重切
          └─ 无缓存目录 → select 排除该源，继续其他源（hist 只是验证输入）

select → derive
  └─ 输入指纹变化 → 重算；缺 t-1 → GAP skip（等补齐）
      └─ hist 补齐 → slice → 指纹变化 → select/derive 自动重跑 → 自动修复
```

三层的分工始终是：`*_batch` 决定**做什么**，`*_wrapper` 记住**做过没有**，
`*.py` 负责**怎么做**（含限流、重试、网络抖动）。

### 15.16 sleep 对齐 type、check_fetch 替代、参数命名统一（2026-12-08）

1. **sleep 按单元对应 type**：batch 启动时把所选 (source,type) 的 `rate_limit.interval`
   一次性解析到 `$RESULTS_DIR/type_interval.tsv`，每个单元按自己的 type 取 gap
   （可以混合 6s 源与 0.5s 源），显式 `--sleep` 仍然覆盖全部。Windows 下 Python 的
   CRLF 会在文件里留下 `\r`，已在写出侧 `reconfigure(newline="\n")` 与读取侧双重剥除。

2. **check-fetch 移植结论：不移植旧脚本，改成只读的 `scripts/utils/check_fetch.py`**。
   old-fetch 的 `check_fetch.sh` 有 1571 行，其中大部分是 jq 索引与 mtime join，另有
   `--fix_*` **直接改 done/raw**——那会绕过 wrapper，形成第二个写检查点的入口，违反
   §15.1 的分层。新工具只做对账报告（done/empty/fail/skip、done_no_raw、raw_no_done、
   empty_with_raw、suspicious_empty、attempts 直方图、`.expect` 的 symbols.expected），
   `--json` 可机读。**修复只有一条路径：重跑 fetch_batch，由 prefilter 依记录补单元。**
   结构不一致时退出 1；`fail.` 是业务结果，不算检查器失败。

3. **命令行参数统一为连字符**：`--clean-type / --no-clean-type / --skip-clean-type /
   --no-source / --date-key / --base-dir / --memory-limit / --input-dir / --out-dir /
   --src-max-mtime-ns / --derive-base-dir / --allow-intraday / --keep-out-of-range` 等。
   下划线拼写曾保留为兼容别名；同日按"CLI 一律 kebab、不兼容 old-fetch"的约定整体移除——
   下划线拼写一律按 unknown argument 拒绝，权威写法只有连字符。

### 15.17 执行流程总览（判断 → 动作，不展开实现）

```
fetch_batch         列工作列表（筛选/日期），每组起停 worker
  └─ prefilter      done 终态存在 → skip，不产生请求
      └─ wrapper    有 worker 且 alive → 请求；否则/失败 → 一次性 CLI
          └─ run_fetch  SDK 内退避重试（网络/限流）；attempts 写 manifest
              └─ 记录  exit 0/3/5/6 → done./fail./skip./processed
          └─ sleep   按本单元 type 的 interval（或 --sleep 覆盖）

clean_batch / consumer   扫 fetch done（对账）或消费事件（快路径）→ 同一个 clean_wrapper
  └─ clean done 比 fetch done 旧 → 重洗；事件丢了对账补，重复被 exit 6 挡住

select_batch Stage 0 → slice_hist
  └─ gate：loop 走到尾部（最后两项之一有记录）→ 才有 _complete.json
      └─ freshness：缓存 src_max_mtime_ns == 目录最大 mtime → 不重切
          └─ 无缓存目录 → select 排除该源，继续其他源（hist 只是验证输入）

select → derive
  └─ 输入指纹变化 → 重算；缺 t-1 → GAP skip（等补齐）
      └─ hist 补齐 → slice → 指纹变化 → select/derive 自动重跑 → 自动修复
```

三层的分工始终是：`*_batch` 决定**做什么**，`*_wrapper` 记住**做过没有**，
`*.py` 负责**怎么做**（含限流、重试、网络抖动）。

### 15.18 不扩散原则（2026-12-08 用户定调，全流程总原则）

**定义**：整条数据处理链采用「**不扩散原则**」——

> 上游发生变动（抓到新源、补到新数据、修正了缺漏）时，**只有直接下游会被触发重算**。
> 重算完成后，如果结果与变动前**在统计意义上没有变化**，就**不改动原有数据结果**
> （不重写 parquet、不重写 manifest、不更新 mtime）；这样再下一个阶段看不到任何变化，
> 也就不会被触发。**只有实际发生变化，才允许继续向下游扩散。**

**为什么必须有这条**：没有它的时候，一次回补会沿着整条链把每一层都重算一遍——
而多数回补对最终结果其实没有影响（比如补的数据与 daily 已有数据一致）。按 mtime
传播会让下游反复做无效计算，既浪费资源，也让"数据还在变"的信号失真。

**判定链（每个阶段都按这三步走）**：

| 步骤 | 判断 | 动作 |
| --- | --- | --- |
| 1 触发 | 上游输入的 fingerprint 变了？ | 否 → 不动；是 → 重算本阶段 |
| 2 比较 | 新结果与旧结果统计意义上相同？ | 是 → **抑制写盘**（保留旧文件与 mtime，`changed=false`） |
| 3 扩散 | 结果真的变了？ | 是 → 原子写盘 + 更新 manifest/mtime → 下一个阶段被触发 |

**与现有实现的关系**：
- `select`（stage 1）和 `derive`（stage 2）已经实现第 2 步：读到旧输出后用
  `_df_equal()` 比较，相同则打 `output unchanged (update suppressed)`、不写盘、`changed=false`；
  `input_fingerprint` 承担第 1 步。
- `slice` 用 `src_max_mtime_ns` 与目录最大 mtime 相等判断"已最新"，不重切——这本身就是
  不扩散原则在缓存层的应用。
- `fetch` / `clean` 用存在性闸门（有终态记录/文件就不重做），所以正常路径不会反复写。

**当前实现与原则的差距（诚实记录）**：`_df_equal()` 是**逐字段精确相等**（列名、行数、
值全等），不是"统计意义相等"。因此：字节/值完全一致时能正确抑制；浮点末位抖动、
等价但顺序不同的行会被判为变化、继续扩散（保守方向：宁可多算一次，也不会漏掉真变化）。
若以后要收紧到统计等价（容差、聚合分布、排序无关），**只改 `_df_equal()` 一处**，
两个 select 阶段共用它；判据必须写进契约，避免"看起来没变但被吞掉"的静默错误。

**一句话**：上游变化只触发一层重算；重算结果不变就原地不动，变化才向下传播。

### 15.18 不扩散原则（2026-12-08 用户定调，全流程总原则）

**定义**：整条数据处理链采用「**不扩散原则**」——

> 上游发生变动（抓到新源、补到新数据、修正了缺漏）时，**只有直接下游会被触发重算**。
> 重算完成后，如果结果与变动前**在统计意义上没有变化**，就**不改动原有数据结果**
> （不重写 parquet、不重写 manifest、不更新 mtime）；这样再下一个阶段看不到任何变化，
> 也就不会被触发。**只有实际发生变化，才允许继续向下游扩散。**

**为什么必须有这条**：没有它的时候，一次回补会沿着整条链把每一层都重算一遍——
而多数回补对最终结果其实没有影响（比如补的数据与 daily 已有数据一致）。按 mtime
传播会让下游反复做无效计算，既浪费资源，也让"数据还在变"的信号失真。

**判定链（每个阶段都按这三步走）**：

| 步骤 | 判断 | 动作 |
| --- | --- | --- |
| 1 触发 | 上游输入的 fingerprint 变了？ | 否 → 不动；是 → 重算本阶段 |
| 2 比较 | 新结果与旧结果统计意义上相同？ | 是 → **抑制写盘**（保留旧文件与 mtime，`changed=false`） |
| 3 扩散 | 结果真的变了？ | 是 → 原子写盘 + 更新 manifest/mtime → 下一个阶段被触发 |

**与现有实现的关系**：
- `select`（stage 1）和 `derive`（stage 2）已经实现第 2 步：读到旧输出后用
  `_df_equal()` 比较，相同则打 `output unchanged (update suppressed)`、不写盘、`changed=false`；
  `input_fingerprint` 承担第 1 步。
- `slice` 用 `src_max_mtime_ns` 与目录最大 mtime 相等判断"已最新"，不重切——这本身就是
  不扩散原则在缓存层的应用。
- `fetch` / `clean` 用存在性闸门（有终态记录/文件就不重做），所以正常路径不会反复写。

**当前实现与原则的差距（诚实记录）**：`_df_equal()` 是**逐字段精确相等**（列名、行数、
值全等），不是"统计意义相等"。因此：字节/值完全一致时能正确抑制；浮点末位抖动、
等价但顺序不同的行会被判为变化、继续扩散（保守方向：宁可多算一次，也不会漏掉真变化）。
若以后要收紧到统计等价（容差、聚合分布、排序无关），**只改 `_df_equal()` 一处**，
两个 select 阶段共用它；判据必须写进契约，避免"看起来没变但被吞掉"的静默错误。

**一句话**：上游变化只触发一层重算；重算结果不变就原地不动，变化才向下传播。

### 15.19 等价算法实现 + 三阶段性能基线（2026-12-08）

**等价算法落地**（`selector._df_equal`，完整说明见 `docs/NON_PROPAGATION.md`）：
列顺序/行数 → 键列顺序 → diff → 容差（tick 0.01 绝对、1e-4 相对，沿用 old-fetch
`utils/values.py`）四步；NA 位置必须一致；异常按"变化"处理。`--no-equivalence-check`
可从 batch / wrapper / python CLI 三层关闭比较（强制重写）。7 项单测覆盖：完全相同、
浮点抖动、超容差、列换序、行换序、NA 位置、字符串严格比较。

**check_fetch 修正**：未走完 loop 的组（`date_key` 目录无 `_complete.json`）不再计入
`symbols.expected`；报告新增 `incomplete_groups`，并打印 `.expect suppressed`。

**性能基线（Git Bash / Windows，小样本 fixture：8 个 clean done、4 个 select 单元）**：

| 阶段 | 工作列表发现 | 每单元处理 |
| --- | --- | --- |
| clean | 4483 ms / 8 任务 | 2409–2790 ms |
| select | 6794 ms / 4 任务 | 2324–2376 ms |
| derive | 1012 ms / 0 任务（fixture 无可派生单元） | 2330–2350 ms |

每单元 ~2.3–2.8 s，**几乎全是 Python 启动 + pandas/duckdb import**；等价比较本身
实测差异不显著（默认 2421 ms vs `--no-equivalence-check` 2397 ms）。工作列表发现
按阶段分别是一次 jq/duckdb 扫描，成本来自进程启动与扫描本身，不是 JSON 解析。

### 15.20 worker 失败语义单点化：`--fail-codes`（2026-12-08）

**背景**：`FAIL\t<code>` 前缀在 4 处表达（server 熔断检测、fetch handler 生成、
stage handler 生成、client 剥前缀），且语义分叉——fetch 用 `code != 0` 判失败，
stages 用 0/5/6 白名单。前者意味着连续 6（EXISTS）就会误触熔断。

**决策**：失败语义归 server 单点持有。`darwin_shell.worker_server` 新增
`--fail-codes`（支持 `1,2,3-4,7` 范围语法），解析响应第一列为退出码并判定是否
计入连续失败熔断；未提供时保留 legacy `FAIL\t` 前缀以兼容未迁移调用方。
`dfx::worker::start_stage` 默认传 `--fail-codes 1,2,3,4,7,130`（0/5/6/8 是正常
业务结果），handler 与 wrapper 不再手写/剥离前缀。

**migrate 生产错误修复（2026-12-22）**：
1. `cleaners/ftshare.json` 的 `stock_hist`/`stock_index_hist` 补 `"context":
   {"symbol":"unit"}`——旧 parquet 无 `symbol` 列，恢复旧类型时漏配导致 4502 条
   `Required column missing: symbol`（middleware 按 unit 补列未生效）。
2. `start_stage` 原对所有 stage 硬编码 `--max-consecutive-failures 5`，无状态的
   clean/select/derive worker 被连续 5 个坏 unit 杀掉，之后整批永久退化冷启动
   （生产观测 9.3 万次 fallback）。现按 `on_exit` 是否为空区分：有状态 fetch
   （SDK 登录态）默认仍 5，无状态 stage 默认不传（不熔断）；新增第 8 位置参数
   `max_consecutive_failures` 可显式覆盖。`stage_request` 失败补 WARN
   （not alive / request rc / empty / bad code），不再只有笼统 fallback。
3. `done.sh` 的 `dfx::done::clear/write` 用 `*"$filename".json` 清理同 unit 旧记录，
   美股短代码（如 `C`）会误删同后缀股票的 done（`done.AAC.json` 等），导致 2883
   个 `fetch done record not found` 与反复 backfill。改为显式枚举
   `done./empty./fail./skip.` 四前缀（与 clean_done.sh 一致）。

**附带修复**：`--fetch-batch` 遗留的 2 个集成测试删除——该功能在 bb8036e
（常驻 worker 替代方案）中已被有意移除，测试是历史遗留，非本次回归。

**验证**：darwin-shell 新增 fail-codes 熔断/白名单/legacy 三个测试，并清理
`test_worker.py` 与 `handlers.py` 中重复定义的函数；fetcher 两侧 parity 测试改断言
纯退出码；两端全量测试通过。

### 15.21 运行时目录规范：`run/logs` 与 `run/tmp`（2026-12-08）

**问题**：仓库根积累了 `0/`、`.clean_probe/`、`.pytest_tmp_*/`、`.tmp_pytest/`
等手工测试残留；日志同时出现在根 `logs/` 与 `data/logs/`，后者来自
`dfx::log::init --root "$ROOT"` 在 `ROOT=data` 时拼出的 `$ROOT/logs`。

**决策**：引入单一运行时根 `DFX_RUN_DIR`（默认 `<project>/run`，外部可覆盖），
`dfx::log::init` 与 Python `logconfig.resolve_log_file` 的默认 sink 统一为
`$DFX_RUN_DIR/logs/<component>.log`；`DFX_RUN_TMP=$DFX_RUN_DIR/tmp` 是**唯一**
允许的临时测试目录位置。清理了根目录垃圾目录，把 `logs/` 整体移入
`run/logs/`，`data/logs/fetch.log` 保留为 `run/logs/fetch-from-data.log` 后删除
`data/logs`（及空 `data/`）。`.gitignore` 新增 `run/`。

**落地**：6 个集成测试 fixture 设 `DFX_RUN_DIR=<tmp>/run`，避免测试写入仓库；
`test_logconfig` 覆盖默认路径与 DFX_RUN_DIR 覆盖两条分支；README（中英）补充
运行时目录段。历史决策段（§10.16）保留原文并前向引用本节。

**边界**：此约定约束的是**自建测试沙箱目录**。darwin-shell 内部的
`DARWIN_SH_TMPDIR=/tmp` 是 MSYS/Git Bash 兼容修复（Windows 混合路径会触发宿主
safe-delete hook），保持原样，不要改成 `run/tmp`。

## 16. 架构精修：配置驱动、职责拆分与零冷启动检查点（2026-12-10，用户批准逐项落地）

**工作方式**：用户批准 P0 → P1 → P2 路线，要求逐步修改、每步测试、文档跟上、从全局考虑；
代码清晰、不硬码、善用配置（`merge`/变量替换而非写死）、函数单一职责、边界清楚。
整体框架已成熟，本轮只修剪细节与例外。

### 16.1 P0 正确性

- **删死码**：`scripts/utils/select_deps_scan.py` 误调 `config.select_contract(st)`，
  已被 `derive_deps_scan.py` 完全取代且永不产出，删除。
- **交易所日历配置化**：`clean_parquet_scan.py` 不再硬编码 SSE 展开跨日目录；新增
  `_exchange_for_clean_type(ct)` 从 `config.clean_type_config(ct)["exchange"]` 取交易所，
  `_expand_date_key(date_key, exchange)` 按该日历展开，加载失败回退 `DEFAULT_EXCHANGE`。
  守门测试用 `stk_ohlcv_us`（NYSE，复活节星期一 `20260406` 在 SSE/HKEX 休市）锁定。
- **`first_row_policy=drop` 动态化**：`derive.py` 不再硬编码检测 `close_prev` 列；从
  `deps` 里 `lag > 0` 的依赖经 `_RE_LAG1` 匹配 `formula_map`，找出所有依赖滞后数据的字段后
  `dropna(subset=lag_fields)`。自定义派生契约（无 `close_prev`）也能正确丢弃首行。

### 16.2 P1/P2 Shell 基础层去重

- `common.sh::dfx::log::load_dsh()` 直接委托 `dfx::dsh::use log`。
- `worker.sh` 的 `dfx::worker::dsh_lib_dir` / `load_dsh` / `native_path` 分别委托
  `common.sh` 的 `dfx::dsh_dir` / `dfx::dsh::use` / `dfx::path::native`，删去自维护副本。
- `fetch_wrapper.sh::worker_root_native()` 调用 `dfx::worker::native_path`。
- `watermark.sh` 移除未使用的 `invalid` 局部变量。

### 16.3 P1/P2 检查点与 wrapper：jq 取代每单元 Python

- **新增 `scripts/lib/stage_done.sh`**：date-keyed 阶段（select/derive）共用
  `dfx::stage_done::is_fresh` / `clear` / `write` / `sum_outputs_rows`。`write` 用 `jq -n`
  原子写盘（字段/键序与旧 Python writer 一致），`sum_outputs_rows` 用 jq 求和，
  消除每单元一次的解释器冷启动。`select_done.sh` / `derive_done.sh` 瘦身为委托层，
  各自只保留目录变量与三个薄封装。
- **`clean_done.sh`**：`dfx::clean::expand` 的 awk 阶段从配置路径注入 `F_PREFIX` /
  `C_PREFIX` 做 fetch → clean 前缀替换（保留 `/done/fetch/` → `/done/clean/` 兜底）；
  `dfx::clean::write` 从 `$DFX_PYTHON` heredoc 改为 `dfx::done::jq_bin` 写盘。
- **三个 wrapper** 的 outputs 行数统计统一走 `dfx::stage_done::sum_outputs_rows`。
- **`derive_wrapper.sh`** 新增 `DARWIN_DERIVE_BIN` 优先解析（向后兼容回退
  `DARWIN_SELECT_BIN`），使 select/derive 的测试桩互不干扰。
- **测试桩对齐**：`test_record_field_failure_is_not_terminal_skip` 的故障注入从
  `DARWIN_FETCHER_PYTHON`（匹配 `json.load`，改造后不再命中）改为 `DARWIN_SH_TOOL_JQ`
  假 jq——注入真实的 `record_field` 读取路径，语义仍是「门无法验证 hash 时不得写终态」。

### 16.4 selector.py 职责拆分与全局状态消除

- **新增 `src/darwin_fetcher/equivalence.py`**：`relative_to_root(path, root)`、
  `df_equal`（原 `selector._df_equal`，容差 tick 0.01 / 相对 1e-4 不变）、
  `sort_for_output` 及常量 `TICK_SIZE` / `REL_TOL`。两阶段共用同一份实现。
- **消除 `_ROOT` 可变全局**：`root` 由 `run_select` 逐单元显式传入
  `build_manifest` / `_input_fingerprint` / 路径渲染，不再靠模块级变量跨调用传参。
- **Stage 2 编排迁出**：`selector._run_derive`（含 `_deps_fingerprint`）迁入
  `derive.py::run_derive_unit`，selector 只保留 Stage 1 合并与按契约路由；
  异常→退出码仍由 `run_select` 的 except 链统一持有。
- `tests/unit/test_equivalence.py` 仍从 `selector` 导入 `_df_equal`（别名），兼容旧调用方。

> 上述 `_df_equal` 的新家是 `equivalence.df_equal`；§15.18「只改 `_df_equal()` 一处」
> 与 `docs/NON_PROPAGATION.md` 的说法据此更新，实现位置变了，判据不变。

### 16.5 契约基线

修复 10 个历史 CRLF 文件（`docs/tufile-data-types.md`、
`config/adapters/tufile.json`、8 个 `data/done/fetch/tufile/**` done 记录），
`test_utf8_lf_source_files` 由既有失败恢复通过。

### 16.6 验证（Windows / Git Bash）

| 模块 | 结果 |
| --- | --- |
| `tests/unit/` | 333 passed |
| `tests/contract/` | 6 passed |
| `tests/integration/test_select_batch.py` | 14 passed |
| `tests/integration/test_clean_scripts.py` + `test_clean_batch.py` + 两个 consumer | 43 passed，修复用例单跑 1 passed |
| 修复前 shell 两模块基线（`test_scripts.py` + `test_clean_scripts.py`） | 142 passed |

Windows 默认 `%TEMP%` 会在清理阶段触发宿主 safe-delete 阈值；集成测试一律用
`--basetemp=run/tmp/<name>` 指定项目内临时目录（§15.21 规范）。

---

## 17. 移除随仓库附带的 jq 与开发残留（2026-12-10）

**动机**：运行环境已在 Git Bash 安装 `/usr/bin/jq`（`C:\Program Files\Git\usr\bin\jq.exe`，
1.8.2），无需再随仓库携带 Windows 二进制；`_backup/` 是开发期备份残留；
`migrate_oldfetch_inventory.sh` 的一次性迁移任务已完成。

**变更**：
- 删除 `tools/jq.exe`（及空 `tools/` 目录）。jq 现为**运行前置依赖**，从系统 PATH 解析；
  `DARWIN_SH_TOOL_JQ` 仍可作显式覆盖（测试注入假 jq 即用此路径）。
- `done.sh`：`dfx::done::jq_bin()` 精简为「显式覆盖 → `jq`（PATH）」；
  `dfx::done::load_json()` 移除自动发现 vendored 二进制的分支（darwin-shell 的
  `dsh::core::tool jq` 本就走 PATH）。
- `notify.sh`：`dfx::notify::jq_bin()` 同样移除 vendored 回退。
- 删除 `_backup/`（15 个开发备份文件，gitignored）并移除 `.gitignore` 里已失效的 `_backup/` 规则。
- 删除 `scripts/migrate_oldfetch_inventory.sh`（无脚本/文档引用，历史迁移已完成）。
- 测试：`test_record_and_manifest_field_read_via_jq` 去掉对 `tools/jq.exe` 的硬编码，
  改走系统 PATH。`README.cn.md`、`docs/batch-guide.cn.md` 同步说明 jq 为前置依赖。
- **暴露并修复的潜在 CRLF bug**：`derive_batch.sh` / `select_batch.sh` 读取扫描器
  TSV 时，Python `print()` 在 Windows 管道输出 CRLF，行尾 `\r` 落进 mtime 字段。
  vendored jq 1.7.1 的 `tonumber` 容忍尾随 `\r`，系统 jq 1.8.2 严格拒绝 → mtime
  被写成 0 → derive 幂等判断失效（`test_derive_idempotent_*` / `_reruns_when_deps_move`）。
  现两处在 `read` 边界用 `${m%$'\r'}` 剥离 CR，mtime 处理不再依赖 jq 版本。

> §15 的历史条目（如 `5037bf8`、`tools/jq.exe`）记录的是当时事实，保留原文；
> 当前状态以本节为准。**注意 §16.6 的基线表为精修中途记录**，本轮验证（2026-12-10）：
> `pytest -m "not live"` 全量 **543 passed / 0 failed**；live 冒烟单独跑 **1 passed**
> （含 live 的一次合并运行曾因外部网络卡顿中止，非代码问题）；合计 544 项全通过。

---

## 18. 移除 B1 路径计划复用（2026-12-23）

**动机**：§14.15 引入 B1 时，wrapper 每单元都要冷启动一次 `darwin-fetch --resolve-paths`
（实测 546 ms），所以 batch 把整组已解析的 TSV 写成临时 plan 文件、逐单元传
`--plan / --plan-item` 让 wrapper 用 `awk` 查行复用。此后 §14.20 引入常驻 worker 且
默认开启：`fetch_wrapper.sh` 的 resolve 改为向热 Python 进程发请求，
`dsh::worker::request` 是纯 bash 文件通信（Linux 10 ms / Git Bash ~0.15 s），
不再启动 Python。B1 省下的开销已被 worker 覆盖，自身反而多一次 `awk` 子进程、
临时 plan 文件生命周期，并让 `done.json` 的 `cmd` 留下批次结束后即失效的临时绝对路径。

**变更**：
- `scripts/fetch_wrapper.sh`：移除 `PLAN` / `PLAN_ITEM` 变量、CLI 选项与 `PLAN_ROW` 查行分支；
  resolve 统一走「常驻 worker 请求 → worker 不可用时 one-shot `--resolve-paths`」。
- `scripts/fetch_batch.sh`：移除 `UNIT_PLAN` 推导与 `--plan` / `--plan-item` 传参；
  `symbol_val` 仅用于补全 `task_id`。
- `scripts/lib/batch.sh`：移除 `dfx::batch::plan_path` 与 `pending_items` 的 plan TSV 写入；
  B5 预过滤的一次性批量 `--resolve-paths --items-stdin` 保持不变。
- 兼容：`fetch_wrapper.sh --run` 重放历史 `done.json` 时剥离遗留的
  `--plan` / `--plan-item`，避免已删除的选项触发 usage 错误。
- 测试：删除 `test_plan_row_skips_the_resolve_process`，
  `test_loop_units_reuse_the_batch_plan` 改写为
  `test_prefilter_batches_resolve_and_wrappers_resolve_each_unit`
  （断言预过滤 1 次批量解析 + 无 worker 时每单元各自解析）；
  新增 `test_run_replays_legacy_done_record_with_plan_args` 覆盖历史记录重放。

> §14.15 的 B1 条目与 `docs/perf-audit-2026-12.cn.md` 为当时测量与方案记录，保留原文；
> 当前路径解析以本节为准。

---

## 19. loop 值改为 darwin-handler 引用分发；baostock 排除 `.BJ` 生效（2026-12-24）

**动机**：`baostock` 不支持北交所（`bj.*`），配置里 `stock_hist` / `stock_adj_hist` /
`stock_hist_5m` 早已写 `"loop": "loop_symbols_from_stock_code_no_bj"`，但
`scripts/lib/batch.sh` 的 `load_symbols` 只按 loop 名里是否含 `etf` / `index`
做字符串猜测，`_no_bj` 后缀完全没生效。结果 `--symbols auto` 会把 360 只 `.BJ`
股票也展开成单元，进 baostock 后空数据/报错、白耗限流与重试，还污染 done/统计。

**变更**：
- 新增依赖 `darwin-handler>=0.1.0,<0.2`（独立库，见 `C:/coding/darwin-handler`）：
  统一 handler 契约 `fn(params, ctx) -> output`，提供 Registry、引用解析与
  dispatch / pipeline / notify 调用模式。
- 新增 `src/darwin_fetcher/loops.py`：loop handler 与普通函数 + `@handler` 声明，
  注册在 `darwin_handler.Registry`（`LOOP_REGISTRY`），不再自建注册表或解析
  loop 名后缀。内置函数：`loop_symbols_from_stock_code`（默认 auto）、
  `loop_symbols_from_stock_code_no_bj`（按 `.BJ` 后缀与 `exchange == BJ` 过滤）、
  `loop_index_code`、`loop_global_index_code`（`100.*` 静态表）、
  `loop_symbols_from_etf_code`、`loop_tufile_keys`。`resolve_symbols(loop, region)`
  通过 `dispatch` 调用，支持短名、完整 ID 与外部 `module:function` 引用；
  `params` 携带惰性 auto 展开，`ctx` 携带 region/stage/hook。
- `scripts/lib/batch.sh`：删除 `symbol_type_for_loop`；`load_symbols` 的 `auto`
  分支把 `region` 与配置的 loop 引用交给 `resolve_symbols`。显式 `--symbols FILE`
  / 逗号清单仍绕过 loop handler（与旧语义一致）。
- `src/darwin_fetcher/config.py`：`load_config()` 末尾调用 `validate_loop_names()`，
  通过 `darwin_handler.resolve` 校验短名与 ID；`module:function` 延迟至展开时解析，
  避免配置加载导入重模块。模块保持无 pandas 顶层导入（导入成本约束不变）。
- 测试：新增 `tests/unit/test_loops.py`（注册表覆盖全部配置、`no_bj` 过滤、空 loop
  走默认 auto、params/ctx 传递、未知引用提前报错、完整 ID 与外部 `module:function`、
  index/etf/global 不加载 auto）；`tests/unit/test_config.py` 新增 loop 名校验；
  `tests/integration/test_scripts.py` 新增 `load_symbols` 分发与显式清单绕过用例；
  `test_fetch_batch_fixes.py` 的符号缓存失败桩改为匹配 `resolve_symbols`。
- 文档：`docs/batch-guide*.md` 的 symbol 来源说明、`docs/project-structure*.md`
  目录结构同步；变更说明见 `docs/change-notes-2026-12-24-loop-functions.cn.md`。

**验证**：真实符号缓存（2026-12-22 快照）中 `cn/stock` 共 5930 个、其中 `.BJ` 360 个，
`loop_symbols_from_stock_code_no_bj` 输出 5570 个且 0 个 `.BJ`；指数 28 个中无 `.BJ`。

---

## 20. 美股 `.US` 去后缀 + clean 补回；修正 loop 继承错误（2026-12-24 生产容器测试）

**触发**：生产容器 `scripts/fetch_batch.sh --test /tmp/cron-test-L30 --cat hist --last-month --limit 2`
出现 12 empty / 7 fail / 1 NO-RESULT，逐项核对后除 2 条 `baostock/stock_adj_hist`
与 2 条 `tushare/stock_suspend_hist`（正常无复权/停牌事件）以及 1 条
`yfinance/gold_us_hist`（容器网络/VPN）外，其余 17 条均源于两类配置缺陷：

1. 美股 loop 未剥离 `.US`：`finzdata` / `massive` / `yfinance` 都期望裸 ticker
   （`A`、`AA`），而 darwin-symbols 主键是 `A.US`，导致 10 条 empty/fail。
2. 部分 `hist` 类型未覆盖 `defaults.hist` 的 `loop_symbols_from_stock_code`，
   把 A 股清单送进上金所/指数基本面/全市场汇总/市场情绪接口，导致 5 条 empty
   与 zzshare 500 单元误展开（`exit=2`）。

**变更**：
- `loops.py` 新增 `@handler(id="darwin_fetcher.loops::loop_strip_region_suffix")`
  通用区域去后缀 handler：`REGION_SYMBOL_SUFFIX = {"us": ".US", "hk": ".HK"}`，
  从 `ctx["region"]` 取后缀（可由 `ctx["strip_suffix"]` / `resolve_symbols(..., strip_suffix=...)` 覆盖），
  对 `params["auto"].frame()` 的 `symbol` 列做不区分大小写的后缀剥离，返回副本不污染缓存。
  `finzdata.json` / `massive.json` / `yfinance.json` 的美股类型全部改用它；
  `yfinance/gold_us_hist` 保持 `loop: ""`（`GC=F` 硬编码）。
- **港股核对结论**：OHLCVault `codes.normalize` 与 TickFlow 文档都要求 `xxxxx.HK`，
  且 `docs/ohlcvault-fetch-clean-report.cn.md` / `stk_ohlcv_hk` 的 clean `symbol`
  也是 `xxxxx.HK`；生产日志中 `ohlcvault` / `tickflow` 的港股单元均 `done`。
  因此港股**不去后缀**，通用 handler 保留 `.HK` 支持供未来源使用。
- clean 侧补回 `.US`：新增 `config.clean_symbol_suffix(source, fetch_type)`，
  读取 `cleaner.<source>.clean.types.<ft>.symbol_suffix`；`middleware_overrides`
  把该值传给 `unit_fill_symbol`，在 order=16 填/补 `symbol` 时幂等追加后缀
  （`A` → `A.US`，已有 `.US` 不变）。声明在 `cleaners/{yfinance,finzdata,massive}.json`
  的美股股票类型；`gold_us_hist` 不声明（期货 `GC=F`）。
  注意 `field_transform`（order=15）早于 `unit_fill_symbol`（order=16），
  因此 clean 补后缀不能写在 `clean.field.transform` 里。
- `loop: ""` 修正：
  - `zzshare/stock_sentiment_hist`：`loop: ""`、`item_arg: ""`（原本 `cli_args` /
    `filename` 已无 symbol 维度），消除 500 单元误展开与 `exit=2`。
  - `tushare/gold_hist`：`loop: ""`、`item_arg: ""`，去掉 `ts_code` 与 `{symbol}`，
    改按 `sge_daily(start_date, end_date)` 区间一次取全部上金所合约（实测 861 行，
    `ts_code` 为可选参数）。
  - `tushare/stock_market_hist`（附带发现）：`daily_info` 也是全市场接口，
    同样改 `loop: ""`，消除按股票重复拉取同一份市场汇总。
  - `tushare/stock_index_basic_hist`：**不能**用 `loop: ""`（实测 `index_dailybasic`
    传 `start_date`/`end_date` 会报 `trade_date,ts_code参数至少输入一个`，
    逗号分隔 `ts_code` 也返回 0 行），改为 `loop: "loop_index_code"` 使用真实指数代码。
- `SUSPICIOUS-EMPTY` 可观测性：常驻 worker 的 stderr 不进 wrapper `$out`，
  `fetch_batch.sh` 此前统计恒为 0。现由 `fetch_run_unit` 为每单元创建
  `DFX_SUSPICIOUS_EMPTY_MARKER` 路径（环境变量仅传给该 wrapper 调用），
  `run_fetch` 在 0 行时追加标记；batch 同时检查标记与 `$out` 并清理临时文件。
  常驻 worker 是独立进程、不继承 wrapper 环境变量，标记路径还随 `fetch` payload
  第 13 字段传入 worker（见 §21）。

**验证**：全配置 `loop` ↔ `{symbol}` 一致性扫描无异常；`resolve_symbols` 实测
`us` 输出 `A, AA, ...`、`hk` 默认仍为 `00001.HK`、切到去后缀 handler 为 `00001`；
`unit_fill_symbol` 后缀恢复与幂等性通过；全量离线测试通过。

---

## 21. 生产复测日志复核与失败日志去重（2026-12-24）

**复测结果**：生产容器重跑 `--test /tmp/cron-test-L30 --cat hist --last-month --limit 2`，
单元数由 557 降至 56（zzshare 500 单元误展开消除），`done=47 empty=4 skip=0 fail=5 other=0`。
- 4 条 empty 均为正常无事件：`baostock/stock_adj_hist@000001.SZ/@000002.SZ`
  （当月无复权因子变更）、`tushare/stock_suspend_hist@000001.SZ/@000002.SZ`（当月无停牌）。
- 5 条 fail 全部来自 `yfinance`（`gold_us_hist`、`stock_us_hist@A/@AA`、
  `stock_us_actions@A/@AA`），容器尚未打通 Yahoo 网络/代理；与 `.US` 后缀无关
  ——修复后 `finzdata`(4)、`massive`(2) 全部 `done`，`yfinance` 的 unit 已是裸 ticker `A`/`AA`。
- §20 的 `SUSPICIOUS-EMPTY` 标记机制在常驻 worker 模式下最初**未生效**：标记路径
  通过 wrapper 的环境变量传递，而常驻 worker 是独立 python 进程，仅接收 `|` 分隔的
  payload，不继承该环境变量，故生产日志 `suspicious_empty=0` 而 `empty=4`。
  已在本节「常驻 worker 标记透传」修复。

**失败日志去重**（原则：同一条消息只在一个地方出现）：
- `scripts/lib/done.sh::commit_unit`：失败单元不再输出 INFO 级
  `DONE <unit>: fail.`，改为唯一一处 `[WARNING] fetch-wrapper: FAIL <unit> (exit=...)`
  （同时补上 exit code，便于定位）；done./empty./skip. 仍为 INFO `DONE`。
- `scripts/fetch_batch.sh`：删除逐条 `dfx::log::error "FAIL $unit"` 与末尾
  `dfx::log::error "FAILED UNITS: ..."`，保留 `SUMMARY` 源级/总级统计计数及
  `exit 1`。`NO-RESULT` 保留（wrapper 未产出任何 DONE/FAIL 行时它是唯一信号）。
- `tests/integration/test_scripts.py` 更新断言：WARNING FAIL 出现且仅出现 1 次、
  无 `FAILED UNITS`；`docs/batch-guide*.md` 同步。

**扩展到 clean / select 链路（同一原则，唯一出口按转发行为决定）**：
- `clean_batch.sh` / `select_batch.sh` 把 wrapper 输出收进 `$RESULTS_DIR/unit.*.out`
  而不转发到 stderr，因此不能照搬 fetch 的「wrapper 报、batch 不报」，否则删掉
  batch 的 `FAIL` 后失败会完全无日志。改为：
  - `clean_wrapper.sh` / `select_wrapper.sh`：`PREFIX=fail.` 时 `CLEAN-DONE` /
    `SELECT-DONE` 降为 debug；`exit 0 without a *_RESULT line` 的诊断也降为 debug
    （原本是 ERROR，与 batch 的 `NO-RESULT` 重复）；done./empty./skip. 仍为 INFO。
  - `clean_batch.sh` / `select_batch.sh`：`fail.` 分支以唯一一条
    `[WARNING] FAIL <unit> (exit=<code>)` 报告，删除逐条 `ERROR FAIL` 与末尾
    `ERROR FAILED UNITS: ...`；`NO-RESULT` 保留（wrapper 无输出时的唯一信号）；
    `SUMMARY` / `dfx::stats::summary` 与 `exit 1` 不变。
- `tests/integration/test_clean_batch.py` 断言 `[WARNING] clean-batch: FAIL ...`
  出现且仅出现 1 次、无 `FAILED UNITS`；`docs/batch-guide*.md` 改为全链路口径。

**常驻 worker 标记透传（修复 `suspicious_empty` 在 worker 模式下恒为 0）**：
- `scripts/fetch_wrapper.sh::worker_payload`：payload 由 12 字段扩为 13 字段，
  末尾追加 `marker`（`fetch` op 时取 `DFX_SUSPICIOUS_EMPTY_MARKER` 并经
  `dfx::worker::native_path` 转成原生路径；`resolve` op 为空）。one-shot 回退路径
  仍依赖原环境变量，两条路径行为一致。
- `src/darwin_fetcher/worker.py`：`handle` 解析第 13 字段，用 `_marker_env`
  上下文管理器在 `run_fetch` 期间设置/清除 `DFX_SUSPICIOUS_EMPTY_MARKER`，
  返回后恢复原值，避免常驻进程跨单元泄漏；第 13 字段缺省时兼容旧 12 字段调用方
  并清掉可能的陈旧环境变量。
- 测试：`tests/unit/test_worker_parity.py` 覆盖空结果写标记、环境变量不残留、
  旧 12 字段兼容；`tests/integration/test_scripts.py` 覆盖 payload 第 13 字段的
  原生路径转换与 `resolve` 留空。

---

## 22. 从「过去文件的一致性」扩展到「当前 universe 覆盖率」（2026-12-25）

**背景**：生产 `run/cron/repair.log` 复核发现，`check_fetch.py` + `repair_fetch.sh`
只检查既有 done/raw 记录之间的一致性，无法发现「新上市 symbol 从未下载过」的
缺口——这类 symbol 既没有 `raw_no_done`（无 raw），也没有 `fail.`（无失败记录），
完全不进入任何 repair 清单。而旧的 `.expect` 只是历史写入的静态期望**数量**，
既不是 symbol 列表，也不与修复动作相连。

**合并设计**：把 `.expect` 的「期望 universe」概念与 `missing_symbols` 合为一项——
期望集改为**实时从配置 loop handler 展开**，差集直接生成补下载单元：

- `check_fetch.py` 删除 `.expect` 读取与 `expect_expected`/`incomplete_groups` 字段，
  新增 `universe_groups` / `universe_expected` / `universe_missing` 与
  `repair.missing_symbols`：
  - 候选组：`data/done/fetch/<src>/<type>/<date_key>/_complete.json` 存在
    （loop 已走到尾部；`--limit` 分片不标记），且该 `(src,type)` 有 symbol 维度
    （配置 `loop` 或 `item_arg` 非空），且 `date_key` 可解析为 `YYYYMMDD` 或
    `YYYYMMDD_YYYYMMDD`，并受 `--since/--until` 窗口约束。
  - 期望集：经 `darwin_handler.dispatch(loop, ...)` 调当前配置的 loop handler
    展开（与 `resolve_symbols` 同一注册表），并保留 `darwin_symbols` 的
    `list_date` / `delist_date`；按该组 `[start, end]` 过滤
    `list_date <= end` 且（`delist_date` 空或 `>= start`），避免新股在上市前区间、
    退市股在退市后区间产生假阳性。
  - 已有集：该目录下所有 `done./empty./fail./skip./processed.` 的 filename
    （`fail.` 归 `retry_fail`，不重复算 missing）。
  - 清单条目：`{source, type, date_key, symbol, date_args}`，`date_args` 为
    `--date D` 或 `--start-date S --end-date E`，与 batch 日期维度一致。
  - 文本/JSON 汇总新增该三类计数，`REPAIR` 行打印 `missing_symbols=N`；
    `universe_missing > 0` 时 checker 退出码 1。
- `repair_fetch.sh` 新增第三类修复 `missing_symbols --apply`：
  - 对每条调用 `fetch_wrapper.sh --source S --type T $date_args --symbol SYM --root R`，
    与 `retry_fail` 共享同一个常驻 worker；`rc=0/6` 记 ok，其余记
    `[WARNING] MISSING FAIL ... rc=...`；`--max-missing` 限流。
  - 顺带修复 `repair_fetch` 的失败日志重复（原 `printf '%s\n' "$result" >&2`
    会把 wrapper 的 WARNING 与 `WRAPPER_RESULT` 契约行一并转发）：详情改
    `dfx::log::debug`，`RETRY FAIL` / `MISSING FAIL` 为唯一 WARNING 出口。
  - `REPAIR` 行与 `report-only` 日志同步输出 `missing_symbols=N`，汇总行增加
    `universe_groups/universe_expected/universe_missing`。

**验证**：`tests/unit/test_check_fetch.py` 新增 3 项（实时 universe 差集 + 上市日过滤、
退市日过滤 + 单日 `--date`、未完成组与旧 `.expect` 忽略 + `fail.` 不重复计 missing）；
`tests/integration/test_scripts.py::TestRepairFetch` 新增 `missing_symbols` 补下载
与 wrapper 参数断言；真实 `darwin_symbols` 冒烟：`baostock/stock_hist@20261101_20261130`
展开 5227 个期望 symbol，与 1 条 done 记录差集得到 5226 条补下载清单。

## 23. meta 单日快照与中断进程树清理（2026-12-25）

**背景**：生产 `scripts/fetch_batch.sh --cat meta --test /tmp/cron` 日志同时暴露
两个问题：(1) meta 被当成 daily 类按交易日历从 `1990-12-19` 展开（SSE 8792 天、
NYSE 9069 天，且 finzdata 两个 meta 类型各带 13827 个美股 loop，理论约 2.5 亿单元），
而 `adapter.json` 的 `defaults.meta` 定义为「当前快照存于运行日」；(2) `^C` 后
`stop_bg` 只杀顶层 `run_group` PID，`dsh::process::parallel` 的孙进程成为孤儿，
在 EXIT trap 删除 `$RESULTS_DIR` 后继续重定向，刷出 `line 417/448/688: No such file
or directory`。

**修复**：
- `scripts/lib/batch.sh::dfx::batch::expand` 新增第 12 参数 `range_explicit`
  （`fetch_batch.sh` 传入，标记 `--start-date/--end-date/--month` 是否显式给出）：
  - `category=meta` 无显式 `--date` 时固定 `--date $(dsh::datetime::today)`，
    不查交易日历（cron 周六 03:10 也跑）；显式 `--date` 尊重用户指定；
    显式 range 返回 2 并报错，避免误拉数十年快照。
  - 日历预取循环跳过 `meta`，避免无谓的 exchange_calendars 解释器启动。
  - `fetch_batch.sh` 的 BATCH 日志把 `units` 改为 `tasks`（任务行数而非下载单元数），
    meta 默认范围显示为 `<today>`。
- `dfx::batch::descendants_of` / `stop_bg` 从 `fetch_batch.sh` 移入 `lib/batch.sh`：
  中断前先按 `/proc/<pid>/stat` 的 PPID 递归快照整棵进程树（无 `/proc` 时回退
  `ps -ef`），先 TERM、短等待后对存活者 KILL，确认退出后再让 EXIT trap 删除
  `$RESULTS_DIR`；`fetch_unit_handler` 的 consumer 重定向补 `[ -d "$RESULTS_DIR" ]`。

**验证**：`tests/integration/test_scripts.py` 新增 meta 单日/显式日期/拒绝 range
3 项，以及 `TestInterruptCleanup::test_stop_bg_kills_descendant_tree_before_temp_cleanup`
（后台子孙进程循环写临时目录，`stop_bg` 后删目录无 `No such file or directory`）。

## 24. FinzData 未知 ticker 转 skip 与 reparented 孙进程清理（2026-12-25）

- **404 unknown ticker → `skip.`**：生产 manifest 证实 `finzdata/stock_us_fundamentals`
  的 FAIL 为 `AdapterDataError: ... 404: unknown ticker: AAA`（确定性上游未覆盖该
  ticker，`RetryPolicy` 不重试该类错误）。`adapters/finzdata.py::_to_adapter_error`
  将 `status_code == 404` 且 detail 含 `unknown ticker` 映射为 `SkipError`（exit 5 →
  `skip.`），不再写 `fail.` 被 `repair_fetch.sh` 每晚重放；其它 404 仍为 `AdapterDataError`。
- **SIGINT 漏网孙进程**：`^C` 的 SIGINT 发往整个前台进程组，顶层 `run_group` 可能在
  `stop_bg` 执行前就死亡，孙进程被 reparented 到 PID 1，`jobs -pr` 与 PPID 遍历都找不到，
  于是在 EXIT trap 删除 `$RESULTS_DIR` 后继续报 `line 416/447: No such file or directory`。
  `fetch_batch.sh` 导出 `DFX_BATCH_TOKEN`，`stop_bg` 在 Linux 上额外按
  `/proc/<pid>/environ` 中的该标记扫描并终止全部残留进程；`fetch_run_unit` 在
  `mktemp`、wrapper 重定向与 agg 写入前补 `[ -d "$RESULTS_DIR" ] || return 130` 兜底。
- 测试：`tests/unit/test_adapter_finzdata.py` 覆盖 404 unknown ticker → `EXIT_SKIP`
  与其它 404 仍为数据错误；`TestInterruptCleanup` 新增 reparented 孙进程清理测试
  （仅 Linux `/proc` 环境启用）。

## 25. fail / empty 跨日累计共享 3 次总尝试预算（2026-12-25，用户拍板）

- **问题**：生产 `fetch_batch.sh --source baostock --types stock_hist_5m --last-month
  --limit 10` 多次运行都出现 `301639.SZ empty` 重抓。根因非重抓 bug：D22 规定
  `empty.` 同 UTC 日可重试、隔日终态，而每次重抓都会互斥覆盖旧记录并刷新
  `finished_at_utc` 为当天；`fail.` 更是无任何次数上限。用户决定：`fail.` 与
  `empty.` 均按**跨日累计、总尝试 3 次、到顶后永久终态**封顶，全链路统一生效；
  数据源抖动可由备用源和每月历史抓取弥补。不跟踪当日、不按 UTC 日重置计数。
- **实现**：
  - `scripts/lib/done.sh`：断点记录新增 `attempts`（同 unit 跨所有 UTC 日 `fail.`/
    `empty.` 共享的累计次数，与 manifest `params.attempts` 的 SDK 内部重试次数区分）。
    `dfx::done::write` 在互斥清理前无条件继承同 unit 旧记录的 `attempts` 并 `+1`，
    新增第 15 参数 `count_attempt`（默认 1；exit 6 幂等补录与 `repair_fetch` backfill
    传 0）。`dfx::done::attempts_from` 单次 jq 读累计次数；
    `is_processed` 与 `is_processed_fast` 同步按 `attempts >= DFX_DONE_MAX_ATTEMPTS`
    （默认 3，env 可覆盖）判终态，保留原 `fail.`/`empty.` 前缀供排查；`empty.`
    另按 D22 隔日终态，`fail.` 跨日不重置；`done.`/`skip.` 恒终态。同时修正 stamp
    回填的 jq 空字符串判断（`"" // $f` 在 jq 中为空字符串真值，导致无 manifest 的
    早期失败缺少 UTC 时间戳，D22 无法判定）。
  - `scripts/fetch_wrapper.sh --run`：注入 `--overwrite` 会清断点，故从原记录读
    `attempts` 导出 `DFX_REPLAY_ATTEMPTS`，让 `repair_fetch` 的 replay 消耗同一预算；
    用户显式 `--overwrite` 不设该变量，计数重置为 1。
  - `scripts/utils/check_fetch.py`：`retry_fail` 过滤掉累计 `attempts >= MAX_ATTEMPTS`
    （默认 3，env `DFX_DONE_MAX_ATTEMPTS`）的 `fail.` 记录，但仍计入报告统计；
    `missing_symbols` 不受影响（任何前缀均算 seen）。
- **验证**：`tests/integration/test_scripts.py` 新增共享预算/跨日累计与 `--overwrite`/
  `--run` 保留计数/wrapper 到顶 exit 6 五项；`tests/unit/test_check_fetch.py` 新增
  `retry_fail` 上限过滤测试；离线单测全绿。

## 26. 修复 empty 重试的 exists 死循环（2026-12-25，§25 生产验证时发现）

- **现象**：`72efe26` 部署后 `--limit 3` 连跑多次，301639 的 `empty.` 记录
  `attempts` 冻结（0/1）、`finished_at_utc` 恒为首次抓取的 `12:07:30Z`，
  batch 每次仍报 empty。
- **根因链**（三处共同作用）：① `writer.py` 对 0 行结果**也写 parquet**；
  ② `fetcher.py:340` 数据文件存在且无 `--overwrite` 时抛 `ExistsError`
  （exit 6，不下载）；③ `commit_unit` 的 exit 6 幂等补录传 `count_attempt=0`
  且时间戳取自旧 manifest。于是每次 batch：门禁放行（attempts<3）→ python
  exit 6 拒绝 → 补录把 `empty.` 记录**原样重写**（attempts 不变、时间戳不变）
  → 永远到不了 3。D22 的「当日重试」实际从未真正重查过上游——生产观察到的
  「重复 empty」从来不是重复下载，而是这个补录循环。
- **修复**：
  - `scripts/fetch_wrapper.sh`：门禁放行且同单元存在旧 `empty.`/`fail.` 断点
    （即处于重试）时，对 python 注入 `--overwrite`，让重试真正重抓；不清断点，
    预算得以累计。
  - `scripts/lib/done.sh` `commit_unit`：exit 6 补录落为 `empty.` 时
    `count_attempt=1`（消耗预算），落为 `done.` 时仍为 0（下轮门禁即终态）。
    兜底「断点缺失 + 数据文件存在」的场景（如 done 目录被清后首次重跑）。
- **验证**：`tests/integration/test_scripts.py` 新增
  `test_retry_forces_data_overwrite`（stub 记录 `--overwrite` 注入，
  attempts 1→2）与 `test_exit6_empty_backfill_consumes_attempt`
  （empty. 补录 +1、done. 补录不消耗）；全量离线单测通过。


## 27. global 类型周末日历 + skip-non-trading-day 默认开启（2026-12-26，用户拍板）

- **现象**：`--start-date 1990-12-19 --limit 2` 下 `ftshare/stock_index_global_single`
  在 2026-12-25（圣诞，NYSE/HKEX 休市）展开出 DJIA/HSI/SPX 三个 empty 单元，
  而 N225（东京当日开市）done。展开确实走了交易日历，但日历选错。
- **根因**：`calendar_for_type_into` 的 case 只有 hk/us 分支，region `global`
  落入默认 SSE；圣诞对 SSE 是交易日，于是被展开。`--skip-non-trading-day`
  也救不了：它只对显式 `--date` 生效（range 日期被假设"天然来自日历"），
  且该假设被 global→SSE 的错映射打破。
- **修复**（用户拍板两条）：
  - global→WEEKEND 伪日历：全球指数横跨 13 个市场，无单一交易日历，
    只按周六周日休市——展开输出区间内每个工作日（NEWEST FIRST，与
    exchange 日历的 `--limit-outer` 取最新 N 日契约一致）。四个 python
    日历块（`last_trading_day_into`/`is_trading_day_into`/`trading_days_into`/
    `days_prefetch`）各自处理 WEEKEND 分支；"今天"锚定 Asia/Shanghai。
  - `--skip-non-trading-day` 默认开启，新增 `--no-skip-non-trading-day` 反向
    开关；gate 改为经 `calendar_for_exchange_into` 解析日历（原先直接传
    矩阵原始 exchange），未知日历（如 yfinance `gold_us_hist` 的 `COMEX`）
    不误杀——只有日历明确回答非交易日才跳过。
- **验证**：新增 `test_global_types_expand_weekends_only`
  （WEEKEND 排除周末、保留圣诞周五、最新在前）与
  `test_unknown_calendar_never_skips`（COMEX 行不被 SKIP-DATE）；
  `test_skip_non_trading_day` 更新为默认跳过 + `--no-` 放行。

## 28. COMEX → NYSE 日历映射（2026-12-26，用户拍板）

- **背景**：§27 处理 `global` 日历时发现 yfinance `gold_us_hist` 的
  `exchange: "COMEX"` 是 darwin-calendar 不认识的日历名：`is_trading_day`
  抛 `UnknownExchangeError`（§27 的 gate 兜底因此必要），而
  `exchange_timezone("COMEX")` 静默回退 `UTC+08:00`——该类型的 manifest
  时区一直是错的（应为 America/New_York）。
- **调研**（CME Group 官方假日历 + oneTick COMEX 节假日表 + 国信香港
  2026-12 公告）：COMEX 金属期货的**整日休市日与 NYSE 完全一致**——CME
  Globex 2026 假日历（元旦/MLK/总统日/耶稣受难日/阵亡将士/六月节/独立日/
  劳动节/感恩节/圣诞节）官方注明"假日安排参照 NYSE 与 SIFMA"；时区同为
  America/New_York。差异仅在该所部分假日的**提前收盘时段**（日内级别），
  不影响日级"是否交易日"判定。
- **修复**：`config/adapters/yfinance.json` 的 `gold_us_hist`
  `exchange: "COMEX"` → `"NYSE"`。`exchange` 字段的契约本来就是日历名
  （batch.sh 注释：SSE/HKEX/NYSE are calendar names），三个消费点
  （batch gate、`dates.py` 时区、`request.py` 默认日期）一次修复；
  来源语义由 help 文本保留。未知日历的 gate 兜底保留（防将来新增配置
  再犯同类错）。
- **验证**：`test_unknown_calendar_never_skips` 更新为两处——
  `test_comex_maps_to_nyse_calendar`（hist 类走 smoke：周四运行正常；gate 本就
  不适用于 hist，日期是区间语义）与 `tests/unit/test_config.py` 新增
  `test_every_matrix_exchange_is_a_known_calendar`（矩阵所有 `exchange` 必须是
  darwin_calendar 已知日历的契约测试；并断言 `exchange_tz_for("yfinance",
  "gold_us_hist") == "America/New_York"`、圣诞 2026 非 NYSE 交易日）。

## 29. enabled 语义对齐 crontab 与调度简化（2026-12-26，用户拍板）

- **设计理念**：`enabled: true|false` 只回答"该 type 是否参与 `--cat` 通配抓取"，
  不是"能不能跑"。cron 每条命令只使用一种选择器，二者互斥：
  `--cat <category>`（纯通配，不带 `--types`，仅命中 enabled=true）或
  `--types <type>`（显式点名，唤醒 enabled=false，不带 `--cat`）。
  `--source` 只是额外的源过滤器，不参与 enabled 门控（原「`--source` + `--types`
  双显式」门控在 `scripts/lib/batch.sh` 放宽为「`--types` 单显式」，使各 cron 行
  无需重复写 `--source`）。单独 cron 调度的类型一律 `enabled: false`，避免被通配行
  重复抓取；`--no-types`、长 `--source` 列表、`bash` 前缀与 `--root` 一并消除。
- **配置改动**：
  - `ftshare/stock_snapshot` → `false`（15:15 独立行）；
  - `tushare/gold_daily`、`ftshare/stock_index_global_single` → `false`
    （08:45 独立行，同时也是 15:45/17:45 能简化为纯 `--cat daily,single` 的前提）；
  - `tickflow/stock_us_hist` → `true`（无 VPN 时的美股历史替代源，同步修正 help 文案）；
  - `yfinance`：source 级 `enabled: false` + 全部 6 个 type `enabled: false`
    （生产无 VPN 无法访问 Yahoo，待 VPN 就绪后再逐项激活；显式点名仍可唤醒）；
  - `baostock/stock_hist_5m` → `false`（01:00 独立行，随上一批提交）。
- **crontab 样本**（`cron/fetch.cron.example` 保留原有全部调度行，不删行）：
  - 15:45/17:45 简化为 `--cat daily,single --date "$(date +\%F)"`，
    去掉 5 个 source 与 `--no-types stock_snapshot`；
  - `--cat hist` 从 02:30 移到 **10:30**（美股 10:00 之后数据就绪），
    `--limit 50` → `--limit 300`；
  - 不需要 `--root`：`cd /opt/darwin &&` 已设定工作目录，batch 自动给内部
    wrapper 传 `--root`；
  - 04:01 yfinance 月快照行按用户要求删除（VPN 就绪后再手工加回）；
    新增 16:15 `stock_snapshot` 第二抓（15:15 首抓 +1h，与 daily 双抓对齐）。
- **验证**：`--print-tasks` 核对所有改写行的实际 `(source, type)` 集合，
  `--cat daily,single` 不再包含 snapshot/global/gold/US/HK/yfinance，
  `--cat hist` 含 tickflow/stock_us_hist 且不含 yfinance；纯 `--types` 行
  仍能唤醒对应 disabled 类型；单测全绿。
- **生产日志复查补充（2026-12-26 16:50 `--cat daily,single --date 2026-12-16 --test /tmp/cron`）**：
  - `tushare/stock_index_basic_daily` exit=1 根因是 `index_dailybasic` 的
    `kwargs: {}` 导致无参调用（该接口要求 `trade_date` 或 `ts_code`），
    补为 `{"trade_date": "{date_c}"}`；新增回归测试
    `test_tushare_index_dailybasic_renders_trade_date`。
  - `zzshare/stock_finance_pit_daily`、`stock_plate_rank_daily` 因
    `--finance-table` / `--plate-type` 无法由 batch 供给而连续 `config_skip=2`；
    按新语义翻 `enabled: false`，仅经 `fetch_wrapper.sh` 显式带参运行。
    契约测试 `test_every_enabled_type_is_batch_expandable` 收紧为**禁止
    enabled 类型含未供给的 cli_args**（移除 `MANUAL_ONLY_TYPES` 白名单豁免）；
    同步更新 `docs/batch-guide*.md` §4。

## 30. 节流归属回归 python：unit interval + page_interval（2026-12-27，用户拍板）

- **问题**：`rate_limit.interval` 在 `--cat` 行静默失效。`fetch_batch.sh` 原先把
  每个 (source,type) 的 interval 预解析到 `type_interval.tsv`，但该表由
  `SOURCES × TYPES_SPEC` 生成；`--cat` 不带 `--types` 时 `TYPES_SPEC` 为空，表为空，
  于是 `--cat meta` / `--cat hist` 实际 0 间隔。根因是 `3b3f004` 为消除与
  `--sleep` 双重 sleep 把 SDK 的 `RateLimitPolicy.interval_ms` 置 0，把节流
  统一挪到 shell；但 shell 层遗漏了 `--cat` 路径。
- **两层语义（互不叠加）**：
  - **unit 之间**：配置 `rate_limit.interval`（秒，type→source→common→fallback
    四级逐字段回落），由 `fetcher.run_fetch` 在 `manager.collect()` 前按
    `source` 计时执行；常驻 worker 用 `_UNIT_LAST_END[source]`（monotonic）基于
    上次 collect **结束**时间补足间隔，不受请求耗时影响；单次调用路径首个 unit
    也遵守间隔，使 `--no-worker` / 手工直调同样受控。`--dry-run`、
    `ExistsError`、`SkipError` 等未真正请求上游的单元不付费。
  - **unit 内分页之间**：新增配置 `rate_limit.page_interval`（秒，默认 0），
    由 `request.build_request` 映射为 `RateLimitPolicy.interval_ms`，
    供 `darwin_collector.Executor.call_once()` 在每次 SDK 调用前节流；
    默认关闭，仅给需要的源/类型配置。
  - CLI `--sleep SEC` 显式覆盖 `rate_limit.interval`（`0` 关闭），
    链路 `fetch_batch.sh --sleep` → `fetch_wrapper.sh --sleep` →
    `darwin-fetch --sleep` / worker payload 第 14 字段 → `run_fetch`。
    `fetch_params` 排除 `sleep`，不污染 manifest 审计字段。
- **兼容与防回归**：`build_request` 不再让 type 级 `rate_limit` 块覆盖已合并的
  四级回落结果；worker payload 第 14 字段可选，旧 12 字段 payload 保持兼容；
  `--run` 回放从 done record 还原完整 wrapper argv，`--sleep` 自动保留。
- **finzdata 与 crontab**：`finzdata.json` `rate_limit.interval` 0 → 2
  （单 key 免费层 1000 次/日；2 个 meta type × `--limit 300` = 600/日，
  与周六 hist 的 600/日错开，单日峰值留 400 额度给 `repair_fetch` 重放）。
  `cron/fetch.cron.example` 的 meta 行改为周一~周五 03:10，
  `--limit 300 --date "$(date -d "$(date +\%Y-\%m-01) -1 month" +\%F)" --no-skip-non-trading-day`：
  每月切换「上月 1 日」目录，月内每天推进 300 个未完成 symbol，
  5610/300 ≈ 19 个工作日抓满一轮；上月 1 日常非 NYSE 交易日，
  故必须关闭 `--skip-non-trading-day`。
- **测试**：`test_pace_unit_measures_gap_from_previous_collect_end`、
  `test_sleep_override_and_config_interval_reach_pacing`、
  `test_worker_sleep_field_reaches_pacing`、`test_build_request_maps_page_interval_and_keeps_resolved_rate_limit`；
  `test_sleep_is_forwarded_to_python_only_when_explicit` 取代旧 shell sleep 断言；
  `test_config` 的 rate_limit 四级回落与 finzdata interval 同步更新。

## 31. cron 微信通知接线 + 事件/状态/耗时（2026-12-27）

- **接线（步骤 ①）**：`cron/fetch.cron.example` 的 11 条 `fetch_batch.sh` 抓取行
  全部加 `--notify`（`WX_ROBOT_KEY` 已由 `.env` 提供，通知 best-effort，
  发送失败不改 batch 退出码）；维护脚本行不动。
- **事件语义（步骤 ②）**：`dfx::notify::send_result [event] [exit_code] [started_at]
  [result_array_name]` 从 `exit_code` 推导事件（0→done、130→interrupt、其余→error），
  由 `dfx::notify::derive_status` 结合 `RESULT` 中的 `counter.*` 推导状态
  （fail/other>0→partial，done>0→success，skip>0→skipped，全 0→empty；
  interrupt→interrupted，error→failed/partial）。向 `RESULT` 注入
  `counter.script` / `counter.status` / `counter.duration`（`<N>s`）/
  `counter.exit_code`，经 `dsh::notify::from_result` 渲染 `[OK]/[FAIL]/[STOP]` 事件标记
  与耗时行。4 个 batch 脚本启动时记录 `STARTED_AT`，结束时把最终 `FINAL_RC`
  传入通知；`dfx::stats::on_signal` 明确传 `interrupt 130`，并在早期中断尚无
  `RESULT` 时先补零计数，使中断告警不丢。
- **测试隔离修正**：`TestNotifyLib.test_no_key_skips_without_error` 原仅 `pop`
  `WX_ROBOT_KEY`，会被 `common.sh` 从 `.env` 自动补回；改为临时隔离 `DFX_PROJECT_DIR`。
  新增 `derive_status`、成功/失败端到端 payload（`[OK]`/`[FAIL]`、状态、耗时、
  退出码、脚本名）、`interrupt` 无前置 RESULT 共 5 个用例；duration 断言允许 ±1s
  跨秒容差。

## 32. yfinance VPN 开关（2026-12-27）

- `adapters/yfinance.json` 顶层增 `"vpn": true`，由 `config.setting("adapter.yfinance.vpn", False)` 读取。
- `YfinanceAdapter.ensure_ready` 在 `vpn` 为真时读环境变量 `VPN_PROXY_URL`（裸 `host:port` 补 `socks5://`，显式协议原样保留），写入 `yf.config.network.proxy`；因 curl_cffi 忽略 `HTTP_PROXY/HTTPS_PROXY`，这是 yfinance 保留 TLS 指纹伪装的唯一有效入口。缺 URL 或 SDK 无 config 时告警继续，日志不打印代理 URL。
- 生产 `VPN_PROXY_URL` 由宿主机 `.env` 经 cron `BASH_ENV` 注入，无需改动 `build_run.sh` / Dockerfile / crontab；作用范围仅限 yfinance，不影响国内源与 webhook。
- 单测新增 4 例（`tests/unit/test_adapter_yfinance.py`）：开关关闭、裸地址补协议、显式协议保留、缺 URL 告警不中断。

## 33. 通知消息可读性改进（2026-12-27）

- **命令行参数入消息**：4 个 batch 脚本在 `STARTED_AT` 旁导出 `DFX_NOTIFY_ARGS="$*"`；`dfx::notify::send_result` 将其拼到 `counter.script` 后，首行变为
  `[OK] completed fetch_batch.sh --cat daily,single --date 2026-12-25 · ...`，可直接区分 11 条 cron 行，无需手填标签。
- **去掉 `dsh::notify:` 前缀**：`dfx::notify::wecom_transport` 构造 JSON 时用 `gsub("dsh::notify: "; "")` 剥除 darwin-shell 的通用前缀，保留 `[OK]/[FAIL]/[STOP]` 与 `Status:/Duration:/Exit code:` 标签。
- **通知日志进 cron stderr**：`send_result` 不再把 `dsh::notify::from_result` 的 stdout/stderr 丢进 `/dev/null`，发送成功/失败原因直接出现在 `run/cron/fetch_*.log`，不必再翻 `run/logs/fetch-batch.log`。

## 34. 抓取日志降噪（2026-12-27）

- **保持 INFO**：`scripts/lib/done.sh` 的 `DONE <unit>: done./empty./skip.`（单元终态明细），以及 `FAIL` / `SUSPICIOUS-EMPTY` 告警与批次 `SUMMARY`。
- **`ATTEMPTS` 分级**（`src/darwin_fetcher/fetcher.py`）：`attempts == 1` 降为 DEBUG，`attempts > 1` 仍为 INFO；一次成功的常规抓取不再打这行，真实重试仍可在默认 INFO 下看到。
- **写盘明细降为 DEBUG**：`fetch <src>/<type>: rows=... empty=... -> <parquet>` 整行改为 DEBUG。行数/空/路径属于排查细节；单元终态由 wrapper `DONE` 覆盖，0 行结果仍由 `SUSPICIOUS-EMPTY` WARNING（含完整 params）与批次汇总告警兜底。
- **测试**：`test_entry_point_persists_to_the_shared_log_file` 改用 `DFX_LOG_LEVEL=DEBUG` 断言共享日志文件；新增 `test_routine_fetch_details_are_debug_and_retries_stay_info` 锁定默认 INFO 静默与 `attempts>1` INFO 可见。

## 35. 统一 unit 预过滤（2026-12-27）

- **问题**：`--cat daily,single --start-date 2026-01-01 --limit 1` 中，编排层没有本地断点短路，逐日启动 `fetch_wrapper.sh` 只为了问一句「`done.` 在不在」。baostock 一轮 669 次 wrapper 调用里 656 次是 exit 6（`etf_daily` 238 + `stock_daily` 238 + `stock_adj_daily` 180），耗时约 3 分 34 秒；`--limit 1` 省的是上游请求，省不掉门禁回扫。old-fetch 曾在启动 wrapper 前直接做 `done./skip.` 存在性判断。
- **统一模型**：无 item 行视作「1 个空 item」，hist 的 date 维是 1 个区间；任何任务行都可表示为 `units = dates × items`。编排时**每个任务行只做一次**批量路径解析与本地短路，日期循环内零预过滤 Python 冷启；`single` 两维不再拆成日期级 + symbol 级两套规则。
- **`--resolve-paths --units-stdin`**（`src/darwin_fetcher/fetcher.py`、`config/fetcher.json`）：与 `--items-stdin` 互斥的批量模式，stdin 每行 `date<TAB>item`（item 可空、date 在 hist 区间模式下可空），**一次 Python 进程**输出 `date | item | data_rel | manifest_rel | date_key | filename | datex | date` 8 列（用 `|` 而非 TAB：空 item 时连续 TAB 会被 bash `read` 当作 IFS 空白折叠，导致后续字段错位；stdin 输入仍用 `date<TAB>item`）。路径模板仍由 Python 独占（延续 §18 决策：shell 不复制 `path_dir` / `filename`）。
- **`dfx::batch::pending_units`**（`scripts/lib/batch.sh`，取代 `pending_items`）：整组 unit 一次批量解析、一次本地判定；**只查 `done.$filename.json` / `skip.$filename.json`**，命中即短路；**不查 `empty.` / `fail.`**，这两类仍交给 wrapper 以维持共享跨日 3 次预算。解析失败、回答行数不等或 date/item 错位时保守回退完整 unit 平面，绝不静默漏抓。
- **统计口径**：本地短路的 unit 不计入 `total`（wrapper 次数），统一以 `prefilter=<N>` 出现在 per-source `SUMMARY`，并有全局 `PREFILTER skipped=<N> unit(s)`；`--no-prefilter` / `--overwrite` 关闭短路。`--limit`、`--max-failures`、`write_complete_marker`（按 FULL items）与每日一次 clean drain 语义不变。
- **收益**（baostock `--limit 1`，238 交易日）：预过滤 Python 冷启从 240 次（3 daily 行 + 237 个 single 日期）降到 4 次（每任务行 1 次），656 + 3081 = 3737 个终态 unit 由本地 `stat` 短路，wrapper 仍只跑 13 次。
- **测试**：`test_resolve_paths_units_stdin_resolves_date_item_plane`、`test_prefilter_unified_over_dates_and_symbols`、`test_prefilter_skips_done_and_skip_but_keeps_empty_and_fail`、`test_no_prefilter_and_overwrite_run_every_date`、`TestPrefilter` 全部改用真实 CLI 验证 `--units-stdin` 契约；集成测试桩同步支持 `--units-stdin`。

## 36. `--overwrite` 断点清理失败导致 attempts 不重置（2026-12-28）

- **症状**：`TestWrapper::test_retry_budget_caps_wrapper_and_overwrite_resets` 在 Windows/MSYS 宿主下失败：显式 `--overwrite` 后 `empty.20261127.json` 的 `attempts` 为 4（期望 1）。预算逻辑本身无误（显式 `--overwrite` 应重置为 `count_attempt`），失败来自断点没被真正删掉。
- **根因**：`scripts/utils/dump_config.py --export` 导出 Windows 原生反斜杠路径，`dfx::done::base_path` 拼出 `C:\...\data\done\fetch/baostock/...` 混合路径；宿主 safe-delete 钩子对含反斜杠的盘符路径报 `SAFE_DELETE_INVALID_PATH: embedded drive prefix is not allowed` 并拒绝删除。而 `dfx::done::clear` 与 `dfx::done::write` 的互斥清除均用 `[ -e "$p" ] && rm -f "$p"` 且**不检查返回值**，于是旧 `empty./fail.` 记录残留，`dfx::done::write` 又从中继承 `attempts=3` 写回 4。
- **修复**：
  - `dfx::done::base_path` 统一把 `\` 规范化为 `/`（POSIX 上为 no-op），使所有下游断点路径都是单盘符正斜杠路径。
  - 新增 `dfx::done::unlink`：删除前同样规范化路径，并传播 `rm -f` 失败；`dfx::done::clear` 与 `dfx::done::write` 的互斥清除改用它，不再静默吞掉删除失败。
  - `scripts/fetch_wrapper.sh` 检查 `dfx::done::clear` 结果，失败时 `dfx::die` 并 exit 2，避免带着旧预算继续跑。
- **测试**：新增 `TestDoneLib::test_clear_normalizes_native_windows_done_dir` 锁定原生 Windows `DFX_DONE_DIR` 下的路径规范化与清理成功；既有 `test_retry_budget_caps_wrapper_and_overwrite_resets` 恢复正常。

## 37. crontab 模板启用与「+2h 补前几天」第二抓（2026-12-28）

- **模板改动**（`cron/fetch.cron.example`）：原注释掉的 14 条调度行全部启用；五组常规抓取改为「首抓 `--date` + 2 小时后补前几天」，并新增两组第二抓——global/gold 10:45、美股 `stock_us_daily` 12:00。全部 16 条抓取行带 `--notify`，维护行（日志轮转、对账修复、元数据快照、依赖升级）同步启用。
- **第二抓语义**：`--start-date "$(date -d "$(date +\%Y-\%m-01) -1 month" +\%F)" --end-date "$(date +\%F)" --limit 3`，五组第二抓统一**含当天**，可补救首抓时数据未就绪的单元；海外组（global/gold 10:45、美股 12:00）此时当天尚未开盘/收盘，写出的 `empty.` 由次日首抓按跨日 3 次预算自动重试。`--limit 3` 对 daily/single/snapshot 映射为 `limit-outer`（日期数），日期最新在前，`done.`/`skip.` 经统一 unit 预过滤短路且不计入，故只补最近 3 个仍有未完成工作的日期，`fail.`/`empty.` 继续共享跨日 3 次预算。
- **核查**：16 条非注释行均为标准 5 字段 + 命令，`%` 全部转义为 `\%`，命令行内无连续空格，嵌套 `date -d "$(date +\%Y-\%m-01) -1 month" +\%F` 在 `/bin/sh` 下合法；`--date` 与 `--start-date` 互斥未混用；`--print-tasks` 实测（`DFX_DATEX=2026-12-28`）五条第二抓展开均含 2026-12-28、最新在前。10:30 hist 与 10:45 global/gold 存在 source 重叠，wrapper 的 unit 级 `flock` 锁（exit 8 locked）防止双写，但 `rate_limit.interval` 不跨 cron 进程共享。
- **文档同步**：`cron/fetch.cron.example` 头注释与分组注释、`docs/batch-guide.cn.md` §6、`docs/batch-guide.md` §6 均更新为新的双抓时刻表与补漏语义；历史变更说明 `docs/change-notes-2026-12-26.cn.md` 保持原样。

## 38. 下一阶段执行计划与覆盖矩阵（2026-12-28）

- **范围修订**：本项目**止于 PostgreSQL 落库**，MCP 服务属于后续其他库的工作。主线顺序：M0 落库契约 + raw → clean 覆盖矩阵（今天）→ M1 select & merge（merge 依赖落库契约）→ M2 PostgreSQL 幂等落库 → M3 每日只读对账与质量保障闭环 → M4 扩张。详见 [`docs/execution-plan-2026-12-28.cn.md`](execution-plan-2026-12-28.cn.md)。
- **覆盖矩阵已落地**：`scripts/utils/raw_clean_matrix.py` + `raw_clean_matrix_evidence.json` 生成 [`docs/raw-clean-matrix.cn.md`](raw-clean-matrix.cn.md) 与 `data/reports/raw_clean_matrix.json`。原则「每行每列已下载的数据都要落到一个 clean_type，不能轻易遗漏」。配置驱动解析 `cron/fetch.cron.example` 实际调度与 `config.clean_map_for()`（含 DSL 继承）：**类型级 55/55 全覆盖**；字段级 10 个有实测 raw 列证据的类型 **105/127 列落地、21 列未落、1 列豁免**（`ohlcvault/stock_hk_hist:af` 全 None），另 45 个类型待从生产 raw parquet 抽样核实。矩阵 §5 写明主备数据源互校、截面与历史比对、交叉计算验证三类保障措施。
- **现状实测**：`selector.py` / `derive.py` / `select_batch.sh` / `derive_batch.sh` 已具备多源合并、不扩散抑制写盘与 mtime diff 增量；`select_batch.sh --check` 得 7 个待选单元、`derive_batch.sh --check` 为空；`data/done/load/` 目录已预留但 load 与 PG 驱动仍无实现。

## 39. 真实采样裁决未落列与密钥边界（2026-12-28）

- **密钥安全**：`.env` 本就 gitignore 且无跟踪历史，`common.sh` 仅 `export` 不打印，`build_run.sh` 以 `--env-file` + `/opt/darwin/.env:ro` 注入容器。Git Bash 的 `chmod 600` 在 Windows 上不改变 ACL，已改用 Windows ACL 收紧为仅当前用户 `ReadAndExecute, Write`（移除 Administrators/SYSTEM/Users/Authenticated Users 继承）。全程只读取键名列表，未输出任何 key 值。
- **真实采样**：在 `--test /tmp/dfx-matrix-sample`（项目根外，`.env` 仍由 `DFX_PROJECT_DIR` 加载、不污染生产断点）用真实 key 抓取 6 个缺口类型：`baostock/stock_daily@2026-12-25`（5225 行）、`stock_hist@2026-12-23..25`（3 行）、`stock_hist_5m@2026-12-25`（48 行）、`ftshare/etf_hist@2026-12-25`（1 行）、`ftshare/stock_snapshot`（5585 行）、`ohlcvault/stock_hk_daily@2026-12-24`（1960 行）。矩阵生成器扩展 `column_stats`（non_null/total/uniq/sample）与 `verification_samples`，文档 §0 增 L3 实测值层、§3 增「实测非空 / 样本」列。
- **裁决结果**：21 个未落列中，`baostock` 三处 `adjustflag` 全列非空但恒为常量 `3`（不复权标志），已连同 `ohlcvault/stock_hk_hist:af` 登记豁免（共 4 列）；余下 **18 列全部有真实非零变化值**，需按语义裁决补契约列或独立契约：`preclose`/`prev_close` → `close_prev`（主备同源可互校）；`avg` → 均价/交叉验算列；`name`/`board`/`listing_date`/`symbol_id`/`storage`/`ts_millis*` → 元数据契约；`change_rate_day5..120`/`ytd` → 多周期收益契约。
- **实测保障证据**：`ftshare.avg` 与 `turnover/volume` 5575/5575 行误差 ≤0.01；`baostock.preclose` 与 `close/(1+pctChg/100)` 5217/5217 行误差 ≤0.02；`ftshare.prev_close` 与 `baostock.close(12-25)` 5220/5225 匹配（中位误差 0）。
- **重要可靠性边界**：`ftshare/stock_snapshot` 是实时快照，`--date` 不约束实际行情日——标称 `--date 2026-12-25` 实测 `ts_millis=2026-12-28 15:59`，故不得用 snapshot 做历史日截面回放或跨日主备比对；生产 cron 已限定 `1-5`，只允许抓当日快照。另注：沙箱路径下仍会打印宿主 `[safe-delete][SAFE_DELETE_INVALID_PATH] embedded drive prefix is not allowed`（不影响 done 结果），后续排查 Windows 混合路径时需一并处理。

## 40. 新增 stk_preclose / stk_change_rate 契约与双算接入（2026-12-29）

- **用户拍板**：`baostock:preclose` 与 `ftshare:prev_close` 统一洗入新契约 `stk_preclose` 的 `close_prev`（即 `close(t-1)`，与 `close_adj` 复权口径语义不同），作为后续阶段比对基础；`ftshare` 的 6 列多周期涨跌幅洗入 `stk_change_rate`（命名由 `stk_ma` 修订）；其余 9 列暂缓裁决；`close_prev` 映射获准。
- **配置改动**：新增 `clean.d/stk_preclose.json`（`output=[symbol, trade_date, close_prev]`，复用 `stk_base` 的 `price` 类型定义）与 `clean.d/stk_change_rate.json`（6 列 `float`，小数比例）；`cleaners/baostock.json` 的 `stock_daily.outputs` 增 `stk_preclose`（`stock_hist` 经 DSL `merge` 继承）；`cleaners/ftshare.json` 的全局 `field.mapping` 增 `prev_close -> close_prev`，`stock_snapshot.outputs` 增 `stk_preclose`、`stk_change_rate`；`derive.d/stk_close.json` 增 `stk_preclose@lag0` 依赖与 `close_prev.expect_zero = "close_prev - stk_preclose.close_prev"`（容差 0.01，非致命告警）。
- **真实清洗实证**（复制采样沙箱至 `/tmp/dfx-contract-verify` 后执行）：`stk_preclose` 产出 baostock 5225 行、ftshare 5585 行，`000001.SZ` 两源 `close_prev` 同为 12.06；`stk_change_rate` 产出 5585 行，6 列全非空（如 `change_rate_day5=0.0263381`）。`stk_change_rate` 暂不加强 `expect_zero`，待复权与 YTD 基准口径核实后补。
- **矩阵同步**：`raw_clean_matrix_evidence.json` 增 `known_deferred`（9 列）与两条落地实证；生成器区分 `dropped`/`deferred`/`exempt`，§0 与 §3 同步为 **114/127 落地、0 待处置、9 暂缓、4 豁免**。契约变更同步至 `docs/execution-plan-2026-12-28.cn.md` §1/§2，M0 决策门第 4 条标记已定稿。
- **测试**：更新 `tests/unit/test_cleaner.py`  outputs 断言；新增 `test_config.py::test_preclose_and_change_rate_contracts` 与 `test_derive.py::TestClosePrevDoubleCheck`（一致 100% / 单值偏离触发 `expect_zero inconsistent` 告警）；定向 93 passed。

## 41. 生产日志驱动的调度降噪与事件型空结果分级（2026-12-29）

- **日志分类依据**：`Y:/temp/check/*.log` 与 `old/2026-12-28/fetch-batch.log`（12-28~12-29）。12-28 15:45 A 股首抓 30 个 `empty.` 中 28 个在 17:45 补回 `done.`（93%）；12-29 `ohlcvault/stock_us_daily@12-28` 10:00 `empty.` → 12:00 `done.`；12-29 10:45 global/gold 与 12:00 美股第二抓含当天产生必然空结果（16 个 `@12-29` 全球指数 + `gold_daily@12-29`、1 个 `massive/stock_us_daily@12-29 exit=1` + 1 个 `ohlcvault` 空）。wrapper `FAIL` 714 行中 698 行（97.8%）为 FinzData 免费额度与 tickflow key 冷却，与抓取时机无关。
- **调度时刻表更新**（`cron/fetch.cron.example`，同步 `docs/batch-guide.cn.md` §6 与 `docs/batch-guide.md` §6）：A/HK 首抓统一延后 1 小时——快照 15:15→16:15、A 股 daily/single 15:45→16:45、港股 daily 16:45→17:45，对应第二抓 17:15/17:45/18:45 不变；海外组 global/gold 10:45 与美股 12:00 第二抓 `--end-date` 由 `"$(date +\%F)"` 改为 `"$(date -d yesterday +\%F)"`，A/HK 第二抓仍含当天。头注释「+2h」改「+1h」，双抓覆盖与逐行注释同步。
- **FinzData key 轮换实测**：此前 `.env` 中 `FINZDATA_API_KEY` 仅 1 个 key，`BaseAdapter._run_with_keys` 在单 key 时不做轮换（`pool.size == 1` 直接抛错）；用户新增 1 个后本机逗号分隔计数为 2（未输出任何 key 值），`KeyPool.size=2`、`max_rotations=3`、`rotate_on_rate_limit=True`、`cooldown_seconds=30`。真实调用 `profile(AAPL)` 两次均成功（`hits={0:2}`）；将 key0 标记冷却后调用 `profile(MSFT)` 成功且 `hits={1:1}, cursor=1`，确认轮换生效。维持「上月 1 日」归档日与断点逐日推进（meta 两类型 × 约 5610 symbol ≈ 11,220 calls/轮，远超免费单日 1000 calls，集中到单日不可行）；用户后续继续补充 key 以分摊配额。
- **`SUSPICIOUS-EMPTY` 双层分级**：`config/fetcher.json` 新增 `suspicious_empty_exempt`（15 个事件型/历史区间类型：停牌/复权/估值/档案/财报/hist 等），`config.suspicious_empty_exempt()` 读取；`fetcher.run_fetch` 命中时打 INFO 且**不写** `DFX_SUSPICIOUS_EMPTY_MARKER`，其余当日核心行情仍打 WARNING 并写 marker；`scripts/fetch_batch.sh` 的 grep 收紧为 `\[WARNING\].*SUSPICIOUS-EMPTY`，常驻 worker 与一次性进程两条路径一致。近两天日志中约 1300 条历史区间/事件型空结果不再混入当日未就绪告警。
- **`stk_lhb` 补 `trade_date`**：借鉴 `ftshare/stock_snapshot`、`fuyao/stock_hot_daily`，在 `config/cleaners/zzshare.json` 的 `stock_lhb_daily` 增 `"context": {"trade_date": "unit"}`，由 `unit_fill_trade_date` 中间件从 fetch done 的 unit 补日期，解决 `FAIL clean: stk_lhb: Required column missing: trade_date`；无需改代码。OHLCVault symbol 清单（`'00330.HK'` 缺 meta）暂缓。
- **测试**：新增 `test_config.py::test_suspicious_empty_exempt_and_lhb_trade_date_context` 与 `test_fetch_pipeline.py::test_exempt_event_type_empty_logs_info_without_marker`（豁免 INFO 且不写 marker，非豁免仍 WARNING 且写 marker）；定向验证通过。

## 42. 术语统一、本地真实样本 select/derive 实跑与缓存逻辑核验（2026-12-29）

- **术语定稿**：多源合并层统一称 **select**，派生/交叉验证层统一称 **derive**，以后不再使用「stage-1 / stage-2」。已同步 `README.cn.md`、`docs/project-structure.cn.md`、`docs/NON_PROPAGATION.md`、`docs/execution-plan-2026-12-28.cn.md`、`selector.json`、`scripts/select_batch.sh`（含原 Stage 0 改称「slice cache」）及 `selector.py` / `derive.py` / `config.py` / `share/select.py` / `derive_done.sh` / `select_done_scan.py` / `derive_task_scan.py` 的注释与 CLI help。`HANDOFF` 历史条目的旧称谓保留作历史记录；`--stage 1/2` 内部 CLI 参数保留兼容（1=select、2=derive）。
- **本地数据清空与真实采样**：清空 `data/raw`、`data/clean`、`data/done`、`data/cache`、`data/select`、`data/reports` 后，以 `2026-12-28` 为统一截面（`meta` 用归档日 `2026-11-01`，补 `2026-12-25` 作 derive 的 t-1 依赖），对 `cron/fetch.cron.example` 展开的 55 个调度 `(source, type)` 逐源限量抓取并自动 clean。实测落地 **41 个 raw parquet / 34 个 `(source, type)` 对 / 8 个源**，**52 个 clean parquet / 28 个 clean_type**，**34 个 select parquet / 28 个 clean_type（2 个交易日）**。未采满的 21 个调度对集中在慢速/受限 hist 与 meta（baostock hist 网络接收错误、finzdata 免费额度 429、tickflow 冷却、tushare hist 空结果、单次抓取超时），不影响本次多源仲裁与交叉验证结论。
- **多源仲裁实证**（`stk_ohlcv@20261228`）：`baostock` 5225 行、`ftshare` 5585 行、`tushare` 5575 行三源同时进入 select，输出 5585 行、`source_rows` 与 `conflicts` 审计块完整，策略 `take_priority_and_flag`，`_confidence` 分布 low=5577 / medium=8 / high=0，记录 53143 个跨源冲突单元格。另 `stk_ohlcv_us@20261228`（massive + ohlcvault）、`stk_preclose`/`stk_valuation`/`stk_turnover`/`stk_st`（baostock + ftshare）等均完成多源合并。
- **交叉验证实证**（derive `stk_close@20261228`，5585 行）：`close_prev`（自算 `stk_ohlcv(t-1).close` vs 源方 `stk_preclose.close_prev`，tol 0.01）5259/5585 行一致（94.16%），326 行不一致 `abs_max=4.03`；`close_adj` 双算仅 5 行非空且 5/5 超 tol 0.0001（样本 `stk_adj@20261228` 只有 9 行，覆盖不足，属样本限制而非公式失败）。`stk_close@20261225` 因缺 12-24 的 t-1 依赖仍为 fail.，验证 derive DAG 依赖门槛正常。
- **不扩散原则核验**：`selector.run_select` 与 `derive.run_derive_unit` 均先在内存计算结果，经 `equivalence.df_equal`（列/键顺序 → 两级容差 `abs=0.01 / rel=1e-4` → NA 位置一致）与旧 parquet 比对；一致则 `changed=False` 且不写 parquet / manifest。对 `stk_ohlcv@20261228` 强制重跑 `select_wrapper.sh --overwrite` 后日志 `output unchanged (update suppressed)`，断点 `changed: false`，parquet 与 manifest mtime 均未变。
- **hist 拆日缓存逻辑仍有效，且修复一处 Windows 路径缺陷**：`slice_hist.sh` + `slice_parquet.py` 仍由 `select_batch.sh` 在 select 之前调用；`selector._enumerate_inputs` 只读 `data/cache`，单文件目录直读、多文件目录必须命中缓存（`unsliced` 排除、`unusable` exit 7）。缺陷：`dfx::config::load_paths` 在 Windows 上导出反斜杠路径，而 `find` 输出正斜杠，导致 `list_slice_dirs` 的 `index(dir, base "/")` 全不匹配；已在 `slice_hist.sh` 解析后统一把 `CLEAN_BASE_DIR` / `CACHE_BASE_DIR` 的 `\` 归一为 `/`。修复后以 `ohlcvault/stock_hk_hist` 2 标的真实样本验证：`_slice.json` 记录 `src_files=2, rows_by_date={"20261228": 2}`，`select_batch.sh` 的 `stk_ohlcv_hk@20261228` manifest `inputs` 含 `cat=cache` 且 `cache.hit=1`，与同日 `daily` 2179 行合并。另将 `select_batch.sh` 调用 `slice_hist.sh` 时补 `--mode all`，使 `single` 多文件目录也被切片（原本默认 `--mode hist` 会漏掉 single）。
- **3 个剩余落库决策门的通俗口径**（暂不进入 DB 实施）：① PG 部署位置与连接串注入（把数据库地址/账号密码放在 `.env` 的 `DB_DSN` / `DB_DSN_RO`，程序启动时读取，不写死在代码里）；② 表结构按 `clean_type` 一张宽表（每类一张表、列由 `clean.d/*.json` 生成，推荐）vs 所有类型塞进一张大宽表/统一键值表；③ 首版接入白名单（先只落 5 类核心行情：`stk_ohlcv`、`etf_ohlcv`、`etf_turnover`、`stk_adj`、`stk_index_ohlcv`，跑通按日增量后再扩到 28 类）。

## 43. fuyao 业务空归一化为 empty 与 baostock 复权因子预期空核查（2026-12-31）

- **3.1 `fuyao/stock_adj_event_hist`**：12-29 / 12-30 的 10:30 批次 1200 个 unit 中固定 6 个（`001239.SZ`、`001246.SZ`、`001248.SZ`、`001330.SZ`、`001365.SZ`、`001381.SZ`）每天各 `FAIL (exit=1)`，根因是上游 `adjustment_factors` 返回 `No adjustment events ... [code=3002]`，属合法业务空（该标的无除权除息事件），却经 `AdapterDataError` 进入 `fail.` 并消耗跨日 3 次预算。修复：`adapters/fuyao.py` 新增 `_is_business_empty()`，仅对 `method=adjustment_factors` + `code=3002` + message 含 `no adjustment events` 返回空 DataFrame（其余 3002 仍抛错）；`config/fetcher.json::suspicious_empty_exempt` 增 `fuyao/stock_adj_event_hist`，由 WARNING+marker 降为 INFO 且不写 marker。单测覆盖业务空与 3002 窄边界。
- **3.2 `baostock/stock_adj_daily` 人工核查**：12-28/29/30 两抓全空已由 §41 的白名单降为 INFO；用真实 baostock `query_daily_adjust_factor` 抽查分红季日期 2026-06-16/17/18、2026-07-01、2025-06-18，分别返回 75 / 87 / 134 / 33 / 87 行，确认该接口按日只返回当日有除权除息事件的标的，空结果是业务性空，代码无需再改。
- **3.3 / 3.4 处置**：`zzshare/stock_lhb_daily` 连续 3 天两抓全空疑为源不稳定，暂忽略；`ohlcvault/stock_hk_daily` 18:45 第二抓 `--start-date ... --end-date "$(date +\%F)" --limit 3` 已是最近 3 个未完成日期的补抓措施，无需改调度。

## 44. build_run 运行前任务闸门（2026-12-31）

- **原因**：`scripts/utils/build_run.sh` 会执行 `git pull --ff-only`、`docker build` 并停止/替换运行中的容器；若此时容器内仍有抓取、清洗、select/derive 或维护任务在跑，任务会被强制中断，容易留下半截断点与产物，且新镜像代码与运行中任务的旧口径错配。此前脚本没有这项检查，部署只能靠人工判断时机。
- **改动**（`865cbfe`，仅 `scripts/utils/build_run.sh`，+26 行）：新增 `assert_no_active_tasks()`，置于 `preflight` 之后、`do_pull` 之前，通过 `docker exec "$DFX_DEPLOY_CONTAINER" ps -eo pid,args` 取进程列表，按 `DFX_DEPLOY_TASK_PATTERN`（可覆盖，默认覆盖 `scripts/` 下 `fetch_batch` / `fetch_wrapper` / `clean_batch` / `clean_wrapper` / `clean_consumer` / `clean_event_consumer` / `select_batch` / `select_wrapper` / `derive_batch` / `derive_wrapper` / `slice_hist` / `repair_fetch` / `rotate_logs`，以及 `darwin_fetcher.(share|fetcher|cleaner|selector|derive)` 与 `darwin-(fetch|clean|select)` 入口）匹配业务任务。命中时在**命令行**打印 `[时间] WARN: build_run 已中止...` 与截断到 200 字符的进程清单到 stderr，随即 `exit 1`，确保未 pull / 未 rebuild / 未替换容器；用户明确要求**不发企业微信通知**，故未接入任何 webhook。
- **边界**：不按「所有 python 进程」判定，避免把 `supervisord`、`cron -f`、`cron-watch.sh` 误判为任务；容器不存在时 `docker exec` 失败视为无任务，首次部署放行；`--check` 为只读指纹比对，不触发闸门。
- **验证**：以假 `docker` / `git` / `curl` 桩验证两种场景——容器内有 `fetch_batch.sh` 时 `exit=1`、打印 WARN 与进程清单、`git pull` 与 `curl` 调用均为 0 次；仅常驻守护进程时 `exit=0` 并正常走完更新流程；`bash -n scripts/utils/build_run.sh` 通过。

## 45. build_run 补齐 Docker daemon 与容器存活检查（2027-01-02）

- **现象与根因**：系统重启后 `docker.service` 为 `enabled + active (running)`，但容器 `darwin-fetcher` 为 `Exited (0) 14 hours ago`（关机时 dockerd 发 SIGTERM，容器内 supervisord 正常退出），且跑 `build_run` 输出「无变动，跳过」——容器始终没起来。根因两层：① `docker run -d` 没有 `--restart` 策略，`Dockerfile` 中 supervisor 的 `autorestart=true` 只在容器内部生效；② `build_run.sh` 仅按持久化状态文件 `/data/work/.darwin-fetcher-deploy-state` 的 `CODE`/`CONFIG` 指纹判定，指纹未变即跳过，不检查容器是否仍在运行，`preflight` 也不检查 daemon 连通性。
- **改动**（`70a1650`，仅 `scripts/utils/build_run.sh`）：① `preflight` 增 `docker info >/dev/null 2>&1 || die "Docker daemon 不可用（请检查 systemctl status docker）"`；② `replace_container` 的 `docker run -d` 增 `--restart "${DFX_DEPLOY_RESTART_POLICY:-unless-stopped}"`（可用环境变量覆盖，默认既保证开机自启、又尊重手工 `docker stop` 维护窗口）；③ 在「无变动，跳过」前增加容器存活检查，若 `docker ps` 中无 `$DFX_DEPLOY_CONTAINER`，即使指纹一致也直接 `replace_container` 用现有镜像拉起（不 rebuild）+ `verify`，避免被指纹短路。
- **现场处置**：`docker start darwin-fetcher` 立即恢复；`docker update --restart unless-stopped darwin-fetcher` 给现存容器补策略，不重建容器；或下次 `build_run` 在「无变动但容器未运行」分支自动以带 restart 策略的新容器替换。
- **验证**（假 `docker` / `git` 桩）：daemon 不可用 → exit 1 并报明确错误；指纹一致且容器运行中 →「无变动，跳过」，0 次 build/run；指纹一致但容器缺失 → 仅 `replace_container`（`--restart unless-stopped`），0 次 build；代码变动且容器缺失 → build + `replace_container`，`DFX_DEPLOY_RESTART_POLICY=always` 覆盖生效；`bash -n` 通过。

## 45. build_run 补齐 Docker daemon 与容器存活检查（2027-01-02）

- **现象与根因**：系统重启后 `docker.service` 为 `enabled + active (running)`，但容器 `darwin-fetcher` 为 `Exited (0) 14 hours ago`（关机时 dockerd 发 SIGTERM，容器内 supervisord 正常退出），且跑 `build_run` 输出「无变动，跳过」——容器始终没起来。根因两层：① `docker run -d` 没有 `--restart` 策略，`Dockerfile` 中 supervisor 的 `autorestart=true` 只在容器内部生效；② `build_run.sh` 仅按持久化状态文件 `/data/work/.darwin-fetcher-deploy-state` 的 `CODE`/`CONFIG` 指纹判定，指纹未变即跳过，不检查容器是否仍在运行，`preflight` 也不检查 daemon 连通性。
- **改动**（`70a1650`，仅 `scripts/utils/build_run.sh`）：① `preflight` 增 `docker info >/dev/null 2>&1 || die "Docker daemon 不可用（请检查 systemctl status docker）"`；② `replace_container` 的 `docker run -d` 增 `--restart "${DFX_DEPLOY_RESTART_POLICY:-unless-stopped}"`（可用环境变量覆盖，默认既保证开机自启、又尊重手工 `docker stop` 维护窗口）；③ 在「无变动，跳过」前增加容器存活检查，若 `docker ps` 中无 `$DFX_DEPLOY_CONTAINER`，即使指纹一致也直接 `replace_container` 用现有镜像拉起（不 rebuild）+ `verify`，避免被指纹短路。
- **现场处置**：`docker start darwin-fetcher` 立即恢复；`docker update --restart unless-stopped darwin-fetcher` 给现存容器补策略，不重建容器；或下次 `build_run` 在「无变动但容器未运行」分支自动以带 restart 策略的新容器替换。
- **验证**（假 `docker` / `git` 桩）：daemon 不可用 → exit 1 并报明确错误；指纹一致且容器运行中 →「无变动，跳过」，0 次 build/run；指纹一致但容器缺失 → 仅 `replace_container`（`--restart unless-stopped`），0 次 build；代码变动且容器缺失 → build + `replace_container`，`DFX_DEPLOY_RESTART_POLICY=always` 覆盖生效；`bash -n` 通过。
