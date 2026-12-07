#src/darwin_fetcher/derive.py
"""Derive stage python tier (derived clean types).

Unit of work = one (derived_clean_type, trade_date). The stage reads the
*dependencies* declared by the derive contract (``config/derive.d/`` mounted
under ``selector.select_type``): each dep is another clean type's select
output ``data/select/{date}/{ct}/{ct}.parquet`` at lag 0 (same date) or lag 1
(previous trading day), aligns every dep to the base table by symbol, evaluates
the contract's ``fields.formula`` expressions in topological order, verifies
each ``expect_zero`` constraint, applies the first-row policy, and writes
``data/select/{date}/{ct}/{ct}.parquet`` with a derive manifest beside it.

The derive engine mirrors old-fetch's ``selectors/stages/derive.py`` +
``formula.py`` (same formula grammar and evaluation model). Two differences
are deliberate and match the new contract shape:

* ``expect_zero`` lives per-field (``fields.<f>.expect_zero``) rather than on
  a top-level ``derived.expect_zero`` map -- the stk_close contract declares
  ``close_adj.expect_zero = "close_adj - stk_ohlcv.close_adj"`` directly.
* The engine is a standalone module; ``selector.py`` only routes by stage.

Formula grammar (from stk_close):
    stk_ohlcv(t-1).close                            # lag-1 dep field
    close_prev * stk_adj.adj_factor / stk_adj(t-1).adj_factor   # mixed
    close - close_adj                               # already-computed self field
    (high - low) / close_adj * 100                  # constants
    close_prev.isna()                               # method call -> pd.isna

Evaluation is a restricted ``eval`` with a whitelist namespace
(``pd``/``np``/``abs``/``_self``/``_deps``); the compiled expression is built
by three-pass token substitution with placeholders (lag1 -> ``_deps["ct@lag1"]``,
lag0 -> ``_deps["ct@lag0"]``, ``field.isna()`` -> ``pd.isna(_self["field"])``,
bare self field -> ``_self["field"]``).

Exit codes follow the select protocol: 0 ok / 2 config error (bad contract)
/ 1 formula evaluation failure / 5 skip (no usable base table for this date).
The last stdout line is the same ``SELECT_RESULT`` machine record the stage-1
engine emits, so the wrapper and batch tiers are stage-agnostic.
"""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from . import config
from .constants import (
    EXIT_CONFIG,
    EXIT_ERROR,
    EXIT_OK,
)
from .errors import ConfigError, FetchError, SkipError
from .logconfig import ensure_business_logging, get_logger
from .writer import atomic_write_json, hash_data_file

LOG = get_logger(__name__)

#: Machine-readable last-stdout line (same contract as stage 1).
SELECT_RESULT_MARKER = "SELECT_RESULT"

#: Manifest schema of this stage.
DERIVE_MANIFEST_SCHEMA_VERSION = 1


class DeriveConfigError(ConfigError):
    """Invalid derive contract (bad depends_on / output declaration)."""


class FormulaError(FetchError):
    """Formula compile/evaluate failure.

    A business failure (exit 1), not a config error: the contract compiled
    fine but evaluation blew up at runtime (e.g. a dependency column is all
    NaN because the dep's select output is absent that day). Mirrors old-fetch
    where ``FormulaError`` maps to the generic failure slot, so a later batch
    pass can simply retry the unit.
    """


class DeriveSkipError(SkipError):
    """No usable lag:0 base table for this date (data absence, exit 5).

    Mirrors old-fetch's SelectorDataNotFoundError for the derive stage: the
    day simply has no data to derive from, which is a skip, not a contract
    defect -- the next trading day with coverage runs normally.
    """


# ============================================================== result


@dataclass
class DeriveResult:
    """Outcome of one derive unit."""

    df: pd.DataFrame = field(default_factory=pd.DataFrame)
    deps_info: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)
    consistency: Dict[str, Any] = field(default_factory=dict)
    #: Field -> formula as declared by the contract (for the manifest).
    formula_map: Dict[str, str] = field(default_factory=dict)
    #: Field -> {"expr", "tolerance"} as declared by the contract (manifest).
    expect_zero_map: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    first_row_policy: str = ""
    on_prev_missing: str = ""


# ============================================================== formula
#
# The compiler mirrors old-fetch's formula.py: three-pass token substitution
# with placeholders, then a restricted eval against a whitelist namespace.

