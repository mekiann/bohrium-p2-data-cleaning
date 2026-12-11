#!/usr/bin/env python3
"""Execute a config-driven cleaning pipeline with a full change log.

Usage:
  python3 clean.py --input table.csv --rules rules.json --out-dir out/

Outputs in --out-dir:
  cleaned.csv        cleaned table (+ <field>__missing_class / __qc flag
                     columns for fields that have missing values / flags)
  change_log.csv     one row per changed cell or removed row:
                     row_id, field, rule, original, cleaned, reason
  quarantine.csv     removed rows (duplicates, key conflicts, rows removed
                     by an explicit rule) with quarantine_reason
  mapping_table.json every reversible mapping applied: unit factors,
                     category maps, renames, encoding repairs, sentinels
  clean_summary.json counts per rule; rows in = rows out + quarantined

Hard rules (enforced in code, not just documented):
- Missing/invalid values are classified and left blank. They are NEVER
  imputed unless rules.json sets "imputation_authorized_by_workorder": true
  AND a per-field "impute" method — i.e. the workorder explicitly ordered
  it. Even then every imputed cell is flagged IMPUTED in the QC column.
- Outliers are flagged with a reason code, not deleted or capped, unless
  the field rule explicitly says outlier_action=quarantine_row|cap.
- A true 0 is a value, never missing.
- Unit conversion records the exact factor so it can be reversed.
"""
import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (classify_missing, convert_unit, format_number,
                     normalize_key, normalize_text, parse_number, quantiles,
                     read_table, repair_mojibake, write_csv, write_json)

DATE_FORMATS = ["%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y", "%m/%d/%Y", "%Y.%m.%d",
                "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M",
                "%d-%b-%Y", "%Y%m%d"]


def parse_date(s, spec):
    fmts = ([spec["date_format_in"]] if spec.get("date_format_in") else []) + DATE_FORMATS
    for f in fmts:
        try:
            return datetime.strptime(s, f), f
        except ValueError:
            continue
    # Excel serial storage fault: bare number in a date field
    p = parse_number(s)
    if p["value"] is not None and 20000 <= p["value"] <= 80000:
        dt = datetime(1899, 12, 30) + timedelta(days=p["value"])
        return dt, "excel_serial"
    return None, None


