# Demo Script — Campaign through Segment Viewer

A fixed walkthrough that works regardless of what real ACM data happens to look like on demo day.
Covers every tab from Campaign through Segment Viewer, in the order a real monthly cycle actually
happens. Everything in it is real — nothing here is faked data, except the one explicitly-labeled
demo-only control in step 6, which only flips PADM's own flag and never touches ACM data.

## Before the demo (run once, in order)

1. In Snowsight, re-run these 3 files against `DB_RISK.RISK_SBX` (all re-run safe) so tonight's
   fixes are live — see `sql/README.md` for the full run order if you're deploying from scratch:
   - `sql/print_vendor_rule.sql` (new — creates the Print Vendor lookup)
   - `sql/views_signature_page.sql` (now reads Print Vendor from that lookup instead of a hardcoded
     mapping)
   - `sql/cde_dynamic_upload_objects.sql` (fixes a column reference that would otherwise break
     Segment Viewer's CDE display and the Selection Grid bridge — see step 4 below)
2. Confirm `ENABLE_DEMO_CONTROLS = True` at the top of `padm/tabs/campaign_creation.py` (it is, by
   default, in this delivery) — lets step 6 below work even if ACM genuinely hasn't changed today.
3. Have a campaign ready in DRAFT or IN_PROGRESS for the month you'll demo (Jan 2027, since that's
   the one with real segment/selection data from this engagement — see
   `docs/SQL_VALIDATION_QUERIES.md` query 15 if you want to confirm which months have real data vs.
   only the one-time demo seed). Otherwise step 5 below creates one from scratch.

## 1. Campaign tab

4. Open the **Campaign** tab. Point out the filter row (year, month, type, status, source-change
   status, name search) and **Reset filters**. Expand **Status guide** for the color-coded
   explanation of each status.
5. Select an existing DRAFT/IN_PROGRESS campaign, or use **Search** + **Create Campaign(s)** for a
   fresh month (Main, Remail, and Multiple Account are searched/created together).
6. If it's NEW, click **Activate (snapshot ACM)**.
7. Point at the header card's **Source Status** badge — a separate, distinctly colored field from
   campaign **Status** right next to it.
8. Expand **Check for ACM Source Updates** and click the button — whatever it reports is real, a
   live comparison against ACM. If it doesn't flag anything (ACM genuinely hasn't changed today),
   expand **Demo tools**, enter a reason, and click **Mark as source change pending (demo only)** —
   call out explicitly that this is demo-only and never touches real ACM data.
9. Click **Reprocess** — confirm it pulls a new source version, carries forward segment allocations
   and Pre Signature Page quantities by reservation code, and resets status to DRAFT.

## 2. Pre Signature Page

10. Open **Pre Signature Page**. Point out the combined Main/Remail/Multiple Account table with a
    Campaign Type column, in the Matrix tool's column order and color coding.
11. Edit a Volume, Quantity, or Owner/Approver value (Quantity accepts `50%` or a plain
    number/K/MM like `160k`), enter a reason, save.
12. Expand **Change audit** — the saved row shows real Changed At / Changed By.

## 3. Signature Page

13. Open **Signature Page**. Point out the summary metrics (Offers, Total Quantity, Pending
    Required Inputs, Source Status).
14. Expand **CPP (manual input, per segment)** — enter a CPP value for one segment, save, and show
    it now appears on that segment's row instead of the calculated fallback. Leave it blank and
    save again to show it reverts to the calculated value.
15. Point out the other calculated columns correctly show "pending" until Signature Page 2 runs.
16. Export to Excel — numeric columns stay numeric, not text.

## 4. Create Segment

17. Open **Create Segment**. Pick the campaign's month/year.
18. **New segment**: fill the form under **Create segment** (bureau, score type, the exact governed
    score range shown once you pick both) and click **Create Segment**.
19. **Reused segment, with carried-forward offers**: expand **Carry forward last campaign's
    segments** — for a segment that also existed last month, its suggested offers are pre-selected
    by matching the prior campaign's Reservation Code; adjust the multiselect if needed and click
    **Reuse N segment(s) with selected offers**.
20. **Any governed segment, new to this campaign**: expand **Reuse an existing governed segment**
    and click **Reuse ALL N remaining governed segment(s)** (or pick one via **Reuse Existing
    Segment**).
21. Optional: click **Sync governed segments from source** to show the staged-discovery flow — any
    ambiguous/invalid mailfile rows surface in the review expander below the button instead of
    silently promoting.

## 5. Assumptions and CDE Upload

22. Open **Assumptions and CDE Upload**. Show Unit Cost as the only campaign-level assumption field
    (CPP/NBR/Unwind Rate are segment-level, set on Segment Viewer next).
23. Scroll to **CDE Upload**. Upload the monthly CDE workbook (`.xlsx`) and click **Stage upload** —
    every sheet is classified by content (Score/Times Mailed/count → DATA, Matrix Key/tab reference
    → MATRIX), not by name.
24. Expand **Segment route readiness** — each eligible segment (Main/Remail; Multiple Account is
    excluded by design) shows ROUTED, MISSING, AMBIGUOUS, or NO_MATRIX_KEY. A segment with
    NO_MATRIX_KEY no longer blocks the others from activating (tonight's fix).
25. Once every eligible segment reads ROUTED, enter a reason and click **Activate**.

## 6. Segment Viewer

26. Open **Segment Viewer** and pick one of the segments activated in step 25 (or step 18-20).
27. Point out the segment's CPP/NBR/Unwind Rate inputs, pre-populated from campaign assumptions
    where applicable.
28. Scroll to the CDE section — the activated values from step 25 now show directly (Score Band,
    Times Mailed, Response Model Tier, CRS, Volume, CDE Version, Source), and — the headline fix
    from this pass — the Selection % grid and the calculated grids below it (Marketing Cost, CPA,
    Boards, Unwinds) populate straight from that same upload. No second manual CSV upload needed
    for a segment the dynamic upload already covers.
29. Edit a Selection %, save, and show the calculated grids update.
30. Expand **Selection audit log** — one row per save action, with who/when/reason.

## If something doesn't work live

Don't improvise a fix mid-demo. Note exactly what happened (the error text, which step, which
campaign/segment) and move on to the next step if possible — `docs/TEST_CHECKLIST.md` has the full
manual pass to run afterward, and `docs/SQL_VALIDATION_QUERIES.md` has read-only queries to
diagnose most data issues without guessing.
