-- Optional, run whenever you're ready -- not part of the normal deploy sequence.
--
-- All 8 PADM stored procedures have been converted to direct Python/SQL in
-- padm/repository/ (see padm_delivery/docs/PADM_ARCHITECTURE_REFERENCE.md, section 5, for the
-- exact function each one became). Nothing in the app calls any of these anymore. Their
-- CREATE OR REPLACE PROCEDURE source has been removed from this sql/ folder -- it's still in
-- git history (sql/procedures.sql, before it was deleted) if you ever need to see the original.
--
-- This script actually drops them from DB_RISK.RISK_SBX. Run it once you're confident you won't
-- need to roll back to the procedure-based versions. If you'd rather keep them around a while
-- longer as a safety net, that's fine too -- an unused procedure costs nothing sitting there.

USE DATABASE DB_RISK;
USE SCHEMA RISK_SBX;

DROP PROCEDURE IF EXISTS SP_PADM_ACTIVATE_CAMPAIGN(VARCHAR, VARCHAR);
DROP PROCEDURE IF EXISTS SP_PADM_SAVE_CAMPAIGN_ASSUMPTION(VARCHAR, NUMBER(18,6), NUMBER(18,4), NUMBER(18,8), NUMBER(18,8), NUMBER(10,0), VARCHAR);
DROP PROCEDURE IF EXISTS SP_PADM_SAVE_SEGMENT_ASSUMPTION(VARCHAR, VARCHAR, NUMBER(18,6), NUMBER(18,4), NUMBER(18,8), NUMBER(18,8), NUMBER(18,8), NUMBER(18,8), NUMBER(18,8), NUMBER(10,0), VARCHAR);
DROP PROCEDURE IF EXISTS SP_PADM_SAVE_SELECTION_SET(VARCHAR, VARCHAR, VARCHAR);
DROP PROCEDURE IF EXISTS SP_PADM_ACTIVATE_CDE_VERSION(VARCHAR, VARCHAR);
DROP PROCEDURE IF EXISTS SP_PADM_TRANSITION_CAMPAIGN_STATUS(VARCHAR, VARCHAR, VARCHAR, VARCHAR);
DROP PROCEDURE IF EXISTS SP_PADM_RUN_CALCULATION(VARCHAR);
DROP PROCEDURE IF EXISTS SP_PADM_GENERATE_SIGNATURE_PAGE_2(VARCHAR, VARCHAR);

-- Confirm none are left:
-- SHOW PROCEDURES LIKE 'SP_PADM%' IN SCHEMA DB_RISK.RISK_SBX;
