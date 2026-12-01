"""Unit tests for the done-tier checkpoint module."""

from __future__ import annotations

from pathlib import Path

import pytest

from darwin_fetcher import done
from darwin_fetcher.constants import (
    DONE_PREFIX_DONE,
    DONE_PREFIX_EMPTY,
    DONE_PREFIX_FAIL,
    DONE_PREFIX_SKIP,
    EXIT_EXISTS,
    EXIT_INTERRUPTED,
    EXIT_OK,
    EXIT_SKIP,
)


@pytest.fixture
def base(tmp_path: Path) -> Path:
    return done.done_base_path(
        tmp_path,
        stage="fetch",
        source="baostock",
        ftype="stock_daily",
        date_key="20261127",
        filename="20261127",
        done_dir="data/done",
    )


class TestPaths:
    def test_layout_mirrors_raw_tree(self, tmp_path: Path, base: Path):
        assert base == tmp_path / "data/done/fetch/baostock/stock_daily/20261127/20261127"

    def test_prefixed_filenames(self, base: Path):
        assert done.prefixed(base, DONE_PREFIX_DONE) == base.with_name("done.20261127.json")
        assert done.prefixed(base, DONE_PREFIX_EMPTY) == base.with_name("empty.20261127.json")
        assert done.prefixed(base, DONE_PREFIX_FAIL) == base.with_name("fail.20261127.json")
        assert done.prefixed(base, DONE_PREFIX_SKIP) == base.with_name("skip.20261127.json")

    def test_hist_date_key_uses_range(self, tmp_path: Path):
        base = done.done_base_path(
            tmp_path, stage="fetch", source="baostock", ftype="stock_hist",
            date_key="20260101_20260131", filename="600000.SH",
        )
        assert "20260101_20260131/600000.SH" in base.as_posix()


class TestPrefixMapping:
    def test_ok_with_rows_is_done(self):
        assert done.prefix_for_exit_code(EXIT_OK, rows=5) == DONE_PREFIX_DONE

    def test_ok_without_rows_is_empty(self):
        assert done.prefix_for_exit_code(EXIT_OK, rows=0) == DONE_PREFIX_EMPTY

    def test_skip_maps_to_skip(self):
        assert done.prefix_for_exit_code(EXIT_SKIP) == DONE_PREFIX_SKIP

    def test_exists_backfills_done(self):
        assert done.prefix_for_exit_code(EXIT_EXISTS) == DONE_PREFIX_DONE

    def test_failure_codes_map_to_fail(self):
        for code in (1, 2, 3, 4, 7):
            assert done.prefix_for_exit_code(code) == DONE_PREFIX_FAIL

    def test_interrupted_writes_nothing(self):
        assert done.prefix_for_exit_code(EXIT_INTERRUPTED) is None


class TestRecords:
    def test_write_and_is_processed(self, base: Path):
        assert not done.is_processed(base)
        done.write_unit_record(base, DONE_PREFIX_DONE, {"rows": 10})
        assert done.is_processed(base)

    def test_fail_is_not_processed(self, base: Path):
        done.write_unit_record(base, DONE_PREFIX_FAIL, {"error": "x"})
        assert not done.is_processed(base)

    def test_variants_are_mutually_exclusive(self, base: Path):
        done.write_unit_record(base, DONE_PREFIX_FAIL, {"error": "x"})
        done.write_unit_record(base, DONE_PREFIX_DONE, {"rows": 1})
        assert not done.prefixed(base, DONE_PREFIX_FAIL).exists()
        assert done.prefixed(base, DONE_PREFIX_DONE).exists()

    def test_record_is_minimal_and_standalone(self, tmp_path: Path, base: Path):
        """Checkpoint records never absorb manifest fields (kept separate)."""
        manifest = tmp_path / "m.json"
        manifest.write_text(
            '{"rows": 42, "data_hash": "sha256:abc"}', encoding="utf-8"
        )
        done.write_unit_record(
            base, DONE_PREFIX_DONE, {"stage": "fetch", "unit": "u", "rows": 3}
        )
        import json

        payload = json.loads(done.prefixed(base, DONE_PREFIX_DONE).read_text(encoding="utf-8"))
        # Only the payload's own fields are present; the manifest is untouched.
        assert payload == {"stage": "fetch", "unit": "u", "rows": 3}
        assert json.loads(manifest.read_text(encoding="utf-8"))["rows"] == 42

    def test_clear_unit_removes_everything(self, base: Path):
        for prefix in (DONE_PREFIX_DONE, DONE_PREFIX_EMPTY, DONE_PREFIX_FAIL, DONE_PREFIX_SKIP):
            done.write_unit_record(base, prefix, {})
        done.clear_unit(base)
        for prefix in (DONE_PREFIX_DONE, DONE_PREFIX_EMPTY, DONE_PREFIX_FAIL, DONE_PREFIX_SKIP):
            assert not done.prefixed(base, prefix).exists()
