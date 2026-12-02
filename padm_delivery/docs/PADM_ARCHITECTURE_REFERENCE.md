# PADM — Architecture Reference

Every table this app touches, what each view actually computes, how data moves from a raw ACM
offer through to a signed-off Signature Page, and entity-relationship diagrams for the whole
schema. Written so you can hold your own in a technical conversation about this system — not just
operate the dashboard.

**Scope note on "tables we created":** this delivery's `sql/` folder (13 files, run order in
`sql/README.md`) adds new tables, new columns on existing tables, and new views/tasks. It does
**not** contain the original `CREATE TABLE` for most of the core campaign/segment/calculation
tables — those existed in Snowflake before this engagement, built directly in Snowsight. For every
such table below, you'll see a **"Live-only"** flag and the exact query to pull its real,
authoritative DDL. Don't treat the "columns observed in code" list for those tables as a confirmed
full schema — it's only the columns this codebase happens to read or write.

---

## 1. How the SQL folder fits together

| # | File | Creates |
|---|------|---------|
| 1 | `cleanup.sql` | Drops dead legacy NRR/Unwind tables; migrates old STATUS values to the current vocabulary |
| 2 | `schema_alters.sql` | New columns on several existing tables (see each table's section below) |
| 3 | `reference_and_lookup_tables.sql` | `DM_PADM_ASSUMPTION_DEFINITION`, `DM_PADM_PROSPECT_TYPE_RULE`, `DM_PADM_DASHBOARD_ACCESS`, `DM_PADM_MAILFILE_CELL` |
| 4 | `views_assumptions.sql` | `VW_PADM_CAMPAIGN_ASSUMPTION_CURRENT`, `VW_PADM_SEGMENT_ASSUMPTION_CURRENT`, `VW_PADM_EFFECTIVE_ASSUMPTION` |
| 5 | `views_campaign_offer_and_acm_source.sql` | `VW_PADM_CAMPAIGN_OFFER_CURRENT`, `VW_PADM_CDE_GRID_CURRENT`, `VW_PADM_SELECTION_CURRENT`, `VW_PADM_ACM_CAMPAIGN_CANDIDATE`, `VW_PADM_ACM_OFFER_SOURCE` |
| 6 | `ems_rate_table_and_segment_calculation_view.sql` | `DM_PADM_EMS_RATE_VERSION`, `VW_PADM_SEGMENT_CALCULATION_CURRENT` |
| 7 | `views_signature_page.sql` | `VW_PADM_SIGNATURE_PAGE_ALL`, `VW_PADM_SIGNATURE_PAGE_LIVE`, `VW_PADM_SEGMENT_DROPDOWN_60D` |
| 8 | `procedures.sql` | All 8 stored procedures (4 converted to direct Python/SQL already — see §5) |
| 9 | `segment_source_candidate_view.sql` | `VW_PADM_SEGMENT_SOURCE_CANDIDATE` |
| 10 | `fixes.sql` (run once) | Seeds `DM_PADM_SEGMENT_1` + links every campaign to every segment |
| 11 | `pre_signature_detail_table.sql` | `DM_PADM_PRE_SIGNATURE_DETAIL` |
| 12 | `dashboard_access.sql` (run once) | Seeds who can open the app |
| 13 | `segment_and_assumption_history.sql` (run once) | 2026 historical backfill |
| 14 | `acm_update_check.sql` | `TASK_PADM_CHECK_ACM_UPDATES` (daily 7am ACM-change check) |

Outside `sql/`: `scripts/check_acm_updates.py` is a Snowflake-Task-free equivalent of file 14, for an
org that can't deploy Tasks to prod — same MERGE, run by an external scheduler instead.

---

## 2. Tables, by cluster

### 2a. Campaign / offer / versioning

**`DM_PADM_CAMPAIGN_1`** — 🔴 Live-only. `SELECT GET_DDL('TABLE', 'DB_RISK.RISK_SBX.DM_PADM_CAMPAIGN_1');`
One row per campaign (one Main or one Remail campaign for one reporting month). Columns observed in
code: `CAMPAIGN_ID` (PK), `SOURCE_CAMPAIGN_IDENTIFICATION_CODE`, `CAMPAIGN_YEAR`, `CAMPAIGN_MONTH`,
`REPORTING_MONTH`, `CAMPAIGN_SEQUENCE`, `CAMPAIGN_TYPE` (`MAIN`/`REMAIL`), `CAMPAIGN_DISPLAY_NAME`,
`SOURCE_MIN_MAIL_DATE`, `SOURCE_MAX_MAIL_DATE`, `STATUS` (`NEW`/`DRAFT`/`IN_PROGRESS`/
`PENDING_APPROVAL`/`APPROVED`; `REJECTED` is logged in workflow history but never actually persists
here — rejecting bounces straight back to `DRAFT`), `ACTIVE_FLAG`, `SOURCE_CHANGE_PENDING_FLAG`,
`CURRENT_SOURCE_VERSION_NUMBER`, `CURRENT_WORKING_VERSION_NUMBER`, `ROW_VERSION`, `UPDATED_BY`,
`UPDATED_TS`, and `SOURCE_LAST_MODIFIED_CHECKED` (added by `schema_alters.sql` — the watermark the
daily 7am ACM check compares against).

**`DM_PADM_CAMPAIGN_SOURCE_VERSION`** — 🔴 Live-only. One row per *snapshot* of ACM data taken for a
campaign (the first Activate, or any later Reprocess). `IS_CURRENT = TRUE` marks the one currently
in effect; older rows stay as history, never deleted. Columns: `CAMPAIGN_SOURCE_VERSION_ID` (PK),
`CAMPAIGN_ID` (FK), `SOURCE_VERSION_NUMBER`, `SOURCE_HASH`, `SOURCE_ROW_COUNT`,
`SOURCE_MIN_MAIL_DATE`, `SOURCE_MAX_MAIL_DATE`, `LOAD_BATCH_ID`, `IS_CURRENT`, `CHANGE_SUMMARY`.

**`DM_PADM_CAMPAIGN_SOURCE_COMPONENT`** — 🔴 Live-only. One row per distinct ACM "component" (a
campaign-group/mail-date combination) inside one source version — a campaign's ACM data can span
several of these. Columns: `CAMPAIGN_SOURCE_COMPONENT_ID` (PK), `CAMPAIGN_SOURCE_VERSION_ID` (FK),
`CAMPAIGN_ID` (FK), plus the `SOURCE_CAMPAIGN_*`/`SOURCE_GROUP_*`/`SOURCE_LETTER_EXPIRE_DATE`/
`SOURCE_OFFER_COUNT` fields carried straight from ACM.

**`DM_PADM_CAMPAIGN_OFFER`** — 🔴 Live-only (plus `CREDIT_BUREAU_MODEL`/`CREDIT_BUREAU_SCORE` added
by `views_campaign_offer_and_acm_source.sql`). One row per ACM offer *as snapshotted into one
source version* — the same real-world offer gets a **brand-new row with a new
`CAMPAIGN_OFFER_ID`** every time the campaign is reprocessed (this is why `previous_pre_signature_detail()`
and Reprocess's carry-forward logic match rows by `OFFER_RESERVATION_CODE`, not `CAMPAIGN_OFFER_ID` —
that ID is not stable across snapshots). `IS_CURRENT = TRUE` marks the current snapshot's rows.
Columns (from the INSERT in `repository/campaign.py`'s `_insert_source_snapshot()`, mirroring the original
`SP_PADM_ACTIVATE_CAMPAIGN`): `CAMPAIGN_OFFER_ID` (PK), `CAMPAIGN_SOURCE_VERSION_ID` (FK),
`CAMPAIGN_ID` (FK), `CAMPAIGN_SOURCE_COMPONENT_ID` (FK), `OFFER_RESERVATION_CODE` (the stable
natural key across snapshots), `PROGRAM_CODE`, `PROGRAM_VERSION_NUMBER`, `PROGRAM_MATCH_STATUS`,
`MATCHED_PROGRAM_VERSION_NUMBER`, `SOURCE_CAMPAIGN_CODE/NAME/DESCRIPTION`, `SOURCE_MAIL_DATE`,
`OFFER_DESCRIPTION`, `OFFER_SEGMENT_NAME`, `TEST_TYPE`, `SOURCE_CPP`, `PROMO_CODE`,
`APPROVAL_CODE`, `UNDERWRITING_FLAG`, `PROSPECT_TYPE`, `PRINT_VENDOR_ID`, `CRS_SCORE`,
`CREDIT_BUREAU_MODEL`, `CREDIT_BUREAU_SCORE`, `OFFER_STATUS`, `SOURCE_RECORD_ID`,
`SOURCE_ROW_HASH`, `IS_CURRENT`.

**`DM_PADM_CAMPAIGN_OFFER_PROFILE`** — 🔴 Live-only. One row per offer per snapshot holding the
ANNUAL_FEE/NETWORK and the Times-Mailed-bucket history pulled from ACM at snapshot time. Columns:
`CAMPAIGN_OFFER_PROFILE_ID` (PK), `CAMPAIGN_ID` (FK), `CAMPAIGN_OFFER_ID` (FK),
`PROFILE_VERSION_NUMBER`, `PROFILE_SOURCE_TYPE`, `ANNUAL_FEE`, `NETWORK`, `IS_CURRENT`, plus
(observed via `VW_PADM_SIGNATURE_PAGE_ALL`'s read) `ACTUAL_MAIL_QUANTITY`, `REPORT_105_VOLUME`,
`MKU_VOLUME`, `TIMES_MAILED_0..9_PLUS_COUNT`, `AVAILABLE_TIERS`.

### 2b. Segment / allocation / assumption

**`DM_PADM_SEGMENT_1`** — 🔴 Live-only base table, several columns added by `schema_alters.sql`:
`CREDIT_BUREAU_MODEL`, `CREDIT_BUREAU_SCORE`, `CRS_MODEL`, `CRS_SCORE`, `TIMES_MAILED_FILTER`
(ARRAY), `FREE_FORM_NOTE`, `TIER_MODEL` (default `'TRM10'`), and `SEGMENT_KEY` (a single-column
materialization of the natural key, with a `UNIQUE ... ENABLE NOVALIDATE` constraint — Snowflake
won't actually block a duplicate insert even with this constraint, so `repository.find_segment()`/
`create_segment()` still does the real duplicate check in application code). One row per **governed
segment definition**, shared across every campaign that uses it (not per-campaign) — this is the
whole point of the segment model: define once, reuse everywhere. Natural key (also a widened
`UNIQUE` constraint): `SOURCE_NAME, SCORE_TYPE, SCORE_MIN, SCORE_MAX, PROSPECT_SEGMENT_TYPE,
ANNUAL_FEE, NETWORK, MLA_FLAG, RESPONSE_MODEL_TYPE, RISK_SCORE_TYPE`. Other known columns:
`SEGMENT_ID` (PK), `SEGMENT_NAME`, `MAIL_REMAIL`, `ACTIVE_FLAG`, `VALID_FROM`, `ROW_VERSION`.

**`DM_PADM_CAMPAIGN_SEGMENT_1`** — 🔴 Live-only, `ROW_VERSION` and `CAMPAIGN_SEGMENT_KEY` added by
`schema_alters.sql`. The **junction table** that links one governed segment to one campaign — "this
campaign's working copy of this shared segment." Intentionally versioned (the same campaign+segment
pair legitimately repeats across history, so no uniqueness constraint here, unlike `DM_PADM_SEGMENT_1`).
Columns: `CAMPAIGN_SEGMENT_ID` (PK), `CAMPAIGN_ID` (FK), `SEGMENT_ID` (FK), `CAMPAIGN_SEGMENT_KEY`,
`WORKING_VERSION_NUMBER`, `SEGMENT_STATUS`, `INITIALIZATION_METHOD`, `IS_CURRENT`, `CHANGE_REASON`,
`ROW_VERSION`.

**`DM_PADM_OFFER_SEGMENT_ALLOCATION`** — 🔴 Live-only, `ROW_VERSION` added by `schema_alters.sql`.
Which offers belong to which segment, for a campaign — an offer can legitimately be allocated to
**more than one** segment (one row per offer-segment pair). Soft-versioned: a retired allocation
gets `IS_CURRENT = FALSE` + `VALID_TO_TS` set, a new one is inserted, never deleted. Columns:
`OFFER_SEGMENT_ALLOCATION_ID` (PK), `CAMPAIGN_ID` (FK), `CAMPAIGN_OFFER_ID` (FK), `SEGMENT_ID` (FK),
`WORKING_VERSION_NUMBER`, `POPULATION_DESCRIPTION`, `ALLOCATION_STATUS`, `INITIALIZATION_METHOD`,
`IS_CURRENT`, `CHANGE_REASON`, `ROW_VERSION`, `VALID_TO_TS`, `UPDATED_BY`, `UPDATED_TS`.

**`DM_PADM_CAMPAIGN_ASSUMPTION_VERSION`** — 🔴 Live-only base, `NBR`, `UNWIND_RATE`, `ROW_VERSION`,
`UPDATED_BY`, `UPDATED_TS` added by `schema_alters.sql`. Versioned campaign-level assumption values.
**As of today, only `UNIT_COST` is ever set here from the app** — `CPP`/`NBR`/`UNWIND_RATE` are
segment-level only (see `DM_PADM_ASSUMPTION_DEFINITION` below) and are left `NULL` by new saves,
though old rows may still carry historical values. Columns: `CAMPAIGN_ASSUMPTION_VERSION_ID` (PK),
`CAMPAIGN_ID` (FK), `VERSION_NUMBER`, `CPP`, `UNIT_COST`, `NBR`, `UNWIND_RATE`, `RATE_ADJUSTMENT`,
`SEASONALITY_REDUCTION`, `UNWIND_RATE_ADJUSTMENT`, `IS_CURRENT`, `EFFECTIVE_TO_TS`, `CHANGE_REASON`,
`ROW_VERSION`, `UPDATED_BY`, `UPDATED_TS`.

**`DM_PADM_SEGMENT_ASSUMPTION_VERSION`** — 🔴 Live-only base, `NBR_OVERRIDE`, `UNWIND_RATE_OVERRIDE`,
`ROW_VERSION`, `UPDATED_BY`, `UPDATED_TS` added by `schema_alters.sql`. Versioned **per-segment
override** of any assumption — segment value wins over the campaign-level one if set
(`VW_PADM_EFFECTIVE_ASSUMPTION` is where that fallback actually happens). Two different save paths
write here today: Segment Viewer's full form (`save_segment_assumption()`, replaces every field) and
Signature Page's CPP-only editor (`save_segment_cpp_override()`, touches only `CPP_OVERRIDE`,
carries every other field forward unchanged). Columns: `SEGMENT_ASSUMPTION_VERSION_ID` (PK),
`CAMPAIGN_ID` (FK), `SEGMENT_ID` (FK), `VERSION_NUMBER`, `CPP_OVERRIDE`, `UNIT_COST_OVERRIDE`,
`NBR_OVERRIDE`, `UNWIND_RATE_OVERRIDE`, `RATE_ADJUSTMENT_OVERRIDE`,
`SEASONALITY_REDUCTION_OVERRIDE`, `UNWIND_RATE_ADJUSTMENT_OVERRIDE`, `IS_CURRENT`,
`EFFECTIVE_TO_TS`, `CHANGE_REASON`, `ROW_VERSION`, `UPDATED_BY`, `UPDATED_TS`.

