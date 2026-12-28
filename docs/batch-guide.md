# Three-Tier Batch Pipeline Guide (fetch)

> shell orchestration -> wrapper checkpoints/retries -> python single task.
> Authoritative checkpoint contract: [done-contract.md](done-contract.md);
> decisions: `docs/HANDOFF.md` section 10 (D12/D16/D19/D20). Chinese version:
> [batch-guide.cn.md](batch-guide.cn.md).

## 1. Tier responsibilities

```
fetch_batch.sh        orchestration: match the full (source, type) matrix, run
                      source groups in parallel, units serial inside a source
  └─ fetch_wrapper.sh wrapper tier: checkpoint gate + writes (the only writer),
                      invokes the python CLI
       └─ darwin-fetch python tier: one collection task -> parquet + manifest
          -> exit code (stateless, never touches data/done)
```

| Tier | Does | Does not |
|---|---|---|
| Orchestration `scripts/fetch_batch.sh` | (source, type) matching, trading-day expansion (darwin-calendar), symbol lists (darwin-symbols), per-source grouping, result aggregation | read/write checkpoint contents, understand manifests |
| Wrapper `scripts/fetch_wrapper.sh` | four-prefix gate + mutually-exclusive writes, exit-6 idempotent backfill, invoke python | loop/concurrency, collection |
| Python `darwin-fetch` | auth, rate limiting, collection, parquet+manifest | read or write `data/done` (D19) |

## 2. Quick start

```bash
# One unit (debugging): daily cross-section
bash scripts/fetch_wrapper.sh --source baostock --type stock_daily --date 2026-11-27 --root /data

# One unit: hist type (per symbol + range)
bash scripts/fetch_wrapper.sh --source tushare --type stock_hist \
    --symbol 600000.SH --start-date 2026-01-01 --end-date 2026-01-31 --root /data

# Replay one unit: read the done record's cmd and rerun it (--overwrite added)
bash scripts/fetch_wrapper.sh --run data/done/fetch/baostock/stock_daily/20261127/done.20261127.json \
    --root /data
# Same for clean/select/derive wrappers:
bash scripts/clean_wrapper.sh --run data/done/clean/baostock/stock_daily/20261127/done.20261127.json --root /data

# Batch: match every enabled type (across sources; sources in parallel,
# units serial within each source)
bash scripts/fetch_batch.sh --start-date 2026-11-25 --end-date 2026-11-27 --root /data

# Batch: narrow with filters (--source/--no-source/--types/--no-types, comma lists)
bash scripts/fetch_batch.sh --source ftshare,tushare --types stock_snapshot,stock_daily \
    --start-date 2026-11-25 --end-date 2026-11-27 --root /data

# Batch: hist types (--symbols auto pulls the list from darwin-symbols)
bash scripts/fetch_batch.sh --source tushare --types stock_hist,stock_adj_hist \
    --start-date 2026-12-01 --end-date 2026-12-31 --symbols auto --root /data
```

Environment variables: `DARWIN_FETCHER_PYTHON` (interpreter),
`DARWIN_FETCHER_BIN` (CLI invocation; default resolves `darwin-fetch`, falling
back to `python -m darwin_fetcher.share.fetch`), `DARWIN_FETCHER_DONE_DIR` (default
`data/done/fetch`), `DARWIN_FETCHER_JOBS`, `DARWIN_FETCHER_CALENDAR`
(explicit calendar override; the default is derived from the type region).

## 3. Parallelism model (old-fetch parity)

- **Matching**: all enabled `(source, type)` pairs are enumerated from the
  adapter matrix, then filtered by `--source S1,S2` / `--no-source` /
  `--types t1,t2` / `--no-types`; no filters means everything.
- **Across sources**: one background group per source; `--jobs N` caps the
  number of concurrent groups.
- **Within a source**: strictly serial (one wrapper/CLI process at a time),
  so the python-side `rate_limit.interval` is honoured exactly - unit-level
  parallelism would multiply the request rate by N and defeat source quotas.
  Each source group runs through the shared executor `dfx::worker::run`
  (darwin-shell `process::parallel`) with `max-parallel=1`; future clean
  groups reuse the same executor with a different `max`.
