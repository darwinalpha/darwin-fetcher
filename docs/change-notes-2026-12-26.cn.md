# 变更说明：重试预算封顶、交易日历与 crontab 调度简化（2026-12-26）

> 对应提交：`72efe26` → `a16b2b9` → `c800a84` → `d4f6f7b`（均已推送至 `main`）。
> 影响范围：断点协议、批量日期展开、适配器 `enabled` 配置、生产 crontab 样本。
> 需要团队关注：**部署前请替换 crontab，并留意 yfinance 已全源禁用、hist 时间改到 10:30**。

## 一、解决什么问题

1. **空结果反复重抓，永不收敛**：生产上 `301639.SZ` 每天每轮都被重抓。根因不是重试预算缺失，而是一个 `exists` 死循环——0 行空结果也会写 parquet，重跑时 python 因数据文件已存在抛 `ExistsError(exit 6)`；exit-6 的幂等补录又把同一个 `empty.` 断点原样写回（`count_attempt=0`、时间戳取旧 manifest），导致 `attempts` 永远不增长，上游从未被真正重查。
2. **失败/空结果跨日无限重试**：`fail.` 与 `empty.` 原先按当日计数并隔日重置，缺少跨日累计的总上限。
3. **交易日历选错，非交易日被展开**：`region: global` 的类型（美股日线、全球指数等）落入默认 SSE 日历，圣诞等假日被当成交易日展开；`--skip-non-trading-day` 又是 opt-in，只对显式 `--date` 生效。另外 `yfinance/gold_us_hist` 的 `exchange: "COMEX"` 不是已知日历名，`dates.py` 时区静默回退 `UTC+08:00`，manifest 时区一直是错的。
4. **`enabled` 语义模糊、crontab 冗长**：`enabled` 混杂了"默认是否抓取"与"能否运行"两种含义，导致 crontab 需要 `--source` 长列表和 `--no-types` 打补丁，且有混用 `--cat` 与 `--source/--types` 的命令。

## 二、具体改动

### 1. 重试预算封顶与 exists 死循环修复（`72efe26`、`a16b2b9`）

- `fail.` 与 `empty.` **共享同一份 3 次总尝试预算**，跨日累计、永不按日重置；预算耗尽后单元永久转终态（batch、预过滤、`repair_fetch` 全链路一致），只有显式 `--overwrite` 才重置。上限可用 `DFX_DONE_MAX_ATTEMPTS` 覆盖。
- `scripts/lib/done.sh`：断点记录增加 `attempts` 字段，`is_processed` / `is_processed_fast` 按 `attempts >= 上限` 判终态；幂等补录（如 `done.`）仍 `count_attempt=0`；**exit-6 补录若落成 `empty.` 则消耗 1 次预算**。
- `scripts/fetch_wrapper.sh`：门禁放行但存在旧的 `empty.` / `fail.` 断点时，给内部 python **注入 `--overwrite`**，让重试真正重查上游；断点被保留，预算照常累计。`--run` 通过 `DFX_REPLAY_ATTEMPTS` 继承原计数，避免注入的 `--overwrite` 把计数清零。
- `scripts/utils/check_fetch.py`：`retry_fail` 按累计 `attempts` 过滤，不再带日期条件。

### 2. 交易日历修正（`c800a84`）

- **global 类别使用 `WEEKEND` 伪日历**：仅周六周日休市，展开顺序为最新在前（与 `--limit-outer` 契约一致），不再借用 SSE。实现位于 `scripts/lib/batch.sh` 的四个 python 日历块（`last_trading_day_into` / `is_trading_day_into` / `trading_days_into` / `days_prefetch`），今天锚定 `Asia/Shanghai`。
- **`--skip-non-trading-day` 默认开启**，反向开关为 `--no-skip-non-trading-day`；执行期 gate 经 `calendar_for_exchange_into` 解析日历，未知日历不误杀。
- 明确三条日期路径的分工：
  - `--start/--end` 下 `daily` / `single` 等按交易日展开（`trading_days_in_range`，结构性去除非交易日）；
  - `hist` 保持**区间透传**（成本模型是「区间 × symbol」，不做逐日展开），仅终点按 exchange 日历解析；
  - 显式 `--date` 原样透传，由默认开启的 gate 逐日查交易日（`hist` 除外）。
