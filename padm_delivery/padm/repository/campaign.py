import uuid

import pandas as pd

from padm.db import ACM, SCHEMA, ProcedureError, df, exec_sql, rows_affected, transaction

from ._shared import _change_event

CAMPAIGN_TYPES = ("MAIN", "REMAIL", "MULTIPLE_ACCOUNT")
CAMPAIGN_TYPE_LABELS = {"MAIN": "Main", "REMAIL": "Remail", "MULTIPLE_ACCOUNT": "Multiple Account"}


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


_MAILFILE_MONTHS = f"""
    SELECT DISTINCT DATE_TRUNC('MONTH', MAIL_DATE)::DATE AS REPORTING_MONTH FROM {ACM}.T_EXPERIAN_MAILFILE
    UNION
    SELECT DISTINCT DATE_TRUNC('MONTH', MAIL_DATE)::DATE FROM {ACM}.T_TRANSUNION_MAILFILE
    UNION
    SELECT DISTINCT DATE_TRUNC('MONTH', MAIL_DATE)::DATE FROM {ACM}.T_MAP_MAILFILE
"""


def campaigns(session):
    # HAS_ACM_DATA / HAS_MAILFILE_DATA tell the UI whether either real source still has anything
    # for this campaign's reporting month -- used to let a NEW (never-activated) campaign with no
    # real data anywhere be hidden from the list, instead of every historical month ACM has ever
    # recorded showing up as a dead placeholder row forever. Meaningless for an already-activated
    # campaign (it already has real snapshotted data by definition), so the UI only applies this
    # as a filter to STATUS = 'NEW' rows.
    return df(
        session,
        f"""
        SELECT T.CAMPAIGN_ID, T.CAMPAIGN_DISPLAY_NAME, T.REPORTING_MONTH, T.CAMPAIGN_TYPE, T.STATUS,
               T.CURRENT_WORKING_VERSION_NUMBER, T.SOURCE_MIN_MAIL_DATE, T.SOURCE_MAX_MAIL_DATE,
               T.SOURCE_CHANGE_PENDING_FLAG, T.UPDATED_BY, T.UPDATED_TS, T.LAST_ACM_CHECK_RUN_TS,
               IFF(A.REPORTING_MONTH IS NOT NULL, TRUE, FALSE) AS HAS_ACM_DATA,
               IFF(M.REPORTING_MONTH IS NOT NULL, TRUE, FALSE) AS HAS_MAILFILE_DATA
        FROM {SCHEMA}.VW_PADM_CAMPAIGN_CURRENT AS T
        LEFT JOIN ({_ACM_LATEST_SOURCE}) AS A
               ON A.REPORTING_MONTH = T.REPORTING_MONTH AND A.CAMPAIGN_TYPE = T.CAMPAIGN_TYPE
        LEFT JOIN ({_MAILFILE_MONTHS}) AS M
               ON M.REPORTING_MONTH = T.REPORTING_MONTH
        ORDER BY T.REPORTING_MONTH DESC, T.CAMPAIGN_TYPE
        """,
    )


