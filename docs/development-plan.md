# `darwin-fetcher` Development Plan (historical draft)

[简体中文](development-plan.cn.md)

> ⚠️ **This is an early planning snapshot, kept verbatim for traceability.** The "not started /
> pending approval / 78 types" status below is outdated. **The authoritative current progress and
> decisions are in [HANDOFF.md](HANDOFF.md) section 10 (D12–D25)**: 8 sources / 50 types configured,
> the three-tier batch chain and checkpoint contract landed, fetch stage complete.
>
> Original status note below: draft for user approval. Each step ends with a decision gate:
> **discuss boundaries / logic / config / implementation → user confirms → code**.

---

## 0. Goal and constraints

Build the **fetch stage** as a new, library-based application (`darwin-fetcher`), informed by the
`darwin-fetch` reference implementation and using only published `darwin-*` packages from PyPI
as dependencies.

Hard constraints from the user:

- `darwin-fetch/` and every other directory/library are **read-only**. Only `darwin-fetcher/` may
  be modified.
- Discuss boundaries, logic, detailed configuration and implementation for **each step**; start
  coding only after explicit confirmation.
- Follow sibling-library conventions: detailed bilingual README, bilingual docs and comments,
  thorough tests, UTF-8 + LF, code style consistent with `darwin-config` / `darwin-cli` /
  `darwin-collector` / `darwin-cleaner` / `darwin-merger` / `darwin-shell`.

### Published dependency inventory (verified against PyPI JSON API, 2026-11-29)

| Package | PyPI version | Role in `darwin-fetcher` |
| --- | --- | --- |
| `darwin-collector` | 0.1.3 | SDK calls + policies (core of Tier 1) |
| `darwin-cli` | 0.3.2 | CLI parsing, dynamic params, actions |
| `darwin-config` | 0.3.3 | layered config (DSL differs from the reference implementation) |
| `darwin-logger` | 0.1.3 | structured logging |
| `darwin-shell` | 0.1.0 | batch scheduling mechanics (Tier 2) |
| `darwin-cleaner` | 0.4.5 | not used by fetch stage; exists for downstream |
| `darwin-merger` | 0.1.3 | not used by fetch stage; exists for downstream |

`darwin-common` is **not on PyPI** — its capabilities must be replaced or reimplemented locally
(see walkthrough §8).

---

## 1. Step-by-step plan

### Step 1 — Study the reference implementation and write design docs **(done)**

**Goal**: extract the fetch-stage business logic from the reference implementation; no code.

**Deliverables**

- `docs/darwin-fetch-walkthrough.md` / `.cn.md` — source-level walkthrough of the reference implementation (done).
- `docs/development-plan.md` / `.cn.md` — this document (done).
- `README.md` / `README.cn.md` — project facade, scope, status (done).

**Boundary**: read-only on all other directories. No `pyproject.toml`, no source files, no tests.

**Gate**: user confirmed the responsibility split and Q1–Q6 (2026-11-29):

- Fetch stage only; first prove one baostock `stock_daily` download.
- Migrate only required config, rewritten in the `darwin-config` DSL.
- Discuss the trading calendar separately; use explicit `--date` for now.
- Order: `scripts/fetch.py` → `fetch_wrapper.sh` → `fetch_batch.sh`.
- `stock_daily` smoke test, SDK delegated to `darwin-collector`.
- Layout is normalized rather than copied; Python `>=3.12`.

Detailed implementation design: [baostock stock_daily design](baostock-stock-daily-design.md).

---

### Step 2 — Project skeleton and conventions

**Goal**: a buildable, testable, convention-compliant empty project.

**Scope**

- `pyproject.toml`: package metadata, Python `>=3.12` (confirmed), dependencies on the six published
  `darwin-*` libraries (pinning strategy to be confirmed), optional extras for SDKs, dev extras
  (pytest), `[project.urls]` incl. `Chinese Documentation`, ruff/mypy/pytest config.