**`DM_PADM_ASSUMPTION_DEFINITION`** — 🟢 Repo-known (`reference_and_lookup_tables.sql`). The
metadata catalog that drives both assumption forms — not campaign/segment data itself, a lookup of
*which fields exist and where they're entered*. Columns: `ASSUMPTION_CODE` (PK, e.g. `'CPP'`),
`ASSUMPTION_LABEL`, `DATA_TYPE`, `DISPLAY_UNIT`, `DECIMALS`, `MIN_VALUE`, `MAX_VALUE`,
`ALLOW_NEGATIVE`, `ASSUMPTION_LEVEL` (`'CAMPAIGN_SEGMENT'` or `'SEGMENT'`), `CAMPAIGN_COLUMN`
(non-null only for Unit Cost — this single column is what makes Campaign Assumptions' form show
*only* Unit Cost), `SEGMENT_COLUMN`, `ENTERED_ON`, `DISPLAY_SEQUENCE`, `ACTIVE_FLAG`. Seeded with 7
rows: `CPP`, `UNIT_COST`, `NBR`, `UNWIND_RATE`, `UNWIND_RATE_ADJUSTMENT`, `RATE_ADJUSTMENT`,
`SEASONALITY_REDUCTION`.

**`DM_PADM_PROSPECT_TYPE_RULE`** — 🟢 Repo-known (`reference_and_lookup_tables.sql`). Maps an ACM
segment name to `PROSPECTING` vs `RETARGETING` — this is what `VW_PADM_SIGNATURE_PAGE_LIVE`'s
`PROSPECT_TYPE` column is actually derived from now (fixed today — it used to pass through ACM's own
unrelated raw column). Columns: `ACM_SEGMENT_NAME` (PK), `PROSPECT_TYPE`, `VALID_FROM`, `VALID_TO`,
`ACTIVE_FLAG`. Seeded with 9 named `RETARGETING` segments + a `'*'` catch-all for `PROSPECTING`.

