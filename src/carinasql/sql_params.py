# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""Dialect-aware named SQL parameter (:param) scanning, binding, preview, and coercion."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from carinasql.sql_utils import _IDENT_CONT_RE, format_sql_export_literal, placeholder_for

ParamKind = Literal["auto", "text", "int", "float", "bool"]
PARAM_KINDS: tuple[ParamKind, ...] = ("auto", "text", "int", "float", "bool")

_DOLLAR_TAG_RE = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*\$|\$\$")
_PARAM_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_AUTO_INT_RE = re.compile(r"-?(?:0|[1-9][0-9]*)")
_AUTO_FLOAT_RE = re.compile(r"-?(?:0|[1-9][0-9]*)\.[0-9]+")


@dataclass(slots=True)
class ParamInputState:
    """Remembered UI input state for a single named SQL parameter."""

    raw: str = ""
    is_null: bool = False
    kind: ParamKind = "auto"


def _scan_sql_parameters(sql: str, *, dialect: str = "sqlite") -> list[tuple[int, int, str]]:
    """Return (start, end, name) spans for :name placeholders outside quotes and comments."""
    spans: list[tuple[int, int, str]] = []
    n = len(sql)
    i = 0
    mysql_mode = dialect == "mysql"
    pg_mode = dialect == "postgresql"

    while i < n:
        ch = sql[i]
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            newline = sql.find("\n", i + 2)
            i = n if newline == -1 else newline + 1
            continue
        if mysql_mode and ch == "#":
            newline = sql.find("\n", i + 1)
            i = n if newline == -1 else newline + 1
            continue
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            if mysql_mode and i + 2 < n and sql[i + 2] == "!":
                end = sql.find("*/", i + 3)
                i = n if end == -1 else end + 2
                continue
            end = sql.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        if ch == "'":
            is_pg_escape = (
                pg_mode
                and i > 0
                and sql[i - 1] in ("e", "E")
                and (i < 2 or not _IDENT_CONT_RE.match(sql[i - 2]))
            )
            allow_bs = mysql_mode or is_pg_escape
            i += 1
            while i < n:
                if allow_bs and sql[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            continue
        if ch in ('"', "`"):
            quote = ch
            allow_bs = mysql_mode and quote == '"'
            i += 1
            while i < n:
                if allow_bs and sql[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if sql[i] == quote:
                    if i + 1 < n and sql[i + 1] == quote:
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            continue
        if pg_mode and ch == "$":
            tag_match = _DOLLAR_TAG_RE.match(sql, i)
            if tag_match:
                tag = tag_match.group(0)
                close = sql.find(tag, tag_match.end())
                i = n if close == -1 else close + len(tag)
                continue
        if ch == ":":
            if i + 1 < n and sql[i + 1] == ":":
                i += 2
                continue
            if i > 0 and (sql[i - 1].isalnum() or sql[i - 1] in ("_", ":")):
                i += 1
                continue
            name_match = _PARAM_NAME_RE.match(sql, i + 1)
            if name_match:
                spans.append((i, name_match.end(), name_match.group(0)))
                i = name_match.end()
                continue
        i += 1

    return spans


def extract_sql_parameters(sql: str, *, dialect: str = "sqlite") -> list[str]:
    """Return unique :name parameters in first-seen order."""
    seen: set[str] = set()
    names: list[str] = []
    for _, _, name in _scan_sql_parameters(sql, dialect=dialect):
        if name not in seen:
            seen.add(name)
            names.append(name)
    return names


def bind_sql_parameters(
    sql: str,
    params: Mapping[str, Any],
    *,
    dialect: str = "sqlite",
) -> tuple[str, list[Any]]:
    """Replace :name spans with DB-API placeholders and escape '%' for psycopg/PyMySQL."""
    spans = _scan_sql_parameters(sql, dialect=dialect)
    if not spans:
        return sql, []

    escape_pct = dialect in ("postgresql", "mysql")
    ph = placeholder_for(dialect)
    parts: list[str] = []
    bound_values: list[Any] = []
    pos = 0

    for start, end, name in spans:
        if name not in params:
            raise ValueError(f"Missing value for parameter :{name}")
        chunk = sql[pos:start]
        parts.append(chunk.replace("%", "%%") if escape_pct else chunk)
        parts.append(ph)
        bound_values.append(params[name])
        pos = end

    tail = sql[pos:]
    parts.append(tail.replace("%", "%%") if escape_pct else tail)
    return "".join(parts), bound_values


def render_sql_parameter_preview(
    sql: str,
    params: Mapping[str, Any],
    *,
    dialect: str = "sqlite",
) -> str:
    """Render SQL with bound parameter values formatted as readable dialect literals."""
    spans = _scan_sql_parameters(sql, dialect=dialect)
    if not spans:
        return sql

    parts: list[str] = []
    pos = 0
    for start, end, name in spans:
        parts.append(sql[pos:start])
        if name in params:
            parts.append(format_sql_export_literal(params[name], dialect))
        else:
            parts.append(f":{name}")
        pos = end
    parts.append(sql[pos:])
    return "".join(parts)


def coerce_param_value(
    raw: str,
    *,
    is_null: bool = False,
    kind: ParamKind = "auto",
) -> Any:
    """Convert a modal text input string into a typed Python bind parameter."""
    if is_null:
        return None
    if kind == "text":
        return raw
    if kind == "int":
        try:
            return int(raw.strip())
        except ValueError as exc:
            raise ValueError("Invalid integer value.") from exc
    if kind == "float":
        try:
            val = float(raw.strip())
        except ValueError as exc:
            raise ValueError("Invalid float value.") from exc
        if not math.isfinite(val):
            raise ValueError("Invalid float value.")
        return val
    if kind == "bool":
        low = raw.strip().lower()
        if low in ("true", "1", "yes"):
            return True
        if low in ("false", "0", "no"):
            return False
        raise ValueError("Invalid boolean (use true/false, 1/0, yes/no).")

    if raw == "":
        return ""
    stripped = raw.strip()
    if _AUTO_INT_RE.fullmatch(stripped):
        return int(stripped)
    if _AUTO_FLOAT_RE.fullmatch(stripped):
        val = float(stripped)
        return val if math.isfinite(val) else raw
    low = stripped.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    return raw