- Package layout `src/darwin_fetcher/` with `py.typed`, `__init__.py` (`__version__`).
- `tests/` skeleton with `conftest.py`; `tests/unit`, `tests/integration`; a trivial smoke test.
- `.gitattributes` (`* text=auto eol=lf`), `.editorconfig` (UTF-8, LF).
- Bilingual README and docs updated to reflect the skeleton.

**Explicitly out of scope in this step**: business logic, config files for 78 types, shell scripts.

**Decision gate — discuss before coding**

1. Pin dependencies to exact PyPI versions (`==0.1.3` etc.) or compatible ranges (`>=0.1.3,<0.2`)?
2. ~~Minimum Python version: `>=3.10` or `>=3.12`?~~ **Decided: `>=3.12`** (user confirmed).
3. Include `darwin-cleaner` / `darwin-merger` as dependencies now, or only when a downstream
   stage is built?
4. Package data: ship type config JSON inside the wheel? (Affects `pyproject.toml` and tests.)

---

### Step 3 — Tier 1 core: `fetch.py` via `darwin-collector` + baostock smoke test

**Goal**: a working single-task collection path that fetches real `baostock stock_daily` data and
writes raw data + manifest, using published libraries for all SDK work.

**Scope**

- `result.py`: `FetchResult`, `FetchSummary` (ported contract, walkthrough §3.3).
- `writer.py`: atomic parquet write + manifest; metadata provenance rule; `add_suffix`.
  (Thin local writer; `darwin_common.store.parquet` has no published replacement.)
- `fetcher.py`: config render → `mindate` gate → pre-check → collect via `darwin-collector` →
  exception mapping → write result.
- `cli.py` / actions: use `darwin-cli`; port `load_type_params`, `print_types`, date actions.
- Minimal config: `fetcher.json` + `adapter.json` + `baostock/adapter.json` (1–2 types first).
- `scripts/fetch.py` entry (or console script — decision needed).
- Unit tests for result/writer/render/exit-code mapping; integration test with a fake adapter;
  live smoke test for `baostock stock_daily` (network dependent, marked separately).

**Boundary**: Tier 2 shell layer is **not** touched in this step. Only baostock types are enabled;
other four sources remain config-only.

**Decision gate — discuss before coding**

1. Config DSL: migrate to `darwin-config` syntax, or keep the reference JSON with a local loader?
   (Recommendation: migrate to `darwin-config`; the reference DSL is not loadable by the published
   library, and a half-compatible loader would be a maintenance trap.)
2. Trading calendar: keep `exchange_calendars` + static CSV, or simplify? (Recommendation: keep
   for step 3, since `--date` defaults and `mindate` depend on it.)
3. CLI entry: `scripts/fetch.py` (parity with the reference implementation) or a console script `darwin-fetch` (cleaner)?
4. Manifest contract: exact field names/layout from the reference implementation, or a new contract? (Recommendation: keep
   those names so existing `data/` checkpoints remain readable.)
5. Credentials: caller-passed via config/env → `CollectRequest.credentials`, never inside adapters.
6. `fake=True` caveat: `darwin-collector` still runs `ensure_ready()` (baostock login) in fake
   mode; confirm this is acceptable, or implement a fake adapter for offline tests.

---

### Step 4 — Config migration for all five sources

**Goal**: bring all 78 type definitions from the reference implementation into `darwin-fetcher`, with tests verifying parity.

**Scope**

- Convert `adapters/<src>/adapter.json` for tushare / ftshare / tickflow / ohlcvault / baostock
  (enabled types first; disabled types kept but marked).
- Map `options` from the reference implementation (max_lines / chunk_days / chunk_months / page_size) to
  `darwin-collector` `Policies` + `pagination_mode`.
- Map rate-limit resolution to `RateLimitPolicy`.
- Verify `--list-types` output format for the future shell layer.
- Unit tests: config load/render for every enabled type; pagination policy mapping.

**Decision gate**

