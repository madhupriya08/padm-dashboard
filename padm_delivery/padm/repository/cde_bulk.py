import hashlib
import io
import json
import uuid

import pandas as pd

from padm.db import SCHEMA, ProcedureError, df, exec_sql, transaction

from ._shared import _assert_editable, _change_event, _values
from .assumptions import campaign_assumption_current

MAX_HEADER_SCAN_ROWS = 25

# Column roles are inferred from header text, never from a fixed sheet name or parser profile
# (spec requirement -- "no hardcoded sheet names/parser profiles"). Each dict is tried in order;
# a column is assigned to the first still-unclaimed role whose keyword appears in its header.
_DATA_ROLE_KEYWORDS = {
    "CRS": ("crs",),
    "TIER": ("tier",),
    "SOURCE_BUCKET": ("source bucket", "bucket"),
    "TIMES_MAILED": ("times mailed", "times_mailed", "mail count", "mailed"),
    "EPIN_COUNT": ("epin", "distinct", "count", "volume"),
    "SCORE": ("score", "band"),
}
_DATA_REQUIRED_ROLES = {"SCORE", "TIMES_MAILED", "EPIN_COUNT"}
_MATRIX_ROLE_KEYWORDS = {
    "MATRIX_KEY": ("matrix key", "cde matrix key", "key"),
    "TAB_REFERENCE": ("tab", "sheet", "mku", "reference"),
}
_MATRIX_REQUIRED_ROLES = {"MATRIX_KEY", "TAB_REFERENCE"}


def _norm(value):
    return str(value).strip().lower() if value is not None else ""


def _blank(value):
    try:
        if value is None or (isinstance(value, float) and pd.isna(value)):
            return True
    except Exception:
        pass
    return isinstance(value, str) and not value.strip()


def _to_nonneg_int(value):
    if _blank(value):
        return None
    try:
        number = float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    return None if number < 0 else int(round(number))


def _normalize_times_mailed(value):
    if _blank(value):
        return None
    text = str(value).strip()
    if text.upper().replace(" ", "") in ("9+", "9PLUS", "9_PLUS"):
        return "9+"
    try:
        n = int(float(text))
    except ValueError:
        return None
    return "9+" if n >= 9 else str(n)


def _detect_columns(headers, role_keywords):
    assigned = {}
    for idx, raw_header in enumerate(headers):
        header = _norm(raw_header)
        if not header:
            continue
        for role, keywords in role_keywords.items():
            if role in assigned:
                continue
            if any(keyword in header for keyword in keywords):
                assigned[role] = idx
                break
    return assigned


def _classify_sheet(scan):
    for r in range(len(scan)):
        headers = list(scan.iloc[r])
        data_cols = _detect_columns(headers, _DATA_ROLE_KEYWORDS)
        if _DATA_REQUIRED_ROLES <= data_cols.keys():
            return "DATA", r, data_cols
        matrix_cols = _detect_columns(headers, _MATRIX_ROLE_KEYWORDS)
        if _MATRIX_REQUIRED_ROLES <= matrix_cols.keys():
            return "MATRIX", r, matrix_cols
    return "IGNORED", None, {}


def _rejected_data_row(row_num, sheet_name, code, message):
    return {"SOURCE_ROW_NUMBER": row_num, "SOURCE_SHEET_NAME": sheet_name, "SOURCE_BUCKET": None,
            "SCORE_VALUE": None, "TIMES_MAILED_BUCKET": None, "TIER_VALUE": None, "CRS_VALUE": None,
            "DISTINCT_EPIN_COUNT": None, "VALIDATION_STATUS": "REJECTED", "VALIDATION_CODE": code,
            "VALIDATION_MESSAGE": message}


