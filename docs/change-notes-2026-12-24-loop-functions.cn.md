# 变更说明：loop 值接入 darwin-handler，baostock 排除北交所（2026-12-24）

## 解决什么问题

baostock 不支持北交所（`bj.*` / `.BJ`）。配置文件 `baostock.json` 里早已声明
`"loop": "loop_symbols_from_stock_code_no_bj"`，但批量展开符号时只按 loop 名中是否
含 `etf` / `index` 猜测要取哪类清单，`_no_bj` 从未生效。结果 `baostock` 的
`stock_hist` / `stock_adj_hist` / `stock_hist_5m` 在 `--symbols auto` 下会把 360 只
`.BJ` 股票也展开为单元，白耗每次 6 秒限流与失败重试，并污染 done / 统计。

同时，原本靠 loop 名字符串猜测类型的做法不可扩展：每新增一种展开策略，都要改
`batch.sh` 的 `case`。

## 如何解决

引入独立共享库 `darwin-handler`（PyPI `darwin-handler==0.1.0`，仓库
`https://github.com/darwinalpha/darwin-handler`），让 loop 值成为**函数引用**，
由该库统一做解析与调用，而不是在 fetcher 里再建一套专用注册表：

- 统一契约 `fn(params, ctx) -> output`；handler 自己保证输出正确，库不校验形状。
- `loop` 支持三种引用：注册短名（如 `loop_symbols_from_stock_code_no_bj`）、
  完整 handler ID（`darwin_fetcher.loops::<name>`）、外部延迟导入
  （`module:function`）。留空则分发默认 auto 股票清单。
- `params` 携带惰性默认 auto 展开（`AutoSymbols`），`ctx` 携带
  `{"stage": "fetch", "hook": "fetch.loop", "region": ...}`。过滤型 handler 消费
  auto；指数 / ETF / 全球指数 handler 直接按 ctx 取自己的 universe，不会额外加载股票清单。
- 内置 6 个 handler 均为普通函数 + `@handler` 声明，显式注册到
  `darwin_handler.Registry`。`darwin-handler` 的 pipeline / notify / hook 机制可在
  后续阶段接入 clean middleware 与 action，无需更换底座。

## 执行逻辑图

```text
config/adapters/*.json  ("loop": "<handler ref>")
        │
        ▼
config.load_config()
  └─ validate_loop_names()
       └─ darwin_handler.resolve(ref, LOOP_REGISTRY)   # 短名/ID 即时校验；module:function 延迟
        │
        ▼
scripts/fetch_batch.sh → dfx::batch::items → dfx::batch::load_symbols
        │
        ├─ --symbols FILE / LIST → 直接输出，绕过 loop handler
        └─ --symbols auto → dfx::py - <region> <loop_ref>
                │
                ▼
        darwin_fetcher.loops.resolve_symbols(loop, region)
          └─ darwin_handler.dispatch(ref, {"auto": AutoSymbols(region)},
                                    {"stage": "fetch", "hook": "fetch.loop", "region": region},
                                    registry=LOOP_REGISTRY)
                │
                ├─ loop_symbols_from_stock_code        → auto 全量
                ├─ loop_symbols_from_stock_code_no_bj  → auto 去掉 .BJ / exchange==BJ
                ├─ loop_index_code / loop_global_index_code / loop_symbols_from_etf_code
                │                                      → 各自 universe
                └─ module:function                     → 外部自定义 handler
                │
                ▼
        stdout 逐行 symbol → B5 done 预过滤 → 有效 jobs / 任务计数 / SUMMARY
```

过滤发生在 B5 预过滤和任务计数之前：被过滤掉的 BJ 不进入任务列表、不计入
total/SUMMARY，也不产生 manifest 或 checkpoint。显式 `--symbols` 名单仍不被过滤，
与旧语义一致（人工点名由调用方负责）。

## 改动文件

- `pyproject.toml` / `uv.lock`：新增 `darwin-handler>=0.1.0,<0.2`。
- `src/darwin_fetcher/loops.py`（新增）：loop handler 与 `resolve_symbols`。
- `src/darwin_fetcher/config.py`：`validate_loop_names()`。
- `scripts/lib/batch.sh`：删除 `symbol_type_for_loop`，`load_symbols` 改调 `resolve_symbols`。
- `scripts/fetch_batch.sh`：自动解析失败的提示补充 loop handler。
- `tests/unit/test_loops.py`（新增）、`tests/unit/test_config.py`、
  `tests/integration/test_scripts.py`、`tests/integration/test_fetch_batch_fixes.py`。
- `docs/batch-guide*.md`、`docs/project-structure*.md`、`docs/HANDOFF.md`。

## 验证

- 真实符号缓存（2026-12-22 快照）：`cn/stock` 5930 个，其中 `.BJ` 360 个；
  `loop_symbols_from_stock_code_no_bj` 输出 5570 个、0 个 `.BJ`；指数 28 个中无 `.BJ`。
- 单测/集成测试与导入成本约束：`test_loops.py`、`test_config.py`、
  `test_import_cost.py`、`test_scripts.py`、`test_fetch_batch_fixes.py` 全绿。

---

## 补充：生产容器测试后的符号口径与 loop 继承修正

生产容器 `--cat hist --last-month --limit 2` 的 20 条异常中，除 4 条正常空结果
（无复权/停牌事件）与 1 条 `yfinance/gold_us_hist` 网络问题外，其余 15 条由
`.US` 未剥离和 loop 继承错误引起。本次修正：

1. **通用去后缀 handler**：`loop_strip_region_suffix` 按 region 去后缀
   （`us: .US`、`hk: .HK`，可用 `strip_suffix` 覆盖），美股 3 源 10 个类型接入。
   港股经核对 OHLCVault / TickFlow / clean 契约均要求 `.HK`，**不接入**去后缀。
2. **clean 补回 `.US`**：`cleaner.<source>.clean.types.<ft>.symbol_suffix = ".US"`
   经 `config.clean_symbol_suffix` → `middleware_overrides` → `unit_fill_symbol`
   在 order=16 幂等补回，保证 clean 输出 `A.US`；`GC=F` 不补。
3. **`loop: ""`**：`zzshare/stock_sentiment_hist`、`tushare/gold_hist`、
   `tushare/stock_market_hist` 去掉 symbol 维度；`tushare/stock_index_basic_hist`
   因上游要求 `trade_date` 或 `ts_code` 改用 `loop_index_code`。
4. **`SUSPICIOUS-EMPTY` 标记**：常驻 worker 0 行时写 `DFX_SUSPICIOUS_EMPTY_MARKER`，
   batch 汇总不再漏计。
