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
| `empty.` | 成功但空结果（0 行）；**当日 UTC 内可重试**（D22） | 隔日 ✓ | 当日 ✓ |
| `skip.` | 永久跳过（低于 mindate、源不支持） | ✓ | |
| `fail.` | 失败 | ✗ | ✓ |

判定规则（wrapper 层，按 **单元 filename 精确匹配**——hist/loop 类型的
多个单元共享同一 date_key 目录，目录级扫描会把兄弟单元的断点误当自己的）：

- `done.` / `skip.` 存在 → 单元已处理，跳过；
- `empty.` 存在且 `finished_at` 在**今日（UTC）之前** → 已处理，跳过；
  `finished_at` 为今日 → 可重试（D22：单日双抓的第二抓会重新执行
  上午空结果的单元，适配上游数据发布延迟）；隔日自动转为终态；
- `fail.` 存在（或无断点）→ 待执行/待重试；
- 重试成功后写入 `done.`/`empty.` 并**删除**同 filename 的旧变体
  （互斥由写入方保证：wrapper 写新前缀前先清**本单元**全部旧变体，
  不触碰兄弟单元）。

## 3. 退出码 → 前缀映射

| exit code | 含义 | 写入前缀 |
| --- | --- | --- |
| 0 且 rows>0 | 成功 | `done.` |
| 0 且 rows=0 | 成功空结果 | `empty.` |
| 5 | mindate 跳过 | `skip.` |
| 6 | 目标已存在（parquet 在而断点缺失） | `done.`（幂等补录） |
| 1 / 2 / 3 / 4 / 7 | 数据/配置/网络/认证/不支持 | `fail.` |
| 130 | 键盘中断 | **不写**（中断既非成功也非可重试失败） |

## 4. 职责分工（done 归 wrapper，manifest 归 Python）

| 层 | 职责 |
| --- | --- |
| Python 层（`run_fetch()`） | 采集 → parquet + manifest 落盘 → **返回退出码**。无状态：不读不写 `data/done`；manifest 是唯一落盘的过程记录 |
| Shell wrapper 层（阶段 3） | **断点的判定与写入**：调用前 `test -f` 决定跳过；调用后依据 **退出码 + manifest** 推导前缀并写断点（互斥替换）；`fail.*` 计数控制重试 |
| Shell 编排层 | 循环、并发、调度，不触碰断点文件内容 |

**重建规则（核心设计）**：断点记录是 **(退出码, manifest) 的纯函数**——
只拿到 raw/manifest 而断点丢失时，wrapper 可用完全相同的规则重建 `done/`
目录，与首次写入的结果逐字节一致。因此五段协议只有一份实现（wrapper），
且重建与写入永不漂移。

- **dry-run**：不写任何断点、不写任何盘上文件。
- **`--overwrite`**：wrapper 清除该单元全部断点变体后以 `--overwrite` 重调。
- **`--outfile`**：自定义输出路径时绕过断点（无法定位标准单元）。

## 5. 记录内容（wrapper 依据退出码 + manifest 推导）

断点文件和 manifest 是**两种文件、两个目的**，五段一致：

| | 断点文件（`data/done/...`） | manifest（parquet 旁 `.meta.json`） |
| --- | --- | --- |
| 写入方 | wrapper（所有阶段统一） | Python 写入器（各阶段产物层） |
| 目的 | 流水线协调：完成没有？可重试吗？ | 数据血缘：schema、行数、来源参数、哈希 |
| 生命周期 | 互斥替换（新前缀清除旧变体） | 随 parquet 重写（overwrite） |

wrapper 的推导规则：

1. **前缀**：按第 3 节映射表，`rows` 从 manifest 的 `rows` 字段读取
   （manifest 恒有值——成功、空结果、失败都会落 manifest-only 记录）；
2. **断点路径**：由 manifest 的 `data_path` 推导——`date_key` = `data_path`
   的父目录名，`filename` = `data_path` 的 stem；
3. **记录字段**：manifest 已有的过程字段（`status`/`exit_code`/`rows`/
   `error`/`started_at`/`finished_at`）直接取用；wrapper 只补充自己知道的
   `stage`/`source`/`type`/`manifest`（manifest 相对路径）与调用时刻；
4. **无 manifest 的早期失败**（配置错误、类型不支持等，manifest 路径还没
   解析出来）：wrapper 依据自身调用坐标（source/type/date）定位断点单元，
   记录退出码即可，前缀恒为 `fail.`。

幂等补录（exit 6）：parquet 已存在而断点缺失时，wrapper 校验 manifest 的
`status` 后直接写 `done.`，不改写 manifest 本体。

断点 JSON 示例（字段是 (退出码, manifest) 的推导结果）：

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

## 6. 下游阶段复用

clean / select / derive / load 沿用同一四前缀协议与互斥/判定规则；
`{date_key}` 与各阶段自身的 path_dir 渲染保持同构（clean 段镜像
`data/clean/...`，依此类推）。各阶段的 `done_dir` 配置由其消费方定义
（如 `data/done/clean`），前缀语义不变。
