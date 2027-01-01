# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""Visual CREATE TABLE / ALTER TABLE designer dialog and pure DDL state machine."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import (
    Button,
    Checkbox,
    DataTable,
    Input,
    Label,
    OptionList,
    Select,
    Static,
    TabbedContent,
    TabPane,
    TextArea,
)

from carinasql.db import ColumnInfo, ForeignKeyInfo, IndexInfo
from carinasql.sql_complete import CompletionItem, SchemaCatalog
from carinasql.sql_ddl import (
    DIALECT_TYPE_PRESETS,
    ColumnDef,
    ForeignKeyDef,
    IndexDef,
    build_add_column_statement,
    build_add_foreign_key_statement,
    build_alter_column_statements,
    build_create_index_statement,
    build_create_table_statements,
    build_drop_column_statement,
    build_drop_foreign_key_statement,
    build_drop_index_statement,
    build_rename_column_statement,
)
from carinasql.sql_utils import qualify_table
from carinasql.ui.helpers import detect_sql_language
from carinasql.ui.modals.base import BaseModal
from carinasql.ui.modals.common import SqlNameModal
from carinasql.ui.tabs.autocomplete import AutocompletePopup

_FK_ACTIONS = ("NO ACTION", "RESTRICT", "CASCADE", "SET NULL", "SET DEFAULT")
_TYPE_PLACEHOLDERS: dict[str, str] = {
    "postgresql": "BIGSERIAL / VARCHAR(255)",
    "mysql": "BIGINT / VARCHAR(255)",
    "sqlite": "INTEGER / TEXT",
}
_TYPE_NAV_HIDE_KEYS = frozenset({"left", "right", "home", "end"})
_TAB_ID_MAP: dict[str, str] = {
    "columns": "td-tab-columns",
    "indexes": "td-tab-indexes",
    "fks": "td-tab-fks",
}
SuggestKind = Literal["type", "idx_cols", "fk_col", "fk_ref_table", "fk_ref_col"]


def _fk_action_options(default_label: str) -> list[tuple[str, str]]:
    return [(default_label, ""), *((a, a) for a in _FK_ACTIONS)]


def _format_col_flags(col: ColumnDef) -> str:
    flags: list[str] = []
    if col.is_primary_key:
        flags.append("PK")
    if col.auto_increment:
        flags.append("AI")
    if col.unique:
        flags.append("UQ")
    return ", ".join(flags)


def _match_candidates(
    options: list[str],
    query: str,
    *,
    kind: str,
    explicit: bool,
) -> list[CompletionItem]:
    needle = query.strip().lower()
    if not needle:
        return [CompletionItem(label=p, kind=kind) for p in options] if explicit else []
    prefix = [p for p in options if p.lower().startswith(needle)]
    substring = [p for p in options if not p.lower().startswith(needle) and needle in p.lower()]
    matches = prefix + substring
    if len(matches) == 1 and matches[0].lower() == needle and not explicit:
        return []
    return [CompletionItem(label=p, kind=kind) for p in matches]


def _match_type_presets(dialect: str, query: str, *, explicit: bool) -> list[CompletionItem]:
    presets = list(DIALECT_TYPE_PRESETS.get(dialect, ()))
    return _match_candidates(presets, query, kind="type", explicit=explicit)


def _comma_token_bounds(text: str, cursor_pos: int) -> tuple[int, int, str]:
    pos = max(0, min(cursor_pos, len(text)))
    left = text.rfind(",", 0, pos)
    raw_start = 0 if left == -1 else left + 1
    right = text.find(",", pos)
    end = len(text) if right == -1 else right
    segment = text[raw_start:end]
    leading_ws = len(segment) - len(segment.lstrip())
    start = raw_start + leading_ws
    return start, end, text[start:pos].strip()


class _DesignerSuggestInput(Input):
    """Compact input with popup autocomplete for types, columns, and catalog tables."""

    def __init__(
        self,
        *,
        modal: TableDesignerModal,
        field_kind: SuggestKind,
        replace_mode: Literal["whole", "comma_list"] = "whole",
        placeholder: str = "",
        id: str | None = None,
        classes: str = "",
    ) -> None:
        super().__init__(placeholder=placeholder, id=id, classes=classes)
        self._modal = modal
        self.field_kind: SuggestKind = field_kind
        self.replace_mode: Literal["whole", "comma_list"] = replace_mode

    def check_consume_key(self, key: str, character: str | None = None) -> bool:
        if key in ("ctrl+space", "ctrl+@", "down"):
            return True
        if self._modal.suggest_active_for(self) and key in (
            "tab",
            "shift+tab",
            "up",
            "enter",
            "escape",
        ):
            return True
        return super().check_consume_key(key, character)

    async def _on_key(self, event: events.Key) -> None:
        key = event.key
        if key in ("ctrl+space", "ctrl+@"):
            event.stop()
            event.prevent_default()
            self._modal.trigger_suggest(self, explicit=True)
            return

        if self._modal.suggest_active_for(self):
            if key in ("down", "tab"):
                event.stop()
                event.prevent_default()
                self._modal.move_suggest(1)
                return
            if key in ("up", "shift+tab"):
                event.stop()
                event.prevent_default()
                self._modal.move_suggest(-1)
                return
            if key == "enter":
                event.stop()
                event.prevent_default()
                self._modal.accept_suggest()
                return
            if key == "escape":
                event.stop()
                event.prevent_default()
                self._modal.hide_suggest()
                return
        elif key == "down":
            event.stop()
            event.prevent_default()
            self._modal.trigger_suggest(self, explicit=True)
            return

        await super()._on_key(event)

        if event.is_printable or key in ("backspace", "delete"):
            self._modal.trigger_suggest(self, explicit=False)
        elif key in _TYPE_NAV_HIDE_KEYS:
            self._modal.hide_suggest()

    def on_blur(self, _: events.Blur) -> None:
        self._modal.hide_suggest()


@dataclass(slots=True)
class TableDesignResult:
    table_name: str
    statements: list[str]
    preview_sql: str
    dropped_columns: set[str]
    renamed_columns: dict[str, str]
    open_in_sql: bool = False


@dataclass(slots=True)
class AlterProjection:
    col_rows: list[tuple[str, ColumnDef, int | None]]
    idx_rows: list[tuple[str, IndexDef, int | None]]
    fk_rows: list[tuple[str, ForeignKeyDef, int | None]]
    statements: list[str]
    dropped_columns: set[str]
    renamed_columns: dict[str, str]


