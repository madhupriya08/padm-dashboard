import streamlit as st

from padm import repository, ui

SCOPE = "cde_bulk_upload"


def _status_badge(status):
    colors = {"STAGED": "blue", "ACTIVATED": "green"}
    return f":{colors.get(status, 'gray')}-badge[{status}]"


def _route_badge(status):
    colors = {"ROUTED": "green", "MISSING": "orange", "AMBIGUOUS": "red", "NO_MATRIX_KEY": "gray"}
    return f":{colors.get(status, 'gray')}-badge[{status}]"


def _upload_section(session, campaign):
    st.caption("Upload the monthly CDE workbook once -- every sheet is read for content, not by name: a sheet "
               "with Score / Times Mailed / a count column becomes a DATA sheet, a sheet with a Matrix Key plus a "
               "tab/sheet reference column becomes the MATRIX sheet routing each segment to its DATA sheet. "
               "No sheet names or column layouts are hardcoded.")
    uploaded = st.file_uploader("CDE workbook (.xlsx)", type=["xlsx", "xls"], disabled=campaign["locked"],
                                 key=f"cbu_file_{campaign['id']}")
    if uploaded is None:
        return
    reason = ui.reason_input(f"cbu_reason_{campaign['id']}", disabled=campaign["locked"])
    if st.button("Stage upload", type="primary", icon=":material/upload_file:",
                 disabled=campaign["locked"], key=f"cbu_stage_{campaign['id']}"):
        if ui.require_reason(reason):
            raw = uploaded.getvalue()

            def _go():
                return repository.stage_upload(session, campaign["id"], campaign["type"], campaign["reporting_month"],
                                                 campaign["working_version"], raw, uploaded.name, reason.strip())

            ui.run_action(SCOPE, _go, success_message=lambda result:
                          f"Staged: {result[1]['sheets']} sheet(s) ({result[1]['data_sheets']} DATA, "
                          f"{result[1]['matrix_sheets']} MATRIX), {result[1]['valid_rows']} valid row(s), "
                          f"{result[1]['rejected_rows']} rejected.")


def _batch_detail(session, campaign, batch):
    batch_id = batch["CDE_UPLOAD_BATCH_ID"]
    with st.container(border=True):
        c1, c2, c3 = st.columns([3, 1, 1])
        c1.markdown(f"**{batch['SOURCE_FILE_NAME']}** -- uploaded by {batch['UPLOADED_BY']} at {batch['UPLOADED_TS']}")
        c2.markdown(_status_badge(batch["BATCH_STATUS"]))
        c3.caption(f"{batch['DATA_SHEET_COUNT']} DATA / {batch['MATRIX_SHEET_COUNT']} MATRIX sheet(s)")
        st.caption(f"{batch['SOURCE_ROW_COUNT']} source row(s) -- {batch['VALID_ROW_COUNT']} valid, "
                   f"{batch['REJECTED_ROW_COUNT']} rejected.")

        if batch["REJECTED_ROW_COUNT"]:
            rejected = repository.batch_rejected_rows(session, batch_id)
            with st.expander(f"Rejected rows ({len(rejected)})", expanded=True):
                st.dataframe(rejected, hide_index=True)
            st.warning("Fix the source workbook and re-upload -- a batch with rejected rows can't be activated.",
                       icon=":material/error:")
            return

        readiness = repository.route_readiness(session, campaign["id"], batch_id)
        with st.expander("Segment route readiness", expanded=batch["BATCH_STATUS"] != "ACTIVATED"):
            if readiness.empty:
                st.caption("No eligible (Main/Remail) segments on this campaign yet.")
            else:
                show = readiness.copy()
                show["Status"] = show["ROUTE_STATUS"].map(_route_badge)
                st.dataframe(show[["SEGMENT_NAME", "CDE_MATRIX_KEY", "Status", "MATCHED_SOURCE_SHEET_NAME"]],
                            hide_index=True, column_config={
                                "SEGMENT_NAME": "Segment", "CDE_MATRIX_KEY": "CDE Matrix Key",
                                "MATCHED_SOURCE_SHEET_NAME": "Routed sheet"})

        if batch["BATCH_STATUS"] == "ACTIVATED":
            st.success(f"Activated by {batch['ACTIVATED_BY']} at {batch['ACTIVATED_TS']}.", icon=":material/check_circle:")
            return

        all_routed = not readiness.empty and (readiness["ROUTE_STATUS"] == "ROUTED").all()
        reason = ui.reason_input(f"cbu_activate_reason_{batch_id}", disabled=campaign["locked"] or not all_routed)
        if st.button("Activate", type="primary", icon=":material/check_circle:",
                     disabled=campaign["locked"] or not all_routed, key=f"cbu_activate_{batch_id}"):
            if ui.require_reason(reason):
                ui.run_action(SCOPE, lambda: repository.activate_batch(session, campaign["id"], batch_id, reason.strip()))
        if not all_routed:
            st.caption("Every eligible segment needs a ROUTED status before this batch can be activated.")


def render(session, campaign):
    if campaign["type"] == "MULTIPLE_ACCOUNT":
        st.caption("Multiple Account campaigns are excluded from CDE -- no route or value is produced for them.")
        return

    st.divider()
    st.subheader("CDE Upload")
    _upload_section(session, campaign)

    batches = repository.batches_for_campaign(session, campaign["id"])
    if batches.empty:
        st.caption("No CDE workbook uploaded for this campaign yet.")
        return
    st.markdown(f"**Upload history ({len(batches)})**")
    for _, batch in batches.iterrows():
        _batch_detail(session, campaign, batch)
