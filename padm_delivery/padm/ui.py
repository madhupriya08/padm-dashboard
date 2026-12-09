import colorsys
import datetime as dt
import math
import re
import time
import traceback

import pandas as pd
import streamlit as st

from padm import repository
from padm.db import ProcedureError, clear_read_cache
from padm.formulas import pivot_grid

CAMPAIGN_KEY = "campaign_id"
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December"]
# Sourced from repository.CAMPAIGN_TYPE_LABELS rather than a second copy -- a separate dict here is
# exactly how Multiple Account went missing from the Campaign tab's own UI (see campaign_creation.py).
TYPE_LABELS = {**repository.CAMPAIGN_TYPE_LABELS, "MAIN": "PRIMARY (MAIN)"}
TYPE_COLOR = {"MAIN": "#2563eb", "REMAIL": "#d97706", "MULTIPLE_ACCOUNT": "#7c3aed"}
STATUS_ROW_COLOR = {
    "NEW": "#e2e5ea", "DRAFT": "#bfdbfe", "IN_PROGRESS": "#93c5fd",
    "PENDING_APPROVAL": "#fed7aa", "APPROVED": "#bbf7d0", "REJECTED": "#fecaca",
}
STATUS_ACCENT = {
    "NEW": "#64748b", "DRAFT": "#2563eb", "IN_PROGRESS": "#1d4ed8",
    "PENDING_APPROVAL": "#ea580c", "APPROVED": "#16a34a", "REJECTED": "#dc2626",
}
STATUS_GUIDE = [
    ("NEW", "Campaign placeholder exists but has not been activated with ACM data."),
    ("DRAFT", "Activated and editable working version."),
    ("IN_PROGRESS", "Work has started and changes are underway."),
    ("PENDING_APPROVAL", "Submitted for review and sign-off."),
    ("APPROVED", "Final read-only version, except that Reprocess may return the campaign to "
                 "Draft when the ACM source changes."),
    ("REJECTED", "Workflow event only, not a resting campaign status. Rejection returns the "
                 "campaign to Draft."),
]
SOURCE_CHANGE_ROW_COLOR = {
    "ACM source up to date": "#dcfce7",
    "New ACM data available. Reprocess required.": "#fed7aa",
    "Source status not checked": "#e2e5ea",
}
SOURCE_CHANGE_ACCENT = {
    "ACM source up to date": "#16a34a",
    "New ACM data available. Reprocess required.": "#ea580c",
    "Source status not checked": "#64748b",
}


def source_change_label(status, pending_flag):
    """Business-friendly text for SOURCE_CHANGE_PENDING_FLAG -- a separate concept from campaign
    STATUS, deliberately never merged into it. A campaign that's never been activated has no
    source check to speak of yet, distinct from one that's been checked and found current."""
    if status == "NEW":
        return "Source status not checked"
    return "New ACM data available. Reprocess required." if pending_flag else "ACM source up to date"


def source_change_badge(status, pending_flag):
    label = source_change_label(status, pending_flag)
    bg = SOURCE_CHANGE_ROW_COLOR[label]
    accent = SOURCE_CHANGE_ACCENT[label]
    return (f'<span style="display:inline-flex; align-items:center; gap:0.4rem; '
            f'background:{bg}; color:{accent}; padding:0.3rem 0.8rem; border-radius:999px; '
            f'font-weight:700; font-size:0.78rem; white-space:nowrap; border:1px solid {accent}30;">'
            f'{label}</span>')


def status_badge(status):
    bg = STATUS_ROW_COLOR.get(status, "#e2e5ea")
    accent = STATUS_ACCENT.get(status, "#64748b")
    return (f'<span style="display:inline-flex; align-items:center; gap:0.4rem; '
            f'background:linear-gradient(135deg, {bg}, {bg}bb); color:{accent}; '
            f'padding:0.3rem 0.8rem; border-radius:999px; font-weight:700; font-size:0.8rem; '
            f'letter-spacing:0.02em; white-space:nowrap; box-shadow:0 2px 6px rgba(10,30,60,0.12); '
            f'border:1px solid {accent}30;">'
            f'<span style="width:7px;height:7px;border-radius:50%;background:{accent};'
            f'box-shadow:0 0 0 3px {accent}22;"></span>{status}</span>')


