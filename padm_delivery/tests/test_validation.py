import pytest

from padm.validation import (selection_percent, to_display, to_stored, unit_suffix, validate,
                              validate_score_range)
import pandas as pd


def _definition(**overrides):
    base = {
        "ASSUMPTION_LABEL": "Unit Cost", "DISPLAY_UNIT": "CURRENCY", "DECIMALS": 2,
        "ALLOW_NEGATIVE": False, "MIN_VALUE": None, "MAX_VALUE": None,
    }
    base.update(overrides)
    return base


def test_to_display_percent_multiplies_by_100():
    d = _definition(DISPLAY_UNIT="PERCENT")
    assert to_display(d, 0.05) == 5.0


def test_to_display_missing_value_is_none():
    d = _definition()
    assert to_display(d, None) is None


def test_to_stored_percent_divides_by_100():
    d = _definition(DISPLAY_UNIT="PERCENT")
    assert to_stored(d, 5.0) == 0.05


def test_percent_round_trip_is_lossless():
    d = _definition(DISPLAY_UNIT="PERCENT")
    original = 12.3456
    assert to_display(d, to_stored(d, original)) == pytest.approx(original)


def test_validate_rejects_too_many_decimals():
    d = _definition(DECIMALS=2)
    msg = validate(d, 1.234)
    assert msg is not None and "decimal" in msg


def test_validate_accepts_exact_decimal_count():
    d = _definition(DECIMALS=2)
    assert validate(d, 1.23) is None


def test_validate_rejects_negative_when_not_allowed():
    d = _definition(ALLOW_NEGATIVE=False)
    msg = validate(d, -5.0)
    assert msg is not None and "negative" in msg


def test_validate_allows_negative_when_flagged():
    d = _definition(ALLOW_NEGATIVE=True)
    assert validate(d, -5.0) is None


def test_validate_enforces_max_bound():
    # MIN/MAX are stored-unit bounds; a PERCENT definition displays *100 -- 60% display = 0.6 stored.
    d = _definition(MIN_VALUE=0.0, MAX_VALUE=0.5, DISPLAY_UNIT="PERCENT", DECIMALS=0, ALLOW_NEGATIVE=True)
    too_high = validate(d, 60.0)
    assert too_high is not None and "must be <=" in too_high


def test_validate_enforces_min_bound():
    d = _definition(MIN_VALUE=0.1, MAX_VALUE=1.0, DISPLAY_UNIT="PERCENT", DECIMALS=0, ALLOW_NEGATIVE=True)
    too_low = validate(d, 5.0)  # stored = 0.05 < MIN_VALUE 0.1
    assert too_low is not None and "must be >=" in too_low


def test_validate_boundary_values_are_accepted_not_rejected():
    d = _definition(MIN_VALUE=0.0, MAX_VALUE=1.0, DECIMALS=2)
    assert validate(d, 0.0) is None
    assert validate(d, 1.0) is None


def test_validate_missing_value_is_none_not_an_error():
    d = _definition()
    assert validate(d, None) is None


def test_unit_suffix_unknown_unit_returns_empty_string():
    assert unit_suffix({"DISPLAY_UNIT": "SOMETHING_NEW"}) == ""


def test_validate_score_range_requires_both_bounds():
    rules = pd.DataFrame({"SCORE_MIN": [600], "SCORE_MAX": [700]})
    assert validate_score_range(None, 700, rules) is not None
    assert validate_score_range(600, None, rules) is not None


def test_validate_score_range_no_rules_for_bureau():
    assert validate_score_range(600, 700, pd.DataFrame()) is not None


def test_validate_score_range_rejects_non_governed_span():
    rules = pd.DataFrame({"SCORE_MIN": [600], "SCORE_MAX": [700]})
    # A sub-range that fits INSIDE a governed row must still be rejected -- only an exact match
    # is a valid segment score range.
    assert validate_score_range(620, 680, rules) is not None


def test_validate_score_range_accepts_exact_governed_match():
    rules = pd.DataFrame({"SCORE_MIN": [600], "SCORE_MAX": [700]})
    assert validate_score_range(600, 700, rules) is None


@pytest.mark.parametrize("value", [-0.01, 100.01, 150])
def test_selection_percent_rejects_out_of_range(value):
    with pytest.raises(ValueError):
        selection_percent(value)


@pytest.mark.parametrize("value,expected", [(0, 0.0), (100, 100.0), (None, 0.0), (50.5, 50.5)])
def test_selection_percent_boundaries(value, expected):
    assert selection_percent(value) == expected


def test_selection_percent_rounds_to_two_decimals():
    assert selection_percent(33.33333) == 33.33
