# SQL Validation Queries

Run these against `DB_RISK.RISK_SBX` to check data integrity. None of these modify data — every
query is a read-only `SELECT`. A query returning zero rows means that check passed.

For per-file purpose, dependencies, objects created/altered, and rerun safety, see
`sql/README.md` — it already documents the exact deployment order for all 13 files and is kept
current; this document doesn't duplicate it.

## 1. Duplicate current campaign versions (multiple IS_CURRENT=TRUE for one business key)

```sql
SELECT CAMPAIGN_ID, COUNT(*) AS current_rows
FROM DM_PADM_CAMPAIGN_SOURCE_VERSION
WHERE IS_CURRENT = TRUE
GROUP BY CAMPAIGN_ID
HAVING COUNT(*) > 1;
```

## 2. Duplicate offer rows (same offer snapshotted twice in one source version)

```sql
SELECT CAMPAIGN_ID, CAMPAIGN_SOURCE_VERSION_ID, OFFER_RESERVATION_CODE, COUNT(*)
FROM DM_PADM_CAMPAIGN_OFFER
GROUP BY CAMPAIGN_ID, CAMPAIGN_SOURCE_VERSION_ID, OFFER_RESERVATION_CODE
HAVING COUNT(*) > 1;
```

## 3. Multiple IS_CURRENT=TRUE for one business key, generalized across versioned tables

```sql
SELECT 'DM_PADM_CAMPAIGN_ASSUMPTION_VERSION' AS table_name, CAMPAIGN_ID AS business_key, COUNT(*)
FROM DM_PADM_CAMPAIGN_ASSUMPTION_VERSION WHERE IS_CURRENT = TRUE GROUP BY CAMPAIGN_ID HAVING COUNT(*) > 1
UNION ALL
SELECT 'DM_PADM_SEGMENT_ASSUMPTION_VERSION', CAMPAIGN_ID || '-' || SEGMENT_ID, COUNT(*)
FROM DM_PADM_SEGMENT_ASSUMPTION_VERSION WHERE IS_CURRENT = TRUE
GROUP BY CAMPAIGN_ID, SEGMENT_ID HAVING COUNT(*) > 1
UNION ALL
SELECT 'DM_PADM_PRE_SIGNATURE_DETAIL', CAMPAIGN_ID || '-' || CAMPAIGN_OFFER_ID, COUNT(*)
FROM DM_PADM_PRE_SIGNATURE_DETAIL WHERE IS_CURRENT = TRUE
GROUP BY CAMPAIGN_ID, CAMPAIGN_OFFER_ID HAVING COUNT(*) > 1;
```

## 4. Missing audit user/timestamp (the exact bug this pass fixed)

```sql
-- Should return 0 rows for anything written after this pass's fix (commit fixing EVENT_BY/EVENT_TS)
SELECT * FROM DM_PADM_WORKFLOW_EVENT WHERE EVENT_BY IS NULL OR EVENT_TS IS NULL;

SELECT * FROM DM_PADM_CHANGE_EVENT WHERE CHANGED_BY IS NULL OR CHANGED_AT IS NULL;
```

Any rows returned here that predate this pass's fix are expected (historical, correctly shown as
"Not captured" in the UI, never fabricated) — this query is most useful as a forward-looking
regression check: rerun it after any future write-path change to confirm nothing re-introduces the
same gap.

## 5. Invalid campaign statuses

```sql
SELECT * FROM DM_PADM_CAMPAIGN_1
WHERE STATUS NOT IN ('NEW', 'DRAFT', 'IN_PROGRESS', 'PENDING_APPROVAL', 'APPROVED');
```

## 6. Source-change-pending campaigns (for a quick operational view, not an error check)

```sql
SELECT CAMPAIGN_ID, CAMPAIGN_DISPLAY_NAME, STATUS, SOURCE_LAST_MODIFIED_CHECKED
FROM DM_PADM_CAMPAIGN_1
WHERE SOURCE_CHANGE_PENDING_FLAG = TRUE
ORDER BY SOURCE_LAST_MODIFIED_CHECKED DESC;
```

