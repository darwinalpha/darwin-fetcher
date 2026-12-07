# fetcher 代码复审：与 darwin-* 库的重复实现 + 相对 old-fetch 的非优决策

日期：2026-12-07
范围：`src/darwin_fetcher/**`（Python）与 `scripts/**`（shell）相对 old-fetch 的执行逻辑
性质：**只审查，不改代码**。下列条目待确认范围后按 TDD 逐项实施。

> **实施状态（2026-12-07）**：P1 / P2 / P3 已完成（`HANDOFF` §14.9）；
> **B2 / B3 / B4 已完成**（`HANDOFF` §14.11），实测：
> `--print-tasks` 95s → **7.9s**、`--resolve-paths` 3.0s → **0.50s**、
> 冷展开（日历已缓存）6.2s → **0.59s**、每行 python 调用清零。
> **B5 已完成**（`HANDOFF` §14.12）：inner 层 done 预过滤，
> 20 symbol（19 已终态）实测 63.8s → 16.2s；顺带修复 index 类 loop 的
> `--index` 槽位（CLI 只认 `--symbol`，此前 index 类型跑不起来）。
> **B7 已完成**：`--end` 默认按每行的交易所日历解析（`HANDOFF` §14.14）。
> **B8 已完成（锁）**：单元级 flock，被占 exit 8 / 计为 skip，锁不可用时降级继续；
> `--max-failures`/`--skip-non-trading-day`/`--sleep`/`--proxy` 未做。
> **B1 已完成（路径计划复用）**、**B6 已完成（clean 触发粒度 + 廉价预检）**，
> 见 `HANDOFF` §14.15。实测：loop 单元 resolve 次数 N→1（0.55s/单元）、
> clean 侧 consumer 启动 N→1（2.18s）+ 清洗层启动 N→1（1.6s/重复事件）；
> 3 symbol 同日合计约 13s → 4.7s。daily 单元不变（无重复可省）。
> **B8 运维开关已完成**（`HANDOFF` §14.16）：`--sleep` / `--max-failures` /
> `--skip-non-trading-day` / `--proxy`。至此 B1–B8 全部落地。
> 回归时另外发现一个**既有 bug**：`fetch_batch.sh` 的 `--no-clean` 从未生效
> （`dfx::cli::finish` 把 flag 折叠成 `1`，脚本却比较 `= true`），已一并修复。

实测环境：Windows / Git Bash，`.venv` 内解释器，数据根为仓库根目录。

---

## 一、Python 代码 vs darwin-* 库：重复轮子

结论：**Python 层的功能面已基本收敛到库**（config / logger / cli / calendar / symbols / collector / cleaner / merger 全部委托），
没有发现"整块重写库功能"的情况。只有 3 处残留，量级都很小。

| # | 位置 | 重复对象 | 判断 | 难度 | 影响 |
|---|------|----------|------|------|------|
| P1 | `dates.normalize_date_input()` | `darwin_calendar.normalize_date()` | 纯转发一行；且与库内同名函数 `normalize_date_input(start,end,ms...)` **同名不同义**，读代码易误判 | 极低（删函数 + 改 2 处调用） | 可读性 / 命名风险 |
| P2 | `dates._millis_for_day()` | `darwin_calendar.date_to_millis_start/_end()` | 逻辑相同，但库版本硬编码 UTC+8，fetcher 需要按交易所 tz 计算 | 低（本地保留，或向上游 darwin-calendar 提 `tz` 参数） | 无性能影响 |
| P3 | `selector._write_parquet_atomic()` vs `writer.Write` 的原子写 | 本仓库内部重复（非库） | 两处相同的 `tmp → to_parquet(zstd) → os.replace`，writer 版还多 CSV 分支 | 低（抽一个公共 helper） | 维护性 |
| P4 | `paths.resolve_paths()` vs shell `dfx::done::base_path` | 同一路径契约的两套实现（Python + shell） | 这是**架构性重复**，也是"每单元起两个 Python 进程"的根因（见 B1） | 中（见 B1 方案） | 大 |

不属于重复的（已确认）：
- `request.py` 的 `compact/ensure_*` 派生链：库无等价物（库只提供 millis 换算），是业务逻辑。
- `writer.py` 的 manifest / hash：done 契约专属，库无。
- `selector.py` 的合并仲裁：调用 `darwin_merger` 的 `MergePolicy`，只保留缓存/指纹/落盘等应用侧逻辑。

---

