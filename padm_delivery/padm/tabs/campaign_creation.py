import datetime as dt

import streamlit as st

from padm import repository, ui

SCOPE = "campaign_creation"
# Reuse the repository layer's own type/label source rather than a second copy here -- a separate
# dict in this file is exactly how Multiple Account got left out of the UI after it was added to
# campaign.py (CAMPAIGN_TYPES/CAMPAIGN_TYPE_LABELS) and the ACM-source views.
TYPE_LABELS = repository.CAMPAIGN_TYPE_LABELS
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December"]
# DEMO ONLY -- lets Reprocess be demonstrated live even when the real ACM source has no newer
# data to show. Flip to False before any non-demo use; it does nothing to ACM's own tables either
# way, only to PADM's own campaign/source-version state, but it is still not something a real
# reviewer should be able to trigger outside a demo.
ENABLE_DEMO_CONTROLS = True


def _acm_check_section(session):
    with st.expander("Check for ACM Source Updates", expanded=False):
        st.caption("Compares every activated campaign's latest ACM data against what was stored "
                   "at activation or last check, and flags any campaign where the source has "
                   "changed since. This is the same check that otherwise runs on its own daily "
                   "schedule -- running it here just lets you see the result immediately.")
        if st.button("Check for ACM Source Updates", icon=":material/cloud_sync:", key="cc_acm_check"):
            ui.run_action(SCOPE, lambda: repository.check_acm_updates(session))


def _picker():
    today = dt.date.today()
    c1, c2 = st.columns(2)
    month = c1.selectbox("Campaign Month", range(1, 13), index=today.month - 1,
                          format_func=lambda m: MONTHS[m - 1], key="cc_month")
    year = c2.selectbox("Campaign Year", range(today.year, today.year + 5), key="cc_year")
    return dt.date(year, month, 1)


def _discover_section(session):
    st.subheader("Search & Create a Campaign")
    st.caption("Pick a month, Search to see what ACM has for it, then Create below to add it as a "
               "campaign here. Mandatory ACM filters: program code not starting with W, reservation "
               "code ≤ 6 characters, channel = Mail, offer status = Active or Working (not Removed). "
               "Month/year come from CAMPAIGN_GROUP_MAIL_DATE. Main, Remail, and Multiple Account for "
               "the chosen month are searched and created together.")
    reporting_month = _picker()

    if st.button("Search", icon=":material/search:", key="cc_discover"):
        st.session_state["cc_discovered"] = reporting_month

    discovered = st.session_state.get("cc_discovered")
    if discovered != reporting_month:
        return

    existing, candidates, offers_by_type = {}, {}, {}
    for campaign_type in repository.CAMPAIGN_TYPES:
        existing_id, existing_status = repository.existing_campaign_for_month(session, reporting_month, campaign_type)
        if existing_id is not None:
            existing[campaign_type] = existing_status
            continue
        candidates[campaign_type] = repository.campaign_candidate(session, reporting_month, campaign_type)
        offers_by_type[campaign_type] = repository.candidate_offers(session, reporting_month, campaign_type)

    for campaign_type, status in existing.items():
        st.info(f"{TYPE_LABELS[campaign_type]} campaign for this month already exists with status "
                f"{status}. Select it below to continue.")

    to_create = [t for t in repository.CAMPAIGN_TYPES if t not in existing]
    if not to_create:
        return

    for campaign_type in to_create:
        candidate, offers = candidates[campaign_type], offers_by_type[campaign_type]
        st.markdown(f"**{TYPE_LABELS[campaign_type]}**")
        if candidate.empty or offers.empty:
            st.caption("No ACM data has landed for this month/type yet -- a placeholder campaign will "
                       "be created instead, to Activate later once ACM data exists.")
        else:
            row = candidate.iloc[0]
            c1, c2 = st.columns(2)
            c1.metric("Candidate", row["CAMPAIGN_DISPLAY_NAME"], border=True)
            c2.metric("ACM offers", f"{len(offers):,}", border=True)
            st.dataframe(offers, hide_index=True, height=250, key=f"cc_offers_{campaign_type}")

    custom_name = st.text_input(
        "Custom campaign name (optional)", key="cc_custom_name",
        placeholder=f"Leave blank for the auto-generated name, e.g. \"{MONTHS[reporting_month.month - 1]} "
                    f"{reporting_month.year} Main Campaign\"",
        help="If more than one campaign type is created together, \" - <Type>\" is appended to "
             "each name to tell them apart.")

    def _create():
        created = []
        for campaign_type in to_create:
            candidate, offers = candidates[campaign_type], offers_by_type[campaign_type]
            if candidate.empty or offers.empty:
                campaign_id = repository.create_manual_campaign(session, reporting_month, campaign_type)
            else:
                campaign_id = repository.discover_campaign(session, reporting_month, campaign_type)
            if campaign_id is not None:
                created.append((campaign_type, campaign_id))
        if custom_name.strip():
            multi = len(created) > 1
            for campaign_type, campaign_id in created:
                suffix = f" - {TYPE_LABELS[campaign_type]}" if multi else ""
                repository.rename_campaign(session, campaign_id, custom_name.strip() + suffix,
                                            "Custom name set at creation")
        return created

    st.subheader("Create campaign(s)")
    with st.container(horizontal=True, vertical_alignment="bottom"):
        reason = ui.reason_input("cc_create_reason")
        if st.button("Create Campaign(s)", type="primary", icon=":material/add_box:", key="cc_create"):
            if ui.require_reason(reason):
                ui.run_action(
                    SCOPE, _create,
                    lambda result: ("Created " + ", ".join(TYPE_LABELS[t] for t, _ in result) + ".")
                        if result else "Nothing to create -- all already exist for this month.",
                    on_success=lambda result: st.session_state.update({ui.CAMPAIGN_KEY: result[0][1]}) if result else None,
                )


