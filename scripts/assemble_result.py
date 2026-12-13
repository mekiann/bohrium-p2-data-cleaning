#!/usr/bin/env python3
"""Assemble result.json from the actual run artifacts. Never invents counts.

Usage:
  python3 assemble_result.py --out-dir out/ [--case-json /input/case.json]
                             [--status completed|partial|failed]
                             [--uncertainty "..."] [--limitation "..."]

If case.json carries an output_contract, every field it names is present in
result.json: fields we can fill from artifacts are filled; the rest are
present with null + listed under "unfilled_contract_fields" so the gap is
honest instead of hidden. case_id is copied from case.json verbatim.
"""
import argparse
import json
from pathlib import Path


def contract_fields_of(contract):
    """Field names from any output_contract shape: list of names, list of
    {name|key|field: ...} dicts, {fields: [...]}, {fields: {...}}, or a
    plain {field: spec} dict. Unknown shapes yield [] (never invented)."""
    if isinstance(contract, list):
        out = []
        for item in contract:
            if isinstance(item, str):
                out.append(item)
            elif isinstance(item, dict):
                for k in ("name", "key", "field"):
                    if isinstance(item.get(k), str):
                        out.append(item[k]); break
        return out
    if isinstance(contract, dict):
        fields = contract.get("fields", contract)
        if isinstance(fields, (list, dict)) and fields is not contract:
            return contract_fields_of(fields)
        return [str(k) for k in contract.keys()]
    return []


def load(p):
    p = Path(p)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--case-json")
    ap.add_argument("--status", default=None)
    ap.add_argument("--uncertainty", action="append", default=[])
    ap.add_argument("--limitation", action="append", default=[])
    args = ap.parse_args()
    out = Path(args.out_dir)
    case = load(args.case_json) if args.case_json else None
    summary = load(out / "clean_summary.json")
    quality = load(out / "quality_report.json")
    consistency = load(out / "consistency_report.json")
    mapping = load(out / "mapping_table.json")

    case_id = None
    contract_fields = []
    if case:
        case_id = case.get("case_id") or case.get("id")
        contract_fields = contract_fields_of(case.get("output_contract"))

    artifacts = {}
    for name in ("cleaned.csv", "quality_report.json", "quality_report.md",
                 "change_log.csv", "quarantine.csv", "mapping_table.json",
                 "clean_summary.json", "consistency_report.json"):
        artifacts[name] = (out / name).exists()

    if args.status:
        status = args.status
    elif summary and consistency and consistency.get("verdict") == "PASS":
        status = "completed"
    elif summary:
        status = "partial"
    else:
        status = "failed"

    uncertainty = list(args.uncertainty)
    if summary:
        uncertainty += [f"pipeline warning: {w}" for w in summary.get("warnings", [])]
    if quality:
        uncertainty += [f"profile warning: {w}" for w in quality.get("warnings", [])]

    result = {
        "case_id": case_id,
        "status": status,
        "task": "research data cleaning (workorder + dictionary driven)",
        "sources": {
            "input_file": (summary or {}).get("input", {}).get("path"),
            "input_encoding": (summary or {}).get("input", {}).get("encoding"),
            "artifacts_present": artifacts,
        },
        "metrics": {
            "rows_in": (summary or {}).get("rows_in"),
            "rows_out": (summary or {}).get("rows_out"),
            "rows_quarantined": (summary or {}).get("rows_quarantined"),
            "change_log_entries": (summary or {}).get("n_change_log_entries"),
            "change_counts": (summary or {}).get("change_counts"),
            "duplicate_groups_before": (quality or {}).get("n_duplicate_groups"),
            "consistency_verdict": (consistency or {}).get("verdict"),
            "unit_conversions_applied": len((mapping or {}).get("unit_conversions", [])),
            "imputation_authorized_by_workorder":
                (summary or {}).get("imputation_authorized_by_workorder"),
        },
        "uncertainty": uncertainty,
        "limitations": list(args.limitation) or [
            "Missing/invalid source values are classified and left blank, "
            "never imputed, unless the workorder explicitly ordered imputation.",
            "Aggregate-table values are cleaned as transcribed; no population "
            "statistics are inferred from them."],
        "outputs": [k for k, v in artifacts.items() if v],
    }
    # honour the case output contract verbatim
    unfilled = []
    for f in contract_fields:
        if f not in result:
            result[f] = None
            unfilled.append(f)
    if contract_fields:
        result["unfilled_contract_fields"] = unfilled
    (out / "result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"status={status} case_id={case_id} "
          f"contract_fields={len(contract_fields)} unfilled={unfilled} "
          f"-> {out}/result.json")


if __name__ == "__main__":
    main()
