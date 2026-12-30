# 执行计划：覆盖矩阵 → select & merge → PostgreSQL 落库（2026-12-28）

## 0. 目标与范围（用户拍板）

**本项目止于 PostgreSQL 落库；MCP 服务属于后续其他库的工作，不在本项目实现。**

最近几天聚焦以下主线：

```text
M0 落库契约定稿 + raw→clean 覆盖矩阵（今天落实）
  → M1 select & merge 按日新增可用并接入调度（merge 依赖落库契约）
  → M2 PostgreSQL 幂等增量落库
  → M3 每日只读对账与质量保障闭环
  → M4 数据源与数据类型扩张（后置）
```

- **今天已完成**：`docs/raw-clean-matrix.cn.md` 与 `data/reports/raw_clean_matrix.json`（生成器 `scripts/utils/raw_clean_matrix.py`）。
- **接下去**：先定落库契约（主键/日界/幂等），再完成 select & merge，随后落库；① cron/logs 观察为持续旁路，④/⑦ 扩张后置。

**全链路硬约束**（M1–M3 不得破坏）：
- 不扩散原则（`docs/NON_PROPAGATION.md`）：上游变动只触发直接下游；结果统计意义无变化则抑制写盘、不更新 mtime。
- 四前缀断点契约（`docs/done-contract.cn.md`）：`done.` / `empty.` / `fail.` / `skip.` 互斥，`data/done/` 已预留 `load/` 段。
- 覆盖原则：**每行每列已下载的数据都需要落到一个 `clean_type` 里，不能轻易遗漏**；任何字段裁剪必须有证据或显式豁免。

---

## 1. 现状盘点（实测依据）

| 环节 | 已具备 | 缺口 |
| --- | --- | --- |
| fetch | 8 源 / 50 type；统一 unit 预过滤、跨日 3 次预算、`--notify`；16 条 cron 全量启用 | 首日全量 cron 待观察（10:45/12:00 第二抓含当天的 `empty.` 预算行为） |
| clean | 56 个 `clean.d/*.json` 契约、48 个 enabled（新增 `stk_preclose` / `stk_change_rate`）；本地已有 `stk_adj` / `etf_ohlcv` / `etf_turnover` 输出 | 覆盖矩阵已出：类型级 55/55 全覆盖，字段级 10 个实测类型 114/127 列落地、9 列暂缓、4 列豁免，45 个类型待实测 |
| select & merge | `selector.py` 已实现 select 多源合并（`darwin-merger` 加权证据、manifest v2、不扩散抑制写盘）；`derive.py` 已实现 derive；`select_batch.sh` 已实现 mtime diff 增量、worker、断点、notify。实测 `--check` 得 **7 个待选 `(date, ct)` 单元**，`derive_batch.sh --check` 为空 | 生产 cron 无 clean/select/derive 行；merge 输出与落库契约未对齐；全量数据未验证 |
| load | `data/done/load/` 目录契约已预留 | 无 loader、batch/wrapper、DDL、PostgreSQL 驱动与连接配置 |

---

## 2. M0 — 落库契约定稿 + 覆盖矩阵（今天）

**覆盖矩阵已落实**（`docs/raw-clean-matrix.cn.md`）：
- L1 类型级：`cron/fetch.cron.example` 展开得 55 个实际调度 `(source, raw_type)`，**55/55 有 clean 映射与有效契约列**（DSL `import`/`merge` 继承已由 `config.clean_map_for()` 解析）。
- L2 字段级：10 个有实测 raw 列证据的类型，127 列中 **114 列落地、0 列待处置、9 列暂缓裁决（deferred）、4 列豁免**。
  - 已落地新契约（2026-12-29）：`stk_preclose`（`baostock:preclose` 与 `ftshare:prev_close` 统一映射 `close_prev = close(t-1)`，与 `close_adj` 复权口径语义不同，供 `derive.d/stk_close.json` 的 `close_prev.expect_zero` 双算比对）；`stk_change_rate`（`ftshare` 6 列多周期涨跌幅，仅沉淀源值，待复权/YTD 基准口径核实后再接自算断言）。
  - 豁免 4 列：`baostock` 三处 `adjustflag`（恒为 3）、`ohlcvault/stock_hk_hist:af`（全 None）。暂缓 9 列（`name`/`board`/`listing_date`/`symbol_id`/`avg`/`ts_millis*`/`storage`）登记于 `known_deferred`，待元数据契约定稿或自算基准核实后逐列裁决。
  - 45 个类型缺 raw 列实测清单，文档 §4 给出从生产 `data/raw/` 批量抽样与刷新命令。
- 保障策略已写入矩阵 §5：**主备数据源互校、截面与历史比对、交叉计算验证**三类措施。

**M0 剩余决策门（需用户拍板）**：
1. PostgreSQL 部署位置与连接串注入（建议 `.env` 的 `DB_DSN` / `DB_DSN_RO`）
2. 表结构：按 `clean_type` 宽表（建议，列由 `clean.d/*.json` 派生）vs 统一表
3. 首版接入白名单（建议 5 类：`stk_ohlcv`、`etf_ohlcv`、`etf_turnover`、`stk_adj`、`stk_index_ohlcv`）
4. ~~21 个未落字段的处置~~ **已定稿**（2026-12-29）：9 列落地至 `stk_preclose`/`stk_change_rate`，9 列 deferred，4 列豁免

**冻结的落库契约要点**：
- 主键：`(trade_date, symbol)`；无 symbol 的截面/日历类以 `(trade_date,)` 或契约声明键为准。
- 日界/时区：`trade_date` 取 `clean_type.exchange` 的交易日历日期，不用 UTC 自然日。
- 幂等：同一 `(trade_date, clean_type)` 为原子装载单元；重复运行只比对 `_manifest_hash`，一致则不写库、不更新 `_load_ts`。
- 审计：每张表保留 `_load_ts` / `_manifest_hash` / `_source_rows`，可追溯 `data/select/.../_manifest.json` v2 的来源分布、冲突与告警。

