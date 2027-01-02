# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""Cell inspection, DDL viewer, inline cell editor, FK lookup, and row insertion dialogs."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Literal

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, Checkbox, Input, Label, Static, TextArea

from carinasql.db import ColumnInfo, DatabaseDriver, DatabaseError, ForeignKeyInfo
from carinasql.sql_utils import build_insert_statement, build_row_update_statement
from carinasql.ui.helpers import (
    RowCopyFormat,
    detect_sql_language,
    detect_textarea_language,
    format_cell,
    format_full_cell,
    raw_cell_text,
)
from carinasql.ui.modals.base import BaseModal, _FilterListModal

_AUTO_MULTILINE_TYPES = ("json", "clob", "longtext", "mediumtext")
_MULTILINE_TOGGLE_TYPES = ("text", "char", "clob", "json", "xml", "str", "any")
_FK_LOOKUP_LIMIT = 200


def _try_parse_json(text: str) -> tuple[bool, Any, str]:
    try:
        return True, json.loads(text), ""
    except json.JSONDecodeError as exc:
        return False, None, f"Invalid JSON (line {exc.lineno}, col {exc.colno}): {exc.msg}"


def _is_json_cell(data_type: str, value: Any) -> bool:
    if "json" in data_type.lower():
        return True
    if isinstance(value, (dict, list)):
        return True
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith(("{", "[")):
            ok, parsed, _ = _try_parse_json(stripped)
            if ok and isinstance(parsed, (dict, list)):
                return True
    return False


def _should_use_multiline(data_type: str, value: Any) -> tuple[bool, bool]:
    is_json = _is_json_cell(data_type, value)
    if is_json:
        return True, True
    if isinstance(value, str) and ("\n" in value or "\r" in value or len(value) > 80):
        return True, False
    return False, False


def _is_auto_multiline_col(col: ColumnInfo, raw: Any) -> bool:
    dtype_low = col.data_type.lower()
    if any(token in dtype_low for token in _AUTO_MULTILINE_TYPES):
        return True
    if raw is not None:
        text = str(raw)
        if "\n" in text or "\r" in text or len(text) > 80:
            return True
    return False


def _supports_multiline_toggle(col: ColumnInfo) -> bool:
    dtype_low = col.data_type.lower().strip()
    if not dtype_low:
        return True
    return any(token in dtype_low for token in _MULTILINE_TOGGLE_TYPES)


class CopyRowModal(_FilterListModal[RowCopyFormat]):
    """Dialog choosing a clipboard serialization format for the selected row."""

    filter_id = "copy-row-filter"
    filter_placeholder = "Filter formats..."
    list_id = "copy-row-list"
    cancel_id = "btn-copy-row-cancel"
    ok_id = "btn-copy-row-ok"
    ok_label = "Copy"

    def __init__(self) -> None:
        choices: list[tuple[RowCopyFormat, str]] = [
            ("tsv", "TSV (tab-separated values)"),
            ("csv", "CSV (comma-separated values)"),
            ("json", "JSON (object)"),
            ("sql", "SQL INSERT statement"),
        ]
        super().__init__("Copy Row", choices)

    def _matches(self, item: Any, needle: str) -> bool:
        return needle in item[0].lower() or needle in item[1].lower()

    def _format_option(self, item: Any) -> str:
        return item[1]

    def _result_value(self, item: Any) -> RowCopyFormat:
        return item[0]


