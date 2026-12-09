import streamlit as st

from padm import repository, ui, validation
from padm.formulas import TIMES_MAILED_BUCKETS

SCOPE = "create_segment"
DEFAULT_SOURCES = ["EXPERIAN", "TRANSUNION"]
SOURCE_SCORE_TYPES = {
    "EXPERIAN": ["VS3", "VS4", "LIFT"],
    "TRANSUNION": ["VS3", "VS4"],
}
NONE = "— none —"

# Every segment-identity field is mandatory except Annual Fee -- a segment is considered unique by
# any change across this full combination (see segment_key() in repository/segment.py), not just the
# original 4 fields (Source Bureau, Score Type, Score Min, Score Max). Like those original 4, these
# are fixed at creation (not editable afterwards) -- only Annual Fee can still be changed later.
MANDATORY_EXTRA_FIELDS = [
    ("NETWORK", "Network", "NETWORK"),
    ("MLA_FLAG", "MLA", ["Y", "N"]),
    ("RISK_SCORE_TYPE", "Risk Score Type", "CRS_MODEL"),
    ("RESPONSE_MODEL_TYPE", "Response Model Type", "RESPONSE_MODEL_TYPE"),
    ("PROSPECT_SEGMENT_TYPE", "Prospect Type", ["PROSPECTING", "RETARGETING"]),
]
OPTIONAL_FIELDS = [
    ("ANNUAL_FEE", "Annual Fee", "ANNUAL_FEE"),
]


def segment_name(score_type, score_min, score_max, source):
    if not score_type or score_min is None or score_max is None or not source:
        return ""
    return f"{score_type} {int(score_min)}-{int(score_max)} {source}".upper()


def _text(value):
    return value if isinstance(value, str) and value else None


def _offer_label(offers, allocations=None):
    lookup = offers.set_index("CAMPAIGN_OFFER_ID")
    counts = allocations["CAMPAIGN_OFFER_ID"].value_counts().to_dict() if allocations is not None else {}

    def label(oid):
        if oid not in lookup.index:
            return str(oid)
        base = f"{lookup.loc[oid, 'OFFER_RESERVATION_CODE']} · {lookup.loc[oid, 'OFFER_DESCRIPTION'] or ''}"
        n = counts.get(oid, 0)
        return f"{base} (on {n} segment{'s' if n != 1 else ''})" if n else base
    return label


def _optional_inputs(dropdowns, key, defaults=None, disabled=False):
    defaults = defaults or {}
    values = {}
    cols = st.columns(3)
    for i, (field, label, source) in enumerate(OPTIONAL_FIELDS):
        options = source if isinstance(source, list) else dropdowns.get(source, [])
        current = _text(defaults.get(field))
        options = [NONE] + sorted({str(o) for o in options} | ({current} if current else set()))
        choice = cols[i % 3].selectbox(label, options, index=options.index(current) if current in options else 0,
                                         key=f"{key}_{field}", disabled=disabled)
        values[field] = None if choice == NONE else choice
    return values


def _mandatory_inputs(dropdowns, key, defaults=None, disabled=False):
    """Like _optional_inputs(), but for fields that are part of segment identity -- no blank
    option. If a field's dropdown genuinely has no values yet (nothing mailed in the governing
    60-day window for it), that's surfaced as a warning and the field is reported missing rather
    than silently defaulting to something, so the caller can block Create until it's resolved."""
    defaults = defaults or {}
    values, missing = {}, []
    cols = st.columns(3)
    for i, (field, label, source) in enumerate(MANDATORY_EXTRA_FIELDS):
        options = source if isinstance(source, list) else dropdowns.get(source, [])
        current = _text(defaults.get(field))
        options = sorted({str(o) for o in options} | ({current} if current else set()))
        if not options:
            cols[i % 3].warning(f"No values available yet for **{label}** -- check "
                                 "VW_PADM_SEGMENT_DROPDOWN_60D.", icon=":material/warning:")
            missing.append(label)
            continue
        choice = cols[i % 3].selectbox(f"{label} *", options, index=options.index(current) if current in options else 0,
                                         key=f"{key}_{field}", disabled=disabled)
        values[field] = choice
    return values, missing