---

## 3. M1 — select & merge 按日新增可用（依赖 M0 契约）

1. **本地实跑基线（已完成，2026-12-29）**：清空本地 `data/` 后用 8 源真实小样本（41 raw / 52 clean）实跑 select 与 derive，产出 34 个 select parquet（28 类 × 2 日）+ `stk_close@20261228`；三源 `stk_ohlcv@20261228` 仲裁审计完整，`close_prev` 双算一致率 94.16%；强制重跑输出 `changed=false` 且 parquet/manifest mtime 不变；`slice_hist.sh` 修复 Windows 路径归一并补 `--mode all`，拆日缓存实证命中。**DB 相关步骤（下文的 DDL / loader / 调度接线）按约定暂缓。**
2. **契约成文**：把「按日新增」判据与 `docs/HANDOFF.md` §16 遗留的「select/derive 共用判据」补入 `docs/NON_PROPAGATION.md`、`docs/done-contract.cn.md`，与 M0 落库契约的主键/日界一致。
3. **merge 输出对齐落库**：确认 `selector.py` 输出列顺序/类型与宽表 DDL 一致；`_manifest.json` v2 中 `rows`、`source_rows`、`conflicts` 字段可被 M2 loader 直接消费。
4. **调度接线**：`cron/fetch.cron.example` 增补 clean → select → derive 行（fetch 第二抓窗口之后，建议 19:30 select、20:00 derive，带 `--notify`）；部署前核对生产容器原有调度，避免重复行。
5. **回归测试**：新增「select 幂等重跑不写盘」「按日新增只触发变更单元」「manifest v2 字段完整」用例，保持 675 passed / 1 skipped 基线。

---

## 4. M2 — PostgreSQL 幂等增量落库

1. **依赖与配置**：`pyproject.toml` 增加 `psycopg[binary]`，同步 `uv.lock`；`.env` 增加 `DB_DSN` / `DB_DSN_RO`。
2. **DDL 生成器** `scripts/utils/pgsql_ddl.py`：读 `clean.d/*.json` 的 `output` 列映射到 PG 类型（日期→`DATE`、代码/枚举→`TEXT`、价格/比率→`DOUBLE PRECISION`、计数→`BIGINT`），生成 `CREATE TABLE IF NOT EXISTS` 与 `ALTER TABLE ADD COLUMN IF NOT EXISTS`，附审计列 `_load_ts` / `_manifest_hash` / `_source_rows`。白名单由 M0 决定，后续按矩阵缺项补齐后扩表。
3. **装载器** `src/darwin_fetcher/loader.py`：单单元事务写入（`DELETE ... WHERE trade_date = %s` + `COPY`/`INSERT`，或 `ON CONFLICT DO UPDATE`）；`_manifest_hash` 一致则不写库；空结果写 `data/done/load/.../empty.<hash>.json`、库内无行。
4. **编排层** `scripts/load_wrapper.sh` + `scripts/load_batch.sh`：复用 `scripts/lib/` 的 `stage_done.sh` / `stats.sh` / `notify.sh`；待装集合 = select manifest 指纹与 `data/done/load` 断点之差；支持 `--check` / `--print-tasks` / `--limit` / `--notify`；接 cron（select/derive 之后，带 `--notify`）。
5. **验收**：用 M1 的 7 个单元演练，重复加载两次行数与 `_load_ts` 不变；人工变更一个单元的 select 输出后仅该 `(date, ct)` 当日更新；`empty.` 有断点、库内无行。

---

## 5. M3 — 每日只读对账与质量保障闭环

把矩阵 §5 的三类验证自动化为每日只读报告（复用 `scripts/utils/repair_fetch.sh` 框架 + `--notify`）：
- **主备互校**：同源主备（baostock vs tushare `stock_daily`）与跨形态主备（daily 截面 vs hist 区间）按 `symbol`+`trade_date` 对齐，容差 `abs=0.01 / rel=1e-4`；复权链对齐。
- **截面与历史比对**：不同 cron 波次重叠日逐行相等；select manifest `rows` 与 `source_rows` 对账；日间行数与 symbol 集合异常波动告警。
- **交叉计算验证**：`clean.d/stk_base.json` 的 `consistency`、派生指标 `expect_zero` 双算校验、`amount ≈ volume × avg_price` 等恒等式。
- **断点链路核对**：`fetch → clean → select → load` 四段按日核对，含 `SUSPICIOUS-EMPTY` 与 complete marker 阻塞 slice 检测；只出报告不改数据。

---

## 6. M4 — 扩张（后置）

- 按覆盖矩阵 §3 缺项与 §4 待实测清单，逐批补齐 raw 列实测与 clean 契约列，再放开更多 clean_type 进落库白名单。
- 扩展数据源新类型、财经新闻/经济数据/投研报告调研：非结构化数据需独立 schema/存储方案，评估通过后再采集。

---

## 7. 「可用」的验收定义

满足以下条件即认为本项目主线达成：

1. 覆盖矩阵可重复生成，55 个调度类型的字段级遗漏逐条有处置（补契约或登记豁免）；
2. `select_batch.sh` 按日增量为白名单类型产出 parquet + manifest v2，重跑不写盘；
3. `load_batch.sh` 将变更单元幂等写入 PostgreSQL，重复执行行数与 `_load_ts` 不变；
4. 上述三阶段接入 cron 并带 `--notify`，每日只读对账报告可运行，全量测试基线不回退。