- **Expand/execute decoupling (D24)**: `dfx::batch::expand` is pure - it writes
  only `task_id|source|type|args` to stdout, no disk writes and no wrapper
  calls. `--print-tasks` prints the task list without fetching, so filters
  and calendar expansion can be checked offline.
- Expansion rules below; loop types without `--symbols` fail with exit 2.

## 4. Unit expansion (orchestration tier)

| Shape | Unit granularity | Dates | Symbols |
|---|---|---|---|
| Cross-section (no `loop` key) | 1 type x 1 trading day | `trading_days_in_range(start, end, calendar)` | n/a |
| Loop (`loop` key in config) | 1 type x 1 symbol (whole range in one call) | `--start-date/--end-date` passed through | `--symbols auto` (the `loop` value is a darwin-handler reference dispatched to a loop handler; region from the type-name prefix cn/hk/us; empty loop uses the default auto stock universe, `no_bj` and other handlers filter or switch universe) / file / comma list |

Calendars derive from the type region: cn->SSE, hk->HKEX, us->NYSE,
global->WEEKEND (global index types span 13 markets with no single exchange
calendar; they rest only on Sat/Sun, so expansion yields every weekday,
`--calendar` / `DARWIN_FETCHER_CALENDAR` override). A pinned `--date` that is
not a trading day is skipped by default (`--skip-non-trading-day` default on;
`--no-skip-non-trading-day` opts out; a calendar unknown to exchange-calendars
is never skipped: only a decisive non-trading answer skips. yfinance's
`gold_us_hist` is COMEX gold, whose full-day holidays match NYSE's exactly
(CME defers to NYSE/SIFMA), so the config maps its exchange to `NYSE`).
Disabled types are skipped (`SKIP-TYPE`); weekend/holiday
ranges produce no units (`nothing to do`).

### 4.1 cli_args pre-validation

Batch expansion has exactly two supply shapes: cross-section units carry
`--date` only, loop units carry `--symbol --start-date --end-date`. Before
expanding, each type's `cli_args` are checked against its shape; types whose
arguments cannot be supplied are NOT expanded - the batch logs
`SKIP-TYPE <source>/<type>: --<arg> is required but batch expansion cannot
supply it` (with a pointer to running the type via `fetch_wrapper.sh` with
explicit args) and counts them as `config_skips` in the BATCH line and
`config_skip=N` in the SUMMARY. This prevents such types from silently
entering the batch and failing unit by unit with exit 2 at the wrapper tier.

Manual-only enum types are `enabled: false` (`enabled` = participates in
`--cat` wildcard), so they never produce `config_skip` under `--cat`:

- enum-parameter types (`zzshare/stock_plate_rank_daily`,
  `stock_finance_pit_daily`, `stock_ths_*_meta` and
  `ftshare/stock_em_board_members_meta`): batch expansion cannot pick the
  required `--plate-type` / `--finance-table` / `--board-kind` /
  `--board-code` value; run them via `fetch_wrapper.sh` with explicit args.

New configs whose `cli_args` exceed the supply sets above are caught by the
config contract test `test_every_enabled_type_is_batch_expandable`
(tests/unit/test_config.py): set `enabled: false` or adjust the config; no
allowlist exemption for enabled types.

## 5. Wrapper checkpoint decisions and writes (D19 contract)

1. **Path resolution**: the wrapper calls `darwin-fetch --resolve-paths`
   (TSV: data_path, manifest_path, date_key, filename) - path templates are
   defined in python only;
2. **Gate**: any of `done./skip.` present, or `empty./fail.` with their
   cumulative shared 3-attempt budget exhausted (or an `empty.` from an
   earlier UTC day) -> return exit 6 (`processed`); `--overwrite` clears every
   variant of the unit first and resets attempts to 1;
3. **Invoke python**: exit code passes through; `started_at/finished_at`
   recorded by the wrapper;
