import streamlit as st
from snowflake.snowpark.context import get_active_session

from padm import ui
from padm.db import SCHEMA
from padm.tabs import (
    campaign_assumptions,
    campaign_creation,
    create_segment,
    population_description,
    pre_signature_page,
    segment_viewer,
    signature_page,
    signature_page_2,
)

st.set_page_config(page_title="PADM Sign-Off Dashboard", page_icon=":material/fact_check:", layout="wide")

TABS = [
    ("Campaign", ":material/add_box:", campaign_creation),
    ("Pre Signature Page", ":material/checklist:", pre_signature_page),
    ("Signature Page", ":material/description:", signature_page),
    ("Create Segment", ":material/group_add:", create_segment),
    ("Assumptions and CDE Upload", ":material/tune:", campaign_assumptions),
    ("Population Description", ":material/pie_chart:", population_description),
    ("Segment Viewer", ":material/table_view:", segment_viewer),
    ("Signature Page 2", ":material/task_alt:", signature_page_2),
]

st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap');
:root {
    --padm-navy: #0b1f3a; --padm-blue: #103a63; --padm-teal: #0e5a7a;
    --padm-teal-light: #e6f3f7; --padm-ink: #1a2b3c; --padm-muted: #5a6b7a;
    --padm-border: #dde5ec; --padm-glow: #4fd1c5;
}

html, body, [class*="css"] { font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif; }