def _create_form(session, campaign, offers, allocations, dropdowns):
    locked = campaign["locked"]
    rules = repository.score_range_rules(session)
    sources = sorted(set(repository.source_names(session)["SOURCE_NAME"].tolist()) | set(DEFAULT_SOURCES))
    all_score_types = sorted(rules["SCORE_TYPE"].dropna().unique().tolist())

    st.subheader("Create segment")
    if not all_score_types:
        st.warning("No active score-range rules in DM_PADM_SCORE_RANGE_RULE_1 -- add one before creating segments.")
        return
    with st.container(border=True):
        st.markdown("**Mandatory fields** (*)")
        c1, c2, c3 = st.columns(3)
        source = c1.selectbox("Prospect Source Bureau *", sources, key="cs_source", disabled=locked)
        allowed = SOURCE_SCORE_TYPES.get(source)
        score_types = [t for t in all_score_types if t in allowed] if allowed else all_score_types
        if not score_types:
            st.warning(f"No active score-range rules for {source} yet in DM_PADM_SCORE_RANGE_RULE_1.")
            return
        score_type = c2.selectbox("Bureau Score Type *", score_types, key=f"cs_score_type_{source}", disabled=locked)
        type_rules = rules[rules["SCORE_TYPE"] == score_type].sort_values("SCORE_MIN")
        range_rows = list(type_rules.itertuples())
        if not range_rows:
            st.warning(f"No active score-range rules for {source}/{score_type} yet in DM_PADM_SCORE_RANGE_RULE_1.")
            return
        # Governed ranges only -- no arbitrary contained range is a valid segment boundary.
        range_choice = c3.selectbox(
            "Score Range *", range_rows,
            format_func=lambda r: f"{r.SCORE_RANGE_CODE} ({int(r.SCORE_MIN)}-{int(r.SCORE_MAX)})",
            key=f"cs_range_{source}_{score_type}", disabled=locked,
        )
        score_min, score_max = int(range_choice.SCORE_MIN), int(range_choice.SCORE_MAX)
        range_error = validation.validate_score_range(score_min, score_max, type_rules)
        if range_error:
            st.error(range_error)
        with st.expander(f"Valid score ranges for {source} / {score_type}"):
            st.dataframe(type_rules[["SCORE_RANGE_CODE", "SCORE_MIN", "SCORE_MAX"]]
                         .rename(columns={"SCORE_RANGE_CODE": "Range Code", "SCORE_MIN": "Min",
                                          "SCORE_MAX": "Max"}), hide_index=True)
        name = segment_name(score_type, score_min, score_max, source)
        st.text_input("Segment name (auto-generated)", value=name, disabled=True, key=f"cs_name_{name}")

        st.markdown("**Additional mandatory fields** (*, values mailed in the last 60 days) -- "
                     "fixed at creation, same as the fields above.")
        mandatory, missing_mandatory = _mandatory_inputs(dropdowns, "cs_mand", disabled=locked)
        if missing_mandatory:
            st.error(f"Can't create a segment yet -- no values available for: {', '.join(missing_mandatory)}.")

        st.markdown("**Optional fields**")
        optional = _optional_inputs(dropdowns, "cs_opt", disabled=locked)
        times_mailed = st.multiselect("Times Mailed", TIMES_MAILED_BUCKETS, key="cs_tm", disabled=locked)

    existing = (repository.find_segment(session, score_type, score_min, score_max, source,
                                         mandatory.get("PROSPECT_SEGMENT_TYPE"), mandatory.get("NETWORK"),
                                         mandatory.get("MLA_FLAG"), mandatory.get("RESPONSE_MODEL_TYPE"),
                                         mandatory.get("RISK_SCORE_TYPE"))
                if not range_error and not missing_mandatory else None)
    existing_id = existing.iloc[0]["SEGMENT_ID"] if existing is not None and not existing.empty else None
    on_campaign = existing_id is not None and existing_id in set(repository.campaign_segments(session, campaign["id"])["SEGMENT_ID"])

    suggested = repository.suggested_offers(session, campaign["id"], existing_id)
    st.markdown("**Offer allocation** -- all offers of this campaign (an offer may belong to more than one segment)")
    if suggested:
        st.caption(f"{len(suggested)} offer(s) pre-suggested from earlier campaigns of this segment -- keep or change.")
    selected = st.multiselect(
        "Offers", offers["CAMPAIGN_OFFER_ID"].tolist(), default=[o for o in suggested if o in set(offers["CAMPAIGN_OFFER_ID"])],
        format_func=_offer_label(offers, allocations), key=f"cs_offers_{existing_id}", disabled=locked,
    )

    reason = ui.reason_input("cs_reason", disabled=locked)
    if existing_id is not None:
        if on_campaign:
            st.warning(f"Segment **{name}** already exists and is on this campaign -- use Edit below.")
            return
        st.warning(f"Segment **{name}** already exists (duplicate mandatory fields). Reuse it instead.")
        if st.button("Reuse Existing Segment", type="primary", icon=":material/recycling:", disabled=locked, key="cs_reuse"):
            if ui.require_reason(reason):
                ui.run_action(SCOPE, lambda: repository.reuse_segment(session, campaign["id"], existing_id, selected, reason.strip()),
                              f"Segment {name} added to the campaign with {len(selected)} offer(s).")
        return
    if st.button("Create Segment", type="primary", icon=":material/add:",
                  disabled=locked or bool(range_error) or bool(missing_mandatory), key="cs_create"):
        if ui.require_reason(reason):
            fields = {"SEGMENT_NAME": name, "SOURCE_NAME": source, "SCORE_TYPE": score_type,
                      "SCORE_MIN": score_min, "SCORE_MAX": score_max, "MAIL_REMAIL": campaign["type"],
                      "TIMES_MAILED_FILTER": times_mailed, **mandatory, **optional}
            ui.run_action(SCOPE, lambda: repository.create_segment(session, campaign["id"], fields, selected, reason.strip()),
                          f"Segment {name} created with {len(selected)} offer(s).")