def type_section_header(campaign_type, title):
    color = TYPE_COLOR.get(campaign_type, "#64748b")
    label = TYPE_LABELS.get(campaign_type, campaign_type)
    return (f'<div style="border-left: 5px solid {color}; padding: 0.55rem 1rem; margin: 0.8rem 0 0.6rem; '
            f'border-radius: 0 10px 10px 0; background: linear-gradient(90deg, {color}1a, {color}05); '
            f'box-shadow: 0 1px 4px rgba(10,30,60,0.05); display:flex; align-items:center;">'
            f'<span style="background:linear-gradient(135deg, {color}, {color}cc); color:#fff; '
            f'padding:0.25rem 0.75rem; border-radius:999px; font-weight:700; font-size:0.76rem; '
            f'letter-spacing:0.03em; box-shadow:0 2px 5px {color}40;">'
            f'{label}</span> <b style="margin-left:0.6rem; color:#1a2b3c;">{title}</b></div>')


def style_status_column(frame, status_col="STATUS", source_col=None):
    def row_style(row):
        styles = []
        for col in frame.columns:
            if col == status_col:
                color = STATUS_ROW_COLOR.get(row[status_col], "")
            elif source_col and col == source_col:
                color = SOURCE_CHANGE_ROW_COLOR.get(row[source_col], "")
            else:
                color = ""
            styles.append(f"background-color: {color}" if color else "")
        return styles
    return frame.style.apply(row_style, axis=1)


def _campaign_dict(campaign_id, row):
    return {
        "id": campaign_id,
        "name": row["CAMPAIGN_DISPLAY_NAME"],
        "status": row["STATUS"],
        "type": row["CAMPAIGN_TYPE"],
        "reporting_month": row["REPORTING_MONTH"],
        "mail_date_min": row["SOURCE_MIN_MAIL_DATE"],
        "mail_date_max": row["SOURCE_MAX_MAIL_DATE"],
        "working_version": int(row["CURRENT_WORKING_VERSION_NUMBER"] or 1),
        "row_version": int(row["ROW_VERSION"] or 1),
        "source_change_pending": bool(row["SOURCE_CHANGE_PENDING_FLAG"]),
        "locked": row["STATUS"] == repository.READ_ONLY_STATUS,
        "activated": row["STATUS"] != "NEW",
    }


def campaign_context(session):
    campaign_id = st.session_state.get(CAMPAIGN_KEY)
    if not campaign_id:
        return None
    header = repository.campaign_header(session, campaign_id)
    if header.empty:
        st.session_state.pop(CAMPAIGN_KEY, None)
        return None
    return _campaign_dict(campaign_id, header.iloc[0])


