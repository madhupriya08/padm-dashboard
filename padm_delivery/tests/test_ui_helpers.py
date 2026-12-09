import pandas as pd
import pytest

from padm.ui import (collapse_to_segment, format_percent, format_volume, parse_percent,
                      parse_volume, segment_color, segment_color_emoji, source_change_label)


@pytest.mark.parametrize("text,expected", [
    ("160k", 160_000), ("160K", 160_000), ("2.7mm", 2_700_000), ("2.7MM", 2_700_000),
    ("165,000", 165_000), ("$165,000", 165_000), ("1.5m", 1_500_000), ("500", 500),
    ("", None), (None, None), ("not a number", None),
])
def test_parse_volume_shorthand(text, expected):
    assert parse_volume(text) == expected


def test_parse_volume_round_trips_through_format():
    value = parse_volume("2.7mm")
    assert format_volume(value) == "2,700,000"


def test_format_volume_blank_for_none_or_nan():
    assert format_volume(None) == ""
    assert format_volume(float("nan")) == ""


@pytest.mark.parametrize("text,expected", [
    ("50%", 50.0), ("50", 50.0), ("0", 0.0), ("100", 100.0), ("", None), (None, None),
    ("abc", None),
])
def test_parse_percent(text, expected):
    assert parse_percent(text) == expected


def test_format_percent_strips_trailing_zeros():
    assert format_percent(50.0) == "50%"
    assert format_percent(50.5) == "50.5%"
    assert format_percent(None) == ""


def test_source_change_label_new_campaign_is_not_checked():
    assert source_change_label("NEW", False) == "Source status not checked"
    assert source_change_label("NEW", True) == "Source status not checked"


def test_source_change_label_non_new_reflects_pending_flag():
    assert source_change_label("DRAFT", True) == "New ACM data available. Reprocess required."
    assert source_change_label("DRAFT", False) == "ACM source up to date"


@pytest.mark.parametrize("segment,description,should_have_color", [
    ("core", "", True), ("low core", "", True), ("totally unknown segment", "", False),
    ("", "", False),
])
def test_segment_color_known_vs_unknown(segment, description, should_have_color):
    color = segment_color(segment, description)
    assert (color is not None) == should_have_color


def test_segment_color_mla_expansion_takes_priority_over_plain_expansion():
    # The color chain checks "mla AND expansion" before plain "expansion" -- confirm the more
    # specific rule actually wins, not just whichever happens to be listed first for "expansion".
    mla_expansion = segment_color("expansion", "mla something")
    plain_expansion = segment_color("expansion", "")
    assert mla_expansion != plain_expansion


def test_segment_color_emoji_never_raises_for_any_known_segment():
    for seg in ("core", "low core", "prime", "nascar", "unknown-segment-xyz"):
        segment_color_emoji(seg, "")  # must not raise


def test_collapse_to_segment_passthrough_when_no_segment_id_column():
    frame = pd.DataFrame({"A": [1, 2]})
    out = collapse_to_segment(frame)
    assert out.equals(frame)


def test_collapse_to_segment_groups_by_segment_id_and_counts_offers():
    frame = pd.DataFrame({
        "SEGMENT_ID": ["s1", "s1", "s2"],
        "CAMPAIGN_OFFER_ID": ["o1", "o2", "o3"],
        "QUANTITY": [100, 100, 50],  # segment-level column -- same across offers in a segment
        "OFFER_DESCRIPTION": ["desc-a", "desc-b", "desc-c"],  # not segment-level -- varies
    })
    out = collapse_to_segment(frame)
    s1 = out[out["SEGMENT_ID"] == "s1"].iloc[0]
    assert s1["OFFER_COUNT"] == 2
    assert s1["QUANTITY"] == 100  # segment-level: takes the first value, not summed/distinct-listed
    assert "distinct" in s1["OFFER_DESCRIPTION"]  # varies across offers -> shown as "N distinct (...)"


def test_collapse_to_segment_keeps_rows_with_no_segment_id_separate():
    frame = pd.DataFrame({
        "SEGMENT_ID": ["s1", None],
        "CAMPAIGN_OFFER_ID": ["o1", "o2"],
        "QUANTITY": [100, 999],
    })
    out = collapse_to_segment(frame)
    assert len(out) == 2
    assert out["QUANTITY"].tolist().count(999) == 1