**`DM_PADM_POPULATION_GROUP_RULE`** — 🔴 Live-only, not written anywhere in this codebase, only read
(by `VW_PADM_SIGNATURE_PAGE_ALL`'s `SEGMENT_GROUP` CTE, joined on `SOURCE_NAME`/`SCORE_TYPE`/score
range/`PROSPECT_SEGMENT_TYPE`). Appears to label a segment with a human-readable population group
when no manual `POPULATION_DESCRIPTION` has been set on the allocation.

**`DM_PADM_SCORE_RANGE_RULE_1`** — 🔴 Live-only, read (never written) by
`VW_PADM_SEGMENT_SOURCE_CANDIDATE` and the 2026 historical backfill — maps a raw bureau score to a
named score-range code/band (`SCORE_TYPE`, `SCORE_MIN`, `SCORE_MAX`, `SCORE_RANGE_CODE`,
`DISPLAY_SEQUENCE`, `ACTIVE_FLAG` observed).

**`DM_PADM_EMS_RATE_VERSION`** — 🟢 Repo-known (`ems_rate_table_and_segment_calculation_view.sql`).
Versioned EMS (something-reduction) rate, with three fallback grains baked into the same table —
exact cell (campaign+segment+tier+bucket), segment-level default (segment set, tier/bucket `NULL`),
campaign-level default (segment also `NULL`). `VW_PADM_SEGMENT_CALCULATION_CURRENT` walks all three
via three separate joins and falls back to a hardcoded 5% if none exist at all (`'POC_BLANKET_5_PCT'`).

### 2c. CDE / selection / calculation

**`DM_PADM_CDE_LOAD_BATCH`** — 🔴 Live-only. One row per uploaded CDE file version for one
(campaign, segment); `ACTIVE_FLAG` marks the one currently in effect. Columns: `CDE_LOAD_BATCH_ID`
(PK), `CAMPAIGN_ID` (FK), `SEGMENT_ID` (FK), `VERSION_NUMBER`, `SOURCE_FILE_NAME`,
`SOURCE_FILE_HASH`, `LOAD_STATUS`, `VALIDATION_STATUS`, `ACTIVE_FLAG`, `SOURCE_ROW_COUNT`,
`LOADED_ROW_COUNT`, `REJECTED_ROW_COUNT`, `SOURCE_TOTAL_VOLUME`, `CHANGE_REASON`, `VALIDATED_BY`,
`VALIDATED_TS`, `ACTIVATED_BY`, `ACTIVATED_TS`.

**`DM_PADM_CDE_DETAIL`** — 🔴 Live-only. One row per (tier, times-mailed-bucket) cell inside one load
batch. Columns: `CDE_DETAIL_ID` (PK), `CDE_LOAD_BATCH_ID` (FK), `CAMPAIGN_ID` (FK), `SEGMENT_ID`
(FK), `VANTAGE_SCORE_BAND`, `TIMES_MAILED_BUCKET`, `TRM10_TIER`, `DISTINCT_EPIN_COUNT`,
`SOURCE_ROW_NUMBER`.

**`DM_PADM_SELECTION_WORKING`** — 🔴 Live-only. The *live, editable* selection-percentage grid
(Response Model Tier × Times Mailed Bucket) a user is actively adjusting, before saving. Columns:
`CAMPAIGN_ID`, `SEGMENT_ID`, `RESPONSE_MODEL_TIER`, `TIMES_MAILED_BUCKET`, `SELECTION_PERCENTAGE`,
`SOURCE_CAMPAIGN_ID`, `SOURCE_SEGMENT_ID` (where it was initialized from, e.g. last month), `
INITIALIZATION_METHOD`, `IS_DIRTY` (unsaved-change flag), `ROW_VERSION`, `UPDATED_BY`, `UPDATED_TS`.

**`DM_PADM_SELECTION_SET`** / **`DM_PADM_SELECTION_SET_CELL`** — 🔴 Live-only. A *saved, immutable*
snapshot of the working grid at save time. `DM_PADM_SELECTION_SET`: `SELECTION_SET_ID` (PK),
`CAMPAIGN_ID` (FK), `SEGMENT_ID` (FK), `VERSION_NUMBER`, `STATUS`, `IS_CURRENT`, `IS_FINAL` (flipped
`TRUE` only on campaign Approval), `CHANGE_REASON`. `DM_PADM_SELECTION_SET_CELL`:
`SELECTION_SET_ID` (FK), `RESPONSE_MODEL_TIER`, `TIMES_MAILED_BUCKET`, `SELECTION_PERCENTAGE`.

**`DM_PADM_SELECTION_EVENT`** — 🔴 Live-only. Audit trail entry per selection-set save. Columns:
`SELECTION_EVENT_ID` (PK), `CAMPAIGN_ID` (FK), `SEGMENT_ID` (FK), `SELECTION_SET_ID` (FK, backfilled
after the set is created), `ACTION_TYPE`, `CHANGED_CELL_COUNT`, `CHANGE_REASON`.