def _bulk_activate(session, rows, reason):
    results = []
    for _, row in rows.iterrows():
        try:
            _, message = repository.activate_campaign(session, row["CAMPAIGN_ID"], reason)
        except Exception as exc:
            message = f"ERROR: {exc}"
        results.append(f"{row['CAMPAIGN_DISPLAY_NAME']}: {message}")
    return results


def _bulk_reprocess(session, rows, reason):
    results = []
    for _, row in rows.iterrows():
        try:
            _, message = repository.reprocess_campaign(session, row["CAMPAIGN_ID"], reason)
        except Exception as exc:
            message = f"ERROR: {exc}"
        results.append(f"{row['CAMPAIGN_DISPLAY_NAME']}: {message}")
    return results


def _campaign_list(session):
    st.subheader("Existing campaigns")
    campaigns = repository.campaigns(session)
    if campaigns.empty:
        st.caption("No campaigns yet.")
        return

    years = sorted({d.year for d in campaigns["REPORTING_MONTH"]}, reverse=True)
    statuses = sorted(campaigns["STATUS"].unique())
    source_labels = ["Up to date", "Reprocess required", "Not checked"]

    # Reset works by handing the filter widgets a brand-new, never-before-seen key (a generation
    # counter) rather than clearing their old key's stored value -- popping an existing widget's
    # session_state entry doesn't reliably force it back to its default on every Streamlit
    # version, but a genuinely new key always initializes fresh, no exceptions.
    gen = st.session_state.get("cc_filter_generation", 0)

    f1, f2, f3 = st.columns(3)
    year_filter = f1.selectbox("Filter by year", ["All"] + years, key=f"cc_list_year_{gen}")
    month_filter = f2.selectbox("Filter by month", ["All"] + MONTHS, key=f"cc_list_month_{gen}")
    type_filter = f3.selectbox("Filter by campaign type", ["All"] + list(TYPE_LABELS.values()),
                                key=f"cc_list_type_{gen}")
    f4, f5, f6 = st.columns(3)
    status_filter = f4.selectbox("Filter by status", ["All"] + list(statuses), key=f"cc_list_status_{gen}")
    source_filter = f5.selectbox("Filter by source-change status", ["All"] + source_labels, key=f"cc_list_source_{gen}")
    name_filter = f6.text_input("Search campaign name", key=f"cc_list_name_{gen}")
    if st.button("Reset filters", icon=":material/filter_alt_off:", key="cc_reset_filters"):
        st.session_state["cc_filter_generation"] = gen + 1
        st.rerun()
    # A straight year cutoff, not a "does real data exist" check -- ACM/mailfile turned out to
    # still have data for several old months, so checking for its presence didn't actually
    # decline the list down to recent work. Already-activated campaigns (anything past NEW) are
    # never hidden by this, since they already have real data snapshotted regardless of age.
    hide_old_new = st.checkbox(
        "Hide NEW campaigns from before 2024", value=True, key=f"cc_hide_old_new_{gen}",
        help="NEW (never-activated) campaigns from 2023 and earlier are old discovery "
             "placeholders, not real upcoming work -- hide them. Doesn't affect anything already "
             "activated (DRAFT/IN_PROGRESS/PENDING_APPROVAL/APPROVED), no matter how old.")

    # Filters only narrow what's shown here -- none of them touch REPORTING_MONTH, CAMPAIGN_TYPE,
    # STATUS, or SOURCE_CHANGE_PENDING_FLAG in the database.
    filtered = campaigns.copy()
    filtered["_SOURCE_LABEL"] = [ui.source_change_label(s, p) for s, p in
                                  zip(filtered["STATUS"], filtered["SOURCE_CHANGE_PENDING_FLAG"])]
    if year_filter != "All":
        filtered = filtered[filtered["REPORTING_MONTH"].apply(lambda d: d.year) == year_filter]
    if month_filter != "All":
        filtered = filtered[filtered["REPORTING_MONTH"].apply(lambda d: MONTHS[d.month - 1]) == month_filter]
    if type_filter != "All":
        # Not a bare .upper() -- "Multiple Account".upper() is "MULTIPLE ACCOUNT" (a space), while
        # the stored CAMPAIGN_TYPE value is "MULTIPLE_ACCOUNT" (an underscore).
        type_by_label = {v: k for k, v in TYPE_LABELS.items()}
        filtered = filtered[filtered["CAMPAIGN_TYPE"] == type_by_label[type_filter]]
    if status_filter != "All":
        filtered = filtered[filtered["STATUS"] == status_filter]
    if source_filter != "All":
        label_by_choice = {"Up to date": "ACM source up to date",
                            "Reprocess required": "New ACM data available. Reprocess required.",
                            "Not checked": "Source status not checked"}
        filtered = filtered[filtered["_SOURCE_LABEL"] == label_by_choice[source_filter]]
    if name_filter.strip():
        filtered = filtered[filtered["CAMPAIGN_DISPLAY_NAME"].str.contains(name_filter.strip(), case=False, na=False)]
    if hide_old_new:
        filtered = filtered[(filtered["STATUS"] != "NEW") |
                             (filtered["REPORTING_MONTH"].apply(lambda d: d.year) >= 2024)]
    if filtered.empty:
        st.caption("No campaigns match this filter.")
        return
    filtered = filtered.reset_index(drop=True)

    shown = filtered.drop(columns=["CAMPAIGN_ID", "SOURCE_MIN_MAIL_DATE", "SOURCE_MAX_MAIL_DATE",
                                    "SOURCE_CHANGE_PENDING_FLAG", "HAS_ACM_DATA", "HAS_MAILFILE_DATA"]) \
        .rename(columns={"CURRENT_WORKING_VERSION_NUMBER": "VERSION", "_SOURCE_LABEL": "Source Status",
                          "LAST_ACM_CHECK_RUN_TS": "Last ACM Check"})

    expanded = st.toggle("Expand table", key="cc_campaigns_expanded",
                          help="Standard view uses a fixed height with internal scrolling; "
                               "expanded raises that height for a very large filtered list.")
    # Either way the table scrolls internally once content exceeds its height -- expanding never
    # lets the table grow without bound, which is what let hundreds of legacy rows blow out the
    # page before. A plain height cap (not pagination) is enough here since even "expanded" stays
    # a fixed, safe maximum.
    table_height = min(74 + 36 * len(shown), 900 if expanded else 320)
    event = st.dataframe(ui.style_status_column(shown, source_col="Source Status"), hide_index=True,
                          on_select="rerun", selection_mode="single-row", key="cc_campaigns",
                          height=table_height)
    selected = event.selection.rows if event and event.selection else []
    # The dataframe widget can carry over a selected row INDEX from before a filter change --
    # once a filter narrows `filtered` to fewer rows than that index, it's stale and must be
    # ignored rather than indexed, or this throws IndexError on the very next rerun.
    if selected and selected[0] < len(filtered):
        campaign_id = filtered.iloc[selected[0]]["CAMPAIGN_ID"]
        if st.session_state.get(ui.CAMPAIGN_KEY) != campaign_id:
            st.session_state[ui.CAMPAIGN_KEY] = campaign_id
            st.rerun()

    # A separate multiselect, not the dataframe's own row selection, since multi-row selection
    # needs a newer st.dataframe than this Streamlit runtime has -- it silently falls back to
    # single-row, which looked like "multi-select isn't working." This widget has been supported
    # since early Streamlit and doesn't depend on that.
    new_campaigns = filtered[filtered["STATUS"] == "NEW"]
    if not new_campaigns.empty:
        st.caption("Select NEW campaigns below to activate several at once.")
        options = list(new_campaigns.index)
        chosen = st.multiselect(
            "Campaigns to activate together", options, key="cc_bulk_select",
            format_func=lambda i: new_campaigns.loc[i, "CAMPAIGN_DISPLAY_NAME"],
        )
        if chosen:
            activatable = new_campaigns.loc[chosen]
            with st.container(horizontal=True, vertical_alignment="bottom"):
                reason = ui.reason_input("cc_bulk_activate_reason")
                if st.button(f"Activate {len(activatable)} selected", type="primary",
                              icon=":material/bolt:", key="cc_bulk_activate"):
                    if ui.require_reason(reason):
                        ui.run_action(SCOPE, lambda: _bulk_activate(session, activatable, reason.strip()),
                                      lambda results: "\n".join(results))

    reprocessable = filtered[filtered["SOURCE_CHANGE_PENDING_FLAG"] == True]  # noqa: E712
    if not reprocessable.empty:
        st.caption("Select campaigns below to Reprocess several at once (ACM source changed since "
                   "each was activated).")
        reprocess_options = list(reprocessable.index)
        reprocess_chosen = st.multiselect(
            "Campaigns to reprocess together", reprocess_options, key="cc_bulk_reprocess_select",
            format_func=lambda i: reprocessable.loc[i, "CAMPAIGN_DISPLAY_NAME"],
        )
        if reprocess_chosen:
            reprocessable_rows = reprocessable.loc[reprocess_chosen]
            with st.container(horizontal=True, vertical_alignment="bottom"):
                reprocess_reason = ui.reason_input("cc_bulk_reprocess_reason")
                if st.button(f"Reprocess {len(reprocessable_rows)} selected", type="primary",
                              icon=":material/sync:", key="cc_bulk_reprocess"):
                    if ui.require_reason(reprocess_reason):
                        ui.run_action(SCOPE, lambda: _bulk_reprocess(
                            session, reprocessable_rows, reprocess_reason.strip()),
                            lambda results: "\n".join(results))

    if st.session_state.get(ui.CAMPAIGN_KEY):
        st.caption("Click a single row to switch the active campaign for all tabs, or select "
                   "several NEW campaigns to activate them together.")


