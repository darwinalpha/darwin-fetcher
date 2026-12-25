# Done-Tier Checkpoint Contract

> 断点目录与四前缀协议的权威规范。**写入方是 shell wrapper 层**（阶段 3
> 实现）；Python 层（`run_fetch()`）不读不写 `data/done`。用户拍板记录见
> `docs/HANDOFF.md` 第 10 节（2026-12-01，含 D19）。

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
| `empty.` | 成功但空结果（0 行）；**累计共享重试预算内可重试**（D22） | 隔日 ✓ / 累计预算耗尽 ✓ | 累计未满 3 次 ✓ |
| `skip.` | 永久跳过（低于 mindate、源不支持） | ✓ | |
| `fail.` | 失败；**跨日累计与 `empty.` 共享重试预算** | 累计预算耗尽 ✓ | 累计未满 3 次 ✓ |

判定规则（wrapper 层，按 **单元 filename 精确匹配**——hist/loop 类型的
多个单元共享同一 date_key 目录，目录级扫描会把兄弟单元的断点误当自己的）：

- `done.` / `skip.` 存在 → 单元已处理，跳过；
- `empty.` / `fail.` 存在时，读断点记录的 `attempts`（同 unit 跨所有 UTC 日
  `fail.` 与 `empty.` 共享的累计尝试次数；旧记录无该字段按 1 次）与
  `finished_at_utc`（回退 `finished_at`）的 UTC 日期：
  - `attempts < DFX_DONE_MAX_ATTEMPTS`（默认 3）且 `empty.` 为当日写入 → 可重试；
  - `attempts >= 3` → 已处理，**永久**跳过（保留原前缀供排查，
    batch、prefilter、`repair_fetch` 全链路一致封顶；不跨日重置，
    显式 `--overwrite` 才重置）；
  - `empty.` 的日期在今日之前 → 已处理（D22 隔日转终态）；
    `fail.` 跨日不重置预算，仍按累计 `attempts` 判定；
- `--overwrite` 先清本单元全部断点，计数重置为 1；`fetch_wrapper.sh --run`
  虽注入 `--overwrite`，但通过 `DFX_REPLAY_ATTEMPTS` 继承原计数；
- **重试强制重抓**：门禁放行且同单元仍存在旧 `empty.`/`fail.` 断点时，
  wrapper 对 python 注入 `--overwrite`。否则 python 会因数据文件已存在
  抛 `ExistsError`（exit 6），重试永远不真正重查上游，`empty.` 记录被
  原样重写（同一时间戳、同一 attempts），预算永远无法耗尽；
- 重试成功后写入 `done.`/`empty.` 并**删除**同 filename 的旧变体
  （互斥由写入方保证：wrapper 写新前缀前先清**本单元**全部旧变体，
  不触碰兄弟单元）。补录的预算消耗分两种：exit 6 backfill 落为
  `done.`（下轮门禁即终态）与 `repair_fetch` 的 backfill 传
  `count_attempt=0`，不消耗预算；exit 6 backfill 落为 `empty.`（数据
  文件已存在、python 拒绝重抓）**必须消耗 1 次**，否则该记录会无限
  循环重写、永远到不了上限。

## 3. 退出码 → 前缀映射

| exit code | 含义 | 写入前缀 |
| --- | --- | --- |
| 0 且 rows>0 | 成功 | `done.` |
| 0 且 rows=0 | 成功空结果 | `empty.` |
| 5 | mindate 跳过 | `skip.` |
| 6 | 目标已存在（parquet 在而断点缺失） | `done.`（幂等补录；补为 `empty.` 时消耗 1 次预算） |
| 1 / 2 / 3 / 4 / 7 | 数据/配置/网络/认证/不支持 | `fail.` |
| 130 | 键盘中断 | **不写**（中断既非成功也非可重试失败） |

## 4. 职责分工（done 归 wrapper，manifest 归 Python）

| 层 | 职责 |
| --- | --- |
| Python 层（`run_fetch()`） | 采集 → parquet + manifest 落盘 → **返回退出码**。无状态：不读不写 `data/done`；manifest 是唯一落盘的过程记录 |
| Shell wrapper 层（阶段 3） | **断点的判定与写入**：调用前 `test -f` 决定跳过；调用后依据 **退出码 + manifest** 推导前缀并写断点（互斥替换）；`fail.*` 计数控制重试 |
| Shell 编排层 | 循环、并发、调度，不触碰断点文件内容 |

**重建规则（核心设计）**：断点记录中的**抓取事实**是 **(退出码, manifest) 的纯函数**——
只拿到 raw/manifest 而断点丢失时，wrapper 可用完全相同的规则重建 `done/`
目录中的 `rows/status/exit_code/error/data_hash` 与坐标。但 `cmd` 与 wrapper
调用时刻属于**批次场景**：manifest 只记录 fetch 参数，不记录 wrapper 参数，
无法从 manifest 反推。重建时这些字段记为 `cmd: []`、`rebuilt: true`。
因此"重建"是**语义等价**，不再承诺逐字节一致；批次字段只在首次写入或重跑时产生。

- **dry-run**：不写任何断点、不写任何盘上文件。
- **`--overwrite`**：wrapper 清除该单元全部断点变体后以 `--overwrite` 重调。
- **`--outfile`**：自定义输出路径时绕过断点（无法定位标准单元）。

