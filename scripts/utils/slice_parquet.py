#!/usr/bin/env python
#scripts/utils/slice_parquet.py
"""Slice one clean directory into per-trade-date day files.

    in : data/clean/{ct}/{src}/{date_key}/{symbol}.parquet x N
    out: <out_dir>/{YYYYMMDD}.parquet x N + _slice.json (self-check record)

Scope boundary
--------------
This script only slices. It does not decide whether a re-slice is needed, does
not compare old vs new, does not do the atomic promotion and does not set the
business mtime -- those belong to ``scripts/utils/slice_hist.sh``. It guarantees
one thing: "for this exact batch of input files, every day file is internally
consistent".

It does four things:
    1. Snapshot the input list (path + mtime_ns of every *.parquet).
    2. One duckdb ``ORDER BY trade_date`` over an explicit file list (never a
       directory glob), then *stream* one day file per trade date.
    3. Self-check, then re-verify the input list. The list must still be the
       same one; otherwise rc=4 and no marker is written.

Why not duckdb's ``COPY ... PARTITION_BY``
------------------------------------------
A 36-year date_key (e.g. 19901219_20260731) opens ~8700 output partitions, and
duckdb's partition writer keeps a buffer and a handle per partition: memory
grows with the *partition count*, not with the data volume. A directory of 12
files / 100k rows / 432KB blew up with OutOfMemoryError under memory_limit=1GB.
"Sort + stream day files" fixes it:
    - duckdb does the ORDER BY and spills to temp_directory past the limit, so
      memory stays bounded (this is why we do not pandas-concat-and-sort).
    - Writing opens exactly one day file at a time, so the peak is one batch
      plus one day of rows.
A side effect is that the ``_slice_date`` helper column disappears -- it was an
artifact of partition writes.

The input-list re-verification after step 2 is the only concurrency-sensitive
part and it is cheap: it compares only the (file count, max mtime_ns) against
the t0 snapshot. A change means someone is writing into the directory while we
slice (clean writes are tmp+rename, so a file mtime always moves) -> rc=4, and
the caller decides whether to retry.

Range trimming (on by default, ``--keep_out_of_range`` disables)
----------------------------------------------------------------
When date_key is ``YYYYMMDD_YYYYMMDD`` (hist) or ``YYYYMMDD`` (single), only
rows whose trade_date falls inside that closed interval are kept; out-of-range
rows are neither read out nor written:
    - the directory name equals the data range, so no stray dates enter the
      cache (saves disk and thousands of day files)
    - same semantics as the read side, ``_date_key_covers`` in selector.py
    - an unparsable date_key is not trimmed (old behaviour)
Note that sources like tickflow return "the most recent N bars" rather than the
requested interval and write the whole history into every range directory; with
trimming off that spreads 36 years across each range (8831/11806 day files seen
in production).

Self-check (on failure no _slice.json is written, rc=1)
    - sum(day file num_rows) == in-range input row count (the SQL count, not
      the footer total, when trimming)
    - every day file's trade_date row-group min/max == that file's own name

_slice.json fields (schema_version=2)
    src_files         : number of input files
    src_rows          : total input rows (including out-of-range)
    rows_out_of_range : rows dropped by range trimming (0 when not trimming)
    src_max_mtime_ns  : max input mtime in nanoseconds -- the freshness key that
                        slice_hist.sh compares against
    rows_by_date      : {YYYYMMDD: rows} -- the only contract the read side
                        uses to decide "was this date sliced". Dates with zero
                        rows never appear here; do not substitute file presence.

Usage:
    python scripts/utils/slice_parquet.py \
        --input_dir data/clean/stk_ohlcv/tushare/19901219_20260731 \
        --out_dir data/cache/stk_ohlcv/tushare/19901219_20260731.slice_tmp.123 \
        --clean_type stk_ohlcv --source tushare --date_key 19901219_20260731

Exit codes:
    0  success
    1  slicing / self-check failure (no _slice.json written)
    2  argument or contract error (no trade_date; trade_time seen without
       --allow_intraday)
    4  the input directory changed while slicing (not a constant snapshot), so
       the output is not trustworthy; retry
    5  no parquet in the directory / zero rows
"""

import argparse
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq


def _warn(msg: str) -> None:
    print(f"WARNING: {msg}", file=sys.stderr)


def _info(msg: str) -> None:
    print(msg)


