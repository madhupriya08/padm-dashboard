"""Campaign (Tab 1): discovery from ACM, activation/reprocessing, status workflow, and the
month-scoped reads Pre Signature Page uses independently of the session's active campaign."""

import uuid

from padm.db import SCHEMA, ProcedureError, df, exec_sql, rows_affected, transaction

from ._shared import _change_event


def campaign_status(session, campaign_id):
    rows = session.sql(f"SELECT STATUS FROM {SCHEMA}.DM_PADM_CAMPAIGN_1 WHERE CAMPAIGN_ID = ?",
                        params=[campaign_id]).collect()
    return rows[0][0] if rows else None


def campaign_header(session, campaign_id):
    return df(
        session,
        f"""
        SELECT CAMPAIGN_ID, CAMPAIGN_DISPLAY_NAME, REPORTING_MONTH, CAMPAIGN_TYPE, STATUS,
               SOURCE_MIN_MAIL_DATE, SOURCE_MAX_MAIL_DATE, SOURCE_CHANGE_PENDING_FLAG,
               CURRENT_WORKING_VERSION_NUMBER, ROW_VERSION
        FROM {SCHEMA}.VW_PADM_CAMPAIGN_CURRENT WHERE CAMPAIGN_ID = %(id)s
        """,
        {"id": campaign_id},
    )


def campaigns(session):
    return df(
        session,
        f"""
        SELECT CAMPAIGN_ID, CAMPAIGN_DISPLAY_NAME, REPORTING_MONTH, CAMPAIGN_TYPE, STATUS,
               CURRENT_WORKING_VERSION_NUMBER, SOURCE_MIN_MAIL_DATE, SOURCE_MAX_MAIL_DATE,
               SOURCE_CHANGE_PENDING_FLAG, UPDATED_BY, UPDATED_TS
        FROM {SCHEMA}.VW_PADM_CAMPAIGN_CURRENT
        ORDER BY REPORTING_MONTH DESC, CAMPAIGN_TYPE
        """,
    )


def campaign_candidate(session, reporting_month, campaign_type):
    """ACM candidate for month + type, LEFT JOIN the PADM campaign (if already created)."""
    return df(
        session,
        f"""
        SELECT C.*, T.CAMPAIGN_ID, T.STATUS, T.SOURCE_CHANGE_PENDING_FLAG
        FROM {SCHEMA}.VW_PADM_ACM_CAMPAIGN_CANDIDATE AS C
        LEFT JOIN {SCHEMA}.DM_PADM_CAMPAIGN_1 AS T
               ON T.REPORTING_MONTH = C.REPORTING_MONTH AND T.CAMPAIGN_TYPE = C.CAMPAIGN_TYPE
        WHERE C.REPORTING_MONTH = %(m)s AND C.CAMPAIGN_TYPE = %(t)s
        """,
        {"m": reporting_month, "t": campaign_type},
    )


def candidate_offers(session, reporting_month, campaign_type):
    """Discover: candidate ACM offers (mandatory filters applied in VW_PADM_ACM_OFFER_SOURCE),
    ACM LEFT JOIN campaign so every ACM offer shows even before PADM has a snapshot."""
    return df(
        session,
        f"""
        SELECT S.OFFER_RESERVATION_CODE, S.SOURCE_MAIL_DATE, S.SOURCE_CAMPAIGN_GROUP_CODE, S.PROGRAM_CODE,
               S.OFFER_DESCRIPTION, S.ACM_SEGMENT_NAME, S.CREDIT_BUREAU_MODEL, S.CREDIT_BUREAU_SCORE,
               S.ANNUAL_FEE, S.NETWORK, S.SOURCE_CPP,
               IFF(O.CAMPAIGN_OFFER_ID IS NULL, 'NOT SNAPSHOTTED', 'IN PADM') AS PADM_STATE
        FROM {SCHEMA}.VW_PADM_ACM_OFFER_SOURCE AS S
        LEFT JOIN {SCHEMA}.DM_PADM_CAMPAIGN_1 AS C
               ON C.REPORTING_MONTH = DATE_TRUNC('MONTH', S.SOURCE_MAIL_DATE)::DATE AND C.CAMPAIGN_TYPE = %(t)s
        LEFT JOIN {SCHEMA}.VW_PADM_CAMPAIGN_OFFER_CURRENT AS O
               ON O.CAMPAIGN_ID = C.CAMPAIGN_ID AND O.OFFER_RESERVATION_CODE = S.OFFER_RESERVATION_CODE
        WHERE DATE_TRUNC('MONTH', S.SOURCE_MAIL_DATE)::DATE = %(m)s
          AND ((%(t)s = 'MAIN' AND UPPER(TRIM(S.SOURCE_CAMPAIGN_GROUP_CODE)) = 'PADM')
            OR (%(t)s = 'REMAIL' AND UPPER(TRIM(S.SOURCE_CAMPAIGN_GROUP_CODE)) IN ('MAP', 'PAREMAIL')))
        ORDER BY S.OFFER_RESERVATION_CODE
        """,
        {"m": reporting_month, "t": campaign_type},
    )


