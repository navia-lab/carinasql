# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""Named SQL parameter prompt and saved query/snippet management dialogs."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.events import Key
from textual.widgets import Button, Checkbox, Input, Label, OptionList, Select, Static, TextArea
from textual.widgets.option_list import Option

from carinasql.sql_params import (
    PARAM_KINDS,
    ParamInputState,
    ParamKind,
    coerce_param_value,
    extract_sql_parameters,
    render_sql_parameter_preview,
)
from carinasql.state import SavedQuery, SavedQueryStore
from carinasql.ui.helpers import detect_sql_language
from carinasql.ui.modals.base import BaseModal
from carinasql.ui.modals.common import ConfirmSqlModal

_KIND_LABELS: dict[ParamKind, str] = {
    "auto": "Auto",
    "text": "Text",
    "int": "Int",
    "float": "Float",
    "bool": "Bool",
}

_DIALECT_OPTIONS: list[tuple[str, str]] = [
    ("Any dialect", ""),
    ("SQLite", "sqlite"),
    ("PostgreSQL", "postgresql"),
    ("MySQL", "mysql"),
]


def _query_preview(sql: str, max_len: int = 72) -> str:
    collapsed = " ".join(sql.split())
    if len(collapsed) <= max_len:
        return collapsed
    return collapsed[: max_len - 3] + "..."


def _format_saved_query_option(query: SavedQuery) -> str:
    tags: list[str] = []
    if query.dialect:
        tags.append(query.dialect)
    if query.tags:
        tags.append(",".join(query.tags[:3]))
    prefix = f"[{' · '.join(tags)}] " if tags else ""
    header = f"{prefix}{query.name}"
    budget = max(24, 100 - len(header) - 3)
    return f"{header} — {_query_preview(query.sql, max_len=budget)}"


class QueryParamsModal(BaseModal[tuple[dict[str, Any], dict[str, ParamInputState]] | None]):
    """Prompt for named SQL parameter (:param) values with type coercion and preview."""

    dialog_classes = "modal-dialog modal-wide modal-params"

    def __init__(
        self,
        param_names: Sequence[str],
        *,
        sql: str,
        dialect: str = "sqlite",
        initial_states: Mapping[str, ParamInputState] | None = None,
    ) -> None:
        super().__init__("Query Parameters")
        self._param_names = list(param_names)
        self._sql = sql
        self._dialect = dialect
        self._states: list[ParamInputState] = []
        for name in self._param_names:
            prev = initial_states.get(name) if initial_states is not None else None
            if prev is not None:
                self._states.append(
                    ParamInputState(raw=prev.raw, is_null=prev.is_null, kind=prev.kind)
                )
            else:
                self._states.append(ParamInputState())

    def compose_body(self) -> ComposeResult:
        with Vertical(id="param-fields"):
            for idx, name in enumerate(self._param_names):
                state = self._states[idx]
                with Horizontal(classes="param-field-header"):
                    yield Label(Text(f":{name}"), classes="modal-label param-field-label")
                    yield Checkbox(
                        "NULL",
                        value=state.is_null,
                        id=f"param-null-{idx}",
                        classes="param-null-cb",
                    )
                    yield Button(
                        _KIND_LABELS[state.kind],
                        id=f"param-kind-{idx}",
                        classes="param-kind-btn",
                        disabled=state.is_null,
                    )
                yield Input(
                    value=state.raw,
                    placeholder="value (empty string if unchecked)",
                    id=f"param-val-{idx}",
                    disabled=state.is_null,
                )
        yield Label("SQL Preview", classes="modal-label")
        yield Static("", id="param-preview", classes="modal-preview")
        yield Static("", id="param-status", classes="modal-status")

    def compose_buttons(self) -> ComposeResult:
        yield Button("Cancel", id="btn-param-cancel")
        yield Button("Run", id="btn-param-ok", classes="btn-primary")

    def on_mount(self) -> None:
        self._refresh_preview()
        for idx in range(len(self._param_names)):
            if not self._states[idx].is_null:
                self.query_one(f"#param-val-{idx}", Input).focus()
                return
        if self._param_names:
            self.query_one("#param-null-0", Checkbox).focus()

    def _collect_bound(self) -> tuple[dict[str, Any], dict[str, ParamInputState], str | None]:
        bound: dict[str, Any] = {}
        saved_states: dict[str, ParamInputState] = {}
        for idx, name in enumerate(self._param_names):
            state = self._states[idx]
            raw = self.query_one(f"#param-val-{idx}", Input).value
            state.raw = raw
            saved_states[name] = ParamInputState(
                raw=raw,
                is_null=state.is_null,
                kind=state.kind,
            )
            try:
                bound[name] = coerce_param_value(raw, is_null=state.is_null, kind=state.kind)
            except ValueError as exc:
                return bound, saved_states, f":{name}: {exc}"
        return bound, saved_states, None

    def _refresh_preview(self) -> None:
        preview_params: dict[str, Any] = {}
        for idx, name in enumerate(self._param_names):
            state = self._states[idx]
            raw = self.query_one(f"#param-val-{idx}", Input).value
            try:
                preview_params[name] = coerce_param_value(
                    raw, is_null=state.is_null, kind=state.kind
                )
            except ValueError:
                continue
        rendered = render_sql_parameter_preview(
            self._sql, preview_params, dialect=self._dialect
        )
        self.query_one("#param-preview", Static).update(Text(rendered))

    def _submit(self) -> None:
        bound, saved_states, error = self._collect_bound()
        if error is not None:
            self.set_status("#param-status", error, "error")
            return
        self.dismiss((bound, saved_states))

    def on_input_changed(self, event: Input.Changed) -> None:
        inp_id = event.input.id or ""
        if inp_id.startswith("param-val-"):
            self.set_status("#param-status", "")
            self._refresh_preview()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        inp_id = event.input.id or ""
        if inp_id.startswith("param-val-"):
            self._submit()

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        cb_id = event.checkbox.id or ""
        if cb_id.startswith("param-null-"):
            idx = int(cb_id.removeprefix("param-null-"))
            self._states[idx].is_null = event.value
            self.query_one(f"#param-val-{idx}", Input).disabled = event.value
            self.query_one(f"#param-kind-{idx}", Button).disabled = event.value
            self.set_status("#param-status", "")
            self._refresh_preview()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id or ""
        if btn_id == "btn-param-cancel":
            self.dismiss(None)
        elif btn_id == "btn-param-ok":
            self._submit()
        elif btn_id.startswith("param-kind-"):
            idx = int(btn_id.removeprefix("param-kind-"))
            state = self._states[idx]
            next_idx = (PARAM_KINDS.index(state.kind) + 1) % len(PARAM_KINDS)
            state.kind = PARAM_KINDS[next_idx]
            event.button.label = _KIND_LABELS[state.kind]
            self.set_status("#param-status", "")
            self._refresh_preview()


