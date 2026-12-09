import numpy as np
import pandas as pd
import pytest

from padm.formulas import calculate, pivot_grid, safe_div, sql_round, totals


def test_safe_div_scalar_zero_denominator_is_nan():
    assert np.isnan(safe_div(10, 0))


def test_safe_div_scalar_normal():
    assert safe_div(10, 4) == 2.5


def test_safe_div_series_zero_denominator_becomes_nan_not_inf():
    num = pd.Series([10.0, 20.0, 30.0])
    den = pd.Series([2.0, 0.0, 5.0])
    out = safe_div(num, den)
    assert out.iloc[0] == 5.0
    assert np.isnan(out.iloc[1])
    assert out.iloc[2] == 6.0


def test_safe_div_handles_non_numeric_gracefully():
    out = safe_div(pd.Series(["abc"]), pd.Series([1.0]))
    assert np.isnan(out.iloc[0])


@pytest.mark.parametrize("value,expected", [
    (0.5, 1), (1.5, 2), (2.5, 3), (-0.5, -1), (-2.5, -3), (0, 0),
])
def test_sql_round_rounds_half_away_from_zero(value, expected):
    # Python's own round() uses banker's rounding (round(0.5) == 0) -- this must NOT do that,
    # since the SQL this mirrors rounds .5 away from zero.
    result = sql_round(pd.Series([value])).iloc[0]
    assert result == expected


def test_calculate_on_empty_frame_does_not_raise():
    empty = pd.DataFrame(columns=["EMS_REDUCTION_RATE", "SELECTION_PERCENTAGE", "CDE_VOLUME"])
    out = calculate(empty)
    assert out.empty


def test_calculate_missing_ems_rate_falls_back_to_blanket_5_percent():
    cells = pd.DataFrame({"CDE_VOLUME": [1000.0], "SELECTION_PERCENTAGE": [0.5]})
    out = calculate(cells)
    assert out["EMS_REDUCTION_RATE"].iloc[0] == 0.05
    assert out["POST_EMS_VOLUME"].iloc[0] == pytest.approx(950.0)


def test_calculate_zero_selection_quantity_does_not_divide_by_zero_downstream():
    cells = pd.DataFrame({
        "CDE_VOLUME": [1000.0], "SELECTION_PERCENTAGE": [0.0], "BASE_NRR": [0.1],
        "HISTORICAL_UNWIND_RATE": [0.2], "EFFECTIVE_CPP": [0.5], "EFFECTIVE_UNIT_COST": [1.0],
    })
    out = calculate(cells)
    assert out["SELECTED_QUANTITY"].iloc[0] == 0
    # CPA ratios must come back NaN (not raise, not inf) when the denominator is zero.
    assert np.isnan(out["PRE_UNWIND_CPA_SELECTED"].iloc[0])


def test_calculate_explicit_selected_quantity_overrides_selection_percentage():
    cells = pd.DataFrame({"CDE_VOLUME": [1000.0], "SELECTION_PERCENTAGE": [0.9]})
    out = calculate(cells, selected_quantity=pd.Series([42]))
    assert out["SELECTED_QUANTITY"].iloc[0] == 42


def test_calculate_negative_or_invalid_selected_quantity_coerced_to_zero():
    cells = pd.DataFrame({"CDE_VOLUME": [1000.0], "SELECTION_PERCENTAGE": [0.5]})
    out = calculate(cells, selected_quantity=pd.Series(["not-a-number"]))
    assert out["SELECTED_QUANTITY"].iloc[0] == 0


def test_pivot_grid_empty_cells_returns_empty_frame():
    assert pivot_grid(pd.DataFrame(), "CDE_VOLUME").empty


def test_pivot_grid_adds_total_row_and_column():
    cells = pd.DataFrame({
        "RESPONSE_MODEL_TIER": [1, 1, 2],
        "TIMES_MAILED_BUCKET": ["0", "1", "0"],
        "CDE_VOLUME": [100, 200, 50],
    })
    grid = pivot_grid(cells, "CDE_VOLUME")
    assert "Total" in grid.columns
    assert "Total" in grid.index
    assert grid.loc["Total", "Total"] == 350


def test_pivot_grid_ratio_mode_handles_zero_denominator_without_raising():
    cells = pd.DataFrame({
        "RESPONSE_MODEL_TIER": [1], "TIMES_MAILED_BUCKET": ["0"],
        "BASE_NRR": [0.0], "_BASE_NRR_WEIGHT": [0.0], "POST_EMS_VOLUME": [0.0],
    })
    grid = pivot_grid(cells, "BASE_NRR", ratio=(["_BASE_NRR_WEIGHT"], ["POST_EMS_VOLUME"]))
    assert np.isnan(grid.loc["Total", "Total"])


def test_totals_on_empty_frame():
    empty = pd.DataFrame(columns=["SELECTED_QUANTITY", "BOOKED_PRE_UNWIND_SELECTED",
                                   "EXPECTED_UNWINDS_SELECTED", "BOOKED_POST_UNWIND_SELECTED",
                                   "MARKETING_COST_SELECTED", "BOOKING_COST_SELECTED"])
    result = totals(empty)
    assert result["SELECTED_QUANTITY"] == 0
    assert np.isnan(result["UNWIND_RATE"])