# ============================================================== args


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Split a clean directory into per-trade-date day files "
        "(pure slicing; no freshness decision)"
    )
    p.add_argument("--input-dir", "--input_dir", required=True, help="clean directory (*.parquet inside)")
    p.add_argument("--out-dir", "--out_dir", required=True, help="output directory (must not exist; promotion is the caller's job)")
    p.add_argument("--clean-type", "--clean_type", required=True, help="clean_type (written to the marker)")
    p.add_argument("--source", "--source", required=True, help="data source (written to the marker)")
    p.add_argument("--date-key", "--date_key", required=True, help="date_key directory name (written to the marker)")
    p.add_argument(
        "--src-max-mtime-ns", "--src_max_mtime_ns",
        default=None,
        help="max input mtime as a nanosecond string; defaults to what this script stats",
    )
    p.add_argument("--memory-limit", "--memory_limit", default="1GB", help="duckdb memory_limit (default 1GB)")
    p.add_argument("--threads", "--threads", type=int, default=2, help="duckdb threads (default 2)")
    p.add_argument(
        "--temp-dir", "--temp_dir",
        default=None,
        help="duckdb spill directory (default <system tmp>/duckdb_slice/<pid>)",
    )
    p.add_argument("--compression", "--compression", default="zstd", help="parquet compression (default zstd)")
    p.add_argument(
        "--allow-intraday", "--allow_intraday",
        action="store_true",
        help="allow minute-level data carrying trade_time (default: refuse, since minute bars must not be split by day)",
    )
    p.add_argument(
        "--keep-out-of-range", "--keep_out_of_range",
        action="store_true",
        help=(
            "keep data outside the date_key interval (default: drop it, only in-range trade "
            "dates survive). Same as the environment variable SLICE_KEEP_OUT_OF_RANGE=1. "
            "Without this switch, history-returning sources like tickflow spread 36 years "
            "of data into every range directory"
        ),
    )
    args = p.parse_args(argv)
    # Environment equivalent, so the orchestrator (slice_hist.sh) only exports
    # the variable instead of threading a flag through every call site.
    if os.environ.get("SLICE_KEEP_OUT_OF_RANGE", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    ):
        args.keep_out_of_range = True
    return args


def date_range_of(date_key: str) -> Optional[Tuple[str, str]]:
    """date_key -> closed (start, end) interval in compact YYYYMMDD.

    Same semantics as the read side's ``_date_key_covers``:
        YYYYMMDD_YYYYMMDD -> [start, end]
        YYYYMMDD          -> [date_key, date_key]  (single mode, that one day)
        anything else     -> None (no trimming, old behaviour)
    """
    if "_" in date_key:
        start, end = date_key.split("_", 1)
    else:
        start = end = date_key
    if len(start) == 8 and len(end) == 8 and start.isdigit() and end.isdigit():
        return (start, end) if start <= end else (end, start)
    return None


# ============================================================== input snapshot


def list_inputs(input_dir: Path) -> List[Tuple[Path, int]]:
    """*.parquet directly inside the directory (no recursion) -> [(path, mtime_ns)]."""
    out: List[Tuple[Path, int]] = []
    for f in sorted(input_dir.glob("*.parquet")):
        name = f.name
        if name.startswith("_") or name.startswith("."):
            continue
        if ".slice_tmp" in name or ".slice_old" in name:
            continue
        try:
            if not f.is_file():
                continue
            mt = f.stat().st_mtime_ns
        except OSError:
            continue
        out.append((f, int(mt)))
    return out


def fingerprint(inputs: List[Tuple[Path, int]]) -> Tuple[int, int]:
    """(file count, max mtime_ns)."""
    if not inputs:
        return 0, 0
    return len(inputs), max(mt for _, mt in inputs)


def ns_to_sec(ns: int) -> str:
    """1763000000123456789 -> '1763000000.123456789'."""
    return f"{ns // 1_000_000_000}.{ns % 1_000_000_000:09d}"


# ============================================================== duckdb


def connect(memory_limit: str, threads: int, temp_dir: Path):
    import duckdb

    temp_dir.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute(f"SET memory_limit='{memory_limit}'")
    con.execute(f"SET threads={int(threads)}")
    con.execute(f"SET temp_directory='{temp_dir.as_posix()}'")
    con.execute("SET preserve_insertion_order=false")
    return con


