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
