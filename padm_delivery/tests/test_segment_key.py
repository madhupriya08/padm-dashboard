from padm.repository.segment import segment_key


def test_segment_key_missing_prospect_type_defaults_to_all():
    # Must match discover_segments()'s SQL-side COALESCE(PROSPECT_SEGMENT_TYPE, 'ALL') exactly --
    # a mismatch here is a latent duplicate-detection gap (regression test for that fix).
    with_none = segment_key("EXPERIAN", "FICO", 600, 700, None, "VISA", "N", "TRM10", "RS1")
    with_all = segment_key("EXPERIAN", "FICO", 600, 700, "ALL", "VISA", "N", "TRM10", "RS1")
    assert with_none == with_all


def test_segment_key_is_case_insensitive_on_text_fields():
    lower = segment_key("experian", "fico", 600, 700, "prospecting", "visa", "n", "trm10", "rs1")
    upper = segment_key("EXPERIAN", "FICO", 600, 700, "PROSPECTING", "VISA", "N", "TRM10", "RS1")
    assert lower == upper


def test_segment_key_distinguishes_on_score_bounds():
    a = segment_key("EXPERIAN", "FICO", 600, 700, "ALL", "VISA", "N", "TRM10", "RS1")
    b = segment_key("EXPERIAN", "FICO", 600, 750, "ALL", "VISA", "N", "TRM10", "RS1")
    assert a != b


def test_segment_key_null_safe_on_every_optional_field():
    # Must not raise even when every optional field is None.
    key = segment_key("EXPERIAN", "FICO", 600, 700, None, None, None, None, None)
    assert isinstance(key, str) and key