def _reuse_previous(session, campaign, offers, allocations, segments):
    prior_segments = repository.previous_campaign_segments(session, campaign["id"])
    if prior_segments is None:
        return
    carry = prior_segments[~prior_segments["SEGMENT_ID"].isin(segments["SEGMENT_ID"])]
    with st.expander(f"Carry forward last campaign's segments ({len(carry)} not yet on this campaign)",
                      expanded=not carry.empty):
        if carry.empty:
            st.caption("Every segment from this campaign's predecessor is already on this campaign.")
            return
        st.caption("These were on the immediately preceding campaign of the same type. Offers are "
                   "matched to this campaign by Reservation Code and pre-selected below -- review, "
                   "add or remove before reusing (an unmatched prior offer or an offer new to this "
                   "campaign is never auto-selected). Change a segment's optional fields after "
                   "reusing it via Edit below, or create a new segment instead via the form above.")
        offer_ids = set(offers["CAMPAIGN_OFFER_ID"])
        label = _offer_label(offers, allocations)
        chosen = {}
        for _, seg in carry.iterrows():
            segment_id = seg["SEGMENT_ID"]
            suggested = [o for o in repository.suggested_offers(session, campaign["id"], segment_id) if o in offer_ids]
            with st.container(border=True):
                st.markdown(f"**{seg['SEGMENT_NAME']}** -- {int(seg['OFFER_COUNT'])} offer(s) on predecessor campaign")
                chosen[segment_id] = st.multiselect(
                    "Offers to carry forward", offers["CAMPAIGN_OFFER_ID"].tolist(), default=suggested,
                    format_func=label, key=f"cs_reuse_prev_offers_{segment_id}", disabled=campaign["locked"],
                )
        reason = ui.reason_input("cs_reuse_prev_reason", disabled=campaign["locked"])
        if st.button(f"Reuse {len(carry)} segment(s) with selected offers", icon=":material/history:",
                      disabled=campaign["locked"], key="cs_reuse_prev_btn"):
            if ui.require_reason(reason):
                ui.run_action(SCOPE, lambda: repository.reuse_segments_with_offers(
                    session, campaign["id"], chosen, reason.strip()),
                    lambda n: f"{n} segment(s) carried forward from last campaign, offers pre-matched by Reservation Code.")