def sql_source(paths: List[Path]) -> str:
    """Explicit file list: read_parquet(['a','b',...], union_by_name = true).

    Not ``read_parquet('dir/*.parquet')``: duckdb would glob at scan time, so a
    symbol appearing mid-slice would be mixed in and the result would no longer
    be the t0 snapshot.

    ``union_by_name = true``: clean outputs commonly hold an all-null column (read
    as the null type) or even a zero-row file, so schemas differ within one
    directory. duckdb otherwise reads the rest with the first file's schema and
    fails with ``failed to cast column "close_prev" from type DOUBLE to "NULL"``
    (gold_sge/tushare, 2026-11-24). Merging by column name lets a null-typed
    column widen to a real type (DOUBLE) and read through.
    """
    items = ", ".join("'" + str(p).replace("'", "''") + "'" for p in paths)
    return f"read_parquet([{items}], union_by_name = true)"


def trade_date_expr(con, src: str) -> Tuple[str, bool]:
    """Return (SQL expression normalising trade_date to YYYYMMDD, has trade_time)."""
    desc = con.execute(f"DESCRIBE SELECT * FROM {src}").fetchall()
    cols: Dict[str, str] = {row[0]: str(row[1]).upper() for row in desc}

    if "trade_date" not in cols:
        raise KeyError("trade_date")
    if "trade_time" in cols:
        return "", True

    td_type = cols["trade_date"]
    if td_type.startswith("DATE"):
        return "strftime(trade_date, '%Y%m%d')", False
    if td_type.startswith("TIMESTAMP"):
        return "strftime(CAST(trade_date AS TIMESTAMP), '%Y%m%d')", False
    # VARCHAR may carry a time part or hyphens; normalise to an 8-char compact
    # string so the ordering and the day segmentation agree.
    return "substr(replace(CAST(trade_date AS VARCHAR), '-', ''), 1, 8)", False


def input_rows(paths: List[Path]) -> int:
    """Total input rows from the footers (no data pages read)."""
    return sum(pq.ParquetFile(p).metadata.num_rows for p in paths)


# ============================================================== sort + stream days


def write_dates(
    con,
    src: str,
    td_expr: str,
    has_symbol: bool,
    out_dir: Path,
    compression: str,
    rows_per_batch: int = 65536,
    where_sql: str = "",
) -> List[Tuple[str, Path]]:
    """SELECT ... ORDER BY trade_date[, symbol] -> stream {YYYYMMDD}.parquet files.

    Memory model:
        - The sort must materialise everything, but duckdb spills to
          temp_directory past memory_limit, so memory stays bounded (this is
          why we do not pandas-concat-and-sort).
        - Writing opens one day file at a time; the peak is one batch plus that
          day's rows. Not PARTITION_BY: that keeps one buffer per partition and
          spends memory with the partition count.

    ORDER BY makes dates contiguous, so one flush per date change suffices.

    Column order: ``* REPLACE (... AS trade_date)`` swaps trade_date in place and
    preserves the input file's physical column order. Writing
    ``SELECT COLUMNS(* EXCLUDE (trade_date)), expr AS trade_date`` would move
    trade_date to the last column, and positional readers downstream would
    misalign.

    ``where_sql`` is the range trim (out-of-range rows are never read out); see
    date_range_of().

    Returns [(YYYYMMDD, path)] in ascending date order.
    """
    order_cols = [td_expr] + (["symbol"] if has_symbol else [])
    sql = f"""
        SELECT * REPLACE ({td_expr} AS trade_date)
        FROM {src}
        {where_sql}
        ORDER BY {", ".join(order_cols)}
    """

    files: List[Tuple[str, Path]] = []
    cur_date: Optional[str] = None
    buf: List[pa.RecordBatch] = []

    def flush(d: str, chunks: List[pa.RecordBatch]) -> Path:
        table = pa.Table.from_batches(chunks)
        final = out_dir / f"{d}.parquet"
        tmp = out_dir / f".{d}.tmp"
        pq.write_table(table, tmp, compression=compression)
        tmp.replace(final)
        return final

    cur = con.execute(sql)
    # duckdb 1.5 deprecates fetch_record_batch; to_arrow_reader is preferred and
    # is equally streaming.
    try:
        reader = cur.to_arrow_reader(batch_size=rows_per_batch)
    except (AttributeError, TypeError):
        reader = cur.fetch_record_batch(rows_per_batch=rows_per_batch)
    for batch in reader:
        idx = batch.schema.get_field_index("trade_date")
        if idx < 0:
            raise ValueError("result set has no trade_date column")
        col = batch.column(idx)
        n = len(col)
        if n == 0:
            continue

        # Find the date-change points vectorised; the Python loop is per date,
        # not per row.
        seg_start = 0
        for seg_end in _date_segments(col) + [n]:
            d = _compact(col[seg_start].as_py())
            if cur_date is None:
                cur_date = d
            if d != cur_date:
                files.append((cur_date, flush(cur_date, buf)))
                buf = []
                cur_date = d
            buf.append(batch.slice(seg_start, seg_end - seg_start))
            seg_start = seg_end

    if buf and cur_date is not None:
        files.append((cur_date, flush(cur_date, buf)))
    return files


