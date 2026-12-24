# darwin-fetcher Project Structure and Architecture Decisions

[中文](project-structure.cn.md)

> ⚠️ **Early finalized snapshot; the "no skeleton files created yet" status is outdated.** Current
> authoritative progress: [HANDOFF.md](HANDOFF.md) section 10 (D12–D25). Later directory changes
> follow the actual code.

This document records the **final directory structure** of `darwin-fetcher` and the architectural
decisions behind it. These decisions were made over multiple rounds of discussion and are
prerequisites for reading the [development plan](development-plan.md) and the
[baostock implementation design](baostock-stock-daily-design.md).

---

## 1. Positioning

`darwin-fetcher` is a **PyPI-published Python library** that also provides scripts runnable
directly from a cloned repository. It implements the **fetch stage** of the data pipeline, using the
`darwin-fetch` reference implementation as a design source, and relies on published `darwin-*`
libraries for the underlying work.

| Responsibility | Owner |
| --- | --- |
| SDK calls, pagination, retry, rate limiting, multi-key | `darwin-collector` |
| CLI parameter framework, Action pipeline | `darwin-cli` |
| Config DSL (`import`/`merge`/`mount`) | `darwin-config` |
| Trading calendar, date helpers | `darwin-calendar` |
| Logging | `darwin-logger` |
| Fetch orchestration, config rendering, parquet + manifest writing, exit-code protocol | **`darwin-fetcher`** |

---

## 2. Final directory structure

```
darwin-fetcher/
├── .github/workflows/publish.yml      # Trusted Publishing (release phase)
├── .editorconfig / .gitattributes / .gitignore / .python-version
├── LICENSE
├── README.md / README.cn.md           # bilingual, cross-linked
├── pyproject.toml                     # uv_build; Python >=3.12; 5 darwin-* dependencies
│
├── src/darwin_fetcher/                # single Python package (src layout)
│   ├── __init__.py                    # __version__, package resource locators
│   ├── constants.py                   # EXIT_* codes, default paths and filenames
│   ├── errors.py                      # exception -> exit-code mapping
│   ├── share/fetch.py                 # tier-3 darwin-fetch entry (CliApp + Actions)
│   ├── fetcher.py                     # orchestration: render config -> collect -> write
│   ├── request.py                     # CollectRequest construction (delegates to collector)
│   ├── writer.py                      # atomic parquet + manifest writer
│   ├── dates.py                       # thin wrapper over darwin-calendar + readiness rule
│   ├── config.py               # add_config() layered loading
│   ├── loops.py                # darwin-handler loop handlers (auto expansion)
│   ├── config/                        # the only config tree, shipped in the wheel
│   │   ├── app.json                   # global app/log/storage settings
│   │   ├── adapter.json               # shared adapter defaults (DSL merge source)
│   │   └── adapters/
│   │       └── baostock.json          # 10 types (stock_calendar deferred)
│   ├── actions/
│   │   ├── load_type_params.py        # source -> type dynamic params (ParamInfo)
│   │   └── (--list-types is handled inline in run_fetch, not via an Action)
│   └── share/                         # shell scripts shipped in the wheel
│       ├── fetch_wrapper.sh           # idempotence / lock / checkpoint (step 5)
│       ├── fetch_batch.sh             # batch scheduling (step 5)
│       └── lib/                       # common/dates/types/cli/done/batch/runner/...
│
├── tests/
│   ├── conftest.py
│   ├── fakes/fake_adapter.py          # offline double (collector fake still logs in)
│   ├── unit/                          # config loading, DSL rendering, Request, Writer, exit codes
│   ├── integration/                   # real config mount + @pytest.mark.live smoke test
│   └── contract/                      # public API list, UTF-8/LF assertions
│
├── docs/                              # bilingual design and development docs
├── examples/                          # example invocations and user overrides
└── data/                              # gitignore; runtime artifacts
    └── raw/baostock/stock_daily/20261127/20261127.parquet + .meta.json
```

---

## 3. Key decisions and rationale

### 3.1 Unified build backend: `uv_build`

**Decision**: Use `uv_build`, consistent with sibling libraries
(`darwin-calendar`/`darwin-collector`/`darwin-config`/`darwin-cli`).

**Rationale**:
- Sibling libraries uniformly use `uv_build`; avoid style drift.
- `uv_build` automatically includes **all files** under the module root
  (`src/darwin_fetcher/`) in the wheel, with no `package-data` declaration needed.