def _normalize_data_rows(sheet_name, full, names):
    rows, seen = [], set()
    score_col, tm_col, count_col = names.get("SCORE"), names.get("TIMES_MAILED"), names.get("EPIN_COUNT")
    tier_col, crs_col, bucket_col = names.get("TIER"), names.get("CRS"), names.get("SOURCE_BUCKET")
    for row_num, record in enumerate(full.to_dict("records"), start=1):
        if all(_blank(v) for v in record.values()):
            continue
        score, count = record.get(score_col), _to_nonneg_int(record.get(count_col))
        times_mailed = _normalize_times_mailed(record.get(tm_col))
        tier = record.get(tier_col) if tier_col else None
        crs = record.get(crs_col) if crs_col else None
        bucket_src = record.get(bucket_col) if bucket_col else None
        if _blank(score):
            rows.append(_rejected_data_row(row_num, sheet_name, "MISSING_SCORE", "Score is required."))
            continue
        if times_mailed is None:
            rows.append(_rejected_data_row(row_num, sheet_name, "MISSING_TIMES_MAILED", "Times Mailed is required."))
            continue
        if count is None:
            rows.append(_rejected_data_row(row_num, sheet_name, "INVALID_COUNT",
                                            "Distinct EPIN count must be a nonnegative number."))
            continue
        key = (str(score).strip(), times_mailed, "" if _blank(tier) else str(tier).strip(),
               "" if _blank(crs) else str(crs).strip())
        if key in seen:
            rows.append(_rejected_data_row(row_num, sheet_name, "DUPLICATE_KEY",
                                            "Duplicate sheet + score + times mailed + tier + CRS."))
            continue
        seen.add(key)
        rows.append({
            "SOURCE_ROW_NUMBER": row_num, "SOURCE_SHEET_NAME": sheet_name,
            "SOURCE_BUCKET": None if _blank(bucket_src) else str(bucket_src).strip(),
            "SCORE_VALUE": str(score).strip(), "TIMES_MAILED_BUCKET": times_mailed,
            "TIER_VALUE": None if _blank(tier) else str(tier).strip(),
            "CRS_VALUE": None if _blank(crs) else str(crs).strip(),
            "DISTINCT_EPIN_COUNT": count, "VALIDATION_STATUS": "VALID",
            "VALIDATION_CODE": None, "VALIDATION_MESSAGE": None,
        })
    return rows


def _normalize_matrix_rows(full, names):
    key_col, ref_col = names.get("MATRIX_KEY"), names.get("TAB_REFERENCE")
    rows = []
    for row_num, record in enumerate(full.to_dict("records"), start=1):
        if all(_blank(v) for v in record.values()):
            continue
        key, ref = record.get(key_col), record.get(ref_col)
        if _blank(key):
            rows.append({"SOURCE_ROW_NUMBER": row_num, "CDE_MATRIX_KEY": None, "TAB_REFERENCE": None,
                         "MATRIX_ROW": record, "VALIDATION_STATUS": "REJECTED",
                         "VALIDATION_CODE": "MISSING_KEY", "VALIDATION_MESSAGE": "Matrix Key is required."})
            continue
        rows.append({"SOURCE_ROW_NUMBER": row_num, "CDE_MATRIX_KEY": str(key).strip(),
                     "TAB_REFERENCE": None if _blank(ref) else str(ref).strip(),
                     "MATRIX_ROW": record, "VALIDATION_STATUS": "VALID",
                     "VALIDATION_CODE": None, "VALIDATION_MESSAGE": None})
    return rows


