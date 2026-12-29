#!/usr/bin/env python3
"""Generate the raw_type -> clean_type coverage matrix from live config.

Sources of truth:
  * cron/fetch.cron.example expanded via --print-tasks -> actually scheduled
    (source, fetch_type) pairs, i.e. the data that is downloaded in production.
  * darwin_fetcher.config -> enabled/type config, cleaner output mapping and
    clean_type contract columns (DSL imports and merges resolved by the config
    loader, never re-implemented here).
  * raw_clean_matrix_evidence.json -> measured raw parquet column lists with
    citations; rows without evidence are reported as "pending measurement"
    rather than guessed.

Outputs:
  * docs/raw-clean-matrix.cn.md (human-readable matrix + verification policy)
  * data/reports/raw_clean_matrix.json (machine-readable for load DDL)
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from darwin_fetcher import config  # noqa: E402


def expand_cron(cron_path: Path, root: Path) -> Set[Tuple[str, str]]:
    """Expand every fetch_batch.sh line to the scheduled (source, type) set."""
    pairs: Set[Tuple[str, str]] = set()
    env = dict(os.environ, DFX_DATEX=date.today().isoformat())
    for raw in cron_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "fetch_batch.sh" not in line:
            continue
        fields = line.split(None, 5)
        if len(fields) < 6:
            continue
        cmd = (
            fields[5]
            .replace(r"\%", "%")
            .split(" >> ")[0]
            .replace("cd /opt/darwin && ", "")
            + " --print-tasks"
        )
        res = subprocess.run(
            ["bash", "-c", cmd],
            cwd=str(root),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            print(f"WARN cron expand failed: {cmd[:120]}: {res.stderr.strip()}", file=sys.stderr)
            continue
        for row in res.stdout.splitlines():
            col = row.split("|")
            if len(col) >= 3:
                pairs.add((col[0], col[2]))
    return pairs


def column_index(clean_types: List[str]) -> Dict[str, List[str]]:
    """Map clean output column -> list of clean_types declaring it."""
    index: Dict[str, List[str]] = defaultdict(list)
    for ct in clean_types:
        for col in config.clean_type_config(ct).get("output") or []:
            if ct not in index[col]:
                index[col].append(ct)
    return dict(index)


def check_columns(
    src: str,
    ft: str,
    raw_columns: List[str],
    clean_types: List[str],
    exemptions: Dict[str, str],
    column_stats: Dict[str, Any] | None = None,
    deferred: Dict[str, str] | None = None,
) -> Dict[str, Any]:
    """Resolve each measured raw column to its clean_type landing(s)."""
    mapping = (config.clean_field_rules(src, ft).get("mapping") or {})
    index = column_index(clean_types)
    column_stats = column_stats or {}
    deferred = deferred or {}
    landed: List[Dict[str, Any]] = []
    dropped: List[Dict[str, Any]] = []
    for col in raw_columns:
        targets = [mapping[col]] if col in mapping else [col]
        hits = sorted({ct for target in targets for ct in index.get(target, [])})
        key = f"{src}/{ft}:{col}"
        stats = column_stats.get(col) or {}
        if hits:
            landed.append({"raw": col, "targets": targets, "clean_types": hits, "stats": stats})
        else:
            dropped.append(
                {
                    "raw": col,
                    "targets": targets,
                    "exempt": exemptions.get(key, ""),
                    "deferred": deferred.get(key, ""),
                    "stats": stats,
                }
            )
    return {"landed": landed, "dropped": dropped}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=Path, default=ROOT)
    ap.add_argument("--cron", type=Path, default=ROOT / "cron" / "fetch.cron.example")
    ap.add_argument("--evidence", type=Path, default=Path(__file__).with_name("raw_clean_matrix_evidence.json"))
    ap.add_argument("--doc-out", type=Path, default=ROOT / "docs" / "raw-clean-matrix.cn.md")
    ap.add_argument("--json-out", type=Path, default=ROOT / "data" / "reports" / "raw_clean_matrix.json")
    ap.add_argument("--check", action="store_true", help="print summary only, write nothing")
    args = ap.parse_args()

    config.load_config()
    evidence = json.loads(args.evidence.read_text(encoding="utf-8"))
    exemptions = evidence.get("known_exemptions") or {}
    deferred_map = evidence.get("known_deferred") or {}
    scheduled = sorted(expand_cron(args.cron, args.root))

    rows: List[Dict[str, Any]] = []
    clean_to_raw: Dict[str, List[str]] = defaultdict(list)
    for src, ft in scheduled:
        tc = config.type_config(src, ft)
        outs = config.clean_map_for(src, ft)
        cols = sorted({c for ct in outs for c in (config.clean_type_config(ct).get("output") or [])})
        for ct in outs:
            clean_to_raw[ct].append(f"{src}/{ft}")
        key = f"{src}/{ft}"
        ev = evidence.get(key)
        check = None
        if ev and outs:
            check = check_columns(
                src, ft, ev["columns"], outs, exemptions, ev.get("column_stats"), deferred_map
            )
        rows.append(
            {
                "source": src,
                "fetch_type": ft,
                "enabled": bool(tc.get("enabled", True)),
                "clean_types": outs,
                "clean_columns": cols,
                "raw_columns": ev["columns"] if ev else [],
                "evidence": ev["evidence"] if ev else "",
                "sample_date": ev.get("sample_date", "") if ev else "",
                "column_check": check,
            }
        )

    measured = [r for r in rows if r["column_check"] is not None]
    pending = [r for r in rows if r["column_check"] is None]
    unmapped_type = [r for r in rows if not r["clean_types"]]
    deferred_all = [
        (r, d)
        for r in measured
        for d in r["column_check"]["dropped"]
        if d["deferred"]
    ]
    dropped_all = [
        (r, d)
        for r in measured
        for d in r["column_check"]["dropped"]
        if not d["exempt"] and not d["deferred"]
    ]
    exempt_all = [
        (r, d)
        for r in measured
        for d in r["column_check"]["dropped"]
        if d["exempt"]
    ]

    summary = {
        "generated_at": date.today().isoformat(),
        "scheduled_types": len(rows),
        "types_with_clean_mapping": sum(1 for r in rows if r["clean_types"]),
        "types_with_contract_columns": sum(1 for r in rows if r["clean_columns"]),
        "measured_column_types": len(measured),
        "pending_column_types": len(pending),
        "measured_raw_columns": sum(len(r["raw_columns"]) for r in measured),
        "landed_raw_columns": sum(len(r["column_check"]["landed"]) for r in measured),
        "dropped_raw_columns": len(dropped_all),
        "deferred_raw_columns": len(deferred_all),
        "exempt_raw_columns": len(exempt_all),
        "dropped_with_real_values": sum(1 for _, d in dropped_all if has_real_value(d["stats"])),
        "dropped_constant_or_empty": sum(
            1 for _, d in dropped_all if d["stats"] and not has_real_value(d["stats"])
        ),
        "exempt_constant_columns": sum(1 for _, d in exempt_all if is_constant(d["stats"])),
        "clean_types_referenced": sorted(clean_to_raw),
        "rows": rows,
    }

    if args.check:
        print(
            f"scheduled={summary['scheduled_types']} mapped={summary['types_with_clean_mapping']} "
            f"contract_cols={summary['types_with_contract_columns']} "
            f"measured={summary['measured_column_types']} "
            f"columns={summary['measured_raw_columns']} landed={summary['landed_raw_columns']} "
            f"dropped={summary['dropped_raw_columns']} deferred={summary['deferred_raw_columns']} "
            f"exempt={summary['exempt_raw_columns']}"
        )
        for r, d in dropped_all:
            print(f"  DROP {r['source']}/{r['fetch_type']}:{d['raw']} -> {d['targets']}")
        return 0

    args.doc_out.parent.mkdir(parents=True, exist_ok=True)
    args.json_out.parent.mkdir(parents=True, exist_ok=True)
    args.json_out.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    args.doc_out.write_text(
        render_markdown(
            summary, clean_to_raw, dropped_all, deferred_all, exempt_all, pending,
            evidence.get("verification_samples"),
        ),
        encoding="utf-8",
    )
    print(f"wrote {args.doc_out} and {args.json_out}")
    return 0


def render_markdown(
    s: Dict[str, Any],
    clean_to_raw: Dict[str, List[str]],
    dropped_all: List[Tuple[Dict[str, Any], Dict[str, Any]]],
    deferred_all: List[Tuple[Dict[str, Any], Dict[str, Any]]],
    exempt_all: List[Tuple[Dict[str, Any], Dict[str, Any]]],
    pending: List[Dict[str, Any]],
    verification_samples: Dict[str, Any] | None = None,
) -> str:
    out: List[str] = []
    a = out.append
    a("# raw_type → clean_type 覆盖矩阵（配置驱动）")
    a("")
    a(f"> 生成日期：{s['generated_at']} · 生成器：`scripts/utils/raw_clean_matrix.py` · 机读结果：`data/reports/raw_clean_matrix.json`")
    a("")
    a("## 0. 结论摘要")
    a("")
    a("原则：**每行每列已下载的数据都需要落到一个 `clean_type` 里，不能轻易遗漏**。")
    a("")
    a("| 层级 | 口径 | 结果 |")
    a("| --- | --- | --- |")
    a(f"| L1 类型级 | `cron/fetch.cron.example` 实际调度的 `(source, raw_type)` | **{s['types_with_clean_mapping']}/{s['scheduled_types']}** 有 clean 映射；{s['types_with_contract_columns']}/{s['scheduled_types']} 有有效契约列 |")
    a(f"| L2 字段级 | 已有实测 raw 列清单的类型（证据见附录） | **{s['landed_raw_columns']}/{s['measured_raw_columns']}** 列落地；{s['dropped_raw_columns']} 列未落（待处置）；{s['deferred_raw_columns']} 列暂缓裁决；{s['exempt_raw_columns']} 列豁免 |")
    a(f"| L3 未落列实测值 | 真实采样得到列非空率与取值分布 | 未落 {s['dropped_raw_columns']} 列中 **{s['dropped_with_real_values']}** 列有真实非零变化值（需裁决落地）；{s['exempt_constant_columns']} 列因恒为常量已登记豁免 |")
    a(f"| L2 待实测 | 尚未取得 raw parquet 列清单的类型 | {len(pending)}/{s['scheduled_types']}（见 §4 抽样方案） |")
    a("")
    if not unmapped_type_check(s):
        a("类型级无遗漏：所有生产调度类型均映射到至少一个有效 `clean_type`。")
    a("")
    a("## 1. L1 类型级覆盖矩阵（生产实际调度）")
    a("")
    a("`raw_type` 为实际下载类型；`clean_type` 由 `config.clean_map_for()` 解析（含 DSL `import`/`merge` 继承）；")
    a("`契约列数` 为所有目标契约 `output` 的并集列数；`字段核对` 标注是否已有实测 raw 列证据。")
    a("")
    a("| source | raw_type | clean_type(s) | 契约列数 | 字段核对 |")
    a("| --- | --- | --- | ---: | --- |")
    last_src = None
    for r in s["rows"]:
        src = r["source"] if r["source"] != last_src else ""
        last_src = r["source"]
        ct = ", ".join(r["clean_types"]) or "**无映射**"
        cc = (
            f"{len(r['column_check']['landed'])}/{len(r['raw_columns'])} 落"
            if r["column_check"]
            else "待实测"
        )
        a(f"| {src} | `{r['fetch_type']}` | {ct} | {len(r['clean_columns'])} | {cc} |")
    a("")
    a("## 2. L2 字段级落点（已实测类型）")
    a("")
    a("判定规则：raw 列经 `cleaner.<source>.field.mapping` 映射后，若目标列出现在任一目标 `clean_type` 的")
    a("`output` 中视为落地；否则列入 §3 缺口清单。派生列（`formula`）与上下文注入列（`symbol`/`trade_date`）")
    a("按契约直接判据处理。")
    a("")
    for r in s["rows"]:
        chk = r["column_check"]
        if chk is None:
            continue
        a(f"### {r['source']}/{r['fetch_type']} → {', '.join(r['clean_types'])}")
        a("")
        a(f"- 证据：{r['evidence']}" + (f"；采样日 `{r['sample_date']}`" if r.get("sample_date") else ""))
        a(f"- 落地 {len(chk['landed'])}/{len(r['raw_columns'])} 列；未落 {len(chk['dropped'])} 列")
        a("")
        a("| raw 列 | 映射目标 | 落点 clean_type |")
        a("| --- | --- | --- |")
        for item in chk["landed"]:
            a(f"| `{item['raw']}` | {', '.join('`'+t+'`' for t in item['targets'])} | {', '.join('`'+c+'`' for c in item['clean_types'])} |")
        for item in chk["dropped"]:
            tag = "豁免" if item["exempt"] else ("暂缓裁决" if item["deferred"] else "**未落**")
            a(f"| `{item['raw']}` | {', '.join('`'+t+'`' for t in item['targets'])} | {tag} |")
        a("")
    a("## 3. 字段缺口清单与处置")
    a("")
    if dropped_all:
        a("| source/raw_type | raw 列 | 映射目标 | 当前 clean_type(s) | 实测非空 / 样本 | 建议处置 |")
        a("| --- | --- | --- | --- | --- | --- |")
        for r, d in dropped_all:
            hint = suggest_fix(d["raw"], d["targets"], r["clean_types"], d["stats"])
            a(f"| `{r['source']}/{r['fetch_type']}` | `{d['raw']}` | {', '.join('`'+t+'`' for t in d['targets'])} | {', '.join('`'+c+'`' for c in r['clean_types'])} | {format_stats(d['stats'])} | {hint} |")
    else:
        a("无待处置字段。")
    a("")
    if deferred_all:
        a("### 暂缓裁决（deferred）")
        a("")
        a("已有真实值但暂不落盘，待元数据契约定稿或自算基准核实后再裁决：")
        a("")
        for r, d in deferred_all:
            a(f"- `{r['source']}/{r['fetch_type']}:{d['raw']}`：{d['deferred']}")
        a("")
    if exempt_all:
        a("### 已确认豁免")
        a("")
        for r, d in exempt_all:
            a(f"- `{r['source']}/{r['fetch_type']}:{d['raw']}`：{d['exempt']}")
        a("")
    a("处置原则（**先有真实采样证据，再裁决落地**）：")
    a("1. 源端全空或恒为单一常量的字段 → 登记豁免并注明真实采样证据，不补空列（如 `adjustflag` 恒 3、`af` 全 None）；")
    a("2. 源端有真实非零变化值且下游有明确语义的字段 → 补进对应 `clean.d/*.json` 的 `output` 并补字段类型/契约测试；")
    a("3. 有值但暂不采纳的字段（如 `ts_millis`、`name`、`avg`、`storage`）→ 在 `known_deferred` 登记暂缓原因，与豁免、待处置区分；后续按元数据契约定稿或自算基准核实结果再逐列裁决。")
    a("")
    a("## 4. 待实测类型与批量抽样方案")
    a("")
    a(f"以下 {len(pending)} 个调度类型尚未取得 raw parquet 列清单，不能断言字段级无遗漏：")
    a("")
    a("| source | raw_type | 目标 clean_type(s) |")
    a("| --- | --- | --- |")
    for r in pending:
        a(f"| {r['source']} | `{r['fetch_type']}` | {', '.join('`'+c+'`' for c in r['clean_types'])} |")
    a("")
    a("抽样方法（优先从生产 `data/raw/` 直接取最近一个 parquet；无生产样本时用 `--test` 沙箱 + 极小 limit 真实抓取，不污染生产断点预算）：")
    a("")
    a("```bash")
    a("# 1) 只读已有 parquet 的列清单与非空统计（Linux 用 .venv/bin/python，Windows 用 .venv/Scripts/python.exe）")
    a("python -c \"import pyarrow.parquet as pq,sys; print(sys.argv[1], pq.read_schema(sys.argv[1]).names)\" <raw.parquet>")
    a("# 2) 沙箱小样本真实抓取（--test 目录须在项目根之外，.env 仍由 DFX_PROJECT_DIR 加载）")
    a("scripts/fetch_batch.sh --test /tmp/dfx-matrix-sample --source <src> --types <ft> --date <trade_date> --limit-inner 1")
    a("# 3) 把列清单与 column_stats 追加到 scripts/utils/raw_clean_matrix_evidence.json，再重跑：")
    a("python scripts/utils/raw_clean_matrix.py --check")
    a("```")
    a("")
    a("## 5. 数据完整性、正确性与可靠性保障")
    a("")
    a("覆盖矩阵只保证「不遗漏」，还需以下三类验证保证「不错、不漏行、可持续」：")
    a("")
    a("### 5.1 主备数据源互校")
    a("")
    a("- 同源主备：A 股日线 `baostock/stock_daily` 与 `tushare/stock_daily` 同日按 `symbol` 对齐 `open/high/low/close/volume/amount`，容差沿用 `selector.json` 的 `abs=0.01 / rel=1e-4`；")
    a("- 跨形态主备：`stock_daily`（截面）与 `stock_hist`（单标的区间）同日同标的逐字段比对（massive 报告已验证 AAPL/SNDK 五字段一致、tushare 报告已验证 6 字段一致），纳入每日自动校验；")
    a("- 复权链：`tushare/stock_adj_daily` 与 `baostock/stock_adj_daily` 对齐 `adj_factor`；`tickflow/stock_hk_adj_hist` 与 `ohlcvault/stock_hk_hist` 对齐前复权价；`finzdata/stock_us_adj_hist` 与 `massive/stock_us_hist` 对齐原始价与复权价。")
    a("")
    a("### 5.2 截面与历史比对")
    a("")
    a("- 同一 `(source, type)` 的截面日与历史区间重叠日必须逐行相等（例如 `stock_snapshot` 15:15 首抓 vs 17:15 补抓、global/gold 08:45 vs 10:45、美股 10:00 vs 12:00）；")
    a("- `select` 阶段按 `(date, clean_type)` 合并时，校验 `data/select/.../_manifest.json` v2 的 `rows` 与 `source_rows`、`conflicts`、`intra_source_inconsistent`，行数变化必须可解释；")
    a("- 每日与上一交易日比对行数与标的集合，异常波动（如全市场行数骤降、symbol 集合缺头部标的）触发告警而非静默入库。")
    a("")
    a("### 5.3 交叉计算验证")
    a("")
    a("- 沿用 `docs/derived-and-clean-contracts-proposal.md` 的「双算校验」：clean 保留源方字段，derive 从客观量独立计算，`expect_zero` 用 `abs=0.01 / rel=1e-4` 判定；当前 `stk_preclose`（双源 `preclose`/`prev_close` → `close_prev`，语义为 `close(t-1)`，与 `close_adj` 复权口径不同）已接入 `derive.d/stk_close.json` 的 `close_prev.expect_zero`；`stk_change_rate` 仅沉淀 6 列多周期涨跌幅源值，待复权/YTD 基准口径核实后再加双算断言；")
    a("- 逐行一致性校验（`clean.d/stk_base.json` 的 `consistency`）：`high >= max(low, open, close)`、`low <= min(open, close)`、`trade_status` 与 `volume/close` 一致；")
    a("- 指标间恒等式：`amount ≈ volume × avg_price`、`change = close - close_adj`、`change_pct = (close - close_adj) / close_adj × 100`、`total_mv = close × total_share`、`circ_mv = close × float_share`；")
    a("- 覆盖率对账：`data/done/fetch` → `data/done/clean` → `data/done/select` → `data/done/load` 四段断点按日核对，配合 `SUSPICIOUS-EMPTY` 与 complete marker 阻塞 slice 的检测，形成每日只读对账报告。")
    a("")
    if verification_samples:
        a("### 5.4 真实采样实证与边界")
        a("")
        a(f"> 采样日：{verification_samples.get('sampled_at', '')} · {verification_samples.get('method', '')}")
        a("")
        for i, text in enumerate(verification_samples.get("findings") or [], 1):
            a(f"{i}. {text}")
        a("")
    a("## 6. 被矩阵引用的 clean_type（供落库 DDL 派生）")
    a("")
    a(f"共 {len(clean_to_raw)} 类：")
    a("")
    a("| clean_type | 来源 raw_type 数 |")
    a("| --- | ---: |")
    for ct in sorted(clean_to_raw):
        a(f"| `{ct}` | {len(set(clean_to_raw[ct]))} |")
    a("")
    return "\n".join(out)


def unmapped_type_check(s: Dict[str, Any]) -> bool:
    return any(not r["clean_types"] for r in s["rows"])


def is_constant(stats: Dict[str, Any]) -> bool:
    """Constant means >=2 sampled rows with no variation; a single row proves nothing."""
    total = stats.get("total", 0)
    return total >= 2 and stats.get("uniq", 0) == 1 and stats.get("non_null", 0) == total


def has_real_value(stats: Dict[str, Any]) -> bool:
    return bool(stats) and stats.get("non_null", 0) > 0 and not is_constant(stats)


def format_stats(stats: Dict[str, Any]) -> str:
    if not stats:
        return "未采样"
    nn = stats.get("non_null", 0)
    total = stats.get("total", 0)
    uniq = stats.get("uniq", 0)
    sample = stats.get("sample")
    if total == 0:
        return "0/0"
    if nn == 0:
        return f"0/{total}（全空）"
    if is_constant(stats):
        return f"{nn}/{total}（常量 {sample}）"
    if total == 1:
        return f"1/1（单样本，例 {sample}）"
    return f"{nn}/{total}（uniq={uniq}，例 {sample}）"


def suggest_fix(
    raw: str,
    targets: List[str],
    clean_types: List[str],
    stats: Dict[str, Any] | None = None,
) -> str:
    if stats and stats.get("non_null", 0) == 0 and stats.get("total", 0) > 0:
        return "源端全空 → 登记豁免（真实采样证据）"
    if is_constant(stats or {}):
        return f"源端恒为常量 {stats.get('sample')} → 登记豁免或仅作清洗元信息"
    if raw == "preclose" or raw == "prev_close" or "close_prev" in targets:
        return "参照 `stk_preclose` 契约补 `close_prev` 映射，并接入 `derive` 双算比对"
    if raw.startswith("change_rate_day") or raw == "change_rate_ytd":
        return "参照 `stk_change_rate` 契约补多周期涨跌幅列，待自算基准核实后加 `expect_zero`"
    if raw in ("name", "board", "listing_date", "symbol_id"):
        return "评估归入 `stk_code`（代码/名称/上市日期/板块）等契约，或登记豁免"
    if raw in ("avg", "ts_millis", "ts_millis_open"):
        return "均价/时间戳：评估归入 `stk_bidask` 或元数据契约，或显式声明仅清洗上下文"
    if raw == "adjustflag":
        return "复权标志属于清洗元信息；评估补 `stk_adj` 或登记豁免"
    if raw == "af":
        return "SDK 全 None 时登记豁免；若上游恢复提供则补入契约"
    return "确认源端是否有实际值，决定补契约列或登记豁免"


if __name__ == "__main__":
    sys.exit(main())