def clean(input_path, rules, out_dir):
    rows, fieldnames, meta = read_table(input_path)
    field_rules = rules.get("fields", {})
    key_fields = rules.get("key_fields", [])
    impute_authorized = rules.get("imputation_authorized_by_workorder") is True
    log, quarantine, mapping = [], [], {
        "unit_conversions": [], "category_maps": {}, "renames": {},
        "encoding_repairs": Counter(), "sentinel_classes": {},
        "date_formats": {}}
    summary = Counter()
    warnings = []

    def add_log(row_id, field, rule, original, cleaned, reason):
        log.append({"row_id": row_id, "field": field, "rule": rule,
                    "original": original, "cleaned": cleaned, "reason": reason})
        summary[f"rule:{rule}"] += 1

    unit_fields = {s["unit_field"] for s in field_rules.values()
                   if s.get("unit_field")}
    # ---- pass 1: per-cell cleaning -------------------------------------
    cleaned_rows = []
    for i, row in enumerate(rows):
        rid = i + 1
        out = {"_row_id": rid}
        for col in fieldnames:
            spec = field_rules.get(col, {})
            raw = row.get(col, "")
            val = str(raw)
            # encoding repair (known mojibake patterns only)
            if rules.get("encoding_repair", True):
                repaired, faults = repair_mojibake(val)
                if repaired != val:
                    for f in faults:
                        mapping["encoding_repairs"][f] += 1
                    add_log(rid, col, "encoding_repair", val, repaired,
                            "; ".join(faults))
                    val = repaired
                elif faults:
                    add_log(rid, col, "encoding_unrecoverable", val, val,
                            "; ".join(faults))
                    out[col + "__qc"] = "ENCODING_UNRECOVERABLE"
            # text normalization (fullwidth, NBSP, stray spaces)
            norm, changed = normalize_text(val)
            if changed:
                add_log(rid, col, "text_normalize", val, norm,
                        "fullwidth/whitespace normalization")
                val = norm
            # missing classification
            cls, limit = classify_missing(val, spec.get("sentinels"))
            if spec.get("sentinels"):
                mapping["sentinel_classes"][col] = spec["sentinels"]
            if cls:
                out[col] = ""
                label = cls + (f"(<{format_number(limit)})"
                               if cls == "below_detection_limit" and limit is not None
                               else f"(>{format_number(limit)})"
                               if cls == "above_range_limit" and limit is not None
                               else "")
                out[col + "__missing_class"] = label
                add_log(rid, col, "missing_classify", raw, "",
                        f"classified {label}; left blank, not imputed")
                continue
            ftype = spec.get("type")
            if ftype == "date":
                dt, fmt = parse_date(val, spec)
                if dt is None:
                    out[col] = val
                    out[col + "__qc"] = "DATE_UNPARSEABLE"
                    add_log(rid, col, "date_unparseable", raw, val,
                            "no known date format matched; kept verbatim, flagged")
                else:
                    iso = dt.strftime(spec.get("date_format_out", "%Y-%m-%d"))
                    mapping["date_formats"][col] = fmt
                    if iso != val:
                        add_log(rid, col, "date_normalize", raw, iso,
                                f"parsed as {fmt}, output ISO")
                    out[col] = iso
                continue
            if ftype == "numeric" or (ftype is None and spec.get("target_unit")):
                p = parse_number(val, decimal_comma=spec.get("decimal_comma", False))
                if p["value"] is None:
                    out[col] = val
                    out[col + "__qc"] = ("RANGE_VALUE" if p["kind"] == "range"
                                         else "NUMERIC_UNPARSEABLE")
                    add_log(rid, col, "numeric_unparseable", raw, val,
                            p["note"] + "; kept verbatim, flagged, not guessed")
                    continue
                num = p["value"]
                notes = []
                if p["note"]:
                    notes.append(p["note"])
                if p["kind"] == "mean_sd":
                    out[col + "__sd"] = format_number(p["sd"])
                    notes.append("sd split to " + col + "__sd")
                # unit conversion: per-cell suffix wins, then a unit column,
                # then the declared source unit
                unit_field = spec.get("unit_field")
                src_unit = (p["unit_suffix"]
                            or (str(row.get(unit_field, "")).strip()
                                if unit_field else "")
                            or spec.get("source_unit"))
                if unit_field and src_unit:
                    repaired_u, _ = repair_mojibake(src_unit)
                    src_unit = normalize_text(repaired_u)[0]
                tgt_unit = spec.get("target_unit")
                if tgt_unit and src_unit:
                    conv, factor, dim = convert_unit(num, src_unit, tgt_unit)
                    if conv is None:
                        out[col + "__qc"] = "UNIT_UNKNOWN"
                        add_log(rid, col, "unit_unknown", raw, val,
                                f"{dim}; value kept unconverted, flagged")
                        out[col] = format_number(num, spec.get("sig_figs"))
                        continue
                    if factor != 1.0 or dim == "temperature(affine)":
                        mapping["unit_conversions"].append(
                            {"field": col, "from": src_unit, "to": tgt_unit,
                             "factor": factor, "dimension": dim})
                        notes.append(f"unit {src_unit}->{tgt_unit} x{factor}")
                        num = conv
                    elif src_unit and p["unit_suffix"]:
                        notes.append(f"unit suffix {src_unit} equals target "
                                     f"{tgt_unit} (factor 1, value unchanged)")
                    if unit_field:
                        out[unit_field] = tgt_unit
                elif tgt_unit and not src_unit:
                    out[col + "__qc"] = "UNIT_UNDECLARED"
                    notes.append("target unit set but source unit undeclared; "
                                 "no conversion applied")
                out[col] = format_number(num, spec.get("sig_figs"))
                if notes or out[col] != val:
                    add_log(rid, col, "numeric_clean", raw, out[col],
                            "; ".join(notes) or "numeric formatting")
                continue
            if col in unit_fields and col in out:
                continue  # already set to target unit by the value field
            # categorical mapping
            cmap = spec.get("category_map")
            if cmap:
                mapping["category_maps"][col] = cmap
                hit = cmap.get(val) or cmap.get(val.casefold())
                if hit is not None and hit != val:
                    add_log(rid, col, "category_map", raw, hit,
                            "dictionary category mapping")
                    val = hit
            out[col] = val
        cleaned_rows.append(out)

    # ---- pass 2: outlier flags (physical bounds, then distribution) ----
    for col in fieldnames:
        spec = field_rules.get(col, {})
        if spec.get("type") != "numeric" and not spec.get("target_unit"):
            continue
        vals = []
        for r in cleaned_rows:
            p = parse_number(r.get(col, ""))
            if p["value"] is not None:
                vals.append((r["_row_id"], p["value"]))
        lo, hi = spec.get("physical_min"), spec.get("physical_max")
        q = quantiles([v for _, v in vals]) if len(vals) >= 8 else None
        use_dist = spec.get("distribution_outliers", True) and q is not None
        if spec.get("distribution_outliers", True) and q is None and vals:
            warnings.append(
                f"{col}: n={len(vals)} numeric values <8, distribution "
                "outlier diagnosis skipped (physical/QC bounds only)")
        fence = (q["q1"] - 1.5 * q["iqr"], q["q3"] + 1.5 * q["iqr"]) if q else None
        action = spec.get("outlier_action", "flag")
        for r in cleaned_rows:
            p = parse_number(r.get(col, ""))
            if p["value"] is None:
                continue
            v, reasons = p["value"], []
            if (lo is not None and v < lo) or (hi is not None and v > hi):
                reasons.append(f"OUT_OF_PHYSICAL_BOUND[{lo},{hi}]")
                # unit-suspect heuristic: x1000 or /1000 lands in bounds
                for f in (1000.0, 0.001):
                    w = v * f
                    if (lo is None or w >= lo) and (hi is None or w <= hi):
                        reasons.append(f"UNIT_SUSPECT(x{f} would be in bounds; "
                                       "not auto-converted, needs unit evidence)")
                        break
            if use_dist and (v < fence[0] or v > fence[1]):
                mad_z = (0.6745 * (v - q["median"]) / q["mad"]) if q["mad"] else None
                # conjunction rule: IQR fence AND |MAD z|>3.5 (when MAD>0).
                # Either alone over-flags small aggregate tables.
                if mad_z is None or abs(mad_z) > 3.5:
                    reasons.append(
                        f"IQR_FENCE[{format_number(round(fence[0],6))},"
                        f"{format_number(round(fence[1],6))}]"
                        + (f" MAD_z={mad_z:.2f}" if mad_z is not None else ""))
            if not reasons:
                continue
            reason = "; ".join(reasons)
            if action == "cap" and spec.get("cap"):
                clo, chi = spec["cap"]
                capped = min(max(v, clo), chi)
                add_log(r["_row_id"], col, "outlier_cap", r[col],
                        format_number(capped),
                        reason + f"; capped to [{clo},{chi}] per explicit rule")
                r[col] = format_number(capped)
                r[col + "__qc"] = "OUTLIER_CAPPED:" + reason
            elif action == "quarantine_row":
                r["_quarantine_reason"] = f"outlier {col}={r[col]}: {reason}"
                add_log(r["_row_id"], col, "outlier_quarantine", r[col], "",
                        reason + "; row quarantined per explicit rule")
            else:  # flag (default): value kept, reason attached
                r[col + "__qc"] = "OUTLIER_FLAG:" + reason
                add_log(r["_row_id"], col, "outlier_flag", r[col], r[col],
                        reason + "; value retained, flagged for review")

    # ---- pass 3: imputation ONLY if the workorder explicitly ordered it -
    for col in fieldnames:
        spec = field_rules.get(col, {})
        imp = spec.get("impute")
        if not imp:
            continue
        if not impute_authorized:
            warnings.append(
                f"{col}: impute rule present but "
                "imputation_authorized_by_workorder is not true -> "
                "NOT imputed (missing/invalid values are never filled "
                "without an explicit workorder instruction)")
            continue
        present = [parse_number(r[col])["value"] for r in cleaned_rows
                   if parse_number(r.get(col, ""))["value"] is not None]
        method = imp.get("method", "median")
        if method == "constant":
            fill = imp.get("value")
        elif present:
            qq = quantiles(present)
            fill = qq["median"] if method == "median" else qq["mean"]
        else:
            fill = None
        if fill is None:
            warnings.append(f"{col}: cannot impute, no present values")
            continue
        for r in cleaned_rows:
            if r.get(col, "") == "" and (col + "__missing_class") in r:
                r[col] = format_number(fill)
                r[col + "__qc"] = f"IMPUTED({method}={format_number(fill)})"
                add_log(r["_row_id"], col, "impute", "", r[col],
                        f"workorder-authorized imputation, method={method}")

    # ---- pass 4: deduplication on the declared key ----------------------
    if key_fields:
        dedup_cfg = rules.get("dedup", {})
        keep_rule = dedup_cfg.get("keep", "most_complete")
        groups = {}
        for r in cleaned_rows:
            if "_quarantine_reason" in r:
                continue
            k = tuple(normalize_key(r.get(f, "")) for f in key_fields)
            if all(x == "" for x in k):
                r[col_qc(key_fields)] = "KEY_MISSING"
                warnings.append(f"row {r['_row_id']}: key entirely missing; "
                                "kept, flagged KEY_MISSING, not deduplicated")
                continue
            groups.setdefault(k, []).append(r)
        for k, grp in groups.items():
            if len(grp) < 2:
                continue
            def completeness(r):
                return sum(1 for c in fieldnames if str(r.get(c, "")) != "")
            if keep_rule == "first":
                keeper = min(grp, key=lambda r: r["_row_id"])
            elif keep_rule == "last":
                keeper = max(grp, key=lambda r: r["_row_id"])
            else:
                keeper = max(grp, key=lambda r: (completeness(r), -r["_row_id"]))
            for r in grp:
                if r is keeper:
                    continue
                diffs = [c for c in fieldnames
                         if str(r.get(c, "")) != str(keeper.get(c, ""))]
                kind = "exact_duplicate" if not diffs else "key_conflict"
                r["_quarantine_reason"] = (
                    f"{kind}: key={dict(zip(key_fields, k))} kept row "
                    f"{keeper['_row_id']} (keep={keep_rule}); "
                    f"differing fields: {diffs or 'none'}")
                add_log(r["_row_id"], ",".join(key_fields), f"dedup_{kind}",
                        str(dict(zip(key_fields, k))), "",
                        r["_quarantine_reason"])
    else:
        warnings.append("no key_fields in rules: deduplication skipped; "
                        "declare the real primary key, do not guess one")

    final = [r for r in cleaned_rows if "_quarantine_reason" not in r]
    removed = [r for r in cleaned_rows if "_quarantine_reason" in r]

    # renames (recorded, reversible)
    renames = {c: field_rules[c]["rename"] for c in fieldnames
               if field_rules.get(c, {}).get("rename")}
    mapping["renames"] = renames
    mapping["encoding_repairs"] = dict(mapping["encoding_repairs"])
    # dedupe unit conversion records
    seen, uniq = set(), []
    for u in mapping["unit_conversions"]:
        key = json.dumps(u, sort_keys=True, ensure_ascii=False)
        if key not in seen:
            seen.add(key)
            uniq.append(u)
    mapping["unit_conversions"] = uniq

    def renamed(col):
        base = col.split("__")[0]
        if base in renames and col != base:
            return renames[base] + col[len(base):]
        return renames.get(col, col)

    flag_cols = []
    for c in fieldnames:
        for suffix in ("__missing_class", "__qc", "__sd"):
            if any((c + suffix) in r for r in cleaned_rows):
                flag_cols.append(c + suffix)
    out_cols = [renamed(c) for c in fieldnames] + [renamed(c) for c in flag_cols]

    def project(r, extra=None):
        d = {renamed(c): r.get(c, "") for c in fieldnames + flag_cols}
        if extra:
            d.update(extra)
        return d

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    write_csv(out / "cleaned.csv", [project(r) for r in final], out_cols)
    write_csv(out / "quarantine.csv",
              [project(r, {"_row_id": r["_row_id"],
                           "quarantine_reason": r["_quarantine_reason"]})
               for r in removed],
              ["_row_id"] + out_cols + ["quarantine_reason"])
    write_csv(out / "change_log.csv", log,
              ["row_id", "field", "rule", "original", "cleaned", "reason"])
    write_json(out / "mapping_table.json", mapping)
    summ = {
        "input": meta, "rows_in": len(rows), "rows_out": len(final),
        "rows_quarantined": len(removed),
        "row_arithmetic_ok": len(rows) == len(final) + len(removed),
        "key_fields": key_fields, "output_columns": out_cols,
        "change_counts": dict(sorted(summary.items())),
        "n_change_log_entries": len(log), "warnings": warnings,
        "imputation_authorized_by_workorder": impute_authorized,
    }
    write_json(out / "clean_summary.json", summ)
    return summ


def col_qc(key_fields):
    return key_fields[0] + "__qc"


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", required=True)
    ap.add_argument("--rules", required=True)
    ap.add_argument("--out-dir", required=True)
    args = ap.parse_args()
    rules = json.loads(Path(args.rules).read_text(encoding="utf-8"))
    s = clean(args.input, rules, args.out_dir)
    print(f"rows_in={s['rows_in']} rows_out={s['rows_out']} "
          f"quarantined={s['rows_quarantined']} "
          f"changes={s['n_change_log_entries']} warnings={len(s['warnings'])}")


if __name__ == "__main__":
    main()