def _date_segments(col) -> List[int]:
    """Positions where a new day starts (already ORDER BY-sorted, so dates repeat contiguously)."""
    n = len(col)
    if n <= 1:
        return []
    neq = pc.not_equal(col.slice(1), col.slice(0, n - 1))
    return [i + 1 for i in pc.indices_nonzero(neq).to_pylist()]


def _compact(v) -> str:
    """Any trade_date representation -> compact YYYYMMDD."""
    if v is None:
        return ""
    if hasattr(v, "strftime"):
        return v.strftime("%Y%m%d")
    return str(v).replace("-", "")[:8]


def verify_outputs(files: List[Tuple[str, Path]], expect_rows: int) -> Dict[str, int]:
    """Self-check; any failure raises ValueError.

        1. Row conservation: sum(day file num_rows) == expected in-range rows.
        2. Per day: the trade_date row-group min/max equals the file name.
    Returns rows_by_date.
    """
    total = 0
    rows_by_date: Dict[str, int] = {}
    for d, path in files:
        pf = pq.ParquetFile(path)
        md = pf.metadata
        total += md.num_rows
        rows_by_date[d] = md.num_rows

        names = pf.schema_arrow.names
        if "trade_date" not in names:
            raise ValueError(f"{path.name}: no trade_date column")
        col_idx = names.index("trade_date")

        checked = True
        for rg in range(md.num_row_groups):
            st = md.row_group(rg).column(col_idx).statistics
            if st is None or st.min is None or st.max is None:
                checked = False
                break
            if _compact(st.min) != d or _compact(st.max) != d:
                raise ValueError(
                    f"{path.name}: row_group {rg} trade_date is "
                    f"{_compact(st.min)}..{_compact(st.max)}, expected {d}"
                )

        if not checked:
            vals = {_compact(v) for v in pf.read(columns=["trade_date"])["trade_date"].to_pylist()}
            if vals != {d}:
                raise ValueError(f"{path.name}: trade_date values {sorted(vals)[:3]} != {d}")

    if total != expect_rows:
        raise ValueError(f"row count mismatch: output {total} != input {expect_rows}")
    return rows_by_date


# ============================================================== marker


def write_marker(
    out_dir: Path,
    args: argparse.Namespace,
    n_files: int,
    n_rows: int,
    max_mtime_ns: int,
    rows_by_date: Dict[str, int],
    rows_out_of_range: int = 0,
) -> Path:
    import duckdb

    meta = {
        "schema_version": 2,
        "clean_type": args.clean_type,
        "source": args.source,
        "date_key": args.date_key,
        "src_files": n_files,
        "src_rows": n_rows,
        "src_max_mtime": ns_to_sec(max_mtime_ns),
        "src_max_mtime_ns": max_mtime_ns,
        "rows_by_date": dict(sorted(rows_by_date.items())),
        "rows_out_of_range": int(rows_out_of_range),
        "engine": f"duckdb {duckdb.__version__}",
        "memory_limit": args.memory_limit,
        "threads": int(args.threads),
        "compression": args.compression,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    }
    marker = out_dir / "_slice.json"
    marker.write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return marker


# ============================================================== main flow