4. **Checkpoint = pure function of (exit code, manifest)**:
   - 0 + rows>0 -> `done.`; 0 + rows=0 -> `empty.` (rows from the manifest);
   - 5 -> `skip.`; 1/2/3/4/7/unknown -> `fail.`; 130 -> no record;
   - **exit 6**: verify the manifest `status` is success/empty -> backfill
     `done.` (idempotent rebuild), otherwise warn and skip;
   - record fields: `stage/unit/source/type/exit_code/status/rows/error/
     started_at/finished_at/attempts/manifest` - rows/status/error come from
     the manifest, `manifest` stores a root-relative reference, and `attempts`
     is the cumulative shared count of `fail.`/`empty.` for this unit across
     all UTC days;
5. **Last stdout line** is machine-readable: `WRAPPER_RESULT\t<exit>\t<prefix>\t<unit>`.

## 6. Scheduling (D16 twice-a-day + D22 empty retry + cumulative budget)

See `cron/fetch.cron.example`: regular types run twice per trading day - the
first pass as early as possible, then a catch-up pass 2 hours later. Five groups
follow this pattern: global/gold 08:45→10:45, US daily 10:00→12:00, A-share
snapshot 15:15→17:15, A-share daily/single 15:45→17:45, HK daily 16:45→18:45.
The first pass uses `--date` (today for A/HK/snapshot, yesterday for US and
global/gold). The second pass uses
`--start-date "$(date -d "$(date +\%Y-\%m-01) -1 month" +\%F)" --limit 3`.
The A/HK group and US daily 12:00 (snapshot 17:15, daily/single 17:45, HK daily
18:45, US daily 12:00) add an explicit `--end-date "$(date +\%F)"` so **today is
included**, allowing a second chance when the first pass ran before data was
ready (at 12:00 Beijing time the US session has not opened yet, so an empty
result is retried by the next day's 10:00 first pass under the cross-day
budget). global/gold 10:45 omits `--end-date`, so the upper bound defaults to
the WEEKEND calendar's **previous workday (never today)** - overseas data for
today is not ready at 10:45 Beijing time. For
daily/single/snapshot, `--limit 3` maps to `limit-outer` (date count): dates
are newest-first and `done.`/`skip.` dates do not count, so it backfills the 3
most recent dates that still have unfinished work. The
second pass relies on the checkpoint protocol: `done.`/`skip.` skip; `fail.`
and `empty.` share a **3-attempt cumulative budget** (default
`DFX_DONE_MAX_ATTEMPTS=3`, never reset by a new UTC day) and retry while it
is not exhausted. Once exhausted, no automatic retry ever happens again (batch,
prefilter and `repair_fetch` enforce the same cap). `empty.` also becomes
terminal the next day (D22). On a retry the wrapper forces `--overwrite`
(otherwise python exits 6 on the existing data file and the retry never
re-queries the source - see `docs/done-contract` section 2). Calendars derive
from the type region; `DARWIN_FETCHER_CALENDAR` overrides.

**`enabled` vs. crontab (2026-12-26)**: `enabled: true|false` means "should
this type run under a `--cat` wildcard", not "is this type runnable". Cron
lines use exactly one selector style, mutually exclusive: `--cat <category>`
(wildcard, only `enabled: true`, no `--types`) or `--types <type>` (explicit
pin; resurrects `enabled: false` types; no `--cat`). `--source` is only an
extra source filter and does not affect the enabled gate; `--no-types` is no
longer needed. Types on their own cron lines (`stock_snapshot`,
`stock_hist_5m`, US/HK daily, global index/gold) are therefore `enabled:
false`. `yfinance` is disabled at both source and type level until VPN access
is configured. Cron needs neither `bash` (scripts are +x) nor `--root` (the
`cd` sets the working directory and batch passes `--root` to inner wrappers).

