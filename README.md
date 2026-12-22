# darwin-fetcher

[简体中文](README.cn.md)

The **fetch stage** of the data pipeline: a three-tier shell/python chain collects raw data from
multiple sources into parquet + manifest, with four-prefix checkpoint files for resumability and
retry. Design follows the `darwin-fetch` reference; dependencies are published `darwin-*` packages
(collector / cli / config / logger / calendar / symbols / shell).

> **Status: fetch stage is complete.** 8 sources, 50 types (40 enabled / 10 disabled) configured;
> the three-tier batch chain, checkpoint contract, expansion/execution decoupling and done-exit
> events are all landed and validated with real small batches. Authoritative decisions and progress:
> [HANDOFF.md](docs/HANDOFF.md) section 10 (D12–D25).

---

## Scope

| In scope | Out of scope |
| --- | --- |
| Single-task CLIs (`darwin-fetch` / `darwin-clean` / `darwin-select`): auth, rate-limit, collect, clean, select, derive, write parquet + manifest | Load stage |
| Config-driven type registry (8 sources / 50 types, per-source JSON + merge DSL) and clean.d contracts | Database models / migrations |
| Three-tier batch chain (fetch / clean / select / derive each have their own batch + wrapper): shell orchestration → wrapper checkpoints/freshness → python unit | Downstream scheduling (stage exits only emit events) |
| Four-prefix checkpoint contract (`done./empty./fail./skip.`), hash-only freshness, exit-code protocol | Writing config for other projects |

Stage exits emit events only: clean is triggered by `scripts/utils/clean_consumer.sh` (a
drain-once consumer) or `clean_batch.sh` (reconciliation backstop). Select and derive are
independent stages with their own batch scripts: `scripts/select_batch.sh` +
`scripts/select_wrapper.sh` (multi-source merge), and `scripts/derive_batch.sh` +
`scripts/derive_wrapper.sh` (formula derivation). Both use the `darwin-select` engine, which
routes by the type's derive contract.

---

## Architecture (three tiers)

```
fetch_batch.sh        orchestration: match (source,type) globally → parallel per source, serial within → aggregate
  └─ fetch_wrapper.sh wrapper: four-prefix checkpoint write (sole writer), exit-6 idempotent backfill, calls CLI
       └─ darwin-fetch python: single task → parquet + manifest → exit code (stateless)
```

- **Checkpoint ownership**: python only writes the manifest, never touches `data/done` (D19); the
  wrapper writes `done./empty./fail./skip.` from the manifest and can semantically rebuild them.
