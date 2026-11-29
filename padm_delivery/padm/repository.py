"""All SQL access for the PADM dashboard (reads and writes). Writes either CALL a SP_PADM_*
procedure or run inside db.transaction; every user write carries a CHANGE_REASON and refuses
APPROVED (read-only) campaigns."""

import hashlib
import json
import uuid

from padm.db import ACM, SCHEMA, ProcedureError, call_proc, df, exec_sql, rows_affected, transaction

READ_ONLY_STATUS = "APPROVED"
STALE_MESSAGE = "Record changed by another user -- reload."


def _values(row_count, column_count):
    row = "(" + ", ".join(["?"] * column_count) + ")"
    return ", ".join([row] * row_count)


def _assert_editable(session, campaign_id):
    status = campaign_status(session, campaign_id)
    if status is None:
        raise ProcedureError("Campaign was not found.")
    if status == READ_ONLY_STATUS:
        raise ProcedureError("Approved -- read only.")


def _change_event(session, campaign_id, entity_type, entity_id, change_type, before, after, reason):
    # CHANGED_BY/CHANGED_AT set explicitly -- relying on a table default for these left them blank
    # on the Campaign and Pre Signature Page audit expanders.
    exec_sql(
        session,
        f"""
        INSERT INTO {SCHEMA}.DM_PADM_CHANGE_EVENT
            (CHANGE_EVENT_ID, CAMPAIGN_ID, ENTITY_TYPE, ENTITY_ID, CHANGE_TYPE, BEFORE_VALUE, AFTER_VALUE,
             CHANGE_REASON, CHANGED_BY, CHANGED_AT)
        SELECT UUID_STRING(), %(c)s, %(et)s, %(eid)s, %(ct)s, PARSE_JSON(%(b)s), PARSE_JSON(%(a)s), %(r)s,
               CURRENT_USER(), CURRENT_TIMESTAMP()
        """,
        {"c": campaign_id, "et": entity_type, "eid": str(entity_id), "ct": change_type,
         "b": json.dumps(before, default=str) if before is not None else None,
         "a": json.dumps(after, default=str) if after is not None else None, "r": reason},
    )

# ===============================================================================================
# Campaign (Tab 1) and header
# ===============================================================================================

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
    previously SP_PADM_ACTIVATE_CAMPAIGN (still in sql/procedures.sql for reference, no longer
    called); same validations, same tables written, same one-transaction atomicity."""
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
    """Direct SQL -- previously SP_PADM_TRANSITION_CAMPAIGN_STATUS (still in sql/procedures.sql for
    reference, no longer called). Same validations, same tables written, same allowed transitions:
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

def signature_live(session, campaign_id):
    # ORDER BY is restricted to columns VW_PADM_SIGNATURE_PAGE_LIVE actually outputs.
    return df(
        session,
        f"""
        SELECT * FROM {SCHEMA}.VW_PADM_SIGNATURE_PAGE_LIVE WHERE CAMPAIGN_ID = %(c)s
        ORDER BY ANNUAL_FEE, POPULATION_DESCRIPTION NULLS LAST, SEGMENT_DESCRIPTION NULLS LAST, CAMPAIGN_OFFER_ID
        """,
        {"c": campaign_id},
    )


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


def signature_live_for_month(session, campaign_ids):
    """Like signature_live(), across more than one campaign at once; CAMPAIGN_ID tells rows apart."""
    ids = list(campaign_ids)
    placeholders = ", ".join(["?"] * len(ids))
    return df(
        session,
        f"""
        SELECT * FROM {SCHEMA}.VW_PADM_SIGNATURE_PAGE_LIVE WHERE CAMPAIGN_ID IN ({placeholders})
        ORDER BY ANNUAL_FEE, POPULATION_DESCRIPTION NULLS LAST, SEGMENT_DESCRIPTION NULLS LAST, CAMPAIGN_OFFER_ID
        """,
        ids,
    )


def pre_signature_detail(session, campaign_ids):
    """Current Volume/Quantity/Owner-Approver for these campaigns' offers. campaign_ids: one or more
    ids. CREATED_TS/CREATED_BY let a caller pick the most recent row (if more than one IS_CURRENT row
    ever exists for the same offer) and show who saved it."""
    ids = list(campaign_ids)
    placeholders = ", ".join(["?"] * len(ids))
    return df(
        session,
        f"""
        SELECT CAMPAIGN_OFFER_ID, TOTAL_AVAILABLE_VOLUME, QUANTITY_PERCENTAGE, QUANTITY_UNITS,
               OWNER_APPROVER, CREATED_TS, CREATED_BY
        FROM {SCHEMA}.DM_PADM_PRE_SIGNATURE_DETAIL WHERE CAMPAIGN_ID IN ({placeholders}) AND IS_CURRENT = TRUE
        """,
        ids,
    )


def previous_pre_signature_detail(session, campaign_id):
    """Same fields from the previous campaign, keyed by OFFER_RESERVATION_CODE (CAMPAIGN_OFFER_ID
    is a fresh snapshot each campaign, so it can't be used to match). Empty if no prior campaign."""
    prior = previous_campaign(session, campaign_id)
    if prior.empty:
        return pd.DataFrame()
    return df(
        session,
        f"""
        SELECT O.OFFER_RESERVATION_CODE, D.TOTAL_AVAILABLE_VOLUME, D.QUANTITY_PERCENTAGE,
               D.QUANTITY_UNITS, D.OWNER_APPROVER
        FROM {SCHEMA}.DM_PADM_PRE_SIGNATURE_DETAIL AS D
        JOIN {SCHEMA}.DM_PADM_CAMPAIGN_OFFER AS O ON O.CAMPAIGN_OFFER_ID = D.CAMPAIGN_OFFER_ID
        WHERE D.CAMPAIGN_ID = %(p)s AND D.IS_CURRENT = TRUE
        """,
        {"p": prior.iloc[0]["CAMPAIGN_ID"]},
    )


def save_pre_signature_detail(session, rows, reason):
    """rows: [{CAMPAIGN_ID, CAMPAIGN_OFFER_ID, TOTAL_AVAILABLE_VOLUME, QUANTITY_PERCENTAGE,
    QUANTITY_UNITS, OWNER_APPROVER}, ...], can span more than one campaign. Soft-versions per offer.
    A campaign that's APPROVED is skipped (not failed) -- the return message reports the count."""
    if not rows:
        return "Nothing to save."
    by_campaign = {}
    for r in rows:
        by_campaign.setdefault(r["CAMPAIGN_ID"], []).append(r)

    saved_count, skipped_count = 0, 0
    for campaign_id, campaign_rows in by_campaign.items():
        status = campaign_status(session, campaign_id)
        if status is None or status == READ_ONLY_STATUS:
            skipped_count += len(campaign_rows)
            continue
        offer_ids = [str(r["CAMPAIGN_OFFER_ID"]) for r in campaign_rows]
        before_rows = session.sql(
            f"""
            SELECT CAMPAIGN_OFFER_ID, TOTAL_AVAILABLE_VOLUME, QUANTITY_PERCENTAGE, QUANTITY_UNITS, OWNER_APPROVER
            FROM {SCHEMA}.DM_PADM_PRE_SIGNATURE_DETAIL
            WHERE CAMPAIGN_ID = ? AND CAMPAIGN_OFFER_ID IN ({", ".join(["?"] * len(offer_ids))}) AND IS_CURRENT = TRUE
            """,
            params=[campaign_id, *offer_ids],
        ).collect()
        before_by_offer = {str(row["CAMPAIGN_OFFER_ID"]): row.as_dict() for row in before_rows}

        with transaction(session):
            exec_sql(
                session,
                f"""
                UPDATE {SCHEMA}.DM_PADM_PRE_SIGNATURE_DETAIL
                SET IS_CURRENT = FALSE, VALID_TO_TS = CURRENT_TIMESTAMP()
                WHERE CAMPAIGN_ID = ? AND CAMPAIGN_OFFER_ID IN ({", ".join(["?"] * len(offer_ids))}) AND IS_CURRENT = TRUE
                """,
                [campaign_id, *offer_ids],
            )
            # Snowflake refuses UUID_STRING() inside VALUES(...) but allows it in a SELECT list.
            select_rows = " UNION ALL ".join(
                ["SELECT UUID_STRING(), ?, ?, ?, ?, ?, ?, TRUE, ?"] * len(campaign_rows))
            binds = []
            for r in campaign_rows:
                binds += [campaign_id, r["CAMPAIGN_OFFER_ID"], r["TOTAL_AVAILABLE_VOLUME"],
                          r["QUANTITY_PERCENTAGE"], r["QUANTITY_UNITS"], r["OWNER_APPROVER"], reason]
            exec_sql(
                session,
                f"""
                INSERT INTO {SCHEMA}.DM_PADM_PRE_SIGNATURE_DETAIL
                    (PRE_SIGNATURE_DETAIL_ID, CAMPAIGN_ID, CAMPAIGN_OFFER_ID, TOTAL_AVAILABLE_VOLUME,
                     QUANTITY_PERCENTAGE, QUANTITY_UNITS, OWNER_APPROVER, IS_CURRENT, CHANGE_REASON)
                {select_rows}
                """,
                binds,
            )
            for r in campaign_rows:
                after = {"TOTAL_AVAILABLE_VOLUME": r["TOTAL_AVAILABLE_VOLUME"],
                          "QUANTITY_PERCENTAGE": r["QUANTITY_PERCENTAGE"],
                          "QUANTITY_UNITS": r["QUANTITY_UNITS"], "OWNER_APPROVER": r["OWNER_APPROVER"]}
                _change_event(session, campaign_id, "PRE_SIGNATURE_DETAIL", r["CAMPAIGN_OFFER_ID"],
                               "SAVED", before_by_offer.get(str(r["CAMPAIGN_OFFER_ID"])), after, reason)
        saved_count += len(campaign_rows)

    if skipped_count:
        return (f"Saved tracking fields for {saved_count} offer(s). "
                f"Skipped {skipped_count} offer(s) on a campaign that's read-only (approved).")
    return f"Saved tracking fields for {saved_count} offer(s)."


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
    """Direct SQL -- previously SP_PADM_RUN_CALCULATION (still in sql/procedures.sql for reference,
    no longer called). Snapshots VW_PADM_SEGMENT_CALCULATION_CURRENT into a new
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
    """Direct SQL -- previously SP_PADM_GENERATE_SIGNATURE_PAGE_2 (still in sql/procedures.sql for
    reference, no longer called). Wraps VW_PADM_SIGNATURE_PAGE_ALL's INSERT with version numbering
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

