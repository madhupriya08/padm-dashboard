USE DATABASE DB_RISK;
USE SCHEMA RISK_SBX;

-- Re-run safe: deactivates any existing LIFT rows (sets ACTIVE_FLAG = FALSE, VALID_TO = today)
-- before reinserting, so running this twice just re-seeds the same 15 rows rather than
-- duplicating them. DM_PADM_SCORE_RANGE_RULE_1 itself already exists (created directly in
-- Snowsight) -- this file only adds the LIFT score-type rows and the view on top of it.

UPDATE DM_PADM_SCORE_RANGE_RULE_1
SET ACTIVE_FLAG = FALSE, VALID_TO = CURRENT_DATE()
WHERE UPPER(SCORE_TYPE) = 'LIFT' AND ACTIVE_FLAG = TRUE;

INSERT INTO DM_PADM_SCORE_RANGE_RULE_1 (
    SCORE_RANGE_RULE_ID, SCORE_TYPE, SCORE_RANGE_CODE, SCORE_MIN, SCORE_MAX,
    DISPLAY_SEQUENCE, ACTIVE_FLAG, VALID_FROM, VALID_TO
)
SELECT UUID_STRING(), 'LIFT', COLUMN1, COLUMN2, COLUMN3, COLUMN4, TRUE, CURRENT_DATE(), NULL
FROM VALUES
    ('566-585', 566, 585, 1),
    ('586-601', 586, 601, 2),
    ('602',     602, 602, 3),
    ('603-610', 603, 610, 4),
    ('611-620', 611, 620, 5),
    ('621-630', 621, 630, 6),
    ('631-640', 631, 640, 7),
    ('641-651', 641, 651, 8),
    ('652-662', 652, 662, 9),
    ('663-676', 663, 676, 10),
    ('677-692', 677, 692, 11),
    ('693-702', 693, 702, 12),
    ('703-708', 703, 708, 13),
    ('709-729', 709, 729, 14),
    ('730-806', 730, 806, 15);

-- TIER_VALUE = SCORE_MIN for every range except SCORE_MIN = 652, where the governed tier
-- value is 651 (confirmed from the source SQL -- not a transcription guess).
CREATE OR REPLACE VIEW VW_PADM_LIFT_TIER_RULE_CURRENT AS
SELECT
    SCORE_RANGE_RULE_ID,
    SCORE_TYPE,
    SCORE_RANGE_CODE,
    SCORE_MIN,
    SCORE_MAX,
    CASE SCORE_MIN WHEN 652 THEN 651 ELSE SCORE_MIN END AS TIER_VALUE,
    DISPLAY_SEQUENCE
FROM DM_PADM_SCORE_RANGE_RULE_1
WHERE UPPER(SCORE_TYPE) = 'LIFT' AND ACTIVE_FLAG = TRUE
  AND CURRENT_DATE() >= VALID_FROM
  AND (VALID_TO IS NULL OR CURRENT_DATE() < VALID_TO);
