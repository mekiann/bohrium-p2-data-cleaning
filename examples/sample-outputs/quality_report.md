# Data quality report (pre-cleaning profile)

- Input: `examples/sample-input.csv` (809 bytes)
- Encoding detected: utf-8-sig; delimiter: ','
- Rows: 14; columns: 8
- Key fields: ['sample_id']
- Duplicate groups on key: 2

## Field-level issues

| field | type | n | missing | missing% | by class | unit suffixes | numeric range |
|---|---|---|---|---|---|---|---|
| sample_id | id | 14 | 0 | 0.0 | {} | {} |  |
| group | categorical | 14 | 0 | 0.0 | {} | {} |  |
| pb_mg_l | numeric | 14 | 4 | 28.6 | {"invalid_sentinel": 1, "not_detected": 3} | {"g/L": 1} | 0.0 .. 42.0 |
| cd_value | numeric | 14 | 4 | 28.6 | {"below_detection_limit": 2, "entry_missing": 1, "not_measured": 1} | {} | 0.0 .. 12.0 |
| cd_unit | categorical | 14 | 0 | 0.0 | {} | {} |  |
| ph | numeric | 14 | 1 | 7.1 | {"not_measured": 1} | {} | 6.9 .. 1520.0 |
| recovery_pct | numeric | 14 | 2 | 14.3 | {"entry_missing": 2} | {} | 95.5 .. 101.4 |
| measured_on | date | 14 | 0 | 0.0 | {} | {"-01-05": 2, "/01/05": 2, "-01-06": 1, "-01-07": 2, "-01-08": 1, "/01/2026": 1, "-01-09": 2, "-01-10": 2} | 5.0 .. 46027.0 |

## Duplicate groups (normalized key)

- key={'sample_id': 's-001'} rows=[1, 4]
- key={'sample_id': 's-002'} rows=[2, 5]

Numbers above are computed by scripts/profile.py from the input file; do not edit them by hand.
