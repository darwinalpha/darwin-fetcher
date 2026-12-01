# `darwin-fetcher` 开发计划（历史草案）

[English](development-plan.md)

> ⚠️ **本文是早期规划快照，保留原貌供追溯。** 文中"未开始/待批准/78 种类型"等状态均已过时。
> **当前权威进度与决策见 [HANDOFF.md](HANDOFF.md) 第 10 节（D12–D25）**：8 源 / 50 type
> 已配置，三层批量链路与断点契约已落地，fetch 阶段已收口。
>
> 下文原始状态注记：待用户批准的草案。每一步以决策门结束：
> **讨论边界 / 逻辑 / 配置 / 实现方式 → 用户确认 → 再写代码**。

---

## 0. 目标与约束

用 PyPI 上已发布的 `darwin-*` 库作为依赖，构建独立应用 `darwin-fetcher`，实现**采集阶段**；其设计参考 `darwin-fetch`。

用户给出的硬约束：

- `darwin-fetch/` 及其他所有目录/库**只读**。只允许修改 `darwin-fetcher/`。
- 每一步都要仔细讨论边界、逻辑、详细配置、实现方式，**确认后才开始写代码**。
- 沿用兄弟库规范：详细双语 README、双语文档与注释、完善测试、UTF-8 + LF、与 `darwin-config` / `darwin-cli` / `darwin-collector` / `darwin-cleaner` / `darwin-merger` / `darwin-shell` 一致的代码风格。

### 已发布依赖清单（2026-11-29 经 PyPI JSON API 核实）

| 包 | PyPI 版本 | 在 `darwin-fetcher` 中的角色 |
| --- | --- | --- |
| `darwin-collector` | 0.1.3 | SDK 调用 + 策略（第 1 层核心） |
| `darwin-cli` | 0.3.2 | CLI 解析、动态参数、action |
| `darwin-config` | 0.3.3 | 分层配置（DSL 与参考实现不同） |
| `darwin-logger` | 0.1.3 | 结构化日志 |
| `darwin-shell` | 0.1.0 | 批量调度机制（第 2 层） |
| `darwin-cleaner` | 0.4.5 | 采集阶段不用；下游已存在 |
| `darwin-merger` | 0.1.3 | 采集阶段不用；下游已存在 |

`darwin-common` **不在 PyPI** —— 其能力必须被替代或在本地重新实现（见梳理文档 §8）。

---

## 1. 分步计划

### 第 1 步 —— 研读参考实现、写调研/设计文档 **（已完成）**

**目标**：提炼参考实现的采集阶段业务逻辑；不写代码。

**交付物**

- `docs/darwin-fetch-walkthrough.md` / `.cn.md` —— 参考实现源码梳理（完成）。
- `docs/development-plan.md` / `.cn.md` —— 本文档（完成）。
- `README.md` / `README.cn.md` —— 项目门面、范围、状态（完成）。

**边界**：其他目录只读。不写 `pyproject.toml`、不写源码、不写测试。

**决策门**：用户已确认职责划分与 Q1–Q6（2026-11-29）：

- 只做 fetch 阶段；先跑通 baostock `stock_daily` 一种数据。
- 只迁移所需配置，用 `darwin-config` DSL 改写。
- 交易日历单独讨论；先显式 `--date`。
- 顺序：`scripts/fetch.py` → `fetch_wrapper.sh` → `fetch_batch.sh`。
- `stock_daily` 冒烟，SDK 交给 `darwin-collector`。
- 布局经过规范化，不照搬参考实现；Python `>=3.12`。

详细实现设计见 [baostock stock_daily 实现设计](baostock-stock-daily-design.cn.md)。

---

### 第 2 步 —— 项目骨架与规范

**目标**：一个可构建、可测试、符合规范的空项目。

**范围**

- `pyproject.toml`：包元数据、Python `>=3.10`、对六个已发布 `darwin-*` 库的依赖（pin 策略待确认）、SDK 可选 extra、dev extra（pytest）、`[project.urls]` 含 `Chinese Documentation`、ruff/mypy/pytest 配置。
- 包布局 `src/darwin_fetcher/`，含 `py.typed`、`__init__.py`（`__version__`）。
- `tests/` 骨架：`conftest.py`、`tests/unit`、`tests/integration`、一个冒烟测试。
- `.gitattributes`（`* text=auto eol=lf`）、`.editorconfig`（UTF-8、LF）。
- 双语 README 与文档更新至骨架状态。