def pick_campaign(session, scope, exclude_types=None, exclude_reason=None, need_activation=True,
                   default_to_active=True):
    """Like require_campaign(), but lets the caller browse ANY reporting month/year and (when more
    than one campaign type exists for it) campaign type, instead of being pinned to whichever
    campaign is "active" in session state -- e.g. so Create Segment or Signature Page can be
    pointed at a past month's campaign without having to switch the active campaign on the
    Campaign tab first. Returns the same dict shape as require_campaign()/campaign_context()."""
    default_month = dt.date.today().replace(day=1)
    if default_to_active:
        active_id = st.session_state.get(CAMPAIGN_KEY)
        if active_id:
            active_header = repository.campaign_header(session, active_id)
            if not active_header.empty:
                default_month = active_header.iloc[0]["REPORTING_MONTH"]

    c1, c2 = st.columns(2)
    month = c1.selectbox("Month", range(1, 13), index=default_month.month - 1,
                         format_func=lambda m: MONTHS[m - 1], key=f"{scope}_pick_month")
    years = list(range(default_month.year - 3, default_month.year + 2))
    year = c2.selectbox("Year", years, index=years.index(default_month.year), key=f"{scope}_pick_year")
    reporting_month = dt.date(year, month, 1)

    found = repository.campaigns_for_month(session, reporting_month)
    if exclude_types and not found.empty:
        found = found[~found["CAMPAIGN_TYPE"].isin(exclude_types)]
    if found.empty:
        st.info(f"No eligible campaign exists for {MONTHS[month - 1]} {year} yet -- "
                "create one on the Campaign tab.", icon=":material/info:")
        return None

    types = found["CAMPAIGN_TYPE"].tolist()
    if len(types) > 1:
        campaign_type = st.selectbox("Campaign Type", types, format_func=lambda t: TYPE_LABELS.get(t, t),
                                      key=f"{scope}_pick_type")
    else:
        campaign_type = types[0]
    campaign_id = found[found["CAMPAIGN_TYPE"] == campaign_type].iloc[0]["CAMPAIGN_ID"]

    header = repository.campaign_header(session, campaign_id)
    if header.empty:
        return None
    campaign = _campaign_dict(campaign_id, header.iloc[0])
    header_bar(campaign)
    if need_activation and not campaign["activated"]:
        st.warning("This campaign is NEW: activate it on the Campaign tab to snapshot its ACM offers.")
        return None
    return campaign


def _mail_date(campaign):
    lo, hi = campaign["mail_date_min"], campaign["mail_date_max"]
    if lo is None or (isinstance(lo, float) and math.isnan(lo)):
        return "-"
    return str(lo) if lo == hi else f"{lo} - {hi}"


def header_bar(campaign):
    st.markdown(f"""
    <div class="padm-header-card">
        <div class="padm-header-grid">
            <div><div class="padm-header-label">Campaign</div>
                 <div class="padm-header-value">{campaign['name']}</div></div>
            <div><div class="padm-header-label">Mail Date</div>
                 <div class="padm-header-value">{_mail_date(campaign)}</div></div>
            <div><div class="padm-header-label">Campaign Type</div>
                 <div class="padm-header-value">{TYPE_LABELS.get(campaign['type'], campaign['type'])}</div></div>
            <div><div class="padm-header-label">Status</div>
                 <div class="padm-header-value">{status_badge(campaign['status'])}</div></div>
            <div><div class="padm-header-label">Version</div>
                 <div class="padm-header-value">{campaign['working_version']}</div></div>
            <div><div class="padm-header-label">Source Status</div>
                 <div class="padm-header-value">{source_change_badge(campaign['status'], campaign['source_change_pending'])}</div></div>
        </div>
    </div>
    """, unsafe_allow_html=True)
    if campaign["locked"]:
        st.info("Approved - read only", icon=":material/lock:")
    if campaign["source_change_pending"]:
        st.warning("ACM source data changed since this campaign was activated. Use Reprocess on the "
                    "Campaign tab to pull in the latest data.", icon=":material/sync_problem:")


def require_campaign(session, need_activation=True, exclude_types=None, exclude_reason=None):
    campaign = campaign_context(session)
    if campaign is None:
        st.info("Select or create a campaign on the **Campaign** tab to unlock this tab.",
                icon=":material/lock:")
        return None
    if exclude_types and campaign["type"] in exclude_types:
        header_bar(campaign)
        st.warning(exclude_reason or f"{TYPE_LABELS.get(campaign['type'], campaign['type'])} campaigns "
                   "are not eligible on this tab.", icon=":material/block:")
        return None
    header_bar(campaign)
    if need_activation and not campaign["activated"]:
        st.warning("This campaign is NEW: activate it on the Campaign tab to snapshot its ACM offers.")
        return None
    return campaign