def discover_campaign(session, reporting_month, campaign_type):
    """MERGE from VW_PADM_ACM_CAMPAIGN_CANDIDATE into DM_PADM_CAMPAIGN_1. Returns CAMPAIGN_ID or None."""
    before_rows = session.sql(
        f"SELECT CAMPAIGN_ID, SOURCE_MIN_MAIL_DATE, SOURCE_MAX_MAIL_DATE, CAMPAIGN_DISPLAY_NAME "
        f"FROM {SCHEMA}.DM_PADM_CAMPAIGN_1 WHERE REPORTING_MONTH = ? AND CAMPAIGN_TYPE = ?",
        params=[reporting_month, campaign_type],
    ).collect()
    before = before_rows[0].as_dict() if before_rows else None

    merge_result = exec_sql(
        session,
        f"""
        MERGE INTO {SCHEMA}.DM_PADM_CAMPAIGN_1 AS T
        USING (SELECT * FROM {SCHEMA}.VW_PADM_ACM_CAMPAIGN_CANDIDATE
               WHERE REPORTING_MONTH = %(m)s AND CAMPAIGN_TYPE = %(t)s) AS S
            ON T.REPORTING_MONTH = S.REPORTING_MONTH AND T.CAMPAIGN_TYPE = S.CAMPAIGN_TYPE
        WHEN MATCHED AND (NOT EQUAL_NULL(T.SOURCE_MIN_MAIL_DATE, S.SOURCE_MIN_MAIL_DATE)
                        OR NOT EQUAL_NULL(T.SOURCE_MAX_MAIL_DATE, S.SOURCE_MAX_MAIL_DATE)
                        OR NOT EQUAL_NULL(T.CAMPAIGN_DISPLAY_NAME, S.CAMPAIGN_DISPLAY_NAME)) THEN UPDATE SET
            T.SOURCE_MIN_MAIL_DATE = S.SOURCE_MIN_MAIL_DATE
          , T.SOURCE_MAX_MAIL_DATE = S.SOURCE_MAX_MAIL_DATE
          , T.CAMPAIGN_DISPLAY_NAME = S.CAMPAIGN_DISPLAY_NAME
          , T.CAMPAIGN_SEQUENCE = S.CAMPAIGN_SEQUENCE
          , T.SOURCE_CHANGE_PENDING_FLAG = IFF(T.STATUS = 'NEW', FALSE, TRUE)
          , T.ROW_VERSION = COALESCE(T.ROW_VERSION, 0) + 1
          , T.UPDATED_BY = CURRENT_USER()
          , T.UPDATED_TS = CURRENT_TIMESTAMP()
        WHEN NOT MATCHED THEN INSERT
            (CAMPAIGN_ID, SOURCE_CAMPAIGN_IDENTIFICATION_CODE, CAMPAIGN_YEAR, CAMPAIGN_MONTH, REPORTING_MONTH,
             CAMPAIGN_SEQUENCE, CAMPAIGN_TYPE, CAMPAIGN_DISPLAY_NAME, SOURCE_MIN_MAIL_DATE, SOURCE_MAX_MAIL_DATE,
             STATUS, ACTIVE_FLAG, SOURCE_CHANGE_PENDING_FLAG, CURRENT_SOURCE_VERSION_NUMBER,
             CURRENT_WORKING_VERSION_NUMBER, ROW_VERSION)
            VALUES
            (UUID_STRING(), S.SOURCE_CAMPAIGN_IDENTIFICATION_CODES, S.CAMPAIGN_YEAR, S.CAMPAIGN_MONTH, S.REPORTING_MONTH,
             S.CAMPAIGN_SEQUENCE, S.CAMPAIGN_TYPE, S.CAMPAIGN_DISPLAY_NAME, S.SOURCE_MIN_MAIL_DATE, S.SOURCE_MAX_MAIL_DATE,
             'NEW', FALSE, FALSE, 1, 1, 1)
        """,
        {"m": reporting_month, "t": campaign_type},
    )
    rows = session.sql(
        f"SELECT CAMPAIGN_ID FROM {SCHEMA}.DM_PADM_CAMPAIGN_1 WHERE REPORTING_MONTH = ? AND CAMPAIGN_TYPE = ?",
        params=[reporting_month, campaign_type],
    ).collect()
    if not rows:
        return None
    campaign_id = str(rows[0][0])

    if before is not None and rows_affected(merge_result, "updated") > 0:
        after = session.sql(
            f"SELECT SOURCE_MIN_MAIL_DATE, SOURCE_MAX_MAIL_DATE, CAMPAIGN_DISPLAY_NAME "
            f"FROM {SCHEMA}.DM_PADM_CAMPAIGN_1 WHERE CAMPAIGN_ID = ?",
            params=[campaign_id],
        ).collect()[0].as_dict()
        _change_event(session, campaign_id, "CAMPAIGN", campaign_id, "ACM_REFRESHED",
                      {k: v for k, v in before.items() if k != "CAMPAIGN_ID"}, after,
                      "Automatic -- ACM source data changed on refresh")
    return campaign_id


def existing_campaign_for_month(session, reporting_month, campaign_type):
    """Looks up a PADM campaign for this month/type, independent of ACM candidate data. Returns
    (campaign_id, status) or (None, None)."""
    rows = session.sql(
        f"SELECT CAMPAIGN_ID, STATUS FROM {SCHEMA}.DM_PADM_CAMPAIGN_1 WHERE REPORTING_MONTH = ? AND CAMPAIGN_TYPE = ?",
        params=[reporting_month, campaign_type],
    ).collect()
    return (str(rows[0][0]), rows[0][1]) if rows else (None, None)


def create_manual_campaign(session, reporting_month, campaign_type):
    """Placeholder campaign shell (STATUS 'NEW') for a month with no ACM data yet. CAMPAIGN_SEQUENCE
    and CAMPAIGN_DISPLAY_NAME match VW_PADM_ACM_CAMPAIGN_CANDIDATE's formulas so it looks identical
    to one discovered from ACM later; discover_campaign() fills in the ACM-sourced fields once ACM
    data exists."""
    month_name = reporting_month.strftime("%B")
    type_label = "Main" if campaign_type == "MAIN" else "Remail"
    sequence = (reporting_month.month - 1) * 2 + (1 if campaign_type == "MAIN" else 2)
    display_name = f"{month_name} {reporting_month.year} {type_label} Campaign"
    exec_sql(
        session,
        f"""
        INSERT INTO {SCHEMA}.DM_PADM_CAMPAIGN_1
            (CAMPAIGN_ID, CAMPAIGN_YEAR, CAMPAIGN_MONTH, REPORTING_MONTH, CAMPAIGN_SEQUENCE,
             CAMPAIGN_TYPE, CAMPAIGN_DISPLAY_NAME, STATUS, ACTIVE_FLAG, SOURCE_CHANGE_PENDING_FLAG,
             CURRENT_SOURCE_VERSION_NUMBER, CURRENT_WORKING_VERSION_NUMBER, ROW_VERSION)
        SELECT UUID_STRING(), %(y)s, %(mo)s, %(m)s, %(seq)s, %(t)s, %(name)s, 'NEW', FALSE, FALSE, 1, 1, 1
        """,
        {"y": reporting_month.year, "mo": reporting_month.month, "m": reporting_month,
         "seq": sequence, "t": campaign_type, "name": display_name},
    )
    campaign_id, _ = existing_campaign_for_month(session, reporting_month, campaign_type)
    return campaign_id


class _ActivationValidationFailed(Exception):
    """Internal signal only -- caught right after the transaction, never surfaced raw."""


_ACM_TYPE_FILTER = (
    "((%(type)s = 'MAIN' AND UPPER(TRIM(SOURCE_CAMPAIGN_GROUP_CODE)) = 'PADM')"
    " OR (%(type)s = 'REMAIL' AND UPPER(TRIM(SOURCE_CAMPAIGN_GROUP_CODE)) IN ('MAP', 'PAREMAIL')))"
)


