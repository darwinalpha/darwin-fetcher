# darwin-fetcher 项目结构与架构决策

[English](project-structure.md)

> ⚠️ **本文记录的是早期定稿结构，"尚未创建骨架"状态已过时**；当前权威进度见
> [HANDOFF.md](HANDOFF.md) 第 10 节（D12–D25）。目录结构的后续调整以实际代码为准。

本文档记录 `darwin-fetcher` 的**最终目录结构**及其背后的架构决策。这些决策经过多轮讨论，
是阅读 [开发计划](development-plan.cn.md) 与 [baostock 实现设计](baostock-stock-daily-design.cn.md)
之前的前置约定。

---

## 1. 定位

`darwin-fetcher` 是一个**发布到 PyPI 的 Python 库**，同时提供可直接在仓库中运行的脚本入口。
它实现数据管道的**采集（fetch）阶段**，设计参考 `darwin-fetch`，依赖 PyPI 上已发布的 `darwin-*`
库完成底层工作。

| 职责 | 归属 |
| --- | --- |
| SDK 调用、分页、重试、限流、多 key | `darwin-collector` |
| CLI 参数框架、Action 管线 | `darwin-cli` |
| 配置 DSL（`import`/`merge`/`mount`） | `darwin-config` |
| 交易日历、日期工具 | `darwin-calendar` |
| 日志 | `darwin-logger` |
| 采集编排、配置渲染、parquet + manifest 写入、退出码协议 | **`darwin-fetcher`** |

---

## 2. 最终目录结构

```
darwin-fetcher/
├── .github/workflows/publish.yml      # Trusted Publishing（发布阶段）
├── .editorconfig / .gitattributes / .gitignore / .python-version
├── LICENSE
├── README.md / README.cn.md           # 双语门面，互链
├── pyproject.toml                     # uv_build；Python >=3.12；依赖 5 个 darwin-* 库
│
├── src/darwin_fetcher/                # 唯一的 Python 包（src layout）
│   ├── __init__.py                    # __version__、包内资源定位辅助
│   ├── constants.py                   # EXIT_* 退出码、默认路径与文件名
│   ├── errors.py                      # 异常 → 退出码映射
│   ├── share/fetch.py                 # 三层第三层：darwin-fetch 入口（CliApp + Actions）
│   ├── fetcher.py                     # 编排：渲染配置 → 采集 → 写入
│   ├── selector.py                    # select 多源合并 + 按契约路由 derive
│   ├── derive.py                      # derive 派生引擎 + run_derive_unit 编排
│   ├── equivalence.py                 # select/derive 共用：df_equal / sort_for_output / relative_to_root
│   ├── request.py                     # CollectRequest 构造（委托 darwin-collector）
│   ├── writer.py                      # 原子写 parquet + manifest
│   ├── dates.py                       # 薄封装 darwin-calendar + 数据就绪规则
│   ├── config.py               # add_config() 分层加载包内默认 + 用户覆盖
│   ├── loops.py                # darwin-handler loop handlers（auto 展开分发）
│   ├── config/                        # 唯一的配置树，随 wheel 分发
│   │   ├── app.json                   # 全局 app/log/storage 设置
│   │   ├── adapter.json               # 共享 adapter 默认（DSL merge 源）
│   │   └── adapters/
│   │       └── baostock.json          # 已配置 10 种类型（stock_calendar 暂缓）
│   ├── actions/
│   │   ├── load_type_params.py        # source → type 动态参数（ParamInfo）
│   │   └── --list-types 由 run_fetch 内联处理，不占 Action
│   └── share/                         # 随 wheel 分发的 shell 脚本
│       ├── fetch_wrapper.sh           # 幂等/锁/断点（第 5 步）
│       ├── fetch_batch.sh             # 批量调度（第 5 步）
│       └── lib/                       # common/dates/types/cli/done/clean_done/
│                                      #   stage_done(select/derive 共用)/worker/watermark/...
│
├── tests/
│   ├── conftest.py
│   ├── fakes/fake_adapter.py          # 离线替身（绕开 collector fake 仍登录）
│   ├── unit/                          # 配置加载、DSL 渲染、Request、Writer、退出码
│   ├── integration/                   # 真实配置挂载 + @pytest.mark.live 冒烟
│   └── contract/                      # 公开 API 清单、UTF-8/LF 断言
│
├── docs/                              # 双语设计与开发文档
├── examples/                          # 示例调用与用户覆盖配置
└── data/                              # gitignore；运行时产物
    └── raw/baostock/stock_daily/20261127/20261127.parquet + .meta.json
```

---

## 3. 关键决策与理由

### 3.1 统一构建后端：`uv_build`

**决策**：与其他兄弟库（`darwin-calendar`/`darwin-collector`/`darwin-config`/`darwin-cli`）
保持一致，使用 `uv_build`。