@dataclass(slots=True)
class TableDesignState:
    """Pure CREATE/ALTER table state machine independent of Textual widgets."""

    mode: Literal["create", "alter"]
    dialect: str
    schema: str
    table: str = ""
    orig_cols: list[ColumnInfo] = field(default_factory=list)
    orig_idxs: list[IndexInfo] = field(default_factory=list)
    orig_fks: list[ForeignKeyInfo] = field(default_factory=list)
    create_cols: list[ColumnDef] = field(default_factory=list)
    create_idxs: list[IndexDef] = field(default_factory=list)
    create_fks: list[ForeignKeyDef] = field(default_factory=list)
    alter_ops: list[tuple[str, Any]] = field(default_factory=list)

    def project_alter(self) -> AlterProjection:
        col_rows: list[tuple[str, ColumnDef, int | None]] = [
            (
                "",
                ColumnDef(
                    name=c.name,
                    data_type=c.data_type,
                    nullable=c.nullable,
                    default="" if c.default is None else c.default,
                    is_primary_key=c.is_primary_key,
                    auto_increment=c.auto_increment,
                    extra=c.extra,
                ),
                None,
            )
            for c in self.orig_cols
        ]
        idx_rows: list[tuple[str, IndexDef, int | None]] = [
            ("", IndexDef(name=ix.name, columns=list(ix.columns), unique=ix.unique), None)
            for ix in self.orig_idxs
        ]
        fk_rows: list[tuple[str, ForeignKeyDef, int | None]] = [
            (
                "",
                ForeignKeyDef(
                    column=fk.column,
                    ref_table=fk.ref_table,
                    ref_column=fk.ref_column,
                    on_update=fk.on_update,
                    on_delete=fk.on_delete,
                    name=fk.constraint_name,
                    ref_schema=fk.ref_schema,
                ),
                None,
            )
            for fk in self.orig_fks
        ]
        statements: list[str] = []
        dropped_cols: set[str] = set()
        renamed_cols: dict[str, str] = {}

        for op_idx, (kind, payload) in enumerate(self.alter_ops):
            if kind == "add_col":
                col_rows.append(("ADD", payload, op_idx))
                sql, _ = build_add_column_statement(
                    self.dialect, self.schema, self.table, payload
                )
                statements.append(sql)
            elif kind == "drop_col":
                target = str(payload)
                for i, (st, cdef, oidx) in enumerate(col_rows):
                    if st != "DROP" and cdef.name == target:
                        col_rows[i] = ("DROP", cdef, oidx)
                        break
                dropped_any_renamed = False
                for orig_name, cur_name in list(renamed_cols.items()):
                    if cur_name == target:
                        renamed_cols.pop(orig_name, None)
                        dropped_cols.add(orig_name)
                        dropped_any_renamed = True
                if not dropped_any_renamed:
                    dropped_cols.add(target)
                sql, _ = build_drop_column_statement(
                    self.dialect, self.schema, self.table, target
                )
                statements.append(sql)
            elif kind == "rename_col":
                old_name, new_name = payload
                for i, (st, cdef, oidx) in enumerate(col_rows):
                    if st != "DROP" and cdef.name == old_name:
                        col_rows[i] = (
                            "ADD" if st == "ADD" else "REN",
                            ColumnDef(
                                name=new_name,
                                data_type=cdef.data_type,
                                nullable=cdef.nullable,
                                default=cdef.default,
                                is_primary_key=cdef.is_primary_key,
                                auto_increment=cdef.auto_increment,
                                unique=cdef.unique,
                                extra=cdef.extra,
                            ),
                            oidx,
                        )
                        break
                remapped = False
                for orig_name, cur_name in list(renamed_cols.items()):
                    if cur_name == old_name:
                        renamed_cols[orig_name] = new_name
                        remapped = True
                if not remapped:
                    renamed_cols[old_name] = new_name
                sql, _ = build_rename_column_statement(
                    self.dialect, self.schema, self.table, old_name, new_name
                )
                statements.append(sql)
            elif kind == "alter_col":
                col_name, old_cdef, new_cdef = payload
                for i, (st, cdef, oidx) in enumerate(col_rows):
                    if st != "DROP" and cdef.name == col_name:
                        col_rows[i] = (
                            "REN" if st == "REN" else "ALT",
                            ColumnDef(
                                name=cdef.name,
                                data_type=new_cdef.data_type,
                                nullable=new_cdef.nullable,
                                default=new_cdef.default,
                                is_primary_key=cdef.is_primary_key,
                                auto_increment=cdef.auto_increment,
                                unique=cdef.unique,
                                extra=cdef.extra,
                            ),
                            oidx,
                        )
                        break
                stmts, _ = build_alter_column_statements(
                    self.dialect, self.schema, self.table, old_cdef, new_cdef
                )
                statements.extend(stmts)
            elif kind == "add_idx":
                idx_rows.append(("ADD", payload, op_idx))
                sql, _ = build_create_index_statement(
                    self.dialect, self.schema, self.table, payload
                )
                statements.append(sql)
            elif kind == "drop_idx":
                idx_name = str(payload)
                for i, (st, idef, oidx) in enumerate(idx_rows):
                    if st != "DROP" and idef.name == idx_name:
                        idx_rows[i] = ("DROP", idef, oidx)
                        break
                sql, _ = build_drop_index_statement(
                    self.dialect, self.schema, self.table, idx_name
                )
                statements.append(sql)
            elif kind == "add_fk":
                fk_rows.append(("ADD", payload, op_idx))
                sql, _ = build_add_foreign_key_statement(
                    self.dialect, self.schema, self.table, payload
                )
                statements.append(sql)
            elif kind == "drop_fk":
                cname = str(payload)
                for i, (st, fdef, oidx) in enumerate(fk_rows):
                    if st != "DROP" and fdef.name == cname:
                        fk_rows[i] = ("DROP", fdef, oidx)
                        break
                sql, _ = build_drop_foreign_key_statement(
                    self.dialect, self.schema, self.table, cname
                )
                statements.append(sql)

        return AlterProjection(
            col_rows=col_rows,
            idx_rows=idx_rows,
            fk_rows=fk_rows,
            statements=statements,
            dropped_columns=dropped_cols,
            renamed_columns=renamed_cols,
        )

    def active_column_names(self) -> set[str]:
        return {name.lower() for name in self.active_column_names_ordered()}

    def active_column_names_ordered(self) -> list[str]:
        if self.mode == "create":
            return [c.name for c in self.create_cols]
        proj = self.project_alter()
        return [cdef.name for st, cdef, _ in proj.col_rows if st != "DROP"]

    def active_index_names(self) -> set[str]:
        if self.mode == "create":
            return {ix.name.lower() for ix in self.create_idxs}
        proj = self.project_alter()
        return {idef.name.lower() for st, idef, _ in proj.idx_rows if st != "DROP"}

    def _has_dependent_alter_ops(self, op_idx: int, name: str) -> bool:
        tracked_names: set[str] = {name.lower()}
        orig_payload = self.alter_ops[op_idx][1]
        if isinstance(orig_payload, ColumnDef):
            tracked_names.add(orig_payload.name.lower())
        for k, p in self.alter_ops[op_idx + 1 :]:
            if (
                (k == "rename_col" and p[0].lower() in tracked_names)
                or (k == "drop_col" and str(p).lower() in tracked_names)
                or (k == "alter_col" and str(p[0]).lower() in tracked_names)
                or (k == "add_idx" and any(c.lower() in tracked_names for c in p.columns))
                or (k == "add_fk" and p.column.lower() in tracked_names)
            ):
                return True
        return False

    def _build_validated_column(
        self,
        name: str,
        dtype: str,
        *,
        nullable: bool,
        default: str,
        is_primary_key: bool,
        auto_increment: bool,
        unique: bool,
        exclude_name: str | None = None,
    ) -> ColumnDef:
        cleaned_name = name.strip()
        cleaned_type = dtype.strip()
        cleaned_default = default.strip()
        if not cleaned_name or not cleaned_type:
            raise ValueError("Column name and data type are required.")
        existing = self.active_column_names()
        if exclude_name is not None:
            existing.discard(exclude_name.lower())
        if cleaned_name.lower() in existing:
            raise ValueError(f"Column {cleaned_name!r} already exists.")
        if auto_increment and cleaned_default:
            raise ValueError(
                f"Auto-increment/Identity column {cleaned_name!r} cannot also have a DEFAULT value."
            )
        if self.mode == "alter" and self.dialect == "sqlite":
            if auto_increment:
                raise ValueError("SQLite does not support ALTER TABLE ADD COLUMN with AUTOINCREMENT.")
            if unique:
                raise ValueError(
                    "SQLite does not support ALTER TABLE ADD COLUMN UNIQUE; add a UNIQUE index instead."
                )
            if not nullable and not cleaned_default:
                raise ValueError("SQLite ALTER TABLE ADD COLUMN NOT NULL requires a DEFAULT value.")
        pk = is_primary_key if self.mode == "create" else False
        ai = auto_increment if self.mode == "create" else False
        if ai:
            nullable = False
            if self.dialect == "sqlite":
                if cleaned_type.upper() != "INTEGER":
                    raise ValueError("SQLite AUTOINCREMENT requires INTEGER data type.")
                pk = True
        if pk:
            nullable = False
        return ColumnDef(
            name=cleaned_name,
            data_type=cleaned_type,
            nullable=nullable,
            default=cleaned_default,
            is_primary_key=pk,
            auto_increment=ai,
            unique=unique,
        )

    def add_column(
        self,
        name: str,
        dtype: str,
        *,
        nullable: bool = True,
        default: str = "",
        is_primary_key: bool = False,
        auto_increment: bool = False,
        unique: bool = False,
    ) -> str:
        cdef = self._build_validated_column(
            name,
            dtype,
            nullable=nullable,
            default=default,
            is_primary_key=is_primary_key,
            auto_increment=auto_increment,
            unique=unique,
        )
        if self.mode == "create":
            self.create_cols.append(cdef)
        else:
            self.alter_ops.append(("add_col", cdef))
        return f"Added column {cdef.name}."

    def update_column(
        self,
        status: str,
        old_name: str,
        op_idx: int | None,
        *,
        name: str,
        dtype: str,
        nullable: bool = True,
        default: str = "",
        is_primary_key: bool = False,
        auto_increment: bool = False,
        unique: bool = False,
    ) -> str:
        if self.mode == "create":
            if op_idx is None or not (0 <= op_idx < len(self.create_cols)):
                raise ValueError("Select a column row to update.")
            cdef = self._build_validated_column(
                name,
                dtype,
                nullable=nullable,
                default=default,
                is_primary_key=is_primary_key,
                auto_increment=auto_increment,
                unique=unique,
                exclude_name=old_name,
            )
            self.create_cols[op_idx] = cdef
            if old_name != cdef.name:
                old_low = old_name.lower()
                for ix in self.create_idxs:
                    ix.columns = [cdef.name if c.lower() == old_low else c for c in ix.columns]
                for fk in self.create_fks:
                    if fk.column.lower() == old_low:
                        fk.column = cdef.name
            return f"Updated column {cdef.name}."

        if status == "DROP":
            raise ValueError(f"Cannot edit dropped column {old_name!r}.")

        if status == "ADD":
            if op_idx is None or not (0 <= op_idx < len(self.alter_ops)):
                raise ValueError("Selected column is no longer a pending ADD operation.")
            if self.alter_ops[op_idx][0] != "add_col":
                raise ValueError("Selected column is no longer a pending ADD operation.")
            if self._has_dependent_alter_ops(op_idx, old_name):
                raise ValueError(
                    f"Column {old_name!r} has later queued ops; use Reset to clear."
                )
            cdef = self._build_validated_column(
                name,
                dtype,
                nullable=nullable,
                default=default,
                is_primary_key=False,
                auto_increment=False,
                unique=unique,
                exclude_name=old_name,
            )
            self.alter_ops[op_idx] = ("add_col", cdef)
            return f"Updated pending column {cdef.name}."

        proj = self.project_alter()
        curr = next(
            (cdef for st, cdef, _ in proj.col_rows if st != "DROP" and cdef.name == old_name),
            None,
        )
        if curr is None:
            raise ValueError(f"Column {old_name!r} was not found.")
        cleaned_name = name.strip()
        cleaned_type = dtype.strip()
        cleaned_default = default.strip()
        if not cleaned_name or not cleaned_type:
            raise ValueError("Column name and data type are required.")
        if curr.is_primary_key and nullable:
            raise ValueError(f"Primary key column {old_name!r} cannot be nullable.")
        name_changed = cleaned_name != old_name
        if name_changed and cleaned_name.lower() != old_name.lower() and cleaned_name.lower() in self.active_column_names():
            raise ValueError(f"Column {cleaned_name!r} already exists.")
        props_changed = (
            cleaned_type != curr.data_type.strip()
            or nullable != curr.nullable
            or cleaned_default != curr.default.strip()
        )
        if not name_changed and not props_changed:
            raise ValueError(f"No changes detected for column {old_name!r}.")
        if self.dialect == "sqlite" and props_changed:
            raise ValueError(
                "SQLite does not support ALTER COLUMN; use Rename Col to rename existing columns."
            )

        old_with_new_name = ColumnDef(
            name=cleaned_name,
            data_type=curr.data_type,
            nullable=curr.nullable,
            default=curr.default,
            is_primary_key=curr.is_primary_key,
            auto_increment=curr.auto_increment,
            unique=curr.unique,
            extra=curr.extra,
        )
        new_cdef = ColumnDef(
            name=cleaned_name,
            data_type=cleaned_type,
            nullable=nullable,
            default=cleaned_default,
            is_primary_key=curr.is_primary_key,
            auto_increment=curr.auto_increment,
            unique=curr.unique,
            extra=curr.extra,
        )
        if props_changed:
            # Validate before mutating alter_ops so invalid alter never leaves a dangling rename.
            build_alter_column_statements(
                self.dialect, self.schema, self.table, old_with_new_name, new_cdef
            )
        if name_changed:
            self.rename_column(status, old_name, cleaned_name)
        if props_changed:
            self.alter_ops.append(("alter_col", (cleaned_name, old_with_new_name, new_cdef)))
        if name_changed and props_changed:
            return f"Queued rename {old_name} -> {cleaned_name} and ALTER COLUMN."
        if name_changed:
            return f"Queued rename {old_name} -> {cleaned_name}."
        return f"Queued ALTER COLUMN {cleaned_name}."

    def move_column(self, index: int, delta: int) -> int:
        if self.mode != "create":
            raise ValueError("Column reordering is only available in create mode.")
        if not (0 <= index < len(self.create_cols)):
            return index
        new_index = index + delta
        if not (0 <= new_index < len(self.create_cols)):
            return index
        self.create_cols[index], self.create_cols[new_index] = (
            self.create_cols[new_index],
            self.create_cols[index],
        )
        return new_index

    def rename_column(self, status: str, old_name: str, new_name: str) -> str:
        if self.mode != "alter":
            raise ValueError("Rename is only available in alter mode.")
        if status == "DROP":
            raise ValueError(f"Cannot rename dropped column {old_name!r}.")
        cleaned = new_name.strip()
        if not cleaned or cleaned == old_name:
            raise ValueError("New column name must be different.")
        if cleaned.lower() != old_name.lower() and cleaned.lower() in self.active_column_names():
            raise ValueError(f"Column {cleaned!r} already exists.")
        self.alter_ops.append(("rename_col", (old_name, cleaned)))
        return f"Queued rename {old_name} -> {cleaned}."

    def delete_column(self, status: str, name: str, op_idx: int | None) -> str:
        if self.mode == "create":
            if op_idx is not None:
                name_low = name.lower()
                in_idx = any(
                    any(c.lower() == name_low for c in ix.columns) for ix in self.create_idxs
                )
                in_fk = any(fk.column.lower() == name_low for fk in self.create_fks)
                if in_idx or in_fk:
                    raise ValueError(
                        f"Column {name!r} is referenced by an index or foreign key; remove it first."
                    )
                self.create_cols.pop(op_idx)
            return f"Removed column {name}."
        if status == "DROP":
            raise ValueError(f"Column {name!r} is already marked DROP.")
        if status == "ADD" and op_idx is not None:
            if self._has_dependent_alter_ops(op_idx, name):
                raise ValueError(
                    f"Column {name!r} has later queued ops; use Reset to clear."
                )
            self.alter_ops.pop(op_idx)
            return f"Removed pending column {name}."
        self.alter_ops.append(("drop_col", name))
        return f"Queued DROP COLUMN {name}."

    def add_index(self, idx_name: str, raw_cols: str, *, unique: bool = False) -> str:
        cleaned = idx_name.strip()
        cols = [c.strip() for c in raw_cols.split(",") if c.strip()]
        if not cleaned or not cols:
            raise ValueError("Index name and column(s) are required.")
        if cleaned.lower() in self.active_index_names():
            raise ValueError(f"Index {cleaned!r} already exists.")
        active_cols = self.active_column_names()
        unknown = [c for c in cols if c.lower() not in active_cols]
        if unknown:
            raise ValueError(f"Unknown index column(s): {', '.join(unknown)}.")
        idef = IndexDef(name=cleaned, columns=cols, unique=unique)
        if self.mode == "create":
            self.create_idxs.append(idef)
        else:
            self.alter_ops.append(("add_idx", idef))
        return f"Added index {cleaned}."

    def delete_index(self, status: str, idx_name: str, op_idx: int | None) -> str:
        if self.mode == "create":
            if op_idx is not None:
                self.create_idxs.pop(op_idx)
            return f"Removed index {idx_name}."
        if status == "DROP":
            raise ValueError(f"Index {idx_name!r} is already marked DROP.")
        if status == "ADD" and op_idx is not None:
            self.alter_ops.pop(op_idx)
            return f"Removed pending index {idx_name}."
        if (self.dialect == "mysql" and idx_name.upper() == "PRIMARY") or (
            self.dialect == "sqlite" and idx_name.startswith("sqlite_autoindex_")
        ):
            raise ValueError(f"Cannot drop internal/primary index {idx_name!r}.")
        self.alter_ops.append(("drop_idx", idx_name))
        return f"Queued DROP INDEX {idx_name}."

    def add_fk(
        self,
        col: str,
        ref_table: str,
        ref_col: str,
        *,
        name: str = "",
        on_delete: str = "",
        on_update: str = "",
    ) -> str:
        if self.mode == "alter" and self.dialect == "sqlite":
            raise ValueError("SQLite does not support ALTER TABLE ADD FOREIGN KEY.")
        col = col.strip()
        ref_table = ref_table.strip()
        ref_col = ref_col.strip()
        fk_name = name.strip()
        if not col or not ref_table or not ref_col:
            raise ValueError("FK column, referenced table, and referenced column are required.")
        if col.lower() not in self.active_column_names():
            raise ValueError(f"Unknown FK column: {col!r}.")
        ref_schema = "" if self.dialect == "sqlite" else self.schema
        target_ref_table = ref_table
        if self.dialect != "sqlite" and "." in ref_table:
            parts = ref_table.split(".", 1)
            if parts[0].strip() and parts[1].strip():
                ref_schema, target_ref_table = parts[0].strip(), parts[1].strip()
        fdef = ForeignKeyDef(
            column=col,
            ref_table=target_ref_table,
            ref_column=ref_col,
            on_update=on_update,
            on_delete=on_delete,
            name=fk_name,
            ref_schema=ref_schema,
        )
        if self.mode == "create":
            self.create_fks.append(fdef)
        else:
            self.alter_ops.append(("add_fk", fdef))
        return f"Added FK on {col}."

    def delete_fk(self, status: str, cname: str, op_idx: int | None) -> str:
        if self.mode == "alter" and self.dialect == "sqlite":
            raise ValueError("SQLite does not support ALTER TABLE DROP FOREIGN KEY.")
        if self.mode == "create":
            if op_idx is not None:
                self.create_fks.pop(op_idx)
            return "Removed foreign key."
        if status == "DROP":
            raise ValueError(f"Foreign key {cname!r} is already marked DROP.")
        if status == "ADD" and op_idx is not None:
            self.alter_ops.pop(op_idx)
            return "Removed pending foreign key."
        if not cname:
            raise ValueError("Constraint name is unavailable; cannot generate DROP FOREIGN KEY.")
        self.alter_ops.append(("drop_fk", cname))
        return f"Queued drop FK {cname}."

    def build_result(self, table_name_input: str = "") -> tuple[TableDesignResult | None, str]:
        """Return (pending_result_or_none, preview_or_error_text)."""
        if self.mode == "create":
            table_name = table_name_input.strip()
            if not table_name:
                return None, "-- Enter a table name to preview SQL."
            if not self.create_cols:
                return None, "-- Add at least one column to preview SQL."
            stmts, preview = build_create_table_statements(
                self.dialect,
                self.schema,
                table_name,
                self.create_cols,
                indexes=self.create_idxs,
                foreign_keys=self.create_fks,
            )
            return (
                TableDesignResult(
                    table_name=table_name,
                    statements=stmts,
                    preview_sql=preview,
                    dropped_columns=set(),
                    renamed_columns={},
                ),
                preview,
            )

        proj = self.project_alter()
        if not proj.statements:
            return None, "-- No pending alterations."
        preview = "\n\n".join(f"{s};" for s in proj.statements)
        return (
            TableDesignResult(
                table_name=self.table,
                statements=proj.statements,
                preview_sql=preview,
                dropped_columns=proj.dropped_columns,
                renamed_columns=proj.renamed_columns,
            ),
            preview,
        )