**Pacing ownership (2026-12-27)**: two non-overlapping layers, both in python —
`rate_limit.interval` (seconds) spaces consecutive fetch **units** of one source
(`fetcher.run_fetch` measures from the previous collect's end, so a resident
worker does not add request latency on top), while `rate_limit.page_interval`
(seconds, default 0) spaces SDK calls **within** one unit via
`RateLimitPolicy.interval_ms`. `--sleep SEC` explicitly overrides `interval`
(`0` disables) and flows batch → wrapper → python CLI / worker payload field 14;
the shell never sleeps itself. `finzdata` uses `interval=2`: the meta cron runs
Mon-Fri 03:10 with `--limit 300 --date "$(date -d "$(date +\%Y-\%m-01) -1 month" +\%F)" --no-skip-non-trading-day`,
600 calls/day (2 types x 300) staggered from the Saturday hist run, leaving 400
calls of headroom under the single-key 1000/day quota.

## 7. Troubleshooting

- **Retry failed units**: rerun the batch; `fail.`/`empty.` units within the
  cumulative budget retry automatically; force a refetch with `--overwrite`;
- **Rebuild the done tree**: delete `data/done/fetch` and rerun the batch -
  every unit is backfilled via exit 6 and fetch facts are rebuilt from the
  manifests; `cmd` and invocation timestamps are batch context and come back
  as `cmd: []` / `rebuilt: true`, so byte-identical rebuild is not promised;
- **Hangs**: the wrapper installs no traps; Ctrl-C makes python return 130
  and the wrapper writes no record;
- **Batch output**: each wrapper's full output lives in a temp directory
  (removed when the batch ends). Each failed unit is reported exactly once as
  `[WARNING] FAIL <unit> (exit=...)` (by the wrapper for fetch, by the batch
  for clean/select), and the batch only emits `SUMMARY` counts (no per-unit
  re-echo or `FAILED UNITS` line). A unit that produced no DONE/FAIL line at
  all is reported by the batch as `NO-RESULT`. For debugging run the wrapper
  directly.

## 8. Clean stage (three tiers + two entry points)

The clean stage turns fetch outputs into contract-shaped standard tables,
mirroring the fetch structure and converging on one unit path:

```
fetch_batch.sh ------+     (default: sets DFX_EVENT_QUEUE_DIR and drains per unit)
                     +-> clean_consumer.sh (leases fetch-done events, low-latency)
utils/clean_consumer -+-> clean_wrapper.sh (freshness gate -> darwin-clean ->
                     |    checkpoint write -> event_kind=clean emission)
clean_batch.sh ------+    +-> darwin-clean (unit tier: fetch done ->
                             darwin-cleaner engine -> data/clean outputs)
```

`fetch_batch.sh` **enables** `utils/clean_consumer.sh` by default: every fetched
unit emits a fetch-done event and is drained inline (`--max 1`), with a final
sweep at the end. `--no-clean` / `--dry-run` restore fetch-only behaviour; an
explicit `DFX_EVENT_QUEUE_DIR` redirects to a shared spool. `clean_batch.sh`
remains the reconciliation backstop. On startup the consumer reclaims leases
older than `DFX_QUEUE_LEASE_MINUTES` (default 15), so jobs stranded by a crash
return to pending; fresh leases are left alone.

### 8.1 Layout

- Input unit = one fetch done record (`done.` prefix, carries `data_hash`);
- raw input = the raw parquet the record's `manifest_path` points at;
- clean output = `data/clean/{clean_type}/{source}/{date_key}/{filename}.parquet`
  (old-fetch aligned: clean_type is the top-level key because the select
  stage is source-agnostic — one clean_type's multi-source data is handled
  together in a single directory tree; date_key mirrors the raw tree.
  Filename matches raw: `{date_c}` cross-section, `{symbol}` hist);
- sidecar manifests live beside each output (rows/columns/data_hash/params);
- clean checkpoints = `data/done/clean/{source}/{type}/{date_key}/{prefix}{filename}.json`
  (the fetch done tree mirrored with the stage segment swapped), recording
  `source_data_hash`, `outputs[]`.

### 8.2 Freshness (mtime scan + wrapper hash gate, two tiers)

