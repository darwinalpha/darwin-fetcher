# 三层批量链路使用指南（fetch 三层）

> shell 编排 → wrapper 断点/重试 → python 单任务。权威断点契约见
> [done-contract.cn.md](done-contract.cn.md)；决策记录见 `docs/HANDOFF.md`
> 第 10 节（D12/D16/D19/D20）。英文版：[batch-guide.md](batch-guide.md)。

## 1. 三层职责

```
fetch_batch.sh        编排层：类型×日期×(symbol) 展开成单元，并行跑 wrapper，汇总统计
  └─ fetch_wrapper.sh wrapper 层：断点判定/写入（唯一写入方），调用 python CLI
       └─ darwin-fetch python 层：单任务采集 → parquet + manifest → 退出码（无状态，不碰 data/done）
```

| 层 | 职责 | 不做什么 |
|---|---|---|
| 编排 `scripts/fetch_batch.sh` | 交易日展开（darwin-calendar）、symbol 清单（darwin-symbols）、并行节流、结果聚合 | 不读写断点内容、不懂 manifest |
| wrapper `scripts/fetch_wrapper.sh` | 断点四前缀判定与写入（互斥）、exit 6 幂等补录、调用 python | 不做循环/并发、不懂采集 |
| python `darwin-fetch` | 认证、限流、采集、落盘 parquet+manifest | 不读不写 `data/done`（D19） |

## 2. 快速上手

```bash
# 单单元（调试用）：日线截面
bash scripts/fetch_wrapper.sh --source baostock --type stock_daily --date 2026-11-27 --root /data

# 单单元：hist 类型（按 symbol + 区间）
bash scripts/fetch_wrapper.sh --source tushare --type stock_hist \
    --symbol 600000.SH --start-date 2026-01-01 --end-date 2026-01-31 --root /data

# 批量：跨区域截面类型（按交易日展开，非交易日自动空转）
bash scripts/fetch_batch.sh --source ftshare --types stock_snapshot \
    --start 2026-11-25 --end 2026-11-27 --jobs 6 --root /data

# 批量：hist 类型（--symbols auto 从 darwin-symbols 取清单）
bash scripts/fetch_batch.sh --source tushare --types stock_hist,stock_adj_hist \
    --start 2026-12-01 --end 2026-12-31 --symbols auto --jobs 4 --root /data
```

环境变量：`DARWIN_FETCHER_PYTHON`（解释器）、`DARWIN_FETCHER_BIN`
（CLI 调用方式，默认自动找 `darwin-fetch`，回退 `python -m darwin_fetcher.cli`）、
`DARWIN_FETCHER_DONE_DIR`（默认 `data/done/fetch`）、`DARWIN_FETCHER_JOBS`、
`DARWIN_FETCHER_CALENDAR`。

## 3. 单元展开规则（编排层）

| 类型 category | 单元粒度 | 日期来源 | symbol 来源 |
|---|---|---|---|
| `daily` / `meta`（截面） | 1 类型 × 1 交易日 | `trading_days_in_range(start, end, calendar)` | 不需要 |
| `hist` / `single`（loop 型，配置带 `loop` 键） | 1 类型 × 1 symbol（整个区间一次调用） | `--start/--end` 原样传入 | `--symbols auto`（darwin-symbols，region 按 type 名前缀 cn/hk/us 推导）/ 文件 / 逗号清单 |

disabled 类型自动跳过（`SKIP-TYPE`），周末节假日无单元直接 `nothing to do`。

## 4. wrapper 的断点判定与写入（D19 契约的实现）

1. **路径解析**：wrapper 调 `darwin-fetch --resolve-paths`（TSV：data_path、
   manifest_path、date_key、filename）——路径模板只在 python 一处定义；
2. **入口门**：`done./empty./skip.` 任一存在 → 直接返回 exit 6（`processed`）；
   `--overwrite` 先清单元全部断点再抓；
3. **调用 python**：透传退出码；`started_at/finished_at` 由 wrapper 记录；
4. **写断点 = (退出码, manifest) 的纯函数**：
   - 0 + rows>0 → `done.`；0 + rows=0 → `empty.`（rows 读 manifest）；
   - 5 → `skip.`；1/2/3/4/7/未知 → `fail.`；130 → 不写；
   - **exit 6**：校验 manifest `status` 为 success/empty → 补录 `done.`
     （幂等重建），否则告警不写；
   - 记录字段：`stage/unit/source/type/exit_code/status/rows/error/started_at/
     finished_at/manifest`——rows/status/error 取自 manifest，`manifest`
     存相对路径引用；
5. **最后一行 stdout** 是机器可读汇总：`WRAPPER_RESULT\t<exit>\t<prefix>\t<unit>`。

## 5. 定时调度（D16 双抓）

见 `cron/fetch.cron.example`：daily/snapshot 每天两抓——闭市后尽早一次，
一小时后复核一次。第二抓依赖断点协议：`done.` 跳过、`fail.`/无断点重试、
`empty.` 重抓（防误判空数据）。日历用 `DARWIN_FETCHER_CALENDAR`（SSE/XNYS/XHKG）。

## 6. 故障排查

- **重跑失败单元**：直接重跑 batch 即可，`fail.` 单元自动重试；要强制重抓加 `--overwrite`；
- **重建 done 目录**：删掉 `data/done/fetch` 后重跑一遍 batch——所有单元经
  exit 6 幂等补录按 manifest 逐字节重建；
- **单单元卡死**：wrapper 不安装 trap，Ctrl-C 时 python 返回 130，wrapper 不写断点；
- **batch 输出**：wrapper 的完整输出按单元存于临时目录（运行结束后删除），
  失败单元的 stderr 由编排层以 `FAIL <unit>` 转述；调试时可单独运行 wrapper。