def parse_workbook(raw_bytes, file_name):
    try:
        book = pd.ExcelFile(io.BytesIO(raw_bytes))
    except Exception as exc:
        raise ProcedureError(f"Could not read '{file_name}' as an Excel workbook: {exc}")

    sheets = []
    for sheet_name in book.sheet_names:
        try:
            scan = book.parse(sheet_name, header=None, nrows=MAX_HEADER_SCAN_ROWS, dtype=object)
        except Exception:
            sheets.append({"name": sheet_name, "role": "IGNORED", "header_row": None, "columns": {},
                           "rows": [], "raw_rows": []})
            continue
        role, header_row, columns = _classify_sheet(scan)
        if role == "IGNORED":
            sheets.append({"name": sheet_name, "role": role, "header_row": None, "columns": {},
                           "rows": [], "raw_rows": []})
            continue
        full = book.parse(sheet_name, header=header_row, dtype=object).dropna(how="all")
        names = {role_name: str(full.columns[idx]) for role_name, idx in columns.items()}
        raw_rows = full.to_dict("records")
        rows = _normalize_data_rows(sheet_name, full, names) if role == "DATA" else _normalize_matrix_rows(full, names)
        sheets.append({"name": sheet_name, "role": role, "header_row": header_row, "columns": names,
                       "rows": rows, "raw_rows": raw_rows})
    return sheets


def _match_route(reference, data_sheet_names):
    if reference is None:
        return "UNMATCHED", None, "No tab/sheet reference value on this row."
    ref_norm = _norm(reference)
    exact = [name for name in data_sheet_names if _norm(name) == ref_norm]
    if len(exact) == 1:
        return "MATCHED", exact[0], None
    if len(exact) > 1:
        return "AMBIGUOUS", None, f"Reference '{reference}' exactly matches multiple uploaded sheets."
    prefix = [name for name in data_sheet_names
              if _norm(name).startswith(ref_norm) or ref_norm.startswith(_norm(name))]
    if len(prefix) == 1:
        return "MATCHED", prefix[0], None
    if len(prefix) > 1:
        return "AMBIGUOUS", None, f"Reference '{reference}' matches multiple uploaded sheets by prefix: {', '.join(prefix)}."
    return "UNMATCHED", None, f"Reference '{reference}' does not match any uploaded sheet."


