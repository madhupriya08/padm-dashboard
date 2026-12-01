# Demo Script — Deterministic Walkthrough

A fixed path through the app that shows every fix and feature from this pass, in an order that
always works regardless of what real ACM data happens to look like on demo day.

## Setup (do this before the audience arrives)

- Have a campaign ready in DRAFT or IN_PROGRESS status for the month you'll demo, if you want to
  skip straight to Reprocess without waiting on Create+Activate live. Otherwise step 2 below
  creates one from scratch.
- Confirm `ENABLE_DEMO_CONTROLS = True` is still set at the top of `padm/tabs/campaign_creation.py`
  (it is, by default, in this delivery) — this is what lets step 6 work even if the real ACM data
  hasn't changed today.

## Walkthrough

1. **Show Campaign filters and status guide.** Open the Campaign tab. Point out the full filter
   row (year, month, type, status, source-change status, name search) and the Reset filters
   button. Expand "Status guide" and read the color-coded explanation for each status.
2. **Select or create a Draft campaign.** Either click an existing DRAFT row, or use Search +
   Create Campaign(s) for a fresh month.
3. **Activate it.** If it's NEW, click Activate (snapshot ACM).
4. **Show source version and source-change status.** Point at the header card's "Source Status"
   badge — note it's a separate, distinctly colored field from the campaign Status badge right
   next to it.
5. **Run the real ACM source-update check.** Expand "Check for ACM Source Updates" and click the
   button. Whatever it reports is real — it actually compared ACM's latest data against what this
   campaign last saw.
6. **If necessary, use the demo-only source-change control.** If step 5 didn't flag your campaign
   (because the real ACM source genuinely hasn't changed), expand "Demo tools" under the status
   section, enter a reason, and click "Mark as source change pending (demo only)". Call out
   explicitly that this is a demo-only control, gated behind a flag, and never touches real ACM
   data — it only flips PADM's own flag so Reprocess has something to do.
7. **Show the source-change badge and explanation.** The badge now reads "New ACM data available.
   Reprocess required." in orange.
8. **Reprocess the campaign.** Click Reprocess, confirm it pulls a new source version and resets
   status to DRAFT.
9. **Open Pre Signature Page.**
10. **Show fixed Mail Date.** Point out the Mail Date column reads a clean `YYYY-MM-DD` — this used
    to show the literal text `[object Object]` before this pass's fix.
11. **Show Volume once per section.** Point out Volume is blank on every row of a color-coded
    section except the first.
12. **Edit and save tracking fields.** Change a Quantity or Owner/Approver value, enter a reason,
    save.
13. **Show complete audit information.** Open "Change audit" — the saved row shows real Changed At
    and Changed By values.
14. **Expand and collapse the Pre Sig tables.** Toggle "Expand table" on one of the Main/Remail
    tables.
15. **Open Signature Page.**
16. **Show summary metrics.** Point out Offers, Total Quantity, Pending Required Inputs, and
    Source Status above the grid.
17. **Expand the Signature Page grid.** Toggle "Expand table".
18. **Show CPP manual-input behavior and pending calculated fields.** Point out CPP is editable,
    while other calculated columns correctly show "pending" until Signature Page 2 runs.
19. **Export to Excel.** Download and open it — note numeric values stay numeric, not text.
20. **Show the final audit trail.** Back on the Campaign tab, expand "Workflow history" — point
    out every status transition now has a real Who and When, not `None`.