def slice_dir(args: argparse.Namespace) -> int:
    input_dir = Path(args.input_dir)
    out_dir = Path(args.out_dir)

    if not input_dir.is_dir():
        _warn(f"input directory does not exist: {input_dir}")
        return 2

    # ---- t0: input snapshot ----
    inputs = list_inputs(input_dir)
    if not inputs:
        _warn(f"no parquet in directory: {input_dir}")
        return 5

    paths = [p for p, _ in inputs]
    n_files, max_ns = fingerprint(inputs)
    if args.src_max_mtime_ns:
        max_ns = int(str(args.src_max_mtime_ns).strip())
    n_total = input_rows(paths)
    if n_total == 0:
        _warn(f"input has 0 rows: {input_dir}")
        return 5

    # Range trim: rows outside date_key never enter the cache (on by default).
    rng = None if args.keep_out_of_range else date_range_of(args.date_key)

    _info(f"input: {n_files} files / {n_total} rows (max_mtime_ns={max_ns})")
    if rng:
        _info(f"range trim: keep {rng[0]}..{rng[1]} only (--keep_out_of_range disables)")
    elif args.keep_out_of_range:
        _info("range trim: off (--keep_out_of_range / SLICE_KEEP_OUT_OF_RANGE)")

    # ---- output directory must be clean ----
    if out_dir.exists():
        _warn(f"output directory already exists, refusing to overwrite: {out_dir}")
        return 2
    out_dir.mkdir(parents=True)

    temp_root = (
        Path(args.temp_dir)
        if args.temp_dir
        else Path(tempfile.gettempdir()) / "duckdb_slice" / f"pid{os.getpid()}"
    )
    # Spill files from the sort are ours to clean up; an explicit --temp_dir
    # belongs to the caller.
    owned_temp = not args.temp_dir

    # ---- t2: sort + stream one file per date ----
    src = sql_source(paths)
    con = connect(args.memory_limit, args.threads, temp_root)
    try:
        td_expr, has_time = trade_date_expr(con, src)
        if has_time:
            if not args.allow_intraday:
                _warn("trade_time detected (minute-level); refusing to split by day. Pass --allow_intraday to force")
                return 2
            td_expr = "strftime(CAST(trade_time AS TIMESTAMP), '%Y%m%d')"
        has_symbol = any(row[0] == "symbol" for row in con.execute(f"DESCRIBE SELECT * FROM {src}").fetchall())

        where_sql = ""
        if rng:
            where_sql = f"WHERE {td_expr} BETWEEN '{rng[0]}' AND '{rng[1]}'"
            # In-range row count: the basis for the self-check (the footer total
            # includes out-of-range rows).
            n_expect = int(
                con.execute(f"SELECT count(*) FROM {src} {where_sql}").fetchone()[0]
            )
        else:
            n_expect = n_total
        if n_expect == 0:
            _info(f"0 rows in range (no day files, marker only): {input_dir}")

        files = write_dates(
            con,
            src,
            td_expr,
            has_symbol,
            out_dir,
            args.compression,
            where_sql=where_sql,
        )
    finally:
        con.close()
        if owned_temp:
            shutil.rmtree(temp_root, ignore_errors=True)
    if not files and n_expect > 0:
        _warn(f"{n_expect} rows were expected in range but no day file was produced")
        return 1

    # ---- t3: self-check ----
    try:
        rows_by_date = verify_outputs(files, n_expect)
    except ValueError as e:
        _warn(f"self-check failed: {e}")
        return 1

    # ---- t4: re-verify the input snapshot (must be the same one) ----
    now_count, now_max = fingerprint(list_inputs(input_dir))
    if (now_count, now_max) != (n_files, max_ns):
        _warn(
            "input directory changed while slicing, output is not trustworthy: "
            f"file count {n_files}->{now_count}, max_mtime_ns {max_ns}->{now_max}"
        )
        return 4

    # ---- t5: write the marker (the caller promotes only when it exists) ----
    write_marker(
        out_dir,
        args,
        n_files,
        n_total,
        max_ns,
        rows_by_date,
        rows_out_of_range=n_total - n_expect,
    )

    span = f"({files[0][0]}..{files[-1][0]})" if files else "(no dates)"
    extra = f", dropped {n_total - n_expect} out-of-range rows" if n_total != n_expect else ""
    _info(f"OK: sliced {len(files)} dates / {n_expect} rows {span}{extra} -> {out_dir}")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    if args.threads < 1:
        _warn("--threads must be a positive integer")
        return 2
    try:
        return slice_dir(args)
    except KeyboardInterrupt:
        return 130
    except Exception as e:
        _warn(f"exception: {e}")
        import traceback

        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