def assumption_definitions(session):
    return df(
        session,
        f"""
        SELECT * FROM {SCHEMA}.DM_PADM_ASSUMPTION_DEFINITION
        WHERE ACTIVE_FLAG = TRUE ORDER BY DISPLAY_SEQUENCE, ASSUMPTION_CODE
        """,
    )


def campaign_assumption_current(session, campaign_id):
    return df(session, f"SELECT * FROM {SCHEMA}.VW_PADM_CAMPAIGN_ASSUMPTION_CURRENT WHERE CAMPAIGN_ID = %(c)s",
               {"c": campaign_id})


def campaign_assumption_history(session, campaign_id):
    return df(
        session,
        f"""
        SELECT VERSION_NUMBER, CPP, UNIT_COST, NBR, UNWIND_RATE, CHANGE_REASON, CREATED_BY, CREATED_TS, IS_CURRENT
        FROM {SCHEMA}.DM_PADM_CAMPAIGN_ASSUMPTION_VERSION WHERE CAMPAIGN_ID = %(c)s ORDER BY VERSION_NUMBER
        """,
        {"c": campaign_id},
    )


def default_campaign_assumption(session, campaign_id):
    """Defaults for a campaign without assumptions: the previous campaign's current version,
    else the same month of the previous year. Returns (frame, source description)."""
    prior = previous_campaign(session, campaign_id)
    if not prior.empty:
        values = campaign_assumption_current(session, prior.iloc[0]["CAMPAIGN_ID"])
        if not values.empty:
            return values, f"previous campaign ({prior.iloc[0]['CAMPAIGN_DISPLAY_NAME']})"
    last_year = df(
        session,
        f"""
        SELECT A.*, P.CAMPAIGN_DISPLAY_NAME
        FROM {SCHEMA}.DM_PADM_CAMPAIGN_1 AS C
        JOIN {SCHEMA}.DM_PADM_CAMPAIGN_1 AS P
          ON P.REPORTING_MONTH = DATEADD(YEAR, -1, C.REPORTING_MONTH) AND P.CAMPAIGN_TYPE = C.CAMPAIGN_TYPE
        JOIN {SCHEMA}.VW_PADM_CAMPAIGN_ASSUMPTION_CURRENT AS A ON A.CAMPAIGN_ID = P.CAMPAIGN_ID
        WHERE C.CAMPAIGN_ID = %(c)s
        """,
        {"c": campaign_id},
    )
    if not last_year.empty:
        return last_year, f"previous year ({last_year.iloc[0]['CAMPAIGN_DISPLAY_NAME']})"
    return last_year, None


def segment_assumption_current(session, campaign_id, segment_id):
    return df(
        session,
        f"SELECT * FROM {SCHEMA}.VW_PADM_SEGMENT_ASSUMPTION_CURRENT WHERE CAMPAIGN_ID = %(c)s AND SEGMENT_ID = %(s)s",
        {"c": campaign_id, "s": segment_id},
    )


def default_segment_assumption(session, campaign_id, segment_id):
    """Same segment's current overrides on the previous campaign, if any."""
    prior = previous_campaign(session, campaign_id)
    if prior.empty:
        return segment_assumption_current(session, "", segment_id), None
    values = segment_assumption_current(session, prior.iloc[0]["CAMPAIGN_ID"], segment_id)
    return values, (f"previous campaign ({prior.iloc[0]['CAMPAIGN_DISPLAY_NAME']})" if not values.empty else None)


def segment_assumption_history(session, campaign_id, segment_id):
    return df(
        session,
        f"""
        SELECT VERSION_NUMBER, UNIT_COST_OVERRIDE AS UNIT_COST, NBR_OVERRIDE AS NBR, UNWIND_RATE_OVERRIDE AS UNWIND_RATE,
               RATE_ADJUSTMENT_OVERRIDE AS RATE_ADJUSTMENT, SEASONALITY_REDUCTION_OVERRIDE AS SEASONALITY_REDUCTION,
               UNWIND_RATE_ADJUSTMENT_OVERRIDE AS UNWIND_RATE_ADJUSTMENT,
               CHANGE_REASON, CREATED_BY, CREATED_TS, IS_CURRENT
        FROM {SCHEMA}.DM_PADM_SEGMENT_ASSUMPTION_VERSION
        WHERE CAMPAIGN_ID = %(c)s AND SEGMENT_ID = %(s)s ORDER BY VERSION_NUMBER
        """,
        {"c": campaign_id, "s": segment_id},
    )


def save_campaign_assumption(session, campaign_id, values, expected_version, reason):
    """values: stored-unit dict keyed CPP / UNIT_COST / NBR / UNWIND_RATE (only UNIT_COST is ever
    set from the UI now -- the other three are kept here only so old history stays readable).
    Direct SQL -- previously SP_PADM_SAVE_CAMPAIGN_ASSUMPTION (still in sql/procedures.sql for
    reference, no longer called). Same validations, same versioning, same tables written."""
    if not reason or not reason.strip():
        raise ProcedureError("Change Reason is required.")
    reason = reason.strip()
    cpp, unit_cost, nbr, unwind_rate = values.get("CPP"), values.get("UNIT_COST"), values.get("NBR"), values.get("UNWIND_RATE")
    if any(v is not None and v < 0 for v in (cpp, unit_cost, nbr, unwind_rate)):
        raise ProcedureError("CPP, Unit Cost, NBR and Unwind Rate must be >= 0.")

    rows = session.sql(f"SELECT STATUS FROM {SCHEMA}.DM_PADM_CAMPAIGN_1 WHERE CAMPAIGN_ID = ?",
                        params=[campaign_id]).collect()
    if not rows:
        raise ProcedureError("Campaign was not found.")
    if rows[0][0] == "APPROVED":
        raise ProcedureError("Approved -- read only.")

    current_version = session.sql(
        f"SELECT COALESCE(MAX(VERSION_NUMBER), 0) FROM {SCHEMA}.DM_PADM_CAMPAIGN_ASSUMPTION_VERSION "
        f"WHERE CAMPAIGN_ID = ?", params=[campaign_id],
    ).collect()[0][0]
    if expected_version is not None and current_version != expected_version:
        raise ProcedureError(STALE_MESSAGE)
    next_version = current_version + 1

    before = session.sql(
        f"SELECT VERSION_NUMBER, NBR, UNWIND_RATE FROM {SCHEMA}.DM_PADM_CAMPAIGN_ASSUMPTION_VERSION "
        f"WHERE CAMPAIGN_ID = ? AND IS_CURRENT = TRUE", params=[campaign_id],
    ).collect()
    before_values = before[0].as_dict() if before else None
    binds = {"campaign_id": campaign_id, "next_version": next_version, "reason": reason,
             "cpp": cpp, "unit_cost": unit_cost, "nbr": nbr, "unwind_rate": unwind_rate}

    with transaction(session):
        _change_event(session, campaign_id, "CAMPAIGN_ASSUMPTION", campaign_id, "VERSION_CREATED",
                      before_values, {"VERSION_NUMBER": next_version, "CPP": cpp, "UNIT_COST": unit_cost,
                                      "NBR": nbr, "UNWIND_RATE": unwind_rate}, reason)
        exec_sql(
            session,
            f"""
            INSERT INTO {SCHEMA}.DM_PADM_CAMPAIGN_ASSUMPTION_VERSION
                (CAMPAIGN_ASSUMPTION_VERSION_ID, CAMPAIGN_ID, VERSION_NUMBER, CPP, UNIT_COST, NBR, UNWIND_RATE,
                 RATE_ADJUSTMENT, SEASONALITY_REDUCTION, UNWIND_RATE_ADJUSTMENT,
                 IS_CURRENT, CHANGE_REASON, ROW_VERSION, UPDATED_BY, UPDATED_TS)
            SELECT UUID_STRING(), %(campaign_id)s, %(next_version)s, %(cpp)s, %(unit_cost)s, %(nbr)s, %(unwind_rate)s,
                   P.RATE_ADJUSTMENT, P.SEASONALITY_REDUCTION, P.UNWIND_RATE_ADJUSTMENT,
                   TRUE, %(reason)s, %(next_version)s, CURRENT_USER(), CURRENT_TIMESTAMP()
            FROM (SELECT 1 AS K) AS D
            LEFT JOIN {SCHEMA}.DM_PADM_CAMPAIGN_ASSUMPTION_VERSION AS P
                   ON P.CAMPAIGN_ID = %(campaign_id)s AND P.IS_CURRENT = TRUE
            """,
            binds,
        )
        exec_sql(
            session,
            f"""
            UPDATE {SCHEMA}.DM_PADM_CAMPAIGN_ASSUMPTION_VERSION
               SET IS_CURRENT = (VERSION_NUMBER = %(next_version)s),
                   EFFECTIVE_TO_TS = IFF(VERSION_NUMBER = %(next_version)s, NULL, CURRENT_TIMESTAMP())
             WHERE CAMPAIGN_ID = %(campaign_id)s AND (IS_CURRENT = TRUE OR VERSION_NUMBER = %(next_version)s)
            """,
            binds,
        )
    return f"Campaign assumption version {next_version} saved."


