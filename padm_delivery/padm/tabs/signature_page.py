import streamlit as st

from padm import exports, repository, ui

SCOPE = "signature_page"


def _cpp_section(session, campaign):
    segments = repository.campaign_segments(session, campaign["id"])
    if segments.empty:
        return
    with st.expander("CPP (manual input, per segment)", expanded=False):
        st.caption("CPP is entered here per segment, not calculated. Leave the box blank and Save to "
                   "clear a manual value and fall back to the calculated CPP instead.")
        reason = ui.reason_input(f"sp_cpp_reason_{campaign['id']}", disabled=campaign["locked"])
        for _, seg in segments.iterrows():
            segment_id = seg["SEGMENT_ID"]
            current = repository.segment_assumption_current(session, campaign["id"], segment_id)
            override = current.iloc[0]["CPP_OVERRIDE"] if not current.empty else None
            c1, c2, c3 = st.columns([3, 2, 1])
            c1.markdown(f"**{seg['SEGMENT_NAME']}**")
            text = c2.text_input(
                "CPP", value="" if override is None else f"{float(override):.4f}",
                key=f"sp_cpp_{campaign['id']}_{segment_id}", disabled=campaign["locked"],
                label_visibility="collapsed", placeholder="Not set -- using calculated value")
            if c3.button("Save", key=f"sp_cpp_save_{campaign['id']}_{segment_id}", disabled=campaign["locked"]):
                if ui.require_reason(reason):
                    stripped = text.strip()
                    try:
                        value = float(stripped) if stripped else None
                    except ValueError:
                        st.error("CPP must be a number.")
                    else:
                        ui.run_action(
                            SCOPE, lambda sid=segment_id, v=value: repository.save_segment_cpp_override(
                                session, campaign["id"], sid, v, reason.strip()))


def render(session):
    st.header("Signature Page")
    st.caption("Pick any month/year/type -- not just the campaign active on the Campaign tab.")
    campaign = ui.pick_campaign(
        session, "sp", exclude_types=("MULTIPLE_ACCOUNT",),
        exclude_reason="Multiple Account campaigns are not shown on the Signature Page.")
    if campaign is None:
        return
    ui.show_flash(SCOPE)
    st.caption(f"{campaign['name']} · data from ACM only (CSTONE_BIZ.REFERENCE) · one row per offer, as snapshotted.")
    _cpp_section(session, campaign)

    rows = repository.signature_live(session, campaign["id"])
    if rows.empty:
        prior = repository.previous_campaign(session, campaign["id"])
        if prior.empty:
            st.info("No ACM offers are snapshotted for this campaign and no previous campaign exists.")
        else:
            st.info(f"No offers on this campaign yet -- showing the previous campaign's ACM values "
                   f"({prior.iloc[0]['CAMPAIGN_DISPLAY_NAME']}).")
            rows = repository.signature_live(session, prior.iloc[0]["CAMPAIGN_ID"])

    if not rows.empty:
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Offers", len(rows))
        total_quantity = rows["QUANTITY"].sum() if "QUANTITY" in rows.columns else None
        m2.metric("Total Quantity", f"{total_quantity:,.0f}" if total_quantity is not None else "pending")
        # mask_calculated=True below always renders every "calculated" column as "pending" on this
        # live view (by design -- they only fill in once Signature Page 2 actually runs), so the
        # count is simply how many such columns exist, not a per-row data check.
        pending_count = sum(1 for *_rest, calculated in ui.SIGNATURE_COLUMNS if calculated)
        m3.metric("Pending Required Inputs", pending_count)
        m4.metric("Source Status", "ACM changed" if campaign["source_change_pending"] else "Up to date")
        st.caption("Totals and pending-input counts reflect what's actually available right now -- "
                   "a calculated column shown as \"pending\" above is not included in any total.")

        expanded = st.toggle("Expand table", key=f"sp_expanded_{campaign['id']}",
                              help="Standard view uses a fixed height with internal scrolling; "
                                   "expanded raises that height for a long offer list.")
        ui.render_signature_page(rows, key=f"sp_table_{campaign['id']}", mask_calculated=True,
                                  expanded=expanded)
        export_frame, _colors = ui.signature_frame(rows, mask_calculated=True)
        try:
            st.download_button(
                "Export to Excel", exports.to_excel(
                    export_frame, f"PADM Signature Page -- {campaign['name']}",
                    f"Live view · Campaign type {ui.TYPE_LABELS.get(campaign['type'], campaign['type'])} · "
                    f"Status {campaign['status']}"),
                f"padm_signature_page_{campaign['reporting_month']}_{campaign['type']}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                icon=":material/table_view:", key=f"sp_export_{campaign['id']}",
            )
        except ImportError:
            st.caption("Excel export needs the openpyxl package.")
        with st.expander("Hidden fields (stored, not part of the sign-off sheet)"):
            hidden = ["OFFER_RESERVATION_CODE", "CAMPAIGN_YEAR", "CAMPAIGN_MONTH", "CAMPAIGN_MONTH_SEQUENCE",
                      "CAMPAIGN_TYPE", "MAIL_DATE", "ACM_SEGMENT", "POPULATION_DESCRIPTION", "TEST_PAIRINGS",
                      *[f"TIMES_MAILED_{i}_PERCENTAGE" for i in range(1, 9)], "TIMES_MAILED_9_PLUS_PERCENTAGE"]
            st.dataframe(rows[[c for c in hidden if c in rows.columns]], hide_index=True)