def campaign_candidate(session, reporting_month, campaign_type):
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
          AND ((%(t)s = 'MULTIPLE_ACCOUNT' AND UPPER(TRIM(S.SOURCE_CAMPAIGN_TYPE_NAME)) = 'MULTIPLE ACCOUNT')
            OR (%(t)s = 'MAIN' AND UPPER(TRIM(S.SOURCE_CAMPAIGN_GROUP_CODE)) = 'PADM')
            OR (%(t)s = 'REMAIL' AND UPPER(TRIM(S.SOURCE_CAMPAIGN_GROUP_CODE)) IN ('MAP', 'PAREMAIL')))
        ORDER BY S.OFFER_RESERVATION_CODE
        """,
        {"m": reporting_month, "t": campaign_type},
    )


def discover_campaign(session, reporting_month, campaign_type):
    before_rows = session.sql(
        f"SELECT CAMPAIGN_ID, SOURCE_MIN_MAIL_DATE, SOURCE_MAX_MAIL_DATE, CAMPAIGN_DISPLAY_NAME "
        f"FROM {SCHEMA}.DM_PADM_CAMPAIGN_1 WHERE REPORTING_MONTH = ? AND CAMPAIGN_TYPE = ?",
        params=[reporting_month, campaign_type],
    ).collect()
    before = before_rows[0].as_dict() if before_rows else None

    with transaction(session):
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
    rows = session.sql(
        f"SELECT CAMPAIGN_ID, STATUS FROM {SCHEMA}.DM_PADM_CAMPAIGN_1 WHERE REPORTING_MONTH = ? AND CAMPAIGN_TYPE = ?",
        params=[reporting_month, campaign_type],
    ).collect()
    return (str(rows[0][0]), rows[0][1]) if rows else (None, None)


def create_manual_campaign(session, reporting_month, campaign_type):
    month_name = reporting_month.strftime("%B")
    type_label = CAMPAIGN_TYPE_LABELS.get(campaign_type, campaign_type)
    sequence = (reporting_month.month - 1) * 2 + {"MAIN": 1, "REMAIL": 2}.get(campaign_type, 3)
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


def rename_campaign(session, campaign_id, new_name, reason):
    rows = session.sql(
        f"SELECT CAMPAIGN_DISPLAY_NAME FROM {SCHEMA}.DM_PADM_CAMPAIGN_1 WHERE CAMPAIGN_ID = ?",
        params=[campaign_id],
    ).collect()
    if not rows:
        raise ProcedureError("Campaign was not found.")
    old_name = rows[0][0]
    with transaction(session):
        exec_sql(
            session,
            f"""
            UPDATE {SCHEMA}.DM_PADM_CAMPAIGN_1
               SET CAMPAIGN_DISPLAY_NAME = %(name)s, ROW_VERSION = COALESCE(ROW_VERSION, 0) + 1,
                   UPDATED_BY = CURRENT_USER(), UPDATED_TS = CURRENT_TIMESTAMP()
             WHERE CAMPAIGN_ID = %(campaign_id)s
            """,
            {"name": new_name, "campaign_id": campaign_id},
        )
        _change_event(session, campaign_id, "CAMPAIGN", campaign_id, "RENAMED",
                      {"CAMPAIGN_DISPLAY_NAME": old_name}, {"CAMPAIGN_DISPLAY_NAME": new_name}, reason)
    return f"Renamed to \"{new_name}\"."


class _ActivationValidationFailed(Exception):
    pass


def _acm_type_filter(column="SOURCE_CAMPAIGN_GROUP_CODE"):
    type_name_column = column.replace("SOURCE_CAMPAIGN_GROUP_CODE", "SOURCE_CAMPAIGN_TYPE_NAME")
    return (f"((%(type)s = 'MULTIPLE_ACCOUNT' AND UPPER(TRIM({type_name_column})) = 'MULTIPLE ACCOUNT')"
            f" OR (%(type)s = 'MAIN' AND UPPER(TRIM({column})) = 'PADM')"
            f" OR (%(type)s = 'REMAIL' AND UPPER(TRIM({column})) IN ('MAP', 'PAREMAIL')))")


_ACM_TYPE_FILTER = _acm_type_filter()


def _insert_source_snapshot(session, binds):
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
          AND {_acm_type_filter("S.SOURCE_CAMPAIGN_GROUP_CODE")}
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
          AND ((? = 'MULTIPLE_ACCOUNT' AND UPPER(TRIM(SOURCE_CAMPAIGN_TYPE_NAME)) = 'MULTIPLE ACCOUNT')
            OR (? = 'MAIN' AND UPPER(TRIM(SOURCE_CAMPAIGN_GROUP_CODE)) = 'PADM')
            OR (? = 'REMAIL' AND UPPER(TRIM(SOURCE_CAMPAIGN_GROUP_CODE)) IN ('MAP', 'PAREMAIL')))
        """,
        params=[reporting_month, campaign_type, reporting_month, campaign_type, campaign_type, campaign_type],
    ).collect()
    eligible_count, source_hash = eligible[0][0], eligible[0][1]
    # SHA2(...) above always returns a non-null hash even when COUNT(*) = 0 (every piece going into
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
                       UPDATED_BY = CURRENT_USER(), UPDATED_TS = CURRENT_TIMESTAMP(),
                       -- Without this, SOURCE_LAST_MODIFIED_CHECKED stays NULL after activation,
                       -- so the very next ACM check treats "never checked" as "older than
                       -- anything" and immediately flags this freshly-activated campaign as
                       -- having new data -- a false positive, since it was just snapshotted with
                       -- the current data. Set it to the same value check_acm_updates() would
                       -- compute, so the next real check only fires on a genuine later change.
                       SOURCE_LAST_MODIFIED_CHECKED = COALESCE(
                           (SELECT S.LATEST_MODIFIED FROM ({_ACM_LATEST_SOURCE}) AS S
                             WHERE S.REPORTING_MONTH = %(reporting_month)s AND S.CAMPAIGN_TYPE = %(type)s),
                           SOURCE_LAST_MODIFIED_CHECKED
                       )
                 WHERE CAMPAIGN_ID = %(campaign_id)s
                """,
                binds,
            )
            if status != "DRAFT":
                exec_sql(
                    session,
                    f"""
                    INSERT INTO {SCHEMA}.DM_PADM_WORKFLOW_EVENT
                        (WORKFLOW_EVENT_ID, CAMPAIGN_ID, FROM_STATUS, TO_STATUS, EVENT_REASON,
                         EVENT_BY, EVENT_TS)
                    SELECT UUID_STRING(), %(campaign_id)s, %(old_status)s, 'DRAFT', %(reason)s,
                           CURRENT_USER(), CURRENT_TIMESTAMP()
                    """,
                    {**binds, "old_status": status},
                )
            exec_sql(
                session,
                f"""
                INSERT INTO {SCHEMA}.DM_PADM_CHANGE_EVENT
                    (CHANGE_EVENT_ID, CAMPAIGN_ID, ENTITY_TYPE, ENTITY_ID, CHANGE_TYPE,
                     BEFORE_VALUE, AFTER_VALUE, CHANGE_REASON, CHANGED_BY, CHANGED_AT)
                SELECT UUID_STRING(), %(campaign_id)s, 'CAMPAIGN_SOURCE_VERSION', %(source_version_id)s,
                       %(change_type)s, NULL,
                       OBJECT_CONSTRUCT('SOURCE_VERSION_NUMBER', %(next_version)s,
                                        'REPORTING_MONTH', %(reporting_month)s, 'CAMPAIGN_TYPE', %(type)s),
                       %(reason)s, CURRENT_USER(), CURRENT_TIMESTAMP()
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


