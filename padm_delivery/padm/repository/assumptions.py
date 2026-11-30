"""Campaign and segment assumptions (Assumptions and CDE Upload tab, Segment Viewer): Unit Cost
at the campaign level, the full override set at the segment level, and Signature Page's
CPP-only manual-input editor."""

from padm.db import SCHEMA, ProcedureError, df, exec_sql, transaction

from ._shared import STALE_MESSAGE, _assert_editable, _change_event
from .campaign import previous_campaign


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
    Direct SQL -- previously SP_PADM_SAVE_CAMPAIGN_ASSUMPTION (no longer called -- see docs/PADM_ARCHITECTURE_REFERENCE.md section 5 for what it did; sql/drop_unused_procedures.sql drops it from the database). Same validations, same versioning, same tables written."""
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
    previously SP_PADM_SAVE_SEGMENT_ASSUMPTION (no longer called -- see
    docs/PADM_ARCHITECTURE_REFERENCE.md section 5 for what it did; sql/drop_unused_procedures.sql
    drops it from the database). Same validations, same versioning, same tables written. Unlike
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
