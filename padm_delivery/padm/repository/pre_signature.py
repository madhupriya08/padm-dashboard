"""Pre Signature Page (Tab 2): the live offer-grain view across one or two campaigns (Main and
Remail for the same month), the Volume/Quantity/Owner-Approver tracking fields, and carrying them
forward from the previous campaign until saved here."""

import pandas as pd

from padm.db import SCHEMA, df, exec_sql, transaction

from ._shared import READ_ONLY_STATUS, _change_event
from .campaign import campaign_status, previous_campaign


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
