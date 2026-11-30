import datetime as dt
import json

import streamlit as st
import pandas as pd

from padm import exports, repository, ui

SCOPE = "pre_signature_page"
FIELD_LABELS = {
    "TOTAL_AVAILABLE_VOLUME": "Volume", "QUANTITY_PERCENTAGE": "Quantity %",
    "QUANTITY_UNITS": "Quantity", "OWNER_APPROVER": "Owner/Approver", "STATUS": "Status",
    "SOURCE_VERSION_NUMBER": "Source Version", "REPORTING_MONTH": "Reporting Month",
    "CAMPAIGN_TYPE": "Campaign Type", "CAMPAIGN_DISPLAY_NAME": "Campaign Name",
    "SOURCE_MIN_MAIL_DATE": "Mail Date (Min)", "SOURCE_MAX_MAIL_DATE": "Mail Date (Max)",
}
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December"]
NEW_COLUMNS = ["TOTAL_AVAILABLE_VOLUME", "QUANTITY_PERCENTAGE", "QUANTITY_UNITS", "OWNER_APPROVER"]
VOL_LABEL = "Volume"
QTY_LABEL = "Quantity"
OWNER_LABEL = "Owner/Approver"
OVER_ALLOCATED_TOLERANCE = 1e-6


def _text(value):
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    return str(value).strip()


def _display_text(value, parser, formatter):
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    parsed = parser(value)
    return formatter(parsed) if parsed is not None else str(value).strip()


def _saved_quantity_display(saved_pct, saved_units):
    pct_text = _display_text(saved_pct, ui.parse_percent, ui.format_percent)
    if pct_text:
        return pct_text
    return _display_text(saved_units, ui.parse_volume, ui.format_volume)


def _color_sections(segments, descriptions):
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


def _styled_preview(frame, row_colors, uncolored_cols=()):
    """Read-only colored snapshot of `frame`, one row per entry in `row_colors` (hex or None),
    leaving the columns in `uncolored_cols` white regardless of row color (used for the editable
    Volume/Quantity/Owner-Approver columns, so the preview visually marks them as "type above, not
    here"). Uses a pandas Styler rendered by st.dataframe's own built-in support for CSS cell
    styles -- unlike a JS-evaluating grid component, this isn't blocked by Snowflake's CSP, since
    no script is evaluated at all, just inline style attributes Streamlit's frontend already knows
    how to apply. There's no equivalent for an *editable* table, so the actual edits happen in the
    separate st.data_editor widgets above this preview, not in the preview itself."""
    styles = pd.DataFrame("", index=frame.index, columns=frame.columns)
    colored_cols = [col for col in frame.columns if col not in uncolored_cols]
    for i, color in zip(frame.index, row_colors):
        if color:
            styles.loc[i, colored_cols] = f"background-color: {color}"
    return frame.style.apply(lambda _: styles, axis=None)


def _section_ranges(section_ids):
    ranges, start = [], 0
    for i in range(1, len(section_ids) + 1):
        if i == len(section_ids) or section_ids[i] != section_ids[start]:
            ranges.append((start, i - 1))
            start = i
    return ranges


def _readable_changes(changes):
    """Change Audit's raw BEFORE_VALUE/AFTER_VALUE JSON, turned into a plain "what changed" line
    per row -- the technical JSON itself stays in DM_PADM_CHANGE_EVENT, this is only the display."""
    def _parse(value):
        if value is None or (isinstance(value, float) and pd.isna(value)):
            return {}
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return {}

    def _diff_text(row):
        before, after = _parse(row["BEFORE_VALUE"]), _parse(row["AFTER_VALUE"])
        keys = list(after.keys()) if after else list(before.keys())
        diffs = []
        for key in keys:
            old, new = before.get(key), after.get(key)
            if old == new:
                continue
            label = FIELD_LABELS.get(key, key)
            diffs.append(f"{label}: {old if old is not None else '--'} -> {new if new is not None else '--'}")
        return "; ".join(diffs) if diffs else "(no field-level change)"

    out = changes.copy()
    out["What Changed"] = out.apply(_diff_text, axis=1)
    return out.drop(columns=["BEFORE_VALUE", "AFTER_VALUE"]).rename(columns={
        "CHANGED_AT": "Changed At", "CHANGED_BY": "Changed By", "ENTITY_TYPE": "Entity",
        "CHANGE_TYPE": "Change Type", "CHANGE_REASON": "Reason",
    })