## 二、相对 old-fetch 的非优决策（按收益排序）

### 基线与实测数据

| 指标 | 实测 | 说明 |
|------|------|------|
| `fetch_batch.sh --print-tasks`（1 周，59 行 type） | **95 s** | 纯展开，无网络无 IO |
| `darwin-fetch --resolve-paths` 单次 | **3.0 s** | 每单元调用一次 |
| `darwin-fetch --fetch` 单次（dry-run） | **4.2–6.8 s** | 不含网络与写盘 |
| `python -c datetime.trading_days_in_range` 单次 | **2.5–2.75 s** | 每行 type 调用一次 |
| `config.load_config()` | 0.43 s | 每进程一次 |
| `import pandas` | 1.75 s | 被 calendar / collector 间接触发 |

### B1（最大）每单元起两次 Python 进程

- old-fetch：`handle_task` 在 shell 里直接算出 done 路径 → **1 次** `fetch.py`。
- fetcher：`fetch_wrapper.sh` 先 `--resolve-paths`（3.0 s）拿 `DATA_REL/MANIFEST_REL/DATE_KEY/FILENAME`，
  再 `--fetch`（4.2 s+）**重复**加载配置与归一化参数。
- 代价：每单元 ≈ **7 s 固定开销**，其中 3 s 是纯粹为"算路径"付的；已 done 单元也要付这 3 s。
- 方案（三选一，建议 ①，失败再退 ②）：
  1. 每批一次 `--dump-path-rules`，把每 type 的 `path_dir/filename/manifest` 模板一次性给 shell，
     shell 自行渲染（`{date_c}/{year}/{symbol}` 等已全部由 `normalize_params` 产出规则）→ wrapper 不再调 resolve；
  2. `--resolve-paths --exec` 单进程合并：python 先把 resolve 行写到 fd3，shell 读后决定 gate，
     再通过 stdin 回 ack 让 python 继续——省一次进程但要新增握手协议；
  3. 折中：只做 B2，把 resolve 从 3.0 s 压到 0.6 s。
- 难度：①中 ②高 ③低；影响面：`scripts/fetch_wrapper.sh` + `share/fetch.py`（涉及 done 契约，需全量回归）。

### B2（低难度高收益）`--resolve-paths` 被迫导入 pandas + 全部适配器

- 根因：`fetcher.py` 顶层 `from .adapters import (BaostockAdapter, ...)`，而 `share/fetch.py` 顶层导入 `run_fetch`。
  路径解析根本不需要适配器，也不需要 pandas。
- 改法：把适配器 import 移进 `_register_adapters()`（或 `run_fetch` 内），`--resolve-paths` 分支不触发。
- 预期：resolve 3.0 s → ~0.6 s（仅 config + calendar）；每单元省 ~2.4 s。
- 难度：**低**（无契约变更）；影响：所有 CLI 入口启动变快，需跑 `tests/` 全量。

### B3（最大，纯浪费）任务展开对每个 type 各起一个 Python 算交易日

- `dfx::batch::expand` 每行 type 调 `dfx::batch::trading_days`（2.5 s/次），
  但 59 行只有 **3 种** (start, end, calendar)：SSE 44 / NYSE 11 / HKEX 4。
- 1 周实测 95 s ≈ 59 × 1.6 s，其中 ~85 s 是重复计算同一份日历。
- old-fetch：按 `(source, cat, exchange)` 分组，**每组算一次**。
- 改法：在 `expand` 内按 `"$start|$end|$cal"` 做 memo（bash 关联数组），或整段展开改一次 Python 调用输出全部行。
- 预期：95 s → ~8 s。
- 难度：**低**；影响面：仅 `scripts/lib/batch.sh`（纯函数，已有单测覆盖）。

### B4 执行阶段每行再起 1–2 个 Python

- `fetch_expand_items` 为拿 `loop` 名字重新 `dfx::py` 读配置（0.45 s），再 `load_symbols` 起一个（symbols 冷缓存更慢）。
- 但 `dfx::batch::match_types` **已经打印了 `loop` 列**，`expand` 只是没把它带进任务行。
- 改法：任务行加 `loop` 字段（或直接带 `item_arg`），executor 不再回查配置。
- 预期：59 行 ≈ 省 25–60 s。
- 难度：**低**（任务行格式变更，需同步 `--print-tasks` 文档与测试）；影响：`batch.sh` + `fetch_batch.sh`。

### B5 缺"已完成单元预过滤"：增量重跑代价最大