- **COMEX → NYSE 映射**：CME Globex 整日休市日参照 NYSE/SIFMA、时区同为 `America/New_York`，`yfinance.json` 的 `gold_us_hist` `exchange` 由 `"COMEX"` 改为 `"NYSE"`；一处修复 batch gate、`dates.py` 时区、`request.py` 默认日期三个消费点。新增契约测试 `test_every_matrix_exchange_is_a_known_calendar`，要求矩阵中每个 `exchange` 必须是已知日历。

### 3. `enabled` 语义对齐 crontab（`d4f6f7b`）

- **`enabled: true|false` 现在只回答"是否参与 `--cat` 通配抓取"**，不是"能不能跑"。
- `scripts/lib/batch.sh` 的门控放宽为**显式 `--types` 单显式**即可唤醒 disabled 类型；`--source` 退化为纯源过滤器，不参与 enabled 门控；`--cat` 通配仍只命中 `enabled: true`。CLI 不再二次校验 enabled。
- 于是每条 cron 命令只用一种选择器，二者互斥：`--cat <category>`（不带 `--types`）或 `--types <type>`（不带 `--cat`）。`--no-types`、长 `--source` 列表、`bash` 前缀与 `--root` 一并消除。

**配置变更清单**（活跃矩阵共 72 个 type，其中 22 个 `false`）：

| 配置 | 变更 | 原因 |
|---|---|---|
| `yfinance` | source 级 + 全部 6 个 type → `false` | 生产无 VPN 无法访问 Yahoo；VPN 就绪后再逐项激活，显式 `--types` 仍可单点唤醒 |
| `tickflow/stock_us_hist` | `false` → `true` | 无 VPN 时的美股历史替代源（同步修正过时 help 文案） |
| `ftshare/stock_snapshot` | → `false` | 15:15 / 16:15 独立 cron 行 |
| `tushare/gold_daily`、`ftshare/stock_index_global_single` | → `false` | 08:45 独立 cron 行，也是 15:45/17:45 能简化为纯 `--cat daily,single` 的前提 |
| `baostock/stock_hist_5m` | → `false` | 01:00 独立 cron 行（随 `c800a84` 提交） |

> 语义验证：`--types stock_us_daily` 单独即可同时唤醒 massive + ohlcvault；`--source tickflow --cat hist` 不会唤醒 disabled 的 `stock_hist_1m`。

## 三、最新 crontab 与逐行说明

完整文件见 `cron/fetch.cron.example`（模板中 `#` 为注释状态，部署时取消注释）。共 14 条调度行，未删除任何原有行。

```cron
#5 0 * * * cd /opt/darwin && scripts/utils/rotate_logs.sh >> run/cron/rotate.log 2>&1
#30 2 * * * cd /opt/darwin && scripts/utils/repair_fetch.sh --apply >> run/cron/repair.log 2>&1
#10 3 * * 1-5 cd /opt/darwin && scripts/fetch_batch.sh --cat meta --limit 300 --date "$(date -d "$(date +\%Y-\%m-01) -1 month" +\%F)" --no-skip-non-trading-day >> run/cron/fetch_meta.log 2>&1
#0 1 * * * cd /opt/darwin && scripts/fetch_batch.sh --types stock_hist_5m --last-month --limit 300 >> run/cron/fetch_hist_5m.log 2>&1
#30 10 * * * cd /opt/darwin && scripts/fetch_batch.sh --cat hist --last-month --limit 300 >> run/cron/fetch_hist.log 2>&1
#45 8 * * * cd /opt/darwin && scripts/fetch_batch.sh --types stock_index_global_single,gold_daily --date "$(date -d yesterday +\%F)" >> run/cron/fetch_global_gold.log 2>&1
#0 10 * * * cd /opt/darwin && scripts/fetch_batch.sh --types stock_us_daily --date "$(date -d yesterday +\%F)" >> run/cron/fetch_daily_us.log 2>&1
#15 15 * * 1-5 cd /opt/darwin && scripts/fetch_batch.sh --types stock_snapshot --date "$(date +\%F)" >> run/cron/fetch_snapshot_cn.log 2>&1
#15 16 * * 1-5 cd /opt/darwin && scripts/fetch_batch.sh --types stock_snapshot --date "$(date +\%F)" >> run/cron/fetch_snapshot_cn.log 2>&1
#45 15 * * 1-5 cd /opt/darwin && scripts/fetch_batch.sh --cat daily,single --date "$(date +\%F)" >> run/cron/fetch_daily_cn.log 2>&1
#45 17 * * 1-5 cd /opt/darwin && scripts/fetch_batch.sh --cat daily,single --date "$(date +\%F)" >> run/cron/fetch_daily_cn.log 2>&1
#45 16 * * 1-5 cd /opt/darwin && scripts/fetch_batch.sh --types stock_hk_daily --date "$(date +\%F)" >> run/cron/fetch_daily_hk.log 2>&1
#45 18 * * 1-5 cd /opt/darwin && scripts/fetch_batch.sh --types stock_hk_daily --date "$(date +\%F)" >> run/cron/fetch_daily_hk.log 2>&1
30 4 * * 0 cd /opt/darwin && .venv/bin/python -m pip install --no-cache-dir --upgrade --index-url "${PIP_INDEX_URL:-https://mirrors.tencent.com/pypi/simple/}" exchange_calendars >> run/cron/upgrade_exchange_calendars.log 2>&1
```