def save_segment_assumption(session, campaign_id, segment_id, values, expected_version, reason):
    """values: stored-unit dict keyed by assumption code; missing/None = inherit. Direct SQL --
    previously SP_PADM_SAVE_SEGMENT_ASSUMPTION (still in sql/procedures.sql for reference, no
    longer called). Same validations, same versioning, same tables written. Unlike
    save_segment_cpp_override() (Signature Page's CPP-only editor), this one is a full
    replace -- every field is taken from `values` as given, nothing carried forward -- for
    Segment Viewer's own assumption form, which always submits all seven fields together."""
    if not reason or not reason.strip():
        raise ProcedureError("Change Reason is required.")
    reason = reason.strip()
    cpp, unit_cost = values.get("CPP"), values.get("UNIT_COST")
    nbr, unwind_rate = values.get("NBR"), values.get("UNWIND_RATE")
    rate_adj, season_adj = values.get("RATE_ADJUSTMENT"), values.get("SEASONALITY_REDUCTION")
    unwind_adj = values.get("UNWIND_RATE_ADJUSTMENT")
    if any(v is not None and v < 0 for v in (cpp, unit_cost, nbr, unwind_rate)):
        raise ProcedureError("CPP, Unit Cost, NBR and Unwind Rate must be >= 0.")
    if season_adj is not None and not (-1 <= season_adj <= 1):
        raise ProcedureError("Seasonality Rate Adjustment must be between -100% and 100%.")

    rows = session.sql(f"SELECT STATUS FROM {SCHEMA}.DM_PADM_CAMPAIGN_1 WHERE CAMPAIGN_ID = ?",
                        params=[campaign_id]).collect()
    if not rows:
        raise ProcedureError("Campaign was not found.")
    if rows[0][0] == "APPROVED":
        raise ProcedureError("Approved -- read only.")

    current_version = session.sql(
        f"SELECT COALESCE(MAX(VERSION_NUMBER), 0) FROM {SCHEMA}.DM_PADM_SEGMENT_ASSUMPTION_VERSION "
        f"WHERE CAMPAIGN_ID = ? AND SEGMENT_ID = ?", params=[campaign_id, segment_id],
    ).collect()[0][0]
    if expected_version is not None and current_version != expected_version:
        raise ProcedureError(STALE_MESSAGE)
    next_version = current_version + 1

    before = session.sql(
        f"SELECT CPP_OVERRIDE, UNIT_COST_OVERRIDE, NBR_OVERRIDE, UNWIND_RATE_OVERRIDE, "
        f"RATE_ADJUSTMENT_OVERRIDE, SEASONALITY_REDUCTION_OVERRIDE, UNWIND_RATE_ADJUSTMENT_OVERRIDE "
        f"FROM {SCHEMA}.DM_PADM_SEGMENT_ASSUMPTION_VERSION WHERE CAMPAIGN_ID = ? AND SEGMENT_ID = ? AND IS_CURRENT = TRUE",
        params=[campaign_id, segment_id],
    ).collect()
    before_values = before[0].as_dict() if before else None
    binds = {"campaign_id": campaign_id, "segment_id": segment_id, "next_version": next_version, "reason": reason,
             "cpp_override": cpp, "unit_cost_override": unit_cost, "nbr_override": nbr,
             "unwind_rate_override": unwind_rate, "rate_adjustment_override": rate_adj,
             "seasonality_reduction_override": season_adj, "unwind_rate_adjustment_override": unwind_adj}

    with transaction(session):
        _change_event(session, campaign_id, "SEGMENT_ASSUMPTION", segment_id, "VERSION_CREATED",
                      before_values,
                      {"VERSION_NUMBER": next_version, "CPP": cpp, "UNIT_COST": unit_cost, "NBR": nbr,
                       "UNWIND_RATE": unwind_rate, "RATE_ADJUSTMENT": rate_adj,
                       "SEASONALITY_REDUCTION": season_adj, "UNWIND_RATE_ADJUSTMENT": unwind_adj},
                      reason)
        exec_sql(
            session,
            f"""
            INSERT INTO {SCHEMA}.DM_PADM_SEGMENT_ASSUMPTION_VERSION
                (SEGMENT_ASSUMPTION_VERSION_ID, CAMPAIGN_ID, SEGMENT_ID, VERSION_NUMBER,
                 CPP_OVERRIDE, UNIT_COST_OVERRIDE, NBR_OVERRIDE, UNWIND_RATE_OVERRIDE,
                 RATE_ADJUSTMENT_OVERRIDE, SEASONALITY_REDUCTION_OVERRIDE, UNWIND_RATE_ADJUSTMENT_OVERRIDE,
                 IS_CURRENT, CHANGE_REASON, ROW_VERSION, UPDATED_BY, UPDATED_TS)
            SELECT UUID_STRING(), %(campaign_id)s, %(segment_id)s, %(next_version)s,
                   %(cpp_override)s, %(unit_cost_override)s, %(nbr_override)s, %(unwind_rate_override)s,
                   %(rate_adjustment_override)s, %(seasonality_reduction_override)s, %(unwind_rate_adjustment_override)s,
                   FALSE, %(reason)s, %(next_version)s, CURRENT_USER(), CURRENT_TIMESTAMP()
            """,
            binds,
        )
        exec_sql(
            session,
            f"""
            UPDATE {SCHEMA}.DM_PADM_SEGMENT_ASSUMPTION_VERSION
               SET IS_CURRENT = (VERSION_NUMBER = %(next_version)s),
                   EFFECTIVE_TO_TS = IFF(VERSION_NUMBER = %(next_version)s, NULL, CURRENT_TIMESTAMP())
             WHERE CAMPAIGN_ID = %(campaign_id)s AND SEGMENT_ID = %(segment_id)s
               AND (IS_CURRENT = TRUE OR VERSION_NUMBER = %(next_version)s)
            """,
            binds,
        )
    return f"Segment assumption version {next_version} saved."


_SEGMENT_OVERRIDE_FIELDS = [
    "CPP_OVERRIDE", "UNIT_COST_OVERRIDE", "NBR_OVERRIDE", "UNWIND_RATE_OVERRIDE",
    "RATE_ADJUSTMENT_OVERRIDE", "SEASONALITY_REDUCTION_OVERRIDE", "UNWIND_RATE_ADJUSTMENT_OVERRIDE",
]


def save_segment_cpp_override(session, campaign_id, segment_id, cpp_value, reason):
    """CPP manual-input on Signature Page (per the sign-off proposal -- CPP is entered there, not
    derived). Direct SQL, not SP_PADM_SAVE_SEGMENT_ASSUMPTION -- same versioning, but touches only
    CPP_OVERRIDE and carries every other override field forward unchanged, since Segment Viewer
    (where those are set) is a separate, later page."""
    _assert_editable(session, campaign_id)
    if not reason or not reason.strip():
        raise ProcedureError("Change Reason is required.")
    if cpp_value is not None and cpp_value < 0:
        raise ProcedureError("CPP must be >= 0.")

    current = segment_assumption_current(session, campaign_id, segment_id)
    current_row = current.iloc[0].to_dict() if not current.empty else {}
    next_version = int(current_row.get("VERSION_NUMBER") or 0) + 1
    carried = {f: current_row.get(f) for f in _SEGMENT_OVERRIDE_FIELDS}
    carried["CPP_OVERRIDE"] = cpp_value
    binds = {"campaign_id": campaign_id, "segment_id": segment_id, "next_version": next_version,
             "reason": reason.strip(), **{f.lower(): carried[f] for f in _SEGMENT_OVERRIDE_FIELDS}}

    with transaction(session):
        _change_event(session, campaign_id, "SEGMENT_ASSUMPTION", segment_id, "CPP_OVERRIDE_SAVED",
                      {"CPP_OVERRIDE": current_row.get("CPP_OVERRIDE")}, {"CPP_OVERRIDE": cpp_value}, reason)
        exec_sql(
            session,
            f"""
            INSERT INTO {SCHEMA}.DM_PADM_SEGMENT_ASSUMPTION_VERSION
                (SEGMENT_ASSUMPTION_VERSION_ID, CAMPAIGN_ID, SEGMENT_ID, VERSION_NUMBER,
                 CPP_OVERRIDE, UNIT_COST_OVERRIDE, NBR_OVERRIDE, UNWIND_RATE_OVERRIDE,
                 RATE_ADJUSTMENT_OVERRIDE, SEASONALITY_REDUCTION_OVERRIDE, UNWIND_RATE_ADJUSTMENT_OVERRIDE,
                 IS_CURRENT, CHANGE_REASON, ROW_VERSION, UPDATED_BY, UPDATED_TS)
            SELECT UUID_STRING(), %(campaign_id)s, %(segment_id)s, %(next_version)s,
                   %(cpp_override)s, %(unit_cost_override)s, %(nbr_override)s, %(unwind_rate_override)s,
                   %(rate_adjustment_override)s, %(seasonality_reduction_override)s, %(unwind_rate_adjustment_override)s,
                   FALSE, %(reason)s, %(next_version)s, CURRENT_USER(), CURRENT_TIMESTAMP()
            """,
            binds,
        )
        exec_sql(
            session,
            f"""
            UPDATE {SCHEMA}.DM_PADM_SEGMENT_ASSUMPTION_VERSION
               SET IS_CURRENT = (VERSION_NUMBER = %(next_version)s),
                   EFFECTIVE_TO_TS = IFF(VERSION_NUMBER = %(next_version)s, NULL, CURRENT_TIMESTAMP())
             WHERE CAMPAIGN_ID = %(campaign_id)s AND SEGMENT_ID = %(segment_id)s
               AND (IS_CURRENT = TRUE OR VERSION_NUMBER = %(next_version)s)
            """,
            binds,
        )
    return f"CPP saved (version {next_version})."


