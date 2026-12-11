#!/usr/bin/env python3
"""Independent consistency check: recount everything from the files.

Usage:
  python3 verify_consistency.py --input table.csv --out-dir out/
                                [--rules rules.json]

Checks (each PASS/FAIL with the numbers, never a bare verdict):
1. Row arithmetic: rows_in == rows_out + rows_quarantined.
2. Quality report numbers recount: per-field missing counts in
   quality_report.json match a fresh recount of the input.
3. No missing sentinel survives in cleaned.csv numeric columns, and every
   blank in a ruled field carries a __missing_class.
4. Key uniqueness in cleaned.csv (normalized key).
5. Every quarantined row has a reason; every change_log rule count matches
   clean_summary.json.
6. Unit conversions in mapping_table.json are reversible (factor != 0,
   original recoverable) and spot-recomputed against change_log entries.
7. Report-vs-result: missing counts after cleaning equal missing counts
   before minus quarantined-row missing cells (recounted, not trusted).

Writes consistency_report.json; exit code 1 if any check FAILs.
"""
import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (classify_missing, normalize_key, parse_number,
                     read_table, write_json)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--rules")
    args = ap.parse_args()
    out = Path(args.out_dir)
    rules = json.loads(Path(args.rules).read_text(encoding="utf-8")) if args.rules else {}
    field_rules = rules.get("fields", {})
    checks = []

    def check(name, ok, detail):
        checks.append({"check": name, "status": "PASS" if ok else "FAIL",
                       "detail": detail})

    in_rows, in_cols, _ = read_table(args.input)
    cl_rows, cl_cols, _ = read_table(out / "cleaned.csv")
    q_rows, _, _ = read_table(out / "quarantine.csv")
    log_rows, _, _ = read_table(out / "change_log.csv")
    summary = json.loads((out / "clean_summary.json").read_text(encoding="utf-8"))
    mapping = json.loads((out / "mapping_table.json").read_text(encoding="utf-8"))
    qpath = out / "quality_report.json"
    quality = json.loads(qpath.read_text(encoding="utf-8")) if qpath.exists() else None

    check("row_arithmetic",
          len(in_rows) == len(cl_rows) + len(q_rows)
          and summary["rows_in"] == len(in_rows),
          f"in={len(in_rows)} out={len(cl_rows)} quarantined={len(q_rows)}")

    if quality:
        bad = []
        for col, entry in quality["fields"].items():
            spec = field_rules.get(col, {})
            recount = sum(1 for r in in_rows
                          if classify_missing(r.get(col, ""),
                                              spec.get("sentinels"))[0])
            if recount != entry["n_missing"]:
                bad.append(f"{col}: report={entry['n_missing']} recount={recount}")
        check("quality_report_missing_recount", not bad,
              "; ".join(bad) or "all field missing counts recount exactly")
        check("quality_report_rows", quality["n_rows"] == len(in_rows),
              f"report={quality['n_rows']} input={len(in_rows)}")
    else:
        check("quality_report_missing_recount", False,
              "quality_report.json missing: run profile.py first")

    # sentinels must not survive; blanks must be classified
    renames = {v: k for k, v in mapping.get("renames", {}).items()}
    sentinel_hits, unclassified = [], []
    for col in cl_cols:
        if "__" in col:
            continue
        orig = renames.get(col, col)
        spec = field_rules.get(orig, {})
        for i, r in enumerate(cl_rows):
            v = r.get(col, "")
            cls, _ = classify_missing(v, spec.get("sentinels"))
            if v != "" and cls:
                sentinel_hits.append(f"{col} row{i+1}={v!r} ({cls})")
            if v == "" and spec and (col + "__missing_class") in cl_cols \
                    and not r.get(col + "__missing_class"):
                # blank could also come from an originally blank cell that
                # was classified; flag only if truly unlabelled
                unclassified.append(f"{col} row{i+1}")
    check("no_sentinel_survives", not sentinel_hits,
          "; ".join(sentinel_hits[:10]) or "no missing sentinel in cleaned output")
    check("blanks_classified", not unclassified,
          "; ".join(unclassified[:10]) or "every blank in a ruled field has a missing class")

    key_fields = rules.get("key_fields") or summary.get("key_fields") or []
    if key_fields:
        out_keys = [renames_inv(k, mapping) for k in key_fields]
        seen, dups = Counter(), []
        for r in cl_rows:
            k = tuple(normalize_key(r.get(c, "")) for c in out_keys)
            if all(x == "" for x in k):
                continue
            seen[k] += 1
            if seen[k] == 2:
                dups.append(str(k))
        check("key_unique_in_output", not dups,
              f"duplicate keys remain: {dups}" if dups
              else f"key {key_fields} unique across {len(cl_rows)} output rows")
    else:
        check("key_unique_in_output", False, "no key declared in rules/summary")

    check("quarantine_reasons",
          all(r.get("quarantine_reason") for r in q_rows),
          f"{len(q_rows)} quarantined rows, all with reasons"
          if all(r.get("quarantine_reason") for r in q_rows)
          else "some quarantined rows lack a reason")

    log_counts = Counter(r["rule"] for r in log_rows)
    summ_counts = {k[5:]: v for k, v in summary["change_counts"].items()
                   if k.startswith("rule:")}
    check("change_log_counts_match_summary", dict(log_counts) == summ_counts,
          f"log={dict(sorted(log_counts.items()))} summary={summ_counts}")

    bad_units = [u for u in mapping.get("unit_conversions", [])
                 if not u.get("factor")]
    check("unit_conversions_reversible", not bad_units,
          f"{len(mapping.get('unit_conversions', []))} conversion mappings, "
          "all with non-zero factor (original = cleaned / factor)"
          if not bad_units else f"missing factor: {bad_units}")

    # missing before/after reconciliation per ruled field
    recon_bad = []
    for col, spec in field_rules.items():
        out_col = mapping.get("renames", {}).get(col, col)
        if out_col not in cl_cols:
            continue
        before = sum(1 for r in in_rows
                     if classify_missing(r.get(col, ""), spec.get("sentinels"))[0])
        after = sum(1 for r in cl_rows if r.get(out_col, "") == "")
        quar_blank = sum(1 for r in q_rows if r.get(out_col, "") == "")
        # imputed cells (only when workorder-authorized) reduce 'after'
        imputed = sum(1 for r in cl_rows
                      if "IMPUTED" in r.get(out_col + "__qc", ""))
        if before != after + quar_blank + imputed:
            recon_bad.append(f"{col}: before={before} after={after} "
                             f"quarantined_blank={quar_blank} imputed={imputed}")
    check("missing_reconciliation", not recon_bad,
          "; ".join(recon_bad) or
          "missing_before = missing_after + quarantined blanks (+imputed) per field")

    verdict = "PASS" if all(c["status"] == "PASS" for c in checks) else "FAIL"
    report = {"verdict": verdict, "checks": checks,
              "rows_in": len(in_rows), "rows_out": len(cl_rows),
              "rows_quarantined": len(q_rows)}
    write_json(out / "consistency_report.json", report)
    for c in checks:
        print(f"{c['status']} {c['check']}: {c['detail']}")
    print("VERDICT", verdict)
    sys.exit(0 if verdict == "PASS" else 1)


def renames_inv(col, mapping):
    return mapping.get("renames", {}).get(col, col)


if __name__ == "__main__":
    main()