**理由**：
- 兄弟库统一采用 `uv_build`，避免风格漂移；
- `uv_build` 自动将 module root（`src/darwin_fetcher/`）下**所有文件**打进 wheel，
  无需 `package-data` 声明。

**代价（硬约束）**：`uv_build` 不支持 `force-include`。wheel 只打包 module root 下的文件，
因此**根目录的 `config/` 与 `scripts/` 无法随 wheel 分发**。这是将配置与脚本放入包内的根本原因。

### 3.2 单一配置树：`src/darwin_fetcher/config/`

**决策**：仓库与 wheel 中只有一棵配置树，位于包内；adapter 声明也放入其中。

**讨论过程**：
1. 最初方案为「包内默认 + 根 `config/` 用户覆盖」两棵树。
2. 用户质疑分开的必要性；借鉴 Django / Scrapy / spaCy / Hydra 的「包内默认 + 项目覆盖」范式后，
   确认分层思路本身合理。
3. 但 `uv_build` 无法把根 `config/` 打进 wheel，两棵树会导致安装态缺失默认配置。
4. 用户倾向合并；最终合并为包内单棵树。

**理由**：
- adapter 在新架构下只剩**声明式 JSON**（method 名、参数模板、分页策略），SDK 适配代码
  已全部由 `darwin-collector` 提供（`CollectRequest` 明确「不读配置文件」），因此 adapter
  本质是配置，放进 `config/` 天经地义；
- 单一事实来源，无双轨同步问题；
- 开箱即用：`pip install` 后自带 `stock_daily` 配置。

**用户覆盖**：通过 `add_config()` 分层加载用户指定的配置文件（后加载、高优先级），
不依赖仓库内第二棵配置树。

### 3.3 脚本随包分发：`src/darwin_fetcher/share/`

**决策**：shell 脚本放在包内 `share/`，随 wheel 分发。

**理由**：
- 与 `darwin-shell` 的 `src/darwin_shell/share/*.sh` 范式一致；
- `uv_build` 只能打包 module root 下的文件，根 `scripts/` 无法随 wheel 分发；
- 根目录 `scripts/` 是「仓库即部署单元」的历史产物，作为 PyPI 库不再适用。

**入口**：`[project.scripts]` 提供 console script（薄封装）；`share/` 下的脚本由辅助函数定位。

### 3.4 adapter 层不复存在（Python 代码层面）

**决策**：不设 `adapters/` Python 包（`base_adapter.py`、`adapter_manager.py`、`
`adapter_chunk.py`、各 source 子目录）。

**理由**：
- `darwin-collector` 已提供 adapter 注册与执行（`AdapterManager.register/collect`）；
- 分页/切片策略由 collector 提供；
- 交易日历由 `darwin-calendar` 提供；
- `darwin-fetcher` 只需构造 `CollectRequest` 并写入结果。

### 3.5 `src` layout

**决策**：Python 包位于 `src/darwin_fetcher/`，而非根目录 `darwin_fetcher/`。

**理由**：`uv_build` 默认识别 `src/<package>/__init__.py`；src layout 也避免测试误导入未安装的包。

### 3.6 发布准备

**决策**：发布到 PyPI，使用 GitHub Actions Trusted Publishing（与 `darwin-calendar` 相同）。

**前置条件**：GitHub 上已存在 `darwinalpha/darwin-fetcher` 空仓库（用户已确认）。
发布阶段初始化 git、关联远程、打 tag、推送，由 CI 完成发布。

---

## 4. 待确认项（不阻塞骨架搭建）

| 编号 | 问题 | 建议 |
| --- | --- | --- |
| P1 | adapter 文件粒度：`adapters/baostock.json`（按 source 单文件）是否照准？ | 是 |
| P2 | 用户覆盖方式：显式 `--config PATH` 是否足够？ | 是 |
| P3 | 依赖版本：区间（`>=x.y,<next-major`）还是精确 pin？ | 区间下限 + 编码前核 PyPI 版本 |
| P4 | 冒烟日期 `2026-11-27` | 是，或用户指定交易日 |

---

## 5. 与参考项目目录的对应关系

| 参考 `darwin-fetch` | 本应用 `darwin-fetcher` |
| --- | --- |
| `scripts/fetch.py` | `share/fetch.py`（console script `darwin_fetcher.share.fetch:main`） |
| `scripts/fetch_wrapper.sh` / `fetch_batch.sh` / `scripts/lib/*.sh` | `src/darwin_fetcher/share/` |
| `src/darwin_fetch/adapters/baostock/adapter.json` | `src/darwin_fetcher/config/adapters/baostock.json` |
| `src/darwin_fetch/adapters/*.py` | 删除（由 `darwin-collector` 提供） |
| `src/darwin_fetch/utils/dates.py` | `src/darwin_fetcher/dates.py`（薄封装 `darwin-calendar`） |
| `data/raw/...` + manifest | 保持该布局，manifest 增加 `schema_version` |
