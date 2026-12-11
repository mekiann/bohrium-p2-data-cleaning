#!/usr/bin/env python3
"""Profile a research table BEFORE cleaning: field-level quality report.

Usage:
  python3 profile.py --input table.csv [--dictionary dict.json]
                     [--key sample_id,site] --out-dir out/

Writes quality_report.json + quality_report.md. Every number in the
Markdown is computed from the same dict as the JSON, so the report can
never disagree with itself; verify_consistency.py later recounts the
cleaned table against these numbers.

The dictionary (optional but strongly preferred) is JSON:
  {"fields": {"ph": {"type":"numeric","unit":"-","physical_min":0,
                     "physical_max":14,"sentinels":{"-999":"invalid_sentinel"}},
              "sample_id": {"type":"id","key":true}}}
Types: id / numeric / categorical / date / text.
"""
import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (classify_missing, normalize_key, normalize_text,
                     parse_number, quantiles, read_table, repair_mojibake,
                     write_json)

DATE_RE = re.compile(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}([ T]\d{1,2}:\d{2})?")


def infer_type(values, declared):
    if declared:
        return declared
    nonmiss = [v for v in values if classify_missing(v)[0] is None]
    if not nonmiss:
        return "unknown(all-missing)"
    num = sum(1 for v in nonmiss if parse_number(v)["value"] is not None)
    dates = sum(1 for v in nonmiss if DATE_RE.match(str(v).strip()))
    if dates >= 0.8 * len(nonmiss):
        return "date"
    if num >= 0.8 * len(nonmiss):
        return "numeric"
    uniq = len(set(normalize_key(v) for v in nonmiss))
    if uniq <= max(20, 0.2 * len(nonmiss)):
        return "categorical"
    return "text"


def profile(input_path, dictionary, key_fields):
    rows, fieldnames, meta = read_table(input_path)
    fields_spec = (dictionary or {}).get("fields", {})
    if not key_fields:
        key_fields = [f for f, s in fields_spec.items() if s.get("key")]
    report = {
        "input": meta,
        "key_fields": key_fields,
        "n_rows": len(rows),
        "n_cols": len(fieldnames),
        "fields": {},
        "duplicate_groups": [],
        "encoding_faults": [],
        "warnings": [],
    }
    if not rows:
        report["warnings"].append("EMPTY TABLE: 0 data rows")
    # duplicate header names are a storage fault worth naming
    dup_headers = [h for h, c in Counter(fieldnames).items() if c > 1]
    if dup_headers:
        report["warnings"].append(f"duplicate column headers: {dup_headers}")
    blank_headers = sum(1 for h in fieldnames if not str(h).strip())
    if blank_headers:
        report["warnings"].append(f"{blank_headers} blank column header(s)")

    for col in fieldnames:
        spec = fields_spec.get(col, {})
        raw_vals = [r.get(col, "") for r in rows]
        missing = Counter()
        limits = []
        faults = Counter()
        numeric_vals = []
        unparseable = []
        unit_suffixes = Counter()
        whitespace_cells = 0
        for i, v in enumerate(raw_vals):
            repaired, f = repair_mojibake(str(v))
            for x in f:
                faults[x] += 1
            norm, changed = normalize_text(repaired)
            if changed and norm != str(v).strip():
                whitespace_cells += 1
            cls, limit = classify_missing(norm, spec.get("sentinels"))
            if cls:
                missing[cls] += 1
                if limit is not None:
                    limits.append(limit)
                continue
            p = parse_number(norm)
            if p["value"] is not None:
                numeric_vals.append(p["value"])
                if p["unit_suffix"]:
                    unit_suffixes[p["unit_suffix"]] += 1
            elif p["kind"] in ("range",):
                unparseable.append({"row": i + 1, "raw": v, "kind": "range"})
            else:
                unparseable.append({"row": i + 1, "raw": v, "kind": "text"})
        ftype = infer_type(raw_vals, spec.get("type"))
        n = len(raw_vals)
        n_missing = sum(missing.values())
        entry = {
            "declared_type": spec.get("type"),
            "inferred_type": ftype,
            "unit_declared": spec.get("unit"),
            "n": n,
            "n_present": n - n_missing,
            "n_missing": n_missing,
            "missing_rate": round(n_missing / n, 6) if n else None,
            "missing_by_class": dict(sorted(missing.items())),
            "detection_limits_seen": sorted(set(limits)),
            "unit_suffixes_seen": dict(unit_suffixes),
            "cells_needing_text_normalization": whitespace_cells,
            "encoding_faults": dict(faults),
            "distinct_values": len(set(normalize_key(v) for v in raw_vals)),
        }
        if ftype == "numeric" or numeric_vals:
            entry["numeric"] = quantiles(numeric_vals)
            entry["n_numeric_parseable"] = len(numeric_vals)
            entry["n_unparseable_nonmissing"] = len(unparseable)
            entry["unparseable_examples"] = unparseable[:10]
            lo, hi = spec.get("physical_min"), spec.get("physical_max")
            if lo is not None or hi is not None:
                out = [v for v in numeric_vals
                       if (lo is not None and v < lo) or (hi is not None and v > hi)]
                entry["physical_bounds"] = [lo, hi]
                entry["n_outside_physical_bounds"] = len(out)
                entry["outside_physical_examples"] = sorted(set(out))[:10]
            if entry["numeric"] and entry["numeric"]["n"] >= 8:
                q = entry["numeric"]
                fence_lo = q["q1"] - 1.5 * q["iqr"]
                fence_hi = q["q3"] + 1.5 * q["iqr"]
                entry["iqr_fences"] = [fence_lo, fence_hi]
                entry["n_outside_iqr_fence"] = sum(
                    1 for v in numeric_vals if v < fence_lo or v > fence_hi)
            elif entry["numeric"]:
                entry["distribution_note"] = (
                    f"n={entry['numeric']['n']} numeric values: too few for "
                    "IQR/MAD outlier diagnosis; use physical/QC bounds only")
        if n and n_missing == n:
            report["warnings"].append(f"ALL-MISSING COLUMN: {col}")
        if faults:
            report["encoding_faults"].append({"field": col, "faults": dict(faults)})
        report["fields"][col] = entry

    # duplicate groups on the (normalized) key
    if key_fields and rows:
        groups = {}
        for i, r in enumerate(rows):
            k = tuple(normalize_key(r.get(f, "")) for f in key_fields)
            groups.setdefault(k, []).append(i + 1)
        for k, idxs in sorted(groups.items()):
            if len(idxs) > 1:
                report["duplicate_groups"].append(
                    {"key": dict(zip(key_fields, k)), "rows": idxs,
                     "count": len(idxs)})
        report["n_duplicate_groups"] = len(report["duplicate_groups"])
        report["n_rows_in_duplicate_groups"] = sum(
            g["count"] for g in report["duplicate_groups"])
    else:
        report["n_duplicate_groups"] = None
        report["warnings"].append(
            "NO KEY DECLARED: duplicate detection skipped; declare key "
            "fields in the dictionary or --key, do not guess a key")
    return report