def _insert_source_snapshot(session, binds):
    """Writes one fresh ACM-offer snapshot (SOURCE_COMPONENT/OFFER/OFFER_PROFILE, all IS_CURRENT =
    TRUE) for binds['source_version_id']. Shared by activate_campaign() (first snapshot) and
    reprocess_campaign() (a later snapshot after ACM data changed) -- caller has already inserted
    the matching DM_PADM_CAMPAIGN_SOURCE_VERSION row and retired any prior IS_CURRENT rows."""
    exec_sql(
        session,
        f"""
        INSERT INTO {SCHEMA}.DM_PADM_CAMPAIGN_SOURCE_COMPONENT
            (CAMPAIGN_SOURCE_COMPONENT_ID, CAMPAIGN_SOURCE_VERSION_ID, CAMPAIGN_ID,
             SOURCE_CAMPAIGN_IDENTIFICATION_CODE, SOURCE_CAMPAIGN_GROUP_CODE,
             SOURCE_CAMPAIGN_GROUP_DESCRIPTION, SOURCE_CAMPAIGN_TYPE_CODE,
             SOURCE_CAMPAIGN_TYPE_NAME, SOURCE_MAIL_DATE, SOURCE_GROUP_START_DATE,
             SOURCE_GROUP_END_DATE, SOURCE_GROUP_RETIRE_DATE, SOURCE_GROUP_EXPIRE_DATE,
             SOURCE_LETTER_EXPIRE_DATE, SOURCE_OFFER_COUNT)
        SELECT UUID_STRING(), %(source_version_id)s, %(campaign_id)s,
               SOURCE_CAMPAIGN_IDENTIFICATION_CODE, SOURCE_CAMPAIGN_GROUP_CODE,
               SOURCE_CAMPAIGN_GROUP_DESCRIPTION, SOURCE_CAMPAIGN_TYPE_CODE,
               SOURCE_CAMPAIGN_TYPE_NAME, SOURCE_MAIL_DATE, SOURCE_GROUP_START_DATE,
               SOURCE_GROUP_END_DATE, SOURCE_GROUP_RETIRE_DATE, SOURCE_GROUP_EXPIRE_DATE,
               SOURCE_LETTER_EXPIRE_DATE, COUNT(DISTINCT OFFER_RESERVATION_CODE)
        FROM {SCHEMA}.VW_PADM_ACM_OFFER_SOURCE
        WHERE DATE_TRUNC('MONTH', SOURCE_MAIL_DATE)::DATE = %(reporting_month)s
          AND {_ACM_TYPE_FILTER}
        GROUP BY SOURCE_CAMPAIGN_IDENTIFICATION_CODE, SOURCE_CAMPAIGN_GROUP_CODE,
                 SOURCE_CAMPAIGN_GROUP_DESCRIPTION, SOURCE_CAMPAIGN_TYPE_CODE,
                 SOURCE_CAMPAIGN_TYPE_NAME, SOURCE_MAIL_DATE, SOURCE_GROUP_START_DATE,
                 SOURCE_GROUP_END_DATE, SOURCE_GROUP_RETIRE_DATE, SOURCE_GROUP_EXPIRE_DATE,
                 SOURCE_LETTER_EXPIRE_DATE
        """,
        binds,
    )
    exec_sql(
        session,
        f"""
        INSERT INTO {SCHEMA}.DM_PADM_CAMPAIGN_OFFER
            (CAMPAIGN_OFFER_ID, CAMPAIGN_SOURCE_VERSION_ID, CAMPAIGN_ID,
             CAMPAIGN_SOURCE_COMPONENT_ID, OFFER_RESERVATION_CODE, PROGRAM_CODE,
             PROGRAM_VERSION_NUMBER, PROGRAM_MATCH_STATUS, MATCHED_PROGRAM_VERSION_NUMBER,
             SOURCE_CAMPAIGN_CODE, SOURCE_CAMPAIGN_NAME, SOURCE_CAMPAIGN_DESCRIPTION,
             SOURCE_MAIL_DATE, OFFER_DESCRIPTION, OFFER_SEGMENT_NAME, TEST_TYPE,
             SOURCE_CPP, PROMO_CODE, APPROVAL_CODE, UNDERWRITING_FLAG, PROSPECT_TYPE,
             PRINT_VENDOR_ID, CRS_SCORE, CREDIT_BUREAU_MODEL, CREDIT_BUREAU_SCORE,
             OFFER_STATUS, SOURCE_RECORD_ID, SOURCE_ROW_HASH, IS_CURRENT)
        SELECT
            UUID_STRING(), %(source_version_id)s, %(campaign_id)s, C.CAMPAIGN_SOURCE_COMPONENT_ID,
            S.OFFER_RESERVATION_CODE, S.PROGRAM_CODE, S.PROGRAM_VERSION_NUMBER,
            S.PROGRAM_MATCH_STATUS, S.MATCHED_PROGRAM_VERSION_NUMBER, S.SOURCE_CAMPAIGN_CODE,
            S.SOURCE_CAMPAIGN_NAME, S.SOURCE_CAMPAIGN_DESCRIPTION, S.SOURCE_MAIL_DATE,
            S.OFFER_DESCRIPTION, S.ACM_SEGMENT_NAME, S.TEST_TYPE, S.SOURCE_CPP, S.PROMO,
            S.IVR, S.UNDERWRITING_FLAG, S.PROSPECT_TYPE, S.PRINT_VENDOR_ID, S.CRS_SCORE,
            S.CREDIT_BUREAU_MODEL, S.CREDIT_BUREAU_SCORE, S.SOURCE_OFFER_STATUS,
            S.SOURCE_RECORD_ID,
            SHA2(COALESCE(S.SOURCE_CAMPAIGN_IDENTIFICATION_CODE, '') || '|' ||
                 COALESCE(S.OFFER_RESERVATION_CODE, '') || '|' ||
                 COALESCE(S.PROGRAM_CODE, '') || '|' ||
                 COALESCE(TO_VARCHAR(S.PROGRAM_VERSION_NUMBER), '') || '|' ||
                 COALESCE(S.OFFER_DESCRIPTION, '') || '|' ||
                 COALESCE(TO_VARCHAR(S.SOURCE_CPP), ''), 256),
            TRUE
        FROM {SCHEMA}.VW_PADM_ACM_OFFER_SOURCE AS S
        INNER JOIN {SCHEMA}.DM_PADM_CAMPAIGN_SOURCE_COMPONENT AS C
            ON C.CAMPAIGN_ID = %(campaign_id)s AND C.CAMPAIGN_SOURCE_VERSION_ID = %(source_version_id)s
           AND COALESCE(C.SOURCE_CAMPAIGN_IDENTIFICATION_CODE, '') = COALESCE(S.SOURCE_CAMPAIGN_IDENTIFICATION_CODE, '')
           AND COALESCE(C.SOURCE_CAMPAIGN_GROUP_CODE, '') = COALESCE(S.SOURCE_CAMPAIGN_GROUP_CODE, '')
           AND C.SOURCE_MAIL_DATE = S.SOURCE_MAIL_DATE
        WHERE DATE_TRUNC('MONTH', S.SOURCE_MAIL_DATE)::DATE = %(reporting_month)s
          AND {_ACM_TYPE_FILTER}
        QUALIFY ROW_NUMBER() OVER (
            PARTITION BY S.OFFER_RESERVATION_CODE ORDER BY S.SOURCE_MAIL_DATE DESC, S.SOURCE_RECORD_ID DESC
        ) = 1
        """,
        binds,
    )
    exec_sql(
        session,
        f"""
        INSERT INTO {SCHEMA}.DM_PADM_CAMPAIGN_OFFER_PROFILE
            (CAMPAIGN_OFFER_PROFILE_ID, CAMPAIGN_ID, CAMPAIGN_OFFER_ID, PROFILE_VERSION_NUMBER,
             PROFILE_SOURCE_TYPE, ANNUAL_FEE, NETWORK, IS_CURRENT)
        SELECT UUID_STRING(), O.CAMPAIGN_ID, O.CAMPAIGN_OFFER_ID, 1, 'ACM_SOURCE', S.ANNUAL_FEE, S.NETWORK, TRUE
        FROM {SCHEMA}.DM_PADM_CAMPAIGN_OFFER AS O
        INNER JOIN {SCHEMA}.VW_PADM_ACM_OFFER_SOURCE AS S
            ON O.OFFER_RESERVATION_CODE = S.OFFER_RESERVATION_CODE AND O.SOURCE_MAIL_DATE = S.SOURCE_MAIL_DATE
        WHERE O.CAMPAIGN_ID = %(campaign_id)s AND O.CAMPAIGN_SOURCE_VERSION_ID = %(source_version_id)s
        QUALIFY ROW_NUMBER() OVER (PARTITION BY O.CAMPAIGN_OFFER_ID ORDER BY S.SOURCE_RECORD_ID DESC) = 1
        """,
        binds,
    )