**本步明确不做**：业务逻辑、78 种类型的配置文件、shell 脚本。

**编码前决策门**

1. 依赖 pin 到精确版本（`==0.1.3` 等）还是兼容区间（`>=0.1.3,<0.2`）？
2. ~~最低 Python 版本：`>=3.10` 还是 `>=3.12`？~~ **已定：`>=3.12`**（用户确认）。
3. 现在就把 `darwin-cleaner` / `darwin-merger` 写进依赖，还是等构建下游阶段时再加？
4. 包数据：类型配置 JSON 是否随 wheel 分发？（影响 `pyproject.toml` 与测试。）

---

### 第 3 步 —— 第 1 层核心：用 `darwin-collector` 写 `fetch.py` + baostock 冒烟

**目标**：跑通单任务采集链路，真实抓取 `baostock stock_daily` 并写原始数据 + manifest，所有 SDK 工作交给已发布库。

**范围**

- `result.py`：`FetchResult`、`FetchSummary`（移植契约，梳理文档 §3.3）。
- `writer.py`：原子写 parquet + manifest；元数据来源规则；`add_suffix`。
  （本地薄写入器；`darwin_common.store.parquet` 没有已发布替代。）
- `fetcher.py`：渲染配置 → `mindate` 门禁 → 预检查 → 经 `darwin-collector` 采集 → 异常映射 → 写结果。
- `cli.py` / actions：用 `darwin-cli`；移植 `load_type_params`、`print_types`、日期 actions。
- 最小配置：`fetcher.json` + `adapter.json` + `baostock/adapter.json`（先 1–2 种类型）。
- `scripts/fetch.py` 入口（或 console script —— 待决策）。
- 单测覆盖 result/writer/render/退出码映射；用 fake 适配器做集成测试；
  `baostock stock_daily` 真实冒烟测试（依赖网络，单独标记）。

**边界**：本步**不碰**第 2 层 shell。只启用 baostock 类型，其他四个源只保留配置。

**编码前决策门**

1. 配置 DSL：迁移到 `darwin-config` 语法，还是保留参考实现的 JSON + 本地加载器？
   （建议：迁移到 `darwin-config`；参考实现的 DSL 无法被已发布库加载，半兼容加载器会成维护陷阱。）
2. 交易日历：保留 `exchange_calendars` + 静态 CSV，还是简化？（建议：第 3 步先保留，因为 `--date` 默认值与 `mindate` 依赖它。）
3. CLI 入口：`scripts/fetch.py`（与参考实现对齐）还是 console script `darwin-fetch`（更干净）？
4. manifest 契约：沿用参考实现的字段名与目录布局，还是定义新契约？（建议：沿用这些名称，让现有 `data/` 断点继续可读。）
5. 凭证：调用方经配置/环境变量传入 → `CollectRequest.credentials`，绝不放在适配器内部。
6. `fake=True` 注意：`darwin-collector` 仍执行 `ensure_ready()`（baostock 会登录）；确认可接受，还是离线测试改用自定义 fake 适配器。

---

### 第 4 步 —— 全五源配置迁移

**目标**：把参考实现的 78 个类型定义迁入 `darwin-fetcher`，并用测试验证一致性。

**范围**

- 转换 tushare / ftshare / tickflow / ohlcvault / baostock 的 `adapters/<src>/adapter.json`
  （先启用类型；禁用类型保留并标记）。
- 把参考实现中的 `options`（max_lines / chunk_days / chunk_months / page_size）映射到
  `darwin-collector` 的 `Policies` + `pagination_mode`。
- 把限流解析映射到 `RateLimitPolicy`。
- 验证 `--list-types` 输出格式（供后续 shell 层消费）。
- 单测：每个启用类型的配置加载/渲染；分页策略映射。

**决策门**

1. 禁用类型是保留在配置里（当数据）还是删除？
2. `--list_types` 机器行格式保持严格一致，还是可扩展？
3. 各源的 token 用哪些配置/环境变量键映射到 `credentials`？