def stage_upload(session, campaign_id, campaign_type, reporting_month, working_version, raw_bytes, file_name, reason):
    _assert_editable(session, campaign_id)
    if not reason or not reason.strip():
        raise ProcedureError("Change Reason is required.")
    reason = reason.strip()
    file_hash = hashlib.sha256(raw_bytes).hexdigest()

    dup = df(session, f"""
        SELECT CDE_UPLOAD_BATCH_ID, BATCH_STATUS FROM {SCHEMA}.DM_PADM_CDE_UPLOAD_BATCH
        WHERE REPORTING_MONTH = %(m)s AND SOURCE_FILE_HASH = %(h)s ORDER BY UPLOADED_TS DESC LIMIT 1
    """, {"m": reporting_month, "h": file_hash})
    if not dup.empty:
        raise ProcedureError(f"This exact file was already uploaded for this reporting month "
                              f"(batch status: {dup.iloc[0]['BATCH_STATUS']}).")

    sheets = parse_workbook(raw_bytes, file_name)
    data_sheets = [s for s in sheets if s["role"] == "DATA"]
    matrix_sheets = [s for s in sheets if s["role"] == "MATRIX"]
    if not data_sheets:
        raise ProcedureError("No DATA sheet detected -- need a sheet with Score, Times Mailed and a count column.")
    if not matrix_sheets:
        raise ProcedureError("No MATRIX sheet detected -- need a sheet with a Matrix Key column and a tab/sheet "
                              "reference column.")

    assumption = campaign_assumption_current(session, campaign_id)
    unit_cost = (float(assumption.iloc[0]["UNIT_COST"])
                 if not assumption.empty and assumption.iloc[0]["UNIT_COST"] is not None else None)
    assumption_version_id = assumption.iloc[0]["CAMPAIGN_ASSUMPTION_VERSION_ID"] if not assumption.empty else None

    data_sheet_names = [s["name"] for s in data_sheets]
    route_rows = []
    for sheet in matrix_sheets:
        for r in sheet["rows"]:
            if r["VALIDATION_STATUS"] != "VALID":
                continue
            status, matched, message = _match_route(r["TAB_REFERENCE"], data_sheet_names)
            route_rows.append({"CDE_MATRIX_KEY": r["CDE_MATRIX_KEY"], "SOURCE_SHEET_REFERENCE": r["TAB_REFERENCE"],
                               "MATCHED_SOURCE_SHEET_NAME": matched, "ROUTE_STATUS": status, "ROUTE_MESSAGE": message})

    source_row_count = sum(len(s["raw_rows"]) for s in sheets)
    valid_row_count = sum(1 for s in data_sheets + matrix_sheets for r in s["rows"] if r["VALIDATION_STATUS"] == "VALID")
    rejected_row_count = sum(1 for s in data_sheets + matrix_sheets for r in s["rows"] if r["VALIDATION_STATUS"] == "REJECTED")
    batch_id = str(uuid.uuid4())

    with transaction(session):
        exec_sql(session, f"""
            INSERT INTO {SCHEMA}.DM_PADM_CDE_UPLOAD_BATCH
                (CDE_UPLOAD_BATCH_ID, REPORTING_MONTH, SOURCE_FILE_NAME, SOURCE_FILE_HASH, BATCH_STATUS,
                 SOURCE_SHEET_COUNT, DATA_SHEET_COUNT, MATRIX_SHEET_COUNT, SOURCE_ROW_COUNT, VALID_ROW_COUNT,
                 REJECTED_ROW_COUNT, CHANGE_REASON, CAMPAIGN_ID, CAMPAIGN_WORKING_VERSION_NUMBER,
                 CAMPAIGN_ASSUMPTION_VERSION_ID, UNIT_COST)
            SELECT %(id)s, %(m)s, %(f)s, %(h)s, 'STAGED', %(sc)s, %(dc)s, %(mc)s, %(src)s, %(vrc)s, %(rrc)s,
                   %(r)s, %(cid)s, %(wv)s, %(avid)s, %(uc)s
        """, {"id": batch_id, "m": reporting_month, "f": file_name, "h": file_hash, "sc": len(sheets),
              "dc": len(data_sheets), "mc": len(matrix_sheets), "src": source_row_count, "vrc": valid_row_count,
              "rrc": rejected_row_count, "r": reason, "cid": campaign_id, "wv": int(working_version or 1),
              "avid": assumption_version_id, "uc": unit_cost})

        for seq, sheet in enumerate(sheets, start=1):
            sheet_id = str(uuid.uuid4())
            exec_sql(session, f"""
                INSERT INTO {SCHEMA}.DM_PADM_CDE_UPLOAD_SHEET
                    (CDE_UPLOAD_SHEET_ID, CDE_UPLOAD_BATCH_ID, SOURCE_SHEET_NAME, SOURCE_SHEET_SEQUENCE,
                     SHEET_ROLE, DETECTED_SCHEMA, SOURCE_ROW_COUNT, VALID_ROW_COUNT, REJECTED_ROW_COUNT)
                SELECT %(id)s, %(b)s, %(name)s, %(seq)s, %(role)s, PARSE_JSON(%(schema)s), %(src)s, %(valid)s, %(rej)s
            """, {"id": sheet_id, "b": batch_id, "name": sheet["name"], "seq": seq, "role": sheet["role"],
                  "schema": json.dumps(sheet["columns"]), "src": len(sheet["raw_rows"]),
                  "valid": sum(1 for r in sheet["rows"] if r["VALIDATION_STATUS"] == "VALID"),
                  "rej": sum(1 for r in sheet["rows"] if r["VALIDATION_STATUS"] == "REJECTED")})

            if sheet["raw_rows"]:
                binds = []
                for rn, raw in enumerate(sheet["raw_rows"], start=1):
                    binds += [str(uuid.uuid4()), batch_id, sheet_id, rn, json.dumps(raw, default=str)]
                exec_sql(session, f"""
                    INSERT INTO {SCHEMA}.DM_PADM_CDE_RAW_ROW
                        (CDE_RAW_ROW_ID, CDE_UPLOAD_BATCH_ID, CDE_UPLOAD_SHEET_ID, SOURCE_ROW_NUMBER, RAW_ROW)
                    SELECT V.ID, V.B, V.S, V.RN, PARSE_JSON(V.RAW)
                    FROM (VALUES {_values(len(sheet["raw_rows"]), 5)}) AS V(ID, B, S, RN, RAW)
                """, binds)

            if sheet["role"] == "DATA" and sheet["rows"]:
                binds = []
                for r in sheet["rows"]:
                    binds += [str(uuid.uuid4()), batch_id, sheet_id, r["SOURCE_ROW_NUMBER"], r["SOURCE_SHEET_NAME"],
                              r["SOURCE_BUCKET"], r["SCORE_VALUE"], r["TIMES_MAILED_BUCKET"], r["TIER_VALUE"],
                              r["CRS_VALUE"], r["DISTINCT_EPIN_COUNT"], r["VALIDATION_STATUS"], r["VALIDATION_CODE"],
                              r["VALIDATION_MESSAGE"]]
                exec_sql(session, f"""
                    INSERT INTO {SCHEMA}.DM_PADM_CDE_DETAIL_STAGE
                        (CDE_DETAIL_STAGE_ID, CDE_UPLOAD_BATCH_ID, CDE_UPLOAD_SHEET_ID, SOURCE_ROW_NUMBER,
                         SOURCE_SHEET_NAME, SOURCE_BUCKET, SCORE_VALUE, TIMES_MAILED_BUCKET, TIER_VALUE, CRS_VALUE,
                         DISTINCT_EPIN_COUNT, VALIDATION_STATUS, VALIDATION_CODE, VALIDATION_MESSAGE)
                    SELECT * FROM (VALUES {_values(len(sheet["rows"]), 14)}) AS V
                """, binds)

            if sheet["role"] == "MATRIX" and sheet["rows"]:
                binds = []
                for r in sheet["rows"]:
                    binds += [str(uuid.uuid4()), batch_id, sheet_id, r["SOURCE_ROW_NUMBER"], r["CDE_MATRIX_KEY"],
                              json.dumps(r["MATRIX_ROW"], default=str), r["VALIDATION_STATUS"], r["VALIDATION_CODE"],
                              r["VALIDATION_MESSAGE"]]
                exec_sql(session, f"""
                    INSERT INTO {SCHEMA}.DM_PADM_CDE_MATRIX_STAGE
                        (CDE_MATRIX_STAGE_ID, CDE_UPLOAD_BATCH_ID, CDE_UPLOAD_SHEET_ID, SOURCE_ROW_NUMBER,
                         CDE_MATRIX_KEY, MATRIX_ROW, VALIDATION_STATUS, VALIDATION_CODE, VALIDATION_MESSAGE)
                    SELECT V.ID, V.B, V.S, V.RN, V.KEY, PARSE_JSON(V.ROW), V.STATUS, V.CODE, V.MSG
                    FROM (VALUES {_values(len(sheet["rows"]), 9)}) AS V(ID, B, S, RN, KEY, ROW, STATUS, CODE, MSG)
                """, binds)

        if route_rows:
            binds = []
            for r in route_rows:
                binds += [str(uuid.uuid4()), batch_id, r["CDE_MATRIX_KEY"], campaign_type, r["SOURCE_SHEET_REFERENCE"],
                          r["MATCHED_SOURCE_SHEET_NAME"], r["ROUTE_STATUS"], r["ROUTE_MESSAGE"]]
            exec_sql(session, f"""
                INSERT INTO {SCHEMA}.DM_PADM_CDE_ROUTE_STAGE
                    (CDE_ROUTE_STAGE_ID, CDE_UPLOAD_BATCH_ID, CDE_MATRIX_KEY, CONSUMER_CAMPAIGN_TYPE,
                     SOURCE_SHEET_REFERENCE, MATCHED_SOURCE_SHEET_NAME, ROUTE_STATUS, ROUTE_MESSAGE)
                SELECT * FROM (VALUES {_values(len(route_rows), 8)}) AS V
            """, binds)

    return batch_id, {"sheets": len(sheets), "data_sheets": len(data_sheets), "matrix_sheets": len(matrix_sheets),
                       "source_rows": source_row_count, "valid_rows": valid_row_count,
                       "rejected_rows": rejected_row_count}


