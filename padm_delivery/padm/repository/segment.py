"""Create Segment (Tab 4) and the segment master data it manages: segment definitions, offer
allocations, and the reference dropdown lists segment creation reads from."""

import json
import uuid

from padm.db import SCHEMA, ProcedureError, df, exec_sql, rows_affected, transaction

from ._shared import STALE_MESSAGE, _assert_editable, _change_event, _values
from .campaign import previous_campaign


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
