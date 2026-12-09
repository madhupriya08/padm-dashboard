USE DATABASE DB_RISK;
USE SCHEMA RISK_SBX;

-- Re-run safe (CREATE TABLE IF NOT EXISTS -- adding this table doesn't touch any existing data).
--
-- Backs discover_segments() in padm/repository/segment.py ("Sync governed segments from source" on
-- the Create Segment tab). Per the user's own decision (over a direct MERGE), every mailfile
-- candidate from VW_PADM_SEGMENT_SOURCE_CANDIDATE is staged here first with a MATCH_STATUS, and
-- only NEW_SEGMENT rows get promoted (insert-only) into DM_PADM_SEGMENT_1. AMBIGUOUS_MATCH and
-- INVALID_DEFINITION rows are never auto-promoted -- they stay here for review (surfaced in an
-- expander on the Create Segment tab after each sync).
--
-- SOURCE_CAMPAIGN_ID / SOURCE_FILE_NAME / SOURCE_ROW_NUMBER are nullable and unused by today's
-- mailfile-driven discover_segments() (which isn't scoped to one campaign or file) -- they're kept
-- so a future file-based or campaign-scoped discovery flow can reuse this same stage/review pattern
-- without a schema change.
CREATE TABLE IF NOT EXISTS DM_PADM_SEGMENT_DISCOVERY_STAGE (
    SEGMENT_DISCOVERY_ID VARCHAR NOT NULL,
    DISCOVERY_BATCH_ID VARCHAR NOT NULL,
    SOURCE_CAMPAIGN_ID VARCHAR,
    SOURCE_FILE_NAME VARCHAR,
    SOURCE_ROW_NUMBER NUMBER,
    SEGMENT_NAME VARCHAR,
    SOURCE_NAME VARCHAR,
    SCORE_TYPE VARCHAR,
    SCORE_MIN NUMBER,
    SCORE_MAX NUMBER,
    PROSPECT_SEGMENT_TYPE VARCHAR,
    ANNUAL_FEE VARCHAR,
    NETWORK VARCHAR,
    MLA_FLAG VARCHAR,
    RESPONSE_MODEL_TYPE VARCHAR,
    RISK_SCORE_TYPE VARCHAR,
    MAIL_REMAIL VARCHAR,
    SEGMENT_KEY VARCHAR,
    NAME_VARIANT_COUNT NUMBER,
    -- NEW_SEGMENT / EXACT_EXISTING_MATCH / AMBIGUOUS_MATCH / INVALID_DEFINITION -- set by a follow-up
    -- UPDATE right after staging, never by the INSERT itself (see discover_segments()).
    MATCH_STATUS VARCHAR,
    MATCH_STATUS_REASON VARCHAR,
    MATCHED_SEGMENT_ID VARCHAR,
    PROMOTED_FLAG BOOLEAN NOT NULL DEFAULT FALSE,
    CREATED_BY VARCHAR NOT NULL DEFAULT CURRENT_USER(),
    CREATED_TS TIMESTAMP_NTZ NOT NULL DEFAULT CURRENT_TIMESTAMP(),
    PRIMARY KEY (SEGMENT_DISCOVERY_ID)
);
