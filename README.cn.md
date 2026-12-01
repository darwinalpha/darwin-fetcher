# darwin-fetcher

[English](https://github.com/darwinalpha/darwin-fetcher/blob/main/README.md)

基于库的独立采集应用。数据流与契约参考 `darwin-fetch`，以 PyPI 上已发布的 `darwin-*` 包为依赖，保留数据契约（原始 parquet + manifest）。

> **状态：第 3 步 —— 已为 4 个数据源配置单任务采集（baostock 10 + Massive 3 + FinzData 4 + yfinance 6 种类型），全部启用类型已通过真实下载冒烟。shell 批量层尚未开始。**
> 见[项目结构与决策](docs/project-structure.cn.md)、[开发计划](docs/development-plan.cn.md)、[参考实现梳理](docs/darwin-fetch-walkthrough.cn.md)与
> [baostock stock_daily 实现设计](docs/baostock-stock-daily-design.cn.md)（当前讨论稿）。

---

## 范围

| 范围内 | 范围外 |
| --- | --- |
| 单任务 CLI 入口（`darwin-fetch`） | 清洗 / 合并 / 入库阶段 |
| 配置驱动的类型注册表（78 种类型） | 数据库模型 / 迁移 |
| 渲染配置 → 跳过判断 → 采集 → 写原始数据 + manifest | 下游阶段的调度 |
| 批量编排（三层循环、断点、重试、锁） | 为其他项目写配置文件 |
| 两层共享的退出码协议 |  |

清洗与合并阶段已分别发布为 `darwin-cleaner` 与 `darwin-merger`；入库阶段不在本应用范围内。

---

## 架构一览

```
darwin-fetcher（本项目）
├── 第 1 层：fetch.py —— 渲染配置、跳过判断、调 collector、写原始数据 + manifest
│   ├── darwin-collector   SDK 调用、重试/限流/分页、类型化异常
│   ├── darwin-cli         CLI 解析、动态参数、action
│   ├── darwin-config      分层配置
│   └── darwin-logger      日志
└── 第 2 层：fetch_batch.sh —— 数据源并行、三层循环、断点
    └── darwin-shell       调度、锁、文件操作、JSON、通知
```

> `darwin-common`（参考实现使用）**未发布到 PyPI**；其能力由 `darwin-config` / `darwin-cli` / `darwin-logger` 加一个本地薄 parquet 写入器替代。

---

## 当前用法（第 3 步）

```bash
# 所有 CLI 参数统一使用连字符（如 --list-types、--dry-run）。

# 列出某数据源支持的类型
darwin-fetch --source baostock --list-types

# 一次真实抓取：某日全 A 股日 K
darwin-fetch --source baostock --type stock_daily --date 2026-11-27 --root /path/to/project

# 历史类型使用 --symbol / --start-date / --end-date（由调用方逐 symbol 跑）
darwin-fetch --source baostock --type stock_hist --symbol 600000.SH \
  --start-date 2026-01-01 --end-date 2026-01-31 --root /path/to/project

# 空跑：不调 SDK、不写磁盘（注意 collector 仍会登录）
darwin-fetch --source baostock --type stock_daily --date 2026-11-27 --dry-run

# 在 clone 的仓库中免安装运行
python -m darwin_fetcher.cli --source baostock --type stock_daily --date 2026-11-27

# Massive：一次调用取某日全市场原始日线 OHLCV
darwin-fetch --source massive --type stock_us_daily --date 2026-11-27 --root /path/to/project

# FinzData：逐 symbol 抓取含分红+拆股复权价
darwin-fetch --source finzdata --type stock_us_adj_daily --symbol AAPL \
  --start-date 2025-12-01 --end-date 2025-12-05 --root /path/to/project

# yfinance：多标的单日截面（股票+ETF，逗号分隔）
darwin-fetch --source yfinance --type stock_us_daily --symbol "AAPL,MSFT,SPY,QQQ" \
  --date 2026-11-27 --root /path/to/project
```

日频产物：`<root>/data/raw/baostock/<type>/<YYYYMMDD>/<YYYYMMDD>.parquet`。
历史产物：`<root>/data/raw/baostock/<type>/<起>-<止>/<symbol>.parquet`。
每个 parquet 旁有 `<parquet>.meta.json` manifest（扁平字段 + `schema_version`）。

### 数据源与类型

- **baostock**（10 种；`stock_calendar` 暂缓，由 `darwin-calendar` 提供）：
  `stock_daily`、`stock_adj_daily`、`stock_hist`、`stock_adj_hist`、`stock_index_hist`、
  `stock_index_single`、`stock_code_meta`、`etf_daily`、`stock_hist_5m`（禁用）、
  `stock_single_5m`（禁用）。
- **massive**（3 种；一次调用取全市场原始日线）：
  `stock_us_daily`（grouped，一次取全市场）、`stock_us_hist`（逐 symbol，`adjusted=false`）、
  `stock_us_code_meta`（代码表，`type=CS` 排除 ETF 与退市）。
- **finzdata**（4 种；不设 `stock_us_daily`——原始日线由 Massive 提供）：
  `stock_us_adj_daily`（`adjust=all` 含分红+拆股复权，REST 逐 symbol）、
  `stock_us_profile`、`stock_us_fundamentals`、`stock_us_valuation`。
- **yfinance**（6 种；Yahoo 公开端点，无需 API key）：
  `stock_us_daily`（`download` 多标的单日截面，`--symbol` 逗号分隔；同时保留原始 `Close`
  与 `Adj Close`，因子 = `Adj Close / Close`）、
  `stock_us_hist`（逐 symbol 日线，含分红与拆股）、`stock_us_1m`（1 分钟线，**禁用**——Yahoo 仅约 30 天）、
  `stock_us_info`（189 字段公司画像）、`stock_us_actions`、`stock_us_financials`。

### 凭据

Massive 与 FinzData 的 key 在运行时从环境变量读取，绝不打印；yfinance 无需 key。逗号分隔的多个 key 会由
`darwin-collector` 的 key pool 在限流/认证失败时自动轮转（FinzData 免费层每个 key 每天 1000 次）：

```bash
export MASSIVE_API_KEY="..."
export FINZDATA_API_KEY="key1,key2,key3"   # 可选：多 key 轮转
```

测试：`pytest -m "not live"`（离线，60 个）与 `pytest -m live`（真实下载）。

---

## 开发计划（6 步）

1. **调研与文档**（完成）——研读参考实现；写梳理与计划。
2. **项目骨架** —— `pyproject.toml`、包布局、测试脚手架、规范。
3. **第 1 层核心 + baostock 冒烟** —— 用 `darwin-collector` 写 `fetch.py`，真实抓取 `baostock stock_daily`。
4. **全量配置迁移** —— 移植五个源 / 78 种类型；把 options 映射到 collector 策略。
5. **第 2 层批量调度** —— 用 `darwin-shell` 实现断点、三层循环、重试/锁/通知。
6. **测试、文档、打包、发布** —— 达到兄弟库同等质量。

每一步都有决策门：先讨论边界、逻辑、配置与实现方式，用户确认后才开始编码。

---

## 文档

- [项目结构与决策](docs/project-structure.cn.md) · [English](docs/project-structure.md)
- [开发计划](docs/development-plan.cn.md) · [English](docs/development-plan.md)
- [参考实现梳理](docs/darwin-fetch-walkthrough.cn.md) · [English](docs/darwin-fetch-walkthrough.md)
- [baostock stock_daily 实现设计](docs/baostock-stock-daily-design.cn.md) · [English](docs/baostock-stock-daily-design.md)

---

## 规范

- 全程 UTF-8 + LF（`.gitattributes`、`.editorconfig`，并有测试断言）。
- 双语文档与注释；公开 API 写 docstring。
- 快速、独立的单元测试；联网测试 opt-in。
- 带上下文的类型化异常；退出码协议集中文档化。
- 密钥不进代码；凭证由调用方注入。

---

## 许可

MIT。见 [LICENSE](LICENSE)。