---

### 第 5 步 —— 第 2 层：用 `darwin-shell` 做批量调度

**目标**：恢复断点续跑、数据源并行、三层循环、重试/超时/锁/通知。

**范围**

- 基于 `darwin-shell` 机制（`sched::run`、`process::parallel`、`lock`、`file::atomic_write`、`json`、`datetime`、`notify`）构建 `fetch_batch.sh` 及配套 shell 模块。
- 断点策略（done/fail/skip 路径、`retry_count`）作为 `darwin-fetcher` 业务逻辑。
- 退出码协议（梳理文档 §7.4）端到端用 stub 命令测试。
- 集成测试：2 日期 × 1 类型 × 1 源、fake 适配器的小批量。

**决策门**

1. shell 优先保持对齐，还是 Python 原生调度器？（`darwin-shell` 已提供机制；建议：shell 保对齐、Python 利长期清晰——由用户选择。）
2. 保持精确的 `data/done/...` 布局，还是设计 v2 布局？
3. 首个版本是否必须支持 `--proxy`、`--notify`、`--max_failures`？

---

### 第 6 步 —— 测试、文档、打包、发布

**目标**：达到兄弟库质量。

**范围**

- 完整单元 + 集成测试；`tests/test_docs.py`（双语契约）；若有示例则 `tests/test_examples.py`。
- `examples/` 离线可运行场景。
- 双语 README/文档定稿；`pyproject.toml` URLs；版本号；构建（`uv build`）；twine check；按用户指示发布（不自动发布）。
- 测试 CI workflow（发布 workflow 可选，沿用兄弟库规范）。

**决策门**：用户批准发布版本与渠道。

---

## 2. 横切规范（第 2 步起始终适用）

- **编码**：全程 UTF-8、LF；`.gitattributes` + `.editorconfig` + 测试断言无 CRLF。
  （Windows 下 Python `write_text` 必须 `newline="\n"`。）
- **注释/文档**：按兄弟库做法双语；公开 API 写 docstring；注释解释**为什么**，不是**做什么**。
- **测试**：快、独立；单测不联网；真实测试单独标记并 opt-in。
- **错误**：带上下文的类型化异常；退出码协议集中文档化。
- **配置**：密钥不进代码；凭证注入；输入校验。
- **DRY、最小抽象**：不做投机性分层；外科手术式修改；决策记入文档。

---

## 3. 风险与缓解

| 风险 | 影响 | 缓解 |
| --- | --- | --- |
| `darwin-common` 不可用 | config/logging/template/store 无直接替代 | 用 `darwin-config`/`darwin-cli`/`darwin-logger`；本地薄 parquet 写入器 |
| 配置 DSL 不匹配 | 参考实现的 JSON 不能原样加载 | 显式转换 + 一致性测试 |
| `darwin-collector` fake 模式仍登录 | 离线测试可能触网 | fake 测试用自定义内存适配器 |
| 交易日历依赖 | `exchange_calendars` 偏重 | 已独立为 `darwin-calendar` 0.1.0（PyPI）；设计推荐依赖该库，待用户确认 |
| 两层退出码耦合 | 改一层会破坏另一层 | 协议冻结在文档 + 集成测试 |
| PyPI 版本漂移 | 本地库可能落后 | 编码前一律以 PyPI JSON API 核实版本 |

---

## 4. 当前状态

- [x] 第 1 步 —— 调研文档已写（本文档 + 梳理文档 + README）。
- [x] Q1–Q6 已确认；`stock_daily` 实现设计草案已写（讨论中）。
- [x] 交易日历已独立为 `darwin-calendar` 0.1.0 并发布到 PyPI；D3（`darwin-cli` Action 参数读法）已源码核实。
- [ ] 第 2 步 —— 骨架（等待第 2 步决策门：pin 策略、cleaner/merger 依赖、包数据）。
- [ ] 第 3 步 —— 第 1 层核心 + baostock 冒烟（等待设计文档 §11 的 D1–D8 确认）。
- [ ] 第 4 步 —— 全量配置迁移。
- [ ] 第 5 步 —— 第 2 层批量调度。
- [ ] 第 6 步 —— 测试/文档/打包/发布。
