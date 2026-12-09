# PADM Sign-Off Dashboard — End-to-End Functional Specification

This is the business-facing, page-by-page spec for everything built so far, through Segment
Viewer. It describes *what the system does and why*, not the code — for implementation detail
(exact functions, SQL, call sites), see `docs/PADM_FUNCTION_FLOW_REFERENCE.md` and
`docs/PADM_ARCHITECTURE_REFERENCE.md`. For a single-sheet-per-topic traceability view, see
`docs/PADM_SSOT.xlsx`. This file is the narrative version of the same truth; when any of these
disagree, the SQL and Python in the repo are what actually runs — report the mismatch, don't
assume this file is right.

## 1. What PADM replaces and how

CreditOne Bank previously ran its monthly direct-mail credit-card acquisition sign-off process as
a manual Excel "Signature Page" workflow. PADM is a governed, auditable Streamlit-in-Snowflake app
that replaces that spreadsheet with a database-backed, versioned, audited equivalent. One campaign
(Main or Remail, same reporting month; Multiple Account is a related but distinct third type)
moves through a fixed lifecycle:

```
Discovery → Activation (ACM snapshot) → Segment allocation → Assumptions/CDE input →
Calculation → Sign-off (Approve/Reject) → [Reprocess reopens any stage if ACM data changes]
```

Every write is versioned (nothing is ever overwritten or hard-deleted) and every write is audited
(who, when, why, before/after values).

## 2. Core conventions that apply to every page

- **Versioning.** Every working-state table carries `IS_CURRENT`, a row version, a mandatory
  `CHANGE_REASON`, and created/updated-by/timestamp. Saving never updates a row in place — it
  inserts a new row and flips the current flag on the old one off. History is always recoverable.
- **Audit trail.** `DM_PADM_CHANGE_EVENT` records every data change (before/after JSON);
  `DM_PADM_WORKFLOW_EVENT` records every status transition. Every write path writes to one of
  these — there is no "quiet" write anywhere in the app.
- **No stored procedures or Snowflake Tasks.** The organization cannot deploy either to
  production. All write logic is direct Python/SQL, wrapped in an explicit database transaction,
  in `padm/repository/<domain>.py`.
- **Access control.** A flat allowlist (`DM_PADM_DASHBOARD_ACCESS`) checked against the logged-in
  user's email (`CURRENT_USER()`), not Snowflake role grants.
- **Status model.** `NEW → DRAFT → IN_PROGRESS → PENDING_APPROVAL → APPROVED`. `REJECTED` is a
  workflow *event*, never a resting status — rejecting always bounces a campaign straight back to
  `DRAFT`. `APPROVED` is hard read-only everywhere **except** Reprocess, which can pull an approved
  campaign back to `DRAFT` if the underlying ACM data changed after approval.
- **Source-change tracking.** A separate flag (`SOURCE_CHANGE_PENDING_FLAG`), distinct from
  campaign status, tracks whether ACM's source data has changed since this campaign's last
  snapshot. A daily check (7am Pacific) sets this flag for any activated campaign, any status.

## 3. Campaign (tab 1)

**Purpose.** Discover what ACM has for a reporting month, create a campaign record from it (or a
placeholder if ACM has nothing yet), activate it (freezing a snapshot of ACM's offers), and manage
its status through the sign-off lifecycle.

**Discovery.** Searching a month/year queries ACM (`CSTONE_BIZ.REFERENCE`) through a mandatory
filter: program code not starting with `W`, reservation code ≤ 6 characters, channel = Mail,
offer status Active or Working (never Removed). Main, Remail, and Multiple Account are searched
and created together for the chosen month, each independently (a month can have any subset of the
three).

**Activation.** Snapshots ACM's current offers into `DM_PADM_CAMPAIGN_OFFER` under a new
`DM_PADM_CAMPAIGN_SOURCE_VERSION`. This is the only point where live ACM data is copied into
PADM's own governed tables — everything downstream reads this snapshot, not ACM directly, until
the next Activate or Reprocess.

**Reprocess.** When ACM's data changes after a campaign is already activated (flagged by the daily
check, or on demand via "Check for ACM Source Updates"), Reprocess pulls a fresh ACM snapshot as a
new source version, and carries forward:
- Segment allocations (which offers are assigned to which segment)
- Pre Signature Page quantities
— both matched by `OFFER_RESERVATION_CODE` (not `CAMPAIGN_OFFER_ID`, which is not stable across
snapshots — an offer can get a new internal ID on a new ACM pull even though it's the same real
offer). Reprocess resets `STATUS` to `DRAFT` regardless of what status the campaign was in before,
including `APPROVED` — this is the one documented way an approved campaign can be reopened. A
before/after diff of what actually changed is shown and recorded to the audit trail
(`DM_PADM_ACM_REFRESH` / `DM_PADM_ACM_REFRESH_CHANGE`).

