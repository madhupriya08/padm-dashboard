"""All SQL access for the PADM dashboard (reads and writes), split by domain into this package's
submodules. Writes run inside db.transaction; every user write carries a CHANGE_REASON and refuses
APPROVED (read-only) campaigns. Every name below is re-exported here so existing call sites
(`from padm import repository` then `repository.<name>(...)`) keep working unchanged -- the split
only reorganizes where each function lives, it doesn't change any function's behavior.

Submodules, one per domain:
  _shared        -- cross-domain helpers (value-list builder, write guard, audit-trail writer)
  campaign       -- Campaign tab: discovery, activation/reprocessing, status workflow
  pre_signature  -- Pre Signature Page
  calculation    -- Signature Page / Signature Page 2 (live view, run+generate)
  assumptions    -- Campaign/segment assumptions, Signature Page's CPP editor
  segment        -- Create Segment and segment master data
  cde_selection  -- Segment Viewer: CDE upload, selection-percentage grid
"""

from ._shared import READ_ONLY_STATUS, STALE_MESSAGE, _assert_editable, _change_event, _values

from .campaign import (
    _ACM_TYPE_FILTER,
    _insert_source_snapshot,
    activate_campaign,
    campaign_candidate,
    campaign_header,
    campaign_status,
    campaigns,
    campaigns_for_month,
    candidate_offers,
    change_history,
    create_and_activate_campaign,
    create_manual_campaign,
    discover_campaign,
    existing_campaign_for_month,
    previous_campaign,
    reprocess_campaign,
    transition_status,
    workflow_history,
)

from .pre_signature import (
    pre_signature_detail,
    previous_pre_signature_detail,
    save_pre_signature_detail,
    signature_live,
    signature_live_for_month,
)

from .calculation import (
    generate_signature_page_2,
    latest_calculation_run,
    run_calculation,
    snapshot_rows,
    snapshot_versions,
)

from .assumptions import (
    assumption_definitions,
    campaign_assumption_current,
    campaign_assumption_history,
    default_campaign_assumption,
    default_segment_assumption,
    save_campaign_assumption,
    save_segment_assumption,
    save_segment_cpp_override,
    segment_assumption_current,
    segment_assumption_history,
)

from .segment import (
    _ensure_campaign_segment,
    _insert_allocations,
    _retire_allocations,
    _working_version,
    campaign_offers,
    campaign_segment_key,
    campaign_segments,
    create_segment,
    discover_segments,
    dropdown_values,
    edit_segment,
    find_segment,
    offer_segment_allocations,
    previous_allocation,
    remove_segment_from_campaign,
    reuse_all_segments,
    reuse_segment,
    save_population_allocation,
    score_range_rules,
    segment_key,
    segments_master,
    set_segment_offers,
    source_names,
    suggested_offers,
)

from .cde_selection import (
    _activate_cde_version,
    _save_selection_set,
    active_cde_batch,
    ensure_working_grid,
    load_cde_version,
    mailfile_cells,
    prior_selection,
    save_selections,
    segment_calculation,
    selection_history,
    selection_working,
)