def flash(scope, message, kind="success"):
    st.session_state.setdefault("_flash", []).append((scope, kind, str(message)))


def show_flash(scope):
    keep = []
    for item_scope, kind, message in st.session_state.get("_flash", []):
        if item_scope == scope:
            getattr(st, kind)(message)
        else:
            keep.append((item_scope, kind, message))
    st.session_state["_flash"] = keep


def is_debug():
    return st.session_state.get("debug_mode", False)


def maybe_show_traceback():
    if is_debug():
        with st.expander("Debug: full traceback", expanded=True):
            st.code(traceback.format_exc())


def _show_error(exc):
    st.error(str(exc))
    maybe_show_traceback()


def run_action(scope, action, success_message=None, on_success=None):
    try:
        with st.spinner("Saving..."):
            result = action()
    except ProcedureError as exc:
        _show_error(exc)
        return
    except Exception as exc:
        _show_error(exc)
        return
    if on_success:
        on_success(result)
    message = success_message(result) if callable(success_message) else (success_message or result)
    flash(scope, message)
    st.rerun()


def reason_input(key, disabled=False, label="Change reason (required)"):
    return st.text_input(label, key=key, disabled=disabled, placeholder="Why is this change being made?")


def require_reason(reason):
    if not reason or not reason.strip():
        st.error("A change reason is required.")
        return False
    return True


def refresh_button():
    if st.button("Refresh data", icon=":material/refresh:", help="Re-read everything from Snowflake"):
        clear_read_cache()
        st.rerun()


_ACM_AUTO_CHECK_MIN_INTERVAL = 600


def maybe_check_acm_updates(session):
    """Opportunistic version of the same check the daily 7am task runs -- whoever opens the app
    at any point in the day re-triggers it, so a campaign gets flagged (and its "new ACM data"
    banner shown) the moment someone is actually looking at it, not just once a day. Rate-limited
    per session (not per click) so it doesn't re-run the underlying MERGE on every rerun a normal
    page interaction already causes -- failures are swallowed since this is a background
    convenience check, never something that should block the page from rendering."""
    last = st.session_state.get("_acm_auto_check_last")
    now = time.time()
    if last is not None and now - last < _ACM_AUTO_CHECK_MIN_INTERVAL:
        return
    st.session_state["_acm_auto_check_last"] = now
    try:
        repository.check_acm_updates(session)
    except Exception:
        pass


def num(value):
    if value is None or (isinstance(value, float) and math.isnan(value)) or pd.isna(value):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


_FORMATS = {
    "localized": "{:,.0f}",
    "percent": "{:.2%}",
    "dollar": "${:,.2f}",
    "%.1f": "{:,.1f}",
    "%.2f": "{:,.2f}",
}


def grid_height(grid, extra_rows=0):
    return (len(grid) + 1 + extra_rows) * 35 + 3


def _grid_cell_text(value, fmt):
    if value is None or (isinstance(value, float) and math.isnan(value)) or pd.isna(value):
        return ""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return str(value)
    if v == 0:
        return ""
    return _FORMATS.get(fmt, "{:,.2f}").format(v)


def styled(grid, fmt, highlight=None):
    styler = grid.style.format(lambda v: _grid_cell_text(v, fmt))
    if highlight is not None:
        styler = styler.apply(lambda _: highlight.reindex_like(grid).fillna(""), axis=None)
    return styler.set_properties(subset=pd.IndexSlice[["Total"], :], **{"font-weight": "bold"}) \
        if "Total" in grid.index else styler


