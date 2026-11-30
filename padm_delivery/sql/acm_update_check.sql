-- Idempotent -- safe to re-run (CREATE OR REPLACE TASK). The MERGE itself is also safe to run
-- standalone, any time, outside the task's own schedule.
USE DATABASE DB_RISK;
USE SCHEMA RISK_SBX;

-- Daily check: has ACM's LAST_MODIFIED_DATE moved past what we last saw, for any campaign that's
-- been activated (NEW has no snapshot yet to compare against, so it's excluded; everything else,
-- Approved included, can be reopened via Reprocess on the Campaign Creation tab)? If so, flag
-- SOURCE_CHANGE_PENDING_FLAG -- the same flag Campaign Creation's header already shows a warning
-- banner for -- and advance the watermark so tomorrow's check compares against today's latest, not
-- today's.
CREATE OR REPLACE TASK TASK_PADM_CHECK_ACM_UPDATES
    WAREHOUSE = RISK_XS
    SCHEDULE = 'USING CRON 0 7 * * * America/Los_Angeles'
AS
MERGE INTO DM_PADM_CAMPAIGN_1 AS T
USING (
    -- Same mandatory ACM filters as VW_PADM_ACM_OFFER_SOURCE (program code not starting with W,
    -- reservation code <= 6 chars, channel = Mail, offer status = Active, not removed) --
    -- queries the raw table directly rather than that view, so this file doesn't depend on it.
    SELECT
        DATE_TRUNC('MONTH', O.CAMPAIGN_GROUP_MAIL_DATE)::DATE AS REPORTING_MONTH,
        CASE WHEN UPPER(TRIM(O.CAMPAIGN_GROUP_CODE)) = 'PADM' THEN 'MAIN' ELSE 'REMAIL' END AS CAMPAIGN_TYPE,
        MAX(O.LAST_MODIFIED_DATE) AS LATEST_MODIFIED
    FROM CSTONE_BIZ.REFERENCE.T_ACM_CAMPAIGN_OFFERS AS O
    WHERE O.CAMPAIGN_GROUP_MAIL_DATE IS NOT NULL
      AND UPPER(TRIM(O.CAMPAIGN_TYPE_CHANNEL_TYPE)) = 'MAIL'
      AND UPPER(TRIM(O.CAMPAIGN_OFFER_STATUS)) IN ('ACTIVE', 'WORKING')
      AND COALESCE(O.CAMPAIGN_OFFER_REMOVED_FLAG, FALSE) = FALSE
      AND O.CAMPAIGN_IDENTIFICATION_CODE IS NOT NULL
      AND UPPER(TRIM(O.CAMPAIGN_GROUP_CODE)) IN ('PADM', 'MAP', 'PAREMAIL')
      AND UPPER(TRIM(O.PROGRAM_CODE)) NOT LIKE 'W%'
      AND LENGTH(TRIM(O.CAMPAIGN_OFFER_RESERVATION_CODE)) <= 6
    GROUP BY 1, 2
) AS S
    ON T.REPORTING_MONTH = S.REPORTING_MONTH AND T.CAMPAIGN_TYPE = S.CAMPAIGN_TYPE
WHEN MATCHED AND T.STATUS <> 'NEW' THEN UPDATE SET
    T.SOURCE_CHANGE_PENDING_FLAG = IFF(
        S.LATEST_MODIFIED > COALESCE(T.SOURCE_LAST_MODIFIED_CHECKED, '1900-01-01'::TIMESTAMP_NTZ),
        TRUE, T.SOURCE_CHANGE_PENDING_FLAG
    ),
    T.SOURCE_LAST_MODIFIED_CHECKED = S.LATEST_MODIFIED;

-- Tasks are created SUSPENDED -- this turns it on.
ALTER TASK TASK_PADM_CHECK_ACM_UPDATES RESUME;

-- Run it right now, without waiting for 7am (useful to test it the first time):
-- EXECUTE TASK TASK_PADM_CHECK_ACM_UPDATES;

-- Confirm it's enabled and see recent runs:
-- SHOW TASKS LIKE 'TASK_PADM_CHECK_ACM_UPDATES';
-- SELECT * FROM TABLE(INFORMATION_SCHEMA.TASK_HISTORY(TASK_NAME => 'TASK_PADM_CHECK_ACM_UPDATES'))
--   ORDER BY SCHEDULED_TIME DESC LIMIT 10;

-- If RISK_XS is ever too busy/slow for this, switch it to a Small warehouse with:
-- ALTER TASK TASK_PADM_CHECK_ACM_UPDATES SUSPEND;
-- ALTER TASK TASK_PADM_CHECK_ACM_UPDATES SET WAREHOUSE = <your Small warehouse's name>;
-- ALTER TASK TASK_PADM_CHECK_ACM_UPDATES RESUME;
