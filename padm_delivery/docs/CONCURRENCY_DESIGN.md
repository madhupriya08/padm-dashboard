# Concurrent-User Change Notification — Design (Deferred Implementation)

**Status: not implemented this pass.** Per the build spec's own explicit instruction — "If this
cannot be completed safely in Sprint 3, include the database-ready design and clearly mark it as
the first item after Sprint 3. Do not implement a partial notification that gives false
confidence." — this is a design document, not working code. Building it half-correctly under a
demo-tomorrow deadline risked destabilizing the three pages (Campaign, Pre Signature Page,
Signature Page) that *did* need to work reliably today. This is the first item to pick up after
the demo.

## Why a lightweight optimistic-concurrency check, not locking

Two people could have a campaign open at once. Snowflake has no row-locking primitive exposed to
this app's write pattern (every write is an INSERT of a new version, not an UPDATE-in-place lock),
so the right fit is **optimistic concurrency**: detect a conflict at save time rather than
preventing one up front.

## The mechanism

1. **On load.** When a campaign page is opened (Campaign, Pre Signature Page, or Signature Page),
   store the campaign's latest change/version timestamp in Streamlit session state:
   `st.session_state[f"campaign_version_seen_{campaign_id}"] = <timestamp>`. The source for this
   timestamp is `DM_PADM_CAMPAIGN_1.UPDATED_TS` (already maintained on every write) — simplest
   single source of truth, rather than tracking every child table separately.

2. **Before saving, or whenever the page reruns.** Re-fetch the current `UPDATED_TS` from the
   database for that campaign and compare it to the session-stored value.

3. **If the database value is newer than the session's loaded value:** show, prominently (not
   buried in a caption):
   > **Newer campaign data is available. Refresh before making additional changes.**
   > Last changed: `<EVENT_TS>` by `<EVENT_BY>`.

   The exact changed-by/changed-at values come from the most recent row in
   `DM_PADM_CHANGE_EVENT` or `DM_PADM_WORKFLOW_EVENT` for that campaign (whichever is more
   recent), joined by `CAMPAIGN_ID`.

4. **Before writing.** Every save path (`save_pre_signature_detail`, `save_campaign_assumption`,
   `save_segment_assumption`, `save_segment_cpp_override`, `transition_status`, `activate_campaign`,
   `reprocess_campaign`) re-checks the version immediately before its own transaction commits —
   not just once when the page loaded, since a user could sit on a page for a while. If the
   database version no longer matches what the session believes is current, the save is refused
   with the same message, before any row is written. This re-check belongs *inside* the existing
   `with transaction(session):` block for each of those functions, using the same pattern
   `assumptions.py` already uses for `expected_version`/`STALE_MESSAGE` on assumption saves — that
   pattern is the closest existing precedent and should be generalized, not reinvented.

5. **No auto-merge.** If a conflict is detected, the user is told to refresh and reapply their
   change manually. This app never attempts to merge two sets of manual edits automatically —
   per the spec, that's explicitly out of scope and risks silently discarding one person's input.

## Where this plugs into the existing codebase

- `ui.py`: a new `check_stale(session, campaign_id)` helper, called at the top of each of the
  three pages' `render()` functions, mirroring how `ui.campaign_context()` already centralizes
  campaign-loading logic.
- Each save-path repository function: one additional `SELECT UPDATED_TS FROM DM_PADM_CAMPAIGN_1
  WHERE CAMPAIGN_ID = ?` immediately inside its transaction, compared against a new
  `expected_campaign_version` parameter threaded through from the UI (same shape as the existing
  `expected_version` parameter on the assumption-save functions).
- UI call sites: each `ui.run_action(...)` call that saves data needs to pass the session's stored
  `campaign_version_seen` value through to the repository function, and each page's `render()`
  needs to call `check_stale()` and display the warning banner before showing any edit controls.

## Known risk if built in a rush

The riskiest part is wiring `expected_campaign_version` through every existing save call site
without missing one (a missed site silently has no conflict protection) or getting the comparison
backwards (which would either block all saves spuriously, or protect nothing). This needs careful,
unhurried testing against two real concurrent sessions before shipping — exactly the kind of
testing that was not available in the time before this demo.
