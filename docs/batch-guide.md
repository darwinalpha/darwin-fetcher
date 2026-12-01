# Three-Tier Batch Pipeline Guide (fetch)

> shell orchestration -> wrapper checkpoints/retries -> python single task.
> Authoritative checkpoint contract: [done-contract.md](done-contract.md);
> decisions: `docs/HANDOFF.md` section 10 (D12/D16/D19/D20). Chinese version:
> [batch-guide.cn.md](batch-guide.cn.md).

## 1. Tier responsibilities

```
fetch_batch.sh        orchestration: expand types x dates x (symbols) into units,
                      run wrappers in parallel, aggregate stats
  └─ fetch_wrapper.sh wrapper tier: checkpoint gate + writes (the only writer),
                      invokes the python CLI
       └─ darwin-fetch python tier: one collection task -> parquet + manifest
          -> exit code (stateless, never touches data/done)
```

| Tier | Does | Does not |
|---|---|---|
| Orchestration `scripts/fetch_batch.sh` | trading-day expansion (darwin-calendar), symbol lists (darwin-symbols), parallel throttle, result aggregation | read/write checkpoint contents, understand manifests |
| Wrapper `scripts/fetch_wrapper.sh` | four-prefix gate + mutually-exclusive writes, exit-6 idempotent backfill, invoke python | loop/concurrency, collection |
| Python `darwin-fetch` | auth, rate limiting, collection, parquet+manifest | read or write `data/done` (D19) |

## 2. Quick start

```bash
# One unit (debugging): daily cross-section
bash scripts/fetch_wrapper.sh --source baostock --type stock_daily --date 2026-11-27 --root /data

# One unit: hist type (per symbol + range)
bash scripts/fetch_wrapper.sh --source tushare --type stock_hist \
    --symbol 600000.SH --start-date 2026-01-01 --end-date 2026-01-31 --root /data

# Batch: cross-section types (expanded by trading day; non-trading days no-op)
bash scripts/fetch_batch.sh --source ftshare --types stock_snapshot \
    --start 2026-11-25 --end 2026-11-27 --jobs 6 --root /data

# Batch: hist types (--symbols auto pulls the list from darwin-symbols)
bash scripts/fetch_batch.sh --source tushare --types stock_hist,stock_adj_hist \
    --start 2026-12-01 --end 2026-12-31 --symbols auto --jobs 4 --root /data
```

Environment variables: `DARWIN_FETCHER_PYTHON` (interpreter),
`DARWIN_FETCHER_BIN` (CLI invocation; default resolves `darwin-fetch`, falling
back to `python -m darwin_fetcher.cli`), `DARWIN_FETCHER_DONE_DIR` (default
`data/done/fetch`), `DARWIN_FETCHER_JOBS`, `DARWIN_FETCHER_CALENDAR`.

## 3. Unit expansion (orchestration tier)

| Category | Unit granularity | Dates | Symbols |
|---|---|---|---|
| `daily` / `meta` (cross-section) | 1 type x 1 trading day | `trading_days_in_range(start, end, calendar)` | n/a |
| `hist` / `single` (loop types, `loop` key in config) | 1 type x 1 symbol (whole range in one call) | `--start/--end` passed through | `--symbols auto` (darwin-symbols; region derived from the type-name prefix cn/hk/us) / file / comma list |

Disabled types are skipped (`SKIP-TYPE`); weekend/holiday ranges produce no
units (`nothing to do`).

## 4. Wrapper checkpoint decisions and writes (D19 contract)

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

## 5. Scheduling (D16 twice-a-day)

See `cron/fetch.cron.example`: daily/snapshot types run twice per trading
day - as early as possible after the close, then again one hour later. The
second pass relies on the checkpoint protocol: `done.` skips, `fail.`/missing
retries, `empty.` refetches (guards against false empty results). Calendars
via `DARWIN_FETCHER_CALENDAR` (SSE/XNYS/XHKG).

## 6. Troubleshooting

- **Retry failed units**: rerun the batch; `fail.` units retry automatically;
  force a refetch with `--overwrite`;
- **Rebuild the done tree**: delete `data/done/fetch` and rerun the batch -
  every unit is backfilled via exit 6, byte-identically from the manifests;
- **Hangs**: the wrapper installs no traps; Ctrl-C makes python return 130
  and the wrapper writes no record;
- **Batch output**: each wrapper's full output lives in a temp directory
  (removed when the batch ends); failed units are echoed as `FAIL <unit>`.
  For debugging run the wrapper directly.