**`DM_PADM_CALCULATION_RUN`** — 🔴 Live-only. One row per "Run Calculation" click on Signature Page
2 — snapshots the then-live `VW_PADM_SEGMENT_CALCULATION_CURRENT` output. Columns:
`CALCULATION_RUN_ID` (PK), `CAMPAIGN_ID` (FK), `CAMPAIGN_WORKING_VERSION_NUMBER`,
`CAMPAIGN_ASSUMPTION_VERSION_ID` (FK), `CALCULATION_STATUS` (`STARTED`→`COMPLETED`),
`SOURCE_DATA_AS_OF_TS`, `CALCULATION_STARTED_TS`, `CALCULATION_COMPLETED_TS`.

**`DM_PADM_CALCULATION_CELL`** — 🔴 Live-only. One frozen row per (segment, tier, times-mailed
bucket) for one calculation run — literally a copy of `VW_PADM_SEGMENT_CALCULATION_CURRENT`'s
output at that moment. ~29 columns, all named identically to that view's own output (see §3's
walkthrough of that view for what each means): `CALCULATION_CELL_ID` (PK), `CALCULATION_RUN_ID`
(FK), `CAMPAIGN_ID` (FK), `SEGMENT_ID` (FK), `RESPONSE_MODEL_TIER`, `TIMES_MAILED_BUCKET`,
`CDE_VOLUME`, `EMS_REDUCTION_RATE`, `POST_EMS_VOLUME`, `SELECTION_PERCENTAGE`,
`SELECTED_QUANTITY`, `BASE_NRR`, `EFFECTIVE_NRR`, `SELECTED_NRR`, `HISTORICAL_UNWIND_RATE`,
`BOOKED_PRE_UNWIND_UNIVERSE/SELECTED`, `MARKETING_COST_UNIVERSE/SELECTED`,
`BOOKING_COST_UNIVERSE/SELECTED`, `EXPECTED_UNWINDS_UNIVERSE/SELECTED`,
`BOOKED_POST_UNWIND_UNIVERSE/SELECTED`, `PRE_UNWIND_CPA_UNIVERSE/SELECTED`,
`POST_UNWIND_CPA_UNIVERSE/SELECTED`.

**`DM_PADM_MAILFILE_CELL`** — 🟢 Repo-known (`reference_and_lookup_tables.sql`). One-time 2026
historical backfill of real mailed quantities, matched to campaign+segment by score range and
reporting month — this is what "Final Version" (vs. "Working Version," which is pure estimate) on
Segment Viewer is meant to eventually read from. Columns: `MAILFILE_CELL_ID` (PK), `CAMPAIGN_ID`
(FK), `SEGMENT_ID` (FK), `SOURCE_NAME`, `RESPONSE_MODEL_TIER`, `TIMES_MAILED_BUCKET`,
`MAIL_QUANTITY`, `LOAD_BATCH_ID`, `IS_CURRENT`.

### 2d. Pre-sig / audit / workflow / snapshot

**`DM_PADM_PRE_SIGNATURE_DETAIL`** — 🟢 Repo-known (`pre_signature_detail_table.sql`). Pre
Signature Page's 3 tracking fields, soft-versioned per offer (not per segment). Columns:
`PRE_SIGNATURE_DETAIL_ID` (PK), `CAMPAIGN_ID` (FK), `CAMPAIGN_OFFER_ID` (FK),
`TOTAL_AVAILABLE_VOLUME`, `QUANTITY_PERCENTAGE`, `QUANTITY_UNITS` — all three free-text (VARCHAR),
not numeric, because the app accepts "160k"/"2.7mm"-style shorthand on all of them, not just plain
digits. For Quantity, a value ending in `%` goes in the first, a flat number in the second; the
single on-screen "Quantity" box is just these two fields combined/split in the UI layer. `OWNER_APPROVER`, `IS_CURRENT`, `CHANGE_REASON`,
`CREATED_BY`, `CREATED_TS`, `VALID_TO_TS`.

**`DM_PADM_CHANGE_EVENT`** — 🔴 Live-only. The generic "what changed" audit log, one row per field-
level change across almost every entity type in the app (`CAMPAIGN_SOURCE_VERSION`,
`PRE_SIGNATURE_DETAIL`, `SEGMENT_ASSUMPTION`, `CAMPAIGN_ASSUMPTION`, `SEGMENT`,
`OFFER_SEGMENT_ALLOCATION`, `SIGNATURE_PAGE_2`, `CDE_LOAD_BATCH`, …). Columns:
`CHANGE_EVENT_ID` (PK), `CAMPAIGN_ID` (FK), `ENTITY_TYPE`, `ENTITY_ID`, `CHANGE_TYPE`,
`BEFORE_VALUE`/`AFTER_VALUE` (both `VARIANT`/JSON), `CHANGE_REASON`, `CHANGED_BY`, `CHANGED_AT`.
(Fixed today: `_change_event()` wasn't setting `CHANGED_BY`/`CHANGED_AT` explicitly and they were
coming back blank — now set directly in every insert, not left to a table default.)

**`DM_PADM_WORKFLOW_EVENT`** — 🔴 Live-only. The campaign-status-transition log specifically (a
narrower sibling of `DM_PADM_CHANGE_EVENT`, status moves only). Columns: `WORKFLOW_EVENT_ID` (PK),
`CAMPAIGN_ID` (FK), `FROM_STATUS`, `TO_STATUS`, `EVENT_REASON`, `EVENT_COMMENT`, `EVENT_BY`,
`EVENT_TS`.

**`DM_PADM_SIGNATURE_PAGE_2_SNAPSHOT`** — 🔴 Live-only base, 20 columns added by
`schema_alters.sql` (`OFFER_RESERVATION_CODE`, `UNIT_COST`, `POPULATION_GROUP_KEY`,
`CAMPAIGN_YEAR/MONTH/MONTH_SEQUENCE/TYPE`, `MAIL_DATE`, `ACM_SEGMENT`, `TEST_PAIRINGS`,
`TIMES_MAILED_1..9_PLUS_PERCENTAGE`). The **immutable, frozen Signature Page** — once generated, a
version of this never changes; Approve/Reject only flip `SNAPSHOT_STATUS`. One row per
(offer, segment) at generation time; full column list is identical to `VW_PADM_SIGNATURE_PAGE_ALL`'s
output (see §3) plus `SIGNATURE_PAGE_2_SNAPSHOT_ID` (PK), `CAMPAIGN_ID` (FK), `CALCULATION_RUN_ID`
(FK), `SIGNATURE_VERSION_NUMBER`, `SNAPSHOT_STATUS` (`PENDING_APPROVAL`→`APPROVED`/`REJECTED`).

**`DM_PADM_DASHBOARD_ACCESS`** — 🟢 Repo-known (`reference_and_lookup_tables.sql` +
`dashboard_access.sql` for the actual seed data). Who's allowed to open the app at all — checked
against `CURRENT_USER()` in `streamlit_app.py` before anything else renders. Columns: `EMAIL` (PK),
`ACTIVE_FLAG`, `ADDED_BY`, `ADDED_TS`.

---

## 3. Views, what they actually compute

**`VW_PADM_CAMPAIGN_OFFER_CURRENT`** — thin passthrough: `DM_PADM_CAMPAIGN_OFFER` joined to its
`IS_CURRENT = TRUE` source version, filtered to `O.IS_CURRENT = TRUE`. One row per offer in the
*current* snapshot. This is the view almost everything else in the app reads instead of the raw
table, specifically so nobody has to remember the two-level `IS_CURRENT` join by hand.

