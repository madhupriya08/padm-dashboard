# sql/ — folder guide

13 files against `DB_RISK.RISK_SBX`, plus one optional file outside the run order (see below).
**Run the 13 in the order below, not alphabetically** — these names don't sort into run order.
Each file is self-contained (its own `USE DATABASE`/`USE SCHEMA`) and says at the top whether it's
safe to re-run or run-once only.

| Run order | File | What it does | Re-run safe? |
|---|------|---------------|---------------|
| 1 | `cleanup.sql` | Drops unused legacy NRR/Unwind scaffolding; migrates campaign STATUS to the current vocabulary. | Yes |
| 2 | `schema_alters.sql` | Adds new columns to assumption version, segment, campaign/offer-segment junction, and Signature Page 2 snapshot tables; adds `SEGMENT_KEY` / `CAMPAIGN_SEGMENT_KEY` and the segment natural-key constraint. | Yes |
| 3 | `reference_and_lookup_tables.sql` | Creates + seeds `DM_PADM_ASSUMPTION_DEFINITION` and `DM_PADM_PROSPECT_TYPE_RULE`; creates `DM_PADM_DASHBOARD_ACCESS` (empty) and `DM_PADM_MAILFILE_CELL`. | Yes |
| 4 | `views_assumptions.sql` | Campaign/segment "current assumption" views + the effective-assumption view. | Yes |
| 5 | `views_campaign_offer_and_acm_source.sql` | Current campaign offer view, CDE grid, selection view, ACM campaign-candidate and offer-source views (the mandatory-filter source for Campaign Creation / Pre Signature Page). | Yes |
| 6 | `ems_rate_table_and_segment_calculation_view.sql` | `DM_PADM_EMS_RATE_VERSION` table + the segment-level calculation view (quantity, CPA, booking cost, unwinds). | Yes |
| 7 | `views_signature_page.sql` | Signature Page's two main views (`VW_PADM_SIGNATURE_PAGE_ALL`, `VW_PADM_SIGNATURE_PAGE_LIVE`) and the 60-day dropdown-source view. | Yes |
| 8 | `segment_source_candidate_view.sql` | `VW_PADM_SEGMENT_SOURCE_CANDIDATE`: candidate segments derived from the raw Experian/TransUnion/MAP mailfile tables. | Yes |
| 9 | `fixes.sql` | CPP assumption-level fix; seeds `DM_PADM_SEGMENT_1` from the governed candidate pool; links every campaign to every active segment. | **No — run once** |
| 10 | `pre_signature_detail_table.sql` | `DM_PADM_PRE_SIGNATURE_DETAIL` table (Pre Signature Page's 3 tracking fields). | Yes |
| 11 | `dashboard_access.sql` | Seeds the people allowed to open the dashboard into `DM_PADM_DASHBOARD_ACCESS`. | **No — run once** |
| 12 | `segment_and_assumption_history.sql` | One-time 2026 historical backfill of mailfile cells and campaign CPP assumptions. | **No — run once** |
| 13 | `acm_update_check.sql` | Creates (and resumes) a daily Snowflake Task that checks ACM's `LAST_MODIFIED_DATE` for every activated campaign (any status, Approved included) and flags `SOURCE_CHANGE_PENDING_FLAG` if new data has landed since the last check. Runs 7am America/Los_Angeles on warehouse `RISK_XS`. Optional -- only needed once, to turn the daily check on. If stored procedures/Tasks can't go to prod, use `scripts/check_acm_updates.py` on an external scheduler instead -- same MERGE, same effect. Once flagged, use Reprocess on the Campaign Creation tab to pull in the new data (`padm/repository/campaign.py`'s `reprocess_campaign()`). | Yes (re-running just recreates the same task) |

**Not part of the run order, optional:** `drop_unused_procedures.sql` — all 8 PADM stored
procedures have been converted to direct Python/SQL (see
`padm_delivery/docs/PADM_ARCHITECTURE_REFERENCE.md`, section 5, for which function each one
became); nothing calls any of them anymore. Their `CREATE OR REPLACE PROCEDURE` source used to
live in this folder as `procedures.sql` — it's been removed (still in git history if you ever need
to see the original) since it's dead weight in the deploy set. Run `drop_unused_procedures.sql`
whenever you're ready to actually drop them from `DB_RISK.RISK_SBX`; there's no rush, an unused
procedure costs nothing sitting there.

Superseded and removed from this folder (no longer needed): the old `deploy.sql`, `tables.sql`,
`views.sql`, an earlier `procedures.sql` (a different, now-deleted file — not the one just removed
above, which happened to share its name), `others.sql`, `incomplete.sql`, and an earlier
`backfill_2026_segments_and_assumptions.sql`. Everything in them that was actually live made it
into the files above, reorganized and with trimmed comments; nothing was dropped (verified by
diffing the old scripts against the new files with comments stripped — identical).

## Later additions (run whenever you're ready for each feature; no fixed order among these 4)

These were pulled verbatim from DDL the user had already supplied in uploaded screenshot PDFs
(`New_sql_additions_1.pdf`, `New_sql_changes_3.pdf`, `New_sql_change_2.pdf`) and added here once
located — not part of the original 13-file deploy sequence above.

| File | What it does | Re-run safe? |
|------|---------------|---------------|
| `score_range_lift_tier.sql` | Seeds the 15 LIFT score ranges into `DM_PADM_SCORE_RANGE_RULE_1` (which already exists) and adds `VW_PADM_LIFT_TIER_RULE_CURRENT` (`TIER_VALUE` = `SCORE_MIN`, except 652 → 651). | Yes |
| `acm_refresh_history.sql` | `DM_PADM_ACM_REFRESH` / `DM_PADM_ACM_REFRESH_CHANGE` (per-Reprocess-run history, with row-level OFFER_ADDED/REMOVED/COLUMN_CHANGED detail) + `VW_PADM_ACM_REFRESH_LATEST`. | Yes |
| `underwriting_flag_rule.sql` | `DM_PADM_UNDERWRITING_FLAG_RULE` table + `VW_PADM_UNDERWRITING_FLAG_RULE_CURRENT` view. **Structure only — the ~800-row seed data was not transcribed from screenshots and still needs to come from a real export.** | Yes (table/view DDL only) |
| `cde_dynamic_upload_objects.sql` | The 9 new dynamic CDE upload staging/current objects (spec tabs 19-25), plus the `DM_PADM_SEGMENT_1.CDE_MATRIX_KEY` column/backfill and 4 new columns on `DM_PADM_CDE_UPLOAD_BATCH` tying a batch to a campaign/assumption version. Creates objects only — no upload/parse/pivot logic yet (still blocked on a real sample file, see CLAUDE.md section 5). | Yes |
| `segment_discovery_staging.sql` | `DM_PADM_SEGMENT_DISCOVERY_STAGE` — the staging table `discover_segments()` (`padm/repository/segment.py`) now stages every mailfile candidate into before promoting only `NEW_SEGMENT`-status rows into `DM_PADM_SEGMENT_1`, replacing the old direct `MERGE`. `AMBIGUOUS_MATCH`/`INVALID_DEFINITION` rows are never auto-promoted and surface in a review expander on the Create Segment tab. | Yes |

Full detail, kept up to date as a living doc: the Functional Specification doc —
https://claude.ai/artifact/EYMdLmed3ceKpaKrQUxuc4