def route_readiness(session, campaign_id, batch_id):
    return df(session, f"""
        WITH eligible_segments AS (
            SELECT S.SEGMENT_ID, S.SEGMENT_NAME, S.CDE_MATRIX_KEY
            FROM {SCHEMA}.DM_PADM_CAMPAIGN_SEGMENT_1 CS
            JOIN {SCHEMA}.DM_PADM_SEGMENT_1 S ON CS.SEGMENT_ID = S.SEGMENT_ID
            WHERE CS.CAMPAIGN_ID = %(c)s AND CS.IS_CURRENT = TRUE
        ),
        matched_routes AS (
            SELECT CDE_MATRIX_KEY, MAX(MATCHED_SOURCE_SHEET_NAME) AS MATCHED_SOURCE_SHEET_NAME,
                   COUNT(DISTINCT MATCHED_SOURCE_SHEET_NAME) AS MATCH_COUNT
            FROM {SCHEMA}.DM_PADM_CDE_ROUTE_STAGE
            WHERE CDE_UPLOAD_BATCH_ID = %(b)s AND ROUTE_STATUS = 'MATCHED'
            GROUP BY CDE_MATRIX_KEY
        )
        SELECT ES.SEGMENT_ID, ES.SEGMENT_NAME, ES.CDE_MATRIX_KEY,
               CASE WHEN ES.CDE_MATRIX_KEY IS NULL THEN 'NO_MATRIX_KEY'
                    WHEN MR.CDE_MATRIX_KEY IS NULL THEN 'MISSING'
                    WHEN MR.MATCH_COUNT > 1 THEN 'AMBIGUOUS'
                    ELSE 'ROUTED' END AS ROUTE_STATUS,
               MR.MATCHED_SOURCE_SHEET_NAME
        FROM eligible_segments ES
        LEFT JOIN matched_routes MR ON MR.CDE_MATRIX_KEY = ES.CDE_MATRIX_KEY
        ORDER BY ES.SEGMENT_NAME
    """, {"c": campaign_id, "b": batch_id})