def _status_section(session, campaign):
    st.subheader("Status workflow")
    with st.expander("Status guide", expanded=False):
        for name, explanation in ui.STATUS_GUIDE:
            st.markdown(f"{ui.status_badge(name)} {explanation}", unsafe_allow_html=True)
    status = campaign["status"]
    if campaign["source_change_pending"]:
        with st.container(border=True):
            st.markdown("**Reprocess with the latest ACM data**")
            st.caption("ACM data changed since this campaign was activated. Reprocessing pulls in the "
                       "current ACM offers as a new version, carries forward segment allocations and "
                       "Pre Signature Page quantities (matched by reservation code), and resets status "
                       "to DRAFT so the normal review runs again. The previous version is kept for audit.")
            preview = repository.acm_change_preview(session, campaign["id"])
            with st.expander(f"What will change ({len(preview)} offer/field changes)" if not preview.empty
                              else "What will change (no differences found)", expanded=not preview.empty):
                if not preview.empty:
                    st.dataframe(preview.rename(columns={
                        "OFFER_RESERVATION_CODE": "Reservation Code", "CHANGE_CATEGORY": "Change",
                        "COLUMN_NAME": "Field", "BEFORE_VALUE": "Before", "AFTER_VALUE": "After",
                    }), hide_index=True)
                else:
                    st.caption("The live ACM source matches this campaign's current snapshot for the "
                               "fields tracked here; Reprocess may still pick up an updated row count "
                               "or mail-date range not shown in this field-level diff.")
            with st.container(horizontal=True, vertical_alignment="bottom"):
                reason = ui.reason_input("cc_reprocess_reason")
                if st.button("Reprocess", type="primary", icon=":material/sync:", key="cc_reprocess"):
                    if ui.require_reason(reason):
                        ui.run_action(SCOPE, lambda: repository.reprocess_campaign(
                            session, campaign["id"], reason.strip()),
                            lambda result: result[1])
    elif ENABLE_DEMO_CONTROLS and status != "NEW":
        with st.expander("Demo tools", expanded=False):
            st.caption("DEMO ONLY -- marks this campaign as source-change-pending without "
                       "touching any real ACM data, so Reprocess can be demonstrated even when "
                       "the real ACM source has no newer data today. Disabled outside demos.")
            with st.container(horizontal=True, vertical_alignment="bottom"):
                reason = ui.reason_input("cc_demo_source_change_reason")
                if st.button("Mark as source change pending (demo only)", icon=":material/science:",
                              key="cc_demo_source_change"):
                    if ui.require_reason(reason):
                        ui.run_action(SCOPE, lambda: repository.mark_source_change_pending_demo(
                            session, campaign["id"], reason.strip()))
    if status == "NEW":
        with st.container(horizontal=True, vertical_alignment="bottom"):
            reason = ui.reason_input("cc_activate_reason")
            if st.button("Activate (snapshot ACM)", type="primary", key="cc_activate"):
                if ui.require_reason(reason):
                    ui.run_action(SCOPE, lambda: repository.activate_campaign(
                        session, campaign["id"], reason.strip()),
                        lambda result: result[1])
    elif status in ("DRAFT", "IN_PROGRESS"):
        label = "Start working version" if status == "DRAFT" else f"Save as new working version (v{campaign['working_version'] + 1})"
        with st.container(horizontal=True, vertical_alignment="bottom"):
            reason = ui.reason_input("cc_version_reason")
            comment = st.text_input("Comment (optional)", key="cc_version_comment")
            if st.button(label, type="primary", icon=":material/save:", key="cc_version"):
                if ui.require_reason(reason):
                    ui.run_action(SCOPE, lambda: repository.transition_status(
                        session, campaign["id"], "IN_PROGRESS", reason.strip(), comment.strip() or None))

    with st.expander("Workflow history (who worked on the campaign, and when)"):
        history = repository.workflow_history(session, campaign["id"])
        if not history.empty:
            # Rows from before EVENT_BY/EVENT_TS were populated on every write genuinely have no
            # recorded value -- show that plainly instead of leaving a blank cell or guessing.
            history = history.fillna({"EVENT_BY": "Not captured", "EVENT_TS": "Not captured"})
            history = history.rename(columns={
                "EVENT_TS": "When", "EVENT_BY": "Who", "FROM_STATUS": "From", "TO_STATUS": "To",
                "EVENT_REASON": "Reason", "EVENT_COMMENT": "Comment",
            })
            st.dataframe(history, hide_index=True)
        else:
            st.caption("No workflow events yet.")
    with st.expander("Change audit (all data changes)"):
        changes = repository.change_history(session, campaign["id"])
        st.dataframe(changes, hide_index=True) if not changes.empty else st.caption("No changes recorded yet.")
    with st.expander("ACM refresh history (Reprocess runs: what came in from ACM, before/after)"):
        refreshes = repository.acm_refresh_history(session, campaign["id"])
        if refreshes.empty:
            st.caption("No Reprocess runs yet for this campaign.")
        else:
            st.dataframe(refreshes.rename(columns={
                "BASE_SOURCE_VERSION_NUMBER": "From version", "TARGET_SOURCE_VERSION_NUMBER": "To version",
                "REFRESH_STATUS": "Status", "ADDED_OFFER_COUNT": "Offers added",
                "REMOVED_OFFER_COUNT": "Offers removed", "CHANGED_OFFER_COUNT": "Offers changed",
                "CHANGED_COLUMN_COUNT": "Field changes", "REPROCESSED_BY": "Reprocessed by",
                "REPROCESSED_TS": "Reprocessed at",
            }), hide_index=True)
            refresh_options = {
                f"v{row['BASE_SOURCE_VERSION_NUMBER']} -> v{row['TARGET_SOURCE_VERSION_NUMBER']} "
                f"({row['REPROCESSED_TS']})": row["ACM_REFRESH_ID"]
                for _, row in refreshes.iterrows()
            }
            chosen = st.selectbox("View before/after detail for a run", list(refresh_options.keys()),
                                   key="cc_acm_refresh_pick")
            if chosen:
                detail = repository.acm_refresh_changes(session, campaign["id"], refresh_options[chosen])
                if detail.empty:
                    st.caption("No field-level detail recorded for this run.")
                else:
                    st.dataframe(detail.rename(columns={
                        "OFFER_RESERVATION_CODE": "Reservation Code", "CHANGE_CATEGORY": "Change",
                        "COLUMN_NAME": "Field", "BEFORE_VALUE": "Before", "AFTER_VALUE": "After",
                    }), hide_index=True)


def render(session):
    st.header("Campaign")
    ui.show_flash(SCOPE)
    _acm_check_section(session)
    _discover_section(session)
    st.divider()
    _campaign_list(session)
    campaign = ui.campaign_context(session)
    if campaign is not None:
        st.divider()
        ui.header_bar(campaign)
        _status_section(session, campaign)
