# Done-Tier Checkpoint Contract

> 断点目录与四前缀协议的权威规范。实现见 `src/darwin_fetcher/done.py`；
> 用户拍板记录见 `docs/HANDOFF.md` 第 10 节（2026-12-01）。

## 1. 目录布局

断点根目录 `data/done/` 下按**五个阶段**分段（与 `data/raw` 同构）：

```text
data/done/
├── fetch/    # 采集（本库当前实现）
├── clean/    # 清洗（darwin-cleaner 消费方）
├── select/   # 跨源合并（darwin-merger 消费方）
├── derive/   # 派生计算（独立阶段，旧版并入 select）
└── load/     # 入库
```

每个阶段内部镜像原始数据树。fetch 段布局：

```text
data/done/fetch/{source}/{type}/{date_key}/{prefix}{filename}.json
```

- `{date_key}` = 渲染后的 raw `path_dir` 最后一段：daily/single/meta 取
  `{date_c}`（如 `20261127`），hist 取 `{start_date_c}_{end_date_c}`
  （如 `20260101_20260131`）。因此 done 树与 raw 树逐层对应。
- `{filename}` = parquet 文件名（不含扩展名），与 raw 的 `filename` 模板一致。
- 配置入口：`fetcher.json` 的 `fetcher.storage.done_dir`（当前为
  `data/done/fetch`，已含阶段段；缺省回退 `data/done/fetch`）。

## 2. 四前缀协议

每个任务单元（一个 parquet）在任一时刻**至多存在一个**断点文件，四种前缀互斥：

| 前缀 | 语义 | 视为已处理 | 可重试 |
| --- | --- | --- | --- |
| `done.` | 成功且有数据 | ✓ | |
| `empty.` | 成功但空结果（0 行） | ✓ | |
| `skip.` | 永久跳过（低于 mindate、源不支持） | ✓ | |
| `fail.` | 失败 | ✗ | ✓ |

判定规则（wrapper 层只需 `test -f`）：

- `done.` / `empty.` / `skip.` 任一存在 → 单元已处理，跳过；
- `fail.` 存在（或无断点）→ 待执行/待重试；
- 重试成功后写入 `done.`/`empty.` 并**删除** `fail.`（互斥由写入方保证：
  `write_unit_record()` 先清同单元全部前缀再写）。

## 3. 退出码 → 前缀映射

| exit code | 含义 | 写入前缀 |
| --- | --- | --- |
| 0 且 rows>0 | 成功 | `done.` |
| 0 且 rows=0 | 成功空结果 | `empty.` |
| 5 | mindate 跳过 | `skip.` |
| 6 | 目标已存在（parquet 在而断点缺失） | `done.`（幂等补录） |
| 1 / 2 / 3 / 4 / 7 | 数据/配置/网络/认证/不支持 | `fail.` |
| 130 | 键盘中断 | **不写**（中断既非成功也非可重试失败） |

## 4. 职责分工

- **Python 层写入**（`run_fetch()` 返回前调用 `done.write_unit_record()`）：
  断点记录由 Python 层生成（含 UTC 时间戳），shell 层无法重建。
- **Shell wrapper 层只读判定**（阶段 3 实现）：调用前 `test -f` 决定跳过；
  失败重试计数读 `fail.*` 文件数量。
- **dry-run**：不写任何断点、不写任何盘上文件。
- **`--overwrite`**：执行前清除该单元全部断点变体后重抓。
- **`--outfile`**：自定义输出路径时绕过断点（无法定位标准单元）。

## 5. 记录内容（与 manifest 严格分离）

断点文件和 manifest 是**两种文件、两个目的**，与其他阶段保持一致：

| | 断点文件（`data/done/...`） | manifest（parquet 旁 `.meta.json`） |
| --- | --- | --- |
| 目的 | 流水线协调：完成没有？可重试吗？ | 数据血缘：schema、行数、来源参数、哈希 |
| 内容 | 最小过程字段，固定 schema | 产物详情，可随写入器演进 |
| 生命周期 | 互斥替换（新前缀清除旧变体） | 随 parquet 重写（overwrite） |
| 关联 | 以 `manifest` 字段**按路径引用** | 不回指断点 |

断点 JSON 只包含过程字段，不合并 manifest 的任何字段：

```json
{
  "stage": "fetch",
  "unit": "20261127",
  "source": "massive",
  "type": "stock_us_daily",
  "exit_code": 0,
  "status": "success",
  "rows": 12468,
  "error": "",
  "started_at": "2026-12-01T08:00:00+00:00",
  "finished_at": "2026-12-01T08:00:12+00:00",
  "manifest": "data/raw/massive/stock_us_daily/20261127/20261127.parquet.meta.json"
}
```

需要数据细节（hash、日期区间、来源参数等）时，按 `manifest` 路径去读
manifest 本体，断点不重复存储。幂等补录（exit 6）时 parquet 旁的已有
manifest 不被改写，仅新增 `done.` 记录。

## 6. 下游阶段复用

clean / select / derive / load 沿用同一四前缀协议与互斥/判定规则；
`{date_key}` 与各阶段自身的 path_dir 渲染保持同构（clean 段镜像
`data/clean/...`，依此类推）。各阶段的 `done_dir` 配置由其消费方定义
（如 `data/done/clean`），前缀语义不变。
