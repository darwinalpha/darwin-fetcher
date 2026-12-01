# Done-Tier Checkpoint Contract

> Authoritative spec for the checkpoint tree and its four-prefix protocol.
> **The shell wrapper tier is the writer** (implemented in stage 3:
> `scripts/lib/done.sh` + `scripts/fetch_wrapper.sh`); the
> Python tier (`run_fetch()`) never reads or writes `data/done`. User
> decisions: `docs/HANDOFF.md` section 10 (2026-12-01, incl. D19). Chinese
> version: [done-contract.cn.md](done-contract.cn.md).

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
| `empty.` | success with an empty result (0 rows); **retriable within the same UTC day** (D22) | from the next day ✓ | same day ✓ |
| `skip.` | permanent skip (below mindate, unsupported) | ✓ | |
| `fail.` | failure | ✗ | ✓ |

Decision rule (the wrapper matches the unit's **exact filename** — units of a
hist/loop type share one date_key directory, so a directory-wide scan would
mistake a sibling unit's checkpoint for this unit's):

- `done.` / `skip.` present → the unit is processed; skip it;
- `empty.` present with `finished_at` **before today (UTC)** → processed;
  skip it. `finished_at` is today → retriable (D22: the second scheduled
  fetch of the day re-runs units whose upstream data was not published
  yet); it becomes terminal automatically the next day;
- `fail.` present (or no checkpoint) → pending / to be retried;
- A successful retry writes `done.`/`empty.` and **deletes** the old
  variants of the same filename (mutual exclusion is guaranteed by the
  writer: the wrapper clears every variant of **this unit** before writing
  the new prefix, never touching sibling units).

## 3. Exit code → prefix mapping

| Exit code | Meaning | Prefix |
| --- | --- | --- |
| 0 with rows>0 | success | `done.` |
| 0 with rows=0 | success, empty result | `empty.` |
| 5 | below mindate | `skip.` |
| 6 | target exists (parquet present, checkpoint missing) | `done.` (idempotent backfill) |
| 1 / 2 / 3 / 4 / 7 | data / config / network / auth / unsupported | `fail.` |
| 130 | KeyboardInterrupt | **none** (neither success nor retryable failure) |

## 4. Responsibility split (done belongs to the wrapper, manifest to Python)

| Tier | Responsibility |
| --- | --- |
| Python tier (`run_fetch()`) | collect -> parquet + manifest -> **return exit code**. Stateless: never touches `data/done`; the manifest is the only on-disk process record |
| Shell wrapper tier (stage 3) | **Owns checkpoint decisions and writes**: `test -f` before invoking; after the call derives the prefix from the **exit code + manifest** and writes it (mutually exclusive replacement); `fail.*` counters drive retries |
| Shell orchestration tier | loops, concurrency, scheduling; never touches checkpoint contents |

**Rebuild rule (core design)**: a checkpoint record is a **pure function of
(exit code, manifest)** -- given only raw/manifest with the checkpoint tree
lost, the wrapper can rebuild `done/` with exactly the same rules and get a
byte-identical result. The five-stage protocol therefore has exactly one
implementation (the wrapper), and rebuild and first-write can never diverge.

- **dry-run**: writes no checkpoint and no file at all.
- **`--overwrite`**: the wrapper clears every checkpoint variant of the unit,
  then re-invokes with `--overwrite`.
- **`--outfile`**: custom output paths bypass checkpoints (no standard unit).

## 5. Record contents (derived from exit code + manifest by the wrapper)

The checkpoint file and the manifest are **two kinds of files with two
purposes**, uniform across all five stages:

| | Checkpoint (`data/done/...`) | Manifest (`.meta.json` beside the parquet) |
| --- | --- | --- |
| Writer | wrapper (uniform for every stage) | Python writer (per-stage artifact layer) |
| Purpose | Pipeline coordination: finished? retryable? | Data provenance: schema, rows, source params, hash |
| Lifetime | Mutually exclusive replacement | Rewritten with the parquet (overwrite) |

Derivation rules for the wrapper:

1. **Prefix**: per the section-3 mapping; `rows` comes from the manifest's
   `rows` field (the manifest is always present -- success, empty results and
   failures all land a manifest-only record);
2. **Checkpoint path**: derived from the manifest's `data_path` -- `date_key`
   is `data_path`'s parent directory name, `filename` is its stem;
3. **Record fields**: process fields already in the manifest (`status`,
   `exit_code`, `rows`, `error`, `started_at`, `finished_at`) are taken as-is;
   the wrapper only adds what it knows itself: `stage`/`source`/`type`,
   `manifest` (relative path) and the invocation timestamps;
4. **Early failure without a manifest** (config error, unsupported type, etc.
   -- the manifest path was never resolved): the wrapper locates the unit from
   its own invocation coordinates (source/type/date) and records the exit
   code; the prefix is always `fail.`.

Idempotent backfill (exit 6): when the parquet exists but the checkpoint is
missing, the wrapper verifies the manifest's `status` and writes `done.`
directly, leaving the manifest itself untouched.

Checkpoint JSON example (every field derived from (exit code, manifest)):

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

## 6. Downstream reuse

clean / select / derive / load reuse the same four-prefix protocol with the
same mutual-exclusion and decision rules; `{date_key}` stays isomorphic to
each stage's own rendered path_dir (the clean segment mirrors `data/clean/...`,
and so on). Each stage defines its own `done_dir` setting (e.g.
`data/done/clean`); prefix semantics do not change.