- **manifest vs done**: the manifest holds fetch facts only (params, rows, hash, status — no path
  field; the data file is derived from the manifest's own name, so relocation needs no rewrite);
  done holds batch context (paths, hash snapshot, wrapper argv, `rebuilt` flag) (D23).
- **Expansion/execution decoupled**: `batch.sh` emits a pure task list (no disk writes, no execution);
  `worker.sh` wraps the unified executor (darwin-shell `dsh::process::parallel`, fetch groups at
  `max-parallel=1` to keep within-source serial) (D24).
- **Resident stage worker**: clean/select/derive batches boot one `worker_server` process per run
  (handler `darwin_fetcher.worker_stages:handle`) so the ~2.5 s `pandas`/`duckdb` import cost is paid
  once per batch, not once per unit. The handler calls the same `run_clean`/`run_select` as the CLI,
  so outputs and `data_hash` are identical; `--no-worker` restores the one-shot path and workers
  self-recycle after `--worker-max-units` requests or `--worker-max-age` seconds. All four stages
  (fetch included) share `dfx::worker::start_stage`/`stop_stage` in `scripts/lib/worker.sh` for
  lifecycle; fetch passes `darwin_fetcher.worker:shutdown` as the on-exit hook.
- **Exit events**: the wrapper emits an event only after a successful `done.` write (including
  exit-6 backfill); no other case emits. Producer only — no consumer yet (D25).

Authoritative checkpoint contract: [done-contract.md](docs/done-contract.md); batch usage:
[batch-guide.md](docs/batch-guide.md); environment and verification: [HANDOFF.md](docs/HANDOFF.md) §8.

---

## Usage

```bash
# List configured types for a source
darwin-fetch --source baostock --list-types

# Single task: full A-share daily bars for one date
darwin-fetch --source baostock --type stock_daily --date 2026-11-27 --root /data

# Single task: hist type, per symbol (expanded by orchestration; given manually here)
darwin-fetch --source tushare --type stock_hist --symbol 600000.SH \
  --start-date 2026-01-01 --end-date 2026-01-31 --root /data

# Run from a cloned repo without installation
python -m darwin_fetcher.share.fetch --source baostock --type stock_daily --date 2026-11-27
```

Batch chain (recommended entry point):

```bash
# Expand to a task list (offline, no disk side effects), for review
bash scripts/fetch_batch.sh --start-date 2026-11-25 --end-date 2026-11-27 --root /data --print-tasks

# Full batch (match all enabled (source,type); parallel per source, serial within)
bash scripts/fetch_batch.sh --start-date 2026-11-25 --end-date 2026-11-27 --root /data

# Filters (comma-separated)
bash scripts/fetch_batch.sh --source ftshare,tushare --types stock_snapshot,stock_daily \
  --start-date 2026-11-25 --end-date 2026-11-27 --root /data

# Hist types: --symbols auto pulls the list from darwin-symbols
bash scripts/fetch_batch.sh --source tushare --types stock_hist \
  --start-date 2026-12-01 --end-date 2026-12-31 --symbols auto --root /data
```

Output: daily `<root>/data/raw/<source>/<type>/<YYYYMMDD>/<YYYYMMDD>.parquet`; hist under
`<start>-<end>/<symbol>.parquet`. Each parquet has a same-named `.meta.json` manifest. Checkpoints
live in `<root>/data/done/fetch/<source>/<type>/<date_key>/`.

**Fetch cleans by default**: `fetch_batch.sh` sets
`DFX_EVENT_QUEUE_DIR=$ROOT/data/queue/fetch-done` and invokes `utils/clean_consumer.sh`
after each successful unit, so one command fetches and cleans. An explicit
`DFX_EVENT_QUEUE_DIR` redirects events to a shared spool; `--no-clean` (or
`--dry-run`) restores fetch-only behaviour with `clean_batch.sh` as the backstop.
On startup the consumer reclaims leases older than `DFX_QUEUE_LEASE_MINUTES`
(default 15): jobs stranded by a crashed consumer return to pending, while a
live consumer's fresh lease is never stolen.

**Business logging**: entry scripts (batch / wrapper / consumer) write leveled
logs (`[INFO]`/`[WARNING]`/`[ERROR]`) to stderr and append them to
`$DFX_RUN_DIR/logs/<component>.log` (default `<project>/run/logs`; override with
`DFX_LOG_FILE` / `DARWIN_SH_LOG_FILE` / `DARWIN_SH_LOG_DIR`; `--stderr-only`
disables the file). The Python tier (`darwin-fetch` / `darwin-clean`) is wired
to the same leveled logger and **shares the very same file** (when wrapped,
`DFX_LOG_FILE` points at the batch log and `DFX_LOG_LEVEL` controls the level),
so a single `run/logs/fetch-batch.log` carries the full chain: batch → wrapper
→ fetch → event → clean wrapper → clean → consumer → SUMMARY. Logging only
writes stderr and the file — stdout keeps only machine-readable contracts such
as `WRAPPER_RESULT`, and pure paths (`--print-tasks`) write nothing to disk.

**Runtime layout**: `<project>/run/logs/` holds business logs and `<project>/run/tmp/`
is the **only** place for temporary test/scratch directories. `run/` is
gitignored; `DFX_RUN_DIR` (and its `DFX_RUN_TMP` companion) can point tests at
an isolated sandbox. Nothing is written to `data/logs` any more.

### Sources and types (40 enabled / 10 disabled)

| Source | Enabled types | Notes |
| --- | --- | --- |
| **tushare** | stock_daily / hist / adj_daily / adj_hist, stock_fundamentals_daily / hist, stock_index_daily / basic_daily / basic_hist, stock_limit_daily / hist, stock_market_daily / hist, stock_suspend_daily / hist, gold_daily / hist | 17 types, primary CN source; index codes from `darwin-symbols` (D21) |
| **baostock** | stock_daily / hist / adj_daily / adj_hist, stock_hist_5m, stock_index_hist / single, etf_daily | 8 types; code_meta / stock_single_5m removed |
| **ohlcvault** | stock_hk_daily / hist | primary HK source (D12) |
| **ftshare** | stock_snapshot, etf_hist / etf_adj_hist, stock_index_global_hist / single, stock_em_flow_daily, stock_em_market_flow_daily, stock_em_boards_meta / stock_em_board_members_meta | 9 types; CN snapshot + ETF + global index + EastMoney fund flow & boards |
| **zzshare** | stock_finance_pit_daily, stock_valuation_daily, stock_uplimit_daily / stock_uplimit_reason_daily, stock_lhb_daily, stock_plate_rank_daily, stock_sentiment_hist, stock_ths_boards_meta / stock_ths_board_members_meta | 9 types; THS boards, limit-up pools, dragon-tiger, valuation |
| **fuyao** | stock_finance_income_hist / stock_finance_balance_hist / stock_finance_cashflow_hist, stock_adj_event_hist, stock_hot_daily | 5 types; THS statements (20 fiscal years), ex-rights events, hot list |
| **finzdata** | stock_us_adj_daily / profile / fundamentals / valuation | US adjusted prices & profiles; adjustment prefers MCP (D14) |
| **massive** | stock_us_daily / hist | primary US raw daily (grouped, all-market in one call) |
| **yfinance** | stock_us_hist / info / actions / financials | US supplement (per-symbol); 1m disabled |
| **tickflow** | (all 4 disabled) | 1m/5m backtest data, enable later |

Source priority (D15): CN `tushare > baostock > ohlcvault > tickflow > ftshare`; HK
`ohlcvault > tickflow`; US `massive > yfinance > finzdata`. Primary/backup arbitration happens only
in the select stage; the download tier fetches all (D13). Naming rules: [HANDOFF 10.4](docs/HANDOFF.md).

### Clean stage

Fetch `done.` units can be cleaned into contract-shaped standard tables (engine:
`darwin-cleaner`; contracts in `config/clean.d/`, mappings in
`adapters/{src}_clean.json`). Freshness is judged by **hash only**: a re-fetched
raw file triggers a re-clean; contract/rule changes do NOT invalidate existing
outputs automatically — re-drive them with `clean_batch.sh --all` or
`--overwrite`. No mtime involved. A successful fetch that replied 0 rows cleans
to a 0-row output and the checkpoint becomes `empty.` (expected state, not a
failure; retry policy for empty units is downstream's concern).

```bash
# Usually no manual clean is needed: fetch_batch drains the queue inline (above).
# Batch reconciliation (default: stale/un-cleaned only; --all re-cleans everything)
scripts/clean_batch.sh [--source baostock] [--date 20261127] [--all] [--print-tasks]

# Clean one fetch done unit by hand
scripts/clean_wrapper.sh --fetch-done data/done/fetch/baostock/stock_daily/20261127/done.20261127.json

# Consumer: drain-once; leases the fetch-done event queue, exits when empty
# Optional DFX_QUEUE_LEASE_MINUTES=15 sets stale-lease recovery (minimum: 1)
scripts/utils/clean_consumer.sh --queue "${DFX_EVENT_QUEUE_DIR:-data/queue/fetch-done}"
```

Outputs: `<root>/data/clean/<clean_type>/<source>/<date_key>/<filename>.parquet`
(old-fetch aligned: clean_type first — the select stage is source-agnostic);
clean checkpoints under `<root>/data/done/clean/<source>/<type>/<date_key>/`.
After a `done.` the wrapper emits an `event_kind=clean` event into
`DFX_CLEAN_EVENT_QUEUE_DIR` (a separate queue; unset = off). Batch and consumer
are concurrency-safe: the latecomer hits the freshness gate, no locks needed.
Freshness is two-tiered: a stat-only mtime scan selects stale units, the
wrapper gate arbitrates with hash only (see batch-guide 8.2). Clean
events are consumed by `scripts/utils/clean_event_consumer.sh` (drain-once), which maintains
`data/done/clean/_watermark/{clean_type}/{source}.json` watermark indexes so
downstream progress queries never scan checkpoint trees.
Contracts are fully migrated from old-fetch (30 clean types plus the
`stk_base`/`stk_meta` shared bases); mappings cover baostock/tushare/ftshare/
ohlcvault/tickflow. US sources (massive/finzdata/yfinance) still need
contracts. See [batch-guide section 8](docs/batch-guide.md).

### Credentials

Read from environment variables at runtime, never printed; comma-separated keys are rotated by
`darwin-collector`'s key pool on rate-limit/auth errors:

```bash
export TUSHARE_TOKEN="..."
export MASSIVE_API_KEY="..."
export FINZDATA_API_KEY="key1,key2,key3"   # optional multi-key rotation
```

Tests: `pytest -m "not live"` (offline, 163 tests) and `pytest -m live` (real downloads).

---

## Documentation

- [HANDOFF (authoritative decisions & progress)](docs/HANDOFF.md) · section 10, D12–D25
- [Three-tier batch guide](docs/batch-guide.md) · [中文](docs/batch-guide.cn.md)
- [Source adapters](docs/adapters.md) (ten sources: credentials, pagination modes, gotchas)
- [Checkpoint contract](docs/done-contract.md) · [中文](docs/done-contract.cn.md)
- [Project structure](docs/project-structure.md) · [Development plan (historical draft)](docs/development-plan.md)
- [Reference walkthrough (historical)](docs/darwin-fetch-walkthrough.md)

---

## Conventions

- UTF-8 + LF everywhere (`.gitattributes`, `.editorconfig`, tested).
- Bilingual docs and comments; public APIs have docstrings.
- Fast, independent unit tests; network tests opt-in.
- Typed exceptions with context; documented exit-code protocol; decisions recorded in HANDOFF.
- No secrets in code; credentials injected by caller.

---

## License

MIT. See [LICENSE](LICENSE).
