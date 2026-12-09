import pandas as pd

from padm.matrix import section_ids, sort_matrix_rows


def test_sort_matrix_rows_empty_frame_does_not_raise():
    out = sort_matrix_rows(pd.DataFrame())
    assert out.empty


def test_sort_matrix_rows_follows_segment_order():
    frame = pd.DataFrame({
        "ACM_SEGMENT": ["PRIME", "CORE", "LOW CORE"],
        "SEGMENT_DESCRIPTION": ["", "", ""],
        "CREDIT_BUREAU_SCORE": ["700-750", "600-650", "500-550"],
        "TEST_TYPE": ["", "", ""],
    })
    out = sort_matrix_rows(frame)
    # SEGMENT_ORDER has LOW CORE before CORE before PRIME.
    assert list(out["ACM_SEGMENT"]) == ["LOW CORE", "CORE", "PRIME"]


def test_sort_matrix_rows_unknown_segment_sorts_last():
    frame = pd.DataFrame({
        "ACM_SEGMENT": ["TOTALLY UNKNOWN SEGMENT", "CORE"],
        "SEGMENT_DESCRIPTION": ["", ""],
        "CREDIT_BUREAU_SCORE": ["1-1", "1-1"],
        "TEST_TYPE": ["", ""],
    })
    out = sort_matrix_rows(frame)
    assert out["ACM_SEGMENT"].iloc[-1] == "TOTALLY UNKNOWN SEGMENT"


def test_sort_matrix_rows_handles_missing_score_gracefully():
    frame = pd.DataFrame({
        "ACM_SEGMENT": ["CORE", "CORE"],
        "SEGMENT_DESCRIPTION": ["", ""],
        "CREDIT_BUREAU_SCORE": [None, "600-650"],
        "TEST_TYPE": ["", ""],
    })
    # Must not raise even though one score is missing/unparseable.
    out = sort_matrix_rows(frame)
    assert len(out) == 2


def test_sort_matrix_rows_tm_2plus_sorts_before_tm_0_1():
    frame = pd.DataFrame({
        "ACM_SEGMENT": ["CORE", "CORE"],
        "SEGMENT_DESCRIPTION": ["TM 0-1 SOMETHING", "TM 2+ SOMETHING"],
        "CREDIT_BUREAU_SCORE": ["1-1", "1-1"],
        "TEST_TYPE": ["", ""],
    })
    out = sort_matrix_rows(frame)
    assert out["SEGMENT_DESCRIPTION"].iloc[0] == "TM 2+ SOMETHING"


def test_section_ids_groups_consecutive_identical_segment_description_pairs():
    frame = pd.DataFrame({
        "ACM_SEGMENT": ["CORE", "CORE", "PRIME", "CORE"],
        "SEGMENT_DESCRIPTION": ["A", "A", "A", "A"],
    })
    ids, first = section_ids(frame)
    # CORE/A, CORE/A, PRIME/A, CORE/A -- 3 distinct consecutive groups (CORE/A repeats non-
    # consecutively, which is still a *new* section the second time it appears).
    assert ids == [0, 0, 1, 2]
    assert first == [True, False, True, True]


def test_section_ids_empty_frame():
    ids, first = section_ids(pd.DataFrame({"ACM_SEGMENT": [], "SEGMENT_DESCRIPTION": []}))
    assert ids == []
    assert first == []
