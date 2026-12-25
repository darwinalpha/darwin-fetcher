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
| `empty.` | success with an empty result (0 rows); **retriable within the cumulative budget** (D22) | next day ✓ / budget exhausted ✓ | under 3 attempts ✓ |
| `skip.` | permanent skip (below mindate, unsupported) | ✓ | |
| `fail.` | failure; **shares the same cumulative budget with `empty.` across all days** | budget exhausted ✓ | under 3 attempts ✓ |

Decision rule (the wrapper matches the unit's **exact filename** — units of a
hist/loop type share one date_key directory, so a directory-wide scan would
mistake a sibling unit's checkpoint for this unit's):

- `done.` / `skip.` present → the unit is processed; skip it;
- For `empty.` / `fail.`, read the record's `attempts` (cumulative shared
  attempts of this unit's `fail.` and `empty.` across all UTC days;
  legacy records without the field count as 1) and the UTC calendar date of
  `finished_at_utc` (fallback `finished_at`):
  - `attempts < DFX_DONE_MAX_ATTEMPTS` (default 3) and `empty.` written today
    → retriable;
  - `attempts >= 3` → processed; skip it **permanently**. The original prefix
    is kept for diagnosis, and batch / prefilter / `repair_fetch` enforce the
    same cap; no daily reset; only an explicit `--overwrite` resets it;
  - `empty.` written before today → processed (D22). `fail.` never resets its
    budget on a new UTC day;
- `--overwrite` clears all variants of this unit and resets attempts to 1;
  `fetch_wrapper.sh --run` injects `--overwrite` but carries the original
  count in `DFX_REPLAY_ATTEMPTS`;
- **Retries force a real re-download**: when the gate passes while a stale
  `empty.`/`fail.` checkpoint survives, the wrapper injects `--overwrite`
  into the python call. Otherwise python raises `ExistsError` (exit 6) on
  the existing data file, the retry would never re-query the source, and
  the same `empty.` record would be rewritten forever (same stamps, same
  attempts) with the budget never exhausted;
- A successful retry writes `done.`/`empty.` and **deletes** the old
  variants of the same filename (mutual exclusion is guaranteed by the
  writer: the wrapper clears every variant of **this unit** before writing
  the new prefix, never touching sibling units). Backfill budget rules:
  an exit 6 backfill that lands as `done.` (terminal at the next gate) and
  `repair_fetch`'s backfill pass `count_attempt=0` and do not consume the
  budget; an exit 6 backfill that lands as `empty.` (data file exists,
  python refused to re-fetch) **must consume one attempt**, or the record
  loops forever and never reaches the cap.

## 3. Exit code → prefix mapping

| Exit code | Meaning | Prefix |
| --- | --- | --- |
| 0 with rows>0 | success | `done.` |
| 0 with rows=0 | success, empty result | `empty.` |
| 5 | below mindate | `skip.` |
| 6 | target exists (parquet present, checkpoint missing) | `done.` (idempotent backfill; an `empty.` backfill consumes one attempt) |
| 1 / 2 / 3 / 4 / 7 | data / config / network / auth / unsupported | `fail.` |
| 8 | **locked**: a concurrent run owns this unit (wrapper-level, before the gate) | **none** (the other process owns the outcome; nothing is written) |
| 130 | KeyboardInterrupt | **none** (neither success nor retryable failure) |

Exit 8 is produced by the wrapper tier only, from the per-unit lock taken
before the checkpoint gate: two batches (cron + a manual rerun) must not both
resolve, both miss the checkpoint and both fetch. The batch treats 8 like 5/6
(not a real run, counted as `skip=`), so a locked unit never looks like a
failure.

## 4. Responsibility split (done belongs to the wrapper, manifest to Python)

| Tier | Responsibility |
| --- | --- |
| Python tier (`run_fetch()`) | collect -> parquet + manifest -> **return exit code**. Stateless: never touches `data/done`; the manifest is the only on-disk process record |
| Shell wrapper tier (stage 3) | **Owns checkpoint decisions and writes**: `test -f` before invoking; after the call derives the prefix from the **exit code + manifest** and writes it (mutually exclusive replacement); `fail.*` counters drive retries |
| Shell orchestration tier | loops, concurrency, scheduling; never touches checkpoint contents |

