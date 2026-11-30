"""Pre Signature Page: live ACM offer data in Matrix Creation Tool column order, plus 3 tracking
fields -- Volume, Quantity, Owner/Approver -- carried forward from the previous campaign until
saved here. Main and Remail for the same month are two separate, color-coded tables (not combined
into one); one Change Reason and Save covers both. Saving routes each offer back to its own
campaign, skipping one that's APPROVED. Quantity is one combined field: a value ending in "%" is a
percentage of that row's Volume, otherwise a flat amount -- whichever isn't typed is derived from
the other where possible."""

import datetime as dt

import streamlit as st
import pandas as pd

from padm import exports, repository, ui

SCOPE = "pre_signature_page"
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December"]
NEW_COLUMNS = ["TOTAL_AVAILABLE_VOLUME", "QUANTITY_PERCENTAGE", "QUANTITY_UNITS", "OWNER_APPROVER"]
VOL_LABEL = "Volume"
QTY_LABEL = "Quantity"
OWNER_LABEL = "Owner/Approver"
OVER_ALLOCATED_TOLERANCE = 1e-6


def _text(value):
    """None/NaN -> ""; everything else -> a plain stripped string."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    return str(value).strip()


def _display_text(value, parser, formatter):
    """Like _text(), but formats a clean number through `formatter`; a free-text value is left
    exactly as typed."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    parsed = parser(value)
    return formatter(parsed) if parsed is not None else str(value).strip()


def _saved_quantity_display(saved_pct, saved_units):
    """Combined Quantity display from whichever saved column is set; % takes precedence."""
    pct_text = _display_text(saved_pct, ui.parse_percent, ui.format_percent)
    if pct_text:
        return pct_text
    return _display_text(saved_units, ui.parse_volume, ui.format_volume)


def _color_sections(segments, descriptions):
    """One id per contiguous run of rows sharing the same Matrix color (ui.segment_color()) --
    the color-coded "section" whose Volume is entered once, on its first row, and shared by every
    row in it (matching the Matrix tool's merged-cell Volume column). Returns (section_id per row,
    is_first_row_of_section per row)."""
    ids, is_first, current_id, prev_color = [], [], -1, object()
    for s, d in zip(segments, descriptions):
        color = ui.segment_color(s, d)
        new_section = color != prev_color
        if new_section:
            current_id += 1
            prev_color = color
        ids.append(current_id)
        is_first.append(new_section)
    return ids, is_first


def _section_ranges(section_ids):
    """(first_index, last_index) per contiguous run in section_ids, 0-based inclusive -- the Excel
    export merges a column's cells across each of these ranges."""
    ranges, start = [], 0
    for i in range(1, len(section_ids) + 1):
        if i == len(section_ids) or section_ids[i] != section_ids[start]:
            ranges.append((start, i - 1))
            start = i
    return ranges


def _campaign_dict(row):
    """Same shape ui.campaign_context() returns, built from a campaigns_for_month() row instead
    of the session-state-active campaign."""
    return {
        "id": row["CAMPAIGN_ID"],
        "name": row["CAMPAIGN_DISPLAY_NAME"],
        "status": row["STATUS"],
        "type": row["CAMPAIGN_TYPE"],
        "reporting_month": row["REPORTING_MONTH"],
        "working_version": int(row["CURRENT_WORKING_VERSION_NUMBER"] or 1),
        "locked": row["STATUS"] == repository.READ_ONLY_STATUS,
        "activated": row["STATUS"] != "NEW",
        "source_change_pending": bool(row["SOURCE_CHANGE_PENDING_FLAG"]),
    }


def _month_picker(session):
    """Independent of whichever campaign is active elsewhere in the app (st.session_state) --
    defaults to that campaign's month if one is active, otherwise the current month."""
    default_month = dt.date.today().replace(day=1)
    active_id = st.session_state.get(ui.CAMPAIGN_KEY)
    if active_id:
        header = repository.campaign_header(session, active_id)
        if not header.empty:
            default_month = header.iloc[0]["REPORTING_MONTH"]
    c1, c2 = st.columns(2)
    month = c1.selectbox("Month", range(1, 13), index=default_month.month - 1,
                         format_func=lambda m: MONTHS[m - 1], key="psp_month")
    years = range(default_month.year - 3, default_month.year + 2)
    year = c2.selectbox("Year", years, index=list(years).index(default_month.year), key="psp_year")
    return dt.date(year, month, 1)


