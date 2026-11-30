"""Signature Page / Signature Page 2 (Tabs 2 and 7): the live calculated view, running a
calculation snapshot, and generating the immutable Signature Page 2 snapshot."""

import uuid

from padm.db import SCHEMA, ProcedureError, df, exec_sql, transaction

from ._shared import _change_event


def snapshot_versions(session, campaign_id):
    return df(
        session,
        f"""
        SELECT SIGNATURE_VERSION_NUMBER, MAX(CALCULATION_RUN_ID) AS CALCULATION_RUN_ID,
               MAX(SNAPSHOT_STATUS) AS SNAPSHOT_STATUS, MAX(CREATED_BY) AS CREATED_BY,
               MAX(CREATED_TS) AS CREATED_TS, COUNT(*) AS ROW_COUNT
        FROM {SCHEMA}.DM_PADM_SIGNATURE_PAGE_2_SNAPSHOT WHERE CAMPAIGN_ID = %(c)s
        GROUP BY SIGNATURE_VERSION_NUMBER ORDER BY SIGNATURE_VERSION_NUMBER DESC
        """,
        {"c": campaign_id},
    )


def snapshot_rows(session, campaign_id, version):
    return df(
        session,
        f"""
        SELECT * FROM {SCHEMA}.DM_PADM_SIGNATURE_PAGE_2_SNAPSHOT
        WHERE CAMPAIGN_ID = %(c)s AND SIGNATURE_VERSION_NUMBER = %(v)s
        ORDER BY ANNUAL_FEE, POPULATION_GROUP_KEY, SEGMENT_DESCRIPTION, OFFER_RESERVATION_CODE
        """,
        {"c": campaign_id, "v": int(version)},
    )


def latest_calculation_run(session, campaign_id):
    return df(
        session,
        f"""
        SELECT CALCULATION_RUN_ID, CALCULATION_STATUS, CALCULATION_STARTED_TS, CALCULATION_COMPLETED_TS,
               CAMPAIGN_WORKING_VERSION_NUMBER, CALCULATED_BY
        FROM {SCHEMA}.DM_PADM_CALCULATION_RUN WHERE CAMPAIGN_ID = %(c)s
        ORDER BY CALCULATION_STARTED_TS DESC LIMIT 1
        """,
        {"c": campaign_id},
    )