1. Keep disabled types in config (as data) or drop them?
2. Exact parity for `--list_types` machine line format, or extend it?
3. Token handling: which config/env keys map to `credentials` for each source?

---

### Step 5 — Tier 2: batch scheduler via `darwin-shell`

**Goal**: restore checkpoint/resume, parallel sources, 3-level loops, retry/timeout/lock/notify.

**Scope**

- `fetch_batch.sh` + supporting shell modules built on `darwin-shell` mechanics (`sched::run`,
  `process::parallel`, `lock`, `file::atomic_write`, `json`, `datetime`, `notify`).
- Checkpoint policy (done/fail/skip paths, `retry_count`) as `darwin-fetcher` business logic.
- Exit-code protocol (walkthrough §7.4) end-to-end test with stub commands.
- Integration test: one small batch over 2 dates × 1 type × 1 source with fake adapter.

**Decision gate**

1. Shell-first parity or a Python-native scheduler? (`darwin-shell` already provides the
   mechanics; recommendation: shell for parity, Python for long-term clarity — user chooses.)
2. Keep the exact `data/done/...` layout, or design a v2 layout?
3. Is `--proxy`, `--notify`, `--max_failures` required for the first release?

---

### Step 6 — Tests, docs, packaging, release

**Goal**: deliverable quality matching sibling libraries.

**Scope**

- Full unit + integration suite; `tests/test_docs.py` (bilingual contracts),
  `tests/test_examples.py` if examples added.
- Examples directory with offline-runnable scenarios.
- Bilingual README/docs finalised; `pyproject.toml` URLs; version bump; build (`uv build`);
  twine check; publish per user instruction (not automatic).
- CI workflow for tests (and optional publish workflow, following sibling convention).

**Decision gate**: user approves release version and publication channel.

---

## 2. Cross-cutting conventions (apply from step 2 onward)

- **Encoding**: UTF-8, LF everywhere; `.gitattributes` + `.editorconfig` + a test asserting no CRLF.
  (Windows Python `write_text` must use `newline="\n"`.)
- **Comments/docs**: bilingual where the sibling libraries do; docstrings on public APIs;
  comments explain *why*, not *what*.
- **Tests**: fast, independent, no network in unit tests; live tests marked and opt-in.
- **Errors**: typed exceptions with context; exit-code protocol documented in one place.
- **Config**: no secrets in code; credentials injected; input validated.
- **DRY, minimal abstractions**: no speculative layers; surgical changes; record decisions in docs.

---

## 3. Risks and mitigations

| Risk | Impact | Mitigation |
| --- | --- | --- |
| `darwin-common` unavailable | config/logging/template/store have no direct replacement | use `darwin-config`/`darwin-cli`/`darwin-logger`; thin local parquet writer |
| Config DSL mismatch | reference JSON cannot be loaded as-is | explicit conversion with parity tests |
| `darwin-collector` fake mode still logs in | offline tests may touch network | use a custom in-memory adapter for fake tests |
| Trading calendar dependency | `exchange_calendars` is heavy | Extracted to `darwin-calendar` 0.1.0 (PyPI); design recommends depending on it, pending user confirmation |
| Two-tier exit-code coupling | changing one tier breaks the other | freeze protocol in docs + integration test |
| PyPI version drift | local libs may lag PyPI | always verify versions against PyPI JSON API before coding |

---

## 4. Current status

- [x] Step 1 — research docs written (this document + walkthrough + README).
- [x] Q1–Q6 confirmed; stock_daily design draft written (under discussion).
- [x] Calendar extracted to `darwin-calendar` 0.1.0 and published to PyPI; D3 (`darwin-cli` Action param access) resolved from source.
- [ ] Step 2 — skeleton (blocked on step-2 decision gate: pinning, cleaner/merger deps, package data).
- [ ] Step 3 — Tier 1 core + baostock smoke test (blocked on design §11 D1–D8).
- [ ] Step 4 — full config migration.
- [ ] Step 5 — Tier 2 batch scheduler.
- [ ] Step 6 — tests/docs/packaging/release.