# ===========================================================================
# Segments (Tab 3)
# ===========================================================================

def score_range_rules(session):
    return df(
        session,
        f"""
        SELECT SCORE_TYPE, SCORE_RANGE_CODE, SCORE_MIN, SCORE_MAX, DISPLAY_SEQUENCE
        FROM {SCHEMA}.DM_PADM_SCORE_RANGE_RULE_1
        WHERE ACTIVE_FLAG = TRUE AND CURRENT_DATE() >= VALID_FROM AND (VALID_TO IS NULL OR CURRENT_DATE() < VALID_TO)
        ORDER BY SCORE_TYPE, DISPLAY_SEQUENCE, SCORE_MIN
        """,
    )


def source_names(session):
    return df(
        session,
        f"""
        SELECT DISTINCT UPPER(SOURCE_NAME) AS SOURCE_NAME FROM (
            SELECT SOURCE_NAME FROM {SCHEMA}.DM_PADM_POPULATION_GROUP_RULE WHERE ACTIVE_FLAG = TRUE
            UNION ALL SELECT SOURCE_NAME FROM {SCHEMA}.DM_PADM_SEGMENT_1 WHERE ACTIVE_FLAG = TRUE
        ) WHERE SOURCE_NAME IS NOT NULL ORDER BY 1
        """,
    )


def dropdown_values(session):
    """Distinct ACM values mailed in the last 60 days, as {FIELD_NAME: [values]}."""
    frame = df(session, f"SELECT FIELD_NAME, FIELD_VALUE FROM {SCHEMA}.VW_PADM_SEGMENT_DROPDOWN_60D ORDER BY 1, 2")
    return {name: group["FIELD_VALUE"].tolist() for name, group in frame.groupby("FIELD_NAME")}


def segments_master(session):
    return df(session, f"SELECT * FROM {SCHEMA}.DM_PADM_SEGMENT_1 WHERE ACTIVE_FLAG = TRUE ORDER BY SEGMENT_NAME")


def segment_key(source_name, score_type, score_min, score_max):
    """SOURCE_NAME/SCORE_TYPE/SCORE_MIN/SCORE_MAX. Must match DM_PADM_SEGMENT_1.SEGMENT_KEY exactly."""
    return f"{(source_name or '').upper()}|{score_type.upper()}|{int(score_min)}|{int(score_max)}"


def campaign_segment_key(campaign_id, segment_id):
    """Must match DM_PADM_CAMPAIGN_SEGMENT_1.CAMPAIGN_SEGMENT_KEY exactly."""
    return f"{campaign_id}|{segment_id}"


def find_segment(session, score_type, score_min, score_max, source_name):
    return df(
        session,
        f"SELECT * FROM {SCHEMA}.DM_PADM_SEGMENT_1 WHERE ACTIVE_FLAG = TRUE AND SEGMENT_KEY = %(k)s",
        {"k": segment_key(source_name, score_type, score_min, score_max)},
    )


def discover_segments(session):
    """Insert-only MERGE from VW_PADM_SEGMENT_SOURCE_CANDIDATE into DM_PADM_SEGMENT_1, matched on
    find_segment()'s natural key. Never updates an existing segment -- there's no flag to tell a
    dashboard-curated row from a source-derived one, so insert-only is the safe choice. Returns the
    count of new segments inserted."""
    rows = exec_sql(
        session,
        f"""
        MERGE INTO {SCHEMA}.DM_PADM_SEGMENT_1 AS T
        USING (
            SELECT SUGGESTED_SEGMENT_NAME AS SEGMENT_NAME, SOURCE AS SOURCE_NAME,
                   BUREAU_SCORE_TYPE AS SCORE_TYPE, SCORE_MIN, SCORE_MAX,
                   COALESCE(PROSPECT_SEGMENT_TYPE, 'ALL') AS PROSPECT_SEGMENT_TYPE,
                   ANNUAL_FEE, NETWORK, MLA_FLAG, RESPONSE_MODEL_TYPE, RISK_SCORE_TYPE, MAIL_REMAIL,
                   UPPER(SOURCE) || '|' || UPPER(BUREAU_SCORE_TYPE) || '|' || SCORE_MIN || '|' || SCORE_MAX
                       AS SEGMENT_KEY
            FROM {SCHEMA}.VW_PADM_SEGMENT_SOURCE_CANDIDATE
            WHERE SCORE_MIN IS NOT NULL AND SCORE_MAX IS NOT NULL AND SOURCE IS NOT NULL
              AND BUREAU_SCORE_TYPE IS NOT NULL
            QUALIFY ROW_NUMBER() OVER (
                PARTITION BY SOURCE, BUREAU_SCORE_TYPE, SCORE_MIN, SCORE_MAX
                ORDER BY LAST_MAIL_DATE DESC, SOURCE_RECORD_COUNT DESC
            ) = 1
        ) AS S
        ON T.SEGMENT_KEY = S.SEGMENT_KEY
        WHEN NOT MATCHED THEN INSERT (
            SEGMENT_ID, SEGMENT_NAME, SOURCE_NAME, SCORE_TYPE, SCORE_MIN, SCORE_MAX,
            PROSPECT_SEGMENT_TYPE, ANNUAL_FEE, NETWORK, MLA_FLAG, RESPONSE_MODEL_TYPE,
            RISK_SCORE_TYPE, MAIL_REMAIL, SEGMENT_KEY, ACTIVE_FLAG, VALID_FROM, ROW_VERSION
        ) VALUES (
            UUID_STRING(), S.SEGMENT_NAME, S.SOURCE_NAME, S.SCORE_TYPE, S.SCORE_MIN, S.SCORE_MAX,
            S.PROSPECT_SEGMENT_TYPE, S.ANNUAL_FEE, S.NETWORK, S.MLA_FLAG, S.RESPONSE_MODEL_TYPE,
            S.RISK_SCORE_TYPE, S.MAIL_REMAIL, S.SEGMENT_KEY, TRUE, CURRENT_DATE(), 1
        )
        """,
    )
    return rows_affected(rows, "inserted")


def campaign_segments(session, campaign_id):
    return df(
        session,
        f"""
        SELECT CS.CAMPAIGN_SEGMENT_ID, CS.ROW_VERSION AS CAMPAIGN_SEGMENT_ROW_VERSION, S.*,
               (SELECT COUNT(*) FROM {SCHEMA}.DM_PADM_OFFER_SEGMENT_ALLOCATION A
                WHERE A.CAMPAIGN_ID = CS.CAMPAIGN_ID AND A.SEGMENT_ID = CS.SEGMENT_ID AND A.IS_CURRENT = TRUE) AS OFFER_COUNT
        FROM {SCHEMA}.DM_PADM_CAMPAIGN_SEGMENT_1 AS CS
        JOIN {SCHEMA}.DM_PADM_SEGMENT_1 AS S ON CS.SEGMENT_ID = S.SEGMENT_ID
        WHERE CS.CAMPAIGN_ID = %(c)s AND CS.IS_CURRENT = TRUE
        ORDER BY S.SOURCE_NAME, S.SCORE_TYPE, S.SCORE_MIN
        """,
        {"c": campaign_id},
    )


def campaign_offers(session, campaign_id):
    """Every current offer for this campaign, one row per offer, no segment join -- an offer can
    belong to several segments (many-to-many); see offer_segment_allocations() for those links."""
    return df(
        session,
        f"""
        SELECT O.CAMPAIGN_OFFER_ID, O.OFFER_RESERVATION_CODE, O.OFFER_DESCRIPTION, O.OFFER_SEGMENT_NAME,
               O.CREDIT_BUREAU_MODEL, O.CREDIT_BUREAU_SCORE, O.CRS_SCORE, O.PROSPECT_TYPE
        FROM {SCHEMA}.VW_PADM_CAMPAIGN_OFFER_CURRENT AS O
        WHERE O.CAMPAIGN_ID = %(c)s
        ORDER BY O.OFFER_RESERVATION_CODE
        """,
        {"c": campaign_id},
    )


def offer_segment_allocations(session, campaign_id):
    """Current offer<->segment links for this campaign (an offer may have several rows)."""
    return df(
        session,
        f"""
        SELECT A.OFFER_SEGMENT_ALLOCATION_ID, A.CAMPAIGN_OFFER_ID, A.SEGMENT_ID,
               A.POPULATION_DESCRIPTION, A.ROW_VERSION AS ALLOCATION_ROW_VERSION
        FROM {SCHEMA}.DM_PADM_OFFER_SEGMENT_ALLOCATION AS A
        WHERE A.CAMPAIGN_ID = %(c)s AND A.IS_CURRENT = TRUE
        """,
        {"c": campaign_id},
    )


def suggested_offers(session, campaign_id, segment_id):
    """Offers (by reservation code) this segment used on earlier campaigns, mapped onto the
    current campaign's unallocated offers."""
    if not segment_id:
        return []
    frame = df(
        session,
        f"""
        SELECT DISTINCT CUR.CAMPAIGN_OFFER_ID
        FROM {SCHEMA}.DM_PADM_OFFER_SEGMENT_ALLOCATION AS A
        JOIN {SCHEMA}.DM_PADM_CAMPAIGN_OFFER AS PO ON A.CAMPAIGN_OFFER_ID = PO.CAMPAIGN_OFFER_ID
        JOIN {SCHEMA}.VW_PADM_CAMPAIGN_OFFER_CURRENT AS CUR
          ON CUR.CAMPAIGN_ID = %(c)s AND CUR.OFFER_RESERVATION_CODE = PO.OFFER_RESERVATION_CODE
        LEFT JOIN {SCHEMA}.DM_PADM_OFFER_SEGMENT_ALLOCATION AS CA
                ON CA.CAMPAIGN_OFFER_ID = CUR.CAMPAIGN_OFFER_ID AND CA.IS_CURRENT = TRUE
        WHERE A.SEGMENT_ID = %(s)s AND A.CAMPAIGN_ID <> %(c)s AND CA.CAMPAIGN_OFFER_ID IS NULL
        """,
        {"c": campaign_id, "s": segment_id},
    )
    return frame["CAMPAIGN_OFFER_ID"].tolist()