**Status workflow.** `Activate` moves `NEW → DRAFT`. "Start working version" / "Save as new
working version" moves `DRAFT → IN_PROGRESS` and increments a working-version counter (separate
from the ACM source-version counter). Approve/Reject happen on Signature Page 2, not here.

**Edge cases handled:** a month with no ACM data yet creates a placeholder (`NEW`) campaign
instead of failing; bulk-activate and bulk-reprocess operate over a multi-select of campaigns,
each as its own atomic operation (one failure doesn't roll back the others); a stale filtered-row
selection index (from switching filters mid-session) is guarded rather than indexing out of range.

## 4. Pre Signature Page

**Purpose.** An early-stage estimate of available volume and planned quantity per offer, before
segments or calculations exist — the first thing filled in after activation.

**Scope.** Independent month/year picker (defaults to the active campaign's month, but can browse
any month). Main, Remail, and Multiple Account for that month show as **one combined table**, with
a Campaign Type column distinguishing them, in the Matrix Creation Tool's column order and
color-coded by segment (same color chain used on the Matrix tool and Segment Viewer).

**Editable fields (3):** Volume (entered once per color-coded section, in the first row only — a
hard rule, not a UI quirk, since a section's volume is one real-world number shared by every offer
in it), Quantity (one combined box: a trailing `%` means a percentage of that row's Volume, a
plain number or `K`/`MM` shorthand like `160k`/`2.7mm` means a flat quantity), and Owner/Approver.

**Carry-forward.** A new month's Pre Signature Page pre-fills from the prior month's matching offer
(by reservation code) until something is explicitly saved for the current month.

**Read-only enforcement.** An `APPROVED` (locked) campaign's grid is genuinely read-only — no cell
can be edited, not just "Save is disabled while the cells still look editable."

**Audit.** A "last saved by/at" line, plus a change-audit expander showing both manual saves and
automatic ACM-refresh events, scoped to this page's own entries only (not every change on the
campaign).

## 5. Signature Page

**Purpose.** A live, read-only view of the current state of every segment's numbers, in the Matrix
Creation Tool's exact column order — the page a reviewer actually reads during sign-off, before
Signature Page 2 freezes a snapshot of it.

**The one manual input: CPP.** Per the original sign-off proposal's own wording ("CPP: Manual input
in signature page"), CPP is entered directly on this page, per segment — not calculated, not
editable anywhere else. A blank override falls back to the calculated CPP (weighted by selected
quantity and effective CPP across that segment's offers). This section was fully wired up to its
backend this pass (it previously had the saving function built but never called from any page).

**Calculated columns** (Quantity, NBR, Boards, Marketing Expense, Unwind Rate, Pre/Post-Unwind CPA,
etc.) read from `VW_PADM_SEGMENT_CALCULATION_CURRENT`, which in turn reads the Selection Grid
(Segment Viewer) — on this live view they show "pending" until Signature Page 2 actually runs a
calculation; they are never silently shown as zero.

**Export.** Download to Excel with numeric columns as real numeric cells, not text.

## 6. Create Segment

**Purpose.** Build or reuse the governed segments a campaign's offers get allocated into.

**Shared segment master.** `DM_PADM_SEGMENT_1` is one persistent table across *all* campaigns, not
per-campaign — a segment created for one month's Main campaign is the same row reused by a later
month, by Remail, by a different reporting year. `DM_PADM_CAMPAIGN_SEGMENT_1` is the per-campaign
link table that says "this campaign uses this shared segment." A segment's identity (its natural
key) is 9 fields: Source Bureau, Score Type, Score Min, Score Max, Prospect Type, Network, MLA,
Response Model Type, Risk Score Type — all mandatory except Annual Fee, which is deliberately
optional (confirmed decision, not a gap). Creating a segment whose natural key already exists
reuses the existing row instead of creating a duplicate.

**Discovery (staged).** Syncing from the mailfile source stages every candidate into
`DM_PADM_SEGMENT_DISCOVERY_STAGE` first, classifies each as `NEW_SEGMENT` / `EXACT_EXISTING_MATCH`
/ `AMBIGUOUS_MATCH` / `INVALID_DEFINITION`, and only promotes `NEW_SEGMENT` rows into the governed
master. Ambiguous or invalid rows never silently auto-promote — they surface in a review expander
for a human to resolve.

**Reuse with offer carry-forward.** Reusing a segment from the prior campaign now also carries
forward that segment's specific offer allocation, matched by `OFFER_RESERVATION_CODE` — pre-
selected in a multiselect the user can still adjust before confirming, so nothing is carried or
dropped silently.

