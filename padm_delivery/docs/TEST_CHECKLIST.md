# Test Checklist — Run Live Before the Demo

This session has no live Snowflake access, so none of these 25 steps have been executed against
the real database. Run through this checklist yourself in Snowsight and record pass/fail plus any
exact defect text — don't skip straight to the demo without it.

| # | Step | Pass/Fail | Notes |
|---|------|-----------|-------|
| 1 | Open dashboard as an authorized user. | | |
| 2 | Filter existing campaigns — try all 6 filters (year, month, type, status, source-change status, name search) individually and combined, then Reset filters. | | |
| 3 | Create a campaign. | | |
| 4 | Activate the campaign. | | |
| 5 | Confirm source offers were captured. | | |
| 6 | Confirm status badge and source-change badge both show correctly and independently. | | |
| 7 | Run the real "Check for ACM Source Updates" button. | | |
| 8 | Demonstrate a source-change-pending result safely — real check first, demo-only control (Demo tools expander) only if the real check found nothing. | | |
| 9 | Reprocess. | | |
| 10 | Confirm carried-forward Pre Signature inputs (by reservation code) survived the reprocess. | | |
| 11 | Open Pre Signature Page. | | |
| 12 | Confirm Mail Date formatting — must read `YYYY-MM-DD`, never `[object Object]`. | | |
| 13 | Confirm Volume appears only on the first row of each color-coded section. | | |
| 14 | Save Quantity and Owner/Approver changes. | | |
| 15 | Reload the page and confirm the saved values persisted. | | |
| 16 | Expand and collapse the Pre Sig tables (both Main and Remail). | | |
| 17 | Open Signature Page. | | |
| 18 | Confirm row-count and field values reconcile with what Pre Signature Page and the ACM snapshot show. | | |
| 19 | Test CPP input and its fallback-to-calculated behavior. | | |
| 20 | Expand and collapse the Signature Page grid. | | |
| 21 | Export to Excel — confirm numeric columns are real numeric cells, not text. | | |
| 22 | Verify audit entries contain real Changed At / Changed By (Change audit) and Event By / Ts (Workflow history) — this was the None bug fixed this pass. | | |
| 23 | Test stale-session detection using two separate sessions — **not applicable yet**, the concurrency check is deferred (see `docs/CONCURRENCY_DESIGN.md`). Mark N/A, don't fail this step. | N/A | Deferred by design |
| 24 | Verify downstream pages (Create Segment, Assumptions and CDE Upload, Population Description, Segment Viewer, Signature Page 2) still open and existing behavior has not regressed. | | |
| 25 | Record pass/fail results and exact defects above, then report back before the demo if anything failed. | | |