**`VW_PADM_ACM_OFFER_SOURCE`** — the raw bridge from ACM's own tables
(`CSTONE_BIZ.REFERENCE.T_ACM_CAMPAIGN_OFFERS` left-joined to `T_ACM_PROGRAMS` for annual
fee/network) into PADM-shaped column names, with the 7 mandatory eligibility filters baked in
(`CAMPAIGN_GROUP_MAIL_DATE` not null, channel = Mail, status = Active, not removed, group code in
PADM/MAP/PAREMAIL, program code not starting with `W`, reservation code ≤ 6 characters). This is
**the** source-of-truth filter — every other place that reads raw ACM (the 7am check, the backfill
script, `discover_campaign()`) repeats these same 7 conditions by hand against the raw table rather
than depending on this view, specifically so those pieces don't break if this view's definition ever
changes.

**`VW_PADM_ACM_CAMPAIGN_CANDIDATE`** — same 7 filters, grouped up to one row per (reporting month,
campaign type) instead of per offer — this is what Campaign tab's "Search" reads to show "here's
what a new campaign for this month would look like" before you click Create.

**`VW_PADM_SEGMENT_DROPDOWN_60D`** — distinct Credit Bureau Model/Score, CRS Model/Score, Annual
Fee, Network values seen in ACM over the last 60 days, pivoted into one `(FIELD_NAME, FIELD_VALUE)`
list — feeds Create Segment's dropdowns.

**`VW_PADM_SEGMENT_SOURCE_CANDIDATE`** — classifies raw Experian/TransUnion/MAP mailfile rows into
candidate segments by a hardcoded `CAMPAIGN_SOURCE`-code → segment-name mapping (e.g. Experian `'V'`
→ "Experian Vantage", `'E'` → "Emerging Consumer"), bucketed into score ranges via
`DM_PADM_SCORE_RANGE_RULE_1`. Feeds the one-time `fixes.sql` seed of `DM_PADM_SEGMENT_1` and the
2026 historical backfill — not read live by the app.

**`VW_PADM_CAMPAIGN_ASSUMPTION_CURRENT`** / **`VW_PADM_SEGMENT_ASSUMPTION_CURRENT`** — just the
`IS_CURRENT = TRUE` row per campaign (or per campaign+segment) from the two assumption-version
tables. Nothing computed, just the current-row filter factored out.

**`VW_PADM_EFFECTIVE_ASSUMPTION`** — one row per (campaign, segment currently linked), with every
assumption resolved via `COALESCE(segment override, campaign value)` — this is **the** fallback
chain for CPP/Unit Cost/NBR/Unwind Rate (Rate Adjustment/Seasonality/Unwind Adjustment default to
`0` instead of `NULL` when neither is set, since they're pure multipliers).

**`VW_PADM_CDE_GRID_CURRENT`** — the active CDE load batch's volume, summed by (campaign, segment,
tier, times-mailed bucket) — one row per calculation cell's raw input volume.

**`VW_PADM_SELECTION_CURRENT`** — thin passthrough of `DM_PADM_SELECTION_WORKING` (the live editable
grid), no filter, no computation.

**`VW_PADM_SEGMENT_CALCULATION_CURRENT`** — the real calculation engine, **live** (recalculates on
every read, no "run" step needed for this view specifically — `SP_PADM_RUN_CALCULATION` only
freezes a point-in-time copy of it). Grain: one row per (campaign, segment, response-model-tier,
times-mailed-bucket). Chain, in order:
1. `CDE_VOLUME` (from grid) × `(1 - EMS_REDUCTION_RATE)` → `POST_EMS_VOLUME`. `EMS_REDUCTION_RATE`
   itself falls back exact-cell → segment-default → campaign-default → a hardcoded 5% if none of the
   three exist (`DM_PADM_EMS_RATE_VERSION`, three self-joins).
2. `POST_EMS_VOLUME × SELECTION_PERCENTAGE` (rounded) → `SELECTED_QUANTITY`.
3. `BASE_NRR` is, today, just `ASSUMED_NBR` (the NBR assumption, segment override else campaign) —
   the comment in the SQL says explicitly: *"No per-cell NRR/unwind history pipeline exists yet, so
   BASE_NRR/HISTORICAL_UNWIND_RATE fall back to the campaign/segment assumption."* Same story for
   `HISTORICAL_UNWIND_RATE` = `ASSUMED_UNWIND_RATE`.
4. `EFFECTIVE_NRR = BASE_NRR × (1 + Rate Adjustment) × (1 − Seasonality Reduction)`.
   `EFFECTIVE_UNWIND_RATE = HISTORICAL_UNWIND_RATE × (1 + Unwind Rate Adjustment)`.
5. From there, `BOOKED_PRE_UNWIND = Quantity × Effective NRR`, `MARKETING_COST = Quantity × CPP`,
   `BOOKING_COST = Quantity × Effective NRR × Unit Cost`, `EXPECTED_UNWINDS = Booked-Pre-Unwind ×
   Effective Unwind Rate`, `BOOKED_POST_UNWIND = Booked-Pre-Unwind − Expected Unwinds`, and the two
   CPA ratios — each computed twice, once for the full "Universe" (pre-selection) population and
   once for the `SELECTED_` (post-selection-%) population.

   Since NBR and Unwind Rate are now segment-level-only assumptions (as of today) and segment-level
   entry only exists on Segment Viewer (deferred), **`BASE_NRR`/`HISTORICAL_UNWIND_RATE` have no way
   to get a real value for a brand-new campaign yet** — this is a known, expected gap, not a bug.

**`VW_PADM_SIGNATURE_PAGE_ALL`** — the richer, offer×segment×population-grain view
`SP_PADM_GENERATE_SIGNATURE_PAGE_2` reads to freeze a snapshot. Same measures as
`VW_PADM_SEGMENT_CALCULATION_CURRENT`, but handles the "no calculation has been run yet" case too:
`HAS_CALCULATION` is true once a completed `DM_PADM_CALCULATION_RUN` exists for the campaign; if
not, quantity/boards/etc. fall back to raw mailfile-profile numbers (`BASE_QUANTITY`,
`TIMES_MAILED_*_COUNT` from `DM_PADM_CAMPAIGN_OFFER_PROFILE`) spread across a segment by
`SEGMENT_SHARE` (each offer's share of its segment's base quantity, or an even split if base
quantity is all zero/null). `CPP`/`UNIT_COST` here resolve `COALESCE(segment override, campaign
value, ACM's own COST_PER_PIECE for CPP specifically)`.