def _reuse_any(session, campaign, offers, allocations, segments):
    _reuse_previous(session, campaign, offers, allocations, segments)
    master = repository.segments_master(session)
    candidates = master[~master["SEGMENT_ID"].isin(segments["SEGMENT_ID"])]
    with st.expander("Reuse an existing governed segment"):
        if candidates.empty:
            st.caption("Every governed segment is already on this campaign.")
            return
        st.caption(f"{len(candidates)} governed segment(s) not yet on this campaign "
                   "(e.g. just added via \"Sync governed segments from source\").")
        bulk_reason = ui.reason_input("cs_reuse_all_reason", disabled=campaign["locked"])
        if st.button(f"Reuse ALL {len(candidates)} remaining governed segment(s)", icon=":material/playlist_add:",
                      disabled=campaign["locked"], key="cs_reuse_all_btn"):
            if ui.require_reason(bulk_reason):
                ui.run_action(SCOPE, lambda: repository.reuse_all_segments(
                    session, campaign["id"], candidates["SEGMENT_ID"].tolist(), bulk_reason.strip()),
                    lambda n: f"{n} segment(s) added to the campaign. Allocate offers to each via Edit below.")
        st.divider()
        st.caption("Or reuse one at a time with offers chosen up front:")
        segment_id = st.selectbox("Segment", candidates["SEGMENT_ID"].tolist(),
                                   format_func=lambda s: candidates.set_index("SEGMENT_ID").loc[s, "SEGMENT_NAME"],
                                   key="cs_reuse_any")
        suggested = [o for o in repository.suggested_offers(session, campaign["id"], segment_id)
                     if o in set(offers["CAMPAIGN_OFFER_ID"])]
        selected = st.multiselect("Offers", offers["CAMPAIGN_OFFER_ID"].tolist(), default=suggested,
                                   format_func=_offer_label(offers, allocations), key=f"cs_reuse_any_offers_{segment_id}",
                                   disabled=campaign["locked"])
        reason = ui.reason_input("cs_reuse_any_reason", disabled=campaign["locked"])
        if st.button("Reuse Existing Segment", disabled=campaign["locked"], key="cs_reuse_any_btn"):
            if ui.require_reason(reason):
                ui.run_action(SCOPE, lambda: repository.reuse_segment(session, campaign["id"], segment_id, selected, reason.strip()),
                              "Segment added to the campaign.")


def _campaign_segments(session, campaign, offers, allocations, dropdowns):
    st.subheader("Segments on this campaign")
    segments = repository.campaign_segments(session, campaign["id"])
    _reuse_any(session, campaign, offers, allocations, segments)
    if segments.empty:
        st.caption("No segments yet.")
        return
    st.dataframe(segments[["SEGMENT_NAME", "SOURCE_NAME", "SCORE_TYPE", "SCORE_MIN", "SCORE_MAX", "PROSPECT_SEGMENT_TYPE",
                            "ANNUAL_FEE", "NETWORK", "OFFER_COUNT", "UPDATED_BY", "UPDATED_TS"]],
                 hide_index=True, key="cs_segment_table")

    locked = campaign["locked"]
    segment_id = st.selectbox("Edit / remove segment", segments["SEGMENT_ID"].tolist(),
                               format_func=lambda s: segments.set_index("SEGMENT_ID").loc[s, "SEGMENT_NAME"], key="cs_edit_pick")
    segment = segments.set_index("SEGMENT_ID").loc[segment_id]
    with st.container(border=True):
        st.caption("Mandatory fields (including Network, MLA, Risk Score Type, Response Model Type, and "
                   "Prospect Type) define the governed segment and its name, so they are fixed. Only Annual "
                   "Fee and offers can be edited here. An offer may belong to more than one segment -- this "
                   "list only changes this segment's own links.")
        changes = _optional_inputs(dropdowns, f"cs_edit_{segment_id}_{segment['ROW_VERSION']}",
                                    defaults=segment.to_dict(), disabled=locked)
        changed = {k: v for k, v in changes.items() if _text(v) != _text(segment.get(k))}
        current = allocations[allocations["SEGMENT_ID"] == segment_id]["CAMPAIGN_OFFER_ID"].tolist()
        chosen = st.multiselect("Offers", offers["CAMPAIGN_OFFER_ID"].tolist(), default=current,
                                 format_func=_offer_label(offers, allocations),
                                 key=f"cs_edit_offers_{segment_id}", disabled=locked)
        reason = ui.reason_input(f"cs_edit_reason_{segment_id}", disabled=locked)
        if st.button("Save edits", type="primary", icon=":material/edit:", disabled=locked, key=f"cs_edit_save_{segment_id}"):
            if ui.require_reason(reason):
                def save():
                    messages = []
                    if changed:
                        messages.append(repository.edit_segment(session, campaign["id"], segment_id,
                                                                  segment["ROW_VERSION"], changed, reason.strip()))
                    if set(chosen) != set(current):
                        messages.append(repository.set_segment_offers(session, campaign["id"], segment_id, chosen, reason.strip()))
                    return " ".join(messages) or "Nothing changed."
                ui.run_action(SCOPE, save)
        _, remove_col, _ = st.columns([1, 1, 1])
        if remove_col.button("Remove from Campaign", icon=":material/remove_circle:", disabled=locked,
                               key=f"cs_remove_{segment_id}", use_container_width=True):
            if ui.require_reason(reason):
                ui.run_action(SCOPE, lambda: repository.remove_segment_from_campaign(session, campaign["id"], segment_id, reason.strip()))