class CellDetailModal(BaseModal[Literal["edit"] | None]):
    """Read-only modal displaying the full value of a cell with copy and optional edit."""

    dialog_classes = "modal-dialog modal-wide"
    BINDINGS = [("e", "edit_cell", "Edit")]

    def __init__(self, column: str, value: Any, *, editable: bool = False) -> None:
        super().__init__(f"Cell: {column}")
        self._column = column
        self._editable = editable
        self._raw_text = raw_cell_text(value)
        self._display_text, self._language = format_full_cell(value)

    def compose_body(self) -> ComposeResult:
        meta = f"Column: {self._column} | Length: {len(self._raw_text)}"
        if self._language:
            meta += f" | Format: {self._language.upper()}"
        yield Static(Text(meta), classes="modal-meta")
        yield TextArea(
            self._display_text,
            language=detect_textarea_language(self._language),
            read_only=True,
            show_line_numbers=False,
            id="cell-detail-text",
        )

    def compose_buttons(self) -> ComposeResult:
        yield Button("Copy", id="btn-cell-copy")
        if self._editable:
            yield Button("Edit", id="btn-cell-edit")
        yield Button("Close", id="btn-cell-close", classes="btn-primary")

    def on_mount(self) -> None:
        self.query_one("#cell-detail-text", TextArea).focus()

    def action_edit_cell(self) -> None:
        if self._editable:
            self.dismiss("edit")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-cell-copy":
            self.app.copy_to_clipboard(self._raw_text)
            self.notify("Copied cell to clipboard.")
        elif event.button.id == "btn-cell-edit":
            self.dismiss("edit")
        elif event.button.id == "btn-cell-close":
            self.dismiss(None)


class ObjectDdlModal(BaseModal[Literal["query"] | None]):
    """Read-only dialog displaying DDL/definition text for an extended schema object."""

    dialog_classes = "modal-dialog modal-xl"

    def __init__(self, title: str, ddl: str, *, subtitle: str = "") -> None:
        super().__init__(title)
        self._ddl = ddl
        self._subtitle = subtitle

    def compose_body(self) -> ComposeResult:
        if self._subtitle:
            yield Static(Text(self._subtitle), classes="modal-meta")
        yield TextArea(
            self._ddl,
            language=detect_sql_language(),
            read_only=True,
            show_line_numbers=True,
            id="object-ddl-text",
        )

    def compose_buttons(self) -> ComposeResult:
        yield Button("Copy", id="btn-ddl-copy")
        yield Button("Open in SQL", id="btn-ddl-query")
        yield Button("Close", id="btn-ddl-close", classes="btn-primary")

    def on_mount(self) -> None:
        self.query_one("#object-ddl-text", TextArea).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-ddl-copy":
            self.app.copy_to_clipboard(self._ddl)
            self.notify("Copied DDL to clipboard.")
        elif event.button.id == "btn-ddl-query":
            self.dismiss("query")
        elif event.button.id == "btn-ddl-close":
            self.dismiss(None)