# {ct}(t-1).{field} -> lag1 dep
_RE_LAG1 = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\(t-1\)\.([A-Za-z_][A-Za-z0-9_]*)\b")
# {ct}.{field} -> lag0 dep
_RE_LAG0 = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)\b")
# bare identifier
_RE_IDENT = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\b")
# method call {ident}(
_METHOD_CALL_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(")

# Python keywords / eval whitelist names (never treated as fields)
_PY_KEYWORDS = {
    "True", "False", "None", "and", "or", "not", "in", "is",
    "if", "else", "for", "while", "lambda", "def", "return",
    "pd", "np", "abs",
}

_EVAL_GLOBALS: Dict[str, Any] = {
    "__builtins__": {},
    "pd": pd,
    "np": np,
    "abs": abs,
}


def _sub_placeholders(
    formula: str,
    self_fields: set,
    dep_types: set,
) -> Tuple[str, Dict[str, str]]:
    """Replace formula tokens with placeholders; return (new, {ph: expr})."""
    placeholders: Dict[str, str] = {}
    counter = [0]

    def _new_ph(expr: str) -> str:
        ph = f"__P{counter[0]}__"
        counter[0] += 1
        placeholders[ph] = expr
        return ph

    # 1. {ct}(t-1).{field} -> _deps["ct@lag1"]["field"]
    def _repl_lag1(m: re.Match) -> str:
        ct, fld = m.group(1), m.group(2)
        if ct not in dep_types:
            return m.group(0)
        return _new_ph(f'_deps["{ct}@lag1"]["{fld}"]')

    formula = _RE_LAG1.sub(_repl_lag1, formula)

    # 2. {ct}.{field} -> _deps["ct@lag0"]["field"] (skip method calls)
    def _repl_lag0(m: re.Match) -> str:
        ct, fld = m.group(1), m.group(2)
        end = m.end()
        if end < len(formula) and formula[end] == "(":
            return m.group(0)
        if ct not in dep_types:
            return m.group(0)
        return _new_ph(f'_deps["{ct}@lag0"]["{fld}"]')

    formula = _RE_LAG0.sub(_repl_lag0, formula)

    # 3. {field}.isna() -> pd.isna(_self["field"])
    def _repl_isna(m: re.Match) -> str:
        fld = m.group(1)
        if fld not in self_fields:
            return m.group(0)
        return _new_ph(f'pd.isna(_self["{fld}"])')

    formula = re.sub(
        r"\b([A-Za-z_][A-Za-z0-9_]*)\.isna\(\)",
        _repl_isna,
        formula,
    )

    # 4. bare self field -> _self["field"]
    def _repl_ident(m: re.Match) -> str:
        ident = m.group(1)
        if ident.startswith("__P") and ident.endswith("__"):
            return ident
        if ident in _PY_KEYWORDS:
            return ident
        if ident in self_fields:
            return _new_ph(f'_self["{ident}"]')
        return ident

    formula = _RE_IDENT.sub(_repl_ident, formula)
    return formula, placeholders


def _expand_placeholders(formula: str, placeholders: Dict[str, str]) -> str:
    """Longest placeholders first so __P1__ is not clipped by __P10__."""
    for ph in sorted(placeholders, key=len, reverse=True):
        formula = formula.replace(ph, placeholders[ph])
    return formula


def compile_formula(
    field_name: str,
    formula: str,
    self_fields: set,
    dep_types: set,
) -> str:
    """Compile a formula string into an evaluable expression."""
    try:
        new_formula, placeholders = _sub_placeholders(
            formula, self_fields, dep_types
        )
        return _expand_placeholders(new_formula, placeholders)
    except Exception as e:  # noqa: BLE001 - any failure is a contract error
        raise FormulaError(
            f"field {field_name}: formula compile failed: {formula!r}: {e}"
        ) from e


def evaluate_formula(
    field_name: str,
    formula: str,
    self_fields: set,
    dep_types: set,
    self_df: pd.DataFrame,
    deps: Dict[str, pd.DataFrame],
) -> pd.Series:
    """Evaluate one formula into a Series aligned to self_df.index."""
    expr = compile_formula(field_name, formula, self_fields, dep_types)
    _self = {c: self_df[c] for c in self_df.columns if c in self_fields}
    local_ns: Dict[str, Any] = {
        "_self": _self,
        "_deps": deps,
    }
    try:
        result = eval(expr, _EVAL_GLOBALS, local_ns)  # noqa: S307
    except Exception as e:  # noqa: BLE001 - any failure is a contract error
        raise FormulaError(
            f"field {field_name}: formula eval failed: {formula!r} -> {expr!r}: {e}"
        ) from e

    if isinstance(result, pd.Series):
        out = result
    elif isinstance(result, (bool, int, float, np.number)):
        out = pd.Series([result] * len(self_df), index=self_df.index)
    else:
        raise FormulaError(
            f"field {field_name}: formula result is not a Series or scalar: "
            f"{type(result)}"
        )
    if not out.index.equals(self_df.index):
        out = out.reindex(self_df.index)
    return out


# ============================================================== topo sort


def _formula_dep_fields(formula: str, all_fields: set) -> set:
    """Self fields a formula references (deps between derived fields)."""
    cleaned = _RE_LAG1.sub(" ", formula)
    cleaned = _RE_LAG0.sub(" ", cleaned)
    cleaned = _METHOD_CALL_RE.sub(" ", cleaned)
    idents = set(_RE_IDENT.findall(cleaned))
    return {i for i in idents if i in all_fields and i not in _PY_KEYWORDS}


def topo_sort_fields(formula_map: Dict[str, str]) -> List[str]:
    """Topologically order derived fields by their formula references."""
    all_fields = set(formula_map.keys())
    deps: Dict[str, set] = {
        f: _formula_dep_fields(formula, all_fields) - {f}
        for f, formula in formula_map.items()
    }
    in_degree = {f: len(deps[f]) for f in formula_map}
    reverse: Dict[str, List[str]] = {f: [] for f in formula_map}
    for f, ds in deps.items():
        for g in ds:
            reverse[g].append(f)

    queue = deque(f for f in formula_map if in_degree[f] == 0)
    order: List[str] = []
    while queue:
        f = queue.popleft()
        order.append(f)
        for g in reverse[f]:
            in_degree[g] -= 1
            if in_degree[g] == 0:
                queue.append(g)

    if len(order) != len(formula_map):
        cycle = sorted(f for f in formula_map if f not in order)
        raise FormulaError(f"derived fields have a cyclic dependency: {cycle}")
    return order


# ============================================================== deps


def _select_parquet_path(select_base: Path, trade_date: str, ct: str) -> Path:
    """data/select/{date}/{ct}/{ct}.parquet (stage-1 output layout)."""
    return select_base / trade_date / ct / f"{ct}.parquet"


def _read_parquet(path: Path) -> Optional[pd.DataFrame]:
    if not path.exists():
        return None
    try:
        return pd.read_parquet(path)
    except Exception as e:  # noqa: BLE001 - caller decides severity
        LOG.warning("read parquet failed: %s: %s", path, e)
        return None


def _resolve_prev_trade_date(
    trade_date: str,
    select_base: Path,
    warnings: List[str],
) -> Optional[str]:
    """Resolve t-1: trd_calendar select output, else newest select dir < date.

    Mirrors old-fetch: trd_calendar/{date}/trd_calendar.parquet is read from
    the SAME date (the select output carries the calendar for that day); fall
    back to scanning data/select/ for the newest date dir below trade_date.
    """
    cal_path = _select_parquet_path(select_base, trade_date, "trd_calendar")
    cal = _read_parquet(cal_path)
    if cal is not None and "cal_date" in cal.columns:
        cal_dates = cal["cal_date"].astype(str)
        is_open = cal.get("is_open")
        if is_open is not None:
            mask = (cal_dates < trade_date) & (is_open.astype(str) == "1")
        else:
            mask = cal_dates < trade_date
        candidates = cal_dates[mask]
        if not candidates.empty:
            prev = str(candidates.max())
            LOG.debug("t-1 (calendar): %s -> %s", trade_date, prev)
            return prev

    if select_base.exists():
        dates = [
            p.name
            for p in select_base.iterdir()
            if p.is_dir()
            and p.name.isdigit()
            and len(p.name) == 8
            and p.name < trade_date
        ]
        if dates:
            prev = max(dates)
            warnings.append(
                f"t-1 inferred from data/select dirs (trd_calendar missing): "
                f"{trade_date} -> {prev}"
            )
            LOG.debug("t-1 (dirs): %s -> %s", trade_date, prev)
            return prev

    warnings.append(
        f"t-1 unresolved (neither trd_calendar nor data/select dirs): {trade_date}"
    )
    return None


def _normalize_dep(dep: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(dep, dict):
        raise DeriveConfigError(f"depends_on entry must be a dict: {dep!r}")
    ct = dep.get("clean_type")
    if not ct or not isinstance(ct, str):
        raise DeriveConfigError(f"depends_on entry missing clean_type: {dep!r}")
    lag = int(dep.get("lag", 0) or 0)
    if lag not in (0, 1):
        raise DeriveConfigError(f"depends_on lag only supports 0/1: {dep!r}")
    return {"clean_type": ct, "lag": lag, "source": bool(dep.get("source", False))}


def _load_deps(
    deps: List[Dict[str, Any]],
    trade_date: str,
    prev_date: Optional[str],
    select_base: Path,
    warnings: List[str],
) -> Tuple[Dict[str, pd.DataFrame], Dict[str, Dict[str, Any]]]:
    deps_df: Dict[str, pd.DataFrame] = {}
    deps_info: Dict[str, Dict[str, Any]] = {}
    for d in deps:
        ct = d["clean_type"]
        lag = d["lag"]
        key = f"{ct}@lag{lag}"
        if lag == 0:
            date = trade_date
        else:
            if prev_date is None:
                warnings.append(f"{key}: t-1 unresolved, skipping load")
                deps_df[key] = pd.DataFrame()
                deps_info[key] = {"path": None, "rows": 0, "trade_date": None}
                continue
            date = prev_date
        path = _select_parquet_path(select_base, date, ct)
        df = _read_parquet(path)
        if df is None:
            warnings.append(f"{key}: file missing or unreadable: {path.as_posix()}")
            deps_df[key] = pd.DataFrame()
            deps_info[key] = {"path": path.as_posix(), "rows": 0, "trade_date": date}
            continue
        deps_df[key] = df
        deps_info[key] = {
            "path": path.as_posix(),
            "rows": int(len(df)),
            "trade_date": date,
        }
    return deps_df, deps_info


def _align_deps(
    deps_df: Dict[str, pd.DataFrame],
    base: pd.DataFrame,
    warnings: List[str],
) -> Dict[str, pd.DataFrame]:
    """Align every dep by symbol onto base.index (index == base.index)."""
    aligned: Dict[str, pd.DataFrame] = {}
    for key, dep_df in deps_df.items():
        if dep_df is None or dep_df.empty:
            aligned[key] = pd.DataFrame(index=base.index)
            continue
        if "symbol" not in dep_df.columns:
            warnings.append(f"{key}: missing symbol column, alignment empty")
            aligned[key] = pd.DataFrame(index=base.index)
            continue
        idx = dep_df.drop_duplicates(subset=["symbol"], keep="first").set_index("symbol")
        out = pd.DataFrame(index=base.index)
        for col in dep_df.columns:
            if col in ("symbol", "trade_date"):
                continue
            out[col] = base["symbol"].map(idx[col])
        aligned[key] = out
    return aligned


def _pick_base(
    deps: List[Dict[str, Any]],
    deps_df: Dict[str, pd.DataFrame],
) -> Tuple[Optional[pd.DataFrame], Optional[str]]:
    """Base = the source:true lag:0 dep's output; else first non-empty lag:0."""
    source_deps = [d for d in deps if d["source"] and d["lag"] == 0]
    candidates = source_deps + [
        d for d in deps if d["lag"] == 0 and d not in source_deps
    ]
    for d in candidates:
        key = f"{d['clean_type']}@lag0"
        df = deps_df.get(key)
        if df is not None and not df.empty:
            return df, key
    return None, None


def _augment_deps_for_formula(
    deps: List[Dict[str, Any]],
    formula_map: Dict[str, str],
    self_fields: set,
    warnings: List[str],
) -> List[Dict[str, Any]]:
    """Contract backstop: formula references a lag:0 dep not declared."""
    declared = {(d["clean_type"], d["lag"]) for d in deps}
    all_formula = " ".join(formula_map.values())
    ct_refs = set(
        re.findall(
            r"(?<!\(t-1\))\b([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)",
            all_formula,
        )
    )
    extra: List[Dict[str, Any]] = []
    for ct, _fld in ct_refs:
        if ct in self_fields:
            continue
        if any(d["clean_type"] == ct for d in deps):
            continue
        if (ct, 0) in declared:
            continue
        extra.append({"clean_type": ct, "lag": 0, "source": False})
        warnings.append(
            f"contract backstop: formula references {ct} but depends_on does "
            f"not declare it; auto-added lag:0 dependency"
        )
    return list(deps) + extra


# ============================================================== main flow


def derive(
    contract: Dict[str, Any],
    trade_date: str,
    select_base: Path,
) -> DeriveResult:
    """Stage-2 main flow. Returns a DeriveResult; raises on contract errors."""
    depends_on = contract.get("depends_on") or []
    if not depends_on:
        raise DeriveConfigError(
            f"{contract.get('clean_type', '?')}: not a derived ct (no depends_on)"
        )

    warnings: List[str] = []
    # Fields whose formula comes from the contract (fields.<f>.formula).
    fields_cfg = contract.get("fields") or {}
    formula_map: Dict[str, str] = {}
    expect_zero_map: Dict[str, Dict[str, Any]] = {}
    for fname, spec in fields_cfg.items():
        if not isinstance(spec, dict):
            continue
        if isinstance(spec.get("formula"), str):
            formula_map[fname] = spec["formula"]
        if isinstance(spec.get("expect_zero"), str):
            expect_zero_map[fname] = {
                "expr": spec["expect_zero"],
                "tolerance": float(spec.get("tolerance", 0.0001) or 0.0001),
            }

    # 1. normalize depends_on; contract backstop for undeclared lag:0 refs.
    deps = [_normalize_dep(d) for d in depends_on]
    deps = _augment_deps_for_formula(deps, formula_map, set(formula_map), warnings)

    # 2. resolve t-1 (only when a lag:1 dep exists).
    prev_date: Optional[str] = None
    if any(d["lag"] == 1 for d in deps):
        prev_date = _resolve_prev_trade_date(trade_date, select_base, warnings)

    # 3. load deps + pick base.
    deps_df, deps_info = _load_deps(deps, trade_date, prev_date, select_base, warnings)

    # A t-1 input that should exist but has no rows is a *gap*, not a formula
    # bug: some earlier day was never selected (its fetch/clean/slice never
    # finished). Skip the unit so the batch keeps going, and say which table is
    # missing -- when the gap is later filled the fingerprint changes and this
    # date is recomputed by itself.
    if prev_date is not None:
        gaps = [
            key
            for key, info in deps_info.items()
            if key.endswith("@lag1") and not info.get("rows")
        ]
        if gaps:
            raise DeriveSkipError(
                f"{contract.get('clean_type', '?')} @ {trade_date}: GAP -- t-1 "
                f"({prev_date}) has no rows for {', '.join(gaps)}"
            )

    base, base_key = _pick_base(deps, deps_df)
    if base is None or base.empty:
        raise DeriveSkipError(
            f"{contract.get('clean_type', '?')} @ {trade_date}: no usable lag:0 "
            f"base table"
        )
    if "symbol" not in base.columns:
        raise DeriveConfigError(
            f"{contract.get('clean_type', '?')}: base table missing symbol "
            f"column ({base_key})"
        )
    base = base.reset_index(drop=True)

    # 4. align deps onto base.index.
    aligned_deps = _align_deps(deps_df, base, warnings)

    # 5. topo-order the formulas, evaluate field by field.
    order = topo_sort_fields(formula_map)
    dep_types = {d["clean_type"] for d in deps}
    self_fields: set = set(base.columns)
    df = base.copy()
    for fname in order:
        series = evaluate_formula(
            field_name=fname,
            formula=formula_map[fname],
            self_fields=self_fields,
            dep_types=dep_types,
            self_df=df,
            deps=aligned_deps,
        )
        df[fname] = series
        self_fields.add(fname)

    # 6. expect_zero consistency (after all fields computed, before first-row
    #    policy, so the whole derived frame is visible).
    consistency: Dict[str, Any] = {}
    for fname, spec in expect_zero_map.items():
        if fname not in df.columns:
            warnings.append(f"expect_zero skipped: {fname} not in df")
            consistency[fname] = {"error": "field not in df"}
            continue
        expr = spec["expr"]
        tol = float(spec["tolerance"])
        try:
            diff_series = evaluate_formula(
                field_name=f"{fname}.expect_zero",
                formula=expr,
                self_fields=set(df.columns),
                dep_types=dep_types,
                self_df=df,
                deps=aligned_deps,
            )
        except Exception as e:  # noqa: BLE001 - recorded, not fatal
            warnings.append(f"expect_zero eval failed: {fname}: {e}")
            consistency[fname] = {"error": str(e)}
            continue

        valid = diff_series.dropna()
        n_total = int(len(diff_series))
        n_valid = int(len(valid))
        n_zero = int((valid.abs() <= tol).sum())
        n_nonzero = n_valid - n_zero
        abs_max = float(valid.abs().max()) if n_valid else None
        consistency[fname] = {
            "expr": expr,
            "tolerance": tol,
            "rows": n_total,
            "non_null": n_valid,
            "zero": n_zero,
            "nonzero": n_nonzero,
            "zero_pct": round(n_zero / n_valid * 100, 2) if n_valid else 0.0,
            "abs_max": abs_max,
        }
        if n_nonzero > 0:
            warnings.append(
                f"expect_zero inconsistent: {fname}: {n_nonzero}/{n_valid} rows "
                f"abs>{tol} (abs_max={abs_max})"
            )

    # 7. first-row policy.
    first_row_policy = str(contract.get("first_row_policy") or "keep_with_flag")
    if first_row_policy == "drop":
        if "close_prev" in df.columns:
            before = len(df)
            df = df[df["close_prev"].notna()].reset_index(drop=True)
            dropped = before - len(df)
            if dropped > 0:
                warnings.append(
                    f"first_row_policy=drop: dropped {dropped} rows (close_prev "
                    f"missing)"
                )

    # 8. keep only contract.output.
    output = [str(name) for name in (contract.get("output") or [])]
    missing = [c for c in output if c not in df.columns]
    if missing:
        raise DeriveConfigError(
            f"{contract.get('clean_type', '?')}: output columns missing "
            f"{missing} (formula did not produce them)"
        )
    df = df[list(output)].reset_index(drop=True)

    LOG.info(
        "derive %s @ %s: rows=%d deps=%s consistency=%s warnings=%d",
        contract.get("clean_type", "?"),
        trade_date,
        len(df),
        list(deps_info.keys()),
        list(consistency.keys()),
        len(warnings),
    )
    return DeriveResult(
        df=df,
        deps_info=deps_info,
        warnings=warnings,
        consistency=consistency,
        formula_map=formula_map,
        expect_zero_map=expect_zero_map,
        first_row_policy=first_row_policy,
        on_prev_missing=str(contract.get("on_prev_missing") or "skip"),
    )


def _relative_to_root(path: Path, root: Path) -> str:
    """Render a path relative to the project root when inside it."""
    try:
        return path.resolve().relative_to(root).as_posix()
    except (OSError, ValueError):
        return path.as_posix()


def build_derive_manifest(
    *,
    trade_date: str,
    clean_type: str,
    df: pd.DataFrame,
    deps_info: Dict[str, Dict[str, Any]],
    formula_map: Dict[str, str],
    expect_zero_map: Dict[str, Dict[str, Any]],
    first_row_policy: str,
    on_prev_missing: str,
    consistency: Dict[str, Any],
    warnings: List[str],
) -> Dict[str, Any]:
    """Derive-stage manifest (deps + formulas + consistency)."""
    return {
        "schema_version": DERIVE_MANIFEST_SCHEMA_VERSION,
        "stage": 2,
        "trade_date": trade_date,
        "clean_type": clean_type,
        "status": "present",
        "rows": int(len(df)),
        "deps": deps_info,
        "fields_formula": formula_map,
        "expect_zero": expect_zero_map,
        "first_row_policy": first_row_policy,
        "on_prev_missing": on_prev_missing,
        "consistency": consistency,
        "warnings": warnings,
        "inputs": [],
    }


__all__ = [
    "DeriveResult",
    "FormulaError",
    "DeriveConfigError",
    "DeriveSkipError",
    "compile_formula",
    "evaluate_formula",
    "topo_sort_fields",
    "derive",
    "build_derive_manifest",
    "SELECT_RESULT_MARKER",
]