def render_grid(cells, title, value_col, fmt, caption, ratio=None, extra_row=None, key=None):
    with st.container(border=True):
        st.markdown(f"**{title}**")
        st.caption(caption)
        if cells.empty or value_col not in cells.columns:
            st.caption("No data.")
            return None
        grid = pivot_grid(cells, value_col, ratio=ratio)
        if extra_row is not None:
            label, values, row_fmt = extra_row
            shown = grid.copy().astype(object)
            shown = shown.apply(lambda col: col.map(lambda v: _grid_cell_text(v, fmt)))
            shown.loc[label] = [_grid_cell_text(v, row_fmt) for v in values.reindex(grid.columns)]
            st.dataframe(shown, height=grid_height(shown), key=key, use_container_width=False)
        else:
            st.dataframe(styled(grid, fmt), height=grid_height(grid), key=key, use_container_width=False)
        return grid


MATRIX_COLUMNS = [
    ("MAIL_DATE", "Mail Date"),
    ("PROGRAM_CODE", "Program"),
    ("OFFER_RESERVATION_CODE", "Reservation Code"),
    ("IVR", "Offer Code IVR"),
    ("CREDIT_BUREAU_MODEL", "CB Model"),
    ("CREDIT_BUREAU_SCORE", "CB Score"),
    ("ANNUAL_FEE", "Annual Fee"),
    ("NETWORK", "Network"),
    ("CRS_MODEL", "CRS Model"),
    ("CRS_SCORE", "CRS Score"),
    ("SEGMENT_DESCRIPTION", "Description"),
    ("NRM", "NRM"),
    ("ACM_SEGMENT", "Segment"),
    ("PRINT_VENDOR", "Print Vendor"),
    ("TEST_TYPE", "Control Test"),
    ("UNDERWRITING_FLAG", "Underwriting Flag"),
]

_SEGMENT_COLOR_CHAIN = [
    (lambda seg, desc: "mla" in desc and "expansion" in seg, "#B8CCE4"),
    (lambda seg, desc: "mla" in desc, "#FCD5B4"),
    (lambda seg, desc: "tu core" in seg, "#D9E1F2"),
    (lambda seg, desc: "tu low core" in seg, "#D9E1F2"),
    (lambda seg, desc: "tu expansion" in seg, "#D9E1F2"),
    (lambda seg, desc: "tu near prime" in seg, "#D9E1F2"),
    (lambda seg, desc: "low core" in seg, "#FCD5B4"),
    (lambda seg, desc: "core" in seg, "#FCE4D6"),
    (lambda seg, desc: "emerging consumer" in seg, "#D9D9D9"),
    (lambda seg, desc: "expansion" in seg, "#DDEBF7"),
    (lambda seg, desc: "near prime" in seg, "#F4B084"),
    (lambda seg, desc: "prime" in seg, "#CCCCFF"),
    (lambda seg, desc: "vs4" in seg, "#E2EFDA"),
    (lambda seg, desc: "nascar" in seg, "#FF7C80"),
    (lambda seg, desc: "prior decline" in seg, "#00B0F0"),
    (lambda seg, desc: "pq abandon" in seg, "#FF66FF"),
    (lambda seg, desc: "prior closure" in seg, "#FFF2CC"),
    (lambda seg, desc: "prior charge off" in seg, "#C6E0B4"),
    (lambda seg, desc: "tu remail" in seg, "#D9E1F2"),
]
def segment_color(segment, description=""):
    seg, desc = str(segment or "").lower(), str(description or "").lower()
    for rule, color in _SEGMENT_COLOR_CHAIN:
        if rule(seg, desc):
            return color
    return None


_EMOJI_HUE_PALETTE = [
    ("\U0001F7E5", 0 / 360),
    ("\U0001F7E7", 30 / 360),
    ("\U0001F7E8", 60 / 360),
    ("\U0001F7E9", 120 / 360),
    ("\U0001F7E6", 220 / 360),
    ("\U0001F7EA", 285 / 360),
]