| 时刻 | 命令要点 | 实际生效范围 / 说明 |
|---|---|---|
| 00:05 | `rotate_logs.sh` | 日志轮转（维护行未变） |
| 02:30 | `repair_fetch.sh --apply` | 对账补 backfill / 重放预算内 `fail.`（维护行未变） |
| **周一~周五 03:10** | `--cat meta --limit 300 --date 上月1日 --no-skip-non-trading-day` | finzdata 的 2 个启用 meta 类型；每月换目录、月内每天推进 300/type，interval=2 控速 |
| 01:00 | `--types stock_hist_5m --last-month --limit 300` | baostock 分钟线，`enabled:false` 靠显式点名 |
| **10:30**（原 02:30） | `--cat hist --last-month --limit 300`（原 `--limit 50`） | 10:00 后美股数据就绪；覆盖 28 个启用 hist 类型，含 tickflow `stock_us_hist`、不含 yfinance |
| 08:45 | `--types stock_index_global_single,gold_daily`（取昨天） | ftshare 全球指数 + tushare 上海金 |
| 10:00 | `--types stock_us_daily`（取昨天） | massive + ohlcvault 美股日线，符合 23/5 新规；两源均 disabled |
| 15:15 / **16:15** | `--types stock_snapshot` | 快照双抓（新增 16:15 第二抓，+1h），第二抓靠断点协议补全 |
| 15:45 / 17:45 | `--cat daily,single` | **本次最大简化**：去掉 5 个 `--source` 与 `--no-types stock_snapshot`；仅 A 股 20 个启用 daily/single 类型进入，US/HK/global/snapshot/yfinance 全被 `enabled:false` 挡住 |
| 16:45 / 18:45 | `--types stock_hk_daily` | ohlcvault 港股日线双抓（HKEX 日历） |
| 周日 04:30 | `pip install --upgrade exchange_calendars` | 唯一未注释的主动维护行，运行期日历补丁 |

## 四、部署与运维注意事项

- **替换 crontab 后无需 `--root`**：`cd /opt/darwin &&` 已设定工作目录，batch 自动给内部 wrapper 传 `--root`；脚本均有 `+x`，无需 `bash` 前缀。crontab 中 `%` 必须写成 `\%`。
- **hist 从 02:30 改到 10:30**：目的是让美股 hist（tickflow / massive）在美股 10:00 数据完整之后再跑；`--limit` 从 50 提到 300。
- **yfinance 全禁用**：即使 `--cat` 或 `--cat hist` 也不会触及 yfinance；VPN 就绪后可先恢复个别 type 的 `enabled: true`，或直接用 `--types <type>` 单点验证。
- **重试行为变化**：`empty.` 现在跨日累计最多 3 次（且每次真正重查上游），耗尽后永久终态；若需强制重抓用 `--overwrite`。`DONE` 契约详见 `docs/done-contract.cn.md`。
- **生产时钟**：此前发现生产日志 `finished_at_utc` 与真实时间相差约 2 小时，建议顺手检查容器 NTP 校准。

