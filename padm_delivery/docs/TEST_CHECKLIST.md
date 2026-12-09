# Test Checklist — Run Live Before the Demo

Two layers of testing here, and they cover different things:

- **Automated** (`tests/`, pytest): pure logic only — formulas, validation rules, parsing, sheet
  classification. No Snowflake needed. Run `python3 -m pytest tests/ -v` from `padm_delivery/` —
  see `tests/README.md`. All ~120 tests must pass before you trust anything below.
- **Manual** (this file): everything that actually writes to or reads from Snowflake. This session
  has no live Snowflake access, so none of these steps have been executed against the real
  database — run through them yourself in Snowsight/the deployed app and record pass/fail plus any
  exact defect text. Don't skip straight to the demo without it.

## Campaign

| # | Step | Pass/Fail | Notes |
|---|------|-----------|-------|
| 1 | Open the dashboard as an authorized user. | | |
| 2 | Filter campaigns — try all 6 filters individually and combined, then Reset filters. | | |
| 3 | Create a campaign (Main + Remail + Multiple Account together). | | |
| 4 | Activate it — confirm ACM offers were captured. | | |
| 5 | Confirm Status badge and Source Status badge show correctly and independently. | | |
| 6 | Run the real "Check for ACM Source Updates" button. | | |
| 7 | Edge case: Activate a campaign whose ACM candidate has zero offers — confirm it still creates a placeholder campaign rather than failing. | | |
| 8 | Reprocess an activated campaign. Confirm carried-forward Pre Signature inputs (by reservation code) and segment allocations survived. | | |
| 9 | Edge case: Reprocess a campaign already in APPROVED status — confirm it's allowed and resets to DRAFT (the one way an approved campaign can change). | | |
| 10 | Bulk-activate 2+ NEW campaigns at once via the multiselect. | | |
| 11 | Bulk-reprocess 2+ flagged campaigns at once. | | |

## Pre Signature Page

| # | Step | Pass/Fail | Notes |
|---|------|-----------|-------|
| 12 | Open Pre Signature Page — confirm Main/Remail/Multiple Account show as one combined table with a Campaign Type column. | | |
| 13 | Save a Quantity as a plain number, then as `K`/`MM` shorthand, then as a `%` value — confirm each displays correctly after reload. | | |
| 14 | Edge case: save Quantity as `0` — confirm it's saved as a real zero, not treated as blank/cleared. | | |
| 15 | Edge case: try to edit the grid on an APPROVED (locked) campaign — confirm it's genuinely read-only now (tonight's fix). | | |
| 16 | Confirm Volume appears only on the first row of each color-coded section. | | |
| 17 | Reload the page and confirm saved values persisted. | | |
| 18 | Open "Change audit" — confirm one entry per Save click, with real Changed At / Changed By. | | |

## Signature Page

| # | Step | Pass/Fail | Notes |
|---|------|-----------|-------|
| 19 | Open Signature Page for a campaign with segments. Expand "CPP (manual input, per segment)". | | |
| 20 | Enter a CPP override for one segment, save — confirm it now shows on that segment's row(s) instead of the calculated value. | | |
| 21 | Clear the same override (blank + save) — confirm it falls back to the calculated CPP again. | | |
| 22 | Edge case: a campaign with a real Total Quantity of exactly 0 — confirm the metric shows `0`, not "pending" (tonight's fix). | | |
| 23 | Export to Excel — confirm numeric columns are real numeric cells, not text. | | |

## Create Segment

| # | Step | Pass/Fail | Notes |
|---|------|-----------|-------|
| 24 | Create a brand-new segment — confirm it gets a `CDE_MATRIX_KEY` automatically (check via Segment Viewer's CDE section or a direct query). | | |
| 25 | Try to create a segment with the exact same natural key as an existing one — confirm it's rejected/reused, not duplicated. | | |
| 26 | Expand "Carry forward last campaign's segments" for a campaign whose predecessor had real selections — confirm the offer multiselect is pre-selected by matching Reservation Code, and you can add/remove before confirming. | | |
| 27 | Expand "Reuse an existing governed segment" and reuse one via "Reuse ALL" — confirm it lands on the current campaign with its offers. | | |
| 28 | Click "Sync governed segments from source" — confirm new segments are staged and promoted, and any ambiguous/invalid rows show in the review expander instead of silently promoting. | | |

## Assumptions and CDE Upload

| # | Step | Pass/Fail | Notes |
|---|------|-----------|-------|
| 29 | Confirm Unit Cost is the only editable field in the campaign-level assumptions section (CPP/NBR/Unwind Rate are not there). | | |
| 30 | Upload a real CDE workbook — confirm sheets are classified correctly as DATA/MATRIX/IGNORED by content. | | |
| 31 | Edge case: upload a workbook with a sheet that has neither shape — confirm it's classified IGNORED, not misread as DATA or MATRIX. | | |
| 32 | Edge case: a Data sheet row with a non-numeric Times Mailed value — confirm the row is rejected with a clear reason (tonight's fix: previously passed through silently). | | |
| 33 | Check "Segment route readiness" — confirm a segment with no `CDE_MATRIX_KEY` shows NO_MATRIX_KEY and does **not** block Activate for the other, properly-routed segments (tonight's fix). | | |
| 34 | Activate the batch once every eligible segment reads ROUTED — confirm zero rejected rows is enforced. | | |
| 35 | Edge case: try to upload the exact same file twice for the same reporting month — confirm it's rejected as a duplicate. | | |

## Segment Viewer

| # | Step | Pass/Fail | Notes |
|---|------|-----------|-------|
| 36 | Open Segment Viewer for a segment with an activated CDE Upload batch — confirm the CDE section shows the real uploaded values (Score Band, Times Mailed, Response Model Tier, CRS, Volume, CDE Version, Source). | | |
| 37 | Confirm the Selection % grid and the calculated grids below it (Marketing Cost, CPA, Boards, Unwinds) populate from that same upload, with no second manual CSV needed (tonight's fix — this previously required the old single-segment CSV upload for every segment). | | |
| 38 | For a segment the dynamic upload doesn't cover, confirm the page falls back cleanly to the legacy single-segment CSV upload instead of showing nothing. | | |
| 39 | Edit a Selection %, save, and confirm the calculated grids update immediately. | | |
| 40 | Open "Selection audit log" — confirm one row per save action. | | |

## Cross-cutting

| # | Step | Pass/Fail | Notes |
|---|------|-----------|-------|
| 41 | Verify audit entries throughout (Change audit, Workflow history, Selection audit log) contain real values, never `None`/blank where a real user/timestamp should be. | | |
| 42 | Test stale-session detection using two separate browser sessions — **N/A, deferred by design** (see `docs/CONCURRENCY_DESIGN.md`). Mark N/A, don't fail this step. | N/A | Deferred by design |
| 43 | Confirm Signature Page 2 and Population Description still open without error (not otherwise covered by this pass's changes). | | |
| 44 | Record every pass/fail result and exact defect text above, then report back before the demo if anything failed. | | |
