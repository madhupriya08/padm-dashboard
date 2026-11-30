"""Tab 2 -- Signature Page: ACM-only, read-only starting shell, plus CPP -- the one field the
sign-off proposal has as a manual input entered directly on this page (not derived/assumption-
driven like the rest). Saved per segment via repository.save_segment_cpp_override()."""

import streamlit as st

from padm import repository, ui, validation

SCOPE = "signature_page"


def _cpp_section(session, campaign, rows):
    segments = rows[rows["SEGMENT_ID"].notna()].drop_duplicates(subset="SEGMENT_ID")
    if segments.empty:
        return
    definitions = repository.assumption_definitions(session)
    cpp_def = definitions[definitions["ASSUMPTION_CODE"] == "CPP"]
    if cpp_def.empty:
        st.error("CPP isn't defined in DM_PADM_ASSUMPTION_DEFINITION -- can't validate input.")
        return
    cpp_def = cpp_def.iloc[0]

    st.subheader("CPP (manual input)")
    st.caption("Entered per segment, directly on this page -- falls back to the calculated value "
               "(from assumptions/ACM) until set here.")
    frame = segments[["SEGMENT_ID", "SEGMENT_DESCRIPTION", "CPP"]].reset_index(drop=True)
    frame = frame.rename(columns={"SEGMENT_DESCRIPTION": "Segment", "CPP": "CPP ($)"})
    reason = ui.reason_input(f"sp_cpp_reason_{campaign['id']}", disabled=campaign["locked"])
    edited = st.data_editor(
        frame.drop(columns="SEGMENT_ID"), hide_index=True, use_container_width=True,
        disabled=campaign["locked"], column_config={
            "CPP ($)": st.column_config.NumberColumn("CPP ($)", format="$%.4f"),
        }, key=f"sp_cpp_editor_{campaign['id']}",
    )

    errors = []
    for i in frame.index:
        value = edited.loc[i, "CPP ($)"]
        if value == frame.loc[i, "CPP ($)"]:
            continue
        error = validation.validate(cpp_def, value)
        if error:
            errors.append(f"{frame.loc[i, 'Segment']}: {error}")
    for error in errors:
        st.error(error)

    if st.button("Save CPP", type="primary", icon=":material/save:",
                  disabled=campaign["locked"] or bool(errors), key=f"sp_cpp_save_{campaign['id']}"):
        if ui.require_reason(reason):
            def save():
                for i in frame.index:
                    value = edited.loc[i, "CPP ($)"]
                    if value == frame.loc[i, "CPP ($)"]:
                        continue
                    repository.save_segment_cpp_override(
                        session, campaign["id"], frame.loc[i, "SEGMENT_ID"],
                        float(value) if value is not None else None, reason.strip())
                return "CPP saved."
            ui.run_action(SCOPE, save)


def render(session):
    st.header("Signature Page")
    campaign = ui.require_campaign(session)
    if campaign is None:
        return
    ui.show_flash(SCOPE)
    st.caption(f"{campaign['name']} · data from ACM only (CSTONE_BIZ.REFERENCE) · one row per offer, as snapshotted. "
               "Calculated fields stay *pending* until assumptions and selections exist; they fill in on Signature Page 2.")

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
        ui.render_signature_page(rows, key=f"sp_table_{campaign['id']}", mask_calculated=True)
        with st.expander("Hidden fields (stored, not part of the sign-off sheet)"):
            hidden = ["OFFER_RESERVATION_CODE", "CAMPAIGN_YEAR", "CAMPAIGN_MONTH", "CAMPAIGN_MONTH_SEQUENCE",
                      "CAMPAIGN_TYPE", "MAIL_DATE", "ACM_SEGMENT", "POPULATION_DESCRIPTION", "TEST_PAIRINGS",
                      *[f"TIMES_MAILED_{i}_PERCENTAGE" for i in range(1, 9)], "TIMES_MAILED_9_PLUS_PERCENTAGE"]
            st.dataframe(rows[[c for c in hidden if c in rows.columns]], hide_index=True)
        _cpp_section(session, campaign, rows)