## 7. Activated campaigns with zero offers (should never happen — activation validates this)

```sql
SELECT C.CAMPAIGN_ID, C.CAMPAIGN_DISPLAY_NAME
FROM DM_PADM_CAMPAIGN_1 AS C
WHERE C.STATUS <> 'NEW'
  AND NOT EXISTS (
    SELECT 1 FROM DM_PADM_CAMPAIGN_OFFER AS O
    WHERE O.CAMPAIGN_ID = C.CAMPAIGN_ID
  );
```

## 8. Pre Signature Page Volume duplication (more than one non-blank Volume per section)

This one is a judgment call, not a hard constraint, since "section" is a UI-time concept (by
segment/description), not a stored column — the practical check is whether a single campaign's
saved `TOTAL_AVAILABLE_VOLUME` values disagree across offers that share the same `ACM_SEGMENT` /
`SEGMENT_DESCRIPTION`, which would mean two different Volumes got saved for what should be one
section:

```sql
SELECT D.CAMPAIGN_ID, O.ACM_SEGMENT, O.SEGMENT_DESCRIPTION, COUNT(DISTINCT D.TOTAL_AVAILABLE_VOLUME)
FROM DM_PADM_PRE_SIGNATURE_DETAIL AS D
JOIN DM_PADM_CAMPAIGN_OFFER AS O ON O.CAMPAIGN_OFFER_ID = D.CAMPAIGN_OFFER_ID
WHERE D.IS_CURRENT = TRUE
GROUP BY D.CAMPAIGN_ID, O.ACM_SEGMENT, O.SEGMENT_DESCRIPTION
HAVING COUNT(DISTINCT D.TOTAL_AVAILABLE_VOLUME) > 1;
```

## 9. Missing or malformed Mail Dates

```sql
SELECT CAMPAIGN_ID, CAMPAIGN_OFFER_ID, SOURCE_MAIL_DATE
FROM DM_PADM_CAMPAIGN_OFFER
WHERE SOURCE_MAIL_DATE IS NULL;
```

## 10. Signature Page row-count reconciliation (live view vs. frozen snapshot)

```sql
SELECT 'live' AS source, COUNT(*) FROM VW_PADM_SIGNATURE_PAGE_LIVE WHERE CAMPAIGN_ID = '<campaign_id>'
UNION ALL
SELECT 'frozen v' || SIGNATURE_VERSION_NUMBER, COUNT(*)
FROM DM_PADM_SIGNATURE_PAGE_2_SNAPSHOT
WHERE CAMPAIGN_ID = '<campaign_id>'
GROUP BY SIGNATURE_VERSION_NUMBER;
```

## 11. Campaign-to-offer grain check (no offer attached to the wrong campaign/source version)

```sql
SELECT O.CAMPAIGN_OFFER_ID
FROM DM_PADM_CAMPAIGN_OFFER AS O
LEFT JOIN DM_PADM_CAMPAIGN_SOURCE_VERSION AS V
       ON V.CAMPAIGN_SOURCE_VERSION_ID = O.CAMPAIGN_SOURCE_VERSION_ID
      AND V.CAMPAIGN_ID = O.CAMPAIGN_ID
WHERE V.CAMPAIGN_SOURCE_VERSION_ID IS NULL;
```

## 12. Orphaned segment allocations (campaign-segment links pointing at a deleted/missing segment)

```sql
SELECT CS.*
FROM DM_PADM_CAMPAIGN_SEGMENT_1 AS CS
LEFT JOIN DM_PADM_SEGMENT_1 AS S ON S.SEGMENT_ID = CS.SEGMENT_ID
WHERE S.SEGMENT_ID IS NULL;
```