**CDE routing key.** Every segment (whether created manually or discovered) gets a
`CDE_MATRIX_KEY` auto-assigned at creation time (a deterministic formula from segment name, score,
annual fee, and CRS score) — this is what the CDE Upload pipeline (section 8) uses to route a
workbook's values to the right segment. A segment is never routable in CDE Upload without one.

## 7. Assumptions and CDE Upload

**Campaign-level assumption.** Unit Cost is the only assumption set at the campaign level. CPP,
NBR, and Unwind Rate are segment-level only — set on Segment Viewer, per segment, never here.

**CDE Upload (the dynamic pipeline).** A real, built feature — not a placeholder. One raw monthly
workbook is uploaded once:
1. **Classify every sheet by content**, never by name or a fixed layout: a sheet with a Score
   column, a Times Mailed column, and a count column is a **DATA** sheet; a sheet with a Matrix Key
   column and a tab/sheet-reference column is the **MATRIX** sheet. Anything matching neither shape
   is `IGNORED`.
2. **Validate every Data-sheet row**: Score and Times Mailed are required, the count must be a
   non-negative number, and an exact duplicate (same sheet + score + times mailed + tier + CRS) is
   rejected rather than silently overwriting the first occurrence.
3. **Route each Matrix row** to a Data sheet by its tab-reference value: an exact sheet-name match
   wins; failing that, a *unique* prefix match wins; two or more equally-good matches is reported
   as ambiguous rather than guessed.
4. **Resolve segment routes**: each campaign's current Main/Remail segments (Multiple Account is
   excluded — no CDE route or value is ever produced for it) are matched to a Matrix row by
   `CDE_MATRIX_KEY`.
5. **Activate** is only allowed once every *eligible* segment (one with a real `CDE_MATRIX_KEY`) is
   routed and zero rows were rejected during staging. A segment with no `CDE_MATRIX_KEY` at all is
   a data gap on that segment, not this upload — it's excluded from the blocking check (so it can't
   hold up every other, properly keyed segment) but still shows as a warning.

**Still open:** a complete real production workbook to validate the full pipeline against end to
end (today's reference file only covers a subset of the expected Data sheets), and whether CDE
replacement should be scoped per-campaign (today's default) or month-atomic.

## 8. Segment Viewer

**Purpose.** Where segment-level CPP/NBR/Unwind Rate and other overrides are entered, and where
CDE volume is turned into a Selection % and, from there, into every downstream calculated number.

**Two CDE sources, now bridged.** There have always been two ways CDE data reaches a segment: (1)
a legacy single-segment CSV/Excel upload directly on this page (strict TRM10 tier validation), and
(2) the dynamic multi-sheet CDE Upload pipeline from section 7. Until this pass, only (1) ever fed
the Selection Grid — uploading via (2) had no visible effect downstream. Now:
- The CDE section shows the dynamic upload's **activated** values directly (Score Band, Times
  Mailed, Response Model Tier, CRS, Volume, CDE Version, Source) when they exist for that segment.
- The Selection % grid, and every calculated grid below it (Marketing Cost, CPA, Boards, Expected
  Unwinds), now reads from the dynamic upload first, falling back to the legacy CSV path only for
  a segment the dynamic upload doesn't usably cover.
- This is a non-destructive bridge: nothing that worked via the legacy path before stops working.

**Selection %.** A user-entered percentage per (Response Model Tier, Times Mailed bucket) cell,
pre-populated from the prior month's saved selection where one exists. Every downstream number
(Selected Quantity, Booked volume, Marketing/Booking Cost, CPA, Expected Unwinds, both pre- and
post-unwind) is a direct function of this grid plus the campaign/segment assumptions — the full
formula chain is in `padm/formulas.py` and documented function-by-function in
`docs/PADM_FUNCTION_FLOW_REFERENCE.md`.

**Known, accepted gap.** NBR and Unwind Rate still have no dedicated entry point for a brand-new
campaign with no prior history to carry forward from — a deliberate, documented limitation, not an
undiscovered bug.

## 9. Downstream (preserved, not expanded this pass)

- **Population Description** — functional as originally specified; grouping/selection/segment
  dropdown behavior unchanged.
- **Signature Page 2** — Run Calculation (writes `VW_PADM_SEGMENT_CALCULATION_CURRENT`'s numbers
  into an immutable snapshot) → Generate → Approve/Reject. Reject always bounces back to `DRAFT`.

## 10. What's deliberately out of scope right now

See CLAUDE.md section 5 (Future Scope) and section 6 (Open Business Decisions) for the full,
current list with reasoning — summarized: Underwriting Flag automation (wanted, blocked on real
lookup data), a wider free-form segment-identity field, the historical (pre-Jan-2027) offer-to-
segment backfill (blocked on confirming real column lists, not guessed), and several items the
original sign-off proposal itself left open (Campaign Type derivation logic, the 105 Report as a
data source, Finance Extract requirements, the final role/permission matrix).