# Columns compared to detect a COLUMN_CHANGED ACM refresh event -- the business-meaningful fields
# DM_PADM_CAMPAIGN_OFFER.SOURCE_ROW_HASH is already built from, plus every other field ACM actually
# carries per offer, so a real content change is never missed and reported as "no differences".
_ACM_DIFF_COLUMNS = ("PROGRAM_CODE", "PROGRAM_VERSION_NUMBER", "OFFER_DESCRIPTION", "SOURCE_CPP",
                     "OFFER_STATUS", "UNDERWRITING_FLAG", "CREDIT_BUREAU_SCORE", "CRS_SCORE",
                     "OFFER_SEGMENT_NAME", "TEST_TYPE", "PROMO_CODE", "APPROVAL_CODE",
                     "PROSPECT_TYPE", "PRINT_VENDOR_ID", "CREDIT_BUREAU_MODEL", "SOURCE_MAIL_DATE")


def _acm_diff_column_blocks(old_alias, new_alias, columns=_ACM_DIFF_COLUMNS):
    return "\nUNION ALL\n".join(f"""
        SELECT {old_alias}.OFFER_RESERVATION_CODE, 'COLUMN_CHANGED' AS CHANGE_CATEGORY, '{col}' AS COLUMN_NAME,
               TO_VARCHAR({old_alias}.{col}) AS BEFORE_VALUE, TO_VARCHAR({new_alias}.{col}) AS AFTER_VALUE
        FROM {{old_table}} {old_alias}
        JOIN {{new_table}} {new_alias} ON {new_alias}.OFFER_RESERVATION_CODE = {old_alias}.OFFER_RESERVATION_CODE
        WHERE {{old_where}}
          AND COALESCE(TO_VARCHAR({old_alias}.{col}), '') <> COALESCE(TO_VARCHAR({new_alias}.{col}), '')
    """ for col in columns)


def _record_acm_refresh(session, campaign_id, old_source_version_id, source_version_id,
                         old_version_number, next_version, reason):
    refresh_id = str(uuid.uuid4())
    binds = {"refresh_id": refresh_id, "campaign_id": campaign_id, "old_source_version_id": old_source_version_id,
             "source_version_id": source_version_id, "old_version": old_version_number, "next_version": next_version}

    column_blocks = _acm_diff_column_blocks("OLD", "NEW").format(
        old_table=f"{SCHEMA}.DM_PADM_CAMPAIGN_OFFER", new_table=f"{SCHEMA}.DM_PADM_CAMPAIGN_OFFER",
        old_where="OLD.CAMPAIGN_ID = %(campaign_id)s AND OLD.CAMPAIGN_SOURCE_VERSION_ID = %(old_source_version_id)s "
                  "AND NEW.CAMPAIGN_SOURCE_VERSION_ID = %(source_version_id)s",
    )
    exec_sql(session, f"""
        INSERT INTO {SCHEMA}.DM_PADM_ACM_REFRESH_CHANGE
            (ACM_REFRESH_CHANGE_ID, ACM_REFRESH_ID, CAMPAIGN_ID, OFFER_RESERVATION_CODE, CHANGE_CATEGORY,
             COLUMN_NAME, BEFORE_VALUE, AFTER_VALUE, BASE_SOURCE_VERSION_NUMBER, TARGET_SOURCE_VERSION_NUMBER)
        SELECT UUID_STRING(), %(refresh_id)s, %(campaign_id)s, OLD.OFFER_RESERVATION_CODE, 'OFFER_REMOVED', 'OFFER',
               OLD.OFFER_DESCRIPTION, NULL, %(old_version)s, %(next_version)s
        FROM {SCHEMA}.DM_PADM_CAMPAIGN_OFFER OLD
        WHERE OLD.CAMPAIGN_ID = %(campaign_id)s AND OLD.CAMPAIGN_SOURCE_VERSION_ID = %(old_source_version_id)s
          AND NOT EXISTS (SELECT 1 FROM {SCHEMA}.DM_PADM_CAMPAIGN_OFFER NEW
                          WHERE NEW.CAMPAIGN_SOURCE_VERSION_ID = %(source_version_id)s
                            AND NEW.OFFER_RESERVATION_CODE = OLD.OFFER_RESERVATION_CODE)
        UNION ALL
        SELECT UUID_STRING(), %(refresh_id)s, %(campaign_id)s, NEW.OFFER_RESERVATION_CODE, 'OFFER_ADDED', 'OFFER',
               NULL, NEW.OFFER_DESCRIPTION, %(old_version)s, %(next_version)s
        FROM {SCHEMA}.DM_PADM_CAMPAIGN_OFFER NEW
        WHERE NEW.CAMPAIGN_ID = %(campaign_id)s AND NEW.CAMPAIGN_SOURCE_VERSION_ID = %(source_version_id)s
          AND NOT EXISTS (SELECT 1 FROM {SCHEMA}.DM_PADM_CAMPAIGN_OFFER OLD
                          WHERE OLD.CAMPAIGN_SOURCE_VERSION_ID = %(old_source_version_id)s
                            AND OLD.OFFER_RESERVATION_CODE = NEW.OFFER_RESERVATION_CODE)
        UNION ALL
        SELECT UUID_STRING(), %(refresh_id)s, %(campaign_id)s, D.OFFER_RESERVATION_CODE, D.CHANGE_CATEGORY,
               D.COLUMN_NAME, D.BEFORE_VALUE, D.AFTER_VALUE, %(old_version)s, %(next_version)s
        FROM ({column_blocks}) AS D
    """, binds)

    counts = session.sql(f"""
        SELECT SUM(IFF(CHANGE_CATEGORY = 'OFFER_ADDED', 1, 0)), SUM(IFF(CHANGE_CATEGORY = 'OFFER_REMOVED', 1, 0)),
               COUNT(DISTINCT IFF(CHANGE_CATEGORY = 'COLUMN_CHANGED', OFFER_RESERVATION_CODE, NULL)),
               SUM(IFF(CHANGE_CATEGORY = 'COLUMN_CHANGED', 1, 0))
        FROM {SCHEMA}.DM_PADM_ACM_REFRESH_CHANGE WHERE ACM_REFRESH_ID = ?
    """, params=[refresh_id]).collect()[0]
    added, removed, changed_offers, changed_columns = (int(c or 0) for c in counts)

    exec_sql(session, f"""
        INSERT INTO {SCHEMA}.DM_PADM_ACM_REFRESH
            (ACM_REFRESH_ID, CAMPAIGN_ID, BASE_SOURCE_VERSION_NUMBER, TARGET_SOURCE_VERSION_NUMBER,
             REFRESH_STATUS, ADDED_OFFER_COUNT, REMOVED_OFFER_COUNT, CHANGED_OFFER_COUNT, CHANGED_COLUMN_COUNT,
             REPROCESSED_BY, REPROCESSED_TS)
        SELECT %(refresh_id)s, %(campaign_id)s, %(old_version)s, %(next_version)s, 'REPROCESSED',
               %(added)s, %(removed)s, %(changed_offers)s, %(changed_columns)s, CURRENT_USER(), CURRENT_TIMESTAMP()
    """, {**binds, "added": added, "removed": removed, "changed_offers": changed_offers,
          "changed_columns": changed_columns})
    return refresh_id, added, removed, changed_offers, changed_columns


