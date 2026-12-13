# Changelog

## v1.0.1 — 2026-12-12 (pre-submission audit)
- `assemble_result.py`: `output_contract` parsing now handles every
  shape (list, `{fields: [...]}`, `{fields: {...}}`, plain dict,
  `[{name: ...}]`); previously `{fields: [...]}` silently yielded no
  contract fields. Re-ran both examples: consistency PASS 10/10 each.

## v1.0 — 2026-12-11
- Initial release for Bohrium Period 2 `challenge-a0e888fa`.
- Pipeline: profile → rules (dictionary/workorder-derived) → clean →
  consistency-verify → assemble result. Stdlib-only Python ≥3.9.
- Missing-value classification (6 classes, true zero preserved),
  mechanical refusal of unauthorized imputation, physical-bound +
  IQR/MAD-conjunction outlier flagging with reason codes, primary-key
  deduplication with exact-duplicate vs key-conflict distinction and
  quarantine, reversible unit conversion (cell suffix / unit column /
  declared source), fixed-map mojibake repair, mean±SD split, range
  preservation, full change log, independent consistency recount.
- Two author-made examples with real run outputs (main + edge cases),
  both consistency PASS.