def activate_campaign(session, campaign_id, reason):
    """Snapshots ACM offers into DM_PADM_CAMPAIGN_OFFER for this campaign (NEW -> DRAFT), or
    refreshes an already-activated campaign when new ACM data exists. Direct SQL/Python --
    previously SP_PADM_ACTIVATE_CAMPAIGN (no longer called -- see docs/PADM_ARCHITECTURE_REFERENCE.md
    section 5 for what it did; sql/drop_unused_procedures.sql drops it from the database); same
    validations, same tables written, same one-transaction atomicity."""
    if not reason or not reason.strip():
        return campaign_id, "Change Reason is required."

    rows = session.sql(
        f"SELECT STATUS, REPORTING_MONTH, CAMPAIGN_TYPE FROM {SCHEMA}.DM_PADM_CAMPAIGN_1 WHERE CAMPAIGN_ID = ?",
        params=[campaign_id],
    ).collect()
    if not rows:
        return campaign_id, "Campaign was not found."
    status, reporting_month, campaign_type = rows[0][0], rows[0][1], rows[0][2]

    if status not in ("NEW", "DRAFT"):
        return campaign_id, f"Campaign already exists with status {status}."

    current_version_count = session.sql(
        f"SELECT COUNT(*) FROM {SCHEMA}.DM_PADM_CAMPAIGN_SOURCE_VERSION "
        f"WHERE CAMPAIGN_ID = ? AND IS_CURRENT = TRUE",
        params=[campaign_id],
    ).collect()[0][0]
    if current_version_count > 0:
        return campaign_id, "Campaign is already active (DRAFT)."

    next_version = session.sql(
        f"SELECT COALESCE(MAX(SOURCE_VERSION_NUMBER), 0) + 1 FROM {SCHEMA}.DM_PADM_CAMPAIGN_SOURCE_VERSION "
        f"WHERE CAMPAIGN_ID = ?",
        params=[campaign_id],
    ).collect()[0][0]

    eligible = session.sql(
        f"""
        SELECT COUNT(*), SHA2(
            COALESCE(TO_VARCHAR(?), '') || '|' || COALESCE(?, '') || '|' ||
            COALESCE(TO_VARCHAR(COUNT(*)), '') || '|' ||
            COALESCE(TO_VARCHAR(MIN(SOURCE_MAIL_DATE)), '') || '|' ||
            COALESCE(TO_VARCHAR(MAX(SOURCE_MAIL_DATE)), ''), 256)
        FROM {SCHEMA}.VW_PADM_ACM_OFFER_SOURCE
        WHERE DATE_TRUNC('MONTH', SOURCE_MAIL_DATE)::DATE = ?
          AND ((? = 'MAIN' AND UPPER(TRIM(SOURCE_CAMPAIGN_GROUP_CODE)) = 'PADM')
            OR (? = 'REMAIL' AND UPPER(TRIM(SOURCE_CAMPAIGN_GROUP_CODE)) IN ('MAP', 'PAREMAIL')))
        """,
        params=[reporting_month, campaign_type, reporting_month, campaign_type, campaign_type],
    ).collect()
    eligible_count, source_hash = eligible[0][0], eligible[0][1]
    # SHA2(...) above always returns a non-null hash even when COUNT(*) = 0 (every piece going into
    # it is COALESCE'd to '' first) -- check the real row count directly instead of the hash.
    if eligible_count == 0:
        return campaign_id, "No eligible ACM offers were found for the campaign month and type."

    source_version_id = str(uuid.uuid4())
    load_batch_id = str(uuid.uuid4())
    binds = {
        "campaign_id": campaign_id, "reporting_month": reporting_month, "type": campaign_type,
        "source_version_id": source_version_id, "next_version": next_version,
        "source_hash": source_hash, "load_batch_id": load_batch_id, "reason": reason.strip(),
    }

    try:
        with transaction(session):
            exec_sql(
                session,
                f"""
                INSERT INTO {SCHEMA}.DM_PADM_CAMPAIGN_SOURCE_VERSION
                    (CAMPAIGN_SOURCE_VERSION_ID, CAMPAIGN_ID, SOURCE_VERSION_NUMBER, SOURCE_HASH,
                     SOURCE_ROW_COUNT, SOURCE_MIN_MAIL_DATE, SOURCE_MAX_MAIL_DATE, LOAD_BATCH_ID,
                     IS_CURRENT, CHANGE_SUMMARY)
                SELECT %(source_version_id)s, %(campaign_id)s, %(next_version)s, %(source_hash)s,
                       COUNT(*), MIN(SOURCE_MAIL_DATE), MAX(SOURCE_MAIL_DATE), %(load_batch_id)s,
                       TRUE, %(reason)s
                FROM {SCHEMA}.VW_PADM_ACM_OFFER_SOURCE
                WHERE DATE_TRUNC('MONTH', SOURCE_MAIL_DATE)::DATE = %(reporting_month)s
                  AND {_ACM_TYPE_FILTER}
                """,
                binds,
            )
            _insert_source_snapshot(session, binds)
            exec_sql(
                session,
                f"""
                UPDATE {SCHEMA}.DM_PADM_CAMPAIGN_1
                   SET STATUS = 'DRAFT', ACTIVE_FLAG = TRUE, SOURCE_CHANGE_PENDING_FLAG = FALSE,
                       CURRENT_SOURCE_VERSION_NUMBER = %(next_version)s,
                       ROW_VERSION = COALESCE(ROW_VERSION, 0) + 1,
                       UPDATED_BY = CURRENT_USER(), UPDATED_TS = CURRENT_TIMESTAMP()
                 WHERE CAMPAIGN_ID = %(campaign_id)s
                """,
                binds,
            )
            if status != "DRAFT":
                exec_sql(
                    session,
                    f"""
                    INSERT INTO {SCHEMA}.DM_PADM_WORKFLOW_EVENT
                        (WORKFLOW_EVENT_ID, CAMPAIGN_ID, FROM_STATUS, TO_STATUS, EVENT_REASON)
                    SELECT UUID_STRING(), %(campaign_id)s, %(old_status)s, 'DRAFT', %(reason)s
                    """,
                    {**binds, "old_status": status},
                )
            exec_sql(
                session,
                f"""
                INSERT INTO {SCHEMA}.DM_PADM_CHANGE_EVENT
                    (CHANGE_EVENT_ID, CAMPAIGN_ID, ENTITY_TYPE, ENTITY_ID, CHANGE_TYPE,
                     BEFORE_VALUE, AFTER_VALUE, CHANGE_REASON)
                SELECT UUID_STRING(), %(campaign_id)s, 'CAMPAIGN_SOURCE_VERSION', %(source_version_id)s,
                       %(change_type)s, NULL,
                       OBJECT_CONSTRUCT('SOURCE_VERSION_NUMBER', %(next_version)s,
                                        'REPORTING_MONTH', %(reporting_month)s, 'CAMPAIGN_TYPE', %(type)s),
                       %(reason)s
                """,
                {**binds, "change_type": "SOURCE_SNAPSHOT_REPAIRED" if status == "DRAFT" else "CAMPAIGN_ACTIVATED"},
            )

            component_count = session.sql(
                f"SELECT COUNT(*) FROM {SCHEMA}.DM_PADM_CAMPAIGN_SOURCE_COMPONENT "
                f"WHERE CAMPAIGN_ID = ? AND CAMPAIGN_SOURCE_VERSION_ID = ?",
                params=[campaign_id, source_version_id],
            ).collect()[0][0]
            offer_count = session.sql(
                f"SELECT COUNT(*) FROM {SCHEMA}.DM_PADM_CAMPAIGN_OFFER "
                f"WHERE CAMPAIGN_ID = ? AND CAMPAIGN_SOURCE_VERSION_ID = ?",
                params=[campaign_id, source_version_id],
            ).collect()[0][0]
            profile_count = session.sql(
                f"SELECT COUNT(*) FROM {SCHEMA}.DM_PADM_CAMPAIGN_OFFER_PROFILE "
                f"WHERE CAMPAIGN_ID = ? AND IS_CURRENT = TRUE",
                params=[campaign_id],
            ).collect()[0][0]
            if component_count == 0 or offer_count == 0 or profile_count != offer_count:
                raise _ActivationValidationFailed()
    except _ActivationValidationFailed:
        return campaign_id, "Source snapshot validation failed. No changes were committed."

    return campaign_id, (
        f"Campaign source snapshot completed. Components: {component_count}, "
        f"Offers: {offer_count}, Profiles: {profile_count}."
    )


