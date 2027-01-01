# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""Dialect-aware DDL, Table Designer, session control, and SQL template builders."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from carinasql.sql_utils import _IDENT_CONT_RE, qualify_table, quote_ident

_NUMERIC_TYPE_TOKENS = (
    "int",
    "serial",
    "numeric",
    "decimal",
    "real",
    "float",
    "double",
    "dec",
    "fixed",
    "number",
)


def build_rename_table_statement(
    dialect: str,
    schema: str | None,
    table: str,
    new_name: str,
) -> tuple[str, str]:
    """Build dialect-quoted table rename SQL and preview."""
    cleaned = new_name.strip()
    if not cleaned:
        raise ValueError("New table name is required.")
    source = qualify_table(schema, table, dialect)
    if dialect == "mysql":
        dest = qualify_table(schema, cleaned, dialect)
        sql = f"RENAME TABLE {source} TO {dest}"
    else:
        sql = f"ALTER TABLE {source} RENAME TO {quote_ident(cleaned, dialect)}"
    return sql, f"{sql};"


def build_truncate_table_statement(
    dialect: str,
    schema: str | None,
    table: str,
) -> tuple[str, str]:
    """Build dialect-quoted truncate SQL (DELETE FROM on SQLite) and preview."""
    target = qualify_table(schema, table, dialect)
    sql = f"DELETE FROM {target}" if dialect == "sqlite" else f"TRUNCATE TABLE {target}"
    return sql, f"{sql};"


def build_drop_object_statement(
    dialect: str,
    schema: str | None,
    name: str,
    object_type: Literal["table", "view"],
) -> tuple[str, str]:
    """Build dialect-quoted DROP TABLE / DROP VIEW SQL and preview."""
    kind = "VIEW" if object_type == "view" else "TABLE"
    sql = f"DROP {kind} {qualify_table(schema, name, dialect)}"
    return sql, f"{sql};"


def build_create_database_statement(dialect: str, database: str) -> tuple[str, str]:
    """Build dialect-quoted CREATE DATABASE SQL and preview for PostgreSQL/MySQL."""
    if dialect not in ("postgresql", "mysql"):
        raise ValueError(f"Creating databases is not supported for {dialect}.")
    cleaned = database.strip()
    if not cleaned:
        raise ValueError("Database name is required.")
    sql = f"CREATE DATABASE {quote_ident(cleaned, dialect)}"
    return sql, f"{sql};"


def build_drop_database_statement(dialect: str, database: str) -> tuple[str, str]:
    """Build dialect-quoted DROP DATABASE SQL and preview for PostgreSQL/MySQL."""
    if dialect not in ("postgresql", "mysql"):
        raise ValueError(f"Dropping databases is not supported for {dialect}.")
    cleaned = database.strip()
    if not cleaned:
        raise ValueError("Database name is required.")
    sql = f"DROP DATABASE {quote_ident(cleaned, dialect)}"
    return sql, f"{sql};"


VALID_FK_ACTIONS = frozenset(
    {"NO ACTION", "RESTRICT", "CASCADE", "SET NULL", "SET DEFAULT"}
)

DIALECT_TYPE_PRESETS: dict[str, tuple[str, ...]] = {
    "postgresql": (
        "BIGSERIAL",
        "SERIAL",
        "INTEGER",
        "BIGINT",
        "SMALLINT",
        "TEXT",
        "VARCHAR(255)",
        "BOOLEAN",
        "NUMERIC(10, 2)",
        "UUID",
        "TIMESTAMPTZ",
        "TIMESTAMP",
        "DATE",
        "JSONB",
        "JSON",
        "BYTEA",
    ),
    "mysql": (
        "BIGINT",
        "INT",
        "SMALLINT",
        "TINYINT(1)",
        "VARCHAR(255)",
        "TEXT",
        "DECIMAL(10, 2)",
        "BOOLEAN",
        "DATETIME",
        "TIMESTAMP",
        "DATE",
        "JSON",
        "BLOB",
        "CHAR(36)",
    ),
    "sqlite": ("INTEGER", "TEXT", "REAL", "BLOB", "NUMERIC"),
}