## 五、改动文件与验证

- **核心代码**：`scripts/lib/done.sh`、`scripts/fetch_wrapper.sh`、`scripts/lib/batch.sh`、`scripts/fetch_batch.sh`、`scripts/utils/check_fetch.py`、`scripts/utils/repair_fetch.sh`
- **配置**：`src/darwin_fetcher/config/adapters/{yfinance,tickflow,ftshare,tushare,baostock}.json`
- **调度**：`cron/fetch.cron.example`
- **测试**：`tests/integration/test_scripts.py`、`tests/unit/test_config.py`、`tests/unit/test_check_fetch.py`
- **文档**：`docs/HANDOFF.md`（§25–§29）、`docs/done-contract*.md`、`docs/batch-guide*.md`、`docs/adapters.md`、`docs/change-notes-2026-12-23.cn.md`

验证结果：

- 单元测试 + 脚本集成测试：**556 passed, 1 skipped**（提交 `d4f6f7b` 前）；配置契约单测 39 passed。
- 用 `scripts/fetch_batch.sh --print-tasks` 逐条核对改写后的 cron 命令：生效 `(source, type)` 集合与预期一致，`--cat daily,single` 不含 snapshot/global/gold/US/HK/yfinance，`--cat hist` 含 tickflow `stock_us_hist` 且不含 yfinance。

## 补充：16:50 生产日志复查（2026-12-26）

`--cat daily,single --date 2026-12-16 --test /tmp/cron` 的 41 单元中 40 done、1 fail、2 config_skip。两项收敛修复：

- **`tushare/stock_index_basic_daily` exit=1**：`index_dailybasic` 的 `kwargs` 为空导致无参调用（该接口要求 `trade_date` 或 `ts_code`），补为 `{"trade_date": "{date_c}"}`；新增回归测试 `test_tushare_index_dailybasic_renders_trade_date`。
- **`zzshare/stock_finance_pit_daily`、`stock_plate_rank_daily` 的 `config_skip=2`**：需要 `--finance-table` / `--plate-type`，batch 无法供给，改为 `enabled: false`、仅经 `fetch_wrapper.sh` 显式带参运行。配置契约测试 `test_every_enabled_type_is_batch_expandable` 收紧为禁止 enabled 类型含未供给的 `cli_args`（取消 `MANUAL_ONLY_TYPES` 白名单豁免），`--cat` 不再产生 `config_skip`；`docs/batch-guide*.md` §4 同步。

## 补充：节流归属回归 python 与 finzdata 配额（2026-12-27）

- **修复的 bug**：`rate_limit.interval` 在 `--cat` 行静默失效。shell 原先把 interval 预解析到 `type_interval.tsv`，但输入只含显式 `--types`；`--cat meta` / `--cat hist` 不带 `--types`，得到空表、实际 0 间隔，导致 finzdata 单 key 每日 1000 次配额有被 11,220 次 meta 请求打爆的风险。
- **两层节流（python 侧，互不叠加）**：
  - `rate_limit.interval`（秒）：同一 source **两个抓取单元之间**的间隔，`fetcher.run_fetch` 按上次 collect 结束时间计时；常驻 worker 精确控间隔，单次调用与 `--no-worker` 同样受控；`--sleep SEC` 显式覆盖（`0` 关闭），链路 batch → wrapper → python CLI / worker payload 第 14 字段。
  - `rate_limit.page_interval`（秒，默认 0）：**一个单元内分页调用之间**的间隔，映射到 `RateLimitPolicy.interval_ms`，默认关闭、按需给特定源配置。
- **finzdata 与 cron**：`finzdata.json` `interval` 0 → 2；meta 行改为周一~周五 03:10，`--limit 300 --date "$(date -d "$(date +\%Y-\%m-01) -1 month" +\%F)" --no-skip-non-trading-day`。每月切换「上月 1 日」目录、月内渐进抓满（每 type 5610 个 ÷ 300 ≈ 19 个工作日）；每 type 每天 600 次，与周六 hist 的 600 次错开，单 key 1000 次/日留 400 次给 `repair_fetch` 重放。详见 `docs/HANDOFF.md` §30、`docs/batch-guide.cn.md` §6。