def reprocess_campaign(session, campaign_id, reason):
    """Pulls in a fresh ACM snapshot for a campaign that's already been activated, when ACM data
    changed after the fact (SOURCE_CHANGE_PENDING_FLAG = TRUE) -- the one action available for a
    campaign in DRAFT, IN_PROGRESS, PENDING_APPROVAL or APPROVED once Activate (NEW/DRAFT only) no
    longer applies. Deliberately allowed on an APPROVED campaign (the one exception to that status
    being read-only elsewhere) since stale ACM data is exactly the case that needs reopening.

    Segment allocations and Pre Signature Page quantities are carried forward onto the new offer
    snapshot by OFFER_RESERVATION_CODE (CAMPAIGN_OFFER_ID is different on every snapshot) so a
    reprocess doesn't wipe out work already done; an offer that no longer appears in ACM simply has
    nothing to carry forward to. Resets STATUS to DRAFT so the normal workflow runs again on the new
    data. The old snapshot, allocations, pre-sig rows, and (if the campaign was APPROVED) its
    Signature Page 2 snapshot are kept as IS_CURRENT = FALSE / unmodified history, never deleted."""
    if not reason or not reason.strip():
        return campaign_id, "Change Reason is required."

    rows = session.sql(
        f"SELECT STATUS, REPORTING_MONTH, CAMPAIGN_TYPE FROM {SCHEMA}.DM_PADM_CAMPAIGN_1 WHERE CAMPAIGN_ID = ?",
        params=[campaign_id],
    ).collect()
    if not rows:
        return campaign_id, "Campaign was not found."
    status, reporting_month, campaign_type = rows[0][0], rows[0][1], rows[0][2]
    if status == "NEW":
        return campaign_id, "Campaign hasn't been activated yet -- use Activate instead."

    current = session.sql(
        f"SELECT CAMPAIGN_SOURCE_VERSION_ID, SOURCE_VERSION_NUMBER FROM {SCHEMA}.DM_PADM_CAMPAIGN_SOURCE_VERSION "
        f"WHERE CAMPAIGN_ID = ? AND IS_CURRENT = TRUE",
        params=[campaign_id],
    ).collect()
    if not current:
        return campaign_id, "Campaign hasn't been activated yet -- use Activate instead."
    old_source_version_id, old_version_number = current[0][0], current[0][1]

    next_version = old_version_number + 1

    eligible = session.sql(
        f"""
        SELECT COUNT(*), SHA2(
            COALESCE(TO_VARCHAR(?), '') || '|' || COALESCE(?, '') || '|' ||
            COALESCE(TO_VARCHAR(COUNT(*)), '') || '|' ||
            COALESCE(TO_VARCHAR(MIN(SOURCE_MAIL_DATE)), '') || '|' ||
            COALESCE(TO_VARCHAR(MAX(SOURCE_MAIL_DATE)), ''), 256)
        FROM {SCHEMA}.VW_PADM_ACM_OFFER_SOURCE
        WHERE DATE_TRUNC('MONTH', SOURCE_MAIL_DATE)::DATE = ?
          AND ((? = 'MAIN' AND UPPER(TRIM(SOURCE_CAMPAIGN_GROUP_CODE)) = 'PADM')
            OR (? = 'REMAIL' AND UPPER(TRIM(SOURCE_CAMPAIGN_GROUP_CODE)) IN ('MAP', 'PAREMAIL')))
        """,
        params=[reporting_month, campaign_type, reporting_month, campaign_type, campaign_type],
    ).collect()
    eligible_count, source_hash = eligible[0][0], eligible[0][1]
    if eligible_count == 0:
        return campaign_id, "No eligible ACM offers were found for the campaign month and type."

    source_version_id = str(uuid.uuid4())
    load_batch_id = str(uuid.uuid4())
    binds = {
        "campaign_id": campaign_id, "reporting_month": reporting_month, "type": campaign_type,
        "source_version_id": source_version_id, "old_source_version_id": old_source_version_id,
        "next_version": next_version, "source_hash": source_hash, "load_batch_id": load_batch_id,
        "reason": reason.strip(),
    }

    try:
        with transaction(session):
            exec_sql(
                session,
                f"UPDATE {SCHEMA}.DM_PADM_CAMPAIGN_SOURCE_VERSION SET IS_CURRENT = FALSE "
                f"WHERE CAMPAIGN_ID = %(campaign_id)s AND CAMPAIGN_SOURCE_VERSION_ID = %(old_source_version_id)s",
                binds,
            )
            exec_sql(
                session,
                f"UPDATE {SCHEMA}.DM_PADM_CAMPAIGN_OFFER SET IS_CURRENT = FALSE "
                f"WHERE CAMPAIGN_ID = %(campaign_id)s AND CAMPAIGN_SOURCE_VERSION_ID = %(old_source_version_id)s",
                binds,
            )
            exec_sql(
                session,
                f"""
                INSERT INTO {SCHEMA}.DM_PADM_CAMPAIGN_SOURCE_VERSION
                    (CAMPAIGN_SOURCE_VERSION_ID, CAMPAIGN_ID, SOURCE_VERSION_NUMBER, SOURCE_HASH,
                     SOURCE_ROW_COUNT, SOURCE_MIN_MAIL_DATE, SOURCE_MAX_MAIL_DATE, LOAD_BATCH_ID,
                     IS_CURRENT, CHANGE_SUMMARY)
                SELECT %(source_version_id)s, %(campaign_id)s, %(next_version)s, %(source_hash)s,
                       COUNT(*), MIN(SOURCE_MAIL_DATE), MAX(SOURCE_MAIL_DATE), %(load_batch_id)s,
                       TRUE, %(reason)s
                FROM {SCHEMA}.VW_PADM_ACM_OFFER_SOURCE
                WHERE DATE_TRUNC('MONTH', SOURCE_MAIL_DATE)::DATE = %(reporting_month)s
                  AND {_ACM_TYPE_FILTER}
                """,
                binds,
            )
            _insert_source_snapshot(session, binds)

            # Carry forward segment allocations and Pre Signature Page quantities onto the new
            # offer rows, matched by OFFER_RESERVATION_CODE -- read before the old rows are retired.
            exec_sql(
                session,
                f"""
                INSERT INTO {SCHEMA}.DM_PADM_OFFER_SEGMENT_ALLOCATION
                    (OFFER_SEGMENT_ALLOCATION_ID, CAMPAIGN_ID, CAMPAIGN_OFFER_ID, SEGMENT_ID,
                     WORKING_VERSION_NUMBER, POPULATION_DESCRIPTION, ALLOCATION_STATUS,
                     INITIALIZATION_METHOD, IS_CURRENT, CHANGE_REASON, ROW_VERSION)
                SELECT UUID_STRING(), %(campaign_id)s, NEW_O.CAMPAIGN_OFFER_ID, A.SEGMENT_ID,
                       A.WORKING_VERSION_NUMBER, A.POPULATION_DESCRIPTION, A.ALLOCATION_STATUS,
                       'CARRIED_FORWARD', TRUE, %(reason)s, 1
                FROM {SCHEMA}.DM_PADM_OFFER_SEGMENT_ALLOCATION AS A
                JOIN {SCHEMA}.DM_PADM_CAMPAIGN_OFFER AS OLD_O
                    ON OLD_O.CAMPAIGN_OFFER_ID = A.CAMPAIGN_OFFER_ID
                   AND OLD_O.CAMPAIGN_SOURCE_VERSION_ID = %(old_source_version_id)s
                JOIN {SCHEMA}.DM_PADM_CAMPAIGN_OFFER AS NEW_O
                    ON NEW_O.CAMPAIGN_SOURCE_VERSION_ID = %(source_version_id)s
                   AND NEW_O.OFFER_RESERVATION_CODE = OLD_O.OFFER_RESERVATION_CODE
                WHERE A.CAMPAIGN_ID = %(campaign_id)s AND A.IS_CURRENT = TRUE
                """,
                binds,
            )
            exec_sql(
                session,
                f"""
                INSERT INTO {SCHEMA}.DM_PADM_PRE_SIGNATURE_DETAIL
                    (PRE_SIGNATURE_DETAIL_ID, CAMPAIGN_ID, CAMPAIGN_OFFER_ID, TOTAL_AVAILABLE_VOLUME,
                     QUANTITY_PERCENTAGE, QUANTITY_UNITS, OWNER_APPROVER, IS_CURRENT, CHANGE_REASON)
                SELECT UUID_STRING(), %(campaign_id)s, NEW_O.CAMPAIGN_OFFER_ID, D.TOTAL_AVAILABLE_VOLUME,
                       D.QUANTITY_PERCENTAGE, D.QUANTITY_UNITS, D.OWNER_APPROVER, TRUE, %(reason)s
                FROM {SCHEMA}.DM_PADM_PRE_SIGNATURE_DETAIL AS D
                JOIN {SCHEMA}.DM_PADM_CAMPAIGN_OFFER AS OLD_O
                    ON OLD_O.CAMPAIGN_OFFER_ID = D.CAMPAIGN_OFFER_ID
                   AND OLD_O.CAMPAIGN_SOURCE_VERSION_ID = %(old_source_version_id)s
                JOIN {SCHEMA}.DM_PADM_CAMPAIGN_OFFER AS NEW_O
                    ON NEW_O.CAMPAIGN_SOURCE_VERSION_ID = %(source_version_id)s
                   AND NEW_O.OFFER_RESERVATION_CODE = OLD_O.OFFER_RESERVATION_CODE
                WHERE D.CAMPAIGN_ID = %(campaign_id)s AND D.IS_CURRENT = TRUE
                """,
                binds,
            )

            # Now retire the old (pre-reprocess) allocation and pre-sig rows.
            exec_sql(
                session,
                f"""
                UPDATE {SCHEMA}.DM_PADM_OFFER_SEGMENT_ALLOCATION
                   SET IS_CURRENT = FALSE, VALID_TO_TS = CURRENT_TIMESTAMP(),
                       CHANGE_REASON = %(reason)s, ROW_VERSION = COALESCE(ROW_VERSION, 1) + 1,
                       UPDATED_BY = CURRENT_USER(), UPDATED_TS = CURRENT_TIMESTAMP()
                 WHERE CAMPAIGN_ID = %(campaign_id)s AND IS_CURRENT = TRUE
                   AND CAMPAIGN_OFFER_ID IN (
                       SELECT CAMPAIGN_OFFER_ID FROM {SCHEMA}.DM_PADM_CAMPAIGN_OFFER
                       WHERE CAMPAIGN_SOURCE_VERSION_ID = %(old_source_version_id)s)
                """,
                binds,
            )
            exec_sql(
                session,
                f"""
                UPDATE {SCHEMA}.DM_PADM_PRE_SIGNATURE_DETAIL
                   SET IS_CURRENT = FALSE, VALID_TO_TS = CURRENT_TIMESTAMP()
                 WHERE CAMPAIGN_ID = %(campaign_id)s AND IS_CURRENT = TRUE
                   AND CAMPAIGN_OFFER_ID IN (
                       SELECT CAMPAIGN_OFFER_ID FROM {SCHEMA}.DM_PADM_CAMPAIGN_OFFER
                       WHERE CAMPAIGN_SOURCE_VERSION_ID = %(old_source_version_id)s)
                """,
                binds,
            )
            # And the old offer profile rows -- _insert_source_snapshot() only inserts the new
            # ones; without this, the old offers' profile rows stay IS_CURRENT and the count check
            # below never matches offer_count again.
            exec_sql(
                session,
                f"""
                UPDATE {SCHEMA}.DM_PADM_CAMPAIGN_OFFER_PROFILE
                   SET IS_CURRENT = FALSE
                 WHERE CAMPAIGN_ID = %(campaign_id)s AND IS_CURRENT = TRUE
                   AND CAMPAIGN_OFFER_ID IN (
                       SELECT CAMPAIGN_OFFER_ID FROM {SCHEMA}.DM_PADM_CAMPAIGN_OFFER
                       WHERE CAMPAIGN_SOURCE_VERSION_ID = %(old_source_version_id)s)
                """,
                binds,
            )

            exec_sql(
                session,
                f"""
                UPDATE {SCHEMA}.DM_PADM_CAMPAIGN_1
                   SET STATUS = 'DRAFT', SOURCE_CHANGE_PENDING_FLAG = FALSE,
                       CURRENT_SOURCE_VERSION_NUMBER = %(next_version)s,
                       CURRENT_WORKING_VERSION_NUMBER = COALESCE(CURRENT_WORKING_VERSION_NUMBER, 1) + 1,
                       ROW_VERSION = COALESCE(ROW_VERSION, 0) + 1,
                       UPDATED_BY = CURRENT_USER(), UPDATED_TS = CURRENT_TIMESTAMP()
                 WHERE CAMPAIGN_ID = %(campaign_id)s
                """,
                binds,
            )
            exec_sql(
                session,
                f"""
                INSERT INTO {SCHEMA}.DM_PADM_WORKFLOW_EVENT
                    (WORKFLOW_EVENT_ID, CAMPAIGN_ID, FROM_STATUS, TO_STATUS, EVENT_REASON, EVENT_COMMENT)
                SELECT UUID_STRING(), %(campaign_id)s, %(old_status)s, 'DRAFT', %(reason)s,
                       'ACM source data changed -- campaign reprocessed (source v' || %(next_version)s || ')'
                """,
                {**binds, "old_status": status},
            )
            exec_sql(
                session,
                f"""
                INSERT INTO {SCHEMA}.DM_PADM_CHANGE_EVENT
                    (CHANGE_EVENT_ID, CAMPAIGN_ID, ENTITY_TYPE, ENTITY_ID, CHANGE_TYPE,
                     BEFORE_VALUE, AFTER_VALUE, CHANGE_REASON)
                SELECT UUID_STRING(), %(campaign_id)s, 'CAMPAIGN_SOURCE_VERSION', %(source_version_id)s,
                       'CAMPAIGN_REPROCESSED',
                       OBJECT_CONSTRUCT('STATUS', %(old_status)s, 'SOURCE_VERSION_NUMBER', %(old_version)s),
                       OBJECT_CONSTRUCT('STATUS', 'DRAFT', 'SOURCE_VERSION_NUMBER', %(next_version)s),
                       %(reason)s
                """,
                {**binds, "old_status": status, "old_version": old_version_number},
            )

            component_count = session.sql(
                f"SELECT COUNT(*) FROM {SCHEMA}.DM_PADM_CAMPAIGN_SOURCE_COMPONENT "
                f"WHERE CAMPAIGN_ID = ? AND CAMPAIGN_SOURCE_VERSION_ID = ?",
                params=[campaign_id, source_version_id],
            ).collect()[0][0]
            offer_count = session.sql(
                f"SELECT COUNT(*) FROM {SCHEMA}.DM_PADM_CAMPAIGN_OFFER "
                f"WHERE CAMPAIGN_ID = ? AND CAMPAIGN_SOURCE_VERSION_ID = ?",
                params=[campaign_id, source_version_id],
            ).collect()[0][0]
            profile_count = session.sql(
                f"SELECT COUNT(*) FROM {SCHEMA}.DM_PADM_CAMPAIGN_OFFER_PROFILE "
                f"WHERE CAMPAIGN_ID = ? AND IS_CURRENT = TRUE",
                params=[campaign_id],
            ).collect()[0][0]
            if component_count == 0 or offer_count == 0 or profile_count != offer_count:
                raise _ActivationValidationFailed()
    except _ActivationValidationFailed:
        return campaign_id, "Reprocess validation failed. No changes were committed."

    return campaign_id, (
        f"Campaign reprocessed with the latest ACM data (source v{next_version}); status reset to DRAFT. "
        f"Offers: {offer_count}. Review the Pre Signature Page and Signature Page before resubmitting."
    )


