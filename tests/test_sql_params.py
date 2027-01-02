"""Unit tests for named SQL parameter scanning, binding, preview, coercion, and formatting."""

from __future__ import annotations

import pytest

from carinasql.sql_params import (
    bind_sql_parameters,
    coerce_param_value,
    extract_sql_parameters,
    render_sql_parameter_preview,
)
from carinasql.sql_script import format_sql


def test_extract_sql_parameters_ignores_quotes_comments_and_casts() -> None:
    sql_pg = (
        "-- comment :ignored_line\n"
        "/* block :ignored_block */\n"
        "SELECT ':in_str', E'it\\'s :escaped', \":ident\", 'foo''bar :still_str',\n"
        "       $$body :in_dollar$$, $fn$tag :in_tagged$fn$,\n"
        "       created_at::date, :user_id::int, :status, :user_id, a:b, x := :val\n"
        "FROM orders"
    )
    assert extract_sql_parameters(sql_pg, dialect="postgresql") == ["user_id", "status", "val"]

    sql_my = (
        "# hash :ignored_hash\n"
        "SELECT `col:name`, 'escaped\\' :nope', \":dq_nope\", :min_total\n"
        "FROM orders WHERE total >= :min_total"
    )
    assert extract_sql_parameters(sql_my, dialect="mysql") == ["min_total"]

    sql_sq = "SELECT ':str', \":id\", :a, :b, :a FROM t -- :comment"
    assert extract_sql_parameters(sql_sq, dialect="sqlite") == ["a", "b"]


def test_bind_sql_parameters_placeholders_and_percent_escaping() -> None:
    sql = "SELECT * FROM users WHERE name LIKE '%foo%' AND id = :id OR ref = :id -- 100%"

    sq_sql, sq_vals = bind_sql_parameters(sql, {"id": 42}, dialect="sqlite")
    assert sq_sql == "SELECT * FROM users WHERE name LIKE '%foo%' AND id = ? OR ref = ? -- 100%"
    assert sq_vals == [42, 42]

    pg_sql, pg_vals = bind_sql_parameters(sql, {"id": 42}, dialect="postgresql")
    assert pg_sql == "SELECT * FROM users WHERE name LIKE '%%foo%%' AND id = %s OR ref = %s -- 100%%"
    assert pg_vals == [42, 42]

    my_sql, my_vals = bind_sql_parameters(sql, {"id": 7}, dialect="mysql")
    assert my_sql == "SELECT * FROM users WHERE name LIKE '%%foo%%' AND id = %s OR ref = %s -- 100%%"
    assert my_vals == [7, 7]

    # Queries with no parameters must not be modified (keep literal '%').
    plain = "SELECT * FROM users WHERE name LIKE '%a%'"
    assert bind_sql_parameters(plain, {"id": 1}, dialect="postgresql") == (plain, [])

    with pytest.raises(ValueError, match=":missing"):
        bind_sql_parameters("SELECT :missing", {}, dialect="sqlite")


def test_render_sql_parameter_preview() -> None:
    sql = "SELECT * FROM orders WHERE user_id = :uid AND status = :st AND note = :note"
    rendered = render_sql_parameter_preview(
        sql, {"uid": 5, "st": "O'Brien"}, dialect="sqlite"
    )
    assert rendered == "SELECT * FROM orders WHERE user_id = 5 AND status = 'O''Brien' AND note = :note"


def test_coerce_param_value_modes() -> None:
    assert coerce_param_value("ignored", is_null=True, kind="int") is None
    assert coerce_param_value("", kind="auto") == ""
    assert coerce_param_value("0", kind="auto") == 0
    assert coerce_param_value("-42", kind="auto") == -42
    assert coerce_param_value("00123", kind="auto") == "00123"
    assert coerce_param_value("3.5", kind="auto") == 3.5
    assert coerce_param_value("true", kind="auto") is True
    assert coerce_param_value("False", kind="auto") is False
    assert coerce_param_value("hello", kind="auto") == "hello"

    assert coerce_param_value("123", kind="text") == "123"
    assert coerce_param_value(" 99 ", kind="int") == 99
    assert coerce_param_value("1.25", kind="float") == 1.25
    assert coerce_param_value("yes", kind="bool") is True
    assert coerce_param_value("0", kind="bool") is False

    with pytest.raises(ValueError, match="integer"):
        coerce_param_value("12.3", kind="int")
    with pytest.raises(ValueError, match="float"):
        coerce_param_value("nan", kind="float")
    with pytest.raises(ValueError, match="boolean"):
        coerce_param_value("maybe", kind="bool")


def test_format_sql_preserves_postgres_colon_parameters() -> None:
    formatted = format_sql(
        "SELECT * FROM users WHERE id = :user_id AND bio = '%(user_id)s'",
        dialect="postgresql",
    )
    assert ":user_id" in formatted
    assert "'%(user_id)s'" in formatted