def to_markdown(rep):
    lines = ["# Data quality report (pre-cleaning profile)", ""]
    m = rep["input"]
    lines += [f"- Input: `{m['path']}` ({m['bytes']} bytes)",
              f"- Encoding detected: {m['encoding']}; delimiter: {m['delimiter']!r}",
              f"- Rows: {rep['n_rows']}; columns: {rep['n_cols']}",
              f"- Key fields: {rep['key_fields'] or 'NONE DECLARED'}",
              f"- Duplicate groups on key: {rep['n_duplicate_groups']}", ""]
    if m["decode_faults"]:
        lines += ["## Decode faults"] + [f"- {x}" for x in m["decode_faults"]] + [""]
    if rep["warnings"]:
        lines += ["## Warnings"] + [f"- {x}" for x in rep["warnings"]] + [""]
    lines += ["## Field-level issues", "",
              "| field | type | n | missing | missing% | by class | unit suffixes | numeric range |",
              "|---|---|---|---|---|---|---|---|"]
    for col, e in rep["fields"].items():
        rng = ""
        if e.get("numeric"):
            rng = f"{e['numeric']['min']} .. {e['numeric']['max']}"
        lines.append(
            f"| {col} | {e['inferred_type']} | {e['n']} | {e['n_missing']} | "
            f"{(e['missing_rate'] or 0)*100:.1f} | "
            f"{json.dumps(e['missing_by_class'], ensure_ascii=False)} | "
            f"{json.dumps(e['unit_suffixes_seen'], ensure_ascii=False)} | {rng} |")
    lines += ["", "## Duplicate groups (normalized key)", ""]
    if rep["duplicate_groups"]:
        for g in rep["duplicate_groups"]:
            lines.append(f"- key={g['key']} rows={g['rows']}")
    else:
        lines.append("- none found (or no key declared)")
    lines += ["", "Numbers above are computed by scripts/profile.py from the "
              "input file; do not edit them by hand."]
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", required=True)
    ap.add_argument("--dictionary")
    ap.add_argument("--key", help="comma-separated key fields")
    ap.add_argument("--out-dir", required=True)
    args = ap.parse_args()
    dictionary = None
    if args.dictionary:
        dictionary = json.loads(Path(args.dictionary).read_text(encoding="utf-8"))
    key = [k.strip() for k in args.key.split(",")] if args.key else []
    rep = profile(args.input, dictionary, key)
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    write_json(out / "quality_report.json", rep)
    (out / "quality_report.md").write_text(to_markdown(rep), encoding="utf-8")
    print(f"rows={rep['n_rows']} cols={rep['n_cols']} "
          f"dup_groups={rep['n_duplicate_groups']} "
          f"warnings={len(rep['warnings'])} -> {out}/quality_report.json")


if __name__ == "__main__":
    main()
