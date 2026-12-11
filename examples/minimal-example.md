# Minimal call example (EXAMPLE — author-made sample, not an official case)

Input: `examples/sample-input.csv` (14 rows) with
`examples/sample-dictionary.json` and rules derived from it in
`examples/sample-rules.json` (unify Cd to mg/L, Pb suffix conversion,
flag outliers, never impute, dedup on `sample_id` keeping most complete).

```bash
python3 scripts/profile.py --input examples/sample-input.csv \
  --dictionary examples/sample-dictionary.json --out-dir examples/sample-outputs
python3 scripts/clean.py --input examples/sample-input.csv \
  --rules examples/sample-rules.json --out-dir examples/sample-outputs
python3 scripts/verify_consistency.py --input examples/sample-input.csv \
  --rules examples/sample-rules.json --out-dir examples/sample-outputs
python3 scripts/assemble_result.py --out-dir examples/sample-outputs
```

EXAMPLE output (real run, 2026-12-11; full files in `sample-outputs/`):

```
rows=14 cols=8 dup_groups=2 warnings=0
rows_in=14 rows_out=12 quarantined=2 changes=48 warnings=0
PASS row_arithmetic: in=14 out=12 quarantined=2
PASS quality_report_missing_recount: all field missing counts recount exactly
PASS no_sentinel_survives: no missing sentinel in cleaned output
PASS blanks_classified: every blank in a ruled field has a missing class
PASS key_unique_in_output: key ['sample_id'] unique across 12 output rows
PASS missing_reconciliation: missing_before = missing_after + quarantined blanks (+imputed) per field
VERDICT PASS
```

Illustrative cleaned rows (EXAMPLE): `S-001` Cd `12 µg/L → 0.012 mg/L`;
`S-002` Pb `ND` → blank + `not_detected`, Cd `<0.05` → blank +
`below_detection_limit(<0.05)`; `S-003` Pb `0.0012 g/L → 1.2 mg/L`, Cd unit
mojibake `Î¼g/mL` repaired to µg/mL = mg/L (value unchanged); `S-006`
true zeros kept as `0`; `S-004` pH `1520` kept + `OUT_OF_PHYSICAL_BOUND`
+ `UNIT_SUSPECT` flag; duplicate `S-001` and conflicting `S-002` rows in
`quarantine.csv` with reasons.
