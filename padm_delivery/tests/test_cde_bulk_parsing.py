import io

import pandas as pd
import pytest

from padm.repository.cde_bulk import (_match_route, _normalize_times_mailed, _to_nonneg_int,
                                       parse_workbook)


def _workbook(sheets: dict) -> bytes:
    """sheets: {sheet_name: DataFrame}. Writes a real .xlsx in memory, no header row offset."""
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        for name, frame in sheets.items():
            frame.to_excel(writer, sheet_name=name, index=False)
    return buf.getvalue()


def test_to_nonneg_int_rejects_negative_and_garbage():
    assert _to_nonneg_int("100") == 100
    assert _to_nonneg_int("1,234") == 1234
    assert _to_nonneg_int(-5) is None
    assert _to_nonneg_int("not a number") is None
    assert _to_nonneg_int(None) is None
    assert _to_nonneg_int("") is None


@pytest.mark.parametrize("value,expected", [
    (0, "0"), (5, "5"), (9, "9+"), (12, "9+"), ("9+", "9+"), ("9 plus", "9+"),
    ("garbage", None), (None, None), ("", None),
])
def test_normalize_times_mailed(value, expected):
    assert _normalize_times_mailed(value) == expected


def test_match_route_exact_match():
    status, matched, msg = _match_route("DataSheet1", ["DataSheet1", "DataSheet2"])
    assert status == "MATCHED" and matched == "DataSheet1"


def test_match_route_unique_prefix_match():
    status, matched, msg = _match_route("MKU01", ["MKU01_2026_Jan", "MKU02_2026_Jan"])
    assert status == "MATCHED" and matched == "MKU01_2026_Jan"


def test_match_route_ambiguous_prefix_is_not_silently_resolved():
    status, matched, msg = _match_route("MKU", ["MKU01_Data", "MKU02_Data"])
    assert status == "AMBIGUOUS"
    assert matched is None


def test_match_route_no_reference_value():
    status, matched, msg = _match_route(None, ["DataSheet1"])
    assert status == "UNMATCHED"


def test_match_route_unmatched_reference():
    status, matched, msg = _match_route("DoesNotExist", ["DataSheet1"])
    assert status == "UNMATCHED"


def test_parse_workbook_classifies_data_and_matrix_sheets_by_content():
    data_sheet = pd.DataFrame({
        "Score": [650, 700], "Times Mailed": [0, 1], "Distinct EPIN Count": [1000, 2000],
    })
    matrix_sheet = pd.DataFrame({
        "Matrix Key": ["KEY1", "KEY2"], "Tab Reference": ["DataSheet", "DataSheet"],
    })
    raw = _workbook({"DataSheet": data_sheet, "MatrixSheet": matrix_sheet})
    sheets = parse_workbook(raw, "test.xlsx")
    roles = {s["name"]: s["role"] for s in sheets}
    assert roles["DataSheet"] == "DATA"
    assert roles["MatrixSheet"] == "MATRIX"


def test_parse_workbook_ignores_sheet_matching_neither_shape():
    junk = pd.DataFrame({"Random Column": [1, 2], "Other": ["a", "b"]})
    raw = _workbook({"Junk": junk})
    sheets = parse_workbook(raw, "test.xlsx")
    assert sheets[0]["role"] == "IGNORED"


def test_parse_workbook_rejects_data_row_missing_required_field():
    # Second row has no Score -- must be rejected, not silently dropped or defaulted.
    data_sheet = pd.DataFrame({
        "Score": [650, None], "Times Mailed": [0, 1], "Distinct EPIN Count": [1000, 2000],
    })
    raw = _workbook({"DataSheet": data_sheet})
    sheets = parse_workbook(raw, "test.xlsx")
    rows = sheets[0]["rows"]
    rejected = [r for r in rows if r["VALIDATION_STATUS"] == "REJECTED"]
    assert len(rejected) == 1
    assert rejected[0]["VALIDATION_CODE"] == "MISSING_SCORE"


def test_parse_workbook_rejects_duplicate_data_rows():
    data_sheet = pd.DataFrame({
        "Score": [650, 650], "Times Mailed": [0, 0], "Distinct EPIN Count": [1000, 2000],
    })
    raw = _workbook({"DataSheet": data_sheet})
    sheets = parse_workbook(raw, "test.xlsx")
    rows = sheets[0]["rows"]
    statuses = [r["VALIDATION_STATUS"] for r in rows]
    assert statuses == ["VALID", "REJECTED"]
    assert rows[1]["VALIDATION_CODE"] == "DUPLICATE_KEY"


def test_parse_workbook_rejects_garbage_times_mailed_instead_of_passthrough():
    data_sheet = pd.DataFrame({
        "Score": [650], "Times Mailed": ["Unknown"], "Distinct EPIN Count": [1000],
    })
    raw = _workbook({"DataSheet": data_sheet})
    sheets = parse_workbook(raw, "test.xlsx")
    row = sheets[0]["rows"][0]
    assert row["VALIDATION_STATUS"] == "REJECTED"
    assert row["VALIDATION_CODE"] == "MISSING_TIMES_MAILED"


def test_parse_workbook_rejects_negative_epin_count():
    data_sheet = pd.DataFrame({
        "Score": [650], "Times Mailed": [0], "Distinct EPIN Count": [-5],
    })
    raw = _workbook({"DataSheet": data_sheet})
    sheets = parse_workbook(raw, "test.xlsx")
    row = sheets[0]["rows"][0]
    assert row["VALIDATION_STATUS"] == "REJECTED"
    assert row["VALIDATION_CODE"] == "INVALID_COUNT"


def test_parse_workbook_matrix_row_missing_key_is_rejected():
    matrix_sheet = pd.DataFrame({"Matrix Key": [None], "Tab Reference": ["DataSheet"]})
    raw = _workbook({"MatrixSheet": matrix_sheet})
    sheets = parse_workbook(raw, "test.xlsx")
    row = sheets[0]["rows"][0]
    assert row["VALIDATION_STATUS"] == "REJECTED"
    assert row["VALIDATION_CODE"] == "MISSING_KEY"


def test_parse_workbook_handles_corrupt_file_without_crashing():
    from padm.db import ProcedureError
    with pytest.raises(ProcedureError):
        parse_workbook(b"this is not a real xlsx file", "bad.xlsx")


def test_parse_workbook_empty_workbook_has_no_data_or_matrix_sheets():
    raw = _workbook({"EmptySheet": pd.DataFrame()})
    sheets = parse_workbook(raw, "test.xlsx")
    assert all(s["role"] == "IGNORED" for s in sheets)
