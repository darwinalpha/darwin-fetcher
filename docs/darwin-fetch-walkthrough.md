# darwin-fetch (Reference Implementation) Fetch Stage — Source-Level Walkthrough

[简体中文](https://github.com/darwinalpha/darwin-fetcher/blob/main/docs/darwin-fetch-walkthrough.cn.md)

> Status: reference document for the fetch-stage implementation (step 3 of the project plan).
> All findings below come from reading `darwin-fetch/` at workspace state 2026-11-29. This
> reference project is **read-only**; nothing in it has been modified.

---

## 1. Scope of this document

`darwin-fetch` is a monolith with four stages — **fetch → clean → select → load**. This document
covers only the **fetch stage**, because `darwin-fetcher` is the replacement for that stage. The
clean and select stages were already extracted into published libraries (`darwin-cleaner`,
`darwin-merger`) in earlier tasks; the load stage (SQLAlchemy models + loaders) is out of scope
unless the user decides otherwise (see open question Q1).

Files studied (fetch stage only):

| Area | Files |
| --- | --- |
| Python entry | `scripts/fetch.py` (84) |
| Fetcher core | `fetchers/fetcher.py` (382), `result.py` (169), `writer.py` (297), `rate_limit.py` (72) |
| CLI actions | `fetchers/actions/{dates,load_type_params,print_types}.py` (175/85/97) |
| Adapters | `adapters/{base_adapter,adapter_manager,adapter_chunk}.py` (141/163/519) + five SDK adapters |
| Bootstrap / utils | `utils/{bootstrap,cli,dates,values}.py` (210/169/819/88) |
| Config (JSON) | `fetchers/fetcher.json`, `adapters/adapter.json`, `adapters/<src>/adapter.json` ×5, `config/settings.json` |
| Shell orchestration | `scripts/fetch_batch.sh` (314), `scripts/lib/{fetch_common,fetch_command,done,runner,batch,types,wrapper,proxy,stats,notify,lock,timeout}.sh`, `scripts/utils/{fetch_wrapper,check_fetch}.sh` (229/1571) |
| Tests | `tests/unit/*`, `tests/integration/*` |

Line counts in parentheses; total fetch-relevant code is roughly 8–9k lines including the shell
layer.

---

## 2. The two-tier architecture (most important structural fact)

The reference implementation's fetch stage is **not** a single program. It is two cooperating tiers:

```
┌──────────────────────────────────────────────────────────────────┐
│ Tier 2: shell batch scheduler (fetch_batch.sh)                    │
│   - selects (source, category, type) triples                      │
│   - expands dates into 3 nested loops (outer × middle × inner)     │
│   - pre-filters done / skip / fail checkpoints                     │
│   - retry, timeout, lock, proxy, stats, notification               │
│   - invokes Tier 1 once per task unit                              │
└───────────────────────────┬──────────────────────────────────────┘
                            │ one process per task unit
                            ▼
┌──────────────────────────────────────────────────────────────────┐
│ Tier 1: Python single-task entry (fetch.py)                       │
│   - bootstrap config + logging                                     │
│   - parse CLI, including dynamic params derived from --type        │
│   - render type config, check mindate / existing file              │
│   - call one SDK adapter once (or with internal pagination)        │
│   - write raw data + manifest, return exit code                    │
└───────────────────────────┬──────────────────────────────────────┘
                            ▼
                    data/raw/<src>/<path_dir>/<filename>.parquet
                    data/done/fetch/.../<filename>.json
```

**Implication for `darwin-fetcher`**: both tiers must be accounted for. A library that only
reproduces `fetch.py` will lose checkpoint/resume, date expansion, source parallelism and the
exit-code protocol that the batch layer depends on. Conversely, the shell layer is mostly generic
mechanics that the published `darwin-shell` already provides.

---

## 3. Tier 1 — `fetch.py` control flow (step by step)

`main()` in `scripts/fetch.py`:

1. `bootstrap()` — loads `.env`, library defaults `config/settings.json`,
   `conf.d/${APP_ENV}.json`, then project override `config/settings.json`; initialises logging.
   Any exception → exit 1.
2. `BaseFetcher()` — loads `fetchers/fetcher.json`, reads `fetcher.sources`, creates
   `AdapterManager` and loads one adapter config per source. Any exception → exit 1.
3. `parse_cli_safe(..., tolerate_unknown=True)` — parses CLI args from config. Unknown args are
   **warned and stripped one by one, then retried** (loop). `--help` / `--list_types` exit via
   `SystemExit`, converted to a return code.
4. `fetcher.fetch(final_args)` — **never raises**; all errors become `exit_code` on `FetchResult`.
   `KeyboardInterrupt` → 130; unexpected exception → 1.
5. `fetcher.write_result(result, final_args)` — **unconditional**: manifest is written even for
   empty and failed results. Failure here only downgrades a success (exit 0 → 1).
6. Return `result.exit_code`.

### 3.1 `BaseFetcher.fetch()` — the seven decision points

| # | Step | Behaviour | Exit code |
| --- | --- | --- | --- |
| 1 | Render config | `render_type_config(source, type, args)`; template render via `darwin_common.template.render_dict`; unrendered placeholders → error | 2 on failure |
| 2 | `mindate` gate | If `end_date < mindate` → skip, set `skipped_by_mindate` | 5 |
| 3 | Pre-check | If not `fake`/`overwrite` and target file exists → skip API, set `skipped` | 6 |
| 4 | Adapter lookup | Missing adapter → config error | 2 |
| 5 | Adapter call | `adapter.fetch(type_config.method, fake, options=..., **kwargs)` | 0 / 3 / 4 / 1 |
| 6 | Empty result | Treat as **success** with `empty=True` | 0 |
| 7 | Exception mapping | Auth→4, RateLimit→3, Network→3, Data→1, unknown→1 | see row |

Two details worth preserving:

- **Config is rendered before any skip decision**, because `Writer` needs the rendered config to
  compute the target path even when the API call is skipped.
- **`options` is injected into type config** with `interval_ms` from `resolve_rate_limit()`
  (seconds → milliseconds) only if not already present. This is how shell `--sleep` eventually
  reaches the SDK adapter's pagination sleep.

### 3.2 `render_type_config()` — parameter normalisation order

The order is significant and must be preserved:

1. `normalize_dates_in_params(args)` — `date/start_date/end_date` → `YYYY-MM-DD`.
2. `ensure_year_month_in_params(args)` — derive `year`/`month` keys used by path templates.
3. `compact_dates_in_params(args)` — add compact `YYYYMMDD` variants (`date_c`, `year_c`, etc.).
4. Inject `options.interval_ms` (see above).
5. `render_dict(type_config, args)` — `${...}` / `{...}` template expansion.
6. `log_unrendered()` — any remaining placeholder → `RuntimeError` → exit 2.

### 3.3 `FetchResult` and `FetchSummary`

`FetchResult` fields: `success`, `empty`, `data_type`, `source`, `df`, `fake`, `files`, `errors`,
`exit_code`, `metadata`. Derived properties: `rows`, `status`, `failure_reason`.

`status` mapping:

- `skipped` if `metadata["skipped"]`
- `empty` / `success` when `success=True`
- otherwise `failure_reason` from exit code: 1→`data_error`, 2→`config_error`, 3→`rate_limited`,
  4→`auth_failed`, 124→`timeout`, 130→`interrupted`, else `unknown_error`.

`FetchSummary` aggregates multiple `FetchResult`s (total/success/failed/empty/success_rate).

### 3.4 `Writer` — data and manifest semantics

- Parquet is written by `darwin_common.store.parquet.ParquetStore(compression="zstd",
  write_metadata=False)`. **The library writes no metadata**; `Writer` owns the manifest.
- Atomic write: `<path>.tmp.<pid>` → `rename(path)`; temp file removed on failure.
- `fake=True` writes nothing to disk.
- CSV mode uses `utf-8-sig`; suffix switching rules are in `add_suffix()`.
- Default manifest path: `<data_path>.meta.json`; `--manifest PATH` overrides.
- Manifest fields (flat JSON): `run_id`, `status`, `exit_code`, `rows`, `columns`, `data_path`
  (relative to `PROJECT_ROOT`, POSIX separators), `data_hash` (`sha256:<hex>`),
  `data_size_bytes`, `started_at`, `finished_at`, `duration_seconds`, `error`.
- **Metadata provenance rule**: when a new parquet is written, rows/columns/hash/size come from
  the in-memory result; when the parquet already exists (skip cases), they are **re-read from the
  parquet file** (`pyarrow` first, `pandas` fallback).
- `run_id` = `RUN_ID` env var or generated `<ts>-<pid>-<source>-<type>`.

`write_result()` has four branches:

| Result state | Data file | Manifest |
| --- | --- | --- |
| `skipped_by_mindate` | none | none (shell writes `skip.*`) |
| `skipped` (file exists) | none | yes, metadata rebuilt from parquet |
| success with data | parquet (atomic) | yes |
| empty / failed | none | yes (error recorded) |

---

## 4. Configuration system

### 4.1 Layering (`bootstrap.py`)

```
1. src/darwin_fetch/config/settings.json      (defaults, _mount="")
2. src/darwin_fetch/config/conf.d/${APP_ENV}.json
3. <project>/config/settings.json              (user override)
then: add_config(fetchers/fetcher.json), add_config(adapters/<src>/adapter.json) per source
```

The config DSL used by the reference `darwin-common.config` has directives `_mount`, `_imports`,
`_merge`, and `${...}` references with `_self` scoping. Example:
`"_merge": "${_self.fetch.defaults.daily}"`.

> **Migration risk**: the published `darwin-config` uses a different DSL
> (`import` / `merge` / `mount` bare keywords, `${this.x}` references). The reference JSON files are
> **not** directly loadable. This is open question Q2.

### 4.2 `fetcher.json` — the CLI contract

`fetcher.sources = ["tushare","ftshare","tickflow","baostock","ohlcvault"]`.

`cli_args`: `source`*, `type`* (with `action=load_type_params`, `depends_on=["source"]`),
`overwrite`, `fake`, `csv`, `outfile`, `manifest`, `list_types` (action `print_types`).

`other_args` (dynamically selected by `--type`): `symbol`, `index`, `date`, `year`, `level`,
`level3`, `start_date`, `end_date`, `publisher`, `board`.

### 4.3 `adapter.json` — the type registry

Common defaults in `adapters/adapter.json` define five **categories**, each a template with
`category`, `exchange`, `path_dir`, `filename`, `cli_args`, `loop`, `item_arg`:

| Category | Meaning | `path_dir` template | `filename` | CLI args | Has inner loop |
| --- | --- | --- | --- | --- | --- |
| `daily` | all symbols, one day | `{type}/{year}` | `{date_c}` | `date` | no |
| `hist` | one symbol, date range | `{type}/{start_date_c}_{end_date_c}` | `{symbol}` | `symbol,year,start_date,end_date` | yes (`loop`) |
| `single` | one symbol, one day | `{type}/{year}/{date_c}` | `{symbol}` | `date,symbol` | yes |
| `meta` | metadata snapshot | `{type}/{date_c}` | `{type}` | `date` | sometimes |
| `realtime` | realtime snapshot | `{type}/{date_x}` | `{time_x}` | none | no |

Per-source `adapter.json` adds `fetch.types.<name>` entries with `_merge` from a category
default, plus `method`, `kwargs`, optional `mindate`, `enabled`, `loop`, `item_arg`, `exchange`.
Type counts: tushare 27, ftshare 20, ohlcvault 12, baostock 11, tickflow 8 (78 total; ~10 disabled).

Rate limit resolution order (per field): type level → source level → global level → hardcoded
fallback `{interval:2, retry_interval:5, max_retries:3, retry_backoff:2.0}`.

---

## 5. Adapter layer — what `darwin-collector` already covers

### 5.1 Reference contract

`BaseAdapter.get_source_name()` + `fetch(method, fake, options=None, **kwargs)` → DataFrame.
Exceptions: `AdapterAuthError`, `AdapterRateLimitError`, `AdapterNetworkError`, `AdapterDataError`.
`mark_unavailable()` on auth failure. Each adapter classifies SDK errors by keyword matching.

### 5.2 Pagination / chunking (`adapter_chunk.py`)

Four generic algorithms, all **call-function based** and **value replacement only** (never add
or pop keys — a deliberate contract):

| Function | Trigger | Algorithm |
| --- | --- | --- |
| `fetch_paginated` | `options.max_lines` | Call `[start,end]`; if `len==max_lines`, take `min(date_field)`, retry `[start, min-1]`; stop when `<max_lines`, empty, or oldest ≤ start |
| `fetch_all_pages` | `options.page_size` | `page=1..max_pages`; stop on empty or `len<page_size` |
| `fetch_chunked_days` | `options.chunk_days` | Split into N-day chunks, iterate **newest → oldest**, stop after `max_empty_chunks` (default 3) consecutive empties |
| `fetch_chunked_months` | `options.chunk_months` | Same but natural-month aligned, replaces `since_ts_millis/until_ts_millis` |

Used by: tushare (`fetch_paginated`), ftshare (all four), tickflow (`merge_chunks` after its own
day chunking).

### 5.3 Overlap with published `darwin-collector` 0.1.3

`darwin-collector` already implements: adapter registration, `CollectRequest`/`CollectResult`,
retry/rate-limit/key-rotation/pagination policies, and built-in adapters for **all five
sources plus finzdata and yfinance**. Its pagination modes (`none`/`adapter`/`framework`) and
chunk strategies (`max_lines`, `chunk_months`, `chunk_ms`, `paginate`, `chunk_days`) map almost
1:1 to `adapter_chunk.py`.

**Conclusion**: Tier 1 should delegate SDK access to `darwin-collector` rather than port
`adapters/*.py` and `adapter_chunk.py`. `darwin-fetcher` keeps only the orchestration, result
model, writer and config/CLI layer.

Key differences to bridge when delegating:

| Reference implementation | darwin-collector |
| --- | --- |
| `adapter.fetch(method, fake, options, **kwargs)` | `manager.collect(CollectRequest(source, method, params, options, policies, credentials, fake))` |
| `FetchResult.df` (one DataFrame) | `CollectResult.frames` + `to_dataframe()` |
| Exception classes with no context | Typed exceptions carrying `source`/`method`/`attempt` |
| Token from env var inside adapter | Credentials passed in by caller (library never reads env) |
| `fake=True` skips SDK call | `fake=True` skips `collect_once()` but **still runs `ensure_ready()`** (baostock login) |
| Rate limit from config file | `RateLimitPolicy` passed in `policies` |

---

## 6. Dates and trading calendar (`utils/dates.py`, 819 lines)

- Uses `exchange_calendars` (third-party) with map SSE→XSHG, SZSE→XSHG, HKEX→XHKG,
  NASDAQ/NYSE/AMEX→XNYS, TSE→XTKS, KRX→XKRX. Module-level cache.
- A static CSV `scripts/conf/stock_calendar.csv` (columns `exchange,cal_date,is_open,pretrade_date`)
  supplements pre-2006 dates that `exchange_calendars` lacks.
- `get_last_trading_day(exchange, cutoff_hours=3.0)`: if today is a session and current UTC time
  ≥ session close + 3h → today; else previous session. This "data-ready cutoff" is a business
  rule, not a generic datetime helper.
- Public API: `get_last_trading_day`, `get_trade_date`, `is_trading_day`, `previous_sessions`,
  `sessions_in_range`, `next_session`, `normalize_date`, `compact_date`,
  `parse_date_range_from_year/date`, `normalize_dates_in_params`, `compact_dates_in_params`,
  `ensure_year_month_in_params`, `validate_date_params_mutually_exclusive`, `normalize_date_input`,
  `chunk_months_range`, `chunk_days_range`, `date_to_millis_start/end`.

> `darwin-shell`'s `datetime.sh` explicitly excludes trading calendars. The trading-calendar
> logic must therefore be owned by `darwin-fetcher` (open question Q3: port as-is vs simplify).

### CLI date actions (`fetchers/actions/dates.py`)

- `expand_date_to_range`: `--date` → `{date, start_date, end_date}`; if no value → last trading day.
- `expand_year_to_range`: `--year YYYY` → Jan 1 … Dec 31.
- `handle_start_date` / `handle_end_date`: fill the missing end (default last trading day) or
  start (default `1990-12-19`) respectively.
- All four run `validate_date_params_mutually_exclusive` first: `date`/`year`/`start_date`+
  `end_date` are mutually exclusive.

---

## 7. Tier 2 — shell batch scheduler

### 7.1 Top-level flow (`fetch_batch.sh` → `fetch_common.sh`)

1. `fetch_init()` → `bootstrap_init()`; init stats + cleanup hooks (`notify_send`, `proxy_stop`).
2. `fetch_load_types()` → invoke `fetch.py --list_types`, capture machine-readable lines from
   after the `---` separator:
   `source:category:type:interval=,retry_interval=,max_retries=,retry_backoff=,loop=,item_arg=,exchange=,enabled=`
3. `fetch_match_types()` → filter by `--source`, `--no_source`, `--type`, `--no_type`, `--cat`.
4. `fetch_run_batch()` → `batch_parallel --groups "$SOURCES" --group-handler fetch_handle_group`.
5. `fetch_handle_group(source)` → group matched types by `category`, then by `exchange`; for each
   group resolve dates by category; run `batch_run` with three loops:
   - outer = dates (`daily`/`single`/`realtime`) or `start_end` (`hist`) or one snapshot date (`meta`)
   - middle = type
   - inner = symbol from `loop` function (`hist`/`single`/`meta` only)
6. `fetch_handle_task(a,b,c)` → build unit date key + filename, compute manifest path, check
   checkpoint, assemble args, call `run_task`, record stats, sleep `interval`.

`--limit` mapping depends on category: `daily|single|realtime` → `limit_outer`;
`hist|meta` → `limit_inner`. Explicit `--limit_outer/middle/inner` wins.

### 7.2 Checkpoints (`done.sh`)

```
data/done/<stage>/<source>/<type>/<date_c>/<filename>.json         success / empty
data/done/<stage>/<source>/<type>/<date_c>/fail.<filename>.json    failed (retryable)
data/done/<stage>/<source>/<type>/<date_c>/skip.<filename>.json    skipped permanently
```

`date_c`: `daily`/`single` → `YYYYMMDD`; `hist` → `<start_c>_<end_c>`; `meta` → run date.
`done_unit_is_complete()` checks plain or `skip.` file only; `fail.*` is **not** complete (so it
gets retried). `get_items_for_type()` does one `ls` of the done dir + set difference to find
pending symbols efficiently (avoids per-file IO).

### 7.3 Wrapper + runner (`fetch_wrapper.sh`, `runner.sh`, `wrapper.sh`)

- Wrapper receives `--manifest <real path>`, does its own idempotency check
  (exists → 6, `skip.` → 5), then acquires a lock **keyed by manifest hash** — deliberately by
  resource, not by command args, because the same target can be expressed by different args.
- Writes temp manifest `<real>.tmp.<pid>`, invokes `fetch.py --manifest <tmp>`.
- Result handling: 0/6 → write `cmd` into manifest + atomic `mv` to real path; 5 → delete tmp +
  touch `skip.*`; 130 → delete tmp, no marker; other → move tmp to `fail.*` (with `error`), or
  write minimal `fail.*`; `retry_count` increments on each failure (used by `--fix_fail`).
- Realtime types write `cmd=""` (snapshot not replayable).
- `run_task()` adds `--manifest`, handles timeout/proxy, retries **only exit code 3** with
  `retry_interval × backoff^n` up to `max_retries`; 0/5/6/130 return immediately.

### 7.4 Exit-code protocol (shared contract between tiers)

| Code | Meaning | Retried? | Checkpoint |
| --- | --- | --- | --- |
| 0 | success or empty | no | success manifest |
| 1 | business/data failure | no | `fail.*` |
| 2 | config error | no | `fail.*` |
| 3 | transient (rate limit / network) | **yes** | `fail.*` after exhausted retries |
| 4 | auth failure | no | `fail.*` |
| 5 | not supported by source / mindate | no | `skip.*` |
| 6 | file already exists | no | manifest rebuilt from parquet |
| 7 | same-resource lock busy | no | none |
| 124 | timeout | no | `fail.*` |
| 130 | interrupted | no | none |

> This protocol is the **integration contract** between the Python entry and the shell layer.
> If `darwin-fetcher` changes any code meaning, both tiers must change together.

---

## 8. Dependency gap — `darwin-common` is not on PyPI

The reference fetch code imports from `darwin_common` in nine modules:

| Reference module | Needed capability | Published replacement |
| --- | --- | --- |
| `darwin_common.config` | layered config, `_mount`/`_imports`/`_merge` | `darwin-config` 0.3.3 (different DSL) |
| `darwin_common.logging` | `configure_logging`, `get_logger` | `darwin-logger` 0.1.3 |
| `darwin_common.template` | `render_dict`, `log_unrendered` | `darwin-config` references (partial) or local implementation |
| `darwin_common.cli` | `CliApp`, `Param`, dynamic actions | `darwin-cli` 0.3.2 |
| `darwin_common.store.parquet` | `ParquetStore` (zstd, no metadata) | none — thin local writer over pyarrow/pandas |

Other third-party dependencies in the reference fetch: `pandas`, `pyarrow`, `baostock`, `tushare`,
`ftshare`, `tickflow`, `ohlcvault`, `exchange_calendars`, `python-dotenv`, `dateutil`.
`darwin-collector` already declares the SDKs as optional extras, so `darwin-fetcher` should
depend on `darwin-collector[baostock]` (and optionally other extras) rather than on SDKs directly.

---

## 9. Candidate responsibility split for `darwin-fetcher`

| Concern | Owner |
| --- | --- |
| SDK calls, retry, rate limit, pagination, key rotation | `darwin-collector` |
| CLI parsing, dynamic params, actions, constraints | `darwin-cli` |
| Config layering and references | `darwin-config` |
| Logging | `darwin-logger` |
| Batch scheduling, lock, file ops, JSON edits, notify | `darwin-shell` (mechanics) |
| Type registry / config files (78 types) | `darwin-fetcher` (data) |
| Trading calendar + date expansion business rules | `darwin-fetcher` |
| Render config → skip decisions → collect → write raw + manifest | `darwin-fetcher` |
| FetchResult / FetchSummary / exit-code mapping | `darwin-fetcher` |
| Checkpoint path / done / fail / skip semantics | `darwin-fetcher` (policy over darwin-shell file ops) |
| Clean / select / load stages | out of scope (already separate libraries) |

---

## 10. Open questions (need user decision before step 2)

- **Q1 — Scope**: confirm `darwin-fetcher` covers the fetch stage only (Python entry + shell
  batch), leaving clean/select/load to `darwin-cleaner`/`darwin-merger`/future work?
- **Q2 — Config DSL**: port the 78 type configs to `darwin-config`'s new DSL, or keep the reference JSON
  format and implement a small loader locally?
- **Q3 — Trading calendar**: keep `exchange_calendars` + static CSV as-is, or simplify to a
  smaller dependency?
- **Q4 — Shell tier**: build it in step 2 together with the Python tier, or deliver Python first
  and add batch scheduling in a later step?
- **Q5 — baostock first**: confirm step 3 should target `baostock stock_daily` for the live
  smoke test (no token needed), with `darwin-collector` doing the SDK call?
- **Q6 — Manifest compatibility**: keep the exact manifest field names and done-directory
  layout so existing `data/` checkpoints remain valid, or define a new contract?