class EditCellModal(BaseModal[tuple[bool, Any] | None]):
    """Dialog to edit a single cell value with multiline/JSON support and live UPDATE preview."""

    BINDINGS = [("ctrl+s", "stage_value", "Stage")]

    def __init__(
        self,
        *,
        dialect: str,
        schema: str,
        table: str,
        column: str,
        data_type: str,
        nullable: bool,
        current_value: Any,
        pk_values: dict[str, Any],
    ) -> None:
        super().__init__(f"Edit Cell: {table}.{column}")
        self._dialect = dialect
        self._schema = schema
        self._table = table
        self._column = column
        self._data_type = data_type
        self._nullable = nullable
        self._current_value = current_value
        self._pk_values = pk_values
        self._multiline, self._is_json = _should_use_multiline(data_type, current_value)
        self._require_valid_json = "json" in data_type.lower()
        if self._multiline:
            self.dialog_classes = "modal-dialog modal-wide"

    def _initial_text(self) -> str:
        if self._current_value is None:
            return ""
        if self._is_json:
            return format_full_cell(self._current_value)[0]
        return str(self._current_value)

    def compose_body(self) -> ComposeResult:
        is_null = self._current_value is None
        initial_text = self._initial_text()
        disabled = is_null and self._nullable
        meta = f"Type: {self._data_type} | Nullable: {'YES' if self._nullable else 'NO'}"
        if self._is_json:
            meta += " | Format: JSON"
        yield Static(Text(meta), id="edit-cell-meta", classes="modal-meta")
        yield Input(
            value=initial_text,
            id="edit-cell-input",
            classes="hidden" if self._multiline else "",
            disabled=disabled,
        )
        yield TextArea(
            initial_text,
            language=detect_textarea_language("json") if self._is_json else None,
            show_line_numbers=False,
            id="edit-cell-textarea",
            classes="" if self._multiline else "hidden",
            disabled=disabled,
        )
        with Horizontal(classes="edit-cell-tools"):
            if self._nullable:
                yield Checkbox("Set NULL", value=is_null, id="edit-cell-null")
            yield Button(
                "Single-line" if self._multiline else "Multiline",
                id="btn-edit-toggle-mode",
            )
            yield Button(
                "Format JSON",
                id="btn-edit-format-json",
                classes="" if (self._multiline or self._is_json) else "hidden",
            )
        yield Static("", id="edit-cell-status", classes="modal-status")
        yield Label("SQL Preview", classes="modal-label")
        yield Static("", id="edit-cell-preview", classes="modal-preview")

    def compose_buttons(self) -> ComposeResult:
        yield Button("Cancel", id="btn-edit-cancel")
        yield Button("Stage", id="btn-edit-apply", classes="btn-primary")

    def on_mount(self) -> None:
        self._refresh_preview()
        if self._current_value is None and self._nullable:
            self.query_one("#edit-cell-null", Checkbox).focus()
        elif self._multiline:
            self.query_one("#edit-cell-textarea", TextArea).focus()
        else:
            self.query_one("#edit-cell-input", Input).focus()

    def _is_null_checked(self) -> bool:
        return self._nullable and self.query_one("#edit-cell-null", Checkbox).value

    def _active_text(self) -> str:
        if self._multiline:
            return self.query_one("#edit-cell-textarea", TextArea).text
        return self.query_one("#edit-cell-input", Input).value

    def _set_active_text(self, value: str) -> None:
        with self.prevent(Input.Changed, TextArea.Changed):
            self.query_one("#edit-cell-input", Input).value = value
            self.query_one("#edit-cell-textarea", TextArea).load_text(value)

    def _current_new_value(self) -> Any:
        if self._is_null_checked():
            return None
        return self._active_text()

    def _refresh_json_status(self) -> None:
        if not (self._is_json or self._require_valid_json):
            return
        if self._is_null_checked():
            self.set_status("#edit-cell-status", "")
            return
        text = self._active_text()
        if not text.strip():
            self.set_status("#edit-cell-status", "")
            return
        ok, _, err = _try_parse_json(text)
        if ok:
            self.set_status("#edit-cell-status", "Valid JSON", "ok")
        elif self._require_valid_json:
            self.set_status("#edit-cell-status", err, "error")
        else:
            self.set_status("#edit-cell-status", "")

    def _refresh_preview(self, *, update_status: bool = True) -> None:
        val = self._current_new_value()
        _, _, preview = build_row_update_statement(
            self._dialect,
            self._schema,
            self._table,
            {self._column: val},
            self._pk_values,
        )
        self.query_one("#edit-cell-preview", Static).update(Text(preview))
        if update_status:
            self._refresh_json_status()

    def _toggle_mode(self) -> None:
        current = self._active_text()
        self._multiline = not self._multiline
        inp = self.query_one("#edit-cell-input", Input)
        ta = self.query_one("#edit-cell-textarea", TextArea)
        toggle_btn = self.query_one("#btn-edit-toggle-mode", Button)
        fmt_btn = self.query_one("#btn-edit-format-json", Button)
        dialog = self.query_one(".modal-dialog", Vertical)
        self._set_active_text(current)
        if self._multiline:
            inp.add_class("hidden")
            ta.remove_class("hidden")
            fmt_btn.remove_class("hidden")
            dialog.add_class("modal-wide")
            toggle_btn.label = "Single-line"
            if not ta.disabled:
                ta.focus()
        else:
            ta.add_class("hidden")
            inp.remove_class("hidden")
            if not self._is_json:
                fmt_btn.add_class("hidden")
            dialog.remove_class("modal-wide")
            toggle_btn.label = "Multiline"
            if not inp.disabled:
                inp.focus()
        self._refresh_preview()

    def _format_json(self) -> None:
        if self._is_null_checked():
            return
        ok, parsed, err = _try_parse_json(self._active_text())
        if not ok:
            self.set_status("#edit-cell-status", err, "error")
            return
        formatted = json.dumps(parsed, indent=2, ensure_ascii=False)
        self._set_active_text(formatted)
        self._refresh_preview(update_status=False)
        self.set_status("#edit-cell-status", "Formatted JSON", "ok")

    def _validate_and_stage(self) -> None:
        val = self._current_new_value()
        if val is not None and self._require_valid_json:
            ok, _, err = _try_parse_json(str(val))
            if not ok:
                self.set_status("#edit-cell-status", err, "error")
                return
        self.dismiss((True, val))

    def action_stage_value(self) -> None:
        self._validate_and_stage()

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "edit-cell-input" and not self._multiline:
            self._refresh_preview()

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        if event.text_area.id == "edit-cell-textarea" and self._multiline:
            self._refresh_preview()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "edit-cell-input":
            self._validate_and_stage()

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        if event.checkbox.id == "edit-cell-null":
            self.query_one("#edit-cell-input", Input).disabled = event.value
            self.query_one("#edit-cell-textarea", TextArea).disabled = event.value
            self._refresh_preview()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-edit-cancel":
            self.dismiss(None)
        elif event.button.id == "btn-edit-toggle-mode":
            self._toggle_mode()
        elif event.button.id == "btn-edit-format-json":
            self._format_json()
        elif event.button.id == "btn-edit-apply":
            self._validate_and_stage()


