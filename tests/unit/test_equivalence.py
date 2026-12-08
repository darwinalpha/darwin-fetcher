"""Result equivalence: schema/order first, then a row diff within tolerance.

Tolerances follow old-fetch's values_equal: tick 0.01 absolute, 1e-4 relative.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from darwin_fetcher.selector import _df_equal


def frame(close=(1.0, 2.0), symbol=("A", "B")):
    return pd.DataFrame({"symbol": list(symbol), "close": list(close)})


def test_identical_frames_are_equal():
    assert _df_equal(frame(), frame())


def test_float_jitter_inside_tolerance_is_equal():
    assert _df_equal(frame(), frame(close=(1.0001, 2.0002)))


def test_change_beyond_tolerance_is_not_equal():
    assert not _df_equal(frame(), frame(close=(1.5, 2.0)))


def test_column_reorder_is_not_equal():
    other = frame()[["close", "symbol"]]
    assert not _df_equal(frame(), other)


def test_row_reorder_is_not_equal():
    assert not _df_equal(frame(), frame(symbol=("B", "A"), close=(2.0, 1.0)))


def test_na_positions_must_agree():
    old = frame()
    new = frame()
    new.loc[0, "close"] = np.nan
    assert not _df_equal(old, new)


def test_string_change_is_strict():
    assert not _df_equal(frame(), frame(symbol=("A", "C")))