def segment_color_emoji(segment, description=""):
    hex_color = segment_color(segment, description)
    if hex_color is None:
        return ""
    r, g, b = int(hex_color[1:3], 16) / 255, int(hex_color[3:5], 16) / 255, int(hex_color[5:7], 16) / 255
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    if s < 0.04:
        return "⬜" if v > 0.75 else ("⬛" if v < 0.4 else "\U0001F7EB")
    best_emoji, best_dist = "", None
    for emoji, hue in _EMOJI_HUE_PALETTE:
        dist = min(abs(h - hue), 1 - abs(h - hue))
        if best_dist is None or dist < best_dist:
            best_emoji, best_dist = emoji, dist
    return best_emoji


_VOLUME_SHORTHAND = re.compile(r"^\$?([0-9]*\.?[0-9]+)\s*(k|m|mm)?$", re.IGNORECASE)
_VOLUME_TOKEN = re.compile(r"\$?([0-9][0-9,]*\.?[0-9]*)\s*(k|mm|m)\b", re.IGNORECASE)


def parse_volume(text):
    if text is None:
        return None
    s = str(text).strip()
    if not s:
        return None
    plain = s.replace(",", "").replace("$", "")
    m = _VOLUME_SHORTHAND.match(plain)
    if m:
        value = float(m.group(1))
        suffix = (m.group(2) or "").lower()
    else:
        tokens = list(_VOLUME_TOKEN.finditer(s))
        if not tokens:
            return None
        value = float(tokens[-1].group(1).replace(",", ""))
        suffix = tokens[-1].group(2).lower()
    if suffix == "k":
        value *= 1_000
    elif suffix in ("m", "mm"):
        value *= 1_000_000
    return value


def format_volume(value):
    value = num(value)
    return "" if value is None else f"{value:,.0f}"


_PERCENT_SHORTHAND = re.compile(r"^([0-9]*\.?[0-9]+)\s*%?$")


def parse_percent(text):
    if text is None:
        return None
    s = str(text).strip()
    if not s:
        return None
    m = _PERCENT_SHORTHAND.match(s)
    return float(m.group(1)) if m else None


def format_percent(value):
    value = num(value)
    if value is None:
        return ""
    s = f"{value:.2f}".rstrip("0").rstrip(".")
    return f"{s}%"


def segment_sort_rank(segment, description=""):
    seg, desc = str(segment or "").lower(), str(description or "").lower()
    for i, (rule, _) in enumerate(_SEGMENT_COLOR_CHAIN):
        if rule(seg, desc):
            return i
    return len(_SEGMENT_COLOR_CHAIN)


SIGNATURE_COLUMNS = [
    ("SEGMENT_DESCRIPTION", "Segment Description", None, False),
    ("ANNUAL_FEE", "AF", None, False),
    ("TEST_TYPE", "Test Type", None, False),
    ("NETWORK", "Network", None, False),
    ("CREDIT_BUREAU_MODEL", "Credit Bureau Model", None, False),
    ("CREDIT_BUREAU_SCORE", "Credit Bureau Score", None, False),
    ("CRS_MODEL", "CRS Model", None, False),
    ("CRS_SCORE", "CRS Score", None, False),
    ("NRM", "NRM", None, False),
    ("QUANTITY", "Quantity", "localized", False),
    ("NBR", "NBR", "percent", True),
    ("BOARDS", "Boards", "%.1f", True),
    ("CPP", "CPP", "dollar4", False),
    ("MARKETING_EXPENSE", "Marketing Expense", "dollar", True),
    ("UNWIND_RATE", "Unwind Rate", "percent", True),
    ("PRE_UNWIND_CPA", "Pre-Unwind CPA", "dollar", True),
    ("POST_UNWIND_CPA", "Post-Unwind CPA", "dollar", True),
    ("PROMO", "PROMO", None, False),
    ("IVR", "IVR", None, False),
    ("UNDERWRITING_FLAG", "Underwriting Flag", None, False),
    ("PROSPECT_TYPE", "Prospect Type", None, False),
    ("TIMES_MAILED_0_PERCENTAGE", "Times Mailed 0%", "percent", False),
    ("TIERS", "Tiers", None, True),
    ("PRINT_VENDOR", "Print Vendor", None, False),
    ("POST_UNWIND_BOARDS", "Post-Unwind Boards", "%.1f", True),
    ("MARKETING_PLUS_BOOKING_COSTS", "Marketing + Booking Costs", "dollar", True),
    ("UNIT_COST", "Unit Cost", "dollar", False),
]
SUM_COLUMNS = ["QUANTITY", "BOARDS", "MARKETING_EXPENSE", "POST_UNWIND_BOARDS", "MARKETING_PLUS_BOOKING_COSTS"]
_CELL_FORMATS = {**_FORMATS, "dollar4": "${:,.4f}"}