def _working_version(session, campaign_id):
    return int(session.sql(
        f"SELECT CURRENT_WORKING_VERSION_NUMBER FROM {SCHEMA}.DM_PADM_CAMPAIGN_1 WHERE CAMPAIGN_ID = ?",
        params=[campaign_id]).collect()[0][0])


def _insert_allocations(session, campaign_id, segment_id, offer_ids, reason, method, label=None):
    """Guards only against a duplicate (offer, segment) row -- an offer may have other current
    allocations to different segments."""
    if not offer_ids:
        return 0
    rows = exec_sql(
        session,
        f"""
        INSERT INTO {SCHEMA}.DM_PADM_OFFER_SEGMENT_ALLOCATION
            (OFFER_SEGMENT_ALLOCATION_ID, CAMPAIGN_ID, CAMPAIGN_OFFER_ID, SEGMENT_ID, WORKING_VERSION_NUMBER,
             POPULATION_DESCRIPTION, ALLOCATION_STATUS, INITIALIZATION_METHOD, IS_CURRENT, CHANGE_REASON, ROW_VERSION)
        SELECT UUID_STRING(), C.CAMPAIGN_ID, V.OFFER_ID, ?, C.CURRENT_WORKING_VERSION_NUMBER,
               ?, 'ACTIVE', ?, TRUE, ?, 1
        FROM (VALUES {_values(len(offer_ids), 1)}) AS V(OFFER_ID)
        JOIN {SCHEMA}.DM_PADM_CAMPAIGN_1 C ON C.CAMPAIGN_ID = ?
        WHERE NOT EXISTS (SELECT 1 FROM {SCHEMA}.DM_PADM_OFFER_SEGMENT_ALLOCATION A
                           WHERE A.CAMPAIGN_OFFER_ID = V.OFFER_ID AND A.SEGMENT_ID = ? AND A.IS_CURRENT = TRUE)
        """,
        [segment_id, label, method, reason, *[str(o) for o in offer_ids], campaign_id, segment_id],
    )
    inserted = rows_affected(rows, "inserted")
    if inserted != len(offer_ids):
        raise ProcedureError(f"{len(offer_ids) - inserted} offer(s) are already on this segment and were skipped. "
                              "Reload to see current state.")
    for offer_id in offer_ids:
        _change_event(session, campaign_id, "OFFER_SEGMENT_ALLOCATION", offer_id, "ALLOCATED",
                      None, {"SEGMENT_ID": segment_id, "POPULATION_DESCRIPTION": label}, reason)
    return inserted


def _retire_allocations(session, campaign_id, allocation_ids, reason):
    """Soft-version: flip IS_CURRENT on the given allocations (optimistic: must still be current)."""
    if not allocation_ids:
        return
    rows = exec_sql(
        session,
        f"""
        UPDATE {SCHEMA}.DM_PADM_OFFER_SEGMENT_ALLOCATION
        SET IS_CURRENT = FALSE, VALID_TO_TS = CURRENT_TIMESTAMP(),
            CHANGE_REASON = ?, ROW_VERSION = COALESCE(ROW_VERSION, 1) + 1,
            UPDATED_BY = CURRENT_USER(), UPDATED_TS = CURRENT_TIMESTAMP()
        WHERE IS_CURRENT = TRUE AND OFFER_SEGMENT_ALLOCATION_ID IN ({", ".join(["?"] * len(allocation_ids))})
        """,
        [reason, *[str(a) for a in allocation_ids]],
    )
    if rows_affected(rows, "updated") != len(allocation_ids):
        raise ProcedureError(STALE_MESSAGE)
    for allocation_id in allocation_ids:
        _change_event(session, campaign_id, "OFFER_SEGMENT_ALLOCATION", allocation_id, "RETIRED",
                      {"IS_CURRENT": True}, {"IS_CURRENT": False}, reason)


def _ensure_campaign_segment(session, campaign_id, segment_id, reason, method):
    exec_sql(
        session,
        f"""
        INSERT INTO {SCHEMA}.DM_PADM_CAMPAIGN_SEGMENT_1
            (CAMPAIGN_SEGMENT_ID, CAMPAIGN_ID, SEGMENT_ID, CAMPAIGN_SEGMENT_KEY, WORKING_VERSION_NUMBER,
             SEGMENT_STATUS, INITIALIZATION_METHOD, IS_CURRENT, CHANGE_REASON, ROW_VERSION)
        SELECT UUID_STRING(), C.CAMPAIGN_ID, %(s)s, %(k)s, C.CURRENT_WORKING_VERSION_NUMBER, 'ACTIVE', %(m)s, TRUE, %(r)s, 1
        FROM {SCHEMA}.DM_PADM_CAMPAIGN_1 C
        WHERE C.CAMPAIGN_ID = %(c)s
          AND NOT EXISTS (SELECT 1 FROM {SCHEMA}.DM_PADM_CAMPAIGN_SEGMENT_1 CS
                           WHERE CS.CAMPAIGN_ID = %(c)s AND CS.SEGMENT_ID = %(s)s AND CS.IS_CURRENT = TRUE)
        """,
        {"c": campaign_id, "s": segment_id, "k": campaign_segment_key(campaign_id, segment_id),
         "m": method, "r": reason},
    )


SEGMENT_OPTIONAL_FIELDS = [
    "PROSPECT_SEGMENT_TYPE", "CREDIT_BUREAU_MODEL", "CREDIT_BUREAU_SCORE", "ANNUAL_FEE", "NETWORK", "MLA_FLAG",
    "CRS_MODEL", "CRS_SCORE", "RISK_SCORE_TYPE", "RESPONSE_MODEL_TYPE", "FREE_FORM_NOTE",
]


def create_segment(session, campaign_id, fields, offer_ids, reason):
    """New governed segment + campaign working copy + offer allocation, in one transaction."""
    _assert_editable(session, campaign_id)
    if not find_segment(session, fields["SCORE_TYPE"], fields["SCORE_MIN"], fields["SCORE_MAX"],
                         fields["SOURCE_NAME"]).empty:
        raise ProcedureError("A segment with these mandatory fields already exists -- reuse it instead.")
    segment_id = str(uuid.uuid4())
    record = {
        "SEGMENT_ID": segment_id, "SEGMENT_NAME": fields["SEGMENT_NAME"], "SOURCE_NAME": fields["SOURCE_NAME"],
        "SCORE_TYPE": fields["SCORE_TYPE"], "SCORE_MIN": int(fields["SCORE_MIN"]), "SCORE_MAX": int(fields["SCORE_MAX"]),
        "MAIL_REMAIL": fields.get("MAIL_REMAIL"),
        "TIMES_MAILED_FILTER": json.dumps(fields.get("TIMES_MAILED_FILTER") or []),
        **{f: (fields.get(f) or None) for f in SEGMENT_OPTIONAL_FIELDS},
    }
    record["PROSPECT_SEGMENT_TYPE"] = record["PROSPECT_SEGMENT_TYPE"] or "ALL"
    record["SEGMENT_KEY"] = segment_key(fields["SOURCE_NAME"], fields["SCORE_TYPE"],
                                         fields["SCORE_MIN"], fields["SCORE_MAX"])
    columns = list(record)
    select_list = ", ".join("PARSE_JSON(?)" if c == "TIMES_MAILED_FILTER" else "?" for c in columns)
    with transaction(session):
        exec_sql(
            session,
            f"""
            INSERT INTO {SCHEMA}.DM_PADM_SEGMENT_1 ({", ".join(columns)}, ACTIVE_FLAG, VALID_FROM, ROW_VERSION)
            SELECT {select_list}, TRUE, CURRENT_DATE(), 1
            """,
            [record[c] for c in columns],
        )
        _change_event(session, campaign_id, "SEGMENT", segment_id, "CREATED", None, record, reason)
        _ensure_campaign_segment(session, campaign_id, segment_id, reason, "MANUAL_CREATE")
        _insert_allocations(session, campaign_id, segment_id, offer_ids, reason, "MANUAL_CREATE")
    return segment_id


def reuse_segment(session, campaign_id, segment_id, offer_ids, reason):
    _assert_editable(session, campaign_id)
    with transaction(session):
        _ensure_campaign_segment(session, campaign_id, segment_id, reason, "REUSED")
        _change_event(session, campaign_id, "CAMPAIGN_SEGMENT", segment_id, "REUSED", None,
                      {"SEGMENT_ID": segment_id, "OFFERS": list(offer_ids)}, reason)
        _insert_allocations(session, campaign_id, segment_id, offer_ids, reason, "REUSED")


def reuse_all_segments(session, campaign_id, segment_ids, reason):
    """Bulk-link every given governed segment onto this campaign (no offer allocation -- that's a
    separate step). Safe to call with segments already on the campaign (insert is NOT-EXISTS-guarded)."""
    _assert_editable(session, campaign_id)
    if not segment_ids:
        return 0
    with transaction(session):
        for segment_id in segment_ids:
            _ensure_campaign_segment(session, campaign_id, segment_id, reason, "BULK_REUSE")
            _change_event(session, campaign_id, "CAMPAIGN_SEGMENT", segment_id, "REUSED", None,
                          {"SEGMENT_ID": segment_id}, reason)
    return len(segment_ids)