def create_and_activate_campaign(session, reporting_month, campaign_type, reason):
    """discover_campaign() + activate_campaign() in one call."""
    campaign_id = discover_campaign(session, reporting_month, campaign_type)
    if campaign_id is None:
        raise ProcedureError("No eligible ACM offers exist for this month and campaign type.")
    return activate_campaign(session, campaign_id, reason)


def transition_status(session, campaign_id, to_status, reason, comment=None):
    """Direct SQL -- previously SP_PADM_TRANSITION_CAMPAIGN_STATUS (no longer called -- see docs/PADM_ARCHITECTURE_REFERENCE.md section 5 for what it did; sql/drop_unused_procedures.sql drops it from the database). Same validations, same tables written, same allowed transitions:
    DRAFT/IN_PROGRESS -> IN_PROGRESS, PENDING_APPROVAL -> APPROVED/REJECTED (REJECTED immediately
    bounces to DRAFT, same as before -- REJECTED is never a resting STATUS value)."""
    to_status = (to_status or "").strip().upper()
    if not reason or not reason.strip():
        raise ProcedureError("Change Reason is required.")
    reason = reason.strip()

    rows = session.sql(
        f"SELECT STATUS, CURRENT_WORKING_VERSION_NUMBER FROM {SCHEMA}.DM_PADM_CAMPAIGN_1 WHERE CAMPAIGN_ID = ?",
        params=[campaign_id],
    ).collect()
    if not rows:
        raise ProcedureError("Campaign was not found.")
    from_status, working_version = rows[0][0], rows[0][1]
    if from_status == "APPROVED":
        raise ProcedureError("Approved -- read only.")
    allowed = ((from_status in ("DRAFT", "IN_PROGRESS") and to_status == "IN_PROGRESS")
               or (from_status == "PENDING_APPROVAL" and to_status in ("APPROVED", "REJECTED")))
    if not allowed:
        raise ProcedureError(f"Transition {from_status} -> {to_status} is not allowed.")

    binds = {"campaign_id": campaign_id, "from_status": from_status, "reason": reason, "comment": comment}

    with transaction(session):
        if to_status == "IN_PROGRESS":
            next_version = working_version + 1 if from_status == "IN_PROGRESS" else working_version
            exec_sql(
                session,
                f"""
                UPDATE {SCHEMA}.DM_PADM_CAMPAIGN_1
                   SET STATUS = 'IN_PROGRESS',
                       CURRENT_WORKING_VERSION_NUMBER = CURRENT_WORKING_VERSION_NUMBER + IFF(%(from_status)s = 'IN_PROGRESS', 1, 0),
                       ROW_VERSION = ROW_VERSION + 1, UPDATED_BY = CURRENT_USER(), UPDATED_TS = CURRENT_TIMESTAMP()
                 WHERE CAMPAIGN_ID = %(campaign_id)s
                """,
                binds,
            )
            exec_sql(
                session,
                f"""
                INSERT INTO {SCHEMA}.DM_PADM_WORKFLOW_EVENT
                    (WORKFLOW_EVENT_ID, CAMPAIGN_ID, FROM_STATUS, TO_STATUS, EVENT_REASON, EVENT_COMMENT)
                SELECT UUID_STRING(), %(campaign_id)s, %(from_status)s, 'IN_PROGRESS', %(reason)s,
                       COALESCE(%(comment)s || ' ', '') || '(working version v' || %(next_version)s || ')'
                """,
                {**binds, "next_version": next_version},
            )

        elif to_status == "APPROVED":
            snap = session.sql(
                f"SELECT MAX(SIGNATURE_VERSION_NUMBER) FROM {SCHEMA}.DM_PADM_SIGNATURE_PAGE_2_SNAPSHOT "
                f"WHERE CAMPAIGN_ID = ?",
                params=[campaign_id],
            ).collect()
            snapshot_version = snap[0][0] if snap else None
            if snapshot_version is None:
                raise ProcedureError("Generate Signature Page 2 before approving.")
            exec_sql(
                session,
                f"UPDATE {SCHEMA}.DM_PADM_SIGNATURE_PAGE_2_SNAPSHOT SET SNAPSHOT_STATUS = 'APPROVED' "
                f"WHERE CAMPAIGN_ID = %(campaign_id)s AND SIGNATURE_VERSION_NUMBER = %(v)s",
                {**binds, "v": snapshot_version},
            )
            exec_sql(
                session,
                f"UPDATE {SCHEMA}.DM_PADM_SELECTION_SET SET IS_FINAL = TRUE, STATUS = 'APPROVED' "
                f"WHERE CAMPAIGN_ID = %(campaign_id)s AND IS_CURRENT = TRUE",
                binds,
            )
            exec_sql(
                session,
                f"UPDATE {SCHEMA}.DM_PADM_CAMPAIGN_1 SET STATUS = 'APPROVED', ROW_VERSION = ROW_VERSION + 1, "
                f"UPDATED_BY = CURRENT_USER(), UPDATED_TS = CURRENT_TIMESTAMP() WHERE CAMPAIGN_ID = %(campaign_id)s",
                binds,
            )
            exec_sql(
                session,
                f"""
                INSERT INTO {SCHEMA}.DM_PADM_WORKFLOW_EVENT
                    (WORKFLOW_EVENT_ID, CAMPAIGN_ID, FROM_STATUS, TO_STATUS, EVENT_REASON, EVENT_COMMENT)
                SELECT UUID_STRING(), %(campaign_id)s, %(from_status)s, 'APPROVED', %(reason)s, %(comment)s
                """,
                binds,
            )
            _change_event(
                session, campaign_id, "SIGNATURE_PAGE_2", campaign_id, "APPROVED",
                {"STATUS": from_status},
                {"STATUS": "APPROVED", "SIGNATURE_VERSION_NUMBER": snapshot_version, "WORKING_VERSION_NUMBER": working_version},
                reason,
            )

        else:  # REJECTED -- bounces straight to DRAFT, never a resting STATUS value
            exec_sql(
                session,
                f"UPDATE {SCHEMA}.DM_PADM_CAMPAIGN_1 SET STATUS = 'DRAFT', ROW_VERSION = ROW_VERSION + 1, "
                f"UPDATED_BY = CURRENT_USER(), UPDATED_TS = CURRENT_TIMESTAMP() WHERE CAMPAIGN_ID = %(campaign_id)s",
                binds,
            )
            exec_sql(
                session,
                f"""
                UPDATE {SCHEMA}.DM_PADM_SIGNATURE_PAGE_2_SNAPSHOT SET SNAPSHOT_STATUS = 'REJECTED'
                 WHERE CAMPAIGN_ID = %(campaign_id)s
                   AND SIGNATURE_VERSION_NUMBER = (SELECT MAX(SIGNATURE_VERSION_NUMBER)
                                                    FROM {SCHEMA}.DM_PADM_SIGNATURE_PAGE_2_SNAPSHOT
                                                    WHERE CAMPAIGN_ID = %(campaign_id)s)
                """,
                binds,
            )
            exec_sql(
                session,
                f"""
                INSERT INTO {SCHEMA}.DM_PADM_WORKFLOW_EVENT
                    (WORKFLOW_EVENT_ID, CAMPAIGN_ID, FROM_STATUS, TO_STATUS, EVENT_REASON, EVENT_COMMENT)
                SELECT UUID_STRING(), %(campaign_id)s, %(from_status)s, 'REJECTED', %(reason)s, %(comment)s
                """,
                binds,
            )
            exec_sql(
                session,
                f"""
                INSERT INTO {SCHEMA}.DM_PADM_WORKFLOW_EVENT
                    (WORKFLOW_EVENT_ID, CAMPAIGN_ID, FROM_STATUS, TO_STATUS, EVENT_REASON, EVENT_COMMENT)
                SELECT UUID_STRING(), %(campaign_id)s, 'REJECTED', 'DRAFT', %(reason)s,
                       'Returned to draft after rejection'
                """,
                binds,
            )

    return f"Campaign moved to {'DRAFT (rejected)' if to_status == 'REJECTED' else to_status}."