## 13. Approved campaign write protection (should return 0 rows — no write-side-effect tables should
have been touched for an APPROVED campaign after its approval timestamp)

```sql
SELECT D.*
FROM DM_PADM_PRE_SIGNATURE_DETAIL AS D
JOIN DM_PADM_CAMPAIGN_1 AS C ON C.CAMPAIGN_ID = D.CAMPAIGN_ID
WHERE C.STATUS = 'APPROVED'
  AND D.CREATED_TS > (
    SELECT MAX(EVENT_TS) FROM DM_PADM_WORKFLOW_EVENT
    WHERE CAMPAIGN_ID = C.CAMPAIGN_ID AND TO_STATUS = 'APPROVED'
  );
```

## 14. Print Vendor IDs not yet in the governed lookup (run after `sql/print_vendor_rule.sql`)

A non-empty result here means real ACM data uses a vendor ID the lookup table doesn't have a name
for yet — those rows show `PRINT_VENDOR` as blank on Signature Page until a row is added to
`DM_PADM_PRINT_VENDOR` with the real name (never guessed).

```sql
SELECT DISTINCT O.PRINT_VENDOR_ID, COUNT(*) AS OFFER_COUNT
FROM DM_PADM_CAMPAIGN_OFFER AS O
LEFT JOIN DM_PADM_PRINT_VENDOR AS PV ON PV.PRINT_VENDOR_ID = O.PRINT_VENDOR_ID AND PV.ACTIVE_FLAG = TRUE
WHERE O.PRINT_VENDOR_ID IS NOT NULL AND PV.PRINT_VENDOR_ID IS NULL
GROUP BY O.PRINT_VENDOR_ID
ORDER BY OFFER_COUNT DESC;
```

## 15. Real per-campaign segment/offer data vs. the one-time demo seed (`fixes.sql`)

`fixes.sql` cross-joined every campaign to every active governed segment once, as a demo
convenience (`INITIALIZATION_METHOD = 'SQL_SEED'`), without creating any real offer allocation
behind those links. This query tells apart a campaign with genuine selection/allocation work from
one that only has that seed — run it before relying on any historical month's segment data for
anything beyond a demo walkthrough:

```sql
SELECT
      C.CAMPAIGN_ID, C.CAMPAIGN_DISPLAY_NAME, C.REPORTING_MONTH, C.CAMPAIGN_TYPE
    , COUNT(DISTINCT CS.SEGMENT_ID) AS LINKED_SEGMENTS
    , COUNT(DISTINCT CASE WHEN CS.INITIALIZATION_METHOD = 'SQL_SEED' THEN CS.SEGMENT_ID END) AS SEEDED_ONLY
    , (SELECT COUNT(*) FROM DM_PADM_SELECTION_SET WHERE CAMPAIGN_ID = C.CAMPAIGN_ID AND IS_CURRENT = TRUE) AS REAL_SELECTIONS
    , (SELECT COUNT(*) FROM DM_PADM_OFFER_SEGMENT_ALLOCATION WHERE CAMPAIGN_ID = C.CAMPAIGN_ID AND IS_CURRENT = TRUE) AS REAL_OFFER_ALLOCATIONS
FROM DM_PADM_CAMPAIGN_1 AS C
LEFT JOIN DM_PADM_CAMPAIGN_SEGMENT_1 AS CS ON CS.CAMPAIGN_ID = C.CAMPAIGN_ID AND CS.IS_CURRENT = TRUE
GROUP BY C.CAMPAIGN_ID, C.CAMPAIGN_DISPLAY_NAME, C.REPORTING_MONTH, C.CAMPAIGN_TYPE
ORDER BY C.REPORTING_MONTH DESC;
```

A campaign where `LINKED_SEGMENTS = SEEDED_ONLY` and `REAL_SELECTIONS = 0` /
`REAL_OFFER_ALLOCATIONS = 0` has no real per-campaign segment work behind it — only the demo seed.
As of this engagement, that's every month through Dec 2026; a real historical backfill for those
months is a separate, still-open item (needs `DESCRIBE TABLE DM_PADM_CAMPAIGN_OFFER` /
`DM_PADM_CAMPAIGN_OFFER_PROFILE` confirmed first — see CLAUDE.md).

