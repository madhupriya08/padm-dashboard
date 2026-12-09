# tests/ — automated edge-case tests

Runs standalone, no Snowflake connection, no Streamlit app running. These cover every pure-logic
function in the codebase (formulas, validation, matrix sorting/coloring, volume/percent parsing,
CDE workbook parsing/classification) with edge cases: empty inputs, zero/negative/missing values,
malformed text, duplicate/ambiguous data, and known-tricky rounding.

What this does **not** cover: anything that requires a live Snowflake session (saves, activation,
Reprocess, the actual CDE Upload Activate step, status transitions). Those are covered by
`docs/TEST_CHECKLIST.md` instead — run that manually in Snowsight.

## Run it

```bash
cd padm_delivery
pip install -r requirements.txt -r tests/requirements-test.txt
python3 -m pytest tests/ -v
```

Expect ~120 tests, all passing, in well under a second — there's no I/O.

## What's in each file

| File | Covers |
|------|--------|
| `test_formulas.py` | `padm/formulas.py` — the calculation chain (EMS, NRR, unwind, CPA, booking cost), safe division by zero, SQL-style rounding, pivot-grid totals. |
| `test_validation.py` | `padm/validation.py` — percent/currency display conversion round-trips, decimal/min/max/negative rules, the "exact governed score range only" rule, Selection % bounds (0-100). |
| `test_matrix.py` | `padm/matrix.py` — the Matrix Creation Tool's segment sort order, unknown-segment fallback, section grouping for color-coded blocks. |
| `test_ui_helpers.py` | `padm/ui.py` — Volume/Percent shorthand parsing (160k/2.7mm/$165,000), the segment color-coding priority chain, source-change labeling, offer→segment collapsing. |
| `test_db.py` | `padm/db.py` — named-placeholder SQL binding, `ProcedureError` raised on an `ERROR:`-prefixed result. |
| `test_cde_bulk_parsing.py` | `padm/repository/cde_bulk.py` — sheet classification (DATA vs. MATRIX vs. IGNORED) against real in-memory `.xlsx` workbooks, row rejection (missing score, bad Times Mailed, negative count, duplicate rows), tab-reference route matching (exact/prefix/ambiguous/unmatched), a corrupt file. |
| `test_segment_key.py` | `padm/repository/segment.py` — the segment natural-key formula: missing-field default, case-insensitivity, null-safety, and that different score bounds produce different keys. |

Several of these are regression tests for real bugs found and fixed during this engagement's code
audit (e.g. garbage Times Mailed values no longer pass through silently; the segment key's default
for a missing Prospect Type now matches the SQL side exactly) — keep them passing on any future
change to those files.
