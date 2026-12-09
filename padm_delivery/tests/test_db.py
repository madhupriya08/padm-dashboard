import pytest

from padm.db import ProcedureError, _bind, call_proc, rows_affected


def test_bind_named_placeholders_translated_to_qmarks_in_order():
    sql, binds = _bind("SELECT * FROM T WHERE A = %(a)s AND B = %(b)s", {"a": 1, "b": 2})
    assert sql == "SELECT * FROM T WHERE A = ? AND B = ?"
    assert binds == [1, 2]


def test_bind_positional_list_passthrough():
    sql, binds = _bind("SELECT * FROM T WHERE A = ?", [42])
    assert binds == [42]


def test_bind_no_params_returns_sql_unchanged():
    sql, binds = _bind("SELECT 1", None)
    assert sql == "SELECT 1"
    assert binds == []


def test_bind_repeated_named_placeholder_binds_value_twice():
    # %(a)s used twice in the SQL -- both occurrences must get the same value, in position order.
    sql, binds = _bind("WHERE A = %(a)s OR B = %(a)s", {"a": 7})
    assert sql.count("?") == 2
    assert binds == [7, 7]


class _FakeRow:
    def __init__(self, value):
        self._value = value

    def __getitem__(self, idx):
        return self._value

    def as_dict(self):
        return {"number of rows updated": self._value}


def test_rows_affected_empty_rows_is_zero():
    assert rows_affected([], "updated") == 0


def test_rows_affected_reads_named_key():
    assert rows_affected([_FakeRow(5)], "updated") == 5


class _FakeSession:
    def __init__(self, scalar_result):
        self._scalar_result = scalar_result
        self.executed = []

    def sql(self, sql, params=None):
        self.executed.append((sql, params))
        return self

    def collect(self):
        return [[self._scalar_result]]


def test_call_proc_raises_procedure_error_on_error_prefixed_result():
    session = _FakeSession("ERROR: something went wrong")
    with pytest.raises(ProcedureError, match="something went wrong"):
        call_proc(session, "SP_FAKE", [1, 2])


def test_call_proc_returns_result_text_on_success():
    session = _FakeSession("OK: done")
    assert call_proc(session, "SP_FAKE", []) == "OK: done"
