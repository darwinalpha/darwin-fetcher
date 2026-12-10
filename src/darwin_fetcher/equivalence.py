#src/darwin_fetcher/equivalence.py
"""Shared stage-output persistence helpers (equivalence check & sorting)."""

from __future__ import annotations

from pathlib import Path
from typing import Dict

import numpy as np
import pandas as pd

# Statistical equivalence tolerances, ported from old-fetch's
# src/darwin_fetch/utils/values.py: an A-share tick (0.01) and a 1e-4 relative
# tolerance for large integers (volume/amount) whose float tails wobble.
TICK_SIZE = 0.01
REL_TOL = 1e-4


def relative_to_root(path: Path, root: Path) -> str:
    """Render *path* relative to *root* when it lies inside it."""
    try:
        return Path(path).resolve().relative_to(root.resolve()).as_posix()
    except (ValueError, IndexError, OSError):
        return str(path)


def df_equal(old: pd.DataFrame, new: pd.DataFrame) -> bool:
    """Result equivalence: same schema/order, then row diff within tolerance.

    Steps (see HANDOFF §15.19):
      1. columns AND their order, and row count, must match -- a column
         reorder would otherwise make every row look different;
      2. if key columns exist (symbol / trade_date), their order must match;
         a reorder is a change (we do not silently sort results);
      3. diff the frames; numeric differences inside the two-level tolerance
         count as equal, NA positions must agree, other types compare strictly.
    Any comparison fault is conservative -> "changed" (write and propagate).
    """
    try:
        if list(old.columns) != list(new.columns) or len(old) != len(new):
            return False
        keys = [column for column in ("symbol", "trade_date") if column in old.columns]
        if keys and not old[keys].equals(new[keys]):
            return False

        for column in old.columns:
            left, right = old[column], new[column]
            na_l, na_r = pd.isna(left), pd.isna(right)
            if not na_l.equals(na_r):
                return False
            if pd.api.types.is_numeric_dtype(left) and pd.api.types.is_numeric_dtype(right):
                a = left.to_numpy(dtype="float64", na_value=float("nan"))
                b = right.to_numpy(dtype="float64", na_value=float("nan"))
                present = ~(np.isnan(a) | np.isnan(b))
                if present.any():
                    diff = np.abs(a[present] - b[present])
                    denom = np.maximum(np.abs(a[present]), np.abs(b[present]))
                    rel = np.divide(
                        diff, denom, out=np.zeros_like(diff), where=denom > 0
                    )
                    bad = (diff > TICK_SIZE) & (rel > REL_TOL)
                    if bad.any():
                        return False
            else:
                if not left.equals(right):
                    return False
        return True
    except Exception:  # noqa: BLE001 - a fault means "changed", never swallow
        return False


def sort_for_output(frame: pd.DataFrame, sort_spec: Dict[str, str]) -> pd.DataFrame:
    """Sort by the contract's sort spec, skipping columns not in the frame."""
    by = [name for name in sort_spec if name in frame.columns]
    if not by:
        return frame
    ascending = [str(sort_spec[name]).lower() != "descending" for name in by]
    return frame.sort_values(by=by, ascending=ascending, kind="stable").reset_index(
        drop=True
    )


__all__ = [
    "TICK_SIZE",
    "REL_TOL",
    "relative_to_root",
    "df_equal",
    "sort_for_output",
]