def render(session):
    st.header("Pre Signature Page")
    reporting_month = _month_picker(session)
    ui.show_flash(SCOPE)

    found = repository.campaigns_for_month(session, reporting_month)
    if found.empty:
        st.info(f"No campaign exists for {MONTHS[reporting_month.month - 1]} {reporting_month.year} yet "
                "-- create one on the Campaign tab.")
        return

    campaigns = [_campaign_dict(found.iloc[i]) for i in range(len(found))]
    campaign = campaigns[0]  # Main sorts first when both exist (campaigns_for_month's ORDER BY)
    campaign_ids = [c["id"] for c in campaigns]
    locked = all(c["locked"] for c in campaigns)

    if len(campaigns) == 2:
        st.caption(f"{campaigns[0]['name']} ({campaigns[0]['status']}) and {campaigns[1]['name']} "
                   f"({campaigns[1]['status']}) -- both shown together below.")
    else:
        st.caption(f"{campaign['name']} ({campaign['status']}) -- no Main/Remail sibling campaign "
                   "exists for this month yet.")
    for c in campaigns:
        if c["source_change_pending"]:
            st.warning(f"{c['name']}: ACM source data changed since this campaign was activated. "
                       "Use Reprocess on the Campaign tab to pull in the latest data.",
                       icon=":material/sync_problem:")
    st.caption("ACM offer data in the Matrix Creation Tool's column order, plus Volume / Quantity / "
               "Owner-Approver -- carried forward from the previous campaign for a matching offer "
               "(by reservation code) until saved here. K/MM shorthand accepted (160k, 2.7mm, 165,000). "
               "Quantity: type a value ending in % for a percentage of that row's Volume, or a plain "
               "number/K/MM for a flat amount.")

    rows = repository.signature_live_for_month(session, campaign_ids)
    if rows.empty:
        st.info("No ACM offers are snapshotted for this campaign yet.")
        return
    rows = rows.copy()
    # VW_PADM_SIGNATURE_PAGE_LIVE groups by segment as well as offer -- collapse to one row per
    # offer, since these tracking fields are offer-grain, before anything keys off CAMPAIGN_OFFER_ID.
    if "CAMPAIGN_OFFER_ID" in rows.columns:
        rows = rows.drop_duplicates(subset="CAMPAIGN_OFFER_ID", keep="first")
    rows["_SORT"] = [ui.segment_sort_rank(s, d) for s, d in
                      zip(rows.get("ACM_SEGMENT", ""), rows.get("SEGMENT_DESCRIPTION", ""))]
    sort_cols = [c for c in ["_SORT", "CREDIT_BUREAU_SCORE", "TEST_TYPE"] if c in rows.columns]
    rows = rows.sort_values(sort_cols).drop(columns="_SORT").reset_index(drop=True)

    current = repository.pre_signature_detail(session, campaign_ids)
    if not current.empty:
        last_saved_row = current.sort_values("CREATED_TS").iloc[-1]
        st.caption(f"Last saved {last_saved_row['CREATED_TS']} by {last_saved_row['CREATED_BY']}.")
        # A prior save may have already left more than one IS_CURRENT row for the same offer --
        # keep the most recent so a read never hands back a Series where a scalar is expected.
        current = current.sort_values("CREATED_TS").drop_duplicates(
            subset="CAMPAIGN_OFFER_ID", keep="last").drop(columns=["CREATED_TS", "CREATED_BY"])
    current_by_offer = current.set_index("CAMPAIGN_OFFER_ID") if not current.empty else current

    # Each active campaign has its own "previous campaign" (same type, prior month) -- look each up
    # separately and combine, keyed by OFFER_RESERVATION_CODE.
    prior_frames = [repository.previous_pre_signature_detail(session, cid) for cid in campaign_ids]
    prior_frames = [p for p in prior_frames if not p.empty]
    prior = pd.concat(prior_frames, ignore_index=True) if prior_frames else pd.DataFrame()
    prior_by_code = (prior.drop_duplicates(subset="OFFER_RESERVATION_CODE", keep="last")
                      .set_index("OFFER_RESERVATION_CODE")) if not prior.empty else prior

    def value_for(i, col):
        offer_id = rows.loc[i, "CAMPAIGN_OFFER_ID"]
        code = rows.loc[i, "OFFER_RESERVATION_CODE"] if "OFFER_RESERVATION_CODE" in rows.columns else None
        if not current_by_offer.empty and offer_id in current_by_offer.index:
            return current_by_offer.loc[offer_id, col]
        if pd.notna(code) and not prior_by_code.empty and code in prior_by_code.index:
            return prior_by_code.loc[code, col]
        return None

    saved = pd.DataFrame(index=rows.index)
    for col in NEW_COLUMNS:
        saved[col] = [value_for(i, col) for i in rows.index]

    # PROGRAM_CODE's source column may come back as PROGRAM instead, depending on how the view's
    # alias was written in Snowsight -- check both names rather than assuming one.
    PROGRAM_ALIASES = {"PROGRAM_CODE": ("PROGRAM_CODE", "PROGRAM")}

    def _matrix_source(source):
        for candidate in PROGRAM_ALIASES.get(source, (source,)):
            if candidate in rows.columns:
                return rows[candidate]
        return None

    frame = pd.DataFrame(index=rows.index)
    for source, label in ui.MATRIX_COLUMNS:
        frame[label] = _matrix_source(source)
    frame[VOL_LABEL] = saved["TOTAL_AVAILABLE_VOLUME"].map(ui.format_volume)
    frame[QTY_LABEL] = [_saved_quantity_display(saved.loc[i, "QUANTITY_PERCENTAGE"],
                                                 saved.loc[i, "QUANTITY_UNITS"]) for i in rows.index]
    frame[OWNER_LABEL] = saved["OWNER_APPROVER"].map(_text)

    st.subheader("Offers")
    reason = ui.reason_input(f"psp_reason_{campaign['id']}", disabled=locked)
    editable_cols = {VOL_LABEL, QTY_LABEL, OWNER_LABEL}
    column_config = {
        VOL_LABEL: st.column_config.TextColumn(
            VOL_LABEL, help="Entered once per color-coded section, on its first row -- every "
            "other row in that section shares it. K/MM shorthand accepted (160k, 2.7mm, 165,000)."),
        QTY_LABEL: st.column_config.TextColumn(
            QTY_LABEL, help="A value ending in % for a percentage of this row's Volume (e.g. 45%), "
            "or a plain number/K/MM for a flat amount (e.g. 160k)."),
        OWNER_LABEL: st.column_config.TextColumn(OWNER_LABEL),
    }

    payload = []
    for c in campaigns:
        type_label = "Main" if c["type"] == "MAIN" else "Remail"
        mask = (rows["CAMPAIGN_ID"] == c["id"]).to_numpy()
        type_rows = rows.loc[mask].reset_index(drop=True)
        type_frame = frame.loc[mask].reset_index(drop=True)

        st.markdown(ui.type_section_header(c["type"], f"{type_label} -- {c['name']} ({c['status']})"),
                    unsafe_allow_html=True)
        if type_rows.empty:
            st.caption("No offers.")
            continue

        # Volume is a color-section value, not a per-offer one -- blank it on every row but the
        # first in each section (Streamlit's data_editor can't lock individual cells, only whole
        # columns, so this is a display convention: whatever a non-first row shows is overridden
        # below by its section's first-row value before anything is saved).
        section_ids, first_in_section = _color_sections(
            type_rows.get("ACM_SEGMENT", pd.Series([""] * len(type_rows), index=type_rows.index)),
            type_rows.get("SEGMENT_DESCRIPTION", pd.Series([""] * len(type_rows), index=type_rows.index)),
        )
        type_frame = type_frame.copy()
        type_frame.loc[[i for i in type_rows.index if not first_in_section[i]], VOL_LABEL] = ""

        edited = st.data_editor(
            type_frame, hide_index=True, use_container_width=True,
            disabled=[col for col in type_frame.columns if col not in editable_cols],
            column_config=column_config, key=f"psp_editor_{c['id']}",
        )

        section_volume = {section_ids[i]: ui.num(edited.loc[i, VOL_LABEL])
                           for i in type_rows.index if first_in_section[i]}

        final_pct = pd.Series(index=type_rows.index, dtype=object)
        final_units = pd.Series(index=type_rows.index, dtype=object)
        over_allocated_errors = []
        for i in type_rows.index:
            volume = section_volume.get(section_ids[i])
            qty_text = _text(edited.loc[i, QTY_LABEL])
            if qty_text == "":
                continue
            is_percent = "%" in qty_text
            pct = ui.parse_percent(qty_text) if is_percent else None
            units = None if is_percent else ui.parse_volume(qty_text)
            if pct is None and units is None:
                continue  # free text -- doesn't consume any of the row's volume, left as typed
            if pct is not None:
                final_pct.loc[i] = ui.format_percent(pct)
                if volume is not None:
                    row_units = volume * pct / 100
                    final_units.loc[i] = ui.format_volume(row_units)
            else:
                final_units.loc[i] = ui.format_volume(units)
                if volume:
                    final_pct.loc[i] = ui.format_percent(units / volume * 100)
            row_units = ui.parse_volume(final_units.loc[i]) if pd.notna(final_units.loc[i]) else None
            if volume is not None and row_units is not None and row_units - volume > OVER_ALLOCATED_TOLERANCE:
                code = type_rows.loc[i, "OFFER_RESERVATION_CODE"] if "OFFER_RESERVATION_CODE" in type_rows.columns else i
                over_units = ui.format_volume(row_units - volume)
                over_allocated_errors.append(
                    f"**{code}**: Quantity exceeds this row's Volume by {over_units} units.")

        if over_allocated_errors:
            st.error("\n\n".join(over_allocated_errors))

        title = f"PADM Pre Signature Page -- {c['name']}"
        subtitle = f"{type_label}, as currently shown (includes any unsaved edits)."
        base = f"padm_pre_signature_page_{c['reporting_month']}_{c['type']}"
        row_colors = [ui.segment_color(s, d) for s, d in zip(
            type_rows.get("ACM_SEGMENT", pd.Series([""] * len(type_rows), index=type_rows.index)),
            type_rows.get("SEGMENT_DESCRIPTION", pd.Series([""] * len(type_rows), index=type_rows.index)))]
        try:
            st.download_button(
                "Export to Excel", exports.pre_signature_to_excel(
                    edited, row_colors, {VOL_LABEL: _section_ranges(section_ids)}, title, subtitle),
                f"{base}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                icon=":material/table_view:", key=f"psp_export_{c['id']}",
            )
        except ImportError:
            st.caption("Excel export needs the openpyxl package.")

        for i in type_rows.index:
            payload.append({
                "CAMPAIGN_ID": type_rows.loc[i, "CAMPAIGN_ID"],
                "CAMPAIGN_OFFER_ID": type_rows.loc[i, "CAMPAIGN_OFFER_ID"],
                "TOTAL_AVAILABLE_VOLUME": section_volume.get(section_ids[i]),
                "QUANTITY_PERCENTAGE": final_pct.loc[i] if pd.notna(final_pct.loc[i]) else None,
                "QUANTITY_UNITS": final_units.loc[i] if pd.notna(final_units.loc[i]) else
                    (_text(edited.loc[i, QTY_LABEL]) or None),
                "OWNER_APPROVER": edited.loc[i, OWNER_LABEL],
            })

    if st.button("Save tracking fields", type="primary", icon=":material/save:",
                  disabled=locked, key=f"psp_save_{campaign['id']}"):
        if ui.require_reason(reason):
            ui.run_action(SCOPE, lambda: repository.save_pre_signature_detail(
                session, payload, reason.strip()))

    # expanded=True: a collapsed expander re-closes on every rerun (Streamlit has no memory of
    # whether the user had it open), which looked exactly like "saving doesn't update the audit"
    # when really the data was fresh but the expander had just snapped shut.
    with st.expander("Change audit (saves, and ACM refreshes picked up by the daily check)", expanded=True):
        changes = pd.concat(
            [repository.change_history(session, cid) for cid in campaign_ids], ignore_index=True
        ) if campaign_ids else pd.DataFrame()
        if not changes.empty:
            changes = changes.sort_values("CHANGED_AT", ascending=False)
        st.dataframe(changes, hide_index=True) if not changes.empty else st.caption("No changes recorded yet.")
