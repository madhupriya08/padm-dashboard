# PADM Function & Flow Reference

Companion to `docs/PADM_ARCHITECTURE_REFERENCE.md` (table DDLs, view logic, ER diagrams, the
15-step data-flow narrative). That file explains *what the database looks like and computes*;
this one explains *which Python function does which read/write, who calls it, and the exact
granular sequence of a campaign's life from discovery to approval*. Read both; neither repeats
the other's content on purpose.

Grounded entirely in the code as it stands today (every `Reads`/`Writes`/`Called from` line below
was checked against the actual file, not inferred from a function's name) and in the real column
lists in `docs/PADM_ARCHITECTURE_REFERENCE.md` §2/§3.

---

## Part 1 — Function-level reference: `padm/repository/*.py`

Convention per entry: **signature** — one or two plain-English sentences — `Reads:` the exact
tables/views touched — `Writes:` the exact tables touched, and whether inside a `with
transaction(session):` block (all writes auto-clear the Streamlit read cache on commit; see
`db.py` in Part 1's own reference below) — `Called from:` every real call site in `tabs/*.py`
(tab file + the UI control that triggers it), or `internal only` plus the function(s) that call
it, or **`UNUSED`** when grep across `padm/` finds no caller at all beyond its own re-export.

### `_shared.py` — cross-domain helpers (imported by all 6 domain submodules)

**`_values(row_count, column_count)`**
Pure Python: builds a `(?, ?, ...), (?, ?, ...)` SQL literal for a `FROM (VALUES ...) AS V(...)`
clause — no DB access.
Reads: none. Writes: none.
Called from: internal only — `segment._insert_allocations()`, `cde_selection.save_selections()`,
`cde_selection.load_cde_version()`.

**`_assert_editable(session, campaign_id)`**
Looks up STATUS and raises `ProcedureError` if the campaign is missing or APPROVED — the single
write-guard every non-campaign-tab write path calls before touching anything.
Reads: `DM_PADM_CAMPAIGN_1`. Writes: none.
Called from: internal only — `assumptions.save_segment_cpp_override()`, and in `segment.py`:
`create_segment()`, `reuse_segment()`, `reuse_all_segments()`, `edit_segment()`,
`set_segment_offers()`, `remove_segment_from_campaign()`, `save_population_allocation()`; in
`cde_selection.py`: `save_selections()`, `load_cde_version()`.

**`_change_event(session, campaign_id, entity_type, entity_id, change_type, before, after, reason)`**
Inserts one field-level audit row (JSON before/after). Never opens its own transaction — always
runs inside whatever `with transaction(session):` block its caller already has open.
Reads: none. Writes: `DM_PADM_CHANGE_EVENT`.
Called from: internal only, but from nearly every write function in every submodule below —
see each function's own entry.

---

### `campaign.py` — Campaign tab: discovery, activation/reprocessing, status workflow

**`campaign_status(session, campaign_id)`**
Just the STATUS string, or `None`.
Reads: `DM_PADM_CAMPAIGN_1`. Writes: none.
Called from: internal only — `pre_signature.save_pre_signature_detail()` (decides per-campaign
whether to skip an APPROVED one in a multi-campaign save).

**`campaign_header(session, campaign_id)`**
The row every tab's header bar is built from (name, month, type, status, mail-date range,
`SOURCE_CHANGE_PENDING_FLAG`, working version, row version).
Reads: `VW_PADM_CAMPAIGN_CURRENT`. Writes: none.
Called from: `ui.campaign_context()` — which means *every* tab that calls `ui.require_campaign()`
pulls this on every render; directly also by `pre_signature_page._month_picker()` (defaults the
month picker to the active campaign's month).

**`campaigns(session)`**
Every campaign, newest reporting month first.
Reads: `VW_PADM_CAMPAIGN_CURRENT`. Writes: none.
Called from: `campaign_creation._campaign_list()`.

**`campaign_candidate(session, reporting_month, campaign_type)`**
One ACM candidate row for a month+type, LEFT JOINed against any PADM campaign that already
exists for it.
Reads: `VW_PADM_ACM_CAMPAIGN_CANDIDATE`, `DM_PADM_CAMPAIGN_1`. Writes: none.
Called from: `campaign_creation._discover_section()` (Search button).

**`candidate_offers(session, reporting_month, campaign_type)`**
Every ACM offer eligible for a month+type (mandatory filters baked into the view), flagged
`IN PADM` / `NOT SNAPSHOTTED`.
Reads: `VW_PADM_ACM_OFFER_SOURCE`, `DM_PADM_CAMPAIGN_1`, `VW_PADM_CAMPAIGN_OFFER_CURRENT`.
Writes: none.
Called from: `campaign_creation._discover_section()` (Search button preview table).

**`discover_campaign(session, reporting_month, campaign_type)`**
`MERGE` from `VW_PADM_ACM_CAMPAIGN_CANDIDATE` into `DM_PADM_CAMPAIGN_1`: inserts a brand-new
campaign row, or — if one already exists — updates display name/mail dates/sequence only when
they actually changed, flipping `SOURCE_CHANGE_PENDING_FLAG` (unless STATUS is still `NEW`) and
logging an `ACM_REFRESHED` change event.
Reads: `VW_PADM_ACM_CAMPAIGN_CANDIDATE`, `DM_PADM_CAMPAIGN_1`.
Writes (no explicit transaction wrapper — the `MERGE` and the change-event `INSERT` are two
separate auto-committed statements, not atomic with each other): `DM_PADM_CAMPAIGN_1`,
`DM_PADM_CHANGE_EVENT`.
Called from: `campaign_creation._discover_section()` (Create Campaign(s), when ACM data already
exists for that type).

**`existing_campaign_for_month(session, reporting_month, campaign_type)`**
Looks up a PADM campaign by month+type independent of whether ACM data exists yet.
Reads: `DM_PADM_CAMPAIGN_1`. Writes: none.
Called from: `campaign_creation._discover_section()`.

**`create_manual_campaign(session, reporting_month, campaign_type)`**
Inserts a placeholder `STATUS = 'NEW'` shell for a month with no ACM data at all yet, computing
the same `CAMPAIGN_SEQUENCE` / display-name formula ACM would use, so a later `discover_campaign()`
call fills in the rest once ACM data lands without the row looking any different.
Reads: none (pure Python), then re-reads its own insert via `existing_campaign_for_month()`.
Writes (single `INSERT`, no transaction wrapper): `DM_PADM_CAMPAIGN_1`.
Called from: `campaign_creation._discover_section()` (Create Campaign(s), when no ACM candidate
exists for that type).

**`_insert_source_snapshot(session, binds)`**
Shared snapshot-insert: writes one fresh `IS_CURRENT = TRUE` batch of
`DM_PADM_CAMPAIGN_SOURCE_COMPONENT` / `DM_PADM_CAMPAIGN_OFFER` / `DM_PADM_CAMPAIGN_OFFER_PROFILE`
rows for a given `source_version_id`; assumes the caller already inserted the matching
`DM_PADM_CAMPAIGN_SOURCE_VERSION` row and retired any prior current rows.
Reads: `VW_PADM_ACM_OFFER_SOURCE`. Writes: `DM_PADM_CAMPAIGN_SOURCE_COMPONENT`,
`DM_PADM_CAMPAIGN_OFFER`, `DM_PADM_CAMPAIGN_OFFER_PROFILE` — always inside the caller's own
transaction.
Called from: internal only — `activate_campaign()`, `reprocess_campaign()`.

**`activate_campaign(session, campaign_id, reason)`**
First (or repaired) ACM snapshot for a NEW/DRAFT campaign only: new source-version row →
`_insert_source_snapshot()` → `STATUS` to `DRAFT` → workflow event (unless already `DRAFT`) →
`CAMPAIGN_ACTIVATED`/`SOURCE_SNAPSHOT_REPAIRED` change event → counts every inserted row and
raises (rolling back everything) if the snapshot came up empty or mismatched.
Reads: `DM_PADM_CAMPAIGN_1`, `DM_PADM_CAMPAIGN_SOURCE_VERSION`, `VW_PADM_ACM_OFFER_SOURCE`.
Writes (inside `with transaction(session):`): `DM_PADM_CAMPAIGN_SOURCE_VERSION`,
`DM_PADM_CAMPAIGN_SOURCE_COMPONENT`, `DM_PADM_CAMPAIGN_OFFER`, `DM_PADM_CAMPAIGN_OFFER_PROFILE`,
`DM_PADM_CAMPAIGN_1`, `DM_PADM_WORKFLOW_EVENT`, `DM_PADM_CHANGE_EVENT`.
Called from: `campaign_creation._status_section()` (Activate (snapshot ACM) button, `STATUS ==
NEW` only).

**`reprocess_campaign(session, campaign_id, reason)`**
Pulls a fresh ACM snapshot into an *already-activated* campaign (DRAFT / IN_PROGRESS /
PENDING_APPROVAL / **APPROVED**) once ACM data changed: retires the old source version + offer
rows, inserts a new source version + offers, carries forward segment allocations and Pre
Signature Page rows onto the new offer rows (matched by `OFFER_RESERVATION_CODE`, since
`CAMPAIGN_OFFER_ID` is a fresh UUID every snapshot), retires the old allocation/pre-sig/profile
rows, resets `STATUS` to `DRAFT`, logs a workflow + change event, then validates row counts.
Reads: `DM_PADM_CAMPAIGN_1`, `DM_PADM_CAMPAIGN_SOURCE_VERSION`, `VW_PADM_ACM_OFFER_SOURCE`.
Writes (inside `with transaction(session):`): `DM_PADM_CAMPAIGN_SOURCE_VERSION`,
`DM_PADM_CAMPAIGN_OFFER`, `DM_PADM_CAMPAIGN_SOURCE_COMPONENT`, `DM_PADM_CAMPAIGN_OFFER_PROFILE`,
`DM_PADM_OFFER_SEGMENT_ALLOCATION`, `DM_PADM_PRE_SIGNATURE_DETAIL`, `DM_PADM_CAMPAIGN_1`,
`DM_PADM_WORKFLOW_EVENT`, `DM_PADM_CHANGE_EVENT`.
Called from: `campaign_creation._status_section()` (Reprocess button, shown only when
`source_change_pending` is true).

**`transition_status(session, campaign_id, to_status, reason, comment=None)`**
Enforces the allowed `STATUS` graph (`DRAFT`/`IN_PROGRESS` → `IN_PROGRESS`; `PENDING_APPROVAL` →
`APPROVED`/`REJECTED`; `APPROVED` is always refused as a *from*-state). On `APPROVED` also flips
the latest `DM_PADM_SIGNATURE_PAGE_2_SNAPSHOT` and every current `DM_PADM_SELECTION_SET` row to
final. On `REJECTED` writes two chained workflow-event rows (`PENDING_APPROVAL → REJECTED` then
`REJECTED → DRAFT`) so `REJECTED` is visible in history but is never itself a resting `STATUS`.
Reads: `DM_PADM_CAMPAIGN_1`, `DM_PADM_SIGNATURE_PAGE_2_SNAPSHOT`.
Writes (inside `with transaction(session):`): `DM_PADM_CAMPAIGN_1`,
`DM_PADM_SIGNATURE_PAGE_2_SNAPSHOT`, `DM_PADM_SELECTION_SET`, `DM_PADM_WORKFLOW_EVENT`,
`DM_PADM_CHANGE_EVENT` (APPROVED path only).
Called from: `campaign_creation._status_section()` (Start/Save working version → `IN_PROGRESS`),
`signature_page_2._actions()` (Approve/Reject buttons).

**`workflow_history(session, campaign_id)`**
Every STATUS transition, newest first.
Reads: `DM_PADM_WORKFLOW_EVENT`. Writes: none.
Called from: `campaign_creation._status_section()` (Workflow history expander).

**`change_history(session, campaign_id, entity_types=None, limit=200)`**
Field-level audit trail, optionally filtered to a list of `ENTITY_TYPE` values.
Reads: `DM_PADM_CHANGE_EVENT`. Writes: none.
Called from: `campaign_creation._status_section()` (Change audit expander), `pre_signature_page.
render()` (Change audit expander, across all campaign ids for the month), `population_
description.render()` (Allocation change history expander, filtered to
`["OFFER_SEGMENT_ALLOCATION"]`).

**`previous_campaign(session, campaign_id)`**
The nearest earlier campaign — same type first, then any type — the single definition of
"previous campaign" every carry-forward default in the app chains from.
Reads: `DM_PADM_CAMPAIGN_1`. Writes: none.
Called from: `signature_page.render()` (ACM-only fallback preview when the active campaign has no
offers yet); internally by `pre_signature.previous_pre_signature_detail()`,
`assumptions.default_campaign_assumption()`, `assumptions.default_segment_assumption()` (not yet
called from a tab -- see below), `segment.previous_allocation()`.

**`campaigns_for_month(session, reporting_month)`**
Both campaigns (Main and/or Remail) for one explicit reporting month, Main sorted first — Pre
Signature Page's own independent month/year picker uses this instead of the session's active
campaign.
Reads: `VW_PADM_CAMPAIGN_CURRENT`. Writes: none.
Called from: `pre_signature_page.render()`.

---

### `pre_signature.py` — Pre Signature Page

**`signature_live(session, campaign_id)`**
The full live, calculated Signature Page row set for one campaign.
Reads: `VW_PADM_SIGNATURE_PAGE_LIVE`. Writes: none.
Called from: `signature_page.render()`, `population_description.render()` (per-segment metrics
line), `signature_page_2.render()` (Live preview radio option).

**`signature_live_for_month(session, campaign_ids)`**
Same, across more than one campaign id at once — Main+Remail together.
Reads: `VW_PADM_SIGNATURE_PAGE_LIVE`. Writes: none.
Called from: `pre_signature_page.render()`.

**`pre_signature_detail(session, campaign_ids)`**
Current (`IS_CURRENT = TRUE`) Volume/Quantity/Owner-Approver rows for one or more campaigns, with
`CREATED_TS`/`CREATED_BY` so the caller can show "last saved by/at" and tie-break a rare double
`IS_CURRENT` row.
Reads: `DM_PADM_PRE_SIGNATURE_DETAIL`. Writes: none.
Called from: `pre_signature_page.render()`.

**`previous_pre_signature_detail(session, campaign_id)`**
Same 3 fields from the previous campaign, re-keyed by `OFFER_RESERVATION_CODE` (not
`CAMPAIGN_OFFER_ID`, which is a fresh id every campaign).
Reads: `DM_PADM_PRE_SIGNATURE_DETAIL`, `DM_PADM_CAMPAIGN_OFFER` (via `campaign.previous_campaign()`
first). Writes: none.
Called from: `pre_signature_page.render()`.

**`save_pre_signature_detail(session, rows, reason)`**
Soft-versions (retire current rows, insert new ones) the 3 tracking fields per offer, possibly
spanning more than one campaign in a single Save click; an offer on an `APPROVED` campaign is
*skipped*, not failed — the returned message reports both counts.
Reads: `campaign.campaign_status()` per distinct campaign id in the batch,
`DM_PADM_PRE_SIGNATURE_DETAIL` (before-values).
Writes (one `with transaction(session):` block per campaign id in the batch, so a multi-campaign
save is not a single atomic unit — see Part 2 §4): `DM_PADM_PRE_SIGNATURE_DETAIL`,
`DM_PADM_CHANGE_EVENT`.
Called from: `pre_signature_page.render()` (Save tracking fields button).

---

### `calculation.py` — Signature Page / Signature Page 2

**`snapshot_versions(session, campaign_id)`**
One row per Signature Page 2 snapshot version (row count, status, creator), newest first.
Reads: `DM_PADM_SIGNATURE_PAGE_2_SNAPSHOT`. Writes: none.
Called from: `signature_page_2.render()` (version picker).

**`snapshot_rows(session, campaign_id, version)`**
The full immutable row set of one specific snapshot version.
Reads: `DM_PADM_SIGNATURE_PAGE_2_SNAPSHOT`. Writes: none.
Called from: `signature_page_2.render()`.

**`latest_calculation_run(session, campaign_id)`**
The most recent `DM_PADM_CALCULATION_RUN` row.
Reads: `DM_PADM_CALCULATION_RUN`. Writes: none.
Called from: `signature_page_2._actions()`, `signature_page_2.render()` (footer caption),
`segment_viewer.render()` (footer caption).

**`run_calculation(session, campaign_id)`**
Refuses an `APPROVED` campaign and refuses if any cell is missing `EFFECTIVE_CPP` or `BASE_NRR`;
otherwise snapshots `VW_PADM_SEGMENT_CALCULATION_CURRENT` into a new `DM_PADM_CALCULATION_RUN` +
one `DM_PADM_CALCULATION_CELL` row per (segment, response-model tier, times-mailed bucket).
Reads: `DM_PADM_CAMPAIGN_1`, `VW_PADM_SEGMENT_CALCULATION_CURRENT`,
`DM_PADM_CAMPAIGN_ASSUMPTION_VERSION`.
Writes (inside `with transaction(session):`): `DM_PADM_CALCULATION_RUN`,
`DM_PADM_CALCULATION_CELL`.
Called from: `signature_page_2._actions()` — the first half of the Generate Signature Page 2
button's single click; its `run_id` is passed straight into `generate_signature_page_2()` in the
same callback, with no UI step between them.

**`generate_signature_page_2(session, campaign_id, calculation_run_id)`**
Guards that the given run is both `COMPLETED` and the campaign's *latest* run, then inserts the
next `SIGNATURE_VERSION_NUMBER`'s entire row set from `VW_PADM_SIGNATURE_PAGE_ALL`, moves
`STATUS` to `PENDING_APPROVAL`, logs a workflow + change event.
Reads: `DM_PADM_CAMPAIGN_1`, `DM_PADM_CALCULATION_RUN`, `DM_PADM_SIGNATURE_PAGE_2_SNAPSHOT`,
`VW_PADM_SIGNATURE_PAGE_ALL`.
Writes (inside `with transaction(session):`): `DM_PADM_SIGNATURE_PAGE_2_SNAPSHOT`,
`DM_PADM_CAMPAIGN_1`, `DM_PADM_WORKFLOW_EVENT`, `DM_PADM_CHANGE_EVENT`.
Called from: `signature_page_2._actions()` — second half of the same Generate button click.

---

### `assumptions.py` — campaign/segment assumptions, Signature Page's CPP editor

**`assumption_definitions(session)`**
Every active row of the validation-rule/display-unit reference table, display-ordered.
Reads: `DM_PADM_ASSUMPTION_DEFINITION`. Writes: none.
Called from: `campaign_assumptions.render()`, `signature_page._cpp_section()`,
`segment_viewer._segment_inputs()`.

**`campaign_assumption_current(session, campaign_id)`**
The campaign's current (`IS_CURRENT`) assumption version row.
Reads: `VW_PADM_CAMPAIGN_ASSUMPTION_CURRENT`. Writes: none.
Called from: `campaign_assumptions._campaign_level()`, `segment_viewer._segment_inputs()` (to
inherit Unit Cost into the segment-level form's default).

**`campaign_assumption_history(session, campaign_id)`**
Full version history, every column including the three now campaign-unused ones (`CPP`, `NBR`,
`UNWIND_RATE`) so old history stays readable.
Reads: `DM_PADM_CAMPAIGN_ASSUMPTION_VERSION`. Writes: none.
Called from: `campaign_assumptions._campaign_level()` (Version history expander).

**`default_campaign_assumption(session, campaign_id)`**
Pre-fill source when a campaign has no saved assumptions yet: the previous campaign's current
version, else the same month a year earlier.
Reads: `DM_PADM_CAMPAIGN_1`, `VW_PADM_CAMPAIGN_ASSUMPTION_CURRENT` (via `previous_campaign()`
first). Writes: none.
Called from: `campaign_assumptions._campaign_level()`.

**`segment_assumption_current(session, campaign_id, segment_id)`**
The segment's current override row — all 7 override fields, `CPP_OVERRIDE` included.
Reads: `VW_PADM_SEGMENT_ASSUMPTION_CURRENT`. Writes: none.
Called from: `segment_viewer._segment_inputs()`; internally by
`assumptions.save_segment_cpp_override()` (to read the other 6 fields it must carry forward
unchanged).

**`default_segment_assumption(session, campaign_id, segment_id)`** — not yet called from a tab
Same segment's overrides from the previous campaign. Exported from `__init__.py`; Segment Viewer's
own `_segment_inputs()` currently inherits Unit Cost/CPP from the *campaign-level* current value
directly (`campaign_assumption_current()`), not through this segment-to-segment helper. Kept
deliberately (not removed) -- the intended hook for a segment-level "prefilled from previous
campaign" banner, mirroring what Campaign Assumptions already does, whenever Segment Viewer is
next worked on.

**`segment_assumption_history(session, campaign_id, segment_id)`** — not yet called from a tab
Full override version history for one segment, renamed columns for readability. Exported; Segment
Viewer has no version-history expander for segment-level assumptions yet (unlike the campaign-level
tab, which does). Kept deliberately for the same reason as above.

**`save_campaign_assumption(session, campaign_id, values, expected_version, reason)`**
Validates (reason required; `CPP`/`UNIT_COST`/`NBR`/`UNWIND_RATE` must each be `>= 0` if given),
optimistic-locks on `expected_version`, soft-versions (insert next version carrying forward
`RATE_ADJUSTMENT`/`SEASONALITY_REDUCTION`/`UNWIND_RATE_ADJUSTMENT` from the prior current row,
flips `IS_CURRENT`).
Reads: `DM_PADM_CAMPAIGN_1`, `DM_PADM_CAMPAIGN_ASSUMPTION_VERSION`.
Writes (inside `with transaction(session):`): `DM_PADM_CHANGE_EVENT`,
`DM_PADM_CAMPAIGN_ASSUMPTION_VERSION`.
Called from: `campaign_assumptions._campaign_level()` (Save campaign assumptions button — in
practice only ever submits `UNIT_COST`, since the UI filters definitions to `CAMPAIGN_COLUMN IS
NOT NULL`, which today is Unit Cost alone).

**`save_segment_assumption(session, campaign_id, segment_id, values, expected_version, reason)`**
Same optimistic-lock/versioning pattern as above, but a full replace of all 7 override fields —
nothing carried forward — built for Segment Viewer's form, which always submits every field
together.
Reads: `DM_PADM_CAMPAIGN_1`, `DM_PADM_SEGMENT_ASSUMPTION_VERSION`.
Writes (inside `with transaction(session):`): `DM_PADM_CHANGE_EVENT`,
`DM_PADM_SEGMENT_ASSUMPTION_VERSION`.
Called from: `segment_viewer._segment_inputs()` (Save segment inputs button).

**`save_segment_cpp_override(session, campaign_id, segment_id, cpp_value, reason)`**
Signature Page's CPP-only editor: `_assert_editable()`, reads the segment's current override row,
carries every *other* override field forward byte-for-byte, writes only a new `CPP_OVERRIDE`
version.
Reads: `DM_PADM_CAMPAIGN_1` (via `_assert_editable`), `VW_PADM_SEGMENT_ASSUMPTION_CURRENT` (via
`segment_assumption_current()`).
Writes (inside `with transaction(session):`): `DM_PADM_CHANGE_EVENT`,
`DM_PADM_SEGMENT_ASSUMPTION_VERSION`.
Called from: `signature_page._cpp_section()` (Save CPP button).

---

### `segment.py` — Create Segment + segment master data

**`score_range_rules(session)`**
Active score-range rules (bureau score type → valid min/max bands) — source of both Create
Segment's "valid ranges" caption and `validation.validate_score_range()`'s input.
Reads: `DM_PADM_SCORE_RANGE_RULE_1`. Writes: none.
Called from: `create_segment._create_form()`.

**`source_names(session)`**
Distinct bureau source names already in use.
Reads: `DM_PADM_POPULATION_GROUP_RULE`, `DM_PADM_SEGMENT_1`. Writes: none.
Called from: `create_segment._create_form()`.

**`dropdown_values(session)`**
Distinct ACM field values mailed in the last 60 days, grouped by field name.
Reads: `VW_PADM_SEGMENT_DROPDOWN_60D`. Writes: none.
Called from: `create_segment.render()` (feeds `_create_form()` and `_campaign_segments()`).

**`segments_master(session)`**
Every active governed segment.
Reads: `DM_PADM_SEGMENT_1`. Writes: none.
Called from: `create_segment._reuse_any()`.

**`segment_key(source_name, score_type, score_min, score_max)` / `campaign_segment_key(campaign_id, segment_id)`**
Pure Python natural-key string builders; must match the stored `SEGMENT_KEY` /
`CAMPAIGN_SEGMENT_KEY` columns exactly (`sql/schema_alters.sql` adds the DB-side uniqueness
constraint on the former).
Reads/Writes: none.
Called from: internal only — `find_segment()`, `discover_segments()`, `create_segment()`,
`_ensure_campaign_segment()`.

**`find_segment(session, score_type, score_min, score_max, source_name)`**
Looks up an active governed segment by its 4-field natural key — the exact check that decides
Create vs. "reuse instead."
Reads: `DM_PADM_SEGMENT_1`. Writes: none.
Called from: `create_segment._create_form()`; internally by `create_segment()` (the duplicate
guard).

**`discover_segments(session)`**
Insert-only `MERGE` from `VW_PADM_SEGMENT_SOURCE_CANDIDATE` into `DM_PADM_SEGMENT_1`, matched on
the natural key; never updates an existing row (no flag distinguishes a dashboard-curated row
from a source-derived one, so insert-only is the safe choice).
Reads: `VW_PADM_SEGMENT_SOURCE_CANDIDATE`.
Writes (single `MERGE`, no transaction wrapper): `DM_PADM_SEGMENT_1`.
Called from: `create_segment.render()` (Sync governed segments from source button).

**`campaign_segments(session, campaign_id)`**
Every segment linked to a campaign, each with its live `OFFER_COUNT`.
Reads: `DM_PADM_CAMPAIGN_SEGMENT_1`, `DM_PADM_SEGMENT_1`, `DM_PADM_OFFER_SEGMENT_ALLOCATION`.
Writes: none.
Called from: `create_segment._create_form()`, `create_segment._campaign_segments()`,
`population_description.render()`, `segment_viewer.render()`.

**`campaign_offers(session, campaign_id)`**
Every current offer on a campaign, one row per offer (no segment join — an offer can sit on
several segments).
Reads: `VW_PADM_CAMPAIGN_OFFER_CURRENT`. Writes: none.
Called from: `create_segment.render()`, `population_description.render()`.

**`offer_segment_allocations(session, campaign_id)`**
Current offer↔segment links.
Reads: `DM_PADM_OFFER_SEGMENT_ALLOCATION`. Writes: none.
Called from: `create_segment.render()`, `population_description.render()`; internally by
`set_segment_offers()`, `remove_segment_from_campaign()`, `save_population_allocation()`.

**`suggested_offers(session, campaign_id, segment_id)`**
Offers (by reservation code) this exact segment used on earlier campaigns, mapped onto the
current campaign's still-unallocated offers.
Reads: `DM_PADM_OFFER_SEGMENT_ALLOCATION`, `DM_PADM_CAMPAIGN_OFFER`,
`VW_PADM_CAMPAIGN_OFFER_CURRENT`. Writes: none.
Called from: `create_segment._create_form()`, `create_segment._reuse_any()`.

*(`_working_version()` used to live here -- read a campaign's `CURRENT_WORKING_VERSION_NUMBER`,
but nothing called it anywhere, not even `_insert_allocations()`/`_ensure_campaign_segment()` in
this same file, which each re-derive the same value with their own inline `JOIN DM_PADM_CAMPAIGN_1`.
Removed.)*

**`_insert_allocations(session, campaign_id, segment_id, offer_ids, reason, method, label=None)`**
Inserts new offer↔segment allocation rows, guarded only against duplicating an (offer, segment)
pair that's already current; raises (naming how many were skipped) if some offers were already
allocated.
Reads: `DM_PADM_CAMPAIGN_1`, `DM_PADM_OFFER_SEGMENT_ALLOCATION`.
Writes (always inside a caller's transaction): `DM_PADM_OFFER_SEGMENT_ALLOCATION`,
`DM_PADM_CHANGE_EVENT`.
Called from: internal only — `create_segment()`, `reuse_segment()`, `set_segment_offers()`,
`save_population_allocation()`.

**`_retire_allocations(session, campaign_id, allocation_ids, reason)`**
Soft-versions (flips `IS_CURRENT`) the given allocation rows, optimistic-locked (every id must
still be current or the whole call raises).
Writes (inside caller's transaction): `DM_PADM_OFFER_SEGMENT_ALLOCATION`, `DM_PADM_CHANGE_EVENT`.
Called from: internal only — `set_segment_offers()`, `remove_segment_from_campaign()`,
`save_population_allocation()`.

**`_ensure_campaign_segment(session, campaign_id, segment_id, reason, method)`**
Insert-if-not-exists link row onto `DM_PADM_CAMPAIGN_SEGMENT_1`.
Writes (inside caller's transaction): `DM_PADM_CAMPAIGN_SEGMENT_1`.
Called from: internal only — `create_segment()`, `reuse_segment()`, `reuse_all_segments()`,
`save_population_allocation()`.

**`create_segment(session, campaign_id, fields, offer_ids, reason)`**
New governed segment + campaign link + initial offer allocation, one transaction; blocked up
front by `find_segment()`'s duplicate check.
Reads: `DM_PADM_CAMPAIGN_1` (via `_assert_editable`), `DM_PADM_SEGMENT_1` (via `find_segment`).
Writes (inside `with transaction(session):`): `DM_PADM_SEGMENT_1`, `DM_PADM_CHANGE_EVENT`,
`DM_PADM_CAMPAIGN_SEGMENT_1`, `DM_PADM_OFFER_SEGMENT_ALLOCATION`.
Called from: `create_segment._create_form()` (Create Segment button).

**`reuse_segment(session, campaign_id, segment_id, offer_ids, reason)`**
Links an already-governed segment onto this campaign plus its initial offer allocation.
Writes (inside `with transaction(session):`): `DM_PADM_CAMPAIGN_SEGMENT_1`,
`DM_PADM_CHANGE_EVENT`, `DM_PADM_OFFER_SEGMENT_ALLOCATION`.
Called from: `create_segment._create_form()` (Reuse Existing Segment button),
`create_segment._reuse_any()`.

**`reuse_all_segments(session, campaign_id, segment_ids, reason)`**
Bulk link-only version of the above (no offer allocation — a deliberately separate step).
Writes (inside `with transaction(session):`): `DM_PADM_CAMPAIGN_SEGMENT_1`,
`DM_PADM_CHANGE_EVENT` (per segment).
Called from: `create_segment._reuse_any()` (Reuse ALL remaining button).

**`edit_segment(session, campaign_id, segment_id, expected_row_version, changes, reason)`**
Optimistic-locked update of a segment's *optional* (non-natural-key) fields only.
Reads: `DM_PADM_CAMPAIGN_1` (via `_assert_editable`), `DM_PADM_SEGMENT_1`.
Writes (inside `with transaction(session):`): `DM_PADM_SEGMENT_1`, `DM_PADM_CHANGE_EVENT`.
Called from: `create_segment._campaign_segments()` (Save edits button).

**`set_segment_offers(session, campaign_id, segment_id, offer_ids, reason)`**
Replaces one segment's current offer set (retire removed, insert added) — touches only that
segment's own links.
Writes (inside `with transaction(session):`): `DM_PADM_OFFER_SEGMENT_ALLOCATION`,
`DM_PADM_CHANGE_EVENT`.
Called from: `create_segment._campaign_segments()` (Save edits button, alongside `edit_segment()`
in the same click if offers also changed).

**`remove_segment_from_campaign(session, campaign_id, segment_id, reason)`**
Retires every allocation for a segment, then the campaign↔segment link itself.
Writes (inside `with transaction(session):`): `DM_PADM_OFFER_SEGMENT_ALLOCATION`,
`DM_PADM_CHANGE_EVENT`, `DM_PADM_CAMPAIGN_SEGMENT_1`.
Called from: `create_segment._campaign_segments()` (Remove from Campaign button).

**`previous_allocation(session, campaign_id)`**
`{segment_id: [current offer ids]}` from the previous campaign, matched by reservation code.
Reads: `DM_PADM_OFFER_SEGMENT_ALLOCATION`, `DM_PADM_CAMPAIGN_OFFER`,
`VW_PADM_CAMPAIGN_OFFER_CURRENT` (via `campaign.previous_campaign()`). Writes: none.
Called from: `population_description.render()` (Reset to Previous Allocation button).

**`save_population_allocation(session, campaign_id, segment_offers, segment_labels, reason)`**
Retires then re-inserts allocations only for the segments whose offer set or label actually
changed; an offer may deliberately sit under more than one segment at once.
Writes (inside `with transaction(session):`): `DM_PADM_OFFER_SEGMENT_ALLOCATION`,
`DM_PADM_CAMPAIGN_SEGMENT_1`, `DM_PADM_CHANGE_EVENT`.
Called from: `population_description.render()` (Save button).

---

### `cde_selection.py` — Segment Viewer: CDE upload, selection-percentage grid

**`active_cde_batch(session, campaign_id, segment_id)`**
The currently active CDE load batch for a segment, if any.
Reads: `DM_PADM_CDE_LOAD_BATCH`. Writes: none.
Called from: `segment_viewer._cde_section()`, `segment_viewer.render()`.

**`ensure_working_grid(session, campaign_id, segment_id)`**
Seeds `DM_PADM_SELECTION_WORKING` with one row per active CDE cell lacking one yet, defaulted
from the prior campaign's saved % for the same segment, else `0`.
Reads: `VW_PADM_CDE_GRID_CURRENT`, `DM_PADM_SELECTION_SET`, `DM_PADM_CAMPAIGN_1`,
`DM_PADM_SELECTION_SET_CELL`, `DM_PADM_SELECTION_WORKING`.
Writes (single `INSERT`, no transaction wrapper): `DM_PADM_SELECTION_WORKING`.
Called from: `segment_viewer.render()` — run automatically, unconditionally, whenever an active
CDE batch exists and the campaign isn't locked (no button; it's a side effect of opening the tab).

**`selection_working(session, campaign_id, segment_id)`**
The working selection-% grid cells for a segment.
Reads: `DM_PADM_SELECTION_WORKING`. Writes: none.
Called from: `segment_viewer._selection_section()`.

**`prior_selection(session, campaign_id, segment_id)`**
Prior month's saved (`DM_PADM_SELECTION_SET_CELL`) selection cells for the same segment — drives
the yellow "prior campaign had a value here" highlight.
Reads: `DM_PADM_SELECTION_SET`, `DM_PADM_CAMPAIGN_1`, `DM_PADM_SELECTION_SET_CELL`. Writes: none.
Called from: `segment_viewer._selection_section()`.

**`selection_history(session, campaign_id, segment_id)`**
Last 200 selection-grid actions (edits, range-applies, saves).
Reads: `DM_PADM_SELECTION_EVENT`. Writes: none.
Called from: `segment_viewer._selection_section()` (Selection audit log expander).

**`save_selections(session, campaign_id, segment_id, changes, actions, reason)`**
Updates the changed working-grid cells (each optimistic-locked on its own `ROW_VERSION`), logs
every UI action since the last save to `DM_PADM_SELECTION_EVENT`, then calls
`_save_selection_set()`.
Writes (its own `with transaction(session):` block — separate from, and committed before,
`_save_selection_set()`'s): `DM_PADM_SELECTION_WORKING`, `DM_PADM_SELECTION_EVENT`.
Called from: `segment_viewer._selection_section()` (Save Selections button).

**`_save_selection_set(session, campaign_id, segment_id, reason)`**
Snapshots every dirty working cell into a new immutable `DM_PADM_SELECTION_SET` /
`DM_PADM_SELECTION_SET_CELL` version, backfills the `SELECTION_EVENT` rows `save_selections()`
just logged (their `SELECTION_SET_ID` was left `NULL` at insert time) with the new set id, clears
`IS_DIRTY`.
Reads: `DM_PADM_CAMPAIGN_1`, `DM_PADM_SELECTION_WORKING`, `DM_PADM_SELECTION_SET`.
Writes (its own `with transaction(session):` block, run *after* `save_selections()`'s has already
committed — two transactions, not one): `DM_PADM_SELECTION_SET`, `DM_PADM_SELECTION_SET_CELL`,
`DM_PADM_SELECTION_EVENT`, `DM_PADM_SELECTION_WORKING`.
Called from: internal only — `save_selections()`.

**`segment_calculation(session, campaign_id, segment_id)`**
One segment's calculation-grid cells.
Reads: `VW_PADM_SEGMENT_CALCULATION_CURRENT`. Writes: none.
Called from: `segment_viewer._calculated_grids()`.

**`mailfile_cells(session, campaign_id, segment_id)`**
Real mail-file quantities per (tier, times-mailed bucket) — the Final Version's volume source.
Reads: `DM_PADM_MAILFILE_CELL`. Writes: none.
Called from: `segment_viewer._calculated_grids()` (only when "Final Version" is selected).

**`load_cde_version(session, campaign_id, segment_id, raw_bytes, file_name, score_band, cells, total_rows, reason)`**
Inserts a new `DM_PADM_CDE_LOAD_BATCH` + its `DM_PADM_CDE_DETAIL` cells, activates it via
`_activate_cde_version()`, then seeds the selection working grid via `ensure_working_grid()`.
Writes (its own insert transaction, then `_activate_cde_version()`'s own separate transaction):
`DM_PADM_CDE_LOAD_BATCH`, `DM_PADM_CDE_DETAIL`, plus everything `_activate_cde_version()` and
`ensure_working_grid()` write.
Called from: `segment_viewer._cde_section()` (Load and activate CDE version button).

**`_activate_cde_version(session, cde_load_batch_id, reason)`**
Marks one CDE batch `ACTIVE_FLAG = TRUE`, retiring whichever batch was active before for that
campaign+segment.
Reads: `DM_PADM_CDE_LOAD_BATCH`, `DM_PADM_CAMPAIGN_1`.
Writes (its own `with transaction(session):` block, run after `load_cde_version()`'s insert
transaction has already committed): `DM_PADM_CHANGE_EVENT`, `DM_PADM_CDE_LOAD_BATCH`.
Called from: internal only — `load_cde_version()`.

---

## Part 2 — End-to-end campaign lifecycle, granular step by step

Every step below names the exact function(s) called, the exact table(s) written, whether the
write is one atomic transaction or more than one, and what happens to `IS_CURRENT` on every
affected table. Cross-reference: table DDLs and view SQL are in
`docs/PADM_ARCHITECTURE_REFERENCE.md` §2–§3; this section only narrates the *sequence*.

### 1. Campaign discovery / creation — Main and Remail together

Campaign tab, `campaign_creation._discover_section()`. One month/year picker, no separate Type
selector — both `MAIN` and `REMAIL` are searched and (if missing) created in the same click.

1. User picks a reporting month and clicks **Search**. For each of `MAIN` and `REMAIL`:
   - `repository.existing_campaign_for_month()` checks whether a PADM campaign row already exists
     for that (month, type). If yes, it's shown as "already exists with status X" and skipped
     from creation.
   - Otherwise `repository.campaign_candidate()` and `repository.candidate_offers()` preview what
     ACM actually has for that (month, type), through `VW_PADM_ACM_CAMPAIGN_CANDIDATE` /
     `VW_PADM_ACM_OFFER_SOURCE` — both views already apply the mandatory ACM filters (program
     code not starting with `W`, reservation code ≤ 6 characters, channel = Mail, offer status =
     Active or Working). The offer-status check originally required the literal value `Active`
     (per the sign-off proposal); widened 2026-11-30 to also accept `Working`, the status every
     future month's offers sit at until shortly before mail date -- see
     `docs/SOURCE_OF_TRUTH_REQUIREMENTS.md` for the live-data evidence behind that override.
2. User clicks **Create Campaign(s)** (reason required). For each type still missing a row:
   - If ACM has no candidate/offers yet, `repository.create_manual_campaign()` inserts a bare
     `STATUS = 'NEW'` shell — a single, un-transacted `INSERT`.
   - If ACM data exists, `repository.discover_campaign()` runs a `MERGE`: `WHEN NOT MATCHED THEN
     INSERT` a new `DM_PADM_CAMPAIGN_1` row at `STATUS = 'NEW'`; `WHEN MATCHED AND (...changed)
     THEN UPDATE` refreshes display name/mail dates/sequence on an existing row and sets
     `SOURCE_CHANGE_PENDING_FLAG = TRUE` (unless it's still `NEW`, where there's nothing to flag
     yet). Neither branch is wrapped in `with transaction(session):` — the `MERGE` and, when it
     updates, the follow-up `CAMPAIGN_ACTIVATED`... no, `ACM_REFRESHED` change-event insert are
     two separate auto-committed statements.
3. At this point the campaign exists at `STATUS = 'NEW'`, with **no row yet** in
   `DM_PADM_CAMPAIGN_SOURCE_VERSION`, `DM_PADM_CAMPAIGN_OFFER`, or any downstream table — a `NEW`
   campaign is a row in `DM_PADM_CAMPAIGN_1` and nothing else. Every other tab's
   `ui.require_campaign()` gate refuses to proceed past this point (`"activate it on the Campaign
   tab"`).

### 2. Activation

Still the Campaign tab, now `campaign_creation._status_section()`, shown once a campaign row
exists and `STATUS` is `NEW`.

1. User enters a Change Reason and clicks **Activate (snapshot ACM)** →
   `repository.activate_campaign(session, campaign_id, reason)`.
2. Everything from here runs inside **one** `with transaction(session):` block:
   - Validates: reason non-empty; `STATUS` is `NEW` or `DRAFT`; no `DM_PADM_CAMPAIGN_SOURCE_VERSION`
     row is already `IS_CURRENT` for this campaign (refuses to double-activate); at least one
     eligible ACM offer exists for the month+type.
   - Inserts one new `DM_PADM_CAMPAIGN_SOURCE_VERSION` row at `SOURCE_VERSION_NUMBER = 1`,
     `IS_CURRENT = TRUE`.
   - `_insert_source_snapshot()` inserts every matching ACM row into
     `DM_PADM_CAMPAIGN_SOURCE_COMPONENT` (one row per distinct campaign-group/mail-date
     combination), `DM_PADM_CAMPAIGN_OFFER` (one row per distinct `OFFER_RESERVATION_CODE`,
     `IS_CURRENT = TRUE`, including a `SOURCE_ROW_HASH` for change detection), and
     `DM_PADM_CAMPAIGN_OFFER_PROFILE` (one row per offer, `PROFILE_VERSION_NUMBER = 1`,
     `IS_CURRENT = TRUE`).
   - Updates `DM_PADM_CAMPAIGN_1`: `STATUS → 'DRAFT'`, `ACTIVE_FLAG = TRUE`,
     `SOURCE_CHANGE_PENDING_FLAG = FALSE`, `CURRENT_SOURCE_VERSION_NUMBER = 1`,
     `ROW_VERSION += 1`.
   - Inserts a `DM_PADM_WORKFLOW_EVENT` row (`NEW → DRAFT`, or no row if it was already `DRAFT` —
     the "repaired" path) and a `DM_PADM_CHANGE_EVENT` row (`CAMPAIGN_ACTIVATED` or
     `SOURCE_SNAPSHOT_REPAIRED`).
   - Counts the rows it just inserted; if any count is zero or the profile count doesn't match
     the offer count, raises `_ActivationValidationFailed` — **the whole transaction rolls back**,
     nothing above persists, and the user sees "Source snapshot validation failed. No changes
     were committed."
3. After a successful commit: `STATUS = 'DRAFT'`, one `IS_CURRENT = TRUE` source version, one
   `IS_CURRENT = TRUE` offer row per reservation code. Every other tab now unlocks.

### 3. Reprocessing — contrasted directly with Activation

Still the Campaign tab, shown instead of the Activate button whenever
`campaign["source_change_pending"]` is true (i.e. the campaign is past `NEW` and
`SOURCE_CHANGE_PENDING_FLAG = TRUE` on `DM_PADM_CAMPAIGN_1`) — including on an **APPROVED**
campaign, the one case where `APPROVED` is not fully read-only.

| | Activate | Reprocess |
|---|---|---|
| Allowed `STATUS` | `NEW`, `DRAFT` only | anything **except** `NEW` (DRAFT/IN_PROGRESS/PENDING_APPROVAL/**APPROVED** all allowed) |
| Source version | inserts the *first* one | retires the old `IS_CURRENT` version + offers first, then inserts the next one |
| Segment allocations | none exist yet | **carried forward**: new `DM_PADM_OFFER_SEGMENT_ALLOCATION` rows inserted for every old allocation whose `CAMPAIGN_OFFER_ID` maps (via matching `OFFER_RESERVATION_CODE`) to a new offer row, `INITIALIZATION_METHOD = 'CARRIED_FORWARD'` |
| Pre Signature Page rows | none exist yet | **carried forward** the same way, into `DM_PADM_PRE_SIGNATURE_DETAIL` |
| Old snapshot/allocations/pre-sig rows | n/a | **retired, never deleted** — `IS_CURRENT = FALSE`, kept as history |
| Resulting `STATUS` | `DRAFT` | always reset to `DRAFT`, regardless of starting status (so an `APPROVED` campaign goes back through the full review cycle) |
| `CURRENT_WORKING_VERSION_NUMBER` | left at `1` | incremented |
| An offer that vanished from the new ACM snapshot | n/a | simply has nothing to carry forward onto — its old allocation/pre-sig rows stay retired with no replacement |

Mechanically, `repository.reprocess_campaign()` runs as **one** `with transaction(session):`
block:
1. `UPDATE ... SET IS_CURRENT = FALSE` on the old `DM_PADM_CAMPAIGN_SOURCE_VERSION` row and the
   old `DM_PADM_CAMPAIGN_OFFER` rows.
2. Inserts the next `DM_PADM_CAMPAIGN_SOURCE_VERSION` row, then `_insert_source_snapshot()` —
   the *same* shared helper Activate uses — inserts the new offer/component/profile rows.
3. **Before** retiring the old allocation/pre-sig rows, two `INSERT ... SELECT ... JOIN` statements
   carry them forward by joining old offer → `OFFER_RESERVATION_CODE` → new offer, so the read
   happens against still-current old rows.
4. *Then* the old `DM_PADM_OFFER_SEGMENT_ALLOCATION`, `DM_PADM_PRE_SIGNATURE_DETAIL`, and
   `DM_PADM_CAMPAIGN_OFFER_PROFILE` rows are flipped to `IS_CURRENT = FALSE`.
5. `DM_PADM_CAMPAIGN_1.STATUS → 'DRAFT'`, workflow event, change event, then the same
   component/offer/profile-count validation Activate uses (raises and rolls back everything on a
   mismatch).

### 4. Pre Signature Page — load and save

Independent tab, `pre_signature_page.render()`, with its **own** month/year picker (defaults to
the active campaign's month but does not require one to be selected first).

1. `repository.campaigns_for_month()` finds Main and/or Remail for the picked month
   (`VW_PADM_CAMPAIGN_CURRENT`). If neither exists, the page stops here.
2. `repository.signature_live_for_month()` pulls every row from `VW_PADM_SIGNATURE_PAGE_LIVE` for
   both campaign ids at once; the UI drops duplicate `CAMPAIGN_OFFER_ID`s (the view is
   segment-grain, this page is offer-grain) and sorts by the Matrix tool's segment-color priority
   order.
3. For each offer's 3 tracking fields (Volume, Quantity-combined, Owner/Approver), the displayed
   value is resolved in this order: (a) `repository.pre_signature_detail()` — a current
   (`IS_CURRENT = TRUE`) `DM_PADM_PRE_SIGNATURE_DETAIL` row for *this* campaign's offer, if one has
   ever been saved; else (b) `repository.previous_pre_signature_detail()` — the previous
   campaign's row for the same `OFFER_RESERVATION_CODE`; else (c) blank.
4. Main and Remail render as two separate, color-coded tables (`ui.type_section_header()`), but
   share one Change Reason box and one **Save tracking fields** button.
5. On Save → `repository.save_pre_signature_detail(session, rows, reason)`, where `rows` can mix
   offers from both campaigns:
   - Groups the payload by `CAMPAIGN_ID`.
   - For each campaign id: `campaign.campaign_status()` is checked first — an `APPROVED` campaign's
     offers are **skipped** (counted, not failed) so the other campaign in the same Save click
     still succeeds.
   - For the campaigns that proceed, **a separate `with transaction(session):` block per campaign
     id** retires the current rows for its offers and inserts new ones, each with `_change_event()`
     logging a `SAVED` entry. This means a Main+Remail Save is **two transactions, not one** — if
     Remail's insert fails after Main's has already committed, Main's save stands.
6. The page also shows a "last saved by/at" line (from the max `CREATED_TS` across
   `pre_signature_detail()`) and a Change audit expander combining `change_history()` across both
   campaign ids, which — because `discover_campaign()`'s `ACM_REFRESHED` events share the same
   `DM_PADM_CHANGE_EVENT` table — doubles as the audit trail for automatic ACM-refresh events, not
   just manual saves.

### 5. Create Segment — new vs. reuse, and the natural-key duplicate check

Create Segment tab, `create_segment.render()`, gated behind `ui.require_campaign()` (campaign must
be activated).

1. Optional: **Sync governed segments from source** → `repository.discover_segments()`, an
   insert-only `MERGE` from `VW_PADM_SEGMENT_SOURCE_CANDIDATE` matched on
   `SOURCE_NAME|SCORE_TYPE|SCORE_MIN|SCORE_MAX` — never touches an existing `DM_PADM_SEGMENT_1`
   row, only adds ones that don't exist yet.
2. User fills the 4 mandatory fields (Source Bureau, Score Type, Score Min, Score Max); the
   segment name is auto-generated from them (`segment_name()` in the tab file, pure Python, not a
   repository call). Score Min/Max are selected together as one exact governed range from
   `DM_PADM_SCORE_RANGE_RULE_1` (a dropdown, not free entry); `validation.validate_score_range()`
   re-checks that exact match server-side.
3. **The duplicate check**: `repository.find_segment(session, score_type, score_min, score_max,
   source_name)` builds the exact same natural key (`segment.segment_key()`) and looks it up
   against `DM_PADM_SEGMENT_1 WHERE ACTIVE_FLAG = TRUE`.
   - If a match exists and is **already on this campaign** → the UI refuses outright ("use Edit
     below").
   - If a match exists but is **not yet on this campaign** → the UI replaces the Create button
     with **Reuse Existing Segment** → `repository.reuse_segment()`.
   - If no match exists → **Create Segment** is enabled → `repository.create_segment()`, which
     re-runs `find_segment()` itself as a server-side guard (so a second browser tab can't race
     past the UI-level check) before inserting.
4. `create_segment()` runs as one `with transaction(session):` block: `INSERT` into
   `DM_PADM_SEGMENT_1` (the new governed segment, `ACTIVE_FLAG = TRUE`), a `CREATED` change event,
   `_ensure_campaign_segment()` (link row into `DM_PADM_CAMPAIGN_SEGMENT_1`), then
   `_insert_allocations()` for whichever offers were chosen in the same form.
   `reuse_segment()` skips the `DM_PADM_SEGMENT_1` insert entirely — it only ever touches the
   campaign-link and allocation tables, never the governed segment definition itself.
5. Editing an existing segment (`edit_segment()` + `set_segment_offers()`, both optimistic-locked
   on `ROW_VERSION`) can only ever change the *optional* fields and offer list — the 4 mandatory
   fields that define the natural key are permanently fixed once created.

### 6. Assumptions — campaign Unit Cost, segment CPP override, and the COALESCE fallback chain

Two separate save paths feed the same downstream view.

**6a. Campaign-level Unit Cost** (Assumptions and CDE Upload tab,
`campaign_assumptions._campaign_level()`):
1. `repository.assumption_definitions()` loads `DM_PADM_ASSUMPTION_DEFINITION`; the UI filters to
   `CAMPAIGN_COLUMN IS NOT NULL` — today that is **Unit Cost alone** (CPP/NBR/Unwind Rate all have
   `CAMPAIGN_COLUMN = NULL`, since they're segment-level only). This single `NOT NULL` filter is
   the entire mechanism that makes the campaign-level form show just one field.
2. If no assumption version exists yet for this campaign, `repository.default_campaign_assumption()`
   prefills from the previous campaign's current version, else the same month last year.
3. On Save → `repository.save_campaign_assumption()`: validates, optimistic-locks on the version
   number shown when the form was rendered, inserts the next `DM_PADM_CAMPAIGN_ASSUMPTION_VERSION`
   row (carrying forward `RATE_ADJUSTMENT`/`SEASONALITY_REDUCTION`/`UNWIND_RATE_ADJUSTMENT` from
   whatever the prior current row had, since the UI never shows those), flips `IS_CURRENT`.

**6b. Segment-level CPP override, from Signature Page** (`signature_page._cpp_section()`):
1. The sign-off proposal's own words: *"CPP: Manual input in signature page."* This is the only
   assumption field editable directly on Signature Page rather than on Assumptions/Segment Viewer.
2. `repository.assumption_definitions()` is filtered down to the single `CPP` row for validation
   (`validation.validate()` against its `MIN_VALUE`/`MAX_VALUE`/`DECIMALS`), fixed this session —
   see the project CLAUDE.md's note that this was a prior validation gap.
3. On Save → `repository.save_segment_cpp_override(session, campaign_id, segment_id, cpp_value,
   reason)`: `_assert_editable()`, reads the segment's current override row via
   `segment_assumption_current()`, carries the other 6 override fields (`UNIT_COST_OVERRIDE`,
   `NBR_OVERRIDE`, `UNWIND_RATE_OVERRIDE`, `RATE_ADJUSTMENT_OVERRIDE`,
   `SEASONALITY_REDUCTION_OVERRIDE`, `UNWIND_RATE_ADJUSTMENT_OVERRIDE`) forward unchanged, inserts
   the next `DM_PADM_SEGMENT_ASSUMPTION_VERSION` row with only `CPP_OVERRIDE` actually new.

**6c. The exact COALESCE chain that picks the value up**, per
`docs/PADM_ARCHITECTURE_REFERENCE.md` §3:
- `VW_PADM_EFFECTIVE_ASSUMPTION` resolves every assumption as `COALESCE(segment override,
  campaign value)` — the general-purpose fallback view `VW_PADM_SEGMENT_CALCULATION_CURRENT`
  reads from for CPP/Unit Cost/NBR/Unwind Rate during the actual calculation.
- `VW_PADM_SIGNATURE_PAGE_LIVE` — what Signature Page and Signature Page 2's Live preview both
  read — resolves **CPP** specifically as `COALESCE(MAX(segment CPP_OVERRIDE), calculated CPP)`:
  the segment override (settable either from Signature Page's own editor in 6b, or from Segment
  Viewer's full form) wins whenever it's set; the calculation engine's own CPP is only a fallback
  before anyone has entered one manually. **Unit Cost** on the same view resolves as
  `COALESCE(MAX(segment override), MAX(campaign value))` — i.e. 6a's save is what makes Unit Cost
  show up on Signature Page at all.

### 7. The daily ACM-change check, and exactly how it connects to Reprocess

Two interchangeable implementations of the identical `MERGE` logic — `sql/acm_update_check.sql`
(a Snowflake Task) and `scripts/check_acm_updates.py` (a plain script for an external scheduler),
because this organization cannot deploy stored procedures/Tasks to production and it's still an
open decision which one actually runs (see the project CLAUDE.md §3). Either way:

1. Runs at 7am America/Los_Angeles (Task) or on whatever schedule an external runner gives the
   script.
2. For every campaign where `ACTIVE_FLAG = TRUE` (i.e. every campaign that has been Activated at
   least once, **at any `STATUS` including `APPROVED`**), compares ACM's own
   `LAST_MODIFIED_DATE`/row-count signature for that campaign's (month, type) against what's
   recorded on `DM_PADM_CAMPAIGN_1`.
3. Where it finds a real difference, it sets `SOURCE_CHANGE_PENDING_FLAG = TRUE` directly on
   `DM_PADM_CAMPAIGN_1` — a plain `UPDATE`/`MERGE`, no application code involved, no
   `DM_PADM_CHANGE_EVENT` row (the audit entry for the actual data change comes later, from
   whichever of `discover_campaign()` or `reprocess_campaign()` the user runs in response).
4. This flag is the *only* thing that connects the daily check to the rest of the app: every tab's
   `ui.header_bar()` reads `campaign["source_change_pending"]` off `campaign_header()` (which
   reads straight off `DM_PADM_CAMPAIGN_1` via `VW_PADM_CAMPAIGN_CURRENT`) and shows the
   `"ACM source data changed... Use Reprocess"` warning; `campaign_creation._status_section()`
   swaps in the Reprocess button in place of nothing (if already active) once this flag is true.
   The check never calls Reprocess itself — it only ever raises the flag; a human has to act on it
   (§3 above walks through what Reprocess then does).

### 8. Signature Page 2 — Run Calculation → Generate → Approve/Reject, and what "immutable" means mechanically

`signature_page_2.render()` / `_actions()`.

1. **Run Calculation** and **Generate** are one button click (`_actions()`'s `generate()` closure
   calls both in sequence, no intermediate UI step):
   - `repository.run_calculation(session, campaign_id)`: refuses if `STATUS == 'APPROVED'` or if
     any cell is missing `EFFECTIVE_CPP`/`BASE_NRR` (i.e. CPP or NBR hasn't been resolved for some
     segment yet — see step 6c's COALESCE chain). If clear, inside one transaction: inserts a new
     `DM_PADM_CALCULATION_RUN` row (`CALCULATION_STATUS = 'STARTED'`), then one
     `DM_PADM_CALCULATION_CELL` row per (segment, tier, times-mailed bucket) copied straight from
     `VW_PADM_SEGMENT_CALCULATION_CURRENT`, then flips the run to `'COMPLETED'`.
   - `repository.generate_signature_page_2(session, campaign_id, run_id)`: refuses unless that
     exact `run_id` is both `COMPLETED` and the campaign's *latest* run (guards against a stale
     browser tab generating from an outdated calculation). Inside its own transaction: inserts the
     next `SIGNATURE_VERSION_NUMBER`'s full row set into `DM_PADM_SIGNATURE_PAGE_2_SNAPSHOT` —
     copied from `VW_PADM_SIGNATURE_PAGE_ALL` filtered to that run — sets `STATUS →
     'PENDING_APPROVAL'`, logs workflow + change events.
   - **What "immutable" means mechanically**: `DM_PADM_SIGNATURE_PAGE_2_SNAPSHOT` rows are never
     `UPDATE`d or re-derived once inserted — every later Generate adds a brand-new
     `SIGNATURE_VERSION_NUMBER`, never touches an earlier one. Nothing in the codebase ever issues
     an `UPDATE ... SET` against this table's calculated columns (only `SNAPSHOT_STATUS` is ever
     updated in place, by `transition_status()`'s Approve/Reject path). A snapshot is the
     literal, frozen SQL-query-result-as-rows at the moment Generate ran; re-running Run
     Calculation afterward changes only the *live* view and a future snapshot, never a past one.
2. **Approve / Reject**, both via `repository.transition_status()` (Part 1 above):
   - **Approve**: requires `STATUS == 'PENDING_APPROVAL'`. Flips the latest snapshot's
     `SNAPSHOT_STATUS → 'APPROVED'`, every current `DM_PADM_SELECTION_SET` row to
     `IS_FINAL = TRUE, STATUS = 'APPROVED'`, then `DM_PADM_CAMPAIGN_1.STATUS → 'APPROVED'`. From
     here every write path in every other tab refuses via `_assert_editable()` /
     `run_calculation()`'s own check / `transition_status()`'s own `from_status == 'APPROVED'`
     guard — **except** `reprocess_campaign()`, which is deliberately exempt (step 3 above).
   - **Reject**: requires `STATUS == 'PENDING_APPROVAL'`. Flips the latest snapshot's
     `SNAPSHOT_STATUS → 'REJECTED'`, then writes two chained `DM_PADM_WORKFLOW_EVENT` rows
     (`PENDING_APPROVAL → REJECTED`, then immediately `REJECTED → DRAFT`) and sets
     `DM_PADM_CAMPAIGN_1.STATUS → 'DRAFT'` directly — `REJECTED` is visible once in workflow
     history but is **never** a value `STATUS` itself holds at rest.

---

## Inconsistencies found while writing this document — resolved

Both found here, both acted on immediately rather than left open:

1. **Four exported `repository` functions had zero call sites anywhere in `tabs/*.py`** (verified
   by `grep -rn` across the whole `padm/` tree). Resolved differently per function, since they
   weren't all the same kind of gap:
   - `campaign.create_and_activate_campaign()` and `segment._working_version()` — genuinely dead:
     no caller anywhere, including from other `repository` functions, and no connection to any
     deferred feature. **Removed**, along with their `repository/__init__.py` re-exports.
   - `assumptions.default_segment_assumption()` and `assumptions.segment_assumption_history()` —
     **kept deliberately**. These are the segment-level equivalents of
     `default_campaign_assumption()` and `campaign_assumption_history()`, both of which Campaign
     Assumptions *does* use (prefill-from-previous-campaign, a version-history expander). Segment
     Viewer has no equivalent prefill or history display today — it was confirmed these two
     functions are the intended hook for that, just never wired into Segment Viewer's UI, which is
     itself deferred (CLAUDE.md §5). Left in place as a known gap for whenever Segment Viewer is
     next worked on, not deleted.
2. **`campaign_assumptions.py`'s empty-definitions error message pointed at a file that doesn't
   exist**: `"DM_PADM_ASSUMPTION_DEFINITION is empty -- run sql/padm_spec_alignment_01_schema.sql."`
   The real file (per `sql/README.md`'s run-order table) is `sql/reference_and_lookup_tables.sql`
   (step 3). **Fixed** — the message now names the real file.