def render(session):
    st.header("Create Segment")
    st.caption("Pick a month/year (and campaign type, if more than one exists for it) to view or "
               "build segments for ANY campaign -- not just the one currently active on the Campaign tab.")
    campaign = ui.pick_campaign(
        session, "cs", exclude_types=("MULTIPLE_ACCOUNT",),
        exclude_reason="Multiple Account campaigns are blocked from segment creation.")
    if campaign is None:
        return
    ui.show_flash(SCOPE)
    st.caption("Segmentation rules are TBD; score ranges and group labels come from reference tables "
               "(DM_PADM_SCORE_RANGE_RULE_1, DM_PADM_POPULATION_GROUP_RULE).")
    with st.container(horizontal=True, vertical_alignment="center"):
        if st.button("Sync governed segments from source", icon=":material/sync:",
                      help="Stages every candidate from VW_PADM_SEGMENT_SOURCE_CANDIDATE (real ACM "
                           "mailfile history) into DM_PADM_SEGMENT_DISCOVERY_STAGE first. Only genuinely "
                           "new, unambiguous candidates get promoted into the governed master -- an "
                           "existing segment's fields are never touched, and anything ambiguous or "
                           "missing a required field is held for review below, not silently dropped.",
                      key="cs_discover"):
            def _message(result):
                _, counts = result
                new, existing, ambiguous, invalid = (counts.get(s, 0) for s in
                    ("NEW_SEGMENT", "EXACT_EXISTING_MATCH", "AMBIGUOUS_MATCH", "INVALID_DEFINITION"))
                parts = [f"{new} new governed segment(s) added" if new else "No new segments to add"]
                if existing:
                    parts.append(f"{existing} already governed")
                if ambiguous or invalid:
                    parts.append(f"{ambiguous + invalid} held for review below (see expander)")
                return ". ".join(parts) + "."
            ui.run_action(SCOPE, lambda: repository.discover_segments(session), _message,
                          on_success=lambda result: st.session_state.__setitem__("cs_last_discovery_batch", result[0]))
    batch_id = st.session_state.get("cs_last_discovery_batch")
    if batch_id:
        issues = repository.discovery_batch_issues(session, batch_id)
        if not issues.empty:
            with st.expander(f"{len(issues)} row(s) from the last sync need review (ambiguous or invalid)",
                              expanded=True):
                st.caption("These were staged but deliberately NOT added to the governed segment list. "
                           "Fix the source data and sync again, or create the segment manually above.")
                st.dataframe(issues, hide_index=True)
    offers = repository.campaign_offers(session, campaign["id"])
    allocations = repository.offer_segment_allocations(session, campaign["id"])
    dropdowns = repository.dropdown_values(session)
    _create_form(session, campaign, offers, allocations, dropdowns)
    st.divider()
    _campaign_segments(session, campaign, offers, allocations, dropdowns)