def _fmt(value, fmt):
    if value is None or (isinstance(value, float) and math.isnan(value)) or pd.isna(value):
        return "-"
    if fmt is None:
        return str(value)
    try:
        return _CELL_FORMATS[fmt].format(float(value))
    except (TypeError, ValueError):
        return str(value)


def signature_totals(rows):
    def s(col):
        return pd.to_numeric(rows[col], errors="coerce").fillna(0).sum() if col in rows.columns else 0.0

    qty, boards, mkt = s("QUANTITY"), s("BOARDS"), s("MARKETING_EXPENSE")
    post, mkt_book = s("POST_UNWIND_BOARDS"), s("MARKETING_PLUS_BOOKING_COSTS")
    weighted_unwind = (pd.to_numeric(rows.get("UNWIND_RATE"), errors="coerce").fillna(0)
                        * pd.to_numeric(rows.get("BOARDS"), errors="coerce").fillna(0)).sum() if "UNWIND_RATE" in rows else 0
    return {
        "QUANTITY": qty, "BOARDS": boards, "MARKETING_EXPENSE": mkt, "POST_UNWIND_BOARDS": post,
        "MARKETING_PLUS_BOOKING_COSTS": mkt_book,
        "NBR": boards / qty if qty else None,
        "CPP": mkt / qty if qty else None,
        "UNWIND_RATE": weighted_unwind / boards if boards else None,
        "PRE_UNWIND_CPA": mkt / boards if boards else None,
        "POST_UNWIND_CPA": mkt_book / post if post else None,
    }


def signature_display(rows, mask_calculated=False):
    out = pd.DataFrame(index=rows.index)
    for source, label, fmt, calculated in SIGNATURE_COLUMNS:
        if mask_calculated and calculated:
            out[label] = "pending"
        elif source in rows.columns:
            out[label] = [_fmt(v, fmt) for v in rows[source]]
        else:
            out[label] = "-"
    return out


def totals_display(totals, label, mask_calculated=False):
    row = {}
    for source, col_label, fmt, calculated in SIGNATURE_COLUMNS:
        if source == "SEGMENT_DESCRIPTION":
            row[col_label] = label
        elif mask_calculated and calculated:
            row[col_label] = "pending"
        elif source in totals:
            row[col_label] = _fmt(totals[source], fmt)
        else:
            row[col_label] = ""
    return pd.DataFrame([row])


SEGMENT_LEVEL_COLUMNS = {
    "QUANTITY", "NBR", "BOARDS", "CPP", "MARKETING_EXPENSE", "UNWIND_RATE", "PRE_UNWIND_CPA",
    "POST_UNWIND_CPA", "TIMES_MAILED_0_PERCENTAGE", "TIERS", "POST_UNWIND_BOARDS",
    "MARKETING_PLUS_BOOKING_COSTS",
}