**`VW_PADM_SIGNATURE_PAGE_LIVE`** — **the canonical view Pre Signature Page and Signature Page both
actually read** (not the `_ALL` view above — that one is only used at snapshot-generation time).
Grain: one row per (offer, segment) — an offer allocated to 2 segments legitimately returns 2 rows.
Every numeric column is a `SUM`/aggregate over `VW_PADM_SEGMENT_CALCULATION_CURRENT` joined on
(campaign, segment), so this view is also effectively live/recalculating. Three columns were fixed
today and are worth knowing precisely:
- **`CPP`**: `COALESCE(MAX(segment CPP_OVERRIDE), calculated CPP)`. Per the sign-off proposal, CPP
  is meant to be a **manual input directly on Signature Page**, not a pure calculation — so the
  segment-level override (settable via the new CPP editor on Signature Page itself, or via Segment
  Viewer's full assumption form) wins when set; the calculation-engine value is only a fallback
  before anyone's entered one.
- **`UNIT_COST`**: `COALESCE(MAX(segment override), MAX(campaign value))` — this column didn't exist
  on this view at all before today; saving Unit Cost on Assumptions and CDE Upload had no visible
  effect on Signature Page until this was added.
- **`PROSPECT_TYPE`**: now `COALESCE(MAX(segment-name lookup), MAX(catch-all lookup))` against
  `DM_PADM_PROSPECT_TYPE_RULE` — previously passed through ACM's own raw, unrelated
  `PROSPECT_TYPE` column.

---

## 4. Data flow, end to end

1. **ACM lands** in `CSTONE_BIZ.REFERENCE.T_ACM_CAMPAIGN_OFFERS`/`T_ACM_PROGRAMS` — outside this
   app's control entirely.
2. **Campaign tab, Search** → `repository.campaign_candidate()`/`candidate_offers()` read
   `VW_PADM_ACM_CAMPAIGN_CANDIDATE`/`VW_PADM_ACM_OFFER_SOURCE` directly — nothing written yet.
3. **Campaign tab, Create** → `discover_campaign()` (direct SQL `MERGE` into `DM_PADM_CAMPAIGN_1`,
   status `NEW`) for a month/type with no ACM data yet, or straight through to **Activate**.
4. **Campaign tab, Activate** → `activate_campaign()` (direct Python/SQL, not a stored procedure as
   of today — first of the 8 converted) snapshots eligible ACM offers into a brand-new
   `DM_PADM_CAMPAIGN_SOURCE_VERSION` + `_SOURCE_COMPONENT` + `DM_PADM_CAMPAIGN_OFFER` +
   `_OFFER_PROFILE` set, flips campaign `STATUS` to `DRAFT`, logs a `DM_PADM_CHANGE_EVENT`.
5. **Campaign tab, Reprocess** (new today) → `reprocess_campaign()`, same snapshot mechanics as
   Activate but for a campaign *already* past Draft when ACM data changed: retires the old source
   version/offer/profile rows (`IS_CURRENT = FALSE`), inserts a fresh set, **carries forward**
   existing segment allocations and Pre Signature Page quantities by matching
   `OFFER_RESERVATION_CODE` onto the new offer rows (not `CAMPAIGN_OFFER_ID`, which is never stable
   across snapshots), resets `STATUS` to `DRAFT`.
6. **Daily, 7am** → `TASK_PADM_CHECK_ACM_UPDATES` (or `scripts/check_acm_updates.py`) compares ACM's
   `LAST_MODIFIED_DATE` against each activated campaign's `SOURCE_LAST_MODIFIED_CHECKED` watermark;
   sets `SOURCE_CHANGE_PENDING_FLAG = TRUE` if newer — this is what makes the Reprocess banner show
   up without anyone touching the Campaign tab first.
7. **Pre Signature Page** → reads `VW_PADM_SIGNATURE_PAGE_LIVE` (two separate color-coded tables,
   Main and Remail), pre-fills Volume/Quantity/Owner-Approver from `DM_PADM_PRE_SIGNATURE_DETAIL`'s
   current row if one exists, else the *previous month's* campaign's saved value for the same
   `OFFER_RESERVATION_CODE`. Saving writes a new soft-versioned row per offer
   (`save_pre_signature_detail()`).
8. **Create Segment** → assigns unallocated offers to an existing governed segment (reused from
   `DM_PADM_SEGMENT_1`, shared across all campaigns) or creates a new one
   (`create_segment()`: inserts `DM_PADM_SEGMENT_1`, links it via `DM_PADM_CAMPAIGN_SEGMENT_1`,
   allocates the chosen offers via `DM_PADM_OFFER_SEGMENT_ALLOCATION`, all in one transaction).
9. **Assumptions and CDE Upload** → Unit Cost only, at campaign level
   (`save_campaign_assumption()`, direct SQL today). CPP/NBR/Unwind Rate are segment-level only —
   their one UI entry point today is Signature Page's CPP editor
   (`save_segment_cpp_override()`) plus Segment Viewer's full form (`save_segment_assumption()`,
   deferred page) for the rest.
10. **Segment Viewer** (deferred) → segment assumption overrides, CDE file upload
    (`DM_PADM_CDE_LOAD_BATCH`/`_DETAIL`, activated via `SP_PADM_ACTIVATE_CDE_VERSION` — still a
    stored procedure as of this writing), and the selection-percentage grid
    (`DM_PADM_SELECTION_WORKING`, saved into an immutable `DM_PADM_SELECTION_SET`/`_CELL` via
    `SP_PADM_SAVE_SELECTION_SET` — also still a stored procedure).
11. **Everything above feeds `VW_PADM_SEGMENT_CALCULATION_CURRENT`**, live — no step "runs" it, it
    just recomputes on every read from whatever the current CDE volume, selection %, and effective
    assumptions are.
12. **Signature Page** → reads `VW_PADM_SIGNATURE_PAGE_LIVE` (same view Pre Sig reads), plus its own
    new CPP-manual-input editor.
13. **Signature Page 2, Run Calculation** → `SP_PADM_RUN_CALCULATION` (still a stored procedure)
    freezes `VW_PADM_SEGMENT_CALCULATION_CURRENT`'s current output into a new
    `DM_PADM_CALCULATION_RUN`/`_CELL` pair, status `COMPLETED`.
14. **Signature Page 2, Generate Signature Page 2** → `SP_PADM_GENERATE_SIGNATURE_PAGE_2` (still a
    stored procedure) reads `VW_PADM_SIGNATURE_PAGE_ALL` filtered to that completed run, freezes it
    into `DM_PADM_SIGNATURE_PAGE_2_SNAPSHOT`, flips campaign `STATUS` to `PENDING_APPROVAL`.
15. **Approve / Reject** → `transition_status()` (direct SQL today). Approve requires a generated
    snapshot to exist; flips its `SNAPSHOT_STATUS`, marks the current `DM_PADM_SELECTION_SET`
    `IS_FINAL = TRUE`, campaign `STATUS` → `APPROVED` (now read-only everywhere). Reject flips the
    snapshot to `REJECTED` and bounces the campaign straight back to `DRAFT` (`REJECTED` is logged in
    workflow history but is never a resting `STATUS` value on `DM_PADM_CAMPAIGN_1` itself).

Every write above that changes a value (not just inserts a brand-new row) goes through
`_change_event()`, landing in `DM_PADM_CHANGE_EVENT` — that's the "Change audit" expander you see on
Campaign and Pre Signature Page.

---

## 5. Stored procedures: conversion status

