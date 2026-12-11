# Data quality report (pre-cleaning profile)

- Input: `examples/sample2-input.csv` (150 bytes)
- Encoding detected: utf-8-sig; delimiter: ','
- Rows: 5; columns: 5
- Key fields: ['id']
- Duplicate groups on key: 0

## Warnings
- ALL-MISSING COLUMN: empty_col

## Field-level issues

| field | type | n | missing | missing% | by class | unit suffixes | numeric range |
|---|---|---|---|---|---|---|---|
| id | categorical | 5 | 1 | 20.0 | {"entry_missing": 1} | {} |  |
| conc | categorical | 5 | 1 | 20.0 | {"invalid_sentinel": 1} | {} | 3.3 .. 7.1 |
| conc_unit | categorical | 5 | 0 | 0.0 | {} | {} |  |
| note | categorical | 5 | 0 | 0.0 | {} | {} |  |
| empty_col | unknown(all-missing) | 5 | 5 | 100.0 | {"entry_missing": 5} | {} |  |

## Duplicate groups (normalized key)

- none found (or no key declared)

Numbers above are computed by scripts/profile.py from the input file; do not edit them by hand.