def run_calculation(session, campaign_id):
    """Direct SQL -- previously SP_PADM_RUN_CALCULATION (no longer called -- see
    docs/PADM_ARCHITECTURE_REFERENCE.md section 5 for what it did; sql/drop_unused_procedures.sql
    drops it from the database). Snapshots VW_PADM_SEGMENT_CALCULATION_CURRENT into a new
    DM_PADM_CALCULATION_RUN/CALCULATION_CELL set. Returns (run_id, cell_count)."""
    rows = session.sql(
        f"SELECT STATUS, CURRENT_WORKING_VERSION_NUMBER FROM {SCHEMA}.DM_PADM_CAMPAIGN_1 WHERE CAMPAIGN_ID = ?",
        params=[campaign_id],
    ).collect()
    if not rows:
        raise ProcedureError("Campaign was not found.")
    status, working_version = rows[0][0], rows[0][1]
    if status == "APPROVED":
        raise ProcedureError("Approved -- read only.")

    counts = session.sql(
        f"SELECT COUNT(*), COUNT_IF(EFFECTIVE_CPP IS NULL), COUNT_IF(BASE_NRR IS NULL) "
        f"FROM {SCHEMA}.VW_PADM_SEGMENT_CALCULATION_CURRENT WHERE CAMPAIGN_ID = ?",
        params=[campaign_id],
    ).collect()[0]
    cell_count, missing_cpp, missing_nrr = counts[0], counts[1], counts[2]
    if cell_count == 0:
        raise ProcedureError("No CDE volume is active for any segment of this campaign.")
    if missing_cpp > 0:
        raise ProcedureError("Save CPP (Campaign Assumptions) before calculating Marketing Cost and CPA.")
    if missing_nrr > 0:
        raise ProcedureError(f"{missing_nrr} cell(s) have no NRR (no history and no NBR assumption). Save NBR first.")

    assumption_version_id = session.sql(
        f"SELECT MAX(CAMPAIGN_ASSUMPTION_VERSION_ID) FROM {SCHEMA}.DM_PADM_CAMPAIGN_ASSUMPTION_VERSION "
        f"WHERE CAMPAIGN_ID = ? AND IS_CURRENT = TRUE", params=[campaign_id],
    ).collect()[0][0]
    run_id = str(uuid.uuid4())
    binds = {"run_id": run_id, "campaign_id": campaign_id, "working_version": working_version,
             "assumption_version_id": assumption_version_id}

    with transaction(session):
        exec_sql(
            session,
            f"""
            INSERT INTO {SCHEMA}.DM_PADM_CALCULATION_RUN
                (CALCULATION_RUN_ID, CAMPAIGN_ID, CAMPAIGN_WORKING_VERSION_NUMBER, CAMPAIGN_ASSUMPTION_VERSION_ID,
                 CALCULATION_STATUS, SOURCE_DATA_AS_OF_TS)
            SELECT %(run_id)s, %(campaign_id)s, %(working_version)s, %(assumption_version_id)s, 'STARTED', CURRENT_TIMESTAMP()
            """,
            binds,
        )
        exec_sql(
            session,
            f"""
            INSERT INTO {SCHEMA}.DM_PADM_CALCULATION_CELL
                (CALCULATION_CELL_ID, CALCULATION_RUN_ID, CAMPAIGN_ID, SEGMENT_ID, RESPONSE_MODEL_TIER, TIMES_MAILED_BUCKET,
                 CDE_VOLUME, EMS_REDUCTION_RATE, POST_EMS_VOLUME, SELECTION_PERCENTAGE, SELECTED_QUANTITY,
                 BASE_NRR, EFFECTIVE_NRR, SELECTED_NRR, HISTORICAL_UNWIND_RATE,
                 BOOKED_PRE_UNWIND_UNIVERSE, BOOKED_PRE_UNWIND_SELECTED,
                 MARKETING_COST_UNIVERSE, MARKETING_COST_SELECTED, BOOKING_COST_UNIVERSE, BOOKING_COST_SELECTED,
                 EXPECTED_UNWINDS_UNIVERSE, EXPECTED_UNWINDS_SELECTED,
                 BOOKED_POST_UNWIND_UNIVERSE, BOOKED_POST_UNWIND_SELECTED,
                 PRE_UNWIND_CPA_UNIVERSE, PRE_UNWIND_CPA_SELECTED, POST_UNWIND_CPA_UNIVERSE, POST_UNWIND_CPA_SELECTED)
            SELECT
                UUID_STRING(), %(run_id)s, CAMPAIGN_ID, SEGMENT_ID, RESPONSE_MODEL_TIER, TIMES_MAILED_BUCKET,
                CDE_VOLUME, EMS_REDUCTION_RATE, POST_EMS_VOLUME, SELECTION_PERCENTAGE, SELECTED_QUANTITY,
                BASE_NRR, EFFECTIVE_NRR, SELECTED_NRR, HISTORICAL_UNWIND_RATE,
                BOOKED_PRE_UNWIND_UNIVERSE, BOOKED_PRE_UNWIND_SELECTED,
                MARKETING_COST_UNIVERSE, MARKETING_COST_SELECTED, BOOKING_COST_UNIVERSE, BOOKING_COST_SELECTED,
                EXPECTED_UNWINDS_UNIVERSE, EXPECTED_UNWINDS_SELECTED,
                BOOKED_POST_UNWIND_UNIVERSE, BOOKED_POST_UNWIND_SELECTED,
                PRE_UNWIND_CPA_UNIVERSE, PRE_UNWIND_CPA_SELECTED, POST_UNWIND_CPA_UNIVERSE, POST_UNWIND_CPA_SELECTED
            FROM {SCHEMA}.VW_PADM_SEGMENT_CALCULATION_CURRENT WHERE CAMPAIGN_ID = %(campaign_id)s
            """,
            binds,
        )
        exec_sql(
            session,
            f"UPDATE {SCHEMA}.DM_PADM_CALCULATION_RUN SET CALCULATION_STATUS = 'COMPLETED', "
            f"CALCULATION_COMPLETED_TS = CURRENT_TIMESTAMP() WHERE CALCULATION_RUN_ID = %(run_id)s",
            binds,
        )
    return run_id, int(cell_count)