def edit_segment(session, campaign_id, segment_id, expected_row_version, changes, reason):
    """changes: {column: new value}, optional attributes only -- mandatory fields define the segment."""
    _assert_editable(session, campaign_id)
    changes = {k: (v or None) for k, v in changes.items() if k in SEGMENT_OPTIONAL_FIELDS}
    if not changes:
        return "Nothing changed."
    before = df(session, f"SELECT * FROM {SCHEMA}.DM_PADM_SEGMENT_1 WHERE SEGMENT_ID = %(s)s", {"s": segment_id})
    set_sql = ", ".join(f"{c} = ?" for c in changes)
    with transaction(session):
        rows = exec_sql(
            session,
            f"""
            UPDATE {SCHEMA}.DM_PADM_SEGMENT_1
            SET {set_sql}, ROW_VERSION = ROW_VERSION + 1, UPDATED_BY = CURRENT_USER(), UPDATED_TS = CURRENT_TIMESTAMP()
            WHERE SEGMENT_ID = ? AND ROW_VERSION = ?
            """,
            [*changes.values(), segment_id, int(expected_row_version)],
        )
        if rows_affected(rows, "updated") != 1:
            raise ProcedureError(STALE_MESSAGE)
        _change_event(session, campaign_id, "SEGMENT", segment_id, "UPDATED",
                      {c: (before.iloc[0][c] if not before.empty else None) for c in changes}, changes, reason)
    return "Segment updated."


def set_segment_offers(session, campaign_id, segment_id, offer_ids, reason):
    """Replace this segment's current offer set. Only touches this segment's own links."""
    _assert_editable(session, campaign_id)
    allocations = offer_segment_allocations(session, campaign_id)
    current = allocations[allocations["SEGMENT_ID"] == segment_id]
    wanted = set(map(str, offer_ids))
    retire = current[~current["CAMPAIGN_OFFER_ID"].astype(str).isin(wanted)]["OFFER_SEGMENT_ALLOCATION_ID"].tolist()
    add = sorted(wanted - set(current["CAMPAIGN_OFFER_ID"].astype(str)))
    with transaction(session):
        _retire_allocations(session, campaign_id, retire, reason)
        _insert_allocations(session, campaign_id, segment_id, add, reason, "MANUAL_EDIT")
    return f"{len(add)} offer(s) added, {len(retire)} removed."


def remove_segment_from_campaign(session, campaign_id, segment_id, reason):
    _assert_editable(session, campaign_id)
    allocations = offer_segment_allocations(session, campaign_id)
    allocation_ids = allocations[allocations["SEGMENT_ID"] == segment_id]["OFFER_SEGMENT_ALLOCATION_ID"].tolist()
    with transaction(session):
        _retire_allocations(session, campaign_id, allocation_ids, reason)
        rows = exec_sql(
            session,
            f"""
            UPDATE {SCHEMA}.DM_PADM_CAMPAIGN_SEGMENT_1
            SET IS_CURRENT = FALSE, SEGMENT_STATUS = 'REMOVED', VALID_TO_TS = CURRENT_TIMESTAMP(),
                CHANGE_REASON = %(r)s, ROW_VERSION = COALESCE(ROW_VERSION, 1) + 1,
                UPDATED_BY = CURRENT_USER(), UPDATED_TS = CURRENT_TIMESTAMP()
            WHERE CAMPAIGN_ID = %(c)s AND SEGMENT_ID = %(s)s AND IS_CURRENT = TRUE
            """,
            {"c": campaign_id, "s": segment_id, "r": reason},
        )
        if rows_affected(rows, "updated") != 1:
            raise ProcedureError(STALE_MESSAGE)
        _change_event(session, campaign_id, "CAMPAIGN_SEGMENT", segment_id, "REMOVED",
                      {"IS_CURRENT": True, "OFFERS": len(allocation_ids)}, {"IS_CURRENT": False}, reason)
    return "Segment removed from campaign."


# ===========================================================================
# Population description (Tab 5)
# ===========================================================================

def previous_allocation(session, campaign_id):
    """{segment_id: [current campaign offer ids]} from the previous campaign, matched by reservation code."""
    prior = previous_campaign(session, campaign_id)
    if prior.empty:
        return {}
    frame = df(
        session,
        f"""
        SELECT A.SEGMENT_ID, CUR.CAMPAIGN_OFFER_ID
        FROM {SCHEMA}.DM_PADM_OFFER_SEGMENT_ALLOCATION AS A
        JOIN {SCHEMA}.DM_PADM_CAMPAIGN_OFFER AS PO ON A.CAMPAIGN_OFFER_ID = PO.CAMPAIGN_OFFER_ID
        JOIN {SCHEMA}.VW_PADM_CAMPAIGN_OFFER_CURRENT AS CUR
          ON CUR.CAMPAIGN_ID = %(c)s AND CUR.OFFER_RESERVATION_CODE = PO.OFFER_RESERVATION_CODE
        WHERE A.CAMPAIGN_ID = %(p)s AND A.IS_CURRENT = TRUE
        """,
        {"c": campaign_id, "p": prior.iloc[0]["CAMPAIGN_ID"]},
    )
    return {seg: group["CAMPAIGN_OFFER_ID"].tolist() for seg, group in frame.groupby("SEGMENT_ID")}


def save_population_allocation(session, campaign_id, segment_offers, segment_labels, reason):
    """segment_offers: {segment_id: [offer ids]}; segment_labels: {segment_id: label}. Any segment
    whose offers or label changed gets new allocation versions. An offer may intentionally appear
    under more than one segment_id."""
    _assert_editable(session, campaign_id)
    allocations = offer_segment_allocations(session, campaign_id)
    changed = 0
    with transaction(session):
        # Retire first (offers may move between segments), then insert.
        plans = []
        for segment_id, wanted in segment_offers.items():
            current = allocations[allocations["SEGMENT_ID"] == segment_id]
            label = (segment_labels.get(segment_id) or "").strip() or None
            current_label = current["POPULATION_DESCRIPTION"].dropna().iloc[0] if current["POPULATION_DESCRIPTION"].notna().any() else None
            same_offers = set(map(str, wanted)) == set(current["CAMPAIGN_OFFER_ID"].astype(str))
            if same_offers and label == current_label:
                continue
            _retire_allocations(session, campaign_id, current["OFFER_SEGMENT_ALLOCATION_ID"].tolist(), reason)
            plans.append((segment_id, wanted, label))
        for segment_id, wanted, label in plans:
            _ensure_campaign_segment(session, campaign_id, segment_id, reason, "POPULATION_DESCRIPTION")
            _insert_allocations(session, campaign_id, segment_id, list(wanted), reason, "POPULATION_DESCRIPTION", label)
            changed += 1
    return f"Allocation saved for {changed} segment(s)." if changed else "Nothing changed."


# ===========================================================================
# Segment Viewer (Tab 6)
# ===========================================================================

def active_cde_batch(session, campaign_id, segment_id):
    return df(
        session,
        f"""
        SELECT CDE_LOAD_BATCH_ID, VERSION_NUMBER, SOURCE_FILE_NAME, LOADED_ROW_COUNT, ACTIVATED_BY, ACTIVATED_TS
        FROM {SCHEMA}.DM_PADM_CDE_LOAD_BATCH
        WHERE CAMPAIGN_ID = %(c)s AND SEGMENT_ID = %(s)s AND ACTIVE_FLAG = TRUE
        """,
        {"c": campaign_id, "s": segment_id},
    )


def ensure_working_grid(session, campaign_id, segment_id):
    """Seeds DM_PADM_SELECTION_WORKING for every active CDE cell lacking a row, with the prior
    campaign's saved % for this segment, else 0."""
    rows = exec_sql(
        session,
        f"""
        INSERT INTO {SCHEMA}.DM_PADM_SELECTION_WORKING
            (CAMPAIGN_ID, SEGMENT_ID, RESPONSE_MODEL_TIER, TIMES_MAILED_BUCKET, SELECTION_PERCENTAGE,
             SOURCE_CAMPAIGN_ID, SOURCE_SEGMENT_ID, INITIALIZATION_METHOD, IS_DIRTY)
        SELECT G.CAMPAIGN_ID, G.SEGMENT_ID, G.RESPONSE_MODEL_TIER, G.TIMES_MAILED_BUCKET,
               COALESCE(PC.SELECTION_PERCENTAGE, 0),
               P.CAMPAIGN_ID, IFF(P.CAMPAIGN_ID IS NULL, NULL, G.SEGMENT_ID),
               IFF(PC.SELECTION_PERCENTAGE IS NULL, 'DEFAULT_ZERO', 'PRIOR_MONTH_COPY'), FALSE
        FROM {SCHEMA}.VW_PADM_CDE_GRID_CURRENT G
        LEFT JOIN (
            SELECT SS.SELECTION_SET_ID, SS.CAMPAIGN_ID
            FROM {SCHEMA}.DM_PADM_SELECTION_SET SS
            JOIN {SCHEMA}.DM_PADM_CAMPAIGN_1 PRIOR_C ON SS.CAMPAIGN_ID = PRIOR_C.CAMPAIGN_ID
            JOIN {SCHEMA}.DM_PADM_CAMPAIGN_1 CUR ON CUR.CAMPAIGN_ID = %(c)s
            WHERE SS.SEGMENT_ID = %(s)s AND SS.IS_CURRENT = TRUE AND SS.CAMPAIGN_ID <> %(c)s
              AND PRIOR_C.REPORTING_MONTH <= CUR.REPORTING_MONTH
            QUALIFY ROW_NUMBER() OVER (ORDER BY PRIOR_C.REPORTING_MONTH DESC, SS.CREATED_TS DESC) = 1
        ) P ON TRUE
        LEFT JOIN {SCHEMA}.DM_PADM_SELECTION_SET_CELL PC
            ON PC.SELECTION_SET_ID = P.SELECTION_SET_ID
           AND PC.RESPONSE_MODEL_TIER = G.RESPONSE_MODEL_TIER AND PC.TIMES_MAILED_BUCKET = G.TIMES_MAILED_BUCKET
        LEFT JOIN {SCHEMA}.DM_PADM_SELECTION_WORKING W
            ON W.CAMPAIGN_ID = G.CAMPAIGN_ID AND W.SEGMENT_ID = G.SEGMENT_ID
           AND W.RESPONSE_MODEL_TIER = G.RESPONSE_MODEL_TIER AND W.TIMES_MAILED_BUCKET = G.TIMES_MAILED_BUCKET
        WHERE G.CAMPAIGN_ID = %(c)s AND G.SEGMENT_ID = %(s)s AND W.CAMPAIGN_ID IS NULL
        """,
        {"c": campaign_id, "s": segment_id},
    )
    return rows_affected(rows, "inserted")