def _campaign_dict(row):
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
    campaign = campaigns[0]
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
        current = current.sort_values("CREATED_TS").drop_duplicates(
            subset="CAMPAIGN_OFFER_ID", keep="last").drop(columns=["CREATED_TS", "CREATED_BY"])
    current_by_offer = current.set_index("CAMPAIGN_OFFER_ID") if not current.empty else current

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
    volume_column_config = {
        VOL_LABEL: st.column_config.TextColumn(
            VOL_LABEL, help="One value per color-coded section -- there's only one row per "
            "section here, so there's no ambiguity about which cell it belongs to. K/MM "
            "shorthand accepted (160k, 2.7mm, 165,000)."),
    }
    qty_owner_column_config = {
        QTY_LABEL: st.column_config.TextColumn(
            QTY_LABEL, help="A value ending in % for a percentage of this row's Volume (e.g. 45%), "
            "or a plain number/K/MM for a flat amount (e.g. 160k)."),
        OWNER_LABEL: st.column_config.TextColumn(OWNER_LABEL),
    }
    RED = "#FF8A80"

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

        segments = type_rows.get("ACM_SEGMENT", pd.Series([""] * len(type_rows), index=type_rows.index))
        descriptions = type_rows.get("SEGMENT_DESCRIPTION", pd.Series([""] * len(type_rows), index=type_rows.index))
        section_ids, first_in_section = _color_sections(segments, descriptions)
        row_colors = [ui.segment_color(s, d) for s, d in zip(segments, descriptions)]
        section_rows = [i for i in type_rows.index if first_in_section[i]]

        # Volume: one editable row per color-coded section, not a per-offer column -- this is the
        # only reliable way to make "only the first row of a section" editable without per-cell
        # JS-based conditional editability, which Snowflake's CSP disallows (see commit history).
        volume_frame = pd.DataFrame({
            "Segment": [segments[i] for i in section_rows],
            VOL_LABEL: [type_frame.loc[i, VOL_LABEL] for i in section_rows],
        })
        st.caption("Volume -- one value per color-coded section:")
        volume_edited = st.data_editor(
            volume_frame, hide_index=True, use_container_width=False, disabled=["Segment"],
            column_config=volume_column_config, height=ui.grid_height(volume_frame),
            key=f"psp_volume_{c['id']}",
        )
        section_volume = {section_ids[section_rows[j]]: ui.num(ui.parse_volume(volume_edited.loc[j, VOL_LABEL]))
                           for j in range(len(section_rows))}

        context_cols = [col for col in ("Reservation Code", "Segment") if col in type_frame.columns]
        qty_owner_frame = type_frame[context_cols + [QTY_LABEL, OWNER_LABEL]].copy()
        edited = st.data_editor(
            qty_owner_frame, hide_index=True, use_container_width=True, disabled=context_cols,
            column_config=qty_owner_column_config, key=f"psp_editor_{c['id']}",
        )

        final_pct = pd.Series(index=type_rows.index, dtype=object)
        final_units = pd.Series(index=type_rows.index, dtype=object)
        over_allocated = pd.Series(False, index=type_rows.index)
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
                continue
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
                over_allocated.loc[i] = True
                code = type_rows.loc[i, "OFFER_RESERVATION_CODE"] if "OFFER_RESERVATION_CODE" in type_rows.columns else i
                over_units = ui.format_volume(row_units - volume)
                over_allocated_errors.append(
                    f"**{code}**: Quantity exceeds this row's Volume by {over_units} units.")

        if over_allocated_errors:
            st.error("\n\n".join(over_allocated_errors))

        # Full colored reference, matching the Matrix Creation Tool: matrix columns colored by
        # segment, Volume/Quantity/Owner-Approver left white (that's what's entered above, not
        # here), and any row failing the over-allocation check turns red regardless of its segment
        # color, so it stands out immediately instead of only showing up in the text error above.
        preview = type_frame.copy()
        preview[VOL_LABEL] = [ui.format_volume(section_volume.get(section_ids[i])) for i in type_rows.index]
        preview[QTY_LABEL] = edited[QTY_LABEL].values
        preview[OWNER_LABEL] = edited[OWNER_LABEL].values
        preview_colors = [RED if over_allocated.loc[i] else row_colors[i] for i in type_rows.index]
        st.caption("Color-coded preview (Matrix Creation Tool colors; red = needs to be checked):")
        st.dataframe(_styled_preview(preview, preview_colors, uncolored_cols=(VOL_LABEL, QTY_LABEL, OWNER_LABEL)),
                     hide_index=True, use_container_width=True, height=ui.grid_height(preview),
                     key=f"psp_preview_{c['id']}")

        title = f"PADM Pre Signature Page -- {c['name']}"
        subtitle = f"{type_label}, as currently shown (includes any unsaved edits)."
        base = f"padm_pre_signature_page_{c['reporting_month']}_{c['type']}"
        try:
            st.download_button(
                "Export to Excel", exports.pre_signature_to_excel(
                    preview, row_colors, {VOL_LABEL: _section_ranges(section_ids)}, title, subtitle),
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

    with st.expander("Change audit (saves, and ACM refreshes picked up by the daily check)", expanded=True):
        changes = pd.concat(
            [repository.change_history(session, cid) for cid in campaign_ids], ignore_index=True
        ) if campaign_ids else pd.DataFrame()
        if not changes.empty:
            changes = _readable_changes(changes.sort_values("CHANGED_AT", ascending=False))
        st.dataframe(changes, hide_index=True) if not changes.empty else st.caption("No changes recorded yet.")