## 5. 记录内容（wrapper 依据退出码 + manifest 推导）

断点文件和 manifest 是**两种文件、两个目的**，五段一致：

| | 断点文件（`data/done/...`） | manifest（parquet 旁 `.meta.json`） |
| --- | --- | --- |
| 写入方 | wrapper（所有阶段统一） | Python 写入器（各阶段产物层） |
| 目的 | 流水线协调 + 批次场景：完成没有？可重试吗？路径、hash 快照、当时 wrapper 命令 | 数据血缘：fetch 参数、schema、行数、哈希；**不存路径、不存 wrapper 参数** |
| 生命周期 | 互斥替换（新前缀清除旧变体）；重跑才变 | 随 parquet 重写（重抓才变） |

wrapper 的推导规则：

1. **前缀**：按第 3 节映射表，`rows` 从 manifest 的 `rows` 字段读取
   （manifest 恒有值——成功、空结果、失败都会落 manifest-only 记录）；
2. **断点路径**：由 manifest 文件自身定位——manifest 名去掉 `.meta.json`
   即数据文件名（parquet/csv 同理），其父目录名即 `date_key`；manifest
   不存 `data_path`，parquet+manifest 整对移动无需改写；
3. **记录字段**：`rows/status/exit_code/error/data_hash` 从 manifest 投影；
   wrapper 补 `stage/source/type/data_path/manifest_path`（root-relative）、
   `data_hash` 快照、`cmd`（当时 wrapper 调用的 argv 数组）与调用时刻；
4. **hash 漂移**：读取断点时若记录的 `data_hash` 快照与 manifest 的权威
   hash 非空且不相等，视为数据文件已被替换，断点失效并重抓；旧记录没有
   hash 或 manifest 缺失时按未知处理，不失效；
5. **无 manifest 的早期失败**（配置错误、类型不支持等，manifest 路径还没
   解析出来）：wrapper 依据自身调用坐标（source/type/date）定位断点单元，
   记录退出码即可，前缀恒为 `fail.`；`finished_at_utc` 由 wrapper 的 UTC
   时钟回填（不依赖 manifest），确保 D22 当日 `empty.` 判定可用。

断点记录另含 `attempts` 字段：同 unit 跨所有 UTC 日 `fail.`/`empty.` 共享的
累计尝试次数，是永久重试上限的唯一计数源（与 manifest `params.attempts`
的 SDK 内部重试次数不同）。

幂等补录（exit 6）：parquet 已存在而断点缺失时，wrapper 校验 manifest 的
`status` 后按 rows 落 `done.`（或 `empty.`），不改写 manifest 本体；
补为 `empty.` 时消耗 1 次预算（见 §2），避免 exists 循环永不终止。

断点 JSON 示例（`cmd` 为批次场景，其余字段来自 manifest 投影或 wrapper 坐标）：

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
  "data_hash": "sha256:...",
  "started_at": "2026-12-01T08:00:00+00:00",
  "finished_at": "2026-12-01T08:00:12+00:00",
  "attempts": 1,
  "manifest_path": "data/raw/massive/stock_us_daily/20261127/20261127.parquet.meta.json",
  "data_path": "data/raw/massive/stock_us_daily/20261127/20261127.parquet",
  "cmd": [
    "scripts/fetch_wrapper.sh",
    "--source", "massive",
    "--type", "stock_us_daily",
    "--date", "2026-11-27"
  ]
}
```

## 6. 下游阶段复用

clean / select / derive / load 沿用同一四前缀协议与互斥/判定规则；
`{date_key}` 与各阶段自身的 path_dir 渲染保持同构（clean 段镜像
`data/clean/...`，依此类推）。各阶段的 `done_dir` 配置由其消费方定义
（如 `data/done/clean`），前缀语义不变；`attempts` 累计重试预算为 fetch
层专有（clean / select / derive 的 wrapper 各自维护重试规则）。

## 7. wrapper 出口事件（D25，仅生产者）

wrapper 写入 `done.` 之后可投递一条事件到持久队列，供 clean 等下游按需消费；
当前**只提供生产者能力，不建消费者**。规则：

- **投递矩阵**：仅 `PREFIX == "done."` 投递——包括正常 done（exit 0）与
  exit 6 幂等补录重建的 done（`event_kind=backfill`）；`empty.` / `fail.` /
  `skip.` / `processed` / exit 130 / 崩溃 / dry-run 一律不投。
- **开关**：仅当 `DFX_EVENT_QUEUE_DIR` 设置时启用；未设置则完全 no-op。
- **原子性**：事件用 darwin-shell `dsh::queue::push` 发布为独立 spool 文件，
  绝不多进程 append 同一文件；job id 为 task_id 清洗后加 UUID。
- **容错**：队列初始化/投递失败只写 `WARN event`，不改变 fetch 退出码。
- **事件字段**：`task_id` / `event_kind` / `source` / `type` / `date_key` /
  `filename` / `run_id` / `manifest_path` / `data_path` / `data_hash` /
  `rows` / `finished_at` / `emitted_at`。消费者按 `(task_id, data_hash)`
  幂等去重——重抓会让 data_hash 变化，旧事件不得冒充新结果。
