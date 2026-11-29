"""Shared, cross-domain helpers used by every padm.repository submodule: the value-list SQL
builder, the APPROVED-campaign write guard, and the audit-trail writer. Every other submodule
imports from this one; this one imports from nothing else in the package, to keep the import
graph a simple star with no cycles."""

import json

from padm.db import SCHEMA, ProcedureError, exec_sql

READ_ONLY_STATUS = "APPROVED"
STALE_MESSAGE = "Record changed by another user -- reload."


def _values(row_count, column_count):
    row = "(" + ", ".join(["?"] * column_count) + ")"
    return ", ".join([row] * row_count)


def _assert_editable(session, campaign_id):
    """Inlines the STATUS lookup instead of calling campaign.campaign_status() -- every other
    submodule imports from this one, not the reverse, so this avoids a circular import."""
    rows = session.sql(f"SELECT STATUS FROM {SCHEMA}.DM_PADM_CAMPAIGN_1 WHERE CAMPAIGN_ID = ?",
                        params=[campaign_id]).collect()
    status = rows[0][0] if rows else None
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