class FkLookupModal(_FilterListModal[Any]):
    """Filterable foreign-key row picker loading referenced table values."""

    filter_id = "fk-lookup-filter"
    filter_placeholder = "Filter referenced rows..."
    list_id = "fk-lookup-list"
    cancel_id = "btn-fk-lookup-cancel"
    ok_id = "btn-fk-lookup-ok"
    ok_label = "Select"

    def __init__(
        self,
        *,
        driver: DatabaseDriver,
        schema: str,
        fk: ForeignKeyInfo,
    ) -> None:
        self._driver = driver
        self._schema = schema
        self._fk = fk
        target_col = fk.ref_column or "PK"
        super().__init__(
            f"Lookup FK: {fk.ref_table}.{target_col}",
            [],
            subtitle="Loading referenced rows...",
        )

    def on_mount(self) -> None:
        super().on_mount()
        self.run_worker(self._load_rows(), exclusive=True)

    async def _load_rows(self) -> None:
        ref_schema = self._fk.ref_schema or self._schema
        ref_table = self._fk.ref_table
        ref_col = self._fk.ref_column
        try:
            if not ref_col:
                cols = await asyncio.to_thread(self._driver.get_columns, ref_schema, ref_table)
                ref_col = next((c.name for c in cols if c.is_primary_key), "")
                if not ref_col:
                    if self.is_mounted:
                        self.query_one(".modal-meta", Static).update(
                            Text(f"Could not determine referenced column on {ref_table}.")
                        )
                    return
            page = await asyncio.to_thread(
                self._driver.fetch_page,
                ref_schema,
                ref_table,
                1,
                _FK_LOOKUP_LIMIT + 1,
                "",
                None,
                "ASC",
                0,
            )
        except DatabaseError as exc:
            if self.is_mounted:
                self.query_one(".modal-meta", Static).update(Text(f"Error: {exc}"))
            return
        if not self.is_mounted:
            return
        if ref_col not in page.columns:
            self.query_one(".modal-meta", Static).update(
                Text(f"Referenced column '{ref_col}' not found on {ref_table}.")
            )
            return

        has_more = len(page.rows) > _FK_LOOKUP_LIMIT
        rows = page.rows[:_FK_LOOKUP_LIMIT]
        ref_idx = page.columns.index(ref_col)
        other_indices = [i for i in range(len(page.columns)) if i != ref_idx][:3]
        items: list[tuple[Any, str]] = []
        for row in rows:
            raw_val = row[ref_idx]
            if raw_val is None:
                continue
            label = format_cell(raw_val, max_len=30)
            if other_indices:
                extras = " | ".join(
                    f"{page.columns[i]}={format_cell(row[i], max_len=24)}"
                    for i in other_indices
                )
                label = f"{label}  |  {extras}"
            items.append((raw_val, label))

        self._all_items = items
        meta = (
            f"{ref_table}.{ref_col}: first {len(items)}+ row(s)"
            if has_more
            else f"{ref_table}.{ref_col}: {len(items)} row(s)"
        )
        self.query_one(".modal-meta", Static).update(Text(meta))
        self._render_options(self.query_one(f"#{self.filter_id}", Input).value)

    def _matches(self, item: Any, needle: str) -> bool:
        return needle in item[1].lower()

    def _format_option(self, item: Any) -> str:
        return item[1]

    def _result_value(self, item: Any) -> Any:
        return item[0]


