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

# Batch: match every enabled type (across sources; sources in parallel,
# units serial within each source)
bash scripts/fetch_batch.sh --start 2026-11-25 --end 2026-11-27 --root /data

# Batch: narrow with filters (--source/--no-source/--types/--no-types, comma lists)
bash scripts/fetch_batch.sh --source ftshare,tushare --types stock_snapshot,stock_daily \
    --start 2026-11-25 --end 2026-11-27 --root /data

# Batch: hist types (--symbols auto pulls the list from darwin-symbols)
bash scripts/fetch_batch.sh --source tushare --types stock_hist,stock_adj_hist \
    --start 2026-12-01 --end 2026-12-31 --symbols auto --root /data
```

Environment variables: `DARWIN_FETCHER_PYTHON` (interpreter),
`DARWIN_FETCHER_BIN` (CLI invocation; default resolves `darwin-fetch`, falling
back to `python -m darwin_fetcher.cli`), `DARWIN_FETCHER_DONE_DIR` (default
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
| Loop (`loop` key in config) | 1 type x 1 symbol (whole range in one call) | `--start/--end` passed through | `--symbols auto` (darwin-symbols; region from the type-name prefix cn/hk/us; loop names containing index/etf pull the index/etf lists) / file / comma list |

Calendars derive from the type region: cn->SSE, hk->HKEX, us->NYSE
(`--calendar` / `DARWIN_FETCHER_CALENDAR` override). Disabled types are
skipped (`SKIP-TYPE`); weekend/holiday ranges produce no units
(`nothing to do`).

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

Types currently manual-only (registered in the config contract test
`MANUAL_ONLY_TYPES`):

- `yfinance/stock_us_daily`: `--symbol` is a comma-separated ticker list
  (wide table), not a per-symbol loop shape;
- `baostock/stock_index_single`: a point-in-time snapshot needing `--date`,
  while loop units only carry the range.

New configs whose `cli_args` exceed the supply sets above are caught by a
unit test (tests/unit/test_config.py): either adjust the config or register
the type as manual-only explicitly.

## 5. Wrapper checkpoint decisions and writes (D19 contract)

1. **Path resolution**: the wrapper calls `darwin-fetch --resolve-paths`
   (TSV: data_path, manifest_path, date_key, filename) - path templates are
   defined in python only;
2. **Gate**: any of `done./empty./skip.` present -> return exit 6
   (`processed`); `--overwrite` clears every variant of the unit first;
3. **Invoke python**: exit code passes through; `started_at/finished_at`
   recorded by the wrapper;
4. **Checkpoint = pure function of (exit code, manifest)**:
   - 0 + rows>0 -> `done.`; 0 + rows=0 -> `empty.` (rows from the manifest);
   - 5 -> `skip.`; 1/2/3/4/7/unknown -> `fail.`; 130 -> no record;
   - **exit 6**: verify the manifest `status` is success/empty -> backfill
     `done.` (idempotent rebuild), otherwise warn and skip;
   - record fields: `stage/unit/source/type/exit_code/status/rows/error/
     started_at/finished_at/manifest` - rows/status/error come from the
     manifest, `manifest` stores a root-relative reference;
5. **Last stdout line** is machine-readable: `WRAPPER_RESULT\t<exit>\t<prefix>\t<unit>`.

## 6. Scheduling (D16 twice-a-day + D22 empty retry)

See `cron/fetch.cron.example`: daily/snapshot types run twice per trading
day - as early as possible after the close, then again one hour later. The
second pass relies on the checkpoint protocol: `done.`/`skip.` skip; `fail.`
and same-day `empty.` retry automatically (D22: `empty.` becomes terminal the
next day). Calendars derive from the type region; `DARWIN_FETCHER_CALENDAR`
overrides.

## 7. Troubleshooting

- **Retry failed units**: rerun the batch; `fail.` units retry automatically;
  force a refetch with `--overwrite`;
- **Rebuild the done tree**: delete `data/done/fetch` and rerun the batch -
  every unit is backfilled via exit 6 and fetch facts are rebuilt from the
  manifests; `cmd` and invocation timestamps are batch context and come back
  as `cmd: []` / `rebuilt: true`, so byte-identical rebuild is not promised;
- **Hangs**: the wrapper installs no traps; Ctrl-C makes python return 130
  and the wrapper writes no record;
- **Batch output**: each wrapper's full output lives in a temp directory
  (removed when the batch ends); failed units are echoed as `FAIL <unit>`.
  For debugging run the wrapper directly.
