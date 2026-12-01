# darwin-fetcher

[简体中文](https://github.com/darwinalpha/darwin-fetcher/blob/main/README.cn.md)

A library-based **fetch-stage** application. Its data flow and contracts follow the `darwin-fetch`
reference implementation. It uses published `darwin-*` packages from PyPI as dependencies and
keeps the raw-data contract (parquet + manifest).

> **Status: step 3 — single-task fetch configured for 7 sources (baostock, tushare,
> ohlcvault, tickflow, massive, finzdata, yfinance). Source priority per HANDOFF D15:
> CN tushare > baostock > ohlcvault > tickflow > ftshare; HK ohlcvault > tickflow;
> US massive > yfinance > finzdata. Backups stay disabled at download time (D13/D14);
> primary/backup arbitration happens in the select stage.
>
> **Stage 3 shipped**: three-tier batch pipeline (`scripts/fetch_batch.sh` ->
> `fetch_wrapper.sh` -> `darwin-fetch`), done-tier checkpoints owned by the
> wrapper per D19, twice-a-day cron schedule sample in `cron/`. See
> docs/batch-guide.md.
>
> **Stage 3 shipped**: three-tier batch pipeline (`scripts/fetch_batch.sh` ->
> `fetch_wrapper.sh` -> `darwin-fetch`), done-tier checkpoints owned by the
> wrapper per D19, twice-a-day cron schedule sample in `cron/`. See
> docs/batch-guide.md.
> Shell batch tier not started.**
> See [project structure & decisions](docs/project-structure.md),
> [development plan](docs/development-plan.md),
> [reference walkthrough](docs/darwin-fetch-walkthrough.md), and the
> [baostock stock_daily design](docs/baostock-stock-daily-design.md) (current discussion).

---

## Scope

| In scope | Out of scope |
| --- | --- |
| Single-task CLI entry (`darwin-fetch`) | Clean / select / load stages |
| Config-driven type registry (per-source JSON, merge DSL) | Database models / migrations |
| Render config → skip checks → collect → write raw data + manifest | Scheduling of downstream stages |
| Batch orchestration (3-level loops, checkpoints, retry, lock) | Writing config files for other projects |
| Exit-code protocol shared by both tiers |  |

The clean and select stages are published as `darwin-cleaner` and `darwin-merger`;
the load stage is out of scope for this application.

---

## Architecture at a glance

```
darwin-fetcher (this project)
├── Tier 1: fetch.py — render config, skip checks, call collector, write raw + manifest
│   ├── darwin-collector   SDK calls, retry/rate-limit/pagination, typed exceptions
│   ├── darwin-cli         CLI parsing, dynamic params, actions
│   ├── darwin-config      layered config
│   └── darwin-logger      logging
└── Tier 2: fetch_batch.sh — source parallelism, 3-level loops, checkpoints
    └── darwin-shell       scheduling, lock, file ops, JSON, notify
```

> `darwin-common` (used by the reference implementation) is **not published on PyPI**; its capabilities are
> replaced by `darwin-config` / `darwin-cli` / `darwin-logger` plus a small local parquet writer.

---

## Current usage (step 3)

```bash
# All CLI parameters use kebab-case (e.g. --list-types, --dry-run).

# List configured types for a source
darwin-fetch --source baostock --list-types

# One real collection: full A-share daily K line for one date
darwin-fetch --source baostock --type stock_daily --date 2026-11-27 --root /path/to/project

# Hist types take --symbol / --start-date / --end-date (resolved one symbol at a time)
darwin-fetch --source baostock --type stock_hist --symbol 600000.SH \
  --start-date 2026-01-01 --end-date 2026-01-31 --root /path/to/project

# Dry run: no SDK call and no disk writes (note: collector still logs in)
darwin-fetch --source baostock --type stock_daily --date 2026-11-27 --dry-run

# Run from a cloned repo without installation
python -m darwin_fetcher.cli --source baostock --type stock_daily --date 2026-11-27

# Massive: all-market raw daily OHLCV for one date (one call)
darwin-fetch --source massive --type stock_us_daily --date 2026-11-27 --root /path/to/project

# FinzData: per-symbol dividend+split adjusted prices
darwin-fetch --source finzdata --type stock_us_adj_daily --symbol AAPL \
  --start-date 2025-12-01 --end-date 2025-12-05 --root /path/to/project

# yfinance: multi-ticker daily cross-section (stocks + ETFs, comma-separated)
darwin-fetch --source yfinance --type stock_us_daily --symbol "AAPL,MSFT,SPY,QQQ" \
  --date 2026-11-27 --root /path/to/project
```

Daily output: `<root>/data/raw/baostock/<type>/<YYYYMMDD>/<YYYYMMDD>.parquet`.
Hist output: `<root>/data/raw/baostock/<type>/<start>-<end>/<symbol>.parquet`.
Each parquet has a `<parquet>.meta.json` manifest (flat fields + `schema_version`).

### Sources and types

- **baostock** (10 types; `stock_calendar` deferred because `darwin-calendar` covers it):
  `stock_daily`, `stock_adj_daily`, `stock_hist`, `stock_adj_hist`, `stock_index_hist`,
  `stock_index_single`, `stock_code_meta`, `etf_daily`, `stock_hist_5m` (disabled),
  `stock_single_5m` (disabled).
- **massive** (3 types; all-market raw daily OHLCV in one call):
  `stock_us_daily` (grouped, one call for the whole market), `stock_us_hist` (per-symbol
  `adjusted=false`), `stock_us_code_meta` (tickers, `type=CS` excludes ETFs/delisted).
- **finzdata** (4 types; no `stock_us_daily` — raw daily OHLCV comes from Massive):
  `stock_us_adj_daily` (dividend+split adjusted via `adjust=all`, REST per symbol),
  `stock_us_profile`, `stock_us_fundamentals`, `stock_us_valuation`.
- **yfinance** (6 types; public Yahoo endpoints, no API key):
  `stock_us_daily` (multi-ticker cross-section via `download`, comma-separated
  `--symbol`; keeps both raw `Close` and `Adj Close` so the factor is
  `Adj Close / Close`), `stock_us_hist` (per-symbol daily with dividends
  and splits), `stock_us_1m` (1-minute bars, **disabled** — Yahoo limits to ~30 days),
  `stock_us_info` (189-field company profile), `stock_us_actions`, `stock_us_financials`.

### Credentials

Massive and FinzData keys are read from environment variables at runtime and never printed;
yfinance needs no key.
Comma-separated values are rotated automatically by `darwin-collector`'s key pool on
rate-limit/auth errors (FinzData free tier = 1,000 calls/day per key):

```bash
export MASSIVE_API_KEY="..."
export FINZDATA_API_KEY="key1,key2,key3"   # optional multi-key rotation
```

Tests: `pytest -m "not live"` (offline, 60 tests) and `pytest -m live` (real downloads).

---

## Development plan (6 steps)

1. **Research & docs** (done) — studied the reference implementation; wrote walkthrough + plan.
2. **Project skeleton** — `pyproject.toml`, package layout, tests scaffold, conventions.
3. **Tier 1 core + baostock smoke test** — `fetch.py` via `darwin-collector`, real
   `baostock stock_daily` collection.
4. **Full config migration** — port all five sources / 78 types; map options to collector policies.
5. **Tier 2 batch scheduler** — checkpoints, 3-level loops, retry/lock/notify via `darwin-shell`.
6. **Tests, docs, packaging, release** — parity with sibling libraries.

Each step has a decision gate: boundaries, logic, configuration and implementation are discussed
first; coding starts only after user confirmation.

---

## Documentation

- [Project structure & decisions](docs/project-structure.md) · [中文](docs/project-structure.cn.md)
- [Development plan](docs/development-plan.md) · [中文](docs/development-plan.cn.md)
- [Reference implementation walkthrough](docs/darwin-fetch-walkthrough.md) · [中文](docs/darwin-fetch-walkthrough.cn.md)
- [baostock stock_daily design](docs/baostock-stock-daily-design.md) · [中文](docs/baostock-stock-daily-design.cn.md)

---

## Conventions

- UTF-8 + LF everywhere (`.gitattributes`, `.editorconfig`, tested).
- Bilingual docs and comments; public APIs have docstrings.
- Fast, independent unit tests; network tests opt-in.
- Typed exceptions with context; one documented exit-code protocol.
- No secrets in code; credentials injected by caller.

---

## License

MIT. See [LICENSE](LICENSE).