**Rebuild rule (core design)**: the **fetch facts** in a checkpoint record are a
**pure function of (exit code, manifest)** -- given only raw/manifest with the
checkpoint tree lost, the wrapper can rebuild `rows/status/exit_code/error/
data_hash` and the coordinates. But `cmd` and the wrapper timestamps are
**batch context**: the manifest records fetch arguments only, never wrapper
arguments, so they cannot be inferred. A rebuild writes `cmd: []` and
`rebuilt: true`. Rebuild is therefore **semantically equivalent**, not
byte-identical; batch fields are produced only by the original run or a rerun.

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
| Purpose | Pipeline coordination + batch context: finished? retryable? paths, hash snapshot, wrapper argv at that time | Data provenance: fetch params, schema, rows, hash; **no paths, no wrapper arguments** |
| Lifetime | Mutually exclusive replacement; changes only on rerun | Rewritten with the parquet (refetch) |

Derivation rules for the wrapper:

1. **Prefix**: per the section-3 mapping; `rows` comes from the manifest's
   `rows` field (the manifest is always present -- success, empty results and
   failures all land a manifest-only record);
2. **Checkpoint path**: derived from the manifest itself -- the manifest name
   minus `.meta.json` is the data filename (parquet or csv), and its parent
   directory is `date_key`. The manifest stores no `data_path`, so moving the
   parquet/manifest pair changes nothing;
3. **Record fields**: `rows/status/exit_code/error/data_hash` are projected
   from the manifest; the wrapper adds `stage/source/type/data_path/
   manifest_path` (root-relative), a `data_hash` snapshot, `cmd` (the wrapper
   invocation as a JSON argv array) and the invocation timestamps;
4. **Hash drift**: when reading a checkpoint, a non-empty `data_hash` snapshot
   that differs from the manifest's authoritative hash invalidates the
   checkpoint and triggers a refetch. Legacy records without a hash, or a
   missing manifest, are treated as unknown and do not invalidate;
5. **Early failure without a manifest** (config error, unsupported type, etc.
   -- the manifest path was never resolved): the wrapper locates the unit from
   its own invocation coordinates (source/type/date) and records the exit
   code; the prefix is always `fail.`.

Idempotent backfill (exit 6): when the parquet exists but the checkpoint is
missing, the wrapper verifies the manifest's `status` and writes `done.`
(or `empty.`, by rows) directly, leaving the manifest itself untouched. An
`empty.` backfill consumes one attempt (see section 2) so the exists loop
cannot run forever.

Checkpoint JSON example (`cmd` is batch context; other fields are manifest
projections or wrapper coordinates):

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
  "data_hash": "sha256:...",
  "started_at": "2026-12-01T08:00:00+00:00",
  "finished_at": "2026-12-01T08:00:12+00:00",
  "attempts": 1,
  "manifest_path": "data/raw/massive/stock_us_daily/20261127/20261127.parquet.meta.json",
  "data_path": "data/raw/massive/stock_us_daily/20261127/20261127.parquet",
  "cmd": [
    "scripts/fetch_wrapper.sh",
    "--source", "massive",
    "--type", "stock_us_daily",
    "--date", "2026-11-27"
  ]
}
```

## 6. Downstream reuse

clean / select / derive / load reuse the same four-prefix protocol with the
same mutual-exclusion and decision rules; `{date_key}` stays isomorphic to
each stage's own rendered path_dir (the clean segment mirrors `data/clean/...`,
and so on). Each stage defines its own `done_dir` setting (e.g.
`data/done/clean`); prefix semantics do not change. The `attempts` cumulative budget
is fetch-specific (clean / select / derive wrappers own their retry rules).

## 7. Wrapper exit events (D25, producer only)

After writing `done.`, the wrapper may publish one event to a durable queue
for downstream stages (e.g. clean) to consume on demand. Currently **only the
producer capability exists; no consumer is built**. Rules:

- **Emission matrix**: only `PREFIX == "done."` emits - both a normal done
  (exit 0) and an idempotent backfill rebuild (exit 6, `event_kind=backfill`).
  `empty.` / `fail.` / `skip.` / `processed` / exit 130 / crash / dry-run never
  emit.
- **Switch**: enabled only when `DFX_EVENT_QUEUE_DIR` is set; unset is a
  complete no-op.
- **Atomicity**: events are published via darwin-shell `dsh::queue::push` as
  independent spool files - never concurrent appends to one file. Job ids are
  a sanitised task_id plus a UUID.
- **Fault tolerance**: queue init/push failures only log `WARN event` and
  never change the fetch exit code.
- **Fields**: `task_id` / `event_kind` / `source` / `type` / `date_key` /
  `filename` / `run_id` / `manifest_path` / `data_path` / `data_hash` /
  `rows` / `finished_at` / `emitted_at`. Consumers dedupe by
  `(task_id, data_hash)` - a refetch changes data_hash, so stale events must
  not pass as current results.
