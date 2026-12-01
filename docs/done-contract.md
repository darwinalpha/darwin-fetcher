# Done-Tier Checkpoint Contract

> Authoritative spec for the checkpoint tree and its four-prefix protocol.
> Implementation: `src/darwin_fetcher/done.py`; user decisions:
> `docs/HANDOFF.md` section 10 (2026-12-01). Chinese version:
> [done-contract.cn.md](done-contract.cn.md).

## 1. Directory layout

The checkpoint root `data/done/` is split by **five stages**, mirroring
`data/raw`:

```text
data/done/
├── fetch/    # collection (implemented by this library)
├── clean/    # cleaning (darwin-cleaner consumers)
├── select/   # cross-source merge (darwin-merger consumers)
├── derive/   # derived computation (standalone stage; merged into select in the old app)
└── load/     # database load
```

Inside each stage the tree mirrors the raw data tree. Fetch-stage layout:

```text
data/done/fetch/{source}/{type}/{date_key}/{prefix}{filename}.json
```

- `{date_key}` = last segment of the rendered raw `path_dir`:
  `{date_c}` for daily/single/meta (e.g. `20261127`),
  `{start_date_c}_{end_date_c}` for hist (e.g. `20260101_20260131`).
  The done tree therefore stays isomorphic to the raw tree.
- `{filename}` = parquet filename without extension, matching the raw
  `filename` template.
- Config entry: `fetcher.storage.done_dir` in `fetcher.json` (currently
  `data/done/fetch`, already stage-scoped; fallback `data/done/fetch`).

## 2. Four-prefix protocol

At any moment a task unit (one parquet) has **at most one** checkpoint file;
the four prefixes are mutually exclusive:

| Prefix | Meaning | Processed | Retryable |
| --- | --- | --- | --- |
| `done.` | success with data | ✓ | |
| `empty.` | success with an empty result (0 rows) | ✓ | |
| `skip.` | permanent skip (below mindate, unsupported) | ✓ | |
| `fail.` | failure | ✗ | ✓ |

Decision rule (the shell wrapper only needs `test -f`):

- `done.` / `empty.` / `skip.` present → the unit is processed; skip it;
- `fail.` present (or no checkpoint) → pending / to be retried;
- A successful retry writes `done.`/`empty.` and **deletes** `fail.`
  (mutual exclusion is guaranteed by the writer: `write_unit_record()`
  clears every sibling variant before writing).

## 3. Exit code → prefix mapping

| Exit code | Meaning | Prefix |
| --- | --- | --- |
| 0 with rows>0 | success | `done.` |
| 0 with rows=0 | success, empty result | `empty.` |
| 5 | below mindate | `skip.` |
| 6 | target exists (parquet present, checkpoint missing) | `done.` (idempotent backfill) |
| 1 / 2 / 3 / 4 / 7 | data / config / network / auth / unsupported | `fail.` |
| 130 | KeyboardInterrupt | **none** (neither success nor retryable failure) |

## 4. Responsibility split

- **Python tier writes** (`run_fetch()` calls `done.write_unit_record()`
  before returning): records reuse manifest fields (rows/hash/duration/error)
  that the shell tier cannot reconstruct.
- **Shell wrapper tier only reads** (implemented in a later stage):
  `test -f` before invoking; retry counters count `fail.*` files.
- **dry-run**: writes no checkpoint and no file at all.
- **`--overwrite`**: clears every checkpoint variant of the unit, then refetches.
- **`--outfile`**: custom output paths bypass checkpoints (no standard unit).

## 5. Record contents

A checkpoint JSON merges the sibling manifest's fields (manifest as base,
checkpoint fields override) plus two stamping fields:

```json
{
  "schema_version": "1",
  "run_id": "...",
  "status": "success",
  "exit_code": 0,
  "rows": 12468,
  "data_path": "data/raw/massive/stock_us_daily/20261127/20261127.parquet",
  "stage": "fetch",
  "unit": "20261127"
}
```

During idempotent backfill (exit 6) the existing manifest next to the parquet
is left untouched; only the `done.` record is added.

## 6. Downstream reuse

clean / select / derive / load reuse the same four-prefix protocol with the
same mutual-exclusion and decision rules; `{date_key}` stays isomorphic to
each stage's own rendered path_dir (the clean segment mirrors `data/clean/...`,
and so on). Each stage defines its own `done_dir` setting (e.g.
`data/done/clean`); prefix semantics do not change.
