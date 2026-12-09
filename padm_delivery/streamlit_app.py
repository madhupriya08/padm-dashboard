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

@keyframes padm-shimmer { 0% { background-position: 0% 50%; } 100% { background-position: 200% 50%; } }
@keyframes padm-pulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.55; } }

.padm-topbar { position: fixed; top: 0; left: 0; right: 0; height: 4px; z-index: 999999;
    background: linear-gradient(90deg, var(--padm-glow), var(--padm-teal), var(--padm-blue),
                var(--padm-navy), var(--padm-teal), var(--padm-glow));
    background-size: 200% 100%; animation: padm-shimmer 6s linear infinite; }

.padm-brand { position: relative; overflow: hidden; padding: 1.6rem 1.9rem; border-radius: 20px;
    margin-bottom: 1.1rem; margin-top: 0.3rem;
    background: linear-gradient(125deg, var(--padm-navy) 0%, var(--padm-blue) 50%, var(--padm-teal) 100%);
    box-shadow: 0 14px 38px rgba(10, 30, 60, 0.32), 0 1px 0 rgba(255,255,255,0.1) inset;
    border: 1px solid rgba(79,209,197,0.35);
    color: #fff; }
.padm-brand::before { content: ""; position: absolute; inset: 0; pointer-events: none;
    background: radial-gradient(circle at 85% -10%, rgba(79,209,197,0.4), transparent 55%),
                radial-gradient(circle at 100% 120%, rgba(255,255,255,0.12), transparent 50%); }
.padm-brand::after { content: ""; position: absolute; left: 0; right: 0; bottom: 0; height: 3px;
    background: linear-gradient(90deg, var(--padm-glow), transparent 70%); opacity: 0.8; }
.padm-brand-row { display: flex; align-items: center; justify-content: space-between; gap: 1rem;
    flex-wrap: wrap; position: relative; }
.padm-brand-title { display: flex; align-items: center; gap: 0.7rem; }
.padm-brand-icon { display: inline-flex; align-items: center; justify-content: center;
    width: 2.6rem; height: 2.6rem; border-radius: 12px; font-size: 1.35rem;
    background: rgba(255,255,255,0.14); border: 1px solid rgba(255,255,255,0.3);
    box-shadow: 0 0 0 1px rgba(79,209,197,0.25), 0 4px 14px rgba(0,0,0,0.18); }
.padm-brand h1 { margin: 0; font-size: 1.85rem; font-weight: 800; letter-spacing: 0.2px;
    background: linear-gradient(90deg, #ffffff 0%, #cdf7f1 60%, var(--padm-glow) 100%);
    -webkit-background-clip: text; background-clip: text; -webkit-text-fill-color: transparent;
    text-shadow: 0 1px 3px rgba(0,0,0,0.15); position: relative; }
.padm-brand .sub { opacity: 0.9; font-size: 0.95rem; margin-top: 0.3rem; position: relative; }
.padm-live-pill { display: inline-flex; align-items: center; gap: 0.4rem; font-size: 0.74rem;
    font-weight: 700; letter-spacing: 0.06em; text-transform: uppercase; color: #eafffb;
    background: rgba(79,209,197,0.16); border: 1px solid rgba(79,209,197,0.5);
    border-radius: 999px; padding: 0.3rem 0.75rem 0.3rem 0.6rem; white-space: nowrap; }
.padm-live-dot { width: 7px; height: 7px; border-radius: 50%; background: var(--padm-glow);
    box-shadow: 0 0 8px var(--padm-glow); animation: padm-pulse 1.6s ease-in-out infinite; }
.padm-steps { display: flex; flex-wrap: wrap; gap: 0.45rem; margin-top: 1.1rem; position: relative; }
.padm-step { background: rgba(255,255,255,0.10); border: 1px solid rgba(255,255,255,0.22);
    border-radius: 999px; padding: 0.35rem 0.85rem; font-size: 0.82rem; color: #fff;
    backdrop-filter: blur(6px); transition: all 0.15s ease; }
.padm-step:hover { background: rgba(255,255,255,0.24); border-color: var(--padm-glow);
    transform: translateY(-1px); box-shadow: 0 4px 12px rgba(0,0,0,0.18); }
.padm-step b { opacity: 0.65; margin-right: 0.35rem; color: var(--padm-glow); }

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

div[data-testid="stTabs"] div[role="tablist"] { gap: 0.2rem; border-bottom: 1px solid var(--padm-border); }
div[data-testid="stTabs"] button[role="tab"] { border-radius: 10px 10px 0 0; transition: all 0.15s ease;
    padding: 0.6rem 1rem; }
div[data-testid="stTabs"] button[role="tab"] p { font-weight: 650; font-size: 0.95rem; }
div[data-testid="stTabs"] button[role="tab"]:hover { background: rgba(14, 90, 122, 0.08); }
div[data-testid="stTabs"] button[role="tab"][aria-selected="true"] {
    border-bottom: 3px solid var(--padm-teal);
    background: linear-gradient(180deg, rgba(14,90,122,0.12), rgba(14,90,122,0.02));
    box-shadow: 0 -2px 10px rgba(14,90,122,0.12) inset; }
div[data-testid="stTabs"] button[role="tab"][aria-selected="true"] p {
    color: var(--padm-teal); font-weight: 750; }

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
        f"""<div class="padm-topbar"></div>
        <div class="padm-brand">
            <div class="padm-brand-row">
                <div class="padm-brand-title">
                    <span class="padm-brand-icon">✓</span>
                    <div>
                        <h1>PADM Sign-Off Dashboard</h1>
                        <div class="sub">Direct-mail credit-card campaign sign-off — replaces the manual Excel process.</div>
                    </div>
                </div>
                <span class="padm-live-pill"><span class="padm-live-dot"></span>Live &mdash; Snowflake</span>
            </div>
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
