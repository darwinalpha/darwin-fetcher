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
  before returning): records are produced by Python (UTC timestamps included),
  the shell tier cannot reconstruct them.
- **Shell wrapper tier only reads** (implemented in a later stage):
  `test -f` before invoking; retry counters count `fail.*` files.
- **dry-run**: writes no checkpoint and no file at all.
- **`--overwrite`**: clears every checkpoint variant of the unit, then refetches.
- **`--outfile`**: custom output paths bypass checkpoints (no standard unit).

## 5. Record contents (strictly separate from the manifest)

The checkpoint file and the manifest are **two kinds of files with two
purposes**, consistent with every other stage:

| | Checkpoint (`data/done/...`) | Manifest (`.meta.json` beside the parquet) |
| --- | --- | --- |
| Purpose | Pipeline coordination: finished? retryable? | Data provenance: schema, rows, source params, hash |
| Content | Minimal process fields, fixed schema | Artifact details, free to evolve with the writer |
| Lifetime | Mutually exclusive replacement | Rewritten with the parquet (overwrite) |
| Link | References the manifest **by path** (`manifest` field) | Does not point back |

The checkpoint JSON carries process fields only and merges no manifest fields:

```json
{
  "stage": "fetch",
  "unit": "20261127",
  "source": "massive",
  "type": "stock_us_daily",
  "exit_code": 0,
  "status": "success",
  "rows": 12468,
  "error": "",
  "started_at": "2026-12-01T08:00:00+00:00",
  "finished_at": "2026-12-01T08:00:12+00:00",
  "manifest": "data/raw/massive/stock_us_daily/20261127/20261127.parquet.meta.json"
}
```

For data details (hash, date ranges, source params) read the manifest at the
referenced path; the checkpoint never duplicates them. During idempotent
backfill (exit 6) the existing manifest next to the parquet is left untouched;
only the `done.` record is added.

## 6. Downstream reuse

clean / select / derive / load reuse the same four-prefix protocol with the
same mutual-exclusion and decision rules; `{date_key}` stays isomorphic to
each stage's own rendered path_dir (the clean segment mirrors `data/clean/...`,
and so on). Each stage defines its own `done_dir` setting (e.g.
`data/done/clean`); prefix semantics do not change.