@dataclass(slots=True)
class ColumnDef:
    name: str
    data_type: str
    nullable: bool = True
    default: str = ""
    is_primary_key: bool = False
    auto_increment: bool = False
    unique: bool = False
    extra: str = ""


@dataclass(slots=True)
class IndexDef:
    name: str
    columns: list[str]
    unique: bool = False


@dataclass(slots=True)
class ForeignKeyDef:
    column: str
    ref_table: str
    ref_column: str
    on_update: str = ""
    on_delete: str = ""
    name: str = ""
    ref_schema: str = ""


def _validate_column_expr(expr: str, label: str, dialect: str) -> None:
    """Reject control bytes, comments, stacked semicolons, and unbalanced quotes/parens."""
    if "\x00" in expr:
        raise ValueError(f"{label} cannot contain NUL bytes.")
    allow_bs = dialect == "mysql"
    paren_depth = 0
    i = 0
    n = len(expr)
    while i < n:
        ch = expr[i]
        if ch == "'":
            is_pg_escape = (
                dialect == "postgresql"
                and i > 0
                and expr[i - 1] in ("e", "E")
                and (i < 2 or not _IDENT_CONT_RE.match(expr[i - 2]))
            )
            bs = allow_bs or is_pg_escape
            i += 1
            closed = False
            while i < n:
                if bs and expr[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if expr[i] == "'":
                    if i + 1 < n and expr[i + 1] == "'":
                        i += 2
                        continue
                    i += 1
                    closed = True
                    break
                i += 1
            if not closed:
                raise ValueError(f"{label} has an unterminated string literal.")
            continue
        if ch == ";":
            raise ValueError(f"{label} cannot contain semicolons.")
        if ch == "-" and i + 1 < n and expr[i + 1] == "-":
            raise ValueError(f"{label} cannot contain SQL comments.")
        if ch == "/" and i + 1 < n and expr[i + 1] == "*":
            raise ValueError(f"{label} cannot contain SQL comments.")
        if dialect == "mysql" and ch == "#":
            raise ValueError(f"{label} cannot contain SQL comments.")
        if ch == "(":
            paren_depth += 1
        elif ch == ")":
            paren_depth -= 1
            if paren_depth < 0:
                raise ValueError(f"{label} has unbalanced parentheses.")
        i += 1
    if paren_depth != 0:
        raise ValueError(f"{label} has unbalanced parentheses.")


def _format_column_def_sql(
    dialect: str,
    col: ColumnDef,
    *,
    inline_sqlite_pk: bool = False,
) -> str:
    col_name = col.name.strip()
    dtype = col.data_type.strip()
    if not col_name:
        raise ValueError("Column name is required.")
    if not dtype:
        raise ValueError(f"Data type is required for column {col_name!r}.")
    _validate_column_expr(dtype, f"Data type for column {col_name!r}", dialect)
    default_expr = col.default.strip()
    if col.auto_increment and default_expr:
        raise ValueError(
            f"Auto-increment/Identity column {col_name!r} cannot also have a DEFAULT value."
        )
    dtype_low = dtype.lower()
    if dialect == "sqlite" and col.auto_increment:
        if not inline_sqlite_pk:
            raise ValueError(
                "SQLite AUTOINCREMENT requires a single INTEGER PRIMARY KEY column."
            )
        if dtype.upper() != "INTEGER":
            raise ValueError("SQLite AUTOINCREMENT requires INTEGER data type.")
        parts = [quote_ident(col_name, dialect), "INTEGER PRIMARY KEY AUTOINCREMENT"]
        if col.unique and "unique" not in dtype_low:
            parts.append("UNIQUE")
        return " ".join(parts)

    parts = [quote_ident(col_name, dialect), dtype]
    if (
        not col.nullable or (col.auto_increment and dialect == "postgresql")
    ) and "not null" not in dtype_low:
        parts.append("NOT NULL")
    if col.auto_increment:
        if dialect == "postgresql":
            if "serial" not in dtype_low and "identity" not in dtype_low:
                parts.append("GENERATED BY DEFAULT AS IDENTITY")
        elif dialect == "mysql":
            if "auto_increment" not in dtype_low:
                parts.append("AUTO_INCREMENT")
    if col.unique and "unique" not in dtype_low:
        parts.append("UNIQUE")
    if default_expr:
        _validate_column_expr(default_expr, f"DEFAULT expression for column {col_name!r}", dialect)
        parts.append(f"DEFAULT {default_expr}")
    return " ".join(parts)


def _format_fk_clause(dialect: str, fk: ForeignKeyDef) -> str:
    col_name = fk.column.strip()
    ref_table = fk.ref_table.strip()
    ref_col = fk.ref_column.strip()
    if not col_name or not ref_table or not ref_col:
        raise ValueError("Foreign key column, referenced table, and referenced column are required.")
    on_update = fk.on_update.strip().upper()
    on_delete = fk.on_delete.strip().upper()
    if on_update and on_update not in VALID_FK_ACTIONS:
        raise ValueError(f"Unsupported ON UPDATE action: {fk.on_update!r}")
    if on_delete and on_delete not in VALID_FK_ACTIONS:
        raise ValueError(f"Unsupported ON DELETE action: {fk.on_delete!r}")

    prefix = f"CONSTRAINT {quote_ident(fk.name.strip(), dialect)} " if fk.name.strip() else ""
    ref_target = (
        quote_ident(ref_table, dialect)
        if dialect == "sqlite"
        else qualify_table(fk.ref_schema.strip() or None, ref_table, dialect)
    )
    clause = (
        f"{prefix}FOREIGN KEY ({quote_ident(col_name, dialect)}) "
        f"REFERENCES {ref_target} ({quote_ident(ref_col, dialect)})"
    )
    if on_update:
        clause += f" ON UPDATE {on_update}"
    if on_delete:
        clause += f" ON DELETE {on_delete}"
    return clause


def build_create_index_statement(
    dialect: str,
    schema: str | None,
    table: str,
    index: IndexDef,
) -> tuple[str, str]:
    """Build dialect-aware CREATE [UNIQUE] INDEX SQL and preview."""
    tbl = table.strip()
    idx_name = index.name.strip()
    cols = [c.strip() for c in index.columns if c.strip()]
    if not tbl:
        raise ValueError("Table name is required.")
    if not idx_name:
        raise ValueError("Index name is required.")
    if not cols:
        raise ValueError("At least one column is required for an index.")
    unique_kw = "UNIQUE " if index.unique else ""
    cols_sql = ", ".join(quote_ident(c, dialect) for c in cols)
    if dialect == "sqlite":
        # SQLite qualifies the index name with the schema, not the ON table target.
        sql = (
            f"CREATE {unique_kw}INDEX {qualify_table(schema, idx_name, dialect)} "
            f"ON {quote_ident(tbl, dialect)} ({cols_sql})"
        )
    else:
        sql = (
            f"CREATE {unique_kw}INDEX {quote_ident(idx_name, dialect)} "
            f"ON {qualify_table(schema, tbl, dialect)} ({cols_sql})"
        )
    return sql, f"{sql};"


def build_drop_index_statement(
    dialect: str,
    schema: str | None,
    table: str,
    index_name: str,
) -> tuple[str, str]:
    """Build dialect-aware DROP INDEX SQL and preview."""
    idx_name = index_name.strip()
    if not idx_name:
        raise ValueError("Index name is required.")
    if dialect == "mysql":
        tbl = table.strip()
        if not tbl:
            raise ValueError("Table name is required for MySQL DROP INDEX.")
        sql = f"DROP INDEX {quote_ident(idx_name, dialect)} ON {qualify_table(schema, tbl, dialect)}"
    else:
        sql = f"DROP INDEX {qualify_table(schema, idx_name, dialect)}"
    return sql, f"{sql};"


def build_create_table_statements(
    dialect: str,
    schema: str | None,
    table: str,
    columns: Sequence[ColumnDef],
    *,
    indexes: Sequence[IndexDef] = (),
    foreign_keys: Sequence[ForeignKeyDef] = (),
) -> tuple[list[str], str]:
    """Build dialect-aware CREATE TABLE and secondary CREATE INDEX statements."""
    tbl = table.strip()
    if not tbl:
        raise ValueError("Table name is required.")
    if not columns:
        raise ValueError("At least one column is required.")
    pk_candidates = [
        col for col in columns if col.is_primary_key and "primary key" not in col.data_type.lower()
    ]
    sqlite_ai_col: str | None = None
    if dialect == "sqlite":
        ai_cols = [col for col in columns if col.auto_increment]
        if ai_cols:
            if (
                len(ai_cols) != 1
                or len(pk_candidates) != 1
                or pk_candidates[0].name.strip().lower() != ai_cols[0].name.strip().lower()
            ):
                raise ValueError(
                    "SQLite AUTOINCREMENT requires a single INTEGER PRIMARY KEY column."
                )
            sqlite_ai_col = ai_cols[0].name.strip().lower()

    seen_cols: set[str] = set()
    body_lines: list[str] = []
    pk_cols: list[str] = []
    for col in columns:
        norm = col.name.strip().lower()
        if norm in seen_cols:
            raise ValueError(f"Duplicate column name: {col.name.strip()!r}")
        if norm:
            seen_cols.add(norm)
        is_inline_ai = sqlite_ai_col is not None and norm == sqlite_ai_col
        body_lines.append(_format_column_def_sql(dialect, col, inline_sqlite_pk=is_inline_ai))
        if (
            col.is_primary_key
            and "primary key" not in col.data_type.lower()
            and not is_inline_ai
        ):
            pk_cols.append(col.name.strip())
    if pk_cols:
        pk_sql = ", ".join(quote_ident(c, dialect) for c in pk_cols)
        body_lines.append(f"PRIMARY KEY ({pk_sql})")
    for fk in foreign_keys:
        body_lines.append(_format_fk_clause(dialect, fk))

    create_sql = (
        f"CREATE TABLE {qualify_table(schema, tbl, dialect)} (\n"
        + ",\n".join(f"    {line}" for line in body_lines)
        + "\n)"
    )
    statements = [create_sql]
    for idx in indexes:
        idx_sql, _ = build_create_index_statement(dialect, schema, tbl, idx)
        statements.append(idx_sql)
    preview = "\n\n".join(f"{stmt};" for stmt in statements)
    return statements, preview


def build_add_column_statement(
    dialect: str,
    schema: str | None,
    table: str,
    column: ColumnDef,
) -> tuple[str, str]:
    """Build dialect-aware ALTER TABLE ADD COLUMN SQL and preview."""
    tbl = table.strip()
    if not tbl:
        raise ValueError("Table name is required.")
    if dialect == "sqlite" and column.auto_increment:
        raise ValueError("SQLite does not support ALTER TABLE ADD COLUMN with AUTOINCREMENT.")
    if dialect == "sqlite" and column.unique:
        raise ValueError(
            "SQLite does not support ALTER TABLE ADD COLUMN UNIQUE; add a UNIQUE index instead."
        )
    sql = (
        f"ALTER TABLE {qualify_table(schema, tbl, dialect)} "
        f"ADD COLUMN {_format_column_def_sql(dialect, column)}"
    )
    return sql, f"{sql};"


def build_drop_column_statement(
    dialect: str,
    schema: str | None,
    table: str,
    column: str,
) -> tuple[str, str]:
    """Build dialect-aware ALTER TABLE DROP COLUMN SQL and preview."""
    tbl = table.strip()
    col = column.strip()
    if not tbl:
        raise ValueError("Table name is required.")
    if not col:
        raise ValueError("Column name is required.")
    sql = f"ALTER TABLE {qualify_table(schema, tbl, dialect)} DROP COLUMN {quote_ident(col, dialect)}"
    return sql, f"{sql};"


def build_rename_column_statement(
    dialect: str,
    schema: str | None,
    table: str,
    old_name: str,
    new_name: str,
) -> tuple[str, str]:
    """Build dialect-aware ALTER TABLE RENAME COLUMN SQL and preview."""
    tbl = table.strip()
    old = old_name.strip()
    new = new_name.strip()
    if not tbl:
        raise ValueError("Table name is required.")
    if not old or not new:
        raise ValueError("Old and new column names are required.")
    if old == new:
        raise ValueError("New column name must be different.")
    sql = (
        f"ALTER TABLE {qualify_table(schema, tbl, dialect)} "
        f"RENAME COLUMN {quote_ident(old, dialect)} TO {quote_ident(new, dialect)}"
    )
    return sql, f"{sql};"


def build_alter_column_statements(
    dialect: str,
    schema: str | None,
    table: str,
    old_col: ColumnDef,
    new_col: ColumnDef,
) -> tuple[list[str], str]:
    """Build dialect-aware ALTER COLUMN / MODIFY COLUMN statements and preview."""
    if dialect == "sqlite":
        raise ValueError("SQLite does not support ALTER TABLE MODIFY/ALTER COLUMN.")
    tbl = table.strip()
    col_name = new_col.name.strip()
    new_type = new_col.data_type.strip()
    new_default = new_col.default.strip()
    if not tbl:
        raise ValueError("Table name is required.")
    if not col_name:
        raise ValueError("Column name is required.")
    if not new_type:
        raise ValueError(f"Data type is required for column {col_name!r}.")
    _validate_column_expr(new_type, f"Data type for column {col_name!r}", dialect)
    if new_default:
        _validate_column_expr(new_default, f"DEFAULT expression for column {col_name!r}", dialect)

    extra_low = old_col.extra.lower()
    if "generated" in extra_low and "default_generated" not in extra_low:
        raise ValueError(f"Generated column {col_name!r} cannot be altered in-place.")

    type_changed = old_col.data_type.strip() != new_type
    null_changed = old_col.nullable != new_col.nullable
    default_changed = old_col.default.strip() != new_default
    if not (type_changed or null_changed or default_changed):
        raise ValueError(f"No changes detected for column {col_name!r}.")

    target = qualify_table(schema, tbl, dialect)
    qcol = quote_ident(col_name, dialect)

    if dialect == "postgresql":
        if default_changed and "identity" in extra_low:
            raise ValueError(
                f"Cannot SET/DROP DEFAULT on PostgreSQL identity column {col_name!r}."
            )
        actions: list[str] = []
        if type_changed:
            actions.append(f"ALTER COLUMN {qcol} TYPE {new_type}")
        if null_changed:
            actions.append(
                f"ALTER COLUMN {qcol} {'DROP NOT NULL' if new_col.nullable else 'SET NOT NULL'}"
            )
        if default_changed:
            if new_default:
                actions.append(f"ALTER COLUMN {qcol} SET DEFAULT {new_default}")
            else:
                actions.append(f"ALTER COLUMN {qcol} DROP DEFAULT")
        if len(actions) == 1:
            sql = f"ALTER TABLE {target} {actions[0]}"
        else:
            sql = f"ALTER TABLE {target}\n" + ",\n".join(f"    {a}" for a in actions)
        return [sql], f"{sql};"

    if dialect == "mysql":
        if default_changed and not type_changed and not null_changed:
            if new_default:
                sql = f"ALTER TABLE {target} ALTER COLUMN {qcol} SET DEFAULT {new_default}"
            else:
                sql = f"ALTER TABLE {target} ALTER COLUMN {qcol} DROP DEFAULT"
            return [sql], f"{sql};"
        keep_ai = old_col.auto_increment or new_col.auto_increment
        if keep_ai and new_default:
            raise ValueError(
                f"Auto-increment column {col_name!r} cannot also have a DEFAULT value."
            )
        null_kw = "NULL" if new_col.nullable else "NOT NULL"
        parts = [f"ALTER TABLE {target} MODIFY COLUMN {qcol} {new_type} {null_kw}"]
        if keep_ai and "auto_increment" not in new_type.lower():
            parts.append("AUTO_INCREMENT")
        if new_default:
            parts.append(f"DEFAULT {new_default}")
        if (
            "on update current_timestamp" in extra_low
            and "on update" not in new_type.lower()
        ):
            parts.append("ON UPDATE CURRENT_TIMESTAMP")
        sql = " ".join(parts)
        return [sql], f"{sql};"

    raise ValueError(f"ALTER COLUMN is not supported for {dialect}.")


def build_add_foreign_key_statement(
    dialect: str,
    schema: str | None,
    table: str,
    fk: ForeignKeyDef,
) -> tuple[str, str]:
    """Build dialect-aware ALTER TABLE ADD FOREIGN KEY SQL and preview."""
    if dialect == "sqlite":
        raise ValueError("SQLite does not support ALTER TABLE ADD FOREIGN KEY.")
    tbl = table.strip()
    if not tbl:
        raise ValueError("Table name is required.")
    sql = f"ALTER TABLE {qualify_table(schema, tbl, dialect)} ADD {_format_fk_clause(dialect, fk)}"
    return sql, f"{sql};"


def build_drop_foreign_key_statement(
    dialect: str,
    schema: str | None,
    table: str,
    constraint_name: str,
) -> tuple[str, str]:
    """Build dialect-aware ALTER TABLE DROP FOREIGN KEY/CONSTRAINT SQL and preview."""
    if dialect == "sqlite":
        raise ValueError("SQLite does not support ALTER TABLE DROP FOREIGN KEY.")
    tbl = table.strip()
    cname = constraint_name.strip()
    if not tbl:
        raise ValueError("Table name is required.")
    if not cname:
        raise ValueError("Foreign key constraint name is required.")
    if dialect == "mysql":
        sql = (
            f"ALTER TABLE {qualify_table(schema, tbl, dialect)} "
            f"DROP FOREIGN KEY {quote_ident(cname, dialect)}"
        )
    else:
        sql = (
            f"ALTER TABLE {qualify_table(schema, tbl, dialect)} "
            f"DROP CONSTRAINT {quote_ident(cname, dialect)}"
        )
    return sql, f"{sql};"


def build_cancel_session_statement(
    dialect: str,
    pid: int,
    *,
    terminate: bool = False,
) -> tuple[str, str]:
    """Build dialect-specific query cancel or session termination SQL and preview."""
    if isinstance(pid, bool):
        raise ValueError("Session ID must be a positive integer.")
    try:
        session_id = int(pid)
    except (TypeError, ValueError) as exc:
        raise ValueError("Session ID must be a positive integer.") from exc
    if session_id <= 0:
        raise ValueError("Session ID must be a positive integer.")
    if dialect == "postgresql":
        func = "pg_terminate_backend" if terminate else "pg_cancel_backend"
        return (f"SELECT {func}(%s)", f"SELECT {func}({session_id});")
    if dialect == "mysql":
        kind = "CONNECTION" if terminate else "QUERY"
        return (f"KILL {kind} {session_id}", f"KILL {kind} {session_id};")
    raise ValueError(f"Session cancellation is not supported for {dialect}.")


def build_select_template(
    dialect: str,
    schema: str | None,
    table: str,
    columns: Sequence[str],
) -> str:
    """Build a SELECT template for a table or view."""
    target = qualify_table(schema, table, dialect)
    if not columns:
        return f"SELECT *\nFROM {target}\nLIMIT 100;"
    quoted = [quote_ident(c, dialect) for c in columns]
    if len(quoted) <= 4:
        return f"SELECT {', '.join(quoted)}\nFROM {target}\nLIMIT 100;"
    col_lines = ",\n    ".join(quoted)
    return f"SELECT\n    {col_lines}\nFROM {target}\nLIMIT 100;"


def _template_placeholder(data_type: str, nullable: bool) -> str:
    if nullable:
        return "NULL"
    lower = data_type.lower()
    if any(token in lower for token in _NUMERIC_TYPE_TOKENS):
        return "0"
    if "bool" in lower:
        return "FALSE"
    return "''"


def build_insert_template(
    dialect: str,
    schema: str | None,
    table: str,
    columns: Sequence[tuple[str, str, bool]],
) -> str:
    """Build an INSERT template from (name, data_type, nullable) column tuples."""
    target = qualify_table(schema, table, dialect)
    if not columns:
        if dialect == "mysql":
            return f"INSERT INTO {target} () VALUES ();"
        return f"INSERT INTO {target} DEFAULT VALUES;"
    col_list = ", ".join(quote_ident(name, dialect) for name, _, _ in columns)
    val_list = ", ".join(_template_placeholder(dtype, nullable) for _, dtype, nullable in columns)
    return f"INSERT INTO {target} ({col_list})\nVALUES ({val_list});"