def activate_batch(session, campaign_id, batch_id, reason):
    _assert_editable(session, campaign_id)
    if not reason or not reason.strip():
        raise ProcedureError("Change Reason is required.")
    reason = reason.strip()

    batch = df(session, f"""
        SELECT BATCH_STATUS, REJECTED_ROW_COUNT, CAMPAIGN_ID, CAMPAIGN_WORKING_VERSION_NUMBER
        FROM {SCHEMA}.DM_PADM_CDE_UPLOAD_BATCH WHERE CDE_UPLOAD_BATCH_ID = %(b)s
    """, {"b": batch_id})
    if batch.empty:
        raise ProcedureError("Upload batch was not found.")
    row = batch.iloc[0]
    if row["CAMPAIGN_ID"] != campaign_id:
        raise ProcedureError("This batch belongs to a different campaign.")
    if row["BATCH_STATUS"] == "ACTIVATED":
        raise ProcedureError("This batch is already activated.")
    if int(row["REJECTED_ROW_COUNT"] or 0) > 0:
        raise ProcedureError(f"{int(row['REJECTED_ROW_COUNT'])} row(s) were rejected during staging -- fix the "
                              "source workbook and re-upload before activating.")

    current_working_version = df(session, f"""
        SELECT CURRENT_WORKING_VERSION_NUMBER FROM {SCHEMA}.VW_PADM_CAMPAIGN_CURRENT WHERE CAMPAIGN_ID = %(c)s
    """, {"c": campaign_id})
    if not current_working_version.empty and \
            int(current_working_version.iloc[0]["CURRENT_WORKING_VERSION_NUMBER"] or 1) != int(row["CAMPAIGN_WORKING_VERSION_NUMBER"] or 1):
        raise ProcedureError("This campaign's working version changed since this batch was staged -- re-upload to "
                              "refresh the campaign context.")

    readiness = route_readiness(session, campaign_id, batch_id)
    # A segment with no CDE_MATRIX_KEY can never route (that's a gap on the segment itself, not on
    # this upload) -- it's excluded from the activation gate so it can't block every other, properly
    # keyed segment on the same campaign. It still shows up in the UI's readiness table as a warning.
    routable = readiness[readiness["ROUTE_STATUS"] != "NO_MATRIX_KEY"]
    not_ready = routable[routable["ROUTE_STATUS"] != "ROUTED"]
    if not not_ready.empty:
        detail = "; ".join(f"{r['SEGMENT_NAME']} ({r['ROUTE_STATUS']})" for _, r in not_ready.iterrows())
        raise ProcedureError(f"Not every eligible segment has a routed CDE source -- {detail}.")
    routed = routable[routable["ROUTE_STATUS"] == "ROUTED"]
    if routed.empty:
        raise ProcedureError("No eligible segment is routed to this batch.")

    next_version_row = df(session, f"""
        SELECT COALESCE(MAX(CDE_VERSION_NUMBER), 0) + 1 AS V FROM {SCHEMA}.DM_PADM_SEGMENT_CDE_VALUE
        WHERE CAMPAIGN_ID = %(c)s
    """, {"c": campaign_id})
    next_version = int(next_version_row.iloc[0]["V"])

    with transaction(session):
        for _, seg in routed.iterrows():
            segment_id, matrix_key, sheet_name = seg["SEGMENT_ID"], seg["CDE_MATRIX_KEY"], seg["MATCHED_SOURCE_SHEET_NAME"]
            route_id = str(uuid.uuid4())
            exec_sql(session, f"""
                UPDATE {SCHEMA}.DM_PADM_CDE_SEGMENT_ROUTE SET IS_CURRENT = FALSE, VALID_TO_TS = CURRENT_TIMESTAMP(),
                       UPDATED_BY = CURRENT_USER(), UPDATED_TS = CURRENT_TIMESTAMP()
                WHERE CAMPAIGN_ID = %(c)s AND SEGMENT_ID = %(s)s AND IS_CURRENT = TRUE
            """, {"c": campaign_id, "s": segment_id})
            exec_sql(session, f"""
                INSERT INTO {SCHEMA}.DM_PADM_CDE_SEGMENT_ROUTE
                    (CDE_SEGMENT_ROUTE_ID, CAMPAIGN_ID, SEGMENT_ID, CDE_MATRIX_KEY, SOURCE_UPLOAD_BATCH_ID,
                     SOURCE_SHEET_NAME, CHANGE_REASON)
                SELECT %(id)s, %(c)s, %(s)s, %(k)s, %(b)s, %(sheet)s, %(r)s
            """, {"id": route_id, "c": campaign_id, "s": segment_id, "k": matrix_key, "b": batch_id,
                  "sheet": sheet_name, "r": reason})
            exec_sql(session, f"""
                UPDATE {SCHEMA}.DM_PADM_SEGMENT_CDE_VALUE SET IS_CURRENT = FALSE, VALID_TO_TS = CURRENT_TIMESTAMP()
                WHERE CAMPAIGN_ID = %(c)s AND SEGMENT_ID = %(s)s AND IS_CURRENT = TRUE
            """, {"c": campaign_id, "s": segment_id})
            exec_sql(session, f"""
                INSERT INTO {SCHEMA}.DM_PADM_SEGMENT_CDE_VALUE
                    (SEGMENT_CDE_VALUE_ID, CDE_UPLOAD_BATCH_ID, CAMPAIGN_ID, SEGMENT_ID, CDE_SEGMENT_ROUTE_ID,
                     SOURCE_SHEET_NAME, SCORE_VALUE, TIMES_MAILED_BUCKET, TIER_VALUE, CRS_VALUE,
                     DISTINCT_EPIN_COUNT, CDE_VERSION_NUMBER, CHANGE_REASON)
                SELECT UUID_STRING(), %(b)s, %(c)s, %(s)s, %(route_id)s, D.SOURCE_SHEET_NAME, D.SCORE_VALUE,
                       D.TIMES_MAILED_BUCKET, D.TIER_VALUE, D.CRS_VALUE, D.DISTINCT_EPIN_COUNT, %(v)s, %(r)s
                FROM {SCHEMA}.DM_PADM_CDE_DETAIL_STAGE D
                WHERE D.CDE_UPLOAD_BATCH_ID = %(b)s AND D.SOURCE_SHEET_NAME = %(sheet)s AND D.VALIDATION_STATUS = 'VALID'
            """, {"b": batch_id, "c": campaign_id, "s": segment_id, "route_id": route_id, "v": next_version,
                  "sheet": sheet_name, "r": reason})
            _change_event(session, campaign_id, "SEGMENT_CDE_VALUE", segment_id, "CDE_ACTIVATED", None,
                          {"CDE_UPLOAD_BATCH_ID": batch_id, "SEGMENT_ID": segment_id, "CDE_VERSION_NUMBER": next_version},
                          reason)

        exec_sql(session, f"""
            UPDATE {SCHEMA}.DM_PADM_CDE_UPLOAD_BATCH
            SET BATCH_STATUS = 'ACTIVATED', ACTIVATED_BY = CURRENT_USER(), ACTIVATED_TS = CURRENT_TIMESTAMP()
            WHERE CDE_UPLOAD_BATCH_ID = %(b)s
        """, {"b": batch_id})

    return f"CDE batch activated -- version {next_version} for {len(routed)} segment(s)."


