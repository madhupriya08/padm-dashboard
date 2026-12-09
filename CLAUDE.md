# PADM Sign-Off Dashboard — Project Brief

Read this file first, in any new session. It is the single source of truth for what this project
is, what's actually built and decided, what's deliberately deferred, and how to work on it safely.
Written 2026-11-30, after the engagement's current working state: 8 tabs live, all 8 stored
procedures converted to direct Python/SQL, `repository.py` split into a per-domain package.

## 1. What this is

PADM replaces CreditOne Bank's manual Excel "Signature Page" sign-off process for monthly
direct-mail credit-card acquisition campaigns with a governed, auditable Streamlit-in-Snowflake
app. One campaign (Main or Remail, same reporting month) moves through discovery → segment
allocation → assumptions → calculation → sign-off, with every write versioned and audited.

- **Owner**: Priya (GitHub `madhupriya08`).
- **Repo**: `madhupriya08/padm-dashboard`. **Work only on branch `priya/sleepy-shannon-o0vosk`** —
  push there, nowhere else, unless explicitly told otherwise.
- **The real delivery is `padm_delivery/`.** Nothing outside it matters; an earlier abandoned
  prototype (`dashboard_build/`) and a stale AI handoff note were removed from this repo entirely
  (still in git history if ever needed, but don't go looking there for current truth).
- **Deployment**: a classic, warehouse-backed Streamlit-in-Snowflake app — **not** a CLI-managed
  "Project" (one built from `snowflake.yml`/`requirements.txt`/`pyproject.toml`). That distinction
  matters: a Project needs outbound network access to pip-install packages, which this account
  doesn't have, and fails with an External Access Integration error. Packages (`pandas`,
  `openpyxl`) come from Snowflake's Anaconda channel via the Streamlit app editor's own Packages
  UI, not a requirements file.
- **Database**: `DB_RISK.RISK_SBX`. Source campaign/mail-file data: `CSTONE_BIZ.REFERENCE`
  (ACM tables, read-only to this app).

## 2. Where the rest of the truth lives (read these before guessing)

- **`padm_delivery/docs/PADM_ARCHITECTURE_REFERENCE.md`** — every table's DDL (or the `GET_DDL`
  query to pull it, for tables created directly in Snowsight with no DDL in this repo), what every
  view actually computes and where its values come from, a full data-flow narrative, and Mermaid
  ER diagrams. The technical deep-dive; this file doesn't repeat it.
- **`padm_delivery/docs/PADM_FUNCTION_FLOW_REFERENCE.md`** — one level more granular than the
  architecture reference: every function in every `padm/repository/*.py` file, its exact
  reads/writes (by table/view name) and every real call site, plus an 8-step, function-call-by-
  function-call walkthrough of the entire campaign lifecycle with transaction/`IS_CURRENT`
  mechanics spelled out at each step. Read this to trace exactly what happens, in what order, for
  any given user action.
- **`padm_delivery/docs/SOURCE_OF_TRUTH_REQUIREMENTS.md`** — the original sign-off proposal's
  requirements, extracted with page/section citations back to the real PDF. The business
  requirements source; when it conflicts with anything else, it wins (per the user's own stated
  priority), except where this file notes a requirement has since been explicitly overridden by
  the user's own later decision.