class TableDesignerModal(BaseModal[TableDesignResult | None]):
    """Visual CREATE TABLE and ALTER TABLE designer with live dialect-aware DDL preview."""

    dialog_classes = "modal-dialog modal-xl modal-table-designer"

    def __init__(
        self,
        *,
        mode: Literal["create", "alter"],
        dialect: str,
        schema: str,
        table: str = "",
        columns: list[ColumnInfo] | None = None,
        indexes: list[IndexInfo] | None = None,
        foreign_keys: list[ForeignKeyInfo] | None = None,
        catalog: SchemaCatalog | None = None,
        initial_tab: Literal["columns", "indexes", "fks"] = "columns",
    ) -> None:
        title = (
            f"Create Table ({schema})"
            if mode == "create"
            else f"Alter Table: {qualify_table(schema, table, dialect)}"
        )
        super().__init__(title)
        self._state = TableDesignState(
            mode=mode,
            dialect=dialect,
            schema=schema,
            table=table,
            orig_cols=list(columns or []),
            orig_idxs=list(indexes or []),
            orig_fks=list(foreign_keys or []),
        )
        self._catalog = catalog
        self._initial_tab: Literal["columns", "indexes", "fks"] = initial_tab
        self._col_row_meta: list[tuple[str, str, int | None, ColumnDef]] = []
        self._idx_row_meta: list[tuple[str, str, int | None]] = []
        self._fk_row_meta: list[tuple[str, str, int | None]] = []
        self._pending_result: TableDesignResult | None = None
        self._editing_col: tuple[str, str, int | None] | None = None
        self._active_suggest_input: _DesignerSuggestInput | None = None
        self._type_popup = AutocompletePopup(self, ".td-type-autocomplete")

    def compose_body(self) -> ComposeResult:
        mode = self._state.mode
        dialect = self._state.dialect
        if mode == "create":
            with Horizontal(classes="td-table-row"):
                yield Static("Table:", classes="td-inline-label")
                yield Input(
                    value=self._state.table,
                    placeholder="new_table_name",
                    id="td-table-name",
                    classes="td-compact-input",
                )
                yield Static(
                    Text(f"{self._state.schema} ({dialect})"),
                    classes="td-scope-meta",
                )
        else:
            target = qualify_table(self._state.schema, self._state.table, dialect)
            yield Static(Text(f"Target: {target} ({dialect})"), classes="modal-meta")

        type_placeholder = _TYPE_PLACEHOLDERS.get(dialect, "INTEGER / TEXT")
        initial_pane_id = _TAB_ID_MAP.get(self._initial_tab, "td-tab-columns")
        with TabbedContent(id="td-tabs", classes="td-tabs", initial=initial_pane_id):
            with TabPane("Columns", id="td-tab-columns"):
                yield DataTable(id="td-cols-table", cursor_type="row", zebra_stripes=True)
                with Horizontal(classes="td-form-row"):
                    yield Input(
                        placeholder="column_name",
                        id="td-col-name",
                        classes="td-compact-input td-w-name",
                    )
                    yield _DesignerSuggestInput(
                        modal=self,
                        field_kind="type",
                        placeholder=type_placeholder,
                        id="td-col-type",
                        classes="td-compact-input td-w-type",
                    )
                    yield Input(
                        placeholder="default expr",
                        id="td-col-default",
                        classes="td-compact-input td-w-default",
                    )
                with Horizontal(classes="td-flags-row"):
                    yield Checkbox("Null", value=True, id="td-col-nullable")
                    if not (mode == "alter" and dialect == "sqlite"):
                        yield Checkbox("UQ", value=False, id="td-col-unique")
                    if mode == "create":
                        yield Checkbox("PK", value=False, id="td-col-pk")
                        yield Checkbox("AI", value=False, id="td-col-autoinc")
                with Horizontal(classes="td-action-row"):
                    yield Button("+ Add Col", id="btn-td-add-col")
                    yield Button("Edit Col", id="btn-td-edit-col")
                    yield Button("Cancel Edit", id="btn-td-cancel-edit", classes="hidden")
                    if mode == "create":
                        yield Button("Up", id="btn-td-col-up")
                        yield Button("Down", id="btn-td-col-down")
                    if mode == "alter":
                        yield Button("Rename Col", id="btn-td-rename-col")
                    yield Button(
                        "Drop Col" if mode == "alter" else "Remove Col",
                        id="btn-td-del-col",
                        classes="btn-danger",
                    )
            with TabPane("Indexes", id="td-tab-indexes"):
                yield DataTable(id="td-idx-table", cursor_type="row", zebra_stripes=True)
                with Horizontal(classes="td-form-row"):
                    yield Input(
                        placeholder="idx_name",
                        id="td-idx-name",
                        classes="td-compact-input td-w-name",
                    )
                    yield _DesignerSuggestInput(
                        modal=self,
                        field_kind="idx_cols",
                        replace_mode="comma_list",
                        placeholder="col1, col2",
                        id="td-idx-cols",
                        classes="td-compact-input td-w-cols",
                    )
                    yield Checkbox("Unique", value=False, id="td-idx-unique")
                with Horizontal(classes="td-action-row"):
                    yield Button("+ Add Index", id="btn-td-add-idx")
                    yield Button(
                        "Drop Index" if mode == "alter" else "Remove Index",
                        id="btn-td-del-idx",
                        classes="btn-danger",
                    )
            with TabPane("Foreign Keys", id="td-tab-fks"):
                yield DataTable(id="td-fk-table", cursor_type="row", zebra_stripes=True)
                if mode == "alter" and dialect == "sqlite":
                    yield Static(
                        "SQLite does not support ALTER TABLE ADD/DROP FOREIGN KEY.",
                        id="td-fk-unsupported",
                        classes="modal-status error",
                    )
                else:
                    with Horizontal(classes="td-form-row"):
                        yield _DesignerSuggestInput(
                            modal=self,
                            field_kind="fk_col",
                            placeholder="column",
                            id="td-fk-col",
                            classes="td-compact-input td-w-fk",
                        )
                        yield _DesignerSuggestInput(
                            modal=self,
                            field_kind="fk_ref_table",
                            placeholder="ref_table",
                            id="td-fk-ref-table",
                            classes="td-compact-input td-w-fk",
                        )
                        yield _DesignerSuggestInput(
                            modal=self,
                            field_kind="fk_ref_col",
                            placeholder="ref_col",
                            id="td-fk-ref-col",
                            classes="td-compact-input td-w-fk",
                        )
                    with Horizontal(classes="td-form-row"):
                        yield Input(
                            placeholder="fk_name (opt)",
                            id="td-fk-name",
                            classes="td-compact-input td-w-fk",
                        )
                        yield Select[str](
                            _fk_action_options("On Delete (default)"),
                            value="",
                            allow_blank=False,
                            id="td-fk-on-delete",
                            classes="td-compact-select",
                        )
                        yield Select[str](
                            _fk_action_options("On Update (default)"),
                            value="",
                            allow_blank=False,
                            id="td-fk-on-update",
                            classes="td-compact-select",
                        )
                    with Horizontal(classes="td-action-row"):
                        yield Button("+ Add FK", id="btn-td-add-fk")
                        yield Button(
                            "Drop FK" if mode == "alter" else "Remove FK",
                            id="btn-td-del-fk",
                            classes="btn-danger",
                        )

        popup = OptionList(classes="sql-autocomplete td-type-autocomplete")
        popup.can_focus = False
        yield popup

        yield Label("SQL Preview", classes="modal-label")
        yield TextArea(
            "",
            language=detect_sql_language(),
            read_only=True,
            show_line_numbers=False,
            id="td-sql-preview",
        )
        yield Static("", id="td-status", classes="modal-status")

    def compose_buttons(self) -> ComposeResult:
        yield Button("Cancel", id="btn-td-cancel")
        if self._state.mode == "alter":
            yield Button("Reset", id="btn-td-reset")
        yield Button("Open in SQL Tab", id="btn-td-open-sql", disabled=True)
        yield Button(
            "Preview & Execute",
            id="btn-td-ok",
            classes="btn-primary",
            disabled=True,
        )

    def on_mount(self) -> None:
        cols_tbl = self.query_one("#td-cols-table", DataTable)
        cols_tbl.add_columns("St", "Column", "Type", "Null", "Default", "Flags")
        idx_tbl = self.query_one("#td-idx-table", DataTable)
        idx_tbl.add_columns("St", "Index", "Unique", "Columns")
        fk_tbl = self.query_one("#td-fk-table", DataTable)
        fk_tbl.add_columns("St", "Column", "References", "On Del", "On Upd", "Name")
        self._refresh_all()
        if self._state.mode == "create":
            self.query_one("#td-table-name", Input).focus()
        elif self._initial_tab == "indexes":
            self.query_one("#td-idx-name", Input).focus()
        elif self._initial_tab == "fks":
            fk_col = self.query("#td-fk-col")
            if fk_col:
                fk_col.first(Input).focus()
            else:
                self.query_one("#td-fk-table", DataTable).focus()
        else:
            self.query_one("#td-col-name", Input).focus()

    def _set_status(self, message: str, kind: str = "") -> None:
        self.set_status("#td-status", message, kind)

    def _current_table_name(self) -> str:
        if self._state.mode == "create":
            return self.query_one("#td-table-name", Input).value.strip()
        return self._state.table

    def _catalog_table_options(self) -> list[str]:
        options: list[str] = []
        seen: set[str] = set()
        self_schema = self._state.schema
        curr_table = self._current_table_name()

        def _add(label: str) -> None:
            low = label.lower()
            if label and low not in seen:
                seen.add(low)
                options.append(label)

        if self._catalog is not None:
            if self._catalog.schema_tables:
                # Same-schema tables appear unqualified first, then cross-schema tables.
                if self_schema in self._catalog.schema_tables:
                    for tname in sorted(self._catalog.schema_tables[self_schema]):
                        _add(tname)
                for sname in sorted(self._catalog.schema_tables):
                    if sname == self_schema:
                        continue
                    for tname in sorted(self._catalog.schema_tables[sname]):
                        label = tname if self._state.dialect == "sqlite" else f"{sname}.{tname}"
                        _add(label)
            else:
                for tname in sorted(self._catalog.tables):
                    _add(tname)

        if curr_table:
            _add(curr_table)
        return options

    def _catalog_ref_column_options(self, raw_ref_table: str) -> list[str]:
        ref = raw_ref_table.strip()
        if not ref:
            return []
        curr_table = self._current_table_name()
        ref_schema = self._state.schema
        ref_table = ref
        if self._state.dialect != "sqlite" and "." in ref:
            parts = ref.split(".", 1)
            if parts[0].strip() and parts[1].strip():
                ref_schema, ref_table = parts[0].strip(), parts[1].strip()

        cols: list[str] = []
        if (
            curr_table
            and ref_table.lower() == curr_table.lower()
            and ref_schema.lower() == self._state.schema.lower()
        ):
            cols = self._state.active_column_names_ordered()
        elif self._catalog is not None:
            if self._catalog.schema_tables:
                for sname, tbl_map in self._catalog.schema_tables.items():
                    if sname.lower() == ref_schema.lower():
                        for tname, tcols in tbl_map.items():
                            if tname.lower() == ref_table.lower():
                                cols = list(tcols)
                                break
                        if cols:
                            break
            if not cols:
                for tname, tcols in self._catalog.tables.items():
                    if tname.lower() == ref_table.lower():
                        cols = list(tcols)
                        break

        id_cols = [c for c in cols if c.lower() == "id"]
        other_cols = [c for c in cols if c.lower() != "id"]
        return id_cols + other_cols

    def suggest_active_for(self, inp: _DesignerSuggestInput) -> bool:
        return self._active_suggest_input is inp and self._type_popup.is_active()

    def type_preset_active(self) -> bool:
        return self._type_popup.is_active()

    def hide_suggest(self) -> None:
        self._active_suggest_input = None
        self._type_popup.hide()

    def hide_type_presets(self) -> None:
        self.hide_suggest()

    def move_suggest(self, delta: int) -> None:
        self._type_popup.move(delta)

    def move_type_preset(self, delta: int) -> None:
        self.move_suggest(delta)

    def trigger_suggest(self, inp: _DesignerSuggestInput, *, explicit: bool) -> None:
        self._active_suggest_input = inp
        kind = inp.field_kind
        if kind == "type":
            items = _match_type_presets(self._state.dialect, inp.value, explicit=explicit)
        elif kind == "idx_cols":
            _, _, token = _comma_token_bounds(inp.value, inp.cursor_position)
            all_parts = [p.strip().lower() for p in inp.value.split(",") if p.strip()]
            token_low = token.lower()
            used = {p for p in all_parts if p != token_low}
            available = [
                c for c in self._state.active_column_names_ordered() if c.lower() not in used
            ]
            items = _match_candidates(available, token, kind="column", explicit=explicit)
        elif kind == "fk_col":
            items = _match_candidates(
                self._state.active_column_names_ordered(),
                inp.value,
                kind="column",
                explicit=explicit,
            )
        elif kind == "fk_ref_table":
            items = _match_candidates(
                self._catalog_table_options(),
                inp.value,
                kind="table",
                explicit=explicit,
            )
        elif kind == "fk_ref_col":
            ref_tbl_inp = self.query("#td-fk-ref-table")
            raw_ref = ref_tbl_inp.first(Input).value if ref_tbl_inp else ""
            items = _match_candidates(
                self._catalog_ref_column_options(raw_ref),
                inp.value,
                kind="column",
                explicit=explicit,
            )
        else:
            items = []

        if not items:
            self.hide_suggest()
            return
        container = self.query_one(".modal-dialog", Vertical).content_region
        self._type_popup.show(
            0,
            items,
            container=container,
            anchor_x=inp.region.x,
            anchor_y=inp.region.y + inp.region.height,
            flip_above_y=inp.region.y,
        )

    def trigger_type_presets(self, *, explicit: bool) -> None:
        self.trigger_suggest(self.query_one("#td-col-type", _DesignerSuggestInput), explicit=explicit)

    def accept_suggest(self) -> None:
        inp = self._active_suggest_input
        if inp is None:
            self.hide_suggest()
            return

        def _apply(item: CompletionItem, _replace_start: int) -> None:
            if inp.replace_mode == "comma_list":
                start, end, _ = _comma_token_bounds(inp.value, inp.cursor_position)
                prefix = inp.value[:start]
                suffix = inp.value[end:]
                new_val = prefix + item.label + suffix
                inp.value = new_val
                inp.cursor_position = len(prefix) + len(item.label)
            else:
                inp.value = item.label
                inp.cursor_position = len(item.label)
            inp.focus()

        self._type_popup.take_selected(_apply)
        self._active_suggest_input = None

    def accept_type_preset(self) -> None:
        self.accept_suggest()

    def on_tabbed_content_tab_activated(self, event: TabbedContent.TabActivated) -> None:
        if event.tabbed_content.id == "td-tabs":
            self.hide_suggest()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_list.has_class("td-type-autocomplete"):
            self.accept_suggest()

    def _refresh_all(self) -> None:
        cols_tbl = self.query_one("#td-cols-table", DataTable)
        idx_tbl = self.query_one("#td-idx-table", DataTable)
        fk_tbl = self.query_one("#td-fk-table", DataTable)
        cols_tbl.clear(columns=False)
        idx_tbl.clear(columns=False)
        fk_tbl.clear(columns=False)
        self._col_row_meta = []
        self._idx_row_meta = []
        self._fk_row_meta = []

        if self._state.mode == "create":
            for i, col in enumerate(self._state.create_cols):
                cols_tbl.add_row(
                    Text("NEW"),
                    Text(col.name),
                    Text(col.data_type),
                    Text("YES" if col.nullable else "NO"),
                    Text(col.default),
                    Text(_format_col_flags(col)),
                )
                self._col_row_meta.append(("NEW", col.name, i, col))
            for i, ix in enumerate(self._state.create_idxs):
                idx_tbl.add_row(
                    Text("NEW"),
                    Text(ix.name),
                    Text("YES" if ix.unique else "NO"),
                    Text(", ".join(ix.columns)),
                )
                self._idx_row_meta.append(("NEW", ix.name, i))
            for i, fk in enumerate(self._state.create_fks):
                ref = f"{fk.ref_table}.{fk.ref_column}"
                if fk.ref_schema and fk.ref_schema != self._state.schema:
                    ref = f"{fk.ref_schema}.{ref}"
                fk_tbl.add_row(
                    Text("NEW"),
                    Text(fk.column),
                    Text(ref),
                    Text(fk.on_delete),
                    Text(fk.on_update),
                    Text(fk.name),
                )
                self._fk_row_meta.append(("NEW", fk.name, i))
        else:
            proj = self._state.project_alter()
            for st, cdef, oidx in proj.col_rows:
                cols_tbl.add_row(
                    Text(st),
                    Text(cdef.name),
                    Text(cdef.data_type),
                    Text("YES" if cdef.nullable else "NO"),
                    Text(cdef.default),
                    Text(_format_col_flags(cdef)),
                )
                self._col_row_meta.append((st, cdef.name, oidx, cdef))
            for st, idef, oidx in proj.idx_rows:
                idx_tbl.add_row(
                    Text(st),
                    Text(idef.name),
                    Text("YES" if idef.unique else "NO"),
                    Text(", ".join(idef.columns)),
                )
                self._idx_row_meta.append((st, idef.name, oidx))
            for st, fdef, oidx in proj.fk_rows:
                ref = f"{fdef.ref_table}.{fdef.ref_column}"
                if fdef.ref_schema and fdef.ref_schema != self._state.schema:
                    ref = f"{fdef.ref_schema}.{ref}"
                fk_tbl.add_row(
                    Text(st),
                    Text(fdef.column),
                    Text(ref),
                    Text(fdef.on_delete),
                    Text(fdef.on_update),
                    Text(fdef.name),
                )
                self._fk_row_meta.append((st, fdef.name, oidx))

        preview_box = self.query_one("#td-sql-preview", TextArea)
        ok_btn = self.query_one("#btn-td-ok", Button)
        open_sql_btn = self.query_one("#btn-td-open-sql", Button)
        table_name_input = (
            self.query_one("#td-table-name", Input).value if self._state.mode == "create" else ""
        )
        try:
            pending, text = self._state.build_result(table_name_input)
        except ValueError as exc:
            self._pending_result = None
            preview_box.load_text(f"-- Error: {exc}")
            ok_btn.disabled = True
            open_sql_btn.disabled = True
            return
        self._pending_result = pending
        preview_box.load_text(text)
        ok_btn.disabled = pending is None
        open_sql_btn.disabled = pending is None

    def _clear_col_form(self) -> None:
        with self.prevent(Checkbox.Changed):
            self.query_one("#td-col-name", Input).value = ""
            self.query_one("#td-col-type", Input).value = ""
            self.query_one("#td-col-default", Input).value = ""
            self.query_one("#td-col-nullable", Checkbox).value = True
            uq = self.query("#td-col-unique")
            if uq:
                uq.first(Checkbox).value = False
            if self._state.mode == "create":
                self.query_one("#td-col-pk", Checkbox).value = False
                self.query_one("#td-col-autoinc", Checkbox).value = False

    def _begin_edit_column(self, row_idx: int | None = None) -> None:
        if row_idx is None:
            row_idx = self.query_one("#td-cols-table", DataTable).cursor_row
        if row_idx is None or not (0 <= row_idx < len(self._col_row_meta)):
            self._set_status("Select a column row to edit.", "error")
            return
        status, name, op_idx, cdef = self._col_row_meta[row_idx]
        if self._state.mode == "alter":
            if status == "DROP":
                self._set_status(f"Cannot edit dropped column {name!r}.", "error")
                return
            if status == "ADD":
                if op_idx is None:
                    self._set_status("Selected column is no longer a pending ADD operation.", "error")
                    return
                if self._state._has_dependent_alter_ops(op_idx, name):
                    self._set_status(
                        f"Column {name!r} has later queued ops; use Reset to clear.",
                        "error",
                    )
                    return
            elif self._state.dialect == "sqlite":
                self._set_status(
                    "SQLite does not support ALTER COLUMN; use Rename Col for existing columns.",
                    "error",
                )
                return

        with self.prevent(Checkbox.Changed):
            self.query_one("#td-col-name", Input).value = cdef.name
            self.query_one("#td-col-type", Input).value = cdef.data_type
            self.query_one("#td-col-default", Input).value = cdef.default
            self.query_one("#td-col-nullable", Checkbox).value = cdef.nullable
            uq = self.query("#td-col-unique")
            if uq:
                uq_cb = uq.first(Checkbox)
                uq_cb.value = cdef.unique
                uq_cb.disabled = self._state.mode == "alter" and status != "ADD"
            if self._state.mode == "create":
                self.query_one("#td-col-pk", Checkbox).value = cdef.is_primary_key
                self.query_one("#td-col-autoinc", Checkbox).value = cdef.auto_increment

        self.hide_suggest()
        self._editing_col = (status, name, op_idx)
        self.query_one("#btn-td-add-col", Button).label = "Update Col"
        self.query_one("#btn-td-cancel-edit", Button).remove_class("hidden")
        self._set_status(f"Editing column {name}.")
        self.query_one("#td-col-name", Input).focus()

    def _cancel_edit_column(self) -> None:
        self._editing_col = None
        self._clear_col_form()
        uq = self.query("#td-col-unique")
        if uq:
            uq.first(Checkbox).disabled = False
        self.query_one("#btn-td-add-col", Button).label = "+ Add Col"
        self.query_one("#btn-td-cancel-edit", Button).add_class("hidden")

    def _save_or_add_column(self) -> None:
        name = self.query_one("#td-col-name", Input).value
        dtype = self.query_one("#td-col-type", Input).value
        default = self.query_one("#td-col-default", Input).value
        nullable = self.query_one("#td-col-nullable", Checkbox).value
        uq = self.query("#td-col-unique")
        unique = uq.first(Checkbox).value if uq else False
        is_pk = (
            self.query_one("#td-col-pk", Checkbox).value
            if self._state.mode == "create"
            else False
        )
        auto_inc = (
            self.query_one("#td-col-autoinc", Checkbox).value
            if self._state.mode == "create"
            else False
        )
        self.hide_suggest()
        try:
            if self._editing_col is not None:
                status, old_name, op_idx = self._editing_col
                if self._state.mode == "alter" and status != "ADD":
                    existing = next(
                        (
                            cdef
                            for st, nm, _, cdef in self._col_row_meta
                            if st == status and nm == old_name
                        ),
                        None,
                    )
                    if existing is not None:
                        is_pk = existing.is_primary_key
                        auto_inc = existing.auto_increment
                msg = self._state.update_column(
                    status,
                    old_name,
                    op_idx,
                    name=name,
                    dtype=dtype,
                    nullable=nullable,
                    default=default,
                    is_primary_key=is_pk,
                    auto_increment=auto_inc,
                    unique=unique,
                )
            else:
                msg = self._state.add_column(
                    name,
                    dtype,
                    nullable=nullable,
                    default=default,
                    is_primary_key=is_pk,
                    auto_increment=auto_inc,
                    unique=unique,
                )
        except ValueError as exc:
            self._set_status(str(exc), "error")
            return
        if self._editing_col is not None:
            self._cancel_edit_column()
        else:
            self._clear_col_form()
        self._set_status(msg, "ok")
        self._refresh_all()
        self.query_one("#td-col-name", Input).focus()

    def _move_column(self, delta: int) -> None:
        if self._state.mode != "create":
            return
        cols_tbl = self.query_one("#td-cols-table", DataTable)
        row_idx = cols_tbl.cursor_row
        if row_idx is None or not (0 <= row_idx < len(self._state.create_cols)):
            self._set_status("Select a column row to reorder.", "error")
            return
        if self._editing_col is not None:
            self._cancel_edit_column()
        new_idx = self._state.move_column(row_idx, delta)
        if new_idx == row_idx:
            return
        self._refresh_all()
        cols_tbl.move_cursor(row=new_idx, animate=False)
        self._set_status(f"Moved column to position {new_idx + 1}.", "ok")

    def _rename_column(self) -> None:
        row_idx = self.query_one("#td-cols-table", DataTable).cursor_row
        if row_idx is None or not (0 <= row_idx < len(self._col_row_meta)):
            self._set_status("Select a column row to rename.", "error")
            return
        status, old_name, _, _ = self._col_row_meta[row_idx]
        if status == "DROP":
            self._set_status(f"Cannot rename dropped column {old_name!r}.", "error")
            return

        def _on_renamed(new_name: str | None) -> None:
            if not new_name:
                return
            try:
                msg = self._state.rename_column(status, old_name, new_name)
            except ValueError as exc:
                self._set_status(str(exc), "error")
                return
            if self._editing_col is not None:
                self._cancel_edit_column()
            self._set_status(msg, "ok")
            self._refresh_all()

        self.app.push_screen(
            SqlNameModal(
                f"Rename Column: {old_name}",
                label="New column name",
                initial_value=old_name,
                placeholder="new_column_name",
                confirm_label="Rename",
                disallow_value=old_name,
                preview_builder=lambda n: build_rename_column_statement(
                    self._state.dialect, self._state.schema, self._state.table, old_name, n
                )[1],
            ),
            _on_renamed,
        )

    def _delete_column(self) -> None:
        row_idx = self.query_one("#td-cols-table", DataTable).cursor_row
        if row_idx is None or not (0 <= row_idx < len(self._col_row_meta)):
            self._set_status("Select a column row to remove/drop.", "error")
            return
        status, name, op_idx, _ = self._col_row_meta[row_idx]
        try:
            msg = self._state.delete_column(status, name, op_idx)
        except ValueError as exc:
            self._set_status(str(exc), "error")
            return
        if self._editing_col is not None:
            self._cancel_edit_column()
        self._set_status(msg, "ok")
        self._refresh_all()

    def _add_index(self) -> None:
        idx_name = self.query_one("#td-idx-name", Input).value
        raw_cols = self.query_one("#td-idx-cols", Input).value
        unique = self.query_one("#td-idx-unique", Checkbox).value
        try:
            msg = self._state.add_index(idx_name, raw_cols, unique=unique)
        except ValueError as exc:
            self._set_status(str(exc), "error")
            return
        self.query_one("#td-idx-name", Input).value = ""
        self.query_one("#td-idx-cols", Input).value = ""
        self.query_one("#td-idx-unique", Checkbox).value = False
        self._set_status(msg, "ok")
        self._refresh_all()
        self.query_one("#td-idx-name", Input).focus()

    def _delete_index(self) -> None:
        row_idx = self.query_one("#td-idx-table", DataTable).cursor_row
        if row_idx is None or not (0 <= row_idx < len(self._idx_row_meta)):
            self._set_status("Select an index row to remove/drop.", "error")
            return
        status, idx_name, op_idx = self._idx_row_meta[row_idx]
        try:
            msg = self._state.delete_index(status, idx_name, op_idx)
        except ValueError as exc:
            self._set_status(str(exc), "error")
            return
        if self._editing_col is not None and status == "ADD":
            self._cancel_edit_column()
        self._set_status(msg, "ok")
        self._refresh_all()

    def _add_fk(self) -> None:
        col = self.query_one("#td-fk-col", Input).value
        ref_table = self.query_one("#td-fk-ref-table", Input).value
        ref_col = self.query_one("#td-fk-ref-col", Input).value
        fk_name = self.query_one("#td-fk-name", Input).value
        on_delete = str(self.query_one("#td-fk-on-delete", Select).value)
        on_update = str(self.query_one("#td-fk-on-update", Select).value)
        try:
            msg = self._state.add_fk(
                col,
                ref_table,
                ref_col,
                name=fk_name,
                on_delete=on_delete,
                on_update=on_update,
            )
        except ValueError as exc:
            self._set_status(str(exc), "error")
            return
        self.query_one("#td-fk-col", Input).value = ""
        self.query_one("#td-fk-ref-table", Input).value = ""
        self.query_one("#td-fk-ref-col", Input).value = ""
        self.query_one("#td-fk-name", Input).value = ""
        self.query_one("#td-fk-on-delete", Select).value = ""
        self.query_one("#td-fk-on-update", Select).value = ""
        self._set_status(msg, "ok")
        self._refresh_all()
        self.query_one("#td-fk-col", Input).focus()

    def _delete_fk(self) -> None:
        row_idx = self.query_one("#td-fk-table", DataTable).cursor_row
        if row_idx is None or not (0 <= row_idx < len(self._fk_row_meta)):
            self._set_status("Select a foreign key row to remove/drop.", "error")
            return
        status, cname, op_idx = self._fk_row_meta[row_idx]
        try:
            msg = self._state.delete_fk(status, cname, op_idx)
        except ValueError as exc:
            self._set_status(str(exc), "error")
            return
        if self._editing_col is not None and status == "ADD":
            self._cancel_edit_column()
        self._set_status(msg, "ok")
        self._refresh_all()

    def action_cancel(self) -> None:
        if self.type_preset_active():
            self.hide_type_presets()
            return
        if self._editing_col is not None:
            self._cancel_edit_column()
            self._set_status("Cancelled column edit.")
            return
        self.dismiss(None)

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        if self._state.mode != "create":
            return
        if event.checkbox.id == "td-col-pk" and event.value:
            self.query_one("#td-col-nullable", Checkbox).value = False
        elif event.checkbox.id == "td-col-autoinc" and event.value:
            self.query_one("#td-col-nullable", Checkbox).value = False
            self.query_one("#td-col-pk", Checkbox).value = True
            type_inp = self.query_one("#td-col-type", Input)
            if not type_inp.value.strip():
                type_inp.value = "INTEGER" if self._state.dialect == "sqlite" else "BIGINT"

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if event.data_table.id == "td-cols-table":
            self._begin_edit_column(event.cursor_row)

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "td-table-name":
            self._refresh_all()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        inp_id = event.input.id
        if inp_id == "td-table-name":
            self.query_one("#td-col-name", Input).focus()
        elif inp_id in ("td-col-name", "td-col-type", "td-col-default"):
            self._save_or_add_column()
        elif inp_id in ("td-idx-name", "td-idx-cols"):
            self._add_index()
        elif inp_id in ("td-fk-col", "td-fk-ref-table", "td-fk-ref-col", "td-fk-name"):
            self._add_fk()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id
        if btn_id == "btn-td-cancel":
            self.dismiss(None)
        elif btn_id == "btn-td-reset":
            self._state.alter_ops.clear()
            if self._editing_col is not None:
                self._cancel_edit_column()
            self._set_status("Cleared pending changes.")
            self._refresh_all()
        elif btn_id == "btn-td-add-col":
            self._save_or_add_column()
        elif btn_id == "btn-td-edit-col":
            self._begin_edit_column()
        elif btn_id == "btn-td-cancel-edit":
            self._cancel_edit_column()
            self._set_status("Cancelled column edit.")
        elif btn_id == "btn-td-col-up":
            self._move_column(-1)
        elif btn_id == "btn-td-col-down":
            self._move_column(1)
        elif btn_id == "btn-td-rename-col":
            self._rename_column()
        elif btn_id == "btn-td-del-col":
            self._delete_column()
        elif btn_id == "btn-td-add-idx":
            self._add_index()
        elif btn_id == "btn-td-del-idx":
            self._delete_index()
        elif btn_id == "btn-td-add-fk":
            self._add_fk()
        elif btn_id == "btn-td-del-fk":
            self._delete_fk()
        elif btn_id == "btn-td-open-sql":
            if self._pending_result is None:
                self._set_status("No valid DDL changes to open.", "error")
                return
            self.dismiss(
                TableDesignResult(
                    table_name=self._pending_result.table_name,
                    statements=self._pending_result.statements,
                    preview_sql=self._pending_result.preview_sql,
                    dropped_columns=self._pending_result.dropped_columns,
                    renamed_columns=self._pending_result.renamed_columns,
                    open_in_sql=True,
                )
            )
        elif btn_id == "btn-td-ok":
            if self._pending_result is None:
                self._set_status("No valid DDL changes to execute.", "error")
                return
            self.dismiss(self._pending_result)