def selection_working(session, campaign_id, segment_id):
    return df(
        session,
        f"""
        SELECT RESPONSE_MODEL_TIER, TIMES_MAILED_BUCKET, SELECTION_PERCENTAGE, IS_DIRTY, INITIALIZATION_METHOD,
               SOURCE_CAMPAIGN_ID, ROW_VERSION
        FROM {SCHEMA}.DM_PADM_SELECTION_WORKING WHERE CAMPAIGN_ID = %(c)s AND SEGMENT_ID = %(s)s
        """,
        {"c": campaign_id, "s": segment_id},
    )


def prior_selection(session, campaign_id, segment_id):
    """Prior month's saved selection cells for this segment (drives the yellow highlight)."""
    return df(
        session,
        f"""
        SELECT PC.RESPONSE_MODEL_TIER, PC.TIMES_MAILED_BUCKET, PC.SELECTION_PERCENTAGE, PRIOR_C.CAMPAIGN_DISPLAY_NAME
        FROM {SCHEMA}.DM_PADM_SELECTION_SET SS
        JOIN {SCHEMA}.DM_PADM_CAMPAIGN_1 PRIOR_C ON SS.CAMPAIGN_ID = PRIOR_C.CAMPAIGN_ID
        JOIN {SCHEMA}.DM_PADM_CAMPAIGN_1 CUR ON CUR.CAMPAIGN_ID = %(c)s
        JOIN {SCHEMA}.DM_PADM_SELECTION_SET_CELL PC ON PC.SELECTION_SET_ID = SS.SELECTION_SET_ID
        WHERE SS.SEGMENT_ID = %(s)s AND SS.IS_CURRENT = TRUE AND SS.CAMPAIGN_ID <> %(c)s
          AND PRIOR_C.REPORTING_MONTH <= CUR.REPORTING_MONTH
        QUALIFY DENSE_RANK() OVER (ORDER BY PRIOR_C.REPORTING_MONTH DESC, SS.CREATED_TS DESC) = 1
        """,
        {"c": campaign_id, "s": segment_id},
    )


def selection_history(session, campaign_id, segment_id):
    return df(
        session,
        f"""
        SELECT CHANGED_TS, CHANGED_BY, ACTION_TYPE, TIER_FROM, TIER_TO, TIMES_MAILED_FROM, TIMES_MAILED_TO,
               ENTERED_PERCENTAGE, CHANGED_CELL_COUNT, CHANGE_REASON, SELECTION_SET_ID
        FROM {SCHEMA}.DM_PADM_SELECTION_EVENT
        WHERE CAMPAIGN_ID = %(c)s AND SEGMENT_ID = %(s)s ORDER BY CHANGED_TS DESC LIMIT 200
        """,
        {"c": campaign_id, "s": segment_id},
    )


def save_selections(session, campaign_id, segment_id, changes, actions, reason):
    """changes: [(tier, bucket, new_fraction, expected_row_version, old_fraction)]. actions: user
    actions since the last save, logged to DM_PADM_SELECTION_EVENT. Then SP_PADM_SAVE_SELECTION_SET
    creates the immutable set."""
    _assert_editable(session, campaign_id)
    if not changes:
        raise ProcedureError("No selection changes to save.")
    binds = [v for tier, bucket, pct, rv, _ in changes for v in (int(tier), str(bucket), float(pct), int(rv))]
    with transaction(session):
        rows = exec_sql(
            session,
            f"""
            UPDATE {SCHEMA}.DM_PADM_SELECTION_WORKING W
            SET SELECTION_PERCENTAGE = V.PCT, IS_DIRTY = TRUE, INITIALIZATION_METHOD = 'USER_EDIT',
                ROW_VERSION = W.ROW_VERSION + 1, UPDATED_BY = CURRENT_USER(), UPDATED_TS = CURRENT_TIMESTAMP()
            FROM (VALUES {_values(len(changes), 4)}) AS V(TIER, BUCKET, PCT, RV)
            WHERE W.CAMPAIGN_ID = ? AND W.SEGMENT_ID = ?
              AND W.RESPONSE_MODEL_TIER = V.TIER AND W.TIMES_MAILED_BUCKET = V.BUCKET AND W.ROW_VERSION = V.RV
            """,
            [*binds, campaign_id, segment_id],
        )
        if rows_affected(rows, "updated") != len(changes):
            raise ProcedureError(STALE_MESSAGE)
        for action in actions or [{"ACTION_TYPE": "CELL_EDIT"}]:
            exec_sql(
                session,
                f"""
                INSERT INTO {SCHEMA}.DM_PADM_SELECTION_EVENT
                    (SELECTION_EVENT_ID, CAMPAIGN_ID, SEGMENT_ID, ACTION_TYPE, TIER_FROM, TIER_TO,
                     TIMES_MAILED_FROM, TIMES_MAILED_TO, ENTERED_PERCENTAGE, CHANGED_CELL_COUNT,
                     PRIOR_VALUE_SUMMARY, CHANGE_REASON)
                SELECT UUID_STRING(), %(c)s, %(s)s, %(a)s, %(tf)s, %(tt)s, %(mf)s, %(mt)s, %(p)s, %(n)s,
                       PARSE_JSON(%(prior)s), %(r)s
                """,
                {
                    "c": campaign_id, "s": segment_id, "a": action.get("ACTION_TYPE", "CELL_EDIT"),
                    "tf": action.get("TIER_FROM"), "tt": action.get("TIER_TO"),
                    "mf": action.get("TIMES_MAILED_FROM"), "mt": action.get("TIMES_MAILED_TO"),
                    "p": action.get("ENTERED_PERCENTAGE"), "n": action.get("CHANGED_CELL_COUNT"),
                    "prior": json.dumps([{"tier": t, "tm": b, "before": o, "after": p}
                                         for t, b, p, _, o in changes][:500]),
                    "r": reason,
                },
            )
    return _save_selection_set(session, campaign_id, segment_id, reason)


def _save_selection_set(session, campaign_id, segment_id, reason):
    """Direct SQL -- previously SP_PADM_SAVE_SELECTION_SET (still in sql/procedures.sql for
    reference, no longer called). Snapshots DM_PADM_SELECTION_WORKING's dirty cells into a new
    immutable DM_PADM_SELECTION_SET/SELECTION_SET_CELL version, backfills the SELECTION_EVENT rows
    save_selections() just logged (SELECTION_SET_ID was left NULL at insert time) with the new set
    id, and clears IS_DIRTY. Runs as its own transaction, same as the original two-call structure
    (save_selections()'s own cell-update transaction commits first)."""
    rows = session.sql(f"SELECT STATUS FROM {SCHEMA}.DM_PADM_CAMPAIGN_1 WHERE CAMPAIGN_ID = ?",
                        params=[campaign_id]).collect()
    if not rows:
        raise ProcedureError("Campaign was not found.")
    if rows[0][0] == "APPROVED":
        raise ProcedureError("Approved -- read only.")
    if not reason or not reason.strip():
        raise ProcedureError("Change Reason is required.")
    reason = reason.strip()

    changed_cells = session.sql(
        f"SELECT COUNT(*) FROM {SCHEMA}.DM_PADM_SELECTION_WORKING WHERE CAMPAIGN_ID = ? AND SEGMENT_ID = ? AND IS_DIRTY = TRUE",
        params=[campaign_id, segment_id],
    ).collect()[0][0]
    if changed_cells == 0:
        raise ProcedureError("No unsaved selection changes for this segment.")

    next_version = session.sql(
        f"SELECT COALESCE(MAX(VERSION_NUMBER), 0) + 1 FROM {SCHEMA}.DM_PADM_SELECTION_SET "
        f"WHERE CAMPAIGN_ID = ? AND SEGMENT_ID = ?", params=[campaign_id, segment_id],
    ).collect()[0][0]
    set_id = str(uuid.uuid4())
    binds = {"campaign_id": campaign_id, "segment_id": segment_id, "set_id": set_id,
             "next_version": next_version, "reason": reason}

    with transaction(session):
        exec_sql(
            session,
            f"UPDATE {SCHEMA}.DM_PADM_SELECTION_SET SET IS_CURRENT = FALSE "
            f"WHERE CAMPAIGN_ID = %(campaign_id)s AND SEGMENT_ID = %(segment_id)s AND IS_CURRENT = TRUE",
            binds,
        )
        exec_sql(
            session,
            f"""
            INSERT INTO {SCHEMA}.DM_PADM_SELECTION_SET
                (SELECTION_SET_ID, CAMPAIGN_ID, SEGMENT_ID, VERSION_NUMBER, STATUS, IS_CURRENT, IS_FINAL, CHANGE_REASON)
            SELECT %(set_id)s, %(campaign_id)s, %(segment_id)s, %(next_version)s, 'SAVED', TRUE, FALSE, %(reason)s
            """,
            binds,
        )
        exec_sql(
            session,
            f"""
            INSERT INTO {SCHEMA}.DM_PADM_SELECTION_SET_CELL
                (SELECTION_SET_ID, RESPONSE_MODEL_TIER, TIMES_MAILED_BUCKET, SELECTION_PERCENTAGE)
            SELECT %(set_id)s, RESPONSE_MODEL_TIER, TIMES_MAILED_BUCKET, SELECTION_PERCENTAGE
            FROM {SCHEMA}.DM_PADM_SELECTION_WORKING WHERE CAMPAIGN_ID = %(campaign_id)s AND SEGMENT_ID = %(segment_id)s
            """,
            binds,
        )
        exec_sql(
            session,
            f"UPDATE {SCHEMA}.DM_PADM_SELECTION_EVENT SET SELECTION_SET_ID = %(set_id)s "
            f"WHERE CAMPAIGN_ID = %(campaign_id)s AND SEGMENT_ID = %(segment_id)s AND SELECTION_SET_ID IS NULL",
            binds,
        )
        exec_sql(
            session,
            f"""
            INSERT INTO {SCHEMA}.DM_PADM_SELECTION_EVENT
                (SELECTION_EVENT_ID, CAMPAIGN_ID, SEGMENT_ID, SELECTION_SET_ID, ACTION_TYPE, CHANGED_CELL_COUNT, CHANGE_REASON)
            SELECT UUID_STRING(), %(campaign_id)s, %(segment_id)s, %(set_id)s, 'SAVE', %(changed_cells)s, %(reason)s
            """,
            {**binds, "changed_cells": changed_cells},
        )
        exec_sql(
            session,
            f"UPDATE {SCHEMA}.DM_PADM_SELECTION_WORKING SET IS_DIRTY = FALSE, ROW_VERSION = ROW_VERSION + 1 "
            f"WHERE CAMPAIGN_ID = %(campaign_id)s AND SEGMENT_ID = %(segment_id)s",
            binds,
        )
    return f"Selection set version {next_version} saved ({changed_cells} cells)."