- **Claude Doc "PADM Dashboard — Functional Specification"**
  (https://claude.ai/artifact/EYMdLmed3ceKpaKrQUxuc4) — the business-facing living spec: tab
  descriptions, campaign/status model, calculation chain, access control, and (section 7/8) open
  business decisions vs. future scope. Kept current; read it for the user-facing framing of
  anything in this file.
- **`padm_delivery/sql/README.md`** — exact deploy order and re-run safety for every SQL file.
- **`padm_delivery/README.md`** — deploy-from-scratch steps (SQL order, Streamlit app creation,
  packages, access control).

## 3. Actual decided scope — what's really built, by tab

1. **Campaign** (`campaign_creation.py` — file name unchanged, tab label is just "Campaign").
   Discover/create Main+Remail together for a reporting month, Activate (snapshot ACM), status
   workflow (Start/Save working version), and **Reprocess** — new this session: when ACM data
   changes after a campaign is already activated (any status, including APPROVED), Reprocess pulls
   in the fresh snapshot, carries forward segment allocations and Pre Signature Page quantities by
   `OFFER_RESERVATION_CODE` (not `CAMPAIGN_OFFER_ID`, which isn't stable across snapshots), and
   resets STATUS to DRAFT. This is the answer to "can an approved campaign ever be reopened" — yes.
2. **Pre Signature Page**. Independent month/year picker (defaults to the active campaign's
   month). Main, Remail, and Multiple Account (whichever exist for the month) show as **one
   combined table** — reversed again this session, per the user's own spec workbook, from the
   previous two-separate-tables design; a Campaign Type column identifies each row now that
   they're no longer visually split. 3 editable fields (Volume, Quantity, Owner/Approver; Quantity
   is one combined box, `%` suffix vs. plain number/K/MM). Carries forward from the prior month's
   matching offer until saved. Shows the ACM-change warning + pointer to Reprocess, a "last saved
   by/at" line, and a change-audit expander (saves + automatic ACM-refresh events).
3. **Signature Page**. Live, read-only view in the Matrix Creation Tool's column order — **except
   CPP**, which is a manual input entered directly on this page per segment (the sign-off
   proposal's own words: "CPP: Manual input in signature page"), saved via
   `repository.save_segment_cpp_override()`. Falls back to the calculated value until set.
4. **Create Segment**. Build/reuse shared segments (shared master, not per-campaign), allocate
   offers. MLA stays a configurable segment-creation field (confirmed — proposal requires it; an
   earlier, unexecuted note about removing it does not apply).
5. **Assumptions and CDE Upload** (renamed from "Campaign Assumptions" this session).
   **Unit Cost is the only campaign-level assumption** — confirmed and built this session. CPP,
   NBR, Unwind Rate are segment-level only (`DM_PADM_ASSUMPTION_DEFINITION.CAMPAIGN_COLUMN` is
   `NULL` for those three). **CDE Upload is no longer a placeholder** — this session built the
   real dynamic multi-sheet uploader (`padm/repository/cde_bulk.py`, rendered by
   `padm/tabs/cde_bulk_upload.py`, called from this tab). It reads one raw workbook, classifies
   each sheet as DATA / MATRIX / IGNORED **by content, not by name or a fixed parser profile**
   (a sheet with Score + Times Mailed + a count column is DATA; a sheet with a Matrix Key column
   plus a tab/sheet-reference column is MATRIX), stages every row into the 9
   `DM_PADM_CDE_*`/`DM_PADM_SEGMENT_CDE_VALUE` objects (`sql/cde_dynamic_upload_objects.sql`),
   matches each Matrix row's tab reference to an uploaded DATA sheet (exact match, then unique
   prefix), resolves routes against the campaign's current Main/Remail segments via
   `DM_PADM_SEGMENT_1.CDE_MATRIX_KEY` (Multiple Account is excluded — no route/value is produced
   for it), and only allows Activate once every eligible segment is routed and zero rows were
   rejected. This is a *different* feature from the single-segment CDE upload/selection-percentage
   grid on the **Segment Viewer** tab (item 7 below, `repository/cde_selection.py`) — don't confuse
   the two. **Bridged this session**: `VW_PADM_CDE_GRID_CURRENT` (feeds `ensure_working_grid` →
   the Selection % grid → `VW_PADM_SEGMENT_CALCULATION_CURRENT`) now prefers the dynamic CDE
   Upload's `DM_PADM_SEGMENT_CDE_VALUE` per campaign+segment (casting its free-text `TIER_VALUE` to
   a number — a non-numeric tier, e.g. from a future non-TRM10 model, is left out rather than
   guessed), falling back to the old single-segment CSV upload only for a segment the dynamic
   upload hasn't usably covered. `create_segment()`/`discover_segments()` also now auto-assign
   `CDE_MATRIX_KEY` at creation (same formula as the original one-time backfill) so a segment made
   through the app is always routable in CDE Upload, not just the ones that existed when that
   backfill ran. **Still a real gap**: the actual production workbook still isn't fully in hand
   (per the spec's own "CDE Inputs Needed" tab, only a partial reference file exists) — the pipeline
   and its downstream grid are now wired end to end, but haven't been exercised against a complete
   real workbook yet.
6. **Population Description** — built, unchanged this session; deferred for further work (see
   Future Scope) but currently functional as originally specified.
7. **Segment Viewer** — this is where segment-level CPP/NBR/Unwind Rate/other overrides and the
   single-segment CDE upload/selection % are entered; **also now shows the new dynamic-upload CDE
   values** (Score Band/Times Mailed/Response Model Tier/CRS/Volume/CDE Version/Source, read-only,
   from `repository.segment_cde_values()`) alongside the existing Selection Grid uploader — see
   item 5 above for why these two CDE sources aren't bridged yet. Otherwise deferred for further
   work right now — NBR and Unwind Rate still have no real entry point for a brand-new campaign
   until this tab is next worked on (an accepted, known consequence, not a bug).
8. **Signature Page 2**. Run Calculation → Generate (immutable snapshot) → Approve/Reject. Reject
   always bounces straight back to DRAFT — REJECTED is never a resting `STATUS` value, only a
   workflow-event label.

**Status model**: `NEW → DRAFT → IN_PROGRESS → PENDING_APPROVAL → APPROVED`, with `REJECTED`
bouncing PENDING_APPROVAL back to DRAFT, and Reprocess able to bounce **any** status (APPROVED
included) back to DRAFT when ACM data changes. `APPROVED` is hard read-only everywhere except
Reprocess.

**Daily ACM-change check**: flags `SOURCE_CHANGE_PENDING_FLAG` at 7am America/Los_Angeles for any
activated campaign (any status). Built two ways, same MERGE logic: a Snowflake Task
(`sql/acm_update_check.sql`) or a standalone Python script for an external scheduler
(`scripts/check_acm_updates.py`), because this organization can't deploy stored procedures/Tasks
to prod. **Which one actually runs in production is still an open infrastructure decision** (needs
an `EXECUTE TASK` grant from an `ACCOUNTADMIN`, or a confirmed external scheduler/runner) — the
check logic itself is fully built either way.

## 4. Architecture — how the code is laid out

```
streamlit_app.py         entry point: tab list, access check, branding
padm/
  db.py                  the ONLY file that talks to Snowflake directly (SCHEMA, df(), exec_sql(),
                          transaction(), ProcedureError; call_proc() still exists but nothing calls it)
  repository/             all SQL reads/writes, split by domain (package, not one file, as of this session):
    _shared.py              cross-domain helpers only (value-list builder, APPROVED write-guard, audit writer)
    campaign.py             Campaign tab: discover/activate/reprocess/transition
    pre_signature.py        Pre Signature Page
    calculation.py          Signature Page / Signature Page 2 (live view, run+generate)
    assumptions.py          campaign/segment assumptions, Signature Page's CPP editor
    segment.py              Create Segment + segment master data
    cde_selection.py        Segment Viewer: single-segment CDE upload, selection-percentage grid
    cde_bulk.py              dynamic multi-sheet CDE Upload: parse/stage/route/activate pipeline
    __init__.py             re-exports everything — every call site still does `repository.<name>(...)` unchanged
  ui.py                   shared widgets: header bar, status/type badges, formatting, segment coloring
  validation.py, formulas.py, exports.py
  tabs/                   one thin file per tab — UI only, calls repository.*/ui.*, no inline SQL
sql/                      13 numbered deploy files (run order in sql/README.md) + drop_unused_procedures.sql (optional)
scripts/check_acm_updates.py   Task-free alternative to sql/acm_update_check.sql
docs/                     PADM_ARCHITECTURE_REFERENCE.md, SOURCE_OF_TRUTH_REQUIREMENTS.md, data dictionary/lineage xlsx
```

**Design patterns that recur everywhere** — understand these once, they explain most of the code:
- **Versioning**: every working-state table carries `IS_CURRENT`, a row version, a mandatory
  `CHANGE_REASON`, and created/updated-by/timestamp. A save never overwrites — it inserts a new
  row and flips the current flag. Nothing is ever hard-deleted from history.
- **Audit trail**: `DM_PADM_CHANGE_EVENT` (data changes, before/after JSON) and
  `DM_PADM_WORKFLOW_EVENT` (status transitions) are written via `_change_event()` /
  inline inserts — every write path does this, not just some.
- **No stored procedures.** All 8 that used to exist were converted to direct Python/SQL this
  session (the organization can't deploy stored procedures/Tasks to prod — this is a hard
  constraint, not a style preference). `grep -rn 'call_proc(' padm/repository/` returns nothing.
  Any new write logic should be direct SQL in the matching `repository/<domain>.py`, wrapped in
  `with transaction(session):`, never a new stored procedure.
- **Access control**: `DM_PADM_DASHBOARD_ACCESS` table, checked against `CURRENT_USER()` (which
  resolves to the person's email on this account) — not Snowflake role grants.

## 5. Future scope — deliberately deferred, not built yet (don't mistake these for bugs)

- **Population Description** and **Segment Viewer** — functional as originally built, but not
  being actively worked on right now; revisit later.
- **Bulk, multi-sheet CDE upload** — built this session (see section 3, item 5). What's still
  outstanding: (1) a complete real production workbook to test full end-to-end activation against
  (today's reference file only covers a subset of the ~8 expected data sheets, per the spec's own
  "CDE Inputs Needed" tab); (2) confirmation of which data sheets are mandatory every month; (3)
  whether CDE replacement should be month-atomic or campaign-specific (the build defaults to
  campaign-specific, since that's what `CAMPAIGN_ID` scoping on `DM_PADM_SEGMENT_CDE_VALUE` gives —
  flag this default to the user rather than assuming it's right); (4) a maximum workbook size/row
  count for the Streamlit upload widget (not yet set — no limit enforced). None of these block the
  pipeline working for a well-formed workbook; they're open items for whoever is asked to validate
  it against production data next.
- **Segment identity redesign** — widen the natural key beyond today's 4 fields (Source Bureau,
  Score Type, Score Min, Score Max) to include a free-form field, and make every segment field
  mandatory except Annual Fee. Confirmed future scope, explicitly not urgent.
- **Underwriting Flag automation** — **reverses the earlier "manual process, don't automate"
  decision**: the user has now explicitly asked for it (2026-12-08). Lookup grain (from the user's
  own design notes): `PROGRAM_PREFIX` (`LEFT(PROGRAM_CODE, 4)`) + `SEGMENT_NAME` (normalized ACM
  segment) + `VANTAGE_RANGE` (banded from `CREDIT_BUREAU_SCORE`) + `CRS_POST_SCREEN`
  (`RIGHT(CRS_SCORE, 4)`). Decision logic: program prefix absent from the key → blank; offer
  description contains "5000" → flag `A` (checked ahead of/instead of the full match); full 4-key
  match → the governed flag; no full match → blank; Multiple Account → always `N/A`. One governed
  lookup feeds all three surfaces (Pre-Signature UF, Signature Page UF, Excel export UF) — not
  separate logic per page. Replaces the straight ACM passthrough (`O.UNDERWRITING_FLAG` in
  `sql/views_campaign_offer_and_acm_source.sql` and `sql/views_signature_page.sql`).
  **Blocked**: still needs (1) the `VANTAGE_RANGE` banding rule (what score bands) and (2) the
  ~800 rows of `PROGRAM_PREFIX + SEGMENT_NAME + VANTAGE_RANGE + CRS_POST_SCREEN → FLAG` data, as a
  real export/unload or pasted text, not transcribed from a screenshot (exact alphanumeric codes
  are too easy to misread by OCR) — don't build the lookup against guessed data.
- Two proposal details were cut off in the original scanned document and are still unconfirmed:
  the "Group offers based on" grouping key (Create Campaign), and the full "Manual inserts" list
  (only "CPP" was visible before the scan ran out).

## 6. Open business decisions (not technical — don't guess these into the schema)

Campaign Type (Primary/Remail) derivation logic, the 105 Report as a data source, final
segmentation rules, Finance Extract requirements, the final role/permission matrix, performance
SLAs, change-highlighting methodology, and the two-schema (Working/read-only Archive) architecture
— all still open per the sign-off proposal's own "Open Items" table. See the Functional
Specification doc, section 7, for current status on each.

## 7. Working conventions for whoever (human or AI) picks this up next

- `python3 -m py_compile` every touched `.py` file before committing — every commit in this
  engagement's history does this.
- Commit and push incrementally, not in one giant unreviewed batch; one logical change per commit,
  with a message explaining *why*, not just *what*.
- No live Snowflake access from this session — anything that needs confirming against the real
  database (a column that may not exist, whether a procedure is truly unused, live row counts) gets
  handed to the user as an exact query to run, never guessed.
- When something in the sign-off proposal conflicts with existing code or an earlier note, say so
  explicitly and ask rather than silently picking one — this has come up more than once (MLA,
  CPP's location, Underwriting Flag) and guessing wrong wastes a round trip.
- Never introduce a new stored procedure or Snowflake Task as the primary mechanism for new write
  logic — direct Python/SQL in `repository/`, per the constraint in section 4.
