import datetime as dt
import json

import streamlit as st
import pandas as pd
from st_aggrid import AgGrid, DataReturnMode, GridOptionsBuilder, GridUpdateMode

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


def _colored_editable_table(frame, row_colors, editable_cols, tooltips, height, key, white_cols=(),
                             red_cells=(), muted_cells=()):
    """A single table that's both colored (by segment, matching the Matrix Creation Tool) and
    editable (editable_cols). Built on AgGrid, but deliberately never using AgGrid's JsCode
    feature: Snowflake's CSP for this app disallows evaluating a string as JavaScript, which is
    exactly what JsCode needs, and that's a hard restriction on the account, not a bug (confirmed
    live -- a JsCode-based version of this table threw "Component Error" on both Main and Remail).
    Row coloring instead comes from `custom_css`: a handful of static CSS rules targeting each row
    by its row-index, injected as a plain <style> tag -- that's DOM manipulation, not a string
    evaluated as script, so it isn't affected by the restriction. Every editable column is a
    static `editable=True`, never a JsCode function, so there's no way to lock only *some* cells
    of a column (e.g. only the first row of a color-coded section for Volume) -- the caller
    handles that by leaving the other cells blank and ignoring whatever ends up in them.
    `white_cols` stays white regardless of row color, matching the Matrix Creation Tool's own
    look (only its segment-identity columns are colored, not Quantity/Owner-Approver) -- done the
    same CSS-only way, by overriding those columns' cells specifically. Colored rows are also
    bolded, so the color-coded sections stand out even on a muted/pastel color. `height` is a hard
    cap, not a function of row count -- AgGrid shows its own internal scrollbars (vertical for
    rows, horizontal for columns, independent of each other) whenever content exceeds the space
    it's given, so a fixed box here is what keeps the table itself from growing to the page's full
    height or width. Every column is coerced to plain text first: a raw date/timestamp value
    (e.g. Mail Date, straight from the SQL query) serializes to the frontend as a JS object with
    no text representation AG Grid's default renderer knows how to show, displaying the unhelpful
    literal "[object Object]" instead of the date -- confirmed live. Converting it to a string in
    Python before it ever reaches AgGrid sidesteps that entirely."""
    def _cell_text(v):
        if v is None or (isinstance(v, float) and pd.isna(v)):
            return ""
        if hasattr(v, "strftime"):
            return v.strftime("%-m/%-d/%Y")
        return str(v)

    frame = frame.apply(lambda col: col.map(_cell_text))

    # Kept deliberately plain -- a thin bottom rule per row, no heavy grid lines -- to match the
    # Matrix Creation Tool's own simple look instead of boxing every cell.
    custom_css = {
        ".ag-cell": {"border": "none", "border-bottom": "1px solid #e0e0e0"},
        ".ag-header-cell": {"border": "none", "border-bottom": "1px solid #888888"},
        # AgGrid's horizontal scrollbar only shows up while the mouse is over the grid and hides
        # again right after, which makes a wide table feel like it has no way to scroll sideways.
        # Forcing the scroll viewport's overflow to "scroll" (not AgGrid's default "auto") keeps
        # the bar always visible at the bottom instead of auto-hiding -- plain CSS, no JsCode.
        ".ag-body-horizontal-scroll-viewport": {"overflow-x": "scroll !important"},
        ".ag-body-horizontal-scroll": {"opacity": "1 !important"},
    }
    for i, color in enumerate(row_colors):
        if color:
            custom_css[f'.ag-row[row-index="{i}"]'] = {"background-color": f"{color} !important",
                                                         "font-weight": "bold"}
    for col in white_cols:
        custom_css[f'.ag-cell[col-id="{col}"]'] = {"background-color": "#ffffff !important",
                                                     "font-weight": "normal"}
    # Saved-value red text: a compound row+column attribute selector, still plain static CSS (no
    # JsCode) -- more specific than the white_cols/row-color rules above so it wins on color alone
    # while leaving background/font-weight to whichever of those still applies.
    for row_i, col in red_cells:
        custom_css[f'.ag-row[row-index="{row_i}"] .ag-cell[col-id="{col}"]'] = {"color": "#c00000 !important"}
    # Visually marks a cell that's technically still editable (AgGrid can't lock individual cells
    # without JsCode) but whose value is never read on save -- e.g. every Volume row but the first
    # of its color-coded section. Greyed out + not-allowed cursor, so it reads as "not this one"
    # instead of an inviting empty box, without changing what actually gets saved.
    for row_i, col in muted_cells:
        custom_css[f'.ag-row[row-index="{row_i}"] .ag-cell[col-id="{col}"]'] = {
            "background-color": "#f0f0f0 !important", "color": "#999999 !important",
            "font-style": "italic", "cursor": "not-allowed !important"}

    gb = GridOptionsBuilder.from_dataframe(frame.copy())
    gb.configure_default_column(resizable=True, editable=False, sortable=False, filter=False)
    # Plain boolean grid option, not a JsCode callback -- stops columns being dragged into a
    # different order so the layout stays put instead of shifting as someone works through it.
    gb.configure_grid_options(suppressMovableColumns=True)
    for col in editable_cols:
        # Force plain text, not AgGrid's auto-detected column type -- Volume/Quantity look
        # numeric, but they accept free-form shorthand ("1M", "160k", "45%") that a numeric
        # column's editor isn't built to take as typed.
        gb.configure_column(col, editable=True, type=["textColumn"], cellEditor="agTextCellEditor",
                             headerTooltip=tooltips.get(col))
    grid_options = gb.build()

    response = AgGrid(
        frame.copy(), gridOptions=grid_options, update_mode=GridUpdateMode.VALUE_CHANGED,
        data_return_mode=DataReturnMode.AS_INPUT, fit_columns_on_grid_load=False,
        height=height, custom_css=custom_css, key=key,
    )
    # AS_INPUT guarantees row order is preserved, but st_aggrid's own index (derived from its
    # internal row-id bookkeeping) isn't reliably a clean 0..n-1 RangeIndex -- force it, since
    # every caller does positional .loc[i, ...] lookups keyed off the original frame's index.
    data = response["data"]
    data.index = pd.RangeIndex(len(data))
    # Every column here is meant to be plain text -- AgGrid's JSON round-trip has been observed
    # to return a bare {} for an edge-case cell instead of a string, which would otherwise get
    # saved verbatim (e.g. into Owner/Approver) or crash the Excel export downstream.
    for col in data.columns:
        data[col] = data[col].map(lambda v: "" if isinstance(v, (dict, list, set, tuple)) else v)
    return data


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
    campaigns_by_id = {c["id"]: c for c in campaigns}
    locked = all(c["locked"] for c in campaigns)

    if len(campaigns) > 1:
        names = ", ".join(f"{c['name']} ({c['status']})" for c in campaigns)
        st.caption(f"{names} -- one combined table below.")
    else:
        st.caption(f"{campaign['name']} ({campaign['status']}) -- no sibling campaign "
                   "exists for this month yet.")
    for c in campaigns:
        if c["source_change_pending"]:
            st.warning(f"**New ACM data is available for {c['name']}.** Reprocess pulls it in now -- "
                       "carries forward the saved Volume/Quantity/Owner-Approver entries below "
                       "(matched by reservation code) and resets this campaign's status to DRAFT.",
                       icon=":material/sync_problem:")
            with st.container(horizontal=True, vertical_alignment="bottom"):
                reprocess_reason = ui.reason_input(f"psp_reprocess_reason_{c['id']}")
                if st.button("Reprocess now", type="primary", icon=":material/sync:",
                             key=f"psp_reprocess_{c['id']}"):
                    if ui.require_reason(reprocess_reason):
                        ui.run_action(
                            SCOPE,
                            lambda cid=c["id"], r=reprocess_reason.strip():
                                repository.reprocess_campaign(session, cid, r),
                            lambda result: result[1],
                        )
                if st.button("Refresh only", key=f"psp_refresh_{c['id']}",
                             help="Just re-reads from the database without pulling in new ACM "
                                  "data -- use this if something else already changed it."):
                    ui.clear_read_cache()
                    st.rerun()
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
    blank_col = pd.Series([""] * len(rows), index=rows.index)
    acm_segment = rows["ACM_SEGMENT"] if "ACM_SEGMENT" in rows.columns else blank_col
    segment_description = rows["SEGMENT_DESCRIPTION"] if "SEGMENT_DESCRIPTION" in rows.columns else blank_col
    rows["_SORT"] = [ui.segment_sort_rank(s, d) for s, d in zip(acm_segment, segment_description)]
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

    def _is_saved_here(i, col):
        """True only when this offer's value was actually saved for THIS campaign (in
        DM_PADM_PRE_SIGNATURE_DETAIL) -- not merely carried forward from a prior month's
        campaign, which is a suggested default, not yet confirmed here."""
        if current_by_offer.empty:
            return False
        offer_id = rows.loc[i, "CAMPAIGN_OFFER_ID"]
        if offer_id not in current_by_offer.index:
            return False
        value = current_by_offer.loc[offer_id, col]
        return pd.notna(value) and str(value).strip() != ""

    rows["_SAVED_VOL"] = [_is_saved_here(i, "TOTAL_AVAILABLE_VOLUME") for i in rows.index]
    rows["_SAVED_QTY"] = [_is_saved_here(i, "QUANTITY_PERCENTAGE") or _is_saved_here(i, "QUANTITY_UNITS")
                           for i in rows.index]
    rows["_SAVED_OWNER"] = [_is_saved_here(i, "OWNER_APPROVER") for i in rows.index]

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
    # One combined table across every campaign type for this month -- a Campaign Type column
    # keeps each row identifiable now that Main/Remail/Multiple Account are no longer split into
    # separate per-type tables.
    frame["Campaign Type"] = [ui.TYPE_LABELS.get(campaigns_by_id[cid]["type"], campaigns_by_id[cid]["type"])
                               for cid in rows["CAMPAIGN_ID"]]
    # TOTAL_AVAILABLE_VOLUME is stored as text (see payload below), same as the Quantity columns --
    # parse before formatting so this still works whether the saved value is the new comma-free
    # numeric string, an older row saved back when the column was NUMBER, or carried-forward text.
    frame[VOL_LABEL] = saved["TOTAL_AVAILABLE_VOLUME"].map(lambda v: _display_text(v, ui.parse_volume, ui.format_volume))
    frame[QTY_LABEL] = [_saved_quantity_display(saved.loc[i, "QUANTITY_PERCENTAGE"],
                                                 saved.loc[i, "QUANTITY_UNITS"]) for i in rows.index]
    frame[OWNER_LABEL] = saved["OWNER_APPROVER"].map(_text)

    # One Volume per color-coded section, entered once in that section's first row -- every other
    # row in the section shares it rather than needing its own entry. Blank the display for every
    # row but the first so what's shown matches what's actually read back below.
    segments = rows.get("ACM_SEGMENT", pd.Series([""] * len(rows), index=rows.index))
    descriptions = rows.get("SEGMENT_DESCRIPTION", pd.Series([""] * len(rows), index=rows.index))
    section_ids, is_first = _color_sections(list(segments), list(descriptions))
    section_ranges = _section_ranges(section_ids)
    for start, end in section_ranges:
        if start == end:
            continue
        frame.loc[start + 1:end, VOL_LABEL] = ""

    st.subheader("Offers")
    reason = ui.reason_input(f"psp_reason_{reporting_month}", disabled=locked)
    tooltips = {
        VOL_LABEL: "Entered once per color-coded section, in that section's first row -- every "
        "other row in the section shares it. K/MM shorthand accepted (160k, 2.7mm, 165,000).",
        QTY_LABEL: "A value ending in % for a percentage of this row's Volume (e.g. 45%), or a "
        "plain number/K/MM for a flat amount (e.g. 160k).",
    }

    row_colors = [ui.segment_color(s, d) for s, d in zip(segments, descriptions)]

    # Cells whose value was actually saved for this campaign (not just carried forward from a
    # prior month) render in red, so a reviewer can see at a glance what's confirmed here vs.
    # still a suggested default.
    red_cells = set()
    for i in rows.index:
        if rows.loc[i, "_SAVED_VOL"]:
            red_cells.add((i, VOL_LABEL))
        if rows.loc[i, "_SAVED_QTY"]:
            red_cells.add((i, QTY_LABEL))
        if rows.loc[i, "_SAVED_OWNER"]:
            red_cells.add((i, OWNER_LABEL))

    # Volume is entered once per color-coded section, in that section's first row -- every other
    # row's Volume cell is muted (greyed out, not read on save) rather than individually editable.
    muted_cells = {(i, VOL_LABEL) for i in rows.index if not is_first[i]}

    expanded = st.toggle("Expand table", key=f"psp_expanded_{reporting_month}",
                          help="Standard view uses a fixed height with internal scrolling; "
                               "expanded raises that height for a long offer list.")
    edited = _colored_editable_table(
        frame, row_colors, editable_cols=(VOL_LABEL, QTY_LABEL, OWNER_LABEL),
        tooltips=tooltips, height=min(74 + 32 * len(frame), 900 if expanded else 420),
        key=f"psp_editor_{reporting_month}", white_cols=(VOL_LABEL, QTY_LABEL, OWNER_LABEL),
        red_cells=red_cells, muted_cells=muted_cells,
    )

    # ui.num() only parses a plain number -- it can't read the "1M"/"160k"-style shorthand this
    # field's own tooltip says is accepted, so anything typed that way silently became None here
    # and saved as blank. ui.parse_volume() is the shorthand-aware parser already used for
    # Quantity below; Volume needs the same one. One Volume per color-coded section now, read
    # from that section's first row only and broadcast to every row in the section -- the other
    # rows' cells are muted above and whatever ends up in them is ignored here.
    row_volume = {}
    for start, end in section_ranges:
        volume = ui.parse_volume(edited.loc[start, VOL_LABEL])
        for i in range(start, end + 1):
            row_volume[i] = volume

    final_pct = pd.Series(index=rows.index, dtype=object)
    final_units = pd.Series(index=rows.index, dtype=object)
    parsed_qty = pd.Series(False, index=rows.index, dtype=bool)
    over_allocated_errors = []
    for i in rows.index:
        volume = row_volume.get(i)
        qty_text = _text(edited.loc[i, QTY_LABEL])
        if qty_text == "":
            continue
        is_percent = "%" in qty_text
        pct = ui.parse_percent(qty_text) if is_percent else None
        units = None if is_percent else ui.parse_volume(qty_text)
        if pct is None and units is None:
            continue
        parsed_qty.loc[i] = True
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
            code = rows.loc[i, "OFFER_RESERVATION_CODE"] if "OFFER_RESERVATION_CODE" in rows.columns else i
            over_units = ui.format_volume(row_units - volume)
            over_allocated_errors.append(
                f"**{code}**: Quantity exceeds this row's Volume by {over_units} units.")

    if over_allocated_errors:
        st.error("\n\n".join(over_allocated_errors))

    title = f"PADM Pre Signature Page -- {MONTHS[reporting_month.month - 1]} {reporting_month.year}"
    subtitle = (", ".join(f"{ui.TYPE_LABELS.get(c['type'], c['type'])} ({c['name']})" for c in campaigns)
                + " -- as currently shown (includes any unsaved edits).")
    base = f"padm_pre_signature_page_{reporting_month}"
    try:
        st.download_button(
            "Export to Excel", exports.pre_signature_to_excel(
                edited, row_colors, {}, title, subtitle),
            f"{base}.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            icon=":material/table_view:", key=f"psp_export_{reporting_month}",
        )
    except ImportError:
        st.caption("Excel export needs the openpyxl package.")

    payload = []
    for i in rows.index:
        volume_value = row_volume.get(i)
        payload.append({
            "CAMPAIGN_ID": rows.loc[i, "CAMPAIGN_ID"],
            "CAMPAIGN_OFFER_ID": rows.loc[i, "CAMPAIGN_OFFER_ID"],
            # Plain digits, no thousands separator -- Snowflake can implicitly cast "1000000"
            # into a NUMBER column (so this still works before the SQL migration below is run),
            # but NOT "1,000,000" (that cast fails and rolls back the whole save, every field,
            # not just Volume -- confirmed as the cause of saves that used to work breaking).
            # A plain digit string is just as valid once the column is VARCHAR, too.
            "TOTAL_AVAILABLE_VOLUME": f"{volume_value:.0f}" if volume_value is not None else None,
            "QUANTITY_PERCENTAGE": final_pct.loc[i] if pd.notna(final_pct.loc[i]) else None,
            # final_units is left blank when a % was entered but this section has no Volume
            # yet to compute units from -- that's a genuinely missing value, not a parse
            # failure, so it must stay None rather than fall back to the raw "45%" text (which
            # would otherwise get saved into a units column). The raw-text fallback is only for
            # input that didn't parse as a percent or a volume at all, so it isn't silently
            # dropped.
            "QUANTITY_UNITS": final_units.loc[i] if pd.notna(final_units.loc[i]) else
                (None if parsed_qty.loc[i] else (_text(edited.loc[i, QTY_LABEL]) or None)),
            "OWNER_APPROVER": edited.loc[i, OWNER_LABEL],
        })

    if st.button("Save tracking fields", type="primary", icon=":material/save:",
                  disabled=locked, key=f"psp_save_{reporting_month}"):
        if ui.require_reason(reason):
            ui.run_action(SCOPE, lambda: repository.save_pre_signature_detail(
                session, payload, reason.strip()))

    with st.expander("Change audit (saves, and ACM refreshes picked up by the daily check)", expanded=True):
        # Scoped to this tab's own entries -- without this filter every other tab's change
        # events (segment allocation, campaign activation/reprocess, etc.) show up here too,
        # which is unrelated noise on a page about Pre Signature tracking fields.
        changes = pd.concat(
            [repository.change_history(session, cid, entity_types=["PRE_SIGNATURE_DETAIL", "CAMPAIGN"])
             for cid in campaign_ids], ignore_index=True
        ) if campaign_ids else pd.DataFrame()
        if not changes.empty:
            changes = _readable_changes(changes.sort_values("CHANGED_AT", ascending=False))
        st.dataframe(changes, hide_index=True) if not changes.empty else st.caption("No changes recorded yet.")