def workflow_history(session, campaign_id):
    return df(
        session,
        f"""
        SELECT EVENT_TS, FROM_STATUS, TO_STATUS, EVENT_REASON, EVENT_COMMENT, EVENT_BY
        FROM {SCHEMA}.DM_PADM_WORKFLOW_EVENT WHERE CAMPAIGN_ID = %(c)s ORDER BY EVENT_TS DESC
        """,
        {"c": campaign_id},
    )


def change_history(session, campaign_id, entity_types=None, limit=200):
    filter_sql = ""
    params = {"c": campaign_id, "n": limit}
    if entity_types:
        filter_sql = "AND ENTITY_TYPE IN (" + ", ".join(f"%(e{i})s" for i in range(len(entity_types))) + ")"
        params.update({f"e{i}": e for i, e in enumerate(entity_types)})
    return df(
        session,
        f"""
        SELECT CHANGED_AT, CHANGED_BY, ENTITY_TYPE, CHANGE_TYPE, CHANGE_REASON,
               TO_VARCHAR(BEFORE_VALUE) AS BEFORE_VALUE, TO_VARCHAR(AFTER_VALUE) AS AFTER_VALUE
        FROM {SCHEMA}.DM_PADM_CHANGE_EVENT
        WHERE CAMPAIGN_ID = %(c)s {filter_sql}
        ORDER BY CHANGED_AT DESC LIMIT %(n)s
        """,
        params,
    )