.stApp { background: radial-gradient(circle at 10% 0%, #f3f8fb 0%, #eef3f8 45%, #e9eff5 100%); }

.padm-brand { position: relative; overflow: hidden; padding: 1.4rem 1.7rem; border-radius: 18px;
    margin-bottom: 1.1rem;
    background: linear-gradient(125deg, var(--padm-navy) 0%, var(--padm-blue) 50%, var(--padm-teal) 100%);
    box-shadow: 0 10px 30px rgba(10, 30, 60, 0.28), 0 1px 0 rgba(255,255,255,0.08) inset;
    color: #fff; }
.padm-brand::before { content: ""; position: absolute; inset: 0; pointer-events: none;
    background: radial-gradient(circle at 85% -10%, rgba(79,209,197,0.35), transparent 55%),
                radial-gradient(circle at 100% 120%, rgba(255,255,255,0.10), transparent 50%); }
.padm-brand h1 { margin: 0; font-size: 1.7rem; font-weight: 800; color: #fff; letter-spacing: 0.2px;
    text-shadow: 0 1px 3px rgba(0,0,0,0.2); position: relative; }
.padm-brand .sub { opacity: 0.88; font-size: 0.94rem; margin-top: 0.25rem; position: relative; }
.padm-steps { display: flex; flex-wrap: wrap; gap: 0.45rem; margin-top: 1rem; position: relative; }
.padm-step { background: rgba(255,255,255,0.10); border: 1px solid rgba(255,255,255,0.22);
    border-radius: 999px; padding: 0.35rem 0.85rem; font-size: 0.82rem; color: #fff;
    backdrop-filter: blur(6px); transition: all 0.15s ease; }
.padm-step:hover { background: rgba(255,255,255,0.22); transform: translateY(-1px);
    box-shadow: 0 4px 10px rgba(0,0,0,0.15); }
.padm-step b { opacity: 0.65; margin-right: 0.35rem; }

.padm-header-card { position: relative; background: linear-gradient(180deg, #ffffff 0%, var(--padm-teal-light) 140%);
    border: 1px solid var(--padm-border); border-radius: 16px; padding: 1.1rem 1.4rem;
    margin-bottom: 0.8rem; box-shadow: 0 4px 16px rgba(10, 30, 60, 0.07); overflow: hidden; }
.padm-header-card::before { content: ""; position: absolute; left: 0; top: 0; bottom: 0; width: 5px;
    background: linear-gradient(180deg, var(--padm-teal), var(--padm-blue)); }
.padm-header-grid { display: flex; flex-wrap: wrap; gap: 1.8rem; }
.padm-header-grid > div { min-width: 7.5rem; }
.padm-header-label { font-size: 0.7rem; font-weight: 700; letter-spacing: 0.08em;
    color: var(--padm-muted); text-transform: uppercase; }
.padm-header-value { font-size: 1.02rem; color: var(--padm-ink); font-weight: 650; margin-top: 0.15rem; }

div[data-testid="stTabs"] button[role="tab"] { border-radius: 10px 10px 0 0; transition: background 0.15s ease; }
div[data-testid="stTabs"] button[role="tab"] p { font-weight: 600; }
div[data-testid="stTabs"] button[role="tab"]:hover { background: rgba(14, 90, 122, 0.06); }
div[data-testid="stTabs"] button[role="tab"][aria-selected="true"] {
    border-bottom: 3px solid var(--padm-teal); background: linear-gradient(180deg, rgba(14,90,122,0.08), transparent); }
div[data-testid="stTabs"] button[role="tab"][aria-selected="true"] p { color: var(--padm-teal); }

section[data-testid="stSidebar"] { background: linear-gradient(180deg, #f4f8fa 0%, #eaf2f5 100%);
    border-right: 1px solid var(--padm-border); }

button[kind="primary"], button[kind="primaryFormSubmit"] {
    background: linear-gradient(135deg, var(--padm-teal), var(--padm-blue)) !important;
    border-color: var(--padm-teal) !important; border-radius: 10px !important;
    box-shadow: 0 3px 10px rgba(14,90,122,0.3) !important; transition: all 0.15s ease !important; }
button[kind="primary"]:hover, button[kind="primaryFormSubmit"]:hover {
    background: linear-gradient(135deg, var(--padm-blue), var(--padm-navy)) !important;
    border-color: var(--padm-blue) !important; box-shadow: 0 5px 14px rgba(11,31,58,0.4) !important;
    transform: translateY(-1px); }
button[kind="secondary"] { border-radius: 10px !important; transition: all 0.15s ease !important; }
button[kind="secondary"]:hover { border-color: var(--padm-teal) !important; color: var(--padm-teal) !important;
    transform: translateY(-1px); }

div[data-testid="stMetric"] { background: #fff; border: 1px solid var(--padm-border); border-radius: 12px;
    padding: 0.6rem 0.9rem; box-shadow: 0 2px 8px rgba(10,30,60,0.05); }

div[data-testid="stExpander"] { border: 1px solid var(--padm-border) !important; border-radius: 12px !important;
    box-shadow: 0 2px 8px rgba(10,30,60,0.04); overflow: hidden; }

div[data-testid="stDataFrame"], div[data-testid="stDataEditor"] { border-radius: 12px; overflow: auto;
    box-shadow: 0 2px 10px rgba(10,30,60,0.06); border: 1px solid var(--padm-border); }

div[data-testid="stAlert"] { border-radius: 10px; }

div[data-testid="stMarkdownContainer"] h2 { color: var(--padm-navy); font-weight: 750; }
div[data-testid="stMarkdownContainer"] h3 { color: var(--padm-blue); font-weight: 700; }

::-webkit-scrollbar { width: 10px; height: 10px; }
::-webkit-scrollbar-track { background: transparent; }
::-webkit-scrollbar-thumb { background: #c3d1dc; border-radius: 999px; }
::-webkit-scrollbar-thumb:hover { background: var(--padm-teal); }
</style>
""", unsafe_allow_html=True)


def _brand_bar() -> None:
    steps = "".join(f'<span class="padm-step"><b>{i}</b>{label}</span>' for i, (label, _, _) in enumerate(TABS, start=1))
    st.markdown(
        f"""<div class="padm-brand">
            <h1>PADM Sign-Off Dashboard</h1>
            <div class="sub">Direct-mail credit-card campaign sign-off — replaces the manual Excel process.</div>
            <div class="padm-steps">{steps}</div>
        </div>""",
        unsafe_allow_html=True,
    )


def _landing(session) -> None:
    _brand_bar()
    st.info("Select or create a campaign below to unlock Signature Page, Create Segment, and the rest of the workflow.",
            icon=":material/arrow_forward:")
    campaign_creation.render(session)


def _authorized(session) -> bool:
    rows = session.sql(
        f"""
        SELECT COUNT(*) FROM {SCHEMA}.DM_PADM_DASHBOARD_ACCESS
        WHERE ACTIVE_FLAG = TRUE AND UPPER(EMAIL) = UPPER(CURRENT_USER())
        """
    ).collect()
    return rows[0][0] > 0


def main() -> None:
    session = get_active_session()
    if not _authorized(session):
        st.info("This dashboard is a work in progress and isn't available here yet.")
        return

    st.sidebar.checkbox("Debug mode", key="debug_mode",
                         help="Show full Python tracebacks alongside error messages, for diagnosing issues live.")
    # Disabled: running this unconditionally on every page load could open its own transaction in
    # the same rerun as an unrelated save action (e.g. Pre Signature Page's "Save tracking
    # fields"), and Snowflake can reject the second BEGIN while the first's COMMIT is still
    # finalizing on the same session -- confirmed live as the cause of a real save failure.
    # ui.maybe_check_acm_updates(session)
    campaign = ui.campaign_context(session)

    if campaign is None:
        _landing(session)
        return

    _brand_bar()
    tabs = st.tabs([f"{icon} {label}" for label, icon, _ in TABS])
    for tab, (label, _, module) in zip(tabs, TABS):
        with tab:
            module.render(session)


if __name__ == "__main__":
    main()