class InsertRowModal(BaseModal[dict[str, Any] | None]):
    """Dialog to insert a new row with NULL toggles, multiline fields, and FK lookup."""

    dialog_classes = "modal-dialog modal-wide"

    def __init__(
        self,
        *,
        dialect: str,
        schema: str,
        table: str,
        columns: list[ColumnInfo],
        initial_values: dict[str, Any] | None = None,
        title: str | None = None,
        foreign_keys: list[ForeignKeyInfo] | None = None,
        driver: DatabaseDriver | None = None,
    ) -> None:
        super().__init__(title or f"Insert Row: {table}")
        self._dialect = dialect
        self._schema = schema
        self._table = table
        self._columns = columns
        self._initial_values = dict(initial_values) if initial_values else {}
        self._fk_by_col: dict[str, ForeignKeyInfo] = {
            fk.column: fk for fk in (foreign_keys or [])
        }
        self._driver = driver
        self._multiline_fields: set[int] = set()
        self._toggling_fields: set[int] = set()

    @staticmethod
    def _col_allows_null_toggle(col: ColumnInfo) -> bool:
        return col.nullable and not col.is_primary_key

    @staticmethod
    def _field_placeholder(col: ColumnInfo) -> str:
        if col.is_primary_key or col.default is not None:
            return "auto / default"
        return "empty string if unchecked" if col.nullable else "required"

    def _initial_is_null(self, col: ColumnInfo) -> bool:
        if not self._col_allows_null_toggle(col):
            return False
        if col.name in self._initial_values:
            return self._initial_values[col.name] is None
        if col.default is not None:
            return False
        return True

    def compose_body(self) -> ComposeResult:
        with Vertical(id="insert-fields"):
            for idx, col in enumerate(self._columns):
                hint_parts = [col.data_type]
                if col.is_primary_key:
                    hint_parts.append("PK")
                if not col.nullable:
                    hint_parts.append("NOT NULL")
                if col.default is not None:
                    hint_parts.append(f"default={col.default}")
                raw = self._initial_values.get(col.name)
                initial_null = self._initial_is_null(col)
                auto_ml = _is_auto_multiline_col(col, raw)
                if auto_ml:
                    self._multiline_fields.add(idx)
                placeholder = self._field_placeholder(col)
                if raw is None:
                    init_str = ""
                elif isinstance(raw, (dict, list)):
                    init_str = format_full_cell(raw)[0]
                else:
                    init_str = str(raw)
                with Horizontal(classes="ins-field-header"):
                    yield Label(
                        Text(f"{col.name} ({', '.join(hint_parts)})"),
                        classes="modal-label ins-field-label",
                    )
                    if self._col_allows_null_toggle(col):
                        yield Checkbox(
                            "NULL",
                            value=initial_null,
                            id=f"ins-null-{idx}",
                            classes="ins-null-cb",
                        )
                    if col.name in self._fk_by_col and self._driver is not None:
                        yield Button("FK...", id=f"ins-fk-{idx}", classes="ins-inline-btn")
                    if _supports_multiline_toggle(col):
                        yield Button(
                            "1L" if auto_ml else "ML",
                            id=f"ins-ml-{idx}",
                            classes="ins-inline-btn",
                        )
                with Vertical(id=f"ins-wrap-{idx}", classes="ins-field-wrap"):
                    if auto_ml:
                        lang = (
                            detect_textarea_language("json")
                            if "json" in col.data_type.lower()
                            else None
                        )
                        yield TextArea(
                            init_str,
                            language=lang,
                            show_line_numbers=False,
                            id=f"ins-col-{idx}",
                            classes="ins-multiline-input",
                            disabled=initial_null,
                        )
                    else:
                        yield Input(
                            value=init_str,
                            placeholder=placeholder,
                            id=f"ins-col-{idx}",
                            disabled=initial_null,
                        )
        yield Label("SQL Preview", classes="modal-label")
        yield Static("", id="insert-preview", classes="modal-preview")
        yield Static("", id="insert-status", classes="modal-status")

    def compose_buttons(self) -> ComposeResult:
        yield Button("Cancel", id="btn-ins-cancel")
        yield Button("Insert", id="btn-ins-ok", classes="btn-primary")

    def on_mount(self) -> None:
        self._refresh_preview()
        if self._columns:
            preferred = [
                i
                for i, col in enumerate(self._columns)
                if not self._initial_values or not col.is_primary_key
            ]
            focus_idx = next(
                (i for i in preferred if not self.query_one(f"#ins-col-{i}").disabled),
                preferred[0] if preferred else 0,
            )
            focus_widget = self.query_one(f"#ins-col-{focus_idx}")
            if focus_widget.disabled and self._col_allows_null_toggle(self._columns[focus_idx]):
                focus_widget = self.query_one(f"#ins-null-{focus_idx}")
            focus_widget.focus()
            self.call_after_refresh(
                lambda: (
                    self.query_one("#insert-fields", Vertical).scroll_home(animate=False)
                    if self.is_mounted
                    else None
                )
            )

    def _field_text(self, idx: int) -> str:
        widget = self.query_one(f"#ins-col-{idx}")
        if isinstance(widget, TextArea):
            return widget.text
        return widget.value  # type: ignore[attr-defined]

    def _is_field_null(self, idx: int, col: ColumnInfo) -> bool:
        if not self._col_allows_null_toggle(col):
            return False
        return self.query_one(f"#ins-null-{idx}", Checkbox).value

    def _collect_values(self) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for idx, col in enumerate(self._columns):
            if self._is_field_null(idx, col):
                values[col.name] = None
                continue
            raw = self._field_text(idx)
            if raw == "" and (col.is_primary_key or col.default is not None):
                continue
            values[col.name] = raw
        return values

    def _missing_required(self) -> list[str]:
        missing: list[str] = []
        for idx, col in enumerate(self._columns):
            if col.is_primary_key or col.nullable or col.default is not None:
                continue
            if self._field_text(idx) == "":
                missing.append(col.name)
        return missing

    def _refresh_preview(self) -> None:
        _, _, preview = build_insert_statement(
            self._dialect, self._schema, self._table, self._collect_values()
        )
        self.query_one("#insert-preview", Static).update(Text(preview))

    async def _toggle_field_multiline(self, idx: int) -> None:
        if idx in self._toggling_fields:
            return
        self._toggling_fields.add(idx)
        col = self._columns[idx]
        wrap = self.query_one(f"#ins-wrap-{idx}", Vertical)
        btn = self.query_one(f"#ins-ml-{idx}", Button)
        null_cbs = self.query(f"#ins-null-{idx}")
        null_cb = null_cbs.first(Checkbox) if null_cbs else None
        btn.disabled = True
        if null_cb is not None:
            null_cb.disabled = True
        try:
            old_widget = self.query_one(f"#ins-col-{idx}")
            current = self._field_text(idx)
            disabled = old_widget.disabled
            await old_widget.remove()
            if not self.is_mounted:
                return
            if idx in self._multiline_fields:
                self._multiline_fields.discard(idx)
                new_widget: Input | TextArea = Input(
                    value=current,
                    placeholder=self._field_placeholder(col),
                    id=f"ins-col-{idx}",
                    disabled=disabled,
                )
                btn.label = "ML"
            else:
                self._multiline_fields.add(idx)
                lang = (
                    detect_textarea_language("json") if "json" in col.data_type.lower() else None
                )
                new_widget = TextArea(
                    current,
                    language=lang,
                    show_line_numbers=False,
                    id=f"ins-col-{idx}",
                    classes="ins-multiline-input",
                    disabled=disabled,
                )
                btn.label = "1L"
            await wrap.mount(new_widget)
            if not self.is_mounted:
                return
            if not disabled:
                new_widget.focus()
            self._refresh_preview()
        finally:
            self._toggling_fields.discard(idx)
            if self.is_mounted:
                btn.disabled = False
                if null_cb is not None:
                    null_cb.disabled = False

    def _open_fk_lookup(self, idx: int) -> None:
        if self._driver is None:
            return
        col = self._columns[idx]
        fk = self._fk_by_col.get(col.name)
        if fk is None:
            return

        def _on_picked(val: Any) -> None:
            if val is None or not self.is_mounted:
                return
            if self._col_allows_null_toggle(col):
                self.query_one(f"#ins-null-{idx}", Checkbox).value = False
            widget = self.query_one(f"#ins-col-{idx}")
            widget.disabled = False
            if isinstance(widget, TextArea):
                widget.load_text(str(val))
            else:
                widget.value = str(val)  # type: ignore[attr-defined]
            self.set_status("#insert-status", "")
            self._refresh_preview()
            widget.focus()

        self.app.push_screen(
            FkLookupModal(driver=self._driver, schema=self._schema, fk=fk),
            _on_picked,
        )

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id and event.input.id.startswith("ins-col-"):
            self.set_status("#insert-status", "")
            self._refresh_preview()

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        if event.text_area.id and event.text_area.id.startswith("ins-col-"):
            self.set_status("#insert-status", "")
            self._refresh_preview()

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        cb_id = event.checkbox.id or ""
        if cb_id.startswith("ins-null-"):
            idx = int(cb_id.removeprefix("ins-null-"))
            self.query_one(f"#ins-col-{idx}").disabled = event.value
            self.set_status("#insert-status", "")
            self._refresh_preview()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id or ""
        if btn_id == "btn-ins-cancel":
            self.dismiss(None)
        elif btn_id.startswith("ins-ml-"):
            idx = int(btn_id.removeprefix("ins-ml-"))
            if idx not in self._toggling_fields:
                self.run_worker(
                    self._toggle_field_multiline(idx),
                    group=f"ins-ml-{idx}",
                    exclusive=True,
                )
        elif btn_id.startswith("ins-fk-"):
            idx = int(btn_id.removeprefix("ins-fk-"))
            self._open_fk_lookup(idx)
        elif btn_id == "btn-ins-ok":
            if self._toggling_fields:
                return
            missing = self._missing_required()
            if missing:
                self.set_status(
                    "#insert-status",
                    f"Required field(s) cannot be empty: {', '.join(missing)}",
                    "error",
                )
                return
            self.dismiss(self._collect_values())
