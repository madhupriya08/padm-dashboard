USE DATABASE DB_RISK;
USE SCHEMA RISK_SBX;

-- Re-run safe. Replaces the hardcoded `CASE PRINT_VENDOR_ID WHEN 4 THEN 'ICS' ...` in
-- sql/views_signature_page.sql with a governed lookup table, so a vendor ID not yet seen shows up
-- as a visible gap (NULL, and in the validation query below) instead of silently needing a code
-- change every time ACM introduces a new vendor.
--
-- The 4 seed rows below are not new data -- they are exactly the 4 mappings that were already
-- hardcoded inline in views_signature_page.sql (PRINT_VENDOR_ID 4/3/8/10 -> ICS/RRD/WIL/ALI).
-- Moving them here is a structural change, not a guess. Any OTHER vendor ID that exists in real
-- ACM data is still unknown -- see docs/SQL_VALIDATION_QUERIES.md query 14 to find them; add rows
-- here once the user confirms the real names, never guessed.

CREATE TABLE IF NOT EXISTS DM_PADM_PRINT_VENDOR (
    PRINT_VENDOR_ID NUMBER(10,0) NOT NULL,
    PRINT_VENDOR_NAME VARCHAR NOT NULL,
    ACTIVE_FLAG BOOLEAN NOT NULL DEFAULT TRUE,
    CREATED_BY VARCHAR NOT NULL DEFAULT CURRENT_USER(),
    CREATED_TS TIMESTAMP_NTZ NOT NULL DEFAULT CURRENT_TIMESTAMP(),
    PRIMARY KEY (PRINT_VENDOR_ID)
);

MERGE INTO DM_PADM_PRINT_VENDOR AS T
USING (
    SELECT * FROM VALUES
        (4,  'ICS'),
        (3,  'RRD'),
        (8,  'WIL'),
        (10, 'ALI')
    AS V(PRINT_VENDOR_ID, PRINT_VENDOR_NAME)
) AS S
ON T.PRINT_VENDOR_ID = S.PRINT_VENDOR_ID
WHEN NOT MATCHED THEN
    INSERT (PRINT_VENDOR_ID, PRINT_VENDOR_NAME) VALUES (S.PRINT_VENDOR_ID, S.PRINT_VENDOR_NAME);

CREATE OR REPLACE VIEW VW_PADM_PRINT_VENDOR_CURRENT AS
SELECT PRINT_VENDOR_ID, PRINT_VENDOR_NAME
FROM DM_PADM_PRINT_VENDOR
WHERE ACTIVE_FLAG = TRUE;
