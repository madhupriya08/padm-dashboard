"""Standalone daily ACM-update check -- the Snowflake-Task-free equivalent of
sql/acm_update_check.sql's MERGE. Run this from whatever external scheduler your
organization uses (not a Snowflake Task/procedure -- those can't go to prod here).

Connects to Snowflake itself (this does NOT run inside the Streamlit app), so it needs
real connection details, read from environment variables -- never hardcode credentials
in this file. A dedicated service account/role is strongly recommended over a personal
login for anything a scheduler runs unattended.

Required environment variables:
    SNOWFLAKE_ACCOUNT    e.g. "myorg-myaccount" (or the full locator your org uses)
    SNOWFLAKE_USER
    SNOWFLAKE_ROLE
    SNOWFLAKE_WAREHOUSE  e.g. "RISK_XS"
    SNOWFLAKE_DATABASE   "DB_RISK"
    SNOWFLAKE_SCHEMA     "RISK_SBX"

Authentication -- set ONE of:
    SNOWFLAKE_PRIVATE_KEY       PEM-encoded RSA private key, as a string (preferred --
                                 key-pair auth, no password to leak or rotate manually)
    SNOWFLAKE_PRIVATE_KEY_PATH  path to a PEM file instead of inlining the key
    SNOWFLAKE_PASSWORD          plain password (only if key-pair auth isn't set up yet)

Exit code 0 on success (even if nothing needed flagging); non-zero on any connection
or query failure, so a scheduler can alert on it.
"""

import os
import sys

from snowflake.snowpark import Session

MANDATORY_ACM_FILTER = """
    O.CAMPAIGN_GROUP_MAIL_DATE IS NOT NULL
    AND UPPER(TRIM(O.CAMPAIGN_TYPE_CHANNEL_TYPE)) = 'MAIL'
    AND UPPER(TRIM(O.CAMPAIGN_OFFER_STATUS)) IN ('ACTIVE', 'WORKING')
    AND COALESCE(O.CAMPAIGN_OFFER_REMOVED_FLAG, FALSE) = FALSE
    AND O.CAMPAIGN_IDENTIFICATION_CODE IS NOT NULL
    AND UPPER(TRIM(O.CAMPAIGN_GROUP_CODE)) IN ('PADM', 'MAP', 'PAREMAIL')
    AND UPPER(TRIM(O.PROGRAM_CODE)) NOT LIKE 'W%'
    AND LENGTH(TRIM(O.CAMPAIGN_OFFER_RESERVATION_CODE)) <= 6
"""

CHECK_SQL = f"""
MERGE INTO DM_PADM_CAMPAIGN_1 AS T
USING (
    SELECT
        DATE_TRUNC('MONTH', O.CAMPAIGN_GROUP_MAIL_DATE)::DATE AS REPORTING_MONTH,
        -- Multiple Account checked before MAP/PAREMAIL -- those offers carry CAMPAIGN_GROUP_CODE
        -- of MAP or PAREMAIL too, same as a real Remail.
        CASE
            WHEN UPPER(TRIM(O.CAMPAIGN_TYPE_NAME)) = 'MULTIPLE ACCOUNT' THEN 'MULTIPLE_ACCOUNT'
            WHEN UPPER(TRIM(O.CAMPAIGN_GROUP_CODE)) = 'PADM' THEN 'MAIN'
            WHEN UPPER(TRIM(O.CAMPAIGN_GROUP_CODE)) IN ('MAP', 'PAREMAIL')
                 AND COALESCE(UPPER(TRIM(O.CAMPAIGN_TYPE_NAME)), '') <> 'MULTIPLE ACCOUNT' THEN 'REMAIL'
            ELSE NULL
        END AS CAMPAIGN_TYPE,
        MAX(O.LAST_MODIFIED_DATE) AS LATEST_MODIFIED
    FROM CSTONE_BIZ.REFERENCE.T_ACM_CAMPAIGN_OFFERS AS O
    WHERE {MANDATORY_ACM_FILTER}
      AND O.CAMPAIGN_GROUP_MAIL_DATE >= (
          SELECT MIN(REPORTING_MONTH) FROM DM_PADM_CAMPAIGN_1 WHERE STATUS <> 'NEW'
      )
    GROUP BY 1, 2
) AS S
    ON T.REPORTING_MONTH = S.REPORTING_MONTH AND T.CAMPAIGN_TYPE = S.CAMPAIGN_TYPE
WHEN MATCHED AND T.STATUS <> 'NEW' THEN UPDATE SET
    T.SOURCE_CHANGE_PENDING_FLAG = IFF(
        S.LATEST_MODIFIED > COALESCE(T.SOURCE_LAST_MODIFIED_CHECKED, '1900-01-01'::TIMESTAMP_NTZ),
        TRUE, T.SOURCE_CHANGE_PENDING_FLAG
    ),
    T.SOURCE_LAST_MODIFIED_CHECKED = S.LATEST_MODIFIED
"""


def _require_env(name):
    value = os.environ.get(name)
    if not value:
        raise SystemExit(f"Missing required environment variable: {name}")
    return value


def _connect():
    config = {
        "account": _require_env("SNOWFLAKE_ACCOUNT"),
        "user": _require_env("SNOWFLAKE_USER"),
        "role": _require_env("SNOWFLAKE_ROLE"),
        "warehouse": _require_env("SNOWFLAKE_WAREHOUSE"),
        "database": _require_env("SNOWFLAKE_DATABASE"),
        "schema": _require_env("SNOWFLAKE_SCHEMA"),
    }
    private_key = os.environ.get("SNOWFLAKE_PRIVATE_KEY")
    private_key_path = os.environ.get("SNOWFLAKE_PRIVATE_KEY_PATH")
    password = os.environ.get("SNOWFLAKE_PASSWORD")
    if private_key or private_key_path:
        from cryptography.hazmat.backends import default_backend
        from cryptography.hazmat.primitives import serialization

        pem = private_key.encode() if private_key else open(private_key_path, "rb").read()
        key = serialization.load_pem_private_key(pem, password=None, backend=default_backend())
        config["private_key"] = key.private_bytes(
            encoding=serialization.Encoding.DER,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    elif password:
        config["password"] = password
    else:
        raise SystemExit(
            "No authentication set -- provide SNOWFLAKE_PRIVATE_KEY (or "
            "SNOWFLAKE_PRIVATE_KEY_PATH) or SNOWFLAKE_PASSWORD."
        )
    return Session.builder.configs(config).create()


def main():
    session = _connect()
    try:
        result = session.sql(CHECK_SQL).collect()
        as_dict = result[0].as_dict() if result else {}
        updated = as_dict.get("number of rows updated", 0)
        print(f"ACM update check complete. Campaigns flagged/refreshed: {updated}.")
    finally:
        session.close()


if __name__ == "__main__":
    main()