def segment_calculation(session, campaign_id, segment_id):
    return df(
        session,
        f"SELECT * FROM {SCHEMA}.VW_PADM_SEGMENT_CALCULATION_CURRENT WHERE CAMPAIGN_ID = %(c)s AND SEGMENT_ID = %(s)s",
        {"c": campaign_id, "s": segment_id},
    )


def mailfile_cells(session, campaign_id, segment_id):
    return df(
        session,
        f"""
        SELECT RESPONSE_MODEL_TIER, TIMES_MAILED_BUCKET, SUM(MAIL_QUANTITY) AS MAIL_QUANTITY, MAX(SOURCE_NAME) AS SOURCE_NAME
        FROM {SCHEMA}.DM_PADM_MAILFILE_CELL
        WHERE CAMPAIGN_ID = %(c)s AND SEGMENT_ID = %(s)s AND IS_CURRENT = TRUE
        GROUP BY RESPONSE_MODEL_TIER, TIMES_MAILED_BUCKET
        """,
        {"c": campaign_id, "s": segment_id},
    )


def load_cde_version(session, campaign_id, segment_id, raw_bytes, file_name, score_band, cells, total_rows, reason):
    """New DM_PADM_CDE_LOAD_BATCH + DM_PADM_CDE_DETAIL cells, activated via SP_PADM_ACTIVATE_CDE_VERSION,
    then the selection working grid is seeded. cells: DataFrame with TRM10_TIER, TIMES_MAILED_BUCKET,
    DISTINCT_EPIN_COUNT."""
    _assert_editable(session, campaign_id)
    batch_id = str(uuid.uuid4())
    with transaction(session):
        exec_sql(
            session,
            f"""
            INSERT INTO {SCHEMA}.DM_PADM_CDE_LOAD_BATCH
                (CDE_LOAD_BATCH_ID, CAMPAIGN_ID, SEGMENT_ID, VERSION_NUMBER, SOURCE_FILE_NAME, SOURCE_FILE_HASH,
                 LOAD_STATUS, VALIDATION_STATUS, ACTIVE_FLAG, SOURCE_ROW_COUNT, LOADED_ROW_COUNT, REJECTED_ROW_COUNT,
                 SOURCE_TOTAL_VOLUME, CHANGE_REASON, VALIDATED_BY, VALIDATED_TS)
            SELECT %(id)s, %(c)s, %(s)s, COALESCE(MAX(VERSION_NUMBER), 0) + 1, %(f)s, %(h)s,
                   'LOADED', 'VALID', FALSE, %(total)s, %(loaded)s, %(rejected)s,
                   %(vol)s, %(r)s, CURRENT_USER(), CURRENT_TIMESTAMP()
            FROM {SCHEMA}.DM_PADM_CDE_LOAD_BATCH WHERE CAMPAIGN_ID = %(c)s AND SEGMENT_ID = %(s)s
            """,
            {"id": batch_id, "c": campaign_id, "s": segment_id, "f": file_name,
             "h": hashlib.sha256(raw_bytes).hexdigest(), "total": int(total_rows), "loaded": int(len(cells)),
             "rejected": int(total_rows - len(cells)), "vol": int(cells["DISTINCT_EPIN_COUNT"].sum()), "r": reason},
        )
        values = [(str(r.TIMES_MAILED_BUCKET), int(r.TRM10_TIER), int(round(r.DISTINCT_EPIN_COUNT)), i + 1)
                  for i, r in enumerate(cells.itertuples())]
        exec_sql(
            session,
            f"""
            INSERT INTO {SCHEMA}.DM_PADM_CDE_DETAIL
                (CDE_DETAIL_ID, CDE_LOAD_BATCH_ID, CAMPAIGN_ID, SEGMENT_ID, VANTAGE_SCORE_BAND,
                 TIMES_MAILED_BUCKET, TRM10_TIER, DISTINCT_EPIN_COUNT, SOURCE_ROW_NUMBER)
            SELECT UUID_STRING(), ?, ?, ?, ?, V.BUCKET, V.TIER, V.VOLUME, V.ROW_NUM
            FROM (VALUES {_values(len(values), 4)}) AS V(BUCKET, TIER, VOLUME, ROW_NUM)
            """,
            [batch_id, campaign_id, segment_id, score_band, *[v for row in values for v in row]],
        )
    message = _activate_cde_version(session, batch_id, reason)
    seeded = ensure_working_grid(session, campaign_id, segment_id)
    return message, seeded


def _activate_cde_version(session, cde_load_batch_id, reason):
    """Direct SQL -- previously SP_PADM_ACTIVATE_CDE_VERSION (still in sql/procedures.sql for
    reference, no longer called). Marks one CDE batch IS_CURRENT (ACTIVE_FLAG) for its campaign +
    segment, retiring whichever batch was active before. Runs as its own transaction, same as the
    original two-call structure (load_cde_version()'s own insert transaction commits first)."""
    rows = session.sql(
        f"SELECT CAMPAIGN_ID, SEGMENT_ID, VALIDATION_STATUS FROM {SCHEMA}.DM_PADM_CDE_LOAD_BATCH "
        f"WHERE CDE_LOAD_BATCH_ID = ?", params=[cde_load_batch_id],
    ).collect()
    if not rows or rows[0][0] is None or rows[0][1] is None:
        raise ProcedureError("CDE load batch was not found.")
    campaign_id, segment_id, validation_status = rows[0][0], rows[0][1], rows[0][2]

    status_rows = session.sql(f"SELECT STATUS FROM {SCHEMA}.DM_PADM_CAMPAIGN_1 WHERE CAMPAIGN_ID = ?",
                               params=[campaign_id]).collect()
    if status_rows and status_rows[0][0] == "APPROVED":
        raise ProcedureError("Approved -- read only.")
    if validation_status != "VALID":
        raise ProcedureError("Only a validated CDE version can be activated.")
    if not reason or not reason.strip():
        raise ProcedureError("Change Reason is required.")
    reason = reason.strip()

    binds = {"campaign_id": campaign_id, "segment_id": segment_id, "batch_id": cde_load_batch_id, "reason": reason}

    previously_active = session.sql(
        f"SELECT CDE_LOAD_BATCH_ID, VERSION_NUMBER FROM {SCHEMA}.DM_PADM_CDE_LOAD_BATCH "
        f"WHERE CAMPAIGN_ID = ? AND SEGMENT_ID = ? AND ACTIVE_FLAG = TRUE",
        params=[campaign_id, segment_id],
    ).collect()
    before = previously_active[0].as_dict() if previously_active else None

    with transaction(session):
        _change_event(
            session, campaign_id, "CDE_LOAD_BATCH", cde_load_batch_id, "VERSION_ACTIVATED",
            before, {"SEGMENT_ID": segment_id, "CDE_LOAD_BATCH_ID": cde_load_batch_id}, reason,
        )
        exec_sql(
            session,
            f"UPDATE {SCHEMA}.DM_PADM_CDE_LOAD_BATCH SET ACTIVE_FLAG = FALSE "
            f"WHERE CAMPAIGN_ID = %(campaign_id)s AND SEGMENT_ID = %(segment_id)s AND ACTIVE_FLAG = TRUE",
            binds,
        )
        exec_sql(
            session,
            f"UPDATE {SCHEMA}.DM_PADM_CDE_LOAD_BATCH SET ACTIVE_FLAG = TRUE, ACTIVATED_BY = CURRENT_USER(), "
            f"ACTIVATED_TS = CURRENT_TIMESTAMP() WHERE CDE_LOAD_BATCH_ID = %(batch_id)s",
            binds,
        )
    return "CDE version activated."