def segment_cde_values(session, campaign_id, segment_id):
    return df(session, f"""
        SELECT * FROM {SCHEMA}.VW_PADM_SEGMENT_CDE_CURRENT
        WHERE CAMPAIGN_ID = %(c)s AND SEGMENT_ID = %(s)s ORDER BY SCORE_VALUE, TIMES_MAILED_BUCKET
    """, {"c": campaign_id, "s": segment_id})


def batches_for_campaign(session, campaign_id):
    return df(session, f"""
        SELECT CDE_UPLOAD_BATCH_ID, REPORTING_MONTH, SOURCE_FILE_NAME, BATCH_STATUS, SOURCE_SHEET_COUNT,
               DATA_SHEET_COUNT, MATRIX_SHEET_COUNT, SOURCE_ROW_COUNT, VALID_ROW_COUNT, REJECTED_ROW_COUNT,
               UPLOADED_BY, UPLOADED_TS, ACTIVATED_BY, ACTIVATED_TS
        FROM {SCHEMA}.DM_PADM_CDE_UPLOAD_BATCH WHERE CAMPAIGN_ID = %(c)s ORDER BY UPLOADED_TS DESC
    """, {"c": campaign_id})


def batch_rejected_rows(session, batch_id):
    return df(session, f"""
        SELECT SOURCE_SHEET_NAME, SOURCE_ROW_NUMBER, VALIDATION_CODE, VALIDATION_MESSAGE
        FROM {SCHEMA}.DM_PADM_CDE_DETAIL_STAGE WHERE CDE_UPLOAD_BATCH_ID = %(b)s AND VALIDATION_STATUS = 'REJECTED'
        UNION ALL
        SELECT 'Matrix' AS SOURCE_SHEET_NAME, SOURCE_ROW_NUMBER, VALIDATION_CODE, VALIDATION_MESSAGE
        FROM {SCHEMA}.DM_PADM_CDE_MATRIX_STAGE WHERE CDE_UPLOAD_BATCH_ID = %(b)s AND VALIDATION_STATUS = 'REJECTED'
    """, {"b": batch_id})
