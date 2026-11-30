"""Segment Viewer: CDE volume upload/activation, the selection-percentage working grid, and
saving an immutable selection set."""

import hashlib
import json
import uuid

from padm.db import SCHEMA, ProcedureError, df, exec_sql, rows_affected, transaction

from ._shared import STALE_MESSAGE, _assert_editable, _change_event, _values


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
    """Direct SQL -- previously SP_PADM_SAVE_SELECTION_SET (no longer called -- see docs/PADM_ARCHITECTURE_REFERENCE.md section 5 for what it did; sql/drop_unused_procedures.sql drops it from the database). Snapshots DM_PADM_SELECTION_WORKING's dirty cells into a new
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
    """Direct SQL -- previously SP_PADM_ACTIVATE_CDE_VERSION (no longer called -- see docs/PADM_ARCHITECTURE_REFERENCE.md section 5 for what it did; sql/drop_unused_procedures.sql drops it from the database). Marks one CDE batch IS_CURRENT (ACTIVE_FLAG) for its campaign +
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
