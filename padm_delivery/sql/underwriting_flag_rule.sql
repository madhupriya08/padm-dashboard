USE DATABASE DB_RISK;
USE SCHEMA RISK_SBX;

-- Re-run safe for the table/view DDL below. The seed data is NOT included in this file.
--
-- The background extraction pass that recovered this DDL from your uploaded PDFs found the
-- table and view definitions, plus roughly 630+ literal seed rows visible across many
-- screenshots (rule sequence IDs ran from 3 past 637, with one row as high as 813 -- consistent
-- with CLAUDE.md's "~800 rows" expectation). It did NOT retype all ~800 rows by hand from a
-- screenshot -- per this project's own rule, lookup data that dense doesn't get transcribed from
-- an image; it has to come from a real export/unload or pasted text. Sample rows actually seen,
-- just to confirm the shape (NOT a seed -- do not load these 3 rows as if they were complete):
--   (3,   'BX31', 'NASCAR',     '550-639', '400+', 'D')
--   (60,  'ML16',  'CORE',      '601-639', '400+', 'D')
--   (813, 'XH21',  'NEAR PRIME','640-730', '620+', 'D')
--
-- Important: VANTAGE_RANGE is stored as a literal pre-banded string in this data (e.g.
-- '550-639', 'VS4 601-639', 'TU REMAIL'), not a raw numeric score -- so the banding rule
-- CLAUDE.md flags as a blocker is already embedded in the seed data as part of the lookup key,
-- not a separate derivation you need to write. Once you export/paste the full ~800-row set,
-- load it with the same DELETE + INSERT ... SELECT column1..column6 FROM VALUES (...) pattern
-- used elsewhere in this codebase, then Underwriting Flag automation (CLAUDE.md section 5) is
-- unblocked on both fronts at once.

CREATE TABLE IF NOT EXISTS DM_PADM_UNDERWRITING_FLAG_RULE (
    RULE_SEQUENCE NUMBER(10,0) NOT NULL,
    PROGRAM_PREFIX VARCHAR(4) NOT NULL,
    SEGMENT_NAME VARCHAR NOT NULL,
    VANTAGE_RANGE VARCHAR NOT NULL,
    CRS_POST_SCREEN VARCHAR(4) NOT NULL,
    UNDERWRITING_FLAG VARCHAR NOT NULL,
    ACTIVE_FLAG BOOLEAN NOT NULL DEFAULT TRUE,
    CREATED_BY VARCHAR NOT NULL DEFAULT CURRENT_USER(),
    CREATED_TS TIMESTAMP_NTZ NOT NULL DEFAULT CURRENT_TIMESTAMP(),
    PRIMARY KEY (RULE_SEQUENCE)
);

CREATE OR REPLACE VIEW VW_PADM_UNDERWRITING_FLAG_RULE_CURRENT AS
SELECT PROGRAM_PREFIX, SEGMENT_NAME, VANTAGE_RANGE, CRS_POST_SCREEN, UNDERWRITING_FLAG
FROM DM_PADM_UNDERWRITING_FLAG_RULE
WHERE ACTIVE_FLAG = TRUE
QUALIFY ROW_NUMBER() OVER (
    PARTITION BY PROGRAM_PREFIX, SEGMENT_NAME, VANTAGE_RANGE, CRS_POST_SCREEN
    ORDER BY RULE_SEQUENCE
) = 1;