The batch scan must scale to hundreds of thousands of records, so freshness
is decided in two tiers (isomorphic to old-fetch's `--newer` pre-filter +
`--change` hash arbitration):

1. **scan tier (stat-only)**: `find -printf '%T@'` lists both done trees
   (fetch, clean); one awk join marks a unit stale when its clean checkpoint
   is missing or older than the fetch done record's mtime. This tier walks
   the whole forest but parses zero JSON — the only part whose cost scales
   with tree size;
2. **wrapper tier (authoritative gate)**: a `done.`/`empty.` checkpoint is
   terminal only while `source_data_hash` == the fetch record's `data_hash`.
   Disagreement makes the unit stale: re-clean (the wrapper passes
   `--overwrite`). `fail.` always retries; `skip.` is always terminal. The
   hash only applies at this tier (the few units the scan selected), avoiding
   clock and copy races.

Consequences: the gate is hash-only BY DESIGN. No rule fingerprint is
computed or compared — that would cost one python startup (pandas import)
per unit and dominate large sweeps. Contract/rule changes therefore do NOT
invalidate existing outputs by themselves: re-drive affected units with a
`clean_batch.sh --all` sweep or `--overwrite` (manual policy). An
idempotently re-written fetch record (same content, newer mtime) is judged
fresh by the wrapper (exit 6), which then touches the checkpoint to converge
mtimes so later sweeps stop selecting it.

Empty semantics: a fetch that succeeded but replied 0 rows cleans to a
0-row output (darwin-cleaner `allow_empty`) and the checkpoint becomes
`empty.` — an expected state, not a failure. Whether empty units are ever
retried is downstream's concern, not the fetcher's.

### 8.3 Contracts and mappings