class SaveQueryModal(BaseModal[SavedQuery | None]):
    """Create or edit a named saved SQL query/snippet."""

    dialog_classes = "modal-dialog modal-wide modal-save-query"

    def __init__(
        self,
        *,
        existing: SavedQuery | None = None,
        initial_sql: str = "",
        default_dialect: str = "",
    ) -> None:
        is_edit = existing is not None and bool(existing.id)
        super().__init__("Edit Saved Query" if is_edit else "Save Query")
        self._existing = existing
        self._initial_sql = existing.sql if existing is not None else initial_sql
        dialect = existing.dialect if existing is not None else default_dialect
        self._default_dialect = (
            dialect if dialect in ("sqlite", "postgresql", "mysql") else ""
        )

    def compose_body(self) -> ComposeResult:
        existing = self._existing
        yield Label("Name", classes="modal-label")
        yield Input(
            value=existing.name if existing is not None else "",
            placeholder="e.g. Active users by day",
            id="sq-name",
        )
        with Horizontal(classes="modal-field-row"):
            with Vertical(classes="modal-col"):
                yield Label("Tags (comma-separated)", classes="modal-label")
                yield Input(
                    value=", ".join(existing.tags) if existing is not None else "",
                    placeholder="reports, users",
                    id="sq-tags",
                )
            with Vertical(classes="modal-col-last"):
                yield Label("Dialect", classes="modal-label")
                yield Select(
                    _DIALECT_OPTIONS,
                    value=self._default_dialect,
                    allow_blank=False,
                    id="sq-dialect",
                )
        yield Label("Description", classes="modal-label")
        yield Input(
            value=existing.description if existing is not None else "",
            placeholder="Optional note",
            id="sq-desc",
        )
        yield Label("SQL", classes="modal-label")
        yield TextArea(
            self._initial_sql,
            language=detect_sql_language(),
            show_line_numbers=False,
            id="sq-sql",
        )
        yield Static("", id="sq-status", classes="modal-status")

    def compose_buttons(self) -> ComposeResult:
        yield Button("Cancel", id="btn-sq-cancel")
        yield Button("Save", id="btn-sq-save", classes="btn-primary")

    def on_mount(self) -> None:
        self.query_one("#sq-name", Input).focus()

    def _submit(self) -> None:
        name = self.query_one("#sq-name", Input).value.strip()
        if not name:
            self.set_status("#sq-status", "Query name cannot be empty.", "error")
            return
        sql = self.query_one("#sq-sql", TextArea).text
        if not sql.strip():
            self.set_status("#sq-status", "SQL cannot be empty.", "error")
            return
        tags_raw = self.query_one("#sq-tags", Input).value
        tags = [t.strip().lower() for t in tags_raw.split(",") if t.strip()]
        dialect_val = self.query_one("#sq-dialect", Select).value
        dialect = str(dialect_val) if dialect_val is not Select.BLANK else ""
        desc = self.query_one("#sq-desc", Input).value.strip()
        existing_id = self._existing.id if self._existing is not None else ""
        self.dismiss(
            SavedQuery(
                id=existing_id,
                name=name,
                sql=sql,
                tags=tags,
                dialect=dialect,
                description=desc,
            )
        )

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id in ("sq-name", "sq-tags", "sq-desc"):
            self.set_status("#sq-status", "")

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        if event.text_area.id == "sq-sql":
            self.set_status("#sq-status", "")

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id in ("sq-name", "sq-tags", "sq-desc"):
            self._submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-sq-cancel":
            self.dismiss(None)
        elif event.button.id == "btn-sq-save":
            self._submit()


