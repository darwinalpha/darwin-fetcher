# `baostock stock_daily` Fetch Implementation Design (discussion draft)

[简体中文](https://github.com/darwinalpha/darwin-fetcher/blob/main/docs/baostock-stock-daily-design.cn.md)

> Status: **design draft only — no implementation code has been written.** This document
> answers one question: how to run one real `baostock stock_daily` collection in
> `darwin-fetcher` using the published `darwin-*` libraries. The trading calendar (Q3)
> and layout normalization (Q6) are treated as separate topics in §8 and §9.

---

## 1. Scope and decisions (confirmed by the user)

| Item | Decision |
| --- | --- |
| Q1 scope | **Fetch stage only**; this round delivers exactly one baostock type: `stock_daily` |
| Q2 config | Migrate only the minimal config set; rewrite in the `darwin-config` DSL |
| Q3 calendar | **Discuss separately** (§8); no hidden calendar dependency in this design |
| Q4 order | `scripts/fetch.py` first → then `fetch_wrapper.sh` → then `fetch_batch.sh` |
| Q5 smoke | Real `baostock stock_daily` fetch (no token); SDK calls delegated to `darwin-collector` |
| Q6 layout | Normalized layout; do not copy historical baggage (§9) |
| Python | `>=3.12` |

**In scope for this round**: the single `scripts/fetch.py` path — config loading, CLI
parsing, parameter rendering, `darwin-collector` call, parquet + manifest write, exit code.

**Explicitly out of scope**: `fetch_wrapper.sh`, `fetch_batch.sh`, checkpoint directories,
retries/locks/notifications, the other four sources, the remaining 77 types, cleaning /
merging / loading, and trading-calendar implementation.

---

## 2. Verified facts (no guesswork)

| Fact | How verified |
| --- | --- |
| `query_daily_history_k_AStock(date="")` is an **official baostock 0.9.4 method**; sole parameter `date` (`YYYY-MM-DD`), returns all A-share daily bars for that day | Downloaded PyPI wheel, read-only inspection of `baostock/__init__.py` and `security/history.py` |
| `darwin-collector` 0.1.3 `BaostockAdapter.collect_once(method, **kwargs)` calls `getattr(bs, method)`; `pagination_mode=NONE`; `ensure_ready()` calls `login()` and suppresses SDK stdout | PyPI 0.1.3 wheel + local source, identical |
| `AdapterManager.collect(CollectRequest(source, method, params, options, credentials, policies, fake)) -> CollectResult`; `frames[0]` / `to_dataframe()` yields the DataFrame | Read `manager.py` / `models.py` / `executor.py` |
| `fake=True` **still calls `ensure_ready()`** (baostock logs in); only the SDK call is skipped | `executor.execute()` |
| `darwin-config` 0.3.3: bare directives `import`/`merge`/`mount`/`schema`; `${this.x}` in-file, `${root.x}` global; `merge` source must be `${this.x}` | README §2/§4.3/§5.2 + local experiment |
| **File-level `mount` applies only with `add_config()`**; `init_config(files=[...])` merges every file into one mount point (root by default) and ignores file-level `mount` | Experiment: `init_config(files=[...])` produced root-level `fetch.*`; `add_config()` produced `adapter.baostock.fetch.*` |
| Objects introduced by `import` can be referenced by `merge: ${this.x}` in the same file | Experiment passed |
| `darwin-cli` 0.3.2: `CliApp.from_config(...)`, `run()` returns `CliResult(outcome/data/error/exit_code)`; Action signature `(value, ctx) -> ActionResult(values, params)` | README §3 |
| `darwin-logger` 0.1.3: `configure_logging(level=...)` + `get_logger(name)`; Python `>=3.12` | README |
| Local collector is 0.1.2, PyPI is 0.1.3; depend on the PyPI version | PyPI JSON API + wheel comparison |

> Consequence: the method name `query_daily_history_k_AStock` is **not** a private
> helper — it can be passed straight through as `CollectRequest.method`. No adapter porting
> is needed.

---

## 3. End-to-end chain (the only chain this round implements)

```
darwin-fetch --source baostock --type stock_daily --date 2026-11-27
    |
    +-- 1. configure_logging()                                  [darwin-logger]
    +-- 2. init_config(app.json) + add_config(fetcher.json, adapter.json, adapters/baostock.json)  [darwin-config]
    +-- 3. CliApp.from_config(get_config("fetcher")) -> app.run(argv)            [darwin-cli]
    |       `-- Action load_type_params: inject --date etc. for (source, type)
    +-- 4. render_type_config(type_config, args)                 [local]
    +-- 5. mindate / existing-file gates                         [local]
    +-- 6. CollectRequest(source="baostock", method="query_daily_history_k_AStock",
    |                    params={"date": "2026-11-27"}, policies=...)            [darwin-collector]
    |       `-- manager.collect() -> CollectResult.frames[0] (DataFrame)
    +-- 7. exception -> exit code mapping (0/1/2/3/4/5/6)         [local]
    `-- 8. Writer.write() -> parquet + manifest (manifest written on success/empty/failure)
```

---

## 4. Minimal config set and DSL rewrite

### 4.1 Proposed file layout

```
src/darwin_fetcher/
    config/
        app.json                      # global app/log/storage settings
        fetcher.json                  # CLI declarations (mount: fetcher)
        adapter.json                  # shared category templates (mount: adapter)
        adapters/
            baostock.json             # type definitions (mount: adapter.baostock)
```

Config ships inside the wheel as package data; users override via same-named project files
(layering order in §4.3). This is the concrete N1 normalization: the reference implementation scatters
config across `fetchers/`, `adapters/` and `config/`.

### 4.2 Old vs new DSL

| Reference (`darwin-common`) | This app (`darwin-config` 0.3.3) | Note |
| --- | --- | --- |
| `_mount: "adapter.baostock"` | `"mount": "adapter.baostock"` | applies only via `add_config()` |
| `_imports: ["../adapter.json"]` | `"import": ["../adapter.json"]` | relative to the file |
| `_merge: "${_self.fetch.defaults.daily}"` | `"merge": "${this.fetch.defaults.daily}"` | verified; `merge` accepts only `${this.*}` |
| `${_root.storage.data_dir}` | `${root.storage.data_dir}` | cross-file reference |
| `${PROJECT_ROOT}` | injected by CLI `--root` or `Path.cwd()`; never hard-coded in config | test-friendly (`tmp_path`) |

### 4.3 Loading order (critical, see §2)

```python
init_config(files=[settings_default, settings_override])  # global settings, mount=""
add_config(fetcher_json)                                    # file mount: fetcher
add_config(adapter_json)                                    # file mount: adapter
add_config(baostock_json)                                   # file mount: adapter.baostock
```

Loading everything through `init_config(files=[...])` ignores file-level `mount`:
`get_config("adapter.baostock.fetch.types.stock_daily")` returns `None`. **Use `add_config()`**.

### 4.4 Minimal config drafts

`app.json`:

```json
{
  "app": {"name": "darwin-fetcher", "timezone": "Asia/Shanghai"},
  "storage": {"data": "data"},
  "log": {"level": "INFO"}
}
```

`fetcher.json` (excerpt; static CLI args, dynamic `other_args`, and constraints live together under `cli`):

```json
{
  "mount": "fetcher",
  "sources": ["baostock"],
  "storage": {
    "raw_dir": "${root.storage.data}/raw",
    "done_dir": "${root.storage.data}/done/fetch"
  },
  "cli": {
    "cli_args": {
      "source": {"type": "str", "required": true},
      "type": {"type": "str", "action": "load_type_params", "depends_on": ["source"]},
      "date": {"type": "str"},
      "root": {"type": "str"},
      "overwrite": {"type": "bool"},
      "dry-run": {"type": "bool"},
      "csv": {"type": "bool"},
      "outfile": {"type": "str"},
      "manifest": {"type": "str"},
      "list-types": {"type": "bool"}
    },
    "other_args": {
      "symbol": {"type": "str"},
      "start-date": {"type": "str"},
      "end-date": {"type": "str"}
    },
    "constraints": [
      {"rule": "mutually_exclusive", "params": ["date", "list-types"]},
      {"rule": "together", "params": ["start-date", "end-date"]}
    ]
  }
}
```

`--date` has no default derivation in this release; the calendar-based fallback is future work (§8).

`adapter.json` (excerpt; shared defaults per category):

```json
{
  "mount": "adapter",
  "auth": {"type": "none", "required": false},
  "fetch": {
    "rate_limit": {"interval": 0},
    "defaults": {
      "daily": {"path_dir": "{source}/{type}/{date_c}", "filename": "{date_c}",
                "enabled": true, "cli_args": ["date"], "category": "daily", "exchange": "SSE"},
      "hist": {"path_dir": "{source}/{type}/{start_date_c}_{end_date_c}", "filename": "{symbol}",
               "enabled": true, "cli_args": ["symbol", "start_date", "end_date"],
               "loop": "loop_symbols_from_stock_code", "item_arg": "symbol", "category": "hist"},
      "meta": {"path_dir": "{source}/{type}/{date_c}", "filename": "{type}",
               "enabled": true, "cli_args": ["date"], "category": "meta"},
      "single": {"path_dir": "{source}/{type}/{date_c}", "filename": "{symbol}",
                 "enabled": true, "cli_args": ["date", "symbol"],
                 "loop": "loop_symbols_from_stock_code", "item_arg": "symbol", "category": "single"}
    }
  }
}
```

Type names follow the convention `type + data + region + cat + minute`: `stock` / `etf`,
optional data (`adj`, `index`), optional region (`us`, `hk`), category (`daily`, `hist`, `single`,
`meta`), optional minute suffix (`5m`). For example `stock_adj_daily` and `stock_code_meta`.
Regions are omitted for baostock (A-share only); `stock_calendar` is dropped because
`darwin-calendar` owns the calendar.

`adapters/baostock.json` (excerpt; 10 types configured, `stock_calendar` deferred to `darwin-calendar`):

```json
{
  "mount": "adapter.baostock",
  "import": ["../adapter.json"],
  "fetch": {
    "rate_limit": {"interval": 6},
    "types": {
      "stock_daily": {
        "merge": "${this.fetch.defaults.daily}",
        "method": "query_daily_history_k_AStock",
        "kwargs": {"date": "{date}"}
      },
      "stock_hist": {
        "merge": "${this.fetch.defaults.hist}",
        "method": "query_history_k_data_plus",
        "loop": "loop_symbols_from_stock_code_no_bj",
        "kwargs": {"code": "{symbol}", "start_date": "{start_date}",
                   "end_date": "{end_date}", "frequency": "d", "adjustflag": "3"}
      }
    }
  }
}
```

Scope is split by domain: fetch-stage parameters live in `fetcher.json`; category defaults live in
`adapter.json`; source-specific methods and overrides live in `adapters/baostock.json`. `loop` is
declarative only — the future batch tier will expand symbols; the current single-task CLI accepts
one explicit `--symbol` at a time.

`app.name`, `app.timezone`, `log.level`, and `daily.category` / `daily.exchange` are declared at
their proper scope but are not consumed by the current fetch path; they are reserved for later stages.

---

## 5. CLI layer (`darwin-cli`)

Parameters follow the shared fetch-stage contract; the implementation uses `darwin-cli`.

| Parameter | Origin | Handling |
| --- | --- | --- |
| `source` / `type` | static `cli_args` | `type` has Action `load_type_params` + `depends_on=["source"]` |
| `date` | injected by `load_type_params` per category | Action `expand_date_to_range` (phase 1: required, see §8) |
| `overwrite` / `dry-run` / `csv` / `outfile` / `manifest` / `list-types` | static | no Action |

Action implementation notes:

- `load_type_params(value, ctx)`: read `source` and `type` from `ctx`; fetch
  `get_config(f"adapter.{source}.fetch.types.{type}")`; check `enabled`; build `Param`s from
  `fetcher.other_args` according to `type_config["cli_args"]`; return `ActionResult(params=[...])`.
  **API difference**: the reference Action received `current_args: Dict` (`current_args["source"].value`);
  `darwin-cli` passes `ctx` — the exact read API must be confirmed before coding (D3).
- `print_types`: emit the machine-readable line for the future shell layer
  (phase 1 may print a human table only; the machine line lands with `fetch_wrapper.sh`).
- Use `constraints` for `date`/`year` exclusivity instead of hand-written validation.

Entry point: keep `scripts/fetch.py` (per user Q4) and optionally expose a thin
`darwin_fetcher.cli:main` for a console script — decide in D4.

---

## 6. Collection and result layer

### 6.1 Parameter normalization (order carries semantics)

1. `normalize_dates_in_params`: dates → `YYYY-MM-DD`
2. `ensure_year_month_in_params`: derive `year` / `month`
3. `compact_dates_in_params`: add `date_c` / `year_c` compact variants
4. Inject `options.interval_ms` only when absent (from rate_limit config)
5. Render `kwargs` templates (`{date}` → actual value)
6. `log_unrendered`: leftover placeholders → config error (exit 2)

> Only `date` / `year` / `date_c` are used by `stock_daily`, but keep the full order to avoid
> a later refactor.

### 6.2 `CollectRequest` construction

```python
CollectRequest(
    source="baostock",
    method="query_daily_history_k_AStock",
    params={"date": "2026-11-27"},
    options={},                       # baostock has no pagination / chunking
    credentials=None,                 # no token
    policies=Policies(
        rate_limit=RateLimitPolicy(interval_ms=6000),   # interval=6s
    ),
    fake=False,
)
```

`manager.collect(request)` → `CollectResult`:

- normal: `result.frames[0]` is the DataFrame (`pagination_mode=NONE`, one call)
- empty: empty DataFrame → **success**, `empty=True`, exit 0
- dry-run (`CollectRequest.fake=True`): empty DataFrame, but **still logs in to baostock** (§2)

### 6.3 Exception → exit code mapping (fetch-stage protocol)

| Collector exception | Exit | Note |
| --- | --- | --- |
| none | 0 | includes empty result (`empty=True`) |
| `AdapterRateLimitError` / `AdapterNetworkError` | 3 | retryable (handled later by shell layer) |
| `AdapterAuthError` | 4 | not reachable for this source; keep the mapping |
| `AdapterDataError` | 1 | SDK method missing, query failure, data error |
| `AdapterNotRegisteredError` / `MethodNotSupportedError` / render failure | 2 | config error |
| file exists without overwrite | 6 | pre-check |
| before `mindate` | 5 | no `mindate` for `stock_daily`; keep the logic |
| `KeyboardInterrupt` | 130 | — |

### 6.4 `Writer` (local thin implementation; no `darwin-common` available)

- parquet: `pandas.DataFrame.to_parquet(path, compression="zstd", index=False)` via
  `<path>.tmp.<pid>` → `rename` atomic write; clean up the temp file on failure.
- manifest: default `<parquet>.meta.json`, overridable with `--manifest`; written on
  success / empty / failure.
- manifest fields: **keep the flat contract** (`run_id` / `status` / `exit_code` /
  `rows` / `columns` / `data_path` / `data_hash` / `data_size_bytes` / `started_at` /
  `finished_at` / `duration_seconds` / `error`); `data_path` is POSIX, relative to root.
  Normalization in §9.
- skip case: re-read rows / columns / hash / size from the existing parquet (pyarrow first).
- `--dry-run` (mapped to `CollectRequest.fake=True`): no disk writes.

---

## 7. Target path example

```
root/
  data/raw/baostock/stock_daily/20261127/20261127.parquet
  data/raw/baostock/stock_daily/20261127/20261127.parquet.meta.json   # default manifest
```

`path_dir = "baostock/stock_daily/20261127"` and `filename = "20261127"` come from the config templates;
`root` comes from CLI `--root` or `Path.cwd()` (§9).

---

## 8. Trading calendar (Q3 — separate discussion)

**Why it still touches the stock_daily path**: in the reference implementation the `--date` Action defaults to
`get_last_trading_day()` when no value is given. That function depends on
`exchange_calendars` plus a static CSV, and encodes a business rule "today's data is ready
only after UTC close + 3 hours". It is not a generic date utility; `darwin-shell` explicitly
excludes calendar logic.

**Status update (2026-11-29)**: the calendar has been released as `darwin-calendar` 0.1.0
on PyPI. It exposes `get_last_trading_day` (parameterized `cutoff_hours`, default 3.0,
injectable `now`), `is_trading_day`, `previous_trading_days`, `trading_days_in_range`,
`next_trading_day`, and more; an explicit `start="1990-12-19"` covers the entire historical
CSV range without shipping static data. Options B/C are therefore superseded — this
project does not implement calendar logic itself.

| Option | Approach | Upside | Cost |
| --- | --- | --- | --- |
| A. explicit date | `--date` required; error when missing | zero calendar dependency, most deterministic smoke test | caller must know the trading day |
| B. minimal calendar | port `get_last_trading_day` here | automatic "last trading day" | superseded by `darwin-calendar`; duplicate work |
| C. full port | `exchange_calendars` + static CSV + all helpers | exact reference behavior | 819 lines + data file, heavy and duplicate |
| **D. depend on darwin-calendar (recommended)** | default `--date` via `darwin_calendar.get_trade_date()`; calendar logic in the library | single source of truth, configurable 3h rule | one more dependency (already on PyPI as 0.1.0) |

**Recommendation**: **D**, while the live smoke test still passes `--date 2026-11-27`
explicitly to avoid relying on default derivation. The date Action delegates to
`darwin_calendar.get_trade_date()` only when `--date` is absent.

**Please decide**: D (depend on `darwin-calendar`) or keep A (explicit date this round, no library yet)?

---

## 9. Layout normalization (Q6 — needs your decision)

Historical baggage in the reference implementation:

1. Dual manifest tracks: Python writes `data/raw/.../<name>.meta.json`; shell writes
   `data/done/fetch/<src>/<type>/<date_c>/<name>.json` — similar content, not synchronized.
2. `data_path` is relative to an implicit global `PROJECT_ROOT`; fragile in tests and with
   multiple projects.
3. Config scattered in three places (`config/`, `fetchers/`, `adapters/`); `_mount` /
   `_imports` make paths hard to trace.
4. Exit code 5 means both "source unsupported" and "skipped by mindate".
5. `--outfile` overrides the data path while the manifest default follows the new location,
   easily diverging from checkpoint directories.

**Proposed normalization (land only 1–3 this round)**:

| # | Change | Rationale |
| --- | --- | --- |
| N1 | Centralize config in `src/darwin_fetcher/config/`, ship in the wheel; user overrides via `add_config()` layering | traceable and testable |
| N2 | Explicit `--root` (default `Path.cwd()`) instead of implicit `PROJECT_ROOT` | tests can use `tmp_path`; multi-project isolation |
| N3 | Keep the reference manifest field names, add `schema_version` (`"1"`) | evolution anchor; existing readers ignore unknown fields |
| N4 (shell phase) | Single manifest landing: Python writes the real path; shell copies / references it into `done/` | removes the dual-track problem; design together with `fetch_wrapper.sh` |
| N5 (later) | Split exit code 5 into 5 (skip) and 8 (unsupported), or document it precisely | requires both layers to change; defer to step 5 |

**Please decide**: accept N1–N3? Agree to defer N4/N5?

---

## 10. Test plan (this round)

| Layer | Content | Network |
| --- | --- | --- |
| Unit | config loading + `add_config` mounts, DSL rendering, normalization order, `CollectRequest` construction, exception → exit code, Writer atomic write and manifest fields | no (fake adapter) |
| Integration | `darwin-fetch --dry-run --source baostock --type stock_daily --date 2026-11-27`: no disk writes, exit 0 | no (but collector fake still logs in) |
| Live smoke | real `--date 2026-11-27` fetch; assert parquet exists, rows > 0, manifest status `success` | yes, `@pytest.mark.live` |

> Because `CollectRequest.fake=True` still logs in, zero-network offline tests need a custom fake adapter
> registered into `AdapterManager`. Whether to introduce this test double is D5.

---

## 11. Open questions

| ID | Question | Recommendation |
| --- | --- | --- |
| **D1** | Ship config inside the wheel? Where do user overrides live and with what priority? | ship in wheel; overrides in `./config/`, loaded later, higher priority |
| **D2** | Introduce explicit `--root` (replacing `PROJECT_ROOT`)? | yes, default `Path.cwd()` |
| **D3** | ~~How does a `darwin-cli` Action read params from `ctx`?~~ **Resolved**: there is no `ctx` object; the Action signature is `(value, current_args: Dict[str, ParamInfo])`; read via `current_args[name].value`, origin via `.from_source` (cli/default/action) | no longer open |
| **D4** | Only `scripts/fetch.py`, or also a console script? | both, thin wrapper |
| **D5** | Custom fake adapter for offline tests? | yes |
| **D6** | Calendar option A / B / C / D? | **D** (depend on published `darwin-calendar` 0.1.0; smoke test still passes `--date` explicitly) |
| **D7** | Accept N1–N3? Defer N4/N5? | yes |
| **D8** | Is `2026-11-27` acceptable as the smoke-test date? | yes, or specify your preferred trading day |

---

## 12. Decision log (from the user's latest reply)

- Q1: fetch stage only; first prove one baostock download.
- Q2: migrate only required config; rewrite in the `darwin-config` DSL.
- Q3: trading calendar discussed separately.
- Q4: `scripts/fetch.py` first, then `fetch_wrapper.sh`, then `fetch_batch.sh`.
- Q5: yes — baostock stock_daily smoke test, SDK delegated to `darwin-collector`.
- Q6: layout is normalized rather than copied from the reference implementation.
- Python `>=3.12`.

### 2026-11-29 additions

- D3 resolved: `darwin-cli` 0.3.1 Action signature is `(value, current_args: Dict[str, ParamInfo])`;
  there is no `ctx` object. Read values via `current_args[name].value`, origin via `.from_source`.
  A dict returned by an Action is wrapped as `ActionResult(values=...)` and merged into current_args.
- D6 updated because `darwin-calendar` 0.1.0 is published: option D (depend on that library)
  is recommended, pending final user confirmation. See §8 for the A/B/C/D comparison.

### 2026-11-29 architecture finalized (see [project structure](project-structure.md))

- **Unified build backend: `uv_build`** (consistent with siblings). Hard constraint: the wheel
  only packages files under the module root, so root-level `config/` and `scripts/` cannot ship.
- **Single config tree**: `src/darwin_fetcher/config/`, adapter declarations inside it; user
  overrides layered via `add_config()`. No second config tree in the repository.
- **Scripts move into the package**: `src/darwin_fetcher/share/` (`fetch_wrapper.sh`,
  `fetch_batch.sh`, `lib/*.sh`), mirroring `darwin-shell/share`; entry point via `[project.scripts]`.
- **src layout**: `src/darwin_fetcher/`, no root-level `darwin_fetcher/`.
- **Python adapter layer removed**: SDK adapters come from `darwin-collector`, calendar from
  `darwin-calendar`.
- **Release**: PyPI Trusted Publishing; the empty GitHub repo `darwinalpha/darwin-fetcher` exists.