def reprocess_campaign(session, campaign_id, reason):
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
          AND ((? = 'MULTIPLE_ACCOUNT' AND UPPER(TRIM(SOURCE_CAMPAIGN_TYPE_NAME)) = 'MULTIPLE ACCOUNT')
            OR (? = 'MAIN' AND UPPER(TRIM(SOURCE_CAMPAIGN_GROUP_CODE)) = 'PADM')
            OR (? = 'REMAIL' AND UPPER(TRIM(SOURCE_CAMPAIGN_GROUP_CODE)) IN ('MAP', 'PAREMAIL')))
        """,
        params=[reporting_month, campaign_type, reporting_month, campaign_type, campaign_type, campaign_type],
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
            _refresh_id, _added, _removed, _changed_offers, _changed_columns = _record_acm_refresh(
                session, campaign_id, old_source_version_id, source_version_id,
                old_version_number, next_version, reason.strip())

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
                       UPDATED_BY = CURRENT_USER(), UPDATED_TS = CURRENT_TIMESTAMP(),
                       -- Same reason as activate_campaign() -- without this, the very next ACM
                       -- check would immediately re-flag this campaign even though it was just
                       -- reprocessed with the current data.
                       SOURCE_LAST_MODIFIED_CHECKED = COALESCE(
                           (SELECT S.LATEST_MODIFIED FROM ({_ACM_LATEST_SOURCE}) AS S
                             WHERE S.REPORTING_MONTH = %(reporting_month)s AND S.CAMPAIGN_TYPE = %(type)s),
                           SOURCE_LAST_MODIFIED_CHECKED
                       )
                 WHERE CAMPAIGN_ID = %(campaign_id)s
                """,
                binds,
            )
            exec_sql(
                session,
                f"""
                INSERT INTO {SCHEMA}.DM_PADM_WORKFLOW_EVENT
                    (WORKFLOW_EVENT_ID, CAMPAIGN_ID, FROM_STATUS, TO_STATUS, EVENT_REASON, EVENT_COMMENT,
                     EVENT_BY, EVENT_TS)
                SELECT UUID_STRING(), %(campaign_id)s, %(old_status)s, 'DRAFT', %(reason)s,
                       'ACM source data changed -- campaign reprocessed (source v' || %(next_version)s || ')',
                       CURRENT_USER(), CURRENT_TIMESTAMP()
                """,
                {**binds, "old_status": status},
            )
            exec_sql(
                session,
                f"""
                INSERT INTO {SCHEMA}.DM_PADM_CHANGE_EVENT
                    (CHANGE_EVENT_ID, CAMPAIGN_ID, ENTITY_TYPE, ENTITY_ID, CHANGE_TYPE,
                     BEFORE_VALUE, AFTER_VALUE, CHANGE_REASON, CHANGED_BY, CHANGED_AT)
                SELECT UUID_STRING(), %(campaign_id)s, 'CAMPAIGN_SOURCE_VERSION', %(source_version_id)s,
                       'CAMPAIGN_REPROCESSED',
                       OBJECT_CONSTRUCT('STATUS', %(old_status)s, 'SOURCE_VERSION_NUMBER', %(old_version)s),
                       OBJECT_CONSTRUCT('STATUS', 'DRAFT', 'SOURCE_VERSION_NUMBER', %(next_version)s,
                                        'OFFERS_ADDED', %(added)s, 'OFFERS_REMOVED', %(removed)s,
                                        'OFFERS_CHANGED', %(changed_offers)s, 'FIELD_CHANGES', %(changed_columns)s),
                       %(reason)s, CURRENT_USER(), CURRENT_TIMESTAMP()
                """,
                {**binds, "old_status": status, "old_version": old_version_number, "added": _added,
                 "removed": _removed, "changed_offers": _changed_offers, "changed_columns": _changed_columns},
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

    if _added == 0 and _removed == 0 and _changed_offers == 0:
        change_summary = "no tracked offer/field differences were found in this refresh"
    else:
        change_summary = (f"{_added} offer(s) added, {_removed} removed, {_changed_offers} offer(s) with "
                           f"{_changed_columns} field change(s)")
    return campaign_id, (
        f"Campaign reprocessed with the latest ACM data (source v{next_version}); status reset to DRAFT. "
        f"Offers: {offer_count}. {change_summary.capitalize()} -- see \"ACM refresh history\" below for detail. "
        f"Review the Pre Signature Page and Signature Page before resubmitting."
    )


def acm_change_preview(session, campaign_id):
    """Read-only before/after diff of the campaign's current offer snapshot vs. the live ACM
    source, for display before Reprocess runs. Mirrors the dedup/compare logic Reprocess itself
    uses (_insert_source_snapshot / _record_acm_refresh) but writes nothing."""
    header = session.sql(
        f"SELECT REPORTING_MONTH, CAMPAIGN_TYPE FROM {SCHEMA}.DM_PADM_CAMPAIGN_1 WHERE CAMPAIGN_ID = ?",
        params=[campaign_id],
    ).collect()
    if not header:
        return None
    reporting_month, campaign_type = header[0][0], header[0][1]
    binds = {"campaign_id": campaign_id, "reporting_month": reporting_month, "type": campaign_type}

    column_blocks = _acm_diff_column_blocks("OLD", "NEW").format(
        old_table="OLD_OFFER", new_table="LIVE_OFFER",
        old_where="TRUE",
    )
    live_cte = f"""
        WITH LIVE_OFFER AS (
            SELECT S.OFFER_RESERVATION_CODE, S.PROGRAM_CODE, S.PROGRAM_VERSION_NUMBER,
                   S.OFFER_DESCRIPTION, S.SOURCE_CPP, S.SOURCE_OFFER_STATUS AS OFFER_STATUS,
                   S.UNDERWRITING_FLAG, S.CREDIT_BUREAU_SCORE, S.CRS_SCORE,
                   S.ACM_SEGMENT_NAME AS OFFER_SEGMENT_NAME, S.TEST_TYPE, S.PROMO AS PROMO_CODE,
                   S.IVR AS APPROVAL_CODE, S.PROSPECT_TYPE, S.PRINT_VENDOR_ID,
                   S.CREDIT_BUREAU_MODEL, S.SOURCE_MAIL_DATE
            FROM {SCHEMA}.VW_PADM_ACM_OFFER_SOURCE AS S
            WHERE DATE_TRUNC('MONTH', S.SOURCE_MAIL_DATE)::DATE = %(reporting_month)s
              AND {_acm_type_filter("S.SOURCE_CAMPAIGN_GROUP_CODE")}
            QUALIFY ROW_NUMBER() OVER (
                PARTITION BY S.OFFER_RESERVATION_CODE ORDER BY S.SOURCE_MAIL_DATE DESC, S.SOURCE_RECORD_ID DESC
            ) = 1
        ),
        OLD_OFFER AS (
            SELECT OFFER_RESERVATION_CODE, PROGRAM_CODE, PROGRAM_VERSION_NUMBER, OFFER_DESCRIPTION,
                   SOURCE_CPP, OFFER_STATUS, UNDERWRITING_FLAG, CREDIT_BUREAU_SCORE, CRS_SCORE,
                   OFFER_SEGMENT_NAME, TEST_TYPE, PROMO_CODE, APPROVAL_CODE, PROSPECT_TYPE,
                   PRINT_VENDOR_ID, CREDIT_BUREAU_MODEL, SOURCE_MAIL_DATE
            FROM {SCHEMA}.DM_PADM_CAMPAIGN_OFFER
            WHERE CAMPAIGN_ID = %(campaign_id)s AND IS_CURRENT = TRUE
        )
    """
    diff = df(
        session,
        f"""
        {live_cte}
        SELECT OLD_OFFER.OFFER_RESERVATION_CODE, 'OFFER_REMOVED' AS CHANGE_CATEGORY, 'OFFER' AS COLUMN_NAME,
               OLD_OFFER.OFFER_DESCRIPTION AS BEFORE_VALUE, NULL AS AFTER_VALUE
        FROM OLD_OFFER
        WHERE NOT EXISTS (SELECT 1 FROM LIVE_OFFER
                          WHERE LIVE_OFFER.OFFER_RESERVATION_CODE = OLD_OFFER.OFFER_RESERVATION_CODE)
        UNION ALL
        SELECT LIVE_OFFER.OFFER_RESERVATION_CODE, 'OFFER_ADDED', 'OFFER', NULL, LIVE_OFFER.OFFER_DESCRIPTION
        FROM LIVE_OFFER
        WHERE NOT EXISTS (SELECT 1 FROM OLD_OFFER
                          WHERE OLD_OFFER.OFFER_RESERVATION_CODE = LIVE_OFFER.OFFER_RESERVATION_CODE)
        UNION ALL
        SELECT D.OFFER_RESERVATION_CODE, D.CHANGE_CATEGORY, D.COLUMN_NAME, D.BEFORE_VALUE, D.AFTER_VALUE
        FROM ({column_blocks}) AS D
        ORDER BY CHANGE_CATEGORY, OFFER_RESERVATION_CODE, COLUMN_NAME
        """,
        binds,
    )
    counts = df(
        session,
        f"""
        {live_cte}
        SELECT (SELECT COUNT(*) FROM OLD_OFFER) AS OLD_COUNT, (SELECT COUNT(*) FROM LIVE_OFFER) AS LIVE_COUNT,
               (SELECT MIN(SOURCE_MAIL_DATE) FROM OLD_OFFER) AS OLD_MIN, (SELECT MAX(SOURCE_MAIL_DATE) FROM OLD_OFFER) AS OLD_MAX,
               (SELECT MIN(SOURCE_MAIL_DATE) FROM LIVE_OFFER) AS LIVE_MIN, (SELECT MAX(SOURCE_MAIL_DATE) FROM LIVE_OFFER) AS LIVE_MAX
        """,
        binds,
    ).iloc[0]
    old_count, live_count = counts["OLD_COUNT"], counts["LIVE_COUNT"]
    old_min, old_max, live_min, live_max = counts["OLD_MIN"], counts["OLD_MAX"], counts["LIVE_MIN"], counts["LIVE_MAX"]
    if old_count != live_count or old_min != live_min or old_max != live_max:
        row_summary = pd.DataFrame([{
            "OFFER_RESERVATION_CODE": None, "CHANGE_CATEGORY": "ROW_COUNT_OR_DATE_RANGE_CHANGED",
            "COLUMN_NAME": "OFFER_COUNT / MAIL_DATE_RANGE",
            "BEFORE_VALUE": f"{old_count} offers, {old_min} to {old_max}",
            "AFTER_VALUE": f"{live_count} offers, {live_min} to {live_max}",
        }])
        diff = pd.concat([row_summary, diff], ignore_index=True)
    return diff


def acm_refresh_history(session, campaign_id):
    return df(
        session,
        f"""
        SELECT ACM_REFRESH_ID, BASE_SOURCE_VERSION_NUMBER, TARGET_SOURCE_VERSION_NUMBER, REFRESH_STATUS,
               ADDED_OFFER_COUNT, REMOVED_OFFER_COUNT, CHANGED_OFFER_COUNT, CHANGED_COLUMN_COUNT,
               REPROCESSED_BY, REPROCESSED_TS
        FROM {SCHEMA}.DM_PADM_ACM_REFRESH
        WHERE CAMPAIGN_ID = %(c)s
        ORDER BY REPROCESSED_TS DESC NULLS LAST
        """,
        {"c": campaign_id},
    )


def acm_refresh_changes(session, campaign_id, acm_refresh_id):
    return df(
        session,
        f"""
        SELECT OFFER_RESERVATION_CODE, CHANGE_CATEGORY, COLUMN_NAME, BEFORE_VALUE, AFTER_VALUE
        FROM {SCHEMA}.DM_PADM_ACM_REFRESH_CHANGE
        WHERE CAMPAIGN_ID = %(c)s AND ACM_REFRESH_ID = %(r)s
        ORDER BY CHANGE_CATEGORY, OFFER_RESERVATION_CODE, COLUMN_NAME
        """,
        {"c": campaign_id, "r": acm_refresh_id},
    )


_ACM_MANDATORY_FILTER = """
    O.CAMPAIGN_GROUP_MAIL_DATE IS NOT NULL
    AND UPPER(TRIM(O.CAMPAIGN_TYPE_CHANNEL_TYPE)) = 'MAIL'
    AND UPPER(TRIM(O.CAMPAIGN_OFFER_STATUS)) IN ('ACTIVE', 'WORKING')
    AND COALESCE(O.CAMPAIGN_OFFER_REMOVED_FLAG, FALSE) = FALSE
    AND O.CAMPAIGN_IDENTIFICATION_CODE IS NOT NULL
    AND UPPER(TRIM(O.CAMPAIGN_GROUP_CODE)) IN ('PADM', 'MAP', 'PAREMAIL')
    AND UPPER(TRIM(O.PROGRAM_CODE)) NOT LIKE 'W%'
    AND LENGTH(TRIM(O.CAMPAIGN_OFFER_RESERVATION_CODE)) <= 6
"""
_ACM_LATEST_SOURCE = f"""
    SELECT DATE_TRUNC('MONTH', O.CAMPAIGN_GROUP_MAIL_DATE)::DATE AS REPORTING_MONTH,
           -- Matches VW_PADM_ACM_CAMPAIGN_CANDIDATE's live CASE exactly, ELSE NULL included --
           -- _ACM_MANDATORY_FILTER already restricts CAMPAIGN_GROUP_CODE to PADM/MAP/PAREMAIL,
           -- so ELSE never fires today, but a silent 'REMAIL' default would misclassify anything
           -- that filter is ever loosened to admit.
           CASE
               WHEN UPPER(TRIM(O.CAMPAIGN_TYPE_NAME)) = 'MULTIPLE ACCOUNT' THEN 'MULTIPLE_ACCOUNT'
               WHEN UPPER(TRIM(O.CAMPAIGN_GROUP_CODE)) = 'PADM' THEN 'MAIN'
               WHEN UPPER(TRIM(O.CAMPAIGN_GROUP_CODE)) IN ('MAP', 'PAREMAIL')
                    AND COALESCE(UPPER(TRIM(O.CAMPAIGN_TYPE_NAME)), '') <> 'MULTIPLE ACCOUNT' THEN 'REMAIL'
               ELSE NULL
           END AS CAMPAIGN_TYPE,
           MAX(O.LAST_MODIFIED_DATE) AS LATEST_MODIFIED
    FROM CSTONE_BIZ.REFERENCE.T_ACM_CAMPAIGN_OFFERS AS O
    WHERE {_ACM_MANDATORY_FILTER}
      -- Without this, the scan covers every month ACM has ever recorded (years of history,
      -- most of it irrelevant to any real campaign) -- bounding it to the earliest month any
      -- non-NEW PADM campaign actually cares about cuts that down to just the real range.
      AND O.CAMPAIGN_GROUP_MAIL_DATE >= (
          SELECT MIN(REPORTING_MONTH) FROM {SCHEMA}.DM_PADM_CAMPAIGN_1 WHERE STATUS <> 'NEW'
      )
    GROUP BY 1, 2
"""


def check_acm_updates(session):
    """The real "Check for ACM Source Updates" action -- same MANDATORY_ACM_FILTER and MERGE logic
    as sql/acm_update_check.sql (the Snowflake Task) and scripts/check_acm_updates.py (its
    Task-free equivalent), just run here from a button instead of a schedule. Retrieves each
    activated campaign's latest ACM LAST_MODIFIED_DATE, compares it to what was stored at
    activation/last check, and sets SOURCE_CHANGE_PENDING_FLAG only when the source is genuinely
    newer. Writes one change-audit event per campaign actually flagged by this run."""
    with transaction(session):
        newly_flagged = df(
            session,
            f"""
            SELECT T.CAMPAIGN_ID, T.CAMPAIGN_DISPLAY_NAME
            FROM {SCHEMA}.DM_PADM_CAMPAIGN_1 AS T
            JOIN ({_ACM_LATEST_SOURCE}) AS S
                ON T.REPORTING_MONTH = S.REPORTING_MONTH AND T.CAMPAIGN_TYPE = S.CAMPAIGN_TYPE
            WHERE T.STATUS <> 'NEW'
              AND COALESCE(T.SOURCE_CHANGE_PENDING_FLAG, FALSE) = FALSE
              AND S.LATEST_MODIFIED > COALESCE(T.SOURCE_LAST_MODIFIED_CHECKED, '1900-01-01'::TIMESTAMP_NTZ)
            """,
        )
        exec_sql(
            session,
            f"""
            MERGE INTO {SCHEMA}.DM_PADM_CAMPAIGN_1 AS T
            USING ({_ACM_LATEST_SOURCE}) AS S
                ON T.REPORTING_MONTH = S.REPORTING_MONTH AND T.CAMPAIGN_TYPE = S.CAMPAIGN_TYPE
            WHEN MATCHED AND T.STATUS <> 'NEW' THEN UPDATE SET
                T.SOURCE_CHANGE_PENDING_FLAG = IFF(
                    S.LATEST_MODIFIED > COALESCE(T.SOURCE_LAST_MODIFIED_CHECKED, '1900-01-01'::TIMESTAMP_NTZ),
                    TRUE, T.SOURCE_CHANGE_PENDING_FLAG
                ),
                T.SOURCE_LAST_MODIFIED_CHECKED = S.LATEST_MODIFIED
            """,
        )
        # The MERGE above only touches a campaign when ACM has a matching row for its reporting
        # month/type -- a campaign whose month ACM hasn't loaded yet (e.g. a far-future month) is
        # silently skipped, which looks like "the button didn't do anything" for that row. Stamp
        # every activated campaign unconditionally so each one visibly reflects that a check ran,
        # whether or not ACM had new data to compare against.
        exec_sql(
            session,
            f"""
            UPDATE {SCHEMA}.DM_PADM_CAMPAIGN_1
               SET LAST_ACM_CHECK_RUN_TS = CURRENT_TIMESTAMP()
             WHERE STATUS <> 'NEW'
            """,
        )
        for _, row in newly_flagged.iterrows():
            _change_event(
                session, row["CAMPAIGN_ID"], "CAMPAIGN", row["CAMPAIGN_ID"], "ACM_SOURCE_CHECK",
                {"SOURCE_CHANGE_PENDING_FLAG": False}, {"SOURCE_CHANGE_PENDING_FLAG": True},
                "Automatic: newer ACM source data detected by the Check for ACM Source Updates action",
            )

    if newly_flagged.empty:
        return "ACM source check complete -- no campaigns need reprocessing."
    names = "; ".join(newly_flagged["CAMPAIGN_DISPLAY_NAME"])
    return (f"ACM source check complete -- {len(newly_flagged)} campaign(s) newly flagged for "
            f"reprocessing: {names}.")


def mark_source_change_pending_demo(session, campaign_id, reason):
    """Demo-only control: lets Reprocess be demonstrated live even when the real ACM source has no
    newer data to show. Updates only PADM's own campaign/source-version state -- never touches ACM
    source tables -- and is fully audited like any other write. The caller (UI) is responsible for
    gating this behind ENABLE_DEMO_CONTROLS; this function itself does not check that flag, so it
    must never be wired to anything but that gated control."""
    if not reason or not reason.strip():
        raise ProcedureError("Change Reason is required.")
    with transaction(session):
        rows = session.sql(
            f"SELECT STATUS, SOURCE_CHANGE_PENDING_FLAG FROM {SCHEMA}.DM_PADM_CAMPAIGN_1 WHERE CAMPAIGN_ID = ?",
            params=[campaign_id],
        ).collect()
        if not rows:
            raise ProcedureError("Campaign was not found.")
        status, was_pending = rows[0][0], rows[0][1]
        if status == "NEW":
            raise ProcedureError("Campaign hasn't been activated yet -- use Activate instead.")
        exec_sql(
            session,
            f"UPDATE {SCHEMA}.DM_PADM_CAMPAIGN_1 SET SOURCE_CHANGE_PENDING_FLAG = TRUE "
            f"WHERE CAMPAIGN_ID = %(c)s",
            {"c": campaign_id},
        )
        _change_event(
            session, campaign_id, "CAMPAIGN", campaign_id, "DEMO_SOURCE_CHANGE_MARKED",
            {"SOURCE_CHANGE_PENDING_FLAG": bool(was_pending)}, {"SOURCE_CHANGE_PENDING_FLAG": True},
            f"DEMO ONLY: {reason.strip()}",
        )
    return "Marked as source change pending (demo only) -- Reprocess is now available."


def transition_status(session, campaign_id, to_status, reason, comment=None):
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
                    (WORKFLOW_EVENT_ID, CAMPAIGN_ID, FROM_STATUS, TO_STATUS, EVENT_REASON, EVENT_COMMENT,
                     EVENT_BY, EVENT_TS)
                SELECT UUID_STRING(), %(campaign_id)s, %(from_status)s, 'IN_PROGRESS', %(reason)s,
                       COALESCE(%(comment)s || ' ', '') || '(working version v' || %(next_version)s || ')',
                       CURRENT_USER(), CURRENT_TIMESTAMP()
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
                    (WORKFLOW_EVENT_ID, CAMPAIGN_ID, FROM_STATUS, TO_STATUS, EVENT_REASON, EVENT_COMMENT,
                     EVENT_BY, EVENT_TS)
                SELECT UUID_STRING(), %(campaign_id)s, %(from_status)s, 'APPROVED', %(reason)s, %(comment)s,
                       CURRENT_USER(), CURRENT_TIMESTAMP()
                """,
                binds,
            )
            _change_event(
                session, campaign_id, "SIGNATURE_PAGE_2", campaign_id, "APPROVED",
                {"STATUS": from_status},
                {"STATUS": "APPROVED", "SIGNATURE_VERSION_NUMBER": snapshot_version, "WORKING_VERSION_NUMBER": working_version},
                reason,
            )

        else:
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
                    (WORKFLOW_EVENT_ID, CAMPAIGN_ID, FROM_STATUS, TO_STATUS, EVENT_REASON, EVENT_COMMENT,
                     EVENT_BY, EVENT_TS)
                SELECT UUID_STRING(), %(campaign_id)s, %(from_status)s, 'REJECTED', %(reason)s, %(comment)s,
                       CURRENT_USER(), CURRENT_TIMESTAMP()
                """,
                binds,
            )
            exec_sql(
                session,
                f"""
                INSERT INTO {SCHEMA}.DM_PADM_WORKFLOW_EVENT
                    (WORKFLOW_EVENT_ID, CAMPAIGN_ID, FROM_STATUS, TO_STATUS, EVENT_REASON, EVENT_COMMENT,
                     EVENT_BY, EVENT_TS)
                SELECT UUID_STRING(), %(campaign_id)s, 'REJECTED', 'DRAFT', %(reason)s,
                       'Returned to draft after rejection', CURRENT_USER(), CURRENT_TIMESTAMP()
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
        ORDER BY CHANGED_AT DESC NULLS LAST LIMIT %(n)s
        """,
        params,
    )


def previous_campaign(session, campaign_id):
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


def campaigns_for_month(session, reporting_month):
    return df(
        session,
        f"""
        SELECT CAMPAIGN_ID, CAMPAIGN_DISPLAY_NAME, REPORTING_MONTH, CAMPAIGN_TYPE, STATUS,
               SOURCE_MIN_MAIL_DATE, SOURCE_MAX_MAIL_DATE, SOURCE_CHANGE_PENDING_FLAG,
               CURRENT_WORKING_VERSION_NUMBER, ROW_VERSION
        FROM {SCHEMA}.VW_PADM_CAMPAIGN_CURRENT WHERE REPORTING_MONTH = %(m)s
        ORDER BY CASE CAMPAIGN_TYPE WHEN 'MAIN' THEN 0 WHEN 'REMAIL' THEN 1 ELSE 2 END
        """,
        {"m": reporting_month},
    )
