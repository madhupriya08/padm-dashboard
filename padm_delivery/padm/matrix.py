import re

import pandas as pd

SEGMENT_ORDER = [
    "LOW CORE", "CORE", "EXPANSION", "NEAR PRIME", "PRIME", "VS4", "NASCAR",
    "EMERGING CONSUMER", "PRIOR DECLINE", "PQ ABANDON", "PRIOR CLOSURE", "PRIOR CHARGE OFF",
    "TU LOW CORE", "TU CORE", "TU EXPANSION", "TU NEAR PRIME", "TU PRIOR DECLINE",
    "TU PRIOR CLOSURE", "TU PRIOR CHARGE OFF", "REMAIL CORE", "REMAIL EXPANSION",
    "REMAIL NEAR PRIME", "REMAIL PRIOR DECLINE", "REMAIL PRIOR CLOSURE",
    "REMAIL PRIOR CHARGE OFF", "TU REMAIL", "TU REMAIL PRIOR DECLINE",
    "TU REMAIL PRIOR CLOSURE", "TU REMAIL PRIOR CHARGE OFF", "MULTIPLE ACCOUNT",
]
SEGMENT_RANK = {name: i for i, name in enumerate(SEGMENT_ORDER)}


def _series(frame, name, default=""):
    return frame[name] if name in frame.columns else pd.Series(default, index=frame.index)


def _score_key(value):
    nums = [int(x) for x in re.findall(r"\d+", str(value or ""))]
    return (nums[0] if nums else 10**9, nums[1] if len(nums) > 1 else nums[0] if nums else 10**9)


def sort_matrix_rows(frame):
    result = frame.copy()
    if result.empty:
        return result.reset_index(drop=True)
    segment = _series(result, "ACM_SEGMENT").fillna("").astype(str).str.strip().str.upper()
    description = _series(result, "SEGMENT_DESCRIPTION").fillna("").astype(str).str.upper()
    score = _series(result, "CREDIT_BUREAU_SCORE").map(_score_key)
    control = _series(result, "TEST_TYPE").fillna("").astype(str).str.upper()
    result["_SEGMENT_RANK"] = segment.map(lambda x: SEGMENT_RANK.get(x, len(SEGMENT_RANK)))
    result["_SEGMENT_TEXT"] = segment
    result["_DESCRIPTION_RANK"] = description.map(
        lambda x: 0 if "TM 2+" in x else 1 if "TM 0-1" in x else 3 if "MLA" in x else 2)
    result["_SCORE_LOW"] = [x[0] for x in score]
    result["_SCORE_HIGH"] = [x[1] for x in score]
    result["_CONTROL_BLANK"] = control.eq("").astype(int)
    result["_CONTROL_TEXT"] = control
    columns = ["_SEGMENT_RANK", "_SEGMENT_TEXT", "_DESCRIPTION_RANK", "_SCORE_LOW", "_SCORE_HIGH",
               "_CONTROL_BLANK", "_CONTROL_TEXT"]
    if "OFFER_RESERVATION_CODE" in result.columns:
        columns.append("OFFER_RESERVATION_CODE")
    result = result.sort_values(columns, kind="stable", na_position="last")
    return result.drop(columns=[c for c in result.columns if c.startswith("_")]).reset_index(drop=True)


def section_ids(frame):
    segment = _series(frame, "ACM_SEGMENT").fillna("").astype(str).str.strip().str.upper()
    description = _series(frame, "SEGMENT_DESCRIPTION").fillna("").astype(str).str.strip().str.upper()
    keys = list(zip(segment, description))
    ids = []
    first = []
    current = None
    section = -1
    for key in keys:
        is_first = key != current
        if is_first:
            section += 1
            current = key
        ids.append(section)
        first.append(is_first)
    return ids, first