- old-fetch：`get_items_for_type` 用**一次 `ls` + 集合差**过滤 done/skip（fail 保留重跑），
  已 done 的 symbol 根本不进循环；日志还打印"全量 N / 已完成 D / 剩余 P"。
- fetcher：把全部 symbol 全量丢进循环，靠 wrapper 的 checkpoint gate 返回 6 ——
  每个已 done 单元仍付 **B1 的 3 s** 才被跳过。
- 影响：全市场 1.7 万 symbol 的隔日增量，是本管线最大的墙钟来源。
- 改法：`dfx::done::scan_completed <root> <src> <type> <date_key>`（`ls` + 集合差）在 `fetch_expand_items` 后过滤。
- 风险：必须与 `is_processed` 语义对齐（fetcher 有 manifest hash 校验，old-fetch 没有）。
  建议**只作提示**：预过滤掉的不再起进程，但 `--overwrite` 时禁用预过滤；并对"记录在但 parquet 缺失"做抽样自愈（gate 保留兜底）。
- 难度：**中**；影响：`lib/done.sh` + `fetch_batch.sh` + 测试（stale done 场景）。

### B6 默认 clean-as-you-fetch 每单元多 4 个进程

- 默认链路：`fetch_wrapper`（bash）→ 2×python，然后 `clean_consumer`（bash）→ 解析 payload（python）
  → `clean_wrapper`（bash）→ clean（python）。每单元比 old-fetch（clean 独立批处理）多 ~0.7 s 进程开销。
- 改法：`--max 1` 改为可配（如 4/8）批量 drain，或 fetch 侧直接按 `done.` 记录内联调用 `clean_wrapper`，跳过队列中转。
- 难度：低（参数）/ 中（内联）；影响：`fetch_batch.sh`、`clean_consumer.sh`。

### B7（正确性）`--end` 默认值只按 SSE 算，美/港股类型沿用

- `fetch_batch.sh:191` 的默认 `END` 用 `dfx::batch::last_trading_day default`（SSE 上一交易日），
  对所有 type 一视同仁；old-fetch 按 `(cat, exchange)` 分组各自 `resolve_end_date`。
- 后果：NYSE 类型会漏掉当天已完成的美股 session（或反之多跑一天），且是**静默**的。
- 改法：`END` 未显式指定时，在 `expand` 内按行 exchange 解析默认 end（hist 与非 hist 都要）。
- 难度：低；影响：`batch.sh` + 日期语义测试。

### B8 掉队的运维特性（老实现有，新实现无）

| 特性 | old-fetch | fetcher | 评价 |
|------|-----------|---------|------|
| 单元级锁（rc=7 同参运行中） | 有，且批次开头 `prune_stale_locks 7` | **无** | 并发跑两个批次（cron + 手工）会重复抓取；建议补 |
| `--max-failures` | 有 | 无（注释里明确"故意不做"，避免一个坏源拖垮全批） | 设计取舍，需确认是否接受 |
| `--skip-non-trading-day` | 有 | 无 | 运维便利 |
| `--sleep` 全局间隔覆盖 | 有 | 无（只有 type 级 `rate_limit.interval`） | 低 |
| `--proxy` | 有 | 无 | 视是否还需要 |
| type 级 `max_retries/retry_backoff` | 有 | 无（只剩 `darwin-collector` 默认 RetryPolicy） | 若某源需要特殊退避则回归 |
| 中断也发通知 | `stats_register_cleanup` 注册 | 只在正常结尾发 | 低 |
| 默认并发 | `MAX_PARALLEL=10` | `JOBS=4` | 10 源时墙钟差约 2.5×（受 per-source 串行约束）；改默认即可 |

---

## 三、建议的实施顺序

1. **B2 + B3 + B4**（低难度、无契约变更、收益 ~2 分钟/批）：先做，一次回归。
2. **B7**（正确性，小而独立）。
3. **B5**（增量重跑，收益最大，风险中等，需要 stale-done 测试）。
4. **B1**（架构性合并，收益再一档，涉及 done 契约，最后做）。
5. **B6 / B8**（按运维需要挑选，`--max-failures` 与锁需先确认取舍）。
6. **P1 / P3**（清理型，可随任一批顺带）。

预估：做完 1–4，单元固定开销 7 s → ≈2.5 s；空跑（几乎全 done）批次从"每单元 3 s"降到"近似 0"；
1 周展开 95 s → <10 s。