def collapse_to_segment(rows):
    if rows.empty or "SEGMENT_ID" not in rows.columns:
        return rows
    with_segment = rows[rows["SEGMENT_ID"].notna()].copy()
    without_segment = rows[rows["SEGMENT_ID"].isna()]
    if with_segment.empty:
        return rows
    collapsed_rows = []
    for segment_id, group in with_segment.groupby("SEGMENT_ID", sort=False):
        row = {"SEGMENT_ID": segment_id, "OFFER_COUNT": len(group)}
        for col in group.columns:
            if col in ("SEGMENT_ID", "CAMPAIGN_OFFER_ID"):
                continue
            if col in SEGMENT_LEVEL_COLUMNS:
                row[col] = group[col].iloc[0]
                continue
            distinct = sorted(group[col].dropna().astype(str).unique())
            if len(distinct) == 0:
                row[col] = None
            elif len(distinct) == 1:
                row[col] = distinct[0]
            else:
                shown = ", ".join(distinct[:3]) + (", ..." if len(distinct) > 3 else "")
                row[col] = f"{len(distinct)} distinct ({shown})"
        collapsed_rows.append(row)
    collapsed = pd.DataFrame(collapsed_rows)
    return pd.concat([collapsed, without_segment], ignore_index=True) if not without_segment.empty else collapsed


def _signature_row_colors(rows):
    segments = rows["ACM_SEGMENT"] if "ACM_SEGMENT" in rows.columns else pd.Series([""] * len(rows), index=rows.index)
    descriptions = (rows["SEGMENT_DESCRIPTION"] if "SEGMENT_DESCRIPTION" in rows.columns
                    else pd.Series([""] * len(rows), index=rows.index))
    return [segment_color(s, d) for s, d in zip(segments, descriptions)]


def signature_frame(rows, mask_calculated=False, group_by_population=False):
    # Returns (frame, row_colors) -- row_colors is a list of hex colors (or None) aligned 1:1 with
    # frame's rows, same Matrix segment-color chain used on Pre Signature Page/Segment Viewer, so a
    # total/sub-total/group-header row is always None (no color), only data rows ever get one.
    if not group_by_population:
        frame = pd.concat([signature_display(rows, mask_calculated),
                           totals_display(signature_totals(rows), "GRAND TOTAL", mask_calculated)], ignore_index=True)
        return frame, _signature_row_colors(rows) + [None]
    rows = rows.copy()
    rows["_GROUP"] = rows["POPULATION_DESCRIPTION"].fillna("UNASSIGNED").astype(str)
    parts, colors = [], []
    for group, group_rows in rows.groupby("_GROUP", sort=False):
        parts.append(totals_display({}, f"> {group}"))
        colors.append(None)
        parts.append(signature_display(group_rows, mask_calculated))
        colors += _signature_row_colors(group_rows)
        parts.append(totals_display(signature_totals(group_rows), f"Sub-total - {group}", mask_calculated))
        colors.append(None)
    parts.append(totals_display(signature_totals(rows), "GRAND TOTAL", mask_calculated))
    colors.append(None)
    return pd.concat(parts, ignore_index=True), colors


def is_total_label(text):
    return str(text).startswith(("Sub-total", "GRAND TOTAL", ">"))


def render_signature_page(rows, key, mask_calculated=False, group_by_population=False, expanded=False):
    config = {"Segment Description": st.column_config.TextColumn("Segment Description", pinned=True)}
    frame, colors = signature_frame(rows, mask_calculated, group_by_population)

    def style(row):
        weight = "font-weight: bold" if is_total_label(row["Segment Description"]) else ""
        color = colors[row.name] if row.name < len(colors) else None
        background = f"background-color: {color}" if color else ""
        combined = "; ".join(s for s in (weight, background) if s)
        return [combined] * len(row)

    # A practical default height with internal scrolling (st.dataframe already supports resizable,
    # sortable, filterable columns natively -- no JS of any kind involved), raised by the caller's
    # Expand/Collapse toggle for a long campaign without ever rendering an unbounded number of rows.
    height = min(74 + 36 * len(frame), 900 if expanded else 420)
    st.dataframe(frame.style.apply(style, axis=1), hide_index=True, column_config=config, key=key,
                 use_container_width=True, height=height)