def previous_campaign(session, campaign_id):
    """Most recent earlier campaign (same type first, then any type). Empty frame if none."""
    return df(
        session,
        f"""
        SELECT P.CAMPAIGN_ID, P.CAMPAIGN_DISPLAY_NAME, P.REPORTING_MONTH, P.CAMPAIGN_TYPE
        FROM {SCHEMA}.DM_PADM_CAMPAIGN_1 AS C
        JOIN {SCHEMA}.DM_PADM_CAMPAIGN_1 AS P
          ON P.REPORTING_MONTH < C.REPORTING_MONTH OR (P.REPORTING_MONTH = C.REPORTING_MONTH
             AND P.CAMPAIGN_SEQUENCE < C.CAMPAIGN_SEQUENCE)
        WHERE C.CAMPAIGN_ID = %(c)s AND P.STATUS <> 'NEW'
        ORDER BY IFF(P.CAMPAIGN_TYPE = C.CAMPAIGN_TYPE, 0, 1), P.REPORTING_MONTH DESC, P.CAMPAIGN_SEQUENCE DESC
        LIMIT 1
        """,
        {"c": campaign_id},
    )


# ===========================================================================
# Signature page (Tabs 2 and 7)
# ===========================================================================

def campaigns_for_month(session, reporting_month):
    """Both campaigns (Main and/or Remail, whichever exist) for an explicit reporting month --
    Pre Signature Page's own month/year picker uses this to look a month up directly, rather than
    only following whichever campaign is active elsewhere in the app. Same columns as
    campaign_header(); Main sorts first when both exist."""
    return df(
        session,
        f"""
        SELECT CAMPAIGN_ID, CAMPAIGN_DISPLAY_NAME, REPORTING_MONTH, CAMPAIGN_TYPE, STATUS,
               SOURCE_MIN_MAIL_DATE, SOURCE_MAX_MAIL_DATE, SOURCE_CHANGE_PENDING_FLAG,
               CURRENT_WORKING_VERSION_NUMBER, ROW_VERSION
        FROM {SCHEMA}.VW_PADM_CAMPAIGN_CURRENT WHERE REPORTING_MONTH = %(m)s
        ORDER BY CASE CAMPAIGN_TYPE WHEN 'MAIN' THEN 0 ELSE 1 END
        """,
        {"m": reporting_month},
    )