## 16. Which CDE pipeline is actually feeding a campaign+segment's grid (dynamic vs. legacy)

`VW_PADM_CDE_GRID_CURRENT` prefers the dynamic CDE Upload (`DM_PADM_SEGMENT_CDE_VALUE`) per
campaign+segment and falls back to the legacy single-segment CSV upload only where the dynamic
upload doesn't usably cover that segment. This shows which source actually won for each pair:

```sql
SELECT
      G.CAMPAIGN_ID, G.SEGMENT_ID
    , CASE WHEN EXISTS (
          SELECT 1 FROM DM_PADM_SEGMENT_CDE_VALUE V
          WHERE V.CAMPAIGN_ID = G.CAMPAIGN_ID AND V.SEGMENT_ID = G.SEGMENT_ID
            AND V.IS_CURRENT = TRUE AND TRY_CAST(V.TIER_VALUE AS NUMBER) IS NOT NULL
      ) THEN 'DYNAMIC (CDE Upload)' ELSE 'LEGACY (per-segment CSV)' END AS SOURCE
    , SUM(G.CDE_VOLUME) AS TOTAL_CDE_VOLUME
FROM VW_PADM_CDE_GRID_CURRENT AS G
GROUP BY G.CAMPAIGN_ID, G.SEGMENT_ID
ORDER BY G.CAMPAIGN_ID, G.SEGMENT_ID;
```

## 17. Segments still missing a `CDE_MATRIX_KEY` (can never route in CDE Upload until fixed)

Should be empty for anything created after this session's auto-assignment fix
(`create_segment()` / `discover_segments()`) — any row here is either a pre-existing segment the
one-time backfill in `cde_dynamic_upload_objects.sql` hasn't been (re-)run against, or a segment
missing the fields the formula needs (`CREDIT_BUREAU_SCORE`/`SCORE_MIN`, `ANNUAL_FEE`, `CRS_SCORE`).

```sql
SELECT SEGMENT_ID, SEGMENT_NAME, SOURCE_NAME, SCORE_MIN, SCORE_MAX, CREDIT_BUREAU_SCORE, ANNUAL_FEE, CRS_SCORE
FROM DM_PADM_SEGMENT_1
WHERE ACTIVE_FLAG = TRUE AND CDE_MATRIX_KEY IS NULL;
```

## 18. Segment natural-key duplicates (run before ever adding a DB-level uniqueness constraint)

The segment master is meant to be one shared row per natural key across all campaigns (Source
Bureau, Score Type, Score Min, Score Max, Prospect Type, Network, MLA, Response Model Type, Risk
Score Type — Annual Fee deliberately excluded, per the user's own decision this engagement). A
non-empty result means two or more `DM_PADM_SEGMENT_1` rows collide on that key and must be
reconciled (merged, or the key widened) before any uniqueness constraint could be added:

```sql
SELECT SOURCE_NAME, SCORE_TYPE, SCORE_MIN, SCORE_MAX, PROSPECT_SEGMENT_TYPE, NETWORK, MLA_FLAG,
       RESPONSE_MODEL_TYPE, RISK_SCORE_TYPE, COUNT(*), LISTAGG(SEGMENT_ID, ', ') AS SEGMENT_IDS
FROM DM_PADM_SEGMENT_1
WHERE ACTIVE_FLAG = TRUE
GROUP BY SOURCE_NAME, SCORE_TYPE, SCORE_MIN, SCORE_MAX, PROSPECT_SEGMENT_TYPE, NETWORK, MLA_FLAG,
         RESPONSE_MODEL_TYPE, RISK_SCORE_TYPE
HAVING COUNT(*) > 1;
```
