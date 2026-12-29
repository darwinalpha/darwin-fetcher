#tests/unit/test_derive.py
"""Unit tests for the derive engine.

Covers the three layers of src/darwin_fetcher/derive.py:

* formula compilation -- old-fetch's three-pass token substitution (lag-1
  dep, lag-0 dep, method call, bare self field) and the restricted-eval
  expansion
* topological ordering -- Kahn over the formula graph, cycle detection
* the end-to-end derive flow on synthetic stk_close data -- symbol
  alignment, lag-1 resolution through the previous trade date, first-row
  policy, expect_zero consistency, output column projection

The end-to-end fixture writes a fake select tree (data/select/...) with
trd_calendar for t-1 resolution, then asserts the exact output frame.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from darwin_fetcher.derive import (
    DeriveSkipError,
    DeriveConfigError,
    FormulaError,
    compile_formula,
    derive,
    evaluate_formula,
    topo_sort_fields,
)


# ============================================================ formula


class TestCompileFormula:
    def test_lag1_dep_expands_to_deps_lookup(self):
        expr = compile_formula(
            "close_prev",
            "stk_ohlcv(t-1).close",
            self_fields={"close"},
            dep_types={"stk_ohlcv"},
        )
        assert expr == '_deps["stk_ohlcv@lag1"]["close"]'

    def test_lag0_dep_expands_to_deps_lookup(self):
        expr = compile_formula(
            "x",
            "stk_adj.adj_factor",
            self_fields=set(),
            dep_types={"stk_adj"},
        )
        assert expr == '_deps["stk_adj@lag0"]["adj_factor"]'

    def test_isna_method_call_becomes_pd_isna(self):
        expr = compile_formula(
            "is_first",
            "close_prev.isna()",
            self_fields={"close_prev"},
            dep_types=set(),
        )
        assert expr == 'pd.isna(_self["close_prev"])'

    def test_bare_self_field_and_arithmetic(self):
        expr = compile_formula(
            "change",
            "(high - low) / close_adj * 100",
            self_fields={"high", "low", "close_adj"},
            dep_types=set(),
        )
        assert expr == '(_self["high"] - _self["low"]) / _self["close_adj"] * 100'

    def test_long_placeholders_expand_without_prefix_collision(self):
        # 10+ placeholders: __P1__ must not be mangled by __P10__.
        fields = {f"f{i}" for i in range(12)}
        formula = " + ".join(sorted(fields))
        expr = compile_formula("sum12", formula, self_fields=fields, dep_types=set())
        assert expr.count('_self["') == 12
        for name in sorted(fields):
            assert f'_self["{name}"]' in expr

    def test_unknown_dep_token_is_left_for_eval_to_fail(self):
        # A ct that is not a declared dep stays verbatim; the restricted eval
        # then raises (NameError under __builtins__ = {}), which the caller
        # maps to FormulaError.
        expr = compile_formula(
            "x",
            "unknown_ct.field",
            self_fields=set(),
            dep_types={"stk_ohlcv"},
        )
        assert expr == "unknown_ct.field"


class TestEvaluateFormula:
    def _frame(self) -> pd.DataFrame:
        return pd.DataFrame({"a": [1.0, 2.0, 3.0], "b": [10.0, 20.0, 30.0]})

    def test_scalar_broadcasts_to_series(self):
        out = evaluate_formula(
            "x",
            "1.0",
            self_fields={"a", "b"},
            dep_types=set(),
            self_df=self._frame(),
            deps={},
        )
        assert isinstance(out, pd.Series)
        assert list(out) == [1.0, 1.0, 1.0]

    def test_arithmetic_over_self_fields(self):
        out = evaluate_formula(
            "x",
            "a + b",
            self_fields={"a", "b"},
            dep_types=set(),
            self_df=self._frame(),
            deps={},
        )
        assert list(out) == [11.0, 22.0, 33.0]

    def test_dep_field_lookup(self):
        dep = pd.DataFrame({"adj_factor": [2.0, 4.0, 6.0]})
        out = evaluate_formula(
            "x",
            "a * stk_adj.adj_factor",
            self_fields={"a"},
            dep_types={"stk_adj"},
            self_df=self._frame(),
            deps={"stk_adj@lag0": dep},
        )
        assert list(out) == [2.0, 8.0, 18.0]

    def test_broken_expression_raises_formula_error(self):
        with pytest.raises(FormulaError):
            evaluate_formula(
                "x",
                "unknown_ct.field",
                self_fields=set(),
                dep_types={"other"},
                self_df=self._frame(),
                deps={},
            )


# ============================================================ topo sort


class TestTopoSort:
    def test_dependency_order_is_respected(self):
        order = topo_sort_fields(
            {
                "change": "close - close_adj",
                "close_adj": "close_prev * 2",
                "close_prev": "close * 1",
            }
        )
        assert order.index("close_prev") < order.index("close_adj")
        assert order.index("close_adj") < order.index("change")

    def test_cycle_raises_formula_error(self):
        with pytest.raises(FormulaError):
            topo_sort_fields({"a": "b + 1", "b": "a + 1"})


# ============================================================ end to end


def _write_select_parquet(
    base: Path, date: str, ct: str, frame: pd.DataFrame
) -> None:
    out = base / date / ct
    out.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(out / f"{ct}.parquet", compression="zstd", index=False)


STK_CLOSE_CONTRACT = {
    "clean_type": "stk_close",
    "depends_on": [
        {"clean_type": "stk_ohlcv", "lag": 0, "source": True},
        {"clean_type": "stk_ohlcv", "lag": 1},
        {"clean_type": "stk_adj", "lag": 0},
        {"clean_type": "stk_adj", "lag": 1},
    ],
    "output": [
        "symbol",
        "trade_date",
        "close",
        "close_prev",
        "close_adj",
        "is_first",
    ],
    "sort": {"symbol": "ascending"},
    "first_row_policy": "keep_with_flag",
    "on_prev_missing": "skip",
    "fields": {
        "close_prev": {"formula": "stk_ohlcv(t-1).close"},
        "close_adj": {
            "formula": "close_prev * stk_adj.adj_factor / stk_adj(t-1).adj_factor",
            "expect_zero": "close_adj - stk_ohlcv.close_adj",
            "tolerance": 0.0001,
        },
        "is_first": {"formula": "close_prev.isna()"},
    },
}


@pytest.fixture()
def select_tree(tmp_path: Path) -> Path:
    """A fake select tree: t-2/t-1/t0 ohlcv + adj frames + trd_calendar."""
    base = tmp_path / "data/select"

    cal = pd.DataFrame(
        {
            "cal_date": ["20261201", "20261202", "20261203"],
            "is_open": [1, 1, 1],
        }
    )
    _write_select_parquet(base, "20261203", "trd_calendar", cal)

    # adj_factor == close_adj / close exactly, so the expect_zero check is a
    # real identity when the lag-1 rows line up.
    ohlcv = {
        "20261202": pd.DataFrame(
            {
                "symbol": ["000001.SZ", "600000.SH"],
                "trade_date": ["20261202"] * 2,
                "close": [10.0, 20.0],
                "close_adj": [10.5, 21.0],
            }
        ),
        "20261203": pd.DataFrame(
            {
                "symbol": ["000001.SZ", "600000.SH"],
                "trade_date": ["20261203"] * 2,
                "close": [11.0, 21.0],
                # close_adj(t0) = close_prev * adj0/adj1 by construction, so
                # the expect_zero identity (close_adj - stk_ohlcv.close_adj)
                # is exactly zero for every row.
                "close_adj": [10.0 * 1.05 / 1.05, 20.0 * 1.02 / 1.05],
            }
        ),
    }
    adj = {
        "20261202": pd.DataFrame(
            {
                "symbol": ["000001.SZ", "600000.SH"],
                "adj_factor": [1.05, 1.05],
            }
        ),
        "20261203": pd.DataFrame(
            {
                "symbol": ["000001.SZ", "600000.SH"],
                "adj_factor": [1.05, 1.02],
            }
        ),
    }
    for date in ("20261202", "20261203"):
        _write_select_parquet(base, date, "stk_ohlcv", ohlcv[date])
        _write_select_parquet(base, date, "stk_adj", adj[date])
    return base


class TestDeriveEndToEnd:
    def test_full_flow_matches_expected_frame(self, select_tree: Path):
        result = derive(STK_CLOSE_CONTRACT, "20261203", select_tree)
        df = result.df

        assert list(df.columns) == STK_CLOSE_CONTRACT["output"]
        assert list(df["symbol"]) == ["000001.SZ", "600000.SH"]

        by_sym = df.set_index("symbol")
        # close_prev = lag-1 close
        assert by_sym.loc["000001.SZ", "close_prev"] == 10.0
        assert by_sym.loc["600000.SH", "close_prev"] == 20.0
        # close_adj = prev_close * adj0 / adj1
        assert by_sym.loc["000001.SZ", "close_adj"] == pytest.approx(10.0)
        assert by_sym.loc["600000.SH", "close_adj"] == pytest.approx(
            20.0 * 1.02 / 1.05
        )
        # is_first: both symbols have a lag-1 row
        assert not df["is_first"].any()

        # expect_zero holds by construction (adj_factor = close_adj/close).
        cz = result.consistency["close_adj"]
        assert cz["nonzero"] == 0
        assert cz["zero_pct"] == 100.0

    def test_first_row_is_flagged_when_prev_missing(self, select_tree: Path):
        # Drop one symbol from the t-1 ohlcv: its close_prev becomes NaN.
        base = select_tree / "20261202" / "stk_ohlcv"
        frame = pd.read_parquet(base / "stk_ohlcv.parquet")
        frame = frame[frame["symbol"] == "000001.SZ"]
        frame.to_parquet(base / "stk_ohlcv.parquet", compression="zstd", index=False)

        result = derive(STK_CLOSE_CONTRACT, "20261203", select_tree)
        df = result.df.set_index("symbol")
        assert bool(df.loc["000001.SZ", "is_first"]) is False
        assert bool(df.loc["600000.SH", "is_first"]) is True
        assert np.isnan(df.loc["600000.SH", "close_prev"])

    def test_missing_base_table_raises_skip(self, tmp_path: Path):
        empty = tmp_path / "data/select"
        empty.mkdir(parents=True)
        with pytest.raises(Exception) as excinfo:  # DeriveSkipError (exit 5)
            derive(STK_CLOSE_CONTRACT, "20261203", empty)
        assert "no usable lag:0 base table" in str(excinfo.value)

    def test_non_derived_contract_rejected(self, select_tree: Path):
        bad = dict(STK_CLOSE_CONTRACT)
        bad["depends_on"] = []
        with pytest.raises(DeriveConfigError):
            derive(bad, "20261203", select_tree)

    def test_missing_lag1_files_are_a_skipped_gap(self, select_tree: Path):
        """No t-1 select output -> GAP, skip (exit 5), not a formula failure.

        Deliberate change from old-fetch (which let the KeyError surface as a
        formula failure): a missing t-1 means some earlier day was never
        selected -- its fetch/clean/slice has not finished -- so the unit is
        "not derivable *yet*", not broken. Skipping keeps the batch moving and
        the date is recomputed by itself once the gap is filled (the input
        fingerprint changes). The message names the missing tables so the
        operator sees which day to backfill.
        """
        import shutil

        shutil.rmtree(select_tree / "20261202")
        with pytest.raises(DeriveSkipError) as excinfo:
            derive(dict(STK_CLOSE_CONTRACT), "20261203", select_tree)
        message = str(excinfo.value)
        assert "GAP" in message
        assert "stk_ohlcv@lag1" in message
        assert "20261202" in message

    def test_partial_symbol_missing_in_lag1_yields_nan_and_flag(self, select_tree: Path):
        """A lag-1 file exists but lacks one symbol -> that row is NaN + flagged.

        This is the graceful half of the policy: symbol-level absence aligns
        to NaN (not a formula error), and first_row_policy=keep_with_flag
        marks the row through is_first.
        """
        src = select_tree / "20261202" / "stk_ohlcv" / "stk_ohlcv.parquet"
        frame = pd.read_parquet(src)
        frame[frame["symbol"] == "000001.SZ"].to_parquet(
            src, compression="zstd", index=False
        )
        # The t-1 adj frame must keep both symbols or close_adj stays derivable
        # only for the surviving one; restrict it the same way.
        adj_src = select_tree / "20261202" / "stk_adj" / "stk_adj.parquet"
        adj = pd.read_parquet(adj_src)
        adj[adj["symbol"] == "000001.SZ"].to_parquet(
            adj_src, compression="zstd", index=False
        )

        result = derive(dict(STK_CLOSE_CONTRACT), "20261203", select_tree)
        df = result.df.set_index("symbol")
        assert bool(df.loc["000001.SZ", "is_first"]) is False
        assert bool(df.loc["600000.SH", "is_first"]) is True
        assert np.isnan(df.loc["600000.SH", "close_prev"])

    def test_first_row_policy_drop_works_without_close_prev(self, select_tree: Path):
        """first_row_policy=drop inspects any lag>0 derived field, not just close_prev."""
        src = select_tree / "20261202" / "stk_ohlcv" / "stk_ohlcv.parquet"
        frame = pd.read_parquet(src)
        frame[frame["symbol"] == "000001.SZ"].to_parquet(
            src, compression="zstd", index=False
        )
        custom_contract = {
            "clean_type": "stk_vol_ratio",
            "depends_on": [
                {"clean_type": "stk_ohlcv", "lag": 0, "source": True},
                {"clean_type": "stk_ohlcv", "lag": 1},
            ],
            "output": ["symbol", "trade_date", "prev_close_custom"],
            "first_row_policy": "drop",
            "fields": {
                "prev_close_custom": {"formula": "stk_ohlcv(t-1).close"},
            },
        }

        result = derive(custom_contract, "20261203", select_tree)
        assert list(result.df["symbol"]) == ["000001.SZ"]
        assert any("prev_close_custom" in w for w in result.warnings)


class TestClosePrevDoubleCheck:
    def test_close_prev_expect_zero_against_stk_preclose(self, select_tree: Path):
        """Self-computed close(t-1) is checked against the source stk_preclose
        contract rather than silently trusted."""
        _write_select_parquet(
            select_tree,
            "20261203",
            "stk_preclose",
            pd.DataFrame(
                {
                    "symbol": ["000001.SZ", "600000.SH"],
                    "trade_date": ["20261203"] * 2,
                    "close_prev": [10.0, 20.0],
                }
            ),
        )
        contract = {
            "clean_type": "stk_close_min",
            "depends_on": [
                {"clean_type": "stk_ohlcv", "lag": 0, "source": True},
                {"clean_type": "stk_ohlcv", "lag": 1},
                {"clean_type": "stk_preclose", "lag": 0},
            ],
            "output": ["symbol", "trade_date", "close", "close_prev"],
            "sort": {"symbol": "ascending"},
            "first_row_policy": "keep_with_flag",
            "on_prev_missing": "skip",
            "fields": {
                "close_prev": {
                    "formula": "stk_ohlcv(t-1).close",
                    "expect_zero": "close_prev - stk_preclose.close_prev",
                    "tolerance": 0.01,
                }
            },
        }
        result = derive(contract, "20261203", select_tree)
        assert result.consistency["close_prev"]["nonzero"] == 0
        assert result.consistency["close_prev"]["zero_pct"] == 100.0

        # A divergent source value is reported, not fatal.
        path = select_tree / "20261203" / "stk_preclose" / "stk_preclose.parquet"
        frame = pd.read_parquet(path)
        frame.loc[frame["symbol"] == "000001.SZ", "close_prev"] = 9.5
        frame.to_parquet(path, compression="zstd", index=False)
        result2 = derive(contract, "20261203", select_tree)
        assert result2.consistency["close_prev"]["nonzero"] == 1
        assert any("expect_zero inconsistent: close_prev" in w for w in result2.warnings)