All 8 still live in `sql/procedures.sql` for reference (nothing's been deleted), but the app
no longer calls any of them -- `grep -rn 'call_proc(' padm_delivery/padm/repository/` returns
nothing. All 8 are converted:

| Procedure | Converted to | Lives in |
|---|---|---|
| `SP_PADM_ACTIVATE_CAMPAIGN` | `activate_campaign()` / `reprocess_campaign()` | `repository/campaign.py` |
| `SP_PADM_TRANSITION_CAMPAIGN_STATUS` | `transition_status()` | `repository/campaign.py` |
| `SP_PADM_SAVE_CAMPAIGN_ASSUMPTION` | `save_campaign_assumption()` | `repository/assumptions.py` |
| `SP_PADM_SAVE_SEGMENT_ASSUMPTION` | `save_segment_assumption()` | `repository/assumptions.py` |
| `SP_PADM_SAVE_SELECTION_SET` | `_save_selection_set()` (called from `save_selections()`) | `repository/cde_selection.py` |
| `SP_PADM_RUN_CALCULATION` | `run_calculation()` | `repository/calculation.py` |
| `SP_PADM_GENERATE_SIGNATURE_PAGE_2` | `generate_signature_page_2()` | `repository/calculation.py` |
| `SP_PADM_ACTIVATE_CDE_VERSION` | `_activate_cde_version()` (called from `load_cde_version()`) | `repository/cde_selection.py` |

**`repository.py` is now a package, not a single file.** `padm/repository/` holds one module per
domain (`campaign.py`, `pre_signature.py`, `calculation.py`, `assumptions.py`, `segment.py`,
`cde_selection.py`, plus `_shared.py` for the few cross-domain helpers). `repository/__init__.py`
re-exports every name, so every existing call site (`from padm import repository` then
`repository.<name>(...)`) keeps working unchanged -- this was a pure reorganization, not a logic
change, done specifically to fix the "repository.py is a 2,300-line god module" coupling issue.

Every converted function keeps the exact same validations, same tables written, same transaction
boundaries as its stored-procedure original — the conversions are a mechanical rewrite (SQL ➜
direct SQL via Snowpark), not a logic change.

---

## 6. Entity-relationship diagrams

### 6a. Campaign / offer / versioning

```mermaid
erDiagram
    DM_PADM_CAMPAIGN_1 ||--o{ DM_PADM_CAMPAIGN_SOURCE_VERSION : "CAMPAIGN_ID"
    DM_PADM_CAMPAIGN_SOURCE_VERSION ||--o{ DM_PADM_CAMPAIGN_SOURCE_COMPONENT : "CAMPAIGN_SOURCE_VERSION_ID"
    DM_PADM_CAMPAIGN_SOURCE_VERSION ||--o{ DM_PADM_CAMPAIGN_OFFER : "CAMPAIGN_SOURCE_VERSION_ID"
    DM_PADM_CAMPAIGN_SOURCE_COMPONENT ||--o{ DM_PADM_CAMPAIGN_OFFER : "CAMPAIGN_SOURCE_COMPONENT_ID"
    DM_PADM_CAMPAIGN_OFFER ||--o{ DM_PADM_CAMPAIGN_OFFER_PROFILE : "CAMPAIGN_OFFER_ID"

    DM_PADM_CAMPAIGN_1 {
        varchar CAMPAIGN_ID PK
        date REPORTING_MONTH
        varchar CAMPAIGN_TYPE
        varchar STATUS
        boolean SOURCE_CHANGE_PENDING_FLAG
        number CURRENT_SOURCE_VERSION_NUMBER
        number CURRENT_WORKING_VERSION_NUMBER
    }
    DM_PADM_CAMPAIGN_SOURCE_VERSION {
        varchar CAMPAIGN_SOURCE_VERSION_ID PK
        varchar CAMPAIGN_ID FK
        number SOURCE_VERSION_NUMBER
        boolean IS_CURRENT
    }
    DM_PADM_CAMPAIGN_SOURCE_COMPONENT {
        varchar CAMPAIGN_SOURCE_COMPONENT_ID PK
        varchar CAMPAIGN_SOURCE_VERSION_ID FK
        varchar CAMPAIGN_ID FK
    }
    DM_PADM_CAMPAIGN_OFFER {
        varchar CAMPAIGN_OFFER_ID PK
        varchar CAMPAIGN_SOURCE_VERSION_ID FK
        varchar CAMPAIGN_SOURCE_COMPONENT_ID FK
        varchar CAMPAIGN_ID FK
        varchar OFFER_RESERVATION_CODE "stable across snapshots"
        boolean IS_CURRENT
    }
    DM_PADM_CAMPAIGN_OFFER_PROFILE {
        varchar CAMPAIGN_OFFER_PROFILE_ID PK
        varchar CAMPAIGN_OFFER_ID FK
        varchar CAMPAIGN_ID FK
        boolean IS_CURRENT
    }
```

### 6b. Segment / allocation / assumption

```mermaid
erDiagram
    DM_PADM_CAMPAIGN_1 ||--o{ DM_PADM_CAMPAIGN_SEGMENT_1 : "CAMPAIGN_ID"
    DM_PADM_SEGMENT_1 ||--o{ DM_PADM_CAMPAIGN_SEGMENT_1 : "SEGMENT_ID (shared across campaigns)"
    DM_PADM_CAMPAIGN_OFFER ||--o{ DM_PADM_OFFER_SEGMENT_ALLOCATION : "CAMPAIGN_OFFER_ID"
    DM_PADM_SEGMENT_1 ||--o{ DM_PADM_OFFER_SEGMENT_ALLOCATION : "SEGMENT_ID"
    DM_PADM_CAMPAIGN_1 ||--o{ DM_PADM_CAMPAIGN_ASSUMPTION_VERSION : "CAMPAIGN_ID"
    DM_PADM_CAMPAIGN_1 ||--o{ DM_PADM_SEGMENT_ASSUMPTION_VERSION : "CAMPAIGN_ID"
    DM_PADM_SEGMENT_1 ||--o{ DM_PADM_SEGMENT_ASSUMPTION_VERSION : "SEGMENT_ID"
    DM_PADM_ASSUMPTION_DEFINITION ||..o{ DM_PADM_CAMPAIGN_ASSUMPTION_VERSION : "metadata only, no real FK"
    DM_PADM_ASSUMPTION_DEFINITION ||..o{ DM_PADM_SEGMENT_ASSUMPTION_VERSION : "metadata only, no real FK"

    DM_PADM_SEGMENT_1 {
        varchar SEGMENT_ID PK
        varchar SOURCE_NAME "natural key, part 1"
        varchar SCORE_TYPE "natural key, part 2"
        number SCORE_MIN "natural key, part 3"
        number SCORE_MAX "natural key, part 4"
        varchar SEGMENT_KEY "materialized natural key"
        boolean ACTIVE_FLAG
    }
    DM_PADM_CAMPAIGN_SEGMENT_1 {
        varchar CAMPAIGN_SEGMENT_ID PK
        varchar CAMPAIGN_ID FK
        varchar SEGMENT_ID FK
        boolean IS_CURRENT
    }
    DM_PADM_OFFER_SEGMENT_ALLOCATION {
        varchar OFFER_SEGMENT_ALLOCATION_ID PK
        varchar CAMPAIGN_ID FK
        varchar CAMPAIGN_OFFER_ID FK
        varchar SEGMENT_ID FK
        boolean IS_CURRENT
    }
    DM_PADM_CAMPAIGN_ASSUMPTION_VERSION {
        varchar CAMPAIGN_ASSUMPTION_VERSION_ID PK
        varchar CAMPAIGN_ID FK
        number VERSION_NUMBER
        number UNIT_COST "only one actually set from the app"
        boolean IS_CURRENT
    }
    DM_PADM_SEGMENT_ASSUMPTION_VERSION {
        varchar SEGMENT_ASSUMPTION_VERSION_ID PK
        varchar CAMPAIGN_ID FK
        varchar SEGMENT_ID FK
        number CPP_OVERRIDE
        boolean IS_CURRENT
    }
    DM_PADM_ASSUMPTION_DEFINITION {
        varchar ASSUMPTION_CODE PK
        varchar ASSUMPTION_LEVEL
        varchar CAMPAIGN_COLUMN "non-null only for UNIT_COST"
    }
```

### 6c. CDE / selection / calculation

```mermaid
erDiagram
    DM_PADM_CAMPAIGN_1 ||--o{ DM_PADM_CDE_LOAD_BATCH : "CAMPAIGN_ID"
    DM_PADM_SEGMENT_1 ||--o{ DM_PADM_CDE_LOAD_BATCH : "SEGMENT_ID"
    DM_PADM_CDE_LOAD_BATCH ||--o{ DM_PADM_CDE_DETAIL : "CDE_LOAD_BATCH_ID"
    DM_PADM_CAMPAIGN_1 ||--o{ DM_PADM_SELECTION_WORKING : "CAMPAIGN_ID"
    DM_PADM_SEGMENT_1 ||--o{ DM_PADM_SELECTION_WORKING : "SEGMENT_ID"
    DM_PADM_CAMPAIGN_1 ||--o{ DM_PADM_SELECTION_SET : "CAMPAIGN_ID"
    DM_PADM_SEGMENT_1 ||--o{ DM_PADM_SELECTION_SET : "SEGMENT_ID"
    DM_PADM_SELECTION_SET ||--o{ DM_PADM_SELECTION_SET_CELL : "SELECTION_SET_ID"
    DM_PADM_SELECTION_SET ||--o{ DM_PADM_SELECTION_EVENT : "SELECTION_SET_ID"
    DM_PADM_CAMPAIGN_1 ||--o{ DM_PADM_CALCULATION_RUN : "CAMPAIGN_ID"
    DM_PADM_CAMPAIGN_ASSUMPTION_VERSION ||--o{ DM_PADM_CALCULATION_RUN : "CAMPAIGN_ASSUMPTION_VERSION_ID (frozen at run time)"
    DM_PADM_CALCULATION_RUN ||--o{ DM_PADM_CALCULATION_CELL : "CALCULATION_RUN_ID"
    DM_PADM_SEGMENT_1 ||--o{ DM_PADM_CALCULATION_CELL : "SEGMENT_ID"

    DM_PADM_CDE_LOAD_BATCH {
        varchar CDE_LOAD_BATCH_ID PK
        varchar CAMPAIGN_ID FK
        varchar SEGMENT_ID FK
        number VERSION_NUMBER
        boolean ACTIVE_FLAG
    }
    DM_PADM_CDE_DETAIL {
        varchar CDE_DETAIL_ID PK
        varchar CDE_LOAD_BATCH_ID FK
        varchar TRM10_TIER
        varchar TIMES_MAILED_BUCKET
        number DISTINCT_EPIN_COUNT
    }
    DM_PADM_SELECTION_WORKING {
        varchar CAMPAIGN_ID FK
        varchar SEGMENT_ID FK
        number RESPONSE_MODEL_TIER
        varchar TIMES_MAILED_BUCKET
        number SELECTION_PERCENTAGE
        boolean IS_DIRTY "unsaved edits"
    }
    DM_PADM_SELECTION_SET {
        varchar SELECTION_SET_ID PK
        varchar CAMPAIGN_ID FK
        varchar SEGMENT_ID FK
        number VERSION_NUMBER
        boolean IS_FINAL "true only after Approve"
    }
    DM_PADM_SELECTION_SET_CELL {
        varchar SELECTION_SET_ID FK
        number RESPONSE_MODEL_TIER
        varchar TIMES_MAILED_BUCKET
        number SELECTION_PERCENTAGE
    }
    DM_PADM_CALCULATION_RUN {
        varchar CALCULATION_RUN_ID PK
        varchar CAMPAIGN_ID FK
        varchar CAMPAIGN_ASSUMPTION_VERSION_ID FK
        varchar CALCULATION_STATUS
    }
    DM_PADM_CALCULATION_CELL {
        varchar CALCULATION_CELL_ID PK
        varchar CALCULATION_RUN_ID FK
        varchar SEGMENT_ID FK
        number SELECTED_QUANTITY
    }
```

### 6d. Pre-sig / audit / workflow / snapshot

```mermaid
erDiagram
    DM_PADM_CAMPAIGN_OFFER ||--o{ DM_PADM_PRE_SIGNATURE_DETAIL : "CAMPAIGN_OFFER_ID"
    DM_PADM_CAMPAIGN_1 ||--o{ DM_PADM_PRE_SIGNATURE_DETAIL : "CAMPAIGN_ID"
    DM_PADM_CAMPAIGN_1 ||--o{ DM_PADM_CHANGE_EVENT : "CAMPAIGN_ID"
    DM_PADM_CAMPAIGN_1 ||--o{ DM_PADM_WORKFLOW_EVENT : "CAMPAIGN_ID"
    DM_PADM_CAMPAIGN_1 ||--o{ DM_PADM_SIGNATURE_PAGE_2_SNAPSHOT : "CAMPAIGN_ID"
    DM_PADM_CALCULATION_RUN ||--o{ DM_PADM_SIGNATURE_PAGE_2_SNAPSHOT : "CALCULATION_RUN_ID"
    DM_PADM_CAMPAIGN_OFFER ||--o{ DM_PADM_SIGNATURE_PAGE_2_SNAPSHOT : "CAMPAIGN_OFFER_ID"

    DM_PADM_PRE_SIGNATURE_DETAIL {
        varchar PRE_SIGNATURE_DETAIL_ID PK
        varchar CAMPAIGN_ID FK
        varchar CAMPAIGN_OFFER_ID FK
        varchar TOTAL_AVAILABLE_VOLUME
        varchar QUANTITY_PERCENTAGE
        varchar QUANTITY_UNITS
        boolean IS_CURRENT
    }
    DM_PADM_CHANGE_EVENT {
        varchar CHANGE_EVENT_ID PK
        varchar CAMPAIGN_ID FK
        varchar ENTITY_TYPE
        varchar ENTITY_ID
        variant BEFORE_VALUE
        variant AFTER_VALUE
        varchar CHANGED_BY
        timestamp CHANGED_AT
    }
    DM_PADM_WORKFLOW_EVENT {
        varchar WORKFLOW_EVENT_ID PK
        varchar CAMPAIGN_ID FK
        varchar FROM_STATUS
        varchar TO_STATUS
    }
    DM_PADM_SIGNATURE_PAGE_2_SNAPSHOT {
        varchar SIGNATURE_PAGE_2_SNAPSHOT_ID PK
        varchar CAMPAIGN_ID FK
        varchar CALCULATION_RUN_ID FK
        varchar CAMPAIGN_OFFER_ID FK
        number SIGNATURE_VERSION_NUMBER
        varchar SNAPSHOT_STATUS
    }
```

---

## 7. What's deliberately not fully wired yet

Not bugs — known, accepted gaps while Population Description / Segment Viewer stay deferred:
- `NBR`/`Unwind Rate` have no segment-level entry point yet (that's Segment Viewer), so
  `BASE_NRR`/`HISTORICAL_UNWIND_RATE` have no real value for a new campaign.
- `DM_PADM_SELECTION_WORKING`/`DM_PADM_CDE_LOAD_BATCH` have no upload UI built around them on the
  currently-deferred pages beyond what already exists.
- The bulk, multi-sheet CDE upload (one sheet per segment, auto-pivoted) is a placeholder only —
  real per-segment upload still goes through Segment Viewer one file at a time.

Carried over from an earlier gap-report pass, never confirmed live since Segment Viewer is
deferred — worth checking whenever it's picked up back up, not treated as confirmed bugs:
- `segment_viewer.py` was found calling `_selection_section(session, campaign, segment_id,
  version, pending)` (5 args) against a `def` that only takes 3 — possibly a `TypeError` waiting
  to happen, possibly already stale by the time Segment Viewer is worked on again.
- Create Segment's `RISK_SCORE_TYPE` dropdown was found sourcing the same values as the
  `CRS_MODEL` dropdown — possibly an intentional shared list, possibly a copy-paste slip. Worth a
  second look when Create Segment is next touched.
