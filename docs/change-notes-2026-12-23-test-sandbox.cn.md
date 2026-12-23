# 变更说明：`--test DIR` 完全隔离模式

> 范围：13 个 shell 脚本 + 1 个新增集成测试文件 + 1 份变更说明
> 验证：全量 `pytest` → **611 passed, 14 warnings**；`bash -n` 全通过；`git diff --check` 通过；专项测试 4 passed；冒烟验证生产 `run/`、`data/` 无新增文件（44290 → 44290）。

---

## 一、一句话总结

给所有流水线入口脚本增加 `--test DIR` 参数：**一次指定，把数据、日志、队列、锁、worker 状态全部重定向到 DIR 下**，同时保留真实 worker 链路——用于 cron 上生产前的“真实场景、隔离环境”演练。

---

## 二、用法

```bash
# 任意入口脚本都支持：
scripts/fetch_batch.sh --test /tmp/test --source baostock --types stock_daily --date 2026-12-22
scripts/clean_batch.sh  --test /tmp/test ...
scripts/utils/repair_fetch.sh --test /tmp/test ...
```

覆盖的入口脚本（13 个）：

- `fetch_batch.sh` / `fetch_wrapper.sh`
- `clean_batch.sh` / `clean_wrapper.sh`
- `select_batch.sh` / `select_wrapper.sh`
- `derive_batch.sh` / `derive_wrapper.sh`
- `utils/clean_consumer.sh` / `utils/clean_event_consumer.sh`
- `utils/repair_fetch.sh` / `utils/rotate_logs.sh`

---

## 三、行为规则

1. **完全隔离**：`--test DIR` 同时设置 `ROOT=DIR` 与 `DFX_RUN_DIR=DIR/run`，并显式导出以下路径（全部落在 DIR 下）：
   - 数据：`DFX_DATA_DIR`、`DFX_DONE_ROOT`、`DFX_FETCH_BASE_DIR`、`DFX_DONE_DIR`、`DFX_CLEAN_BASE_DIR`、`DFX_CLEAN_DONE_DIR`、`DFX_SELECT_BASE_DIR`、`DFX_SELECT_DONE_DIR`、`DFX_CACHE_BASE_DIR`、`DFX_DERIVE_DONE_DIR`
   - 运行：`DFX_LOG_DIR`、`DFX_RUN_TMP`、`DFX_EVENT_QUEUE_DIR`、`DFX_LOCK_DIR`、`DFX_WORKER_DIR`
   - 兼容别名：`CLEAN_BASE_DIR`、`CACHE_BASE_DIR`
2. **与 `--root` 互斥**：同时传入报错退出（exit 2）。
3. **防呆**：DIR 不能位于项目目录内（避免污染生产 checkout），否则报错退出。
4. **保留 worker**：不做 `--no-worker` 降级；worker 状态目录随 `DFX_WORKER_DIR` 一并隔离，真实链路照常运行。
5. **日志 pin 清理**：进入 sandbox 时 `unset DFX_LOG_FILE / DARWIN_SH_LOG_FILE / DARWIN_SH_LOG_DIR`，避免上一次运行的日志文件句柄把日志写回生产位置。
6. **consumer 队列默认值**：`clean_consumer.sh` / `clean_event_consumer.sh` 在 `--test` 下若未显式传 `--queue`，自动使用 sandbox 的 `DFX_EVENT_QUEUE_DIR`。

---

## 四、实现要点

- `scripts/lib/common.sh` 新增两个辅助函数：
  - `dfx::test::root <dir>`：校验并归一化 DIR，拒绝项目内路径，输出原生绝对路径。
  - `dfx::test::export_env <dir>`：导出全部隔离路径变量。
- 调用时机严格为 **source common.sh 之后、`dfx::config::load_paths` 之前**：`load_paths` 会保留预先导出的 run 系变量（keep 列表），并按 `ROOT=DIR` 重算 data 系路径，两者都落在 sandbox 内。
- 嵌套调用无需额外处理：batch 以 `--test DIR` 启动后，内部 wrapper/consumer 走 `--root DIR`，并继承已 export 的隔离路径与 `DFX_CONFIG_PATHS_LOADED=1`，不会重算回生产路径。

---

## 五、验证结果

- `tests/integration/test_test_sandbox.py`（新增）：4 passed
  - 路径导出全部落在 sandbox 且 queue/worker 子路径正确
  - `--test` 与 `--root` 互斥
  - 项目内目录防呆
  - `--print-tasks` 不触碰生产 `run/`
- 冒烟（stub CLI，`--test /tmp/dfx-smoke-sandbox --source baostock --types stock_daily --date 2026-12-22`）：
  - sandbox 下生成 `data/done/fetch`、`data/raw`、`run/logs`、`run/queue`
  - 生产 `run/`、`data/` 文件数保持不变（44290 → 44290），近 10 分钟无新增
- 全量 `pytest -q --basetemp=.pytest-basetemp`：**611 passed, 14 warnings**（19 分钟）；`bash -n` 13 个脚本零语法错误；`git diff --check` 无空白错误。
- 修复过程中发现并修正：批量改写脚本时遗留的 CRLF 换行符违反仓库契约测试；专项测试改用项目外临时目录，避免 `--basetemp` 指向项目内时触发防呆校验。

---

## 六、注意事项

- `--test` 会消耗真实 API 额度（除非 stub），建议配合 `--limit` / `--date` 小范围试跑。
- DIR 建议放在 `/tmp` 等项目外路径；不要把 sandbox 建在项目目录内。
- 不要把 `--root` 与 `--test` 同时传给同一个脚本；内部 wrapper 由 batch 自动传 `--root`，无需手动加。
- **测试命令零外部环境变量**：`DFX_PROJECT_DIR` 由脚本路径推算，Python 解释器优先自动探测项目 `.venv`（`bin/python` 或 `Scripts/python.exe`），生产容器无 `.venv` 时退回 PATH。因此 `--test DIR` 独自完成全部隔离，不需要在外部设置 `PATH`、`DFX_RUN_DIR` 或 `DARWIN_FETCHER_PYTHON`。显式设置 `DARWIN_FETCHER_PYTHON` 仍优先（容器里指向系统 Python 的场景）。