**Cost (hard constraint)**: `uv_build` does not support `force-include`. The wheel only packages
files under the module root, so **root-level `config/` and `scripts/` cannot be shipped in the
wheel**. This is the fundamental reason config and scripts live inside the package.

### 3.2 Single config tree: `src/darwin_fetcher/config/`

**Decision**: One config tree in both the repository and the wheel, inside the package. Adapter
declarations live there too.

**Discussion path**:
1. The initial plan had two trees: package defaults + root `config/` user overrides.
2. The user questioned the split; after reviewing Django / Scrapy / spaCy / Hydra, the layering
   idea itself was sound.
3. But `uv_build` cannot ship a root `config/` in the wheel, so two trees would leave the
   installed package without default config.
4. The user preferred merging; the result is a single in-package tree.

**Rationale**:
- In the new architecture an adapter is only **declarative JSON** (method name, param template,
  paging strategy); SDK adapter code is entirely provided by `darwin-collector`
  (`CollectRequest` explicitly "never reads config files"). Adapters are therefore config by
  nature and belong in `config/`.
- Single source of truth; no dual-track sync problem.
- Out-of-the-box: `pip install` ships the `stock_daily` config.

**User overrides**: layered via `add_config()` (loaded later, higher priority), without a second
config tree in the repository.

### 3.3 Scripts shipped in the wheel: `src/darwin_fetcher/share/`

**Decision**: Shell scripts live inside the package as `share/` and ship
in the wheel.

**Rationale**:
- Matches `darwin-shell`'s `src/darwin_shell/share/*.sh` pattern.
- `uv_build` only packages files under the module root; a root `scripts/` cannot be shipped.
- A root-level `scripts/` was an artifact of the "repository is the deployment unit" model;
  the new project is a PyPI library.

**Entry point**: a console script via `[project.scripts]` (thin wrapper); scripts under `share/`
are located by a helper function.

### 3.4 No Python adapter layer

**Decision**: No `adapters/` Python package (`base_adapter.py`,
`adapter_manager.py`, `adapter_chunk.py`, per-source subdirectories).

**Rationale**:
- `darwin-collector` provides adapter registration and execution (`AdapterManager.register/collect`).
- Paging/chunking strategies come from the collector.
- The trading calendar comes from `darwin-calendar`.
- `darwin-fetcher` only constructs `CollectRequest` and writes results.

### 3.5 `src` layout

**Decision**: The package lives at `src/darwin_fetcher/`, not `darwin_fetcher/` at the root.

**Rationale**: `uv_build` detects `src/<package>/__init__.py` by default; src layout also prevents
tests from accidentally importing an uninstalled package.

### 3.6 Release preparation

**Decision**: Publish to PyPI using GitHub Actions Trusted Publishing (same as `darwin-calendar`).

**Prerequisite**: the empty `darwinalpha/darwin-fetcher` repository already exists on GitHub
(confirmed by the user). In the release phase: initialize git, link the remote, tag, push; CI publishes.

---

## 4. Open items (do not block skeleton creation)

| ID | Question | Recommendation |
| --- | --- | --- |
| P1 | Adapter file granularity: `adapters/baostock.json` (one file per source)? | Yes |
| P2 | Is explicit `--config PATH` sufficient for user overrides? | Yes |
| P3 | Dependency versions: ranges (`>=x.y,<next-major`) or exact pins? | Lower-bound ranges + verify PyPI versions before coding |
| P4 | Smoke-test date `2026-11-27` | Yes, or a user-specified trading day |

---

## 5. Mapping from the reference layout

| Reference `darwin-fetch` | This app `darwin-fetcher` |
| --- | --- |
| `scripts/fetch.py` | `share/fetch.py` (console script `darwin_fetcher.share.fetch:main`) |
| `scripts/fetch_wrapper.sh` / `fetch_batch.sh` / `scripts/lib/*.sh` | `src/darwin_fetcher/share/` |
| `src/darwin_fetch/adapters/baostock/adapter.json` | `src/darwin_fetcher/config/adapters/baostock.json` |
| `src/darwin_fetch/adapters/*.py` | removed (provided by `darwin-collector`) |
| `src/darwin_fetch/utils/dates.py` | `src/darwin_fetcher/dates.py` (thin wrapper over `darwin-calendar`) |
| `data/raw/...` + manifest | layout preserved; manifest gains `schema_version` |