def generate_signature_page_2(session, campaign_id, calculation_run_id):
    """Direct SQL -- previously SP_PADM_GENERATE_SIGNATURE_PAGE_2 (no longer called -- see docs/PADM_ARCHITECTURE_REFERENCE.md section 5 for what it did; sql/drop_unused_procedures.sql drops it from the database). Wraps VW_PADM_SIGNATURE_PAGE_ALL's INSERT with version numbering
    and a completed-run guard; moves the campaign to PENDING_APPROVAL."""
    rows = session.sql(f"SELECT STATUS FROM {SCHEMA}.DM_PADM_CAMPAIGN_1 WHERE CAMPAIGN_ID = ?",
                        params=[campaign_id]).collect()
    if not rows:
        raise ProcedureError("Campaign was not found.")
    status = rows[0][0]
    if status == "APPROVED":
        raise ProcedureError("Approved -- read only.")
    if status not in ("DRAFT", "IN_PROGRESS", "PENDING_APPROVAL"):
        raise ProcedureError("Signature Page 2 can only be generated for DRAFT / IN_PROGRESS campaigns.")

    latest = session.sql(
        f"SELECT CALCULATION_RUN_ID, CALCULATION_STATUS FROM {SCHEMA}.DM_PADM_CALCULATION_RUN "
        f"WHERE CAMPAIGN_ID = ? ORDER BY CALCULATION_STARTED_TS DESC LIMIT 1", params=[campaign_id],
    ).collect()
    latest_run = latest[0][0] if latest else None
    latest_status = latest[0][1] if latest else None
    if latest_run is None or latest_status != "COMPLETED":
        raise ProcedureError("The latest calculation run is not COMPLETED. Run Calculation first.")
    if calculation_run_id is not None and calculation_run_id != latest_run:
        raise ProcedureError("A newer calculation run exists. Reload and generate from the latest run.")

    next_version = session.sql(
        f"SELECT COALESCE(MAX(SIGNATURE_VERSION_NUMBER), 0) + 1 FROM {SCHEMA}.DM_PADM_SIGNATURE_PAGE_2_SNAPSHOT "
        f"WHERE CAMPAIGN_ID = ?", params=[campaign_id],
    ).collect()[0][0]
    binds = {"campaign_id": campaign_id, "next_version": next_version, "latest_run": latest_run}

    with transaction(session):
        exec_sql(
            session,
            f"""
            INSERT INTO {SCHEMA}.DM_PADM_SIGNATURE_PAGE_2_SNAPSHOT
                (SIGNATURE_PAGE_2_SNAPSHOT_ID, CAMPAIGN_ID, CALCULATION_RUN_ID, SIGNATURE_VERSION_NUMBER,
                 CAMPAIGN_OFFER_ID, SEGMENT_ID, OFFER_RESERVATION_CODE, POPULATION_DESCRIPTION, POPULATION_GROUP_KEY,
                 SEGMENT_DESCRIPTION, ANNUAL_FEE, TEST_TYPE, NETWORK, CREDIT_BUREAU_MODEL, CREDIT_BUREAU_SCORE,
                 CRS_MODEL, CRS_SCORE, NRM, QUANTITY, NBR, BOARDS, CPP, MARKETING_EXPENSE, UNWIND_RATE,
                 PRE_UNWIND_CPA, POST_UNWIND_CPA, PROMO, IVR, UNDERWRITING_FLAG, PROSPECT_TYPE,
                 TIMES_MAILED_0_PERCENTAGE, TIERS, PRINT_VENDOR, POST_UNWIND_BOARDS, MARKETING_PLUS_BOOKING_COSTS,
                 UNIT_COST, CAMPAIGN_YEAR, CAMPAIGN_MONTH, CAMPAIGN_MONTH_SEQUENCE, CAMPAIGN_TYPE, MAIL_DATE,
                 ACM_SEGMENT, TEST_PAIRINGS, TIMES_MAILED_1_PERCENTAGE, TIMES_MAILED_2_PERCENTAGE,
                 TIMES_MAILED_3_PERCENTAGE, TIMES_MAILED_4_PERCENTAGE, TIMES_MAILED_5_PERCENTAGE,
                 TIMES_MAILED_6_PERCENTAGE, TIMES_MAILED_7_PERCENTAGE, TIMES_MAILED_8_PERCENTAGE,
                 TIMES_MAILED_9_PLUS_PERCENTAGE, SNAPSHOT_STATUS)
            SELECT
                UUID_STRING(), CAMPAIGN_ID, CALC_SOURCE_ID, %(next_version)s,
                CAMPAIGN_OFFER_ID, COALESCE(SEGMENT_ID, 'UNALLOCATED'), OFFER_RESERVATION_CODE, POPULATION_DESCRIPTION,
                POPULATION_GROUP_KEY, SEGMENT_DESCRIPTION, ANNUAL_FEE, TEST_TYPE, NETWORK, CREDIT_BUREAU_MODEL,
                CREDIT_BUREAU_SCORE, CRS_MODEL, CRS_SCORE, NRM, QUANTITY, NBR, BOARDS, CPP, MARKETING_EXPENSE, UNWIND_RATE,
                PRE_UNWIND_CPA, POST_UNWIND_CPA, PROMO, IVR, UNDERWRITING_FLAG, PROSPECT_TYPE,
                TIMES_MAILED_0_PERCENTAGE, TIERS, PRINT_VENDOR, POST_UNWIND_BOARDS, MARKETING_PLUS_BOOKING_COSTS,
                UNIT_COST, CAMPAIGN_YEAR, CAMPAIGN_MONTH, CAMPAIGN_MONTH_SEQUENCE, CAMPAIGN_TYPE, MAIL_DATE,
                ACM_SEGMENT, TEST_PAIRINGS, TIMES_MAILED_1_PERCENTAGE, TIMES_MAILED_2_PERCENTAGE,
                TIMES_MAILED_3_PERCENTAGE, TIMES_MAILED_4_PERCENTAGE, TIMES_MAILED_5_PERCENTAGE,
                TIMES_MAILED_6_PERCENTAGE, TIMES_MAILED_7_PERCENTAGE, TIMES_MAILED_8_PERCENTAGE,
                TIMES_MAILED_9_PLUS_PERCENTAGE, 'PENDING_APPROVAL'
            FROM {SCHEMA}.VW_PADM_SIGNATURE_PAGE_ALL
            WHERE CAMPAIGN_ID = %(campaign_id)s AND CALC_SOURCE_ID = %(latest_run)s
            """,
            binds,
        )

        row_count = session.sql(
            f"SELECT COUNT(*) FROM {SCHEMA}.DM_PADM_SIGNATURE_PAGE_2_SNAPSHOT "
            f"WHERE CAMPAIGN_ID = ? AND SIGNATURE_VERSION_NUMBER = ?",
            params=[campaign_id, next_version],
        ).collect()[0][0]

        exec_sql(
            session,
            f"UPDATE {SCHEMA}.DM_PADM_CAMPAIGN_1 SET STATUS = 'PENDING_APPROVAL', ROW_VERSION = ROW_VERSION + 1, "
            f"UPDATED_BY = CURRENT_USER(), UPDATED_TS = CURRENT_TIMESTAMP() WHERE CAMPAIGN_ID = %(campaign_id)s",
            binds,
        )
        if status != "PENDING_APPROVAL":
            exec_sql(
                session,
                f"""
                INSERT INTO {SCHEMA}.DM_PADM_WORKFLOW_EVENT
                    (WORKFLOW_EVENT_ID, CAMPAIGN_ID, FROM_STATUS, TO_STATUS, EVENT_REASON, EVENT_COMMENT)
                SELECT UUID_STRING(), %(campaign_id)s, %(from_status)s, 'PENDING_APPROVAL',
                       'Signature Page 2 v' || %(next_version)s || ' generated', NULL
                """,
                {**binds, "from_status": status},
            )
        _change_event(
            session, campaign_id, "SIGNATURE_PAGE_2", latest_run, "SNAPSHOT_CREATED",
            {"STATUS": status}, {"SIGNATURE_VERSION_NUMBER": next_version, "ROW_COUNT": row_count},
            f"Signature Page 2 v{next_version} generated",
        )

    return f"Signature Page 2 version {next_version} created ({row_count} rows). Status: PENDING_APPROVAL."


# ===========================================================================
# Assumptions (Tabs 2, 4, 6)
# ===========================================================================
