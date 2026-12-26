# 变更说明：cron 时刻表重构与 `yfinance/stock_us_daily` 下线

> 提交：`1fa8e6c`（`4d1b14e..1fa8e6c`，已推送 `origin/main`）
> 范围：26 个文件，+231 / -279
> 验证：离线全量 `pytest -m "not live"` → 605 passed, 1 deselected；`bash -n` 与 `git diff --check` 通过

---

## 一、一句话总结

围绕“**按市场分时抓取、disabled 只在显式点名时放行、彻底下线伪截面 `yfinance/stock_us_daily`**”完成一轮整理：cron 时刻表重排、US 快照改真日期归档、删除 yfinance 截面源及相关清洗中间件，并顺带修了一个 Git Bash 下 `clean_wrapper` 路径解析导致 `wrapper exit 2` 的问题。

---

## 二、行为变化（需团队知晓）

### 1. `enabled: false` 单层门控（重要）

- **规则**（2026-12-26 起简化为仅 `--types` 显式点名即可放行，`--source` 只作源过滤）：disabled 类型默认跳过；仅当 `--source` 与 `--types` 同时显式点名时才放行。只给其一、或走 `--cat`，仍然跳过。
- **实现**：`scripts/lib/batch.sh` 的 `dfx::batch::expand()` 是唯一门控；`src/darwin_fetcher/actions/load_type_params.py` 不再二次校验 `enabled`，也不再有 `DFX_ALLOW_DISABLED_TYPE` 环境变量或 `--allow-disabled` 参数。
- **受影响调用方**：`scripts/utils/migrate_old_data.py` 去掉了环境变量注入（已无必要）。

### 2. US/HK 日线原始类型改为 disabled

以下类型在配置中 `enabled: false`，cron 用显式 `--source + --types` 放行：

- `massive/stock_us_daily`
- `ohlcvault/stock_us_daily`
- `ohlcvault/stock_hk_daily`

`hist` 类型保持 `enabled: true`。

### 3. US 四个公司快照改为按显式 `--date` 归档（`datex_c` → `date_c`）

- `finzdata/stock_us_profile`、`finzdata/stock_us_fundamentals`
- `yfinance/stock_us_info`、`yfinance/stock_us_financials`

`cli_args` 统一为 `["date", "symbol"]`，路径 `{source}/{type}/{date_c}/{symbol}.parquet`（每月 1 日跑一次，目录落在当月 1 日）。对应 `clean.d/stk_us_{profile,fundamentals,financials}.json` 的 help 文案同步更新。

### 4. 删除 `yfinance/stock_us_daily`（方案 A）

- 配置：`adapters/yfinance.json` 删除该类型块
- 清洗：`cleaners/yfinance.json` 删除 `stock_us_daily` 映射
- 中间件：删除 `yfinance_flatten_columns`（仅服务 MultiIndex 截面），`middlewares/__init__.py` 的 `SOURCE_MIDDLEWARES` 与 `READ_ALL_SOURCES` 同步清理（`READ_ALL_SOURCES` 现为空元组）
- 原因：Yahoo Finance 无全市场截面端点，`yf.download(tickers)` 实际是逗号分隔篮子伪截面且无 `loop`，在 `fetch_batch.sh` 中恒被 `SKIP-TYPE` 跳过；真实美股全市场截面由 `massive`（`grouped`）与 `ohlcvault`（`cross_section`）承担
- 文档：`README.md` / `README.cn.md` / `docs/batch-guide*.md` 同步移除相关条目

---

## 三、cron 时刻表（`cron/fetch.cron.example`，北京时间）

| 时间 | 任务 | 说明 |
| --- | --- | --- |
| 00:05 | `rotate_logs.sh` | 日志轮转（默认注释） |
| 01:00 | `baostock/stock_hist_5m --last-month --limit 300` | 分钟线重要数据，独立一行 |
| 02:30 | `repair_fetch.sh --apply` | 对账修复（默认注释） |
| 02:30 | `--cat hist --last-month --limit 50` | 历史补漏，按源分组 |
| 08:45 | `ftshare,tushare` 的 `stock_index_global_single,gold_daily` | 盘前全球指数 + 黄金，`--date 昨天` |
| 10:00 | `massive,ohlcvault` `--types stock_us_daily --date 昨天` | 美股 23/5 新规：OHLC 取 9:30–16:00 ET，Volume 取前日 21:00 至当日 20:00，北京 10:00 数据已就绪 |
| 每月 1 日 04:00 | `yfinance --types stock_us_info,stock_us_financials --date 当月1日 --symbols auto --limit-inner 300` | 公司快照月度归档 |
| 15:15 | `ftshare --types stock_snapshot` | A 股快照独立一行 |
| 15:45 / 17:45 | A 股源 `--cat daily,single --no-types stock_snapshot` | 双抓（首抓 + 2h 复核） |
| 16:45 / 18:45 | `ohlcvault --types stock_hk_daily` | 港股双抓 |
| 每周六 03:10 | `--cat meta` | 元数据全量（默认注释） |
| 每周日 04:30 | `pip install --upgrade exchange_calendars` | 运行期日历升级 |

---

## 四、Bug 修复

**`scripts/clean_wrapper.sh`：`--fetch-done` 相对路径解析**

在 Git Bash 下，消费端传的 `done_path` 可能是相对项目根或相对 `--root` 的写法，而 `ROOT` 为 Windows 原生形式（`C:/...`）、cwd 为 POSIX 形式（`/c/...`），此前只尝试 cwd 与 `$ROOT/$FETCH_DONE`，导致找不到 done 记录并返回 `wrapper exit 2`。现按顺序尝试：cwd → `$ROOT/` → `$DFX_PROJECT_DIR/` → `dfx::path::posix "$ROOT"/`。提交前 `test_clean_consumer.py` 中 2 项端到端用例在 HEAD 上也复现该失败，修复后 10 项全过。

---

## 五、测试与文档同步

- 测试：`tests/unit/{test_config,test_cleaner,test_request,test_writer,test_load_type_params}.py`、`tests/integration/{test_scripts,test_fetch_pipeline}.py` 同步更新（`yfinance/stock_us_daily` 改用 `massive/stock_us_daily`；`SKIP-TYPE` 用例改测 `ftshare/stock_em_board_members_meta`；新增 disabled 显式放行/缺一跳过的回归用例）
- 文档：`README.md`、`README.cn.md`、`docs/batch-guide.md`、`docs/batch-guide.cn.md`

---

## 六、行动项（给团队）

1. 生产机更新代码后，按新模板更新 crontab（注意 `%` 转义为 `\%`）。
2. 若仍有脚本调用 `yfinance/stock_us_daily`，请改走 `massive` / `ohlcvault` 的 `stock_us_daily`。
3. 若自定义脚本依赖 `DFX_ALLOW_DISABLED_TYPE` 或 `--allow-disabled`，该门控已移除；直接跑 CLI 不再需要任何 opt-in。