@dataclass(slots=True)
class SavedQuerySelection:
    """Result returned by SavedQueriesModal when opening a snippet."""

    query: SavedQuery
    mode: Literal["replace", "insert", "new_tab"] = "replace"


class SavedQueriesModal(BaseModal[SavedQuerySelection | None]):
    """Filterable browser and CRUD manager for persisted saved SQL queries."""

    dialog_classes = "modal-dialog modal-xl modal-saved-queries"

    def __init__(
        self,
        store: SavedQueryStore,
        *,
        active_dialect: str = "",
        allow_editor_actions: bool = True,
    ) -> None:
        super().__init__("Saved Queries")
        self._store = store
        self._active_dialect = active_dialect
        self._allow_editor_actions = allow_editor_actions
        self._all_queries: list[SavedQuery] = []
        self._filtered: list[SavedQuery] = []

    def compose_body(self) -> ComposeResult:
        yield Input(
            placeholder="Filter saved queries (name, tag, dialect, SQL)...",
            id="saved-queries-filter",
        )
        yield OptionList(id="saved-queries-list", classes="filter-list")
        yield Static("", id="saved-queries-meta", classes="modal-meta")
        yield Label("SQL Preview", classes="modal-label")
        yield TextArea(
            "",
            language=detect_sql_language(),
            read_only=True,
            show_line_numbers=False,
            id="saved-queries-preview",
        )

    def compose_buttons(self) -> ComposeResult:
        yield Button("Cancel", id="btn-sq-close")
        yield Button("New", id="btn-sq-new")
        yield Button("Edit", id="btn-sq-edit")
        yield Button("Delete", id="btn-sq-delete", classes="btn-danger")
        yield Button(
            "New Tab",
            id="btn-sq-new-tab",
            classes="" if self._allow_editor_actions else "btn-primary",
        )
        if self._allow_editor_actions:
            yield Button("Insert", id="btn-sq-insert")
            yield Button("Replace", id="btn-sq-load", classes="btn-primary")

    def on_mount(self) -> None:
        self._reload_from_store()
        self.query_one("#saved-queries-filter", Input).focus()

    def _reload_from_store(self) -> None:
        self._all_queries = self._store.list_all()
        query = self.query_one("#saved-queries-filter", Input).value
        self._render_options(query)

    def _selected_query(self) -> SavedQuery | None:
        if not self._filtered:
            return None
        option_list = self.query_one("#saved-queries-list", OptionList)
        idx = option_list.highlighted if option_list.highlighted is not None else 0
        if 0 <= idx < len(self._filtered):
            return self._filtered[idx]
        return None

    def _update_preview(self) -> None:
        entry = self._selected_query()
        meta = self.query_one("#saved-queries-meta", Static)
        preview = self.query_one("#saved-queries-preview", TextArea)
        has_entry = entry is not None
        for btn_id in ("#btn-sq-edit", "#btn-sq-delete", "#btn-sq-new-tab"):
            self.query_one(btn_id, Button).disabled = not has_entry
        if self._allow_editor_actions:
            self.query_one("#btn-sq-insert", Button).disabled = not has_entry
            self.query_one("#btn-sq-load", Button).disabled = not has_entry
        if entry is None:
            meta.update(
                Text(
                    "No saved queries yet."
                    if not self._all_queries
                    else "No matching saved queries."
                )
            )
            preview.load_text("")
            return
        parts: list[str] = [entry.dialect or "any dialect"]
        if entry.tags:
            parts.append("tags: " + ", ".join(entry.tags))
        params = extract_sql_parameters(
            entry.sql, dialect=entry.dialect or self._active_dialect or "sqlite"
        )
        if params:
            parts.append("params: " + ", ".join(f":{p}" for p in params))
        if entry.updated_at:
            parts.append(entry.updated_at)
        if entry.description:
            parts.append(entry.description)
        meta.update(Text(" | ".join(parts)))
        preview.load_text(entry.sql)

    def _render_options(self, query: str) -> None:
        needle = query.strip().lower()
        if needle:
            tokens = needle.split()
            self._filtered = [
                q
                for q in self._all_queries
                if all(
                    tok
                    in f"{q.name} {' '.join(q.tags)} {q.dialect} {q.description} {q.sql}".lower()
                    for tok in tokens
                )
            ]
        else:
            self._filtered = list(self._all_queries)
        option_list = self.query_one("#saved-queries-list", OptionList)
        option_list.clear_options()
        for idx, entry in enumerate(self._filtered):
            option_list.add_option(Option(Text(_format_saved_query_option(entry)), id=str(idx)))
        if self._filtered:
            option_list.highlighted = 0
        self._update_preview()

    def _dismiss_mode(self, mode: Literal["replace", "insert", "new_tab"]) -> None:
        entry = self._selected_query()
        if entry is None:
            self.dismiss(None)
            return
        self.dismiss(SavedQuerySelection(query=entry, mode=mode))

    def _open_new_dialog(self) -> None:
        def _on_saved(saved: SavedQuery | None) -> None:
            if saved is None:
                return
            try:
                self._store.save(saved)
            except (OSError, ValueError) as exc:
                self.notify(f"Save failed: {exc}", severity="error")
                return
            if self.is_mounted:
                self._reload_from_store()
                self.notify(f"Saved query: {saved.name}")

        self.app.push_screen(
            SaveQueryModal(default_dialect=self._active_dialect),
            _on_saved,
        )

    def _open_edit_dialog(self) -> None:
        entry = self._selected_query()
        if entry is None:
            return

        def _on_saved(saved: SavedQuery | None) -> None:
            if saved is None:
                return
            try:
                self._store.save(saved)
            except (OSError, ValueError) as exc:
                self.notify(f"Save failed: {exc}", severity="error")
                return
            if self.is_mounted:
                self._reload_from_store()
                self.notify(f"Updated query: {saved.name}")

        self.app.push_screen(SaveQueryModal(existing=entry), _on_saved)

    def _confirm_delete(self) -> None:
        entry = self._selected_query()
        if entry is None:
            return

        def _on_confirm(confirmed: bool | None) -> None:
            if not confirmed:
                return
            try:
                self._store.delete(entry.id)
            except OSError as exc:
                self.notify(f"Delete failed: {exc}", severity="error")
                return
            if self.is_mounted:
                self._reload_from_store()
                self.notify(f"Deleted query: {entry.name}")

        self.app.push_screen(
            ConfirmSqlModal(
                "Delete Saved Query",
                f"Delete saved query '{entry.name}'?",
                confirm_label="Delete",
            ),
            _on_confirm,
        )

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "saved-queries-filter":
            self._render_options(event.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "saved-queries-filter":
            self._dismiss_mode("replace" if self._allow_editor_actions else "new_tab")

    def on_key(self, event: Key) -> None:
        if self.app.focused is self.query_one("#saved-queries-filter", Input) and self._filtered:
            option_list = self.query_one("#saved-queries-list", OptionList)
            if event.key == "down":
                event.stop()
                event.prevent_default()
                curr = option_list.highlighted if option_list.highlighted is not None else 0
                option_list.highlighted = (curr + 1) % len(self._filtered)
                self._update_preview()
            elif event.key == "up":
                event.stop()
                event.prevent_default()
                curr = option_list.highlighted if option_list.highlighted is not None else 0
                option_list.highlighted = (curr - 1) % len(self._filtered)
                self._update_preview()

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if event.option_list.id == "saved-queries-list":
            self._update_preview()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_list.id == "saved-queries-list":
            self._dismiss_mode("replace" if self._allow_editor_actions else "new_tab")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id
        if btn_id == "btn-sq-close":
            self.dismiss(None)
        elif btn_id == "btn-sq-new":
            self._open_new_dialog()
        elif btn_id == "btn-sq-edit":
            self._open_edit_dialog()
        elif btn_id == "btn-sq-delete":
            self._confirm_delete()
        elif btn_id == "btn-sq-new-tab":
            self._dismiss_mode("new_tab")
        elif btn_id == "btn-sq-insert":
            self._dismiss_mode("insert")
        elif btn_id == "btn-sq-load":
            self._dismiss_mode("replace")