- Contracts live in `config/clean.d/*.json` (migrated from old-fetch, DSL
  keys adapted to darwin-config's `mount`/`import`/`merge`/`this`); the
  shared base contract (`stk_base.json`) is unioned application-side. The
  engine is the standalone **darwin-cleaner** library;
- fetch type -> clean type mappings live in each source's
  `config/cleaners/{source}.json` under `clean.types` (plus
  `clean.field.mapping`/`transform`/`value_map`/`filter`/`json_extract`/
  `context` field rules);
- `clean.context` declares `target column <- fetch done record field`.
  `cleaner.resolve_context()` resolves actual values, passed as middleware
  params (mirroring old-fetch's source-specific `cleaners/middlewares/`).
  `src/darwin_fetcher/middlewares/{source}.py` (next to `actions/`; common
  fillers in `_common.py`, fixed-order aggregation in `__init__.py`) fills
  missing columns at engine order=16 (after field_transform, before
  type_conversion), early-returning
  when the column already exists. Covered: ftshare `stock_snapshot`
  (trade_date<-unit), `etf_hist` (symbol<-unit; trade_date derived from
  `ts_millis` at UTC+8), ohlcvault `stock_hk_hist` (symbol<-unit), massive
  `stock_us_hist` (epoch-ms `t` -> date, symbol<-unit), yfinance hist/daily
  (Date -> date, tuple column labels flattened), finzdata valuation
  (symbol<-unit). `ReadOptions.columns` adds `ts_millis`/`t` (middleware-only
  inputs); yfinance reads the full schema.
- Contracts are fully migrated: 32 contracts including the `stk_base`/
  `stk_meta` shared bases; mappings cover baostock/tushare/ftshare/ohlcvault/
  tickflow plus the three US sources (only types with an existing contract;
  profile/info/financials/fundamentals without contracts are skipped). Config
  contract tests guard mapping/contract consistency.

### 8.4 Commands

```bash
# Single unit
clean_wrapper.sh --fetch-done data/done/fetch/baostock/stock_daily/20261127/done.20261127.json [--root DIR]

# Batch reconciliation (default: stale/un-cleaned only; --all re-cleans)
clean_batch.sh [--source S1,S2] [--types T1,T2] [--date 20261127,...]
               [--clean-type stk_ohlcv] [--limit N] [--jobs N] [--all] [--print-tasks]

# Consumer (drain-once: lease fetch-done events -> clean -> ack/fail)
scripts/utils/clean_consumer.sh --queue data/queue/fetch-done [--root DIR] [--max N]

# Clean event consumer (drain-once: lease clean events -> update watermarks)
scripts/utils/clean_event_consumer.sh --queue data/queue/clean [--root DIR] [--max N]

# Watermark backstop: no queue consumption, rebuild from the clean checkpoint tree
scripts/utils/clean_event_consumer.sh --rebuild [--root DIR]
```

### 8.4.1 Resident stage worker (clean / select / derive)

`clean_batch.sh`, `select_batch.sh` and `derive_batch.sh` start one resident
`worker_server` process per run (handler `darwin_fetcher.worker_stages:handle`).
The wrapper sends `clean|…` / `select|…` / `derive|…` requests over the shared
file-spool transport instead of spawning a fresh `python -m` per unit, so the
~2.5 s `pandas`/`duckdb` import cost is paid once per batch. A 19-unit smoke
run measured 125 s → 94 s (~1.33x); larger single-day batches benefit more.

```bash
# Opt out: one python process per unit (the old behaviour)
clean_batch.sh --no-worker ...
select_batch.sh --no-worker ...
derive_batch.sh --no-worker ...

# Tune recycling (defaults: 500 units / 1800 s; 5 consecutive real failures)
clean_batch.sh --worker-max-units 200 --worker-max-age 600 ...
select_batch.sh --worker-handler darwin_fetcher.worker_stages:handle ...
```

Notes:

- Worker lifecycle is shared by all four stages through `dfx::worker::start_stage`
  / `stop_stage` (`scripts/lib/worker.sh`). Fetch additionally passes
  `--on-exit darwin_fetcher.worker:shutdown` so SDK sessions are closed once at
  worker teardown; a failed start downgrades the whole batch to one-shot CLI.
- The handler reuses `cleaner.run_clean` / `selector.run_select`, captures the
  `CLEAN_RESULT` / `SELECT_RESULT` machine line, and returns `<code>\t<line>`.
  Failure semantics are owned by the server: `start_stage` passes
  `--fail-codes 1,2,3,4,7,130`, so only real failures count toward the
  consecutive-failure breaker. A streak of 0/5/6 (OK/SKIP/EXISTS) business
  outcomes can never recycle the worker; no handler prefix and no client-side
  stripping is involved.
- Setting `DARWIN_CLEAN_BIN` / `DARWIN_SELECT_BIN` (test stubs) bypasses the
  worker; a failed worker request always falls back to the one-shot CLI, so the
  batch never loses a unit because of a worker transport problem.
- Payloads embed `ROOT` via `cygpath -w` on MSYS/Git Bash — paths inside a
  single pipe-delimited string are not auto-translated by the shell.

### 8.5 Events

- Fetch side: `DFX_EVENT_QUEUE_DIR` queue emits `event_kind=fetch|backfill`
  (D25); payloads carry `done_path` (relative path of the done record) so
  consumers can locate the unit to clean;
- Clean side: after a `done.` checkpoint the wrapper emits
  `event_kind=clean` into `DFX_CLEAN_EVENT_QUEUE_DIR` (a separate queue;
  unset = off) with an outputs summary;
- The clean event consumer `scripts/utils/clean_event_consumer.sh` (drain-once) maintains
  watermark indexes `data/done/clean/_watermark/{clean_type}/{source}.json`
  (latest_date_key/latest_unit/latest_rows/total_done/updated_at): each event
  bumps the watermark of every clean_type its unit produced. Downstream
  progress queries read one small JSON instead of scanning checkpoint trees;
  foreign event kinds are acked untouched. `--rebuild` replays the checkpoint
  tree (done./empty./skip. in finished_at order, failed units excluded) to
  recover a lost or stalled index and drops stale pairs; see 8.4;
- Idempotency: batch and consumer can run concurrently - the latecomer hits
  the freshness gate (exit 6); no locks needed.
