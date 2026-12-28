# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""Active database session and processlist inspector dialog."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.events import Key
from textual.timer import Timer
from textual.widgets import Button, Checkbox, DataTable, Input, Label, Static

from carinasql.config import ConnectionProfile
from carinasql.db import DatabaseError, SessionInfo
from carinasql.sql_ddl import build_cancel_session_statement
from carinasql.ui.helpers import format_cell
from carinasql.ui.modals.base import BaseModal
from carinasql.ui.modals.common import ConfirmSqlModal
from carinasql.ui.modals.data import CellDetailModal

_AUTO_REFRESH_STEPS = (0, 2, 5)
_IDLE_STATES = frozenset({"", "idle", "sleep"})


class SessionsModal(BaseModal[None]):
    """Active sessions / processlist viewer with filtering, auto-refresh, and cancel/kill."""

    dialog_classes = "modal-dialog modal-xl modal-sessions"
    BINDINGS = [
        ("r", "refresh_sessions", "Refresh"),
        ("c", "cancel_selected", "Cancel"),
        ("k", "kill_selected", "Kill"),
        ("v", "view_query", "View"),
        ("slash", "focus_filter", "Filter"),
        ("a", "cycle_auto_refresh", "Auto"),
    ]

    def __init__(
        self,
        *,
        profile: ConnectionProfile,
        load_sessions: Callable[[], list[SessionInfo]],
        cancel_session: Callable[[int, bool], str],
    ) -> None:
        super().__init__(f"Active Sessions: {profile.name}")
        self._profile = profile
        self._load_sessions = load_sessions
        self._cancel_session = cancel_session
        self._all_sessions: list[SessionInfo] = []
        self._sessions: list[SessionInfo] = []
        self._auto_refresh_sec: int = 0
        self._refresh_timer: Timer | None = None
        self._loading: bool = False

    def compose_body(self) -> ComposeResult:
        yield Static("Loading sessions...", id="sessions-meta", classes="modal-meta")
        with Horizontal(classes="sessions-filter-row"):
            yield Input(
                placeholder="Filter user / DB / state / query...",
                id="sessions-filter",
            )
            yield Checkbox("Hide idle", value=False, id="sessions-hide-idle")
            yield Button("Auto: Off", id="btn-sessions-auto")
        yield DataTable(id="sessions-table", cursor_type="row", zebra_stripes=True)
        yield Label("Selected Query", classes="modal-label")
        yield Static("", id="session-query-preview", classes="modal-preview")
        yield Static("", id="sessions-status", classes="modal-status")

    def compose_buttons(self) -> ComposeResult:
        yield Button("Refresh", id="btn-sessions-refresh")
        if not self._profile.read_only:
            yield Button("Cancel Query", id="btn-sessions-cancel", classes="btn-danger")
            yield Button("Kill Session", id="btn-sessions-kill", classes="btn-danger")
        yield Button("Close", id="btn-sessions-close", classes="btn-primary")

    def on_mount(self) -> None:
        table = self.query_one("#sessions-table", DataTable)
        table.add_columns("PID", "User", "DB", "State", "Time", "Query")
        table.focus()
        self.run_worker(self._load(), group="sessions-load", exclusive=True)

    def on_unmount(self) -> None:
        if self._refresh_timer is not None:
            self._refresh_timer.stop()
            self._refresh_timer = None

    def _in_filter_input(self) -> bool:
        return isinstance(self.app.focused, Input)

    def _set_status(self, message: str, kind: str = "") -> None:
        self.set_status("#sessions-status", message, kind)

    def _selected_session(self) -> SessionInfo | None:
        if not self._sessions:
            return None
        table = self.query_one("#sessions-table", DataTable)
        row_idx = table.cursor_row
        if row_idx is None or not (0 <= row_idx < len(self._sessions)):
            return None
        return self._sessions[row_idx]

    def _update_preview(self) -> None:
        preview = self.query_one("#session-query-preview", Static)
        session = self._selected_session()
        if session is None:
            preview.update(Text(""))
            return
        header = f"PID {session.pid}"
        if session.is_current:
            header += " (this session)"
        if session.client_addr:
            header += f" | client: {session.client_addr}"
        body = session.query.strip() or "(no query)"
        preview.update(Text(f"{header}\n{body}"))

    def _apply_filters(self, *, preferred_pid: int | None = None) -> None:
        if preferred_pid is None:
            prev = self._selected_session()
            preferred_pid = prev.pid if prev is not None else None
        needle = self.query_one("#sessions-filter", Input).value.strip().lower()
        hide_idle = self.query_one("#sessions-hide-idle", Checkbox).value

        filtered: list[SessionInfo] = []
        for s in self._all_sessions:
            if hide_idle and s.state.strip().lower() in _IDLE_STATES:
                continue
            if needle:
                hay = f"{s.pid} {s.user} {s.database} {s.state} {s.query} {s.client_addr}".lower()
                if needle not in hay:
                    continue
            filtered.append(s)

        self._sessions = filtered
        table = self.query_one("#sessions-table", DataTable)
        table.clear(columns=False)
        selected_idx = 0
        for idx, session in enumerate(filtered):
            pid_label = f"{session.pid}*" if session.is_current else str(session.pid)
            table.add_row(
                Text(pid_label),
                Text(session.user),
                Text(session.database),
                Text(session.state),
                Text(session.duration),
                Text(format_cell(session.query, max_len=40)),
                key=str(session.pid),
            )
            if preferred_pid is not None and session.pid == preferred_pid:
                selected_idx = idx
        if filtered:
            table.move_cursor(row=selected_idx, animate=False)

        total_count = len(self._all_sessions)
        active_count = sum(
            1 for s in self._all_sessions if s.state.strip().lower() not in _IDLE_STATES
        )
        count_label = (
            f"{len(filtered)}/{total_count}" if (needle or hide_idle) else f"{total_count}"
        )
        hints = "/: filter  r: ref  a: auto  v: SQL"
        auto_tag = f" | auto {self._auto_refresh_sec}s" if self._auto_refresh_sec > 0 else ""
        if self._profile.read_only:
            meta = f"{count_label} sessions ({active_count} active){auto_tag} | READ-ONLY | {hints}"
        else:
            meta = (
                f"{count_label} sessions ({active_count} active){auto_tag} | "
                f"{hints}  c: cancel  k: kill"
            )
        self.query_one("#sessions-meta", Static).update(Text(meta))
        self._update_preview()

    async def _load(self) -> None:
        prev = self._selected_session()
        prev_pid = prev.pid if prev is not None else None
        self._loading = True
        try:
            sessions = await asyncio.to_thread(self._load_sessions)
        except DatabaseError as exc:
            if not self.is_mounted:
                return
            self._set_status(f"Failed to load sessions: {exc}", "error")
            self.query_one("#sessions-meta", Static).update(Text("Error loading sessions."))
            return
        finally:
            self._loading = False
        if not self.is_mounted:
            return

        self._all_sessions = sessions
        self._apply_filters(preferred_pid=prev_pid)
        if self.query_one("#sessions-status", Static).has_class("error"):
            self._set_status("")

    def _on_auto_refresh_tick(self) -> None:
        if not self.is_mounted or self._loading or self.app.screen is not self:
            return
        self.run_worker(self._load(), group="sessions-load", exclusive=True)

    def _cycle_auto_refresh(self) -> None:
        try:
            idx = _AUTO_REFRESH_STEPS.index(self._auto_refresh_sec)
        except ValueError:
            idx = -1
        self._auto_refresh_sec = _AUTO_REFRESH_STEPS[(idx + 1) % len(_AUTO_REFRESH_STEPS)]
        if self._refresh_timer is not None:
            self._refresh_timer.stop()
            self._refresh_timer = None
        btn = self.query_one("#btn-sessions-auto", Button)
        if self._auto_refresh_sec > 0:
            btn.label = f"Auto: {self._auto_refresh_sec}s"
            self._refresh_timer = self.set_interval(
                self._auto_refresh_sec, self._on_auto_refresh_tick
            )
        else:
            btn.label = "Auto: Off"
        self._apply_filters()

    def _prompt_cancel(self, *, terminate: bool) -> None:
        if self._profile.read_only:
            self._set_status("Connection is read-only; cancel/kill is disabled.", "error")
            return
        session = self._selected_session()
        if session is None:
            return
        if session.is_current:
            self._set_status(
                "Cannot cancel or kill the active CarinaSQL inspection session.",
                "error",
            )
            return
        _, sql_preview = build_cancel_session_statement(
            self._profile.dialect, session.pid, terminate=terminate
        )
        snippet = format_cell(session.query.strip() or "(no query)", max_len=80)
        preview = (
            f"{sql_preview}\n"
            f"User: {session.user} | DB: {session.database or '-'}\n"
            f"Query: {snippet}"
        )
        title = "Kill Session" if terminate else "Cancel Query"

        def _on_confirm(confirmed: bool | None) -> None:
            if confirmed:
                self.run_worker(
                    self._execute_cancel(session.pid, terminate=terminate),
                    group="sessions-action",
                    exclusive=False,
                )

        self.app.push_screen(
            ConfirmSqlModal(
                title,
                preview,
                confirm_label=title,
                confirm_classes="btn-danger",
            ),
            _on_confirm,
        )

    async def _execute_cancel(self, pid: int, *, terminate: bool) -> None:
        try:
            message = await asyncio.to_thread(self._cancel_session, pid, terminate)
        except DatabaseError as exc:
            if self.is_mounted:
                self._set_status(str(exc), "error")
            return
        if not self.is_mounted:
            return
        self._set_status(message, "ok")
        await self._load()

    def action_refresh_sessions(self) -> None:
        if self._in_filter_input():
            return
        self._set_status("")
        self.run_worker(self._load(), group="sessions-load", exclusive=True)

    def action_cancel_selected(self) -> None:
        if self._in_filter_input():
            return
        self._prompt_cancel(terminate=False)

    def action_kill_selected(self) -> None:
        if self._in_filter_input():
            return
        self._prompt_cancel(terminate=True)

    def action_view_query(self) -> None:
        if self._in_filter_input():
            return
        session = self._selected_session()
        if session is not None:
            self.app.push_screen(CellDetailModal(f"Session {session.pid}", session.query))

    def action_focus_filter(self) -> None:
        if self._in_filter_input():
            return
        self.query_one("#sessions-filter", Input).focus()

    def action_cycle_auto_refresh(self) -> None:
        if self._in_filter_input():
            return
        self._cycle_auto_refresh()

    def on_key(self, event: Key) -> None:
        focused = self.app.focused
        if isinstance(focused, Input) and focused.id == "sessions-filter":
            if event.key == "escape":
                event.stop()
                event.prevent_default()
                self.query_one("#sessions-table", DataTable).focus()

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "sessions-filter":
            self._apply_filters()

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        if event.checkbox.id == "sessions-hide-idle":
            self._apply_filters()

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.data_table.id == "sessions-table":
            self._update_preview()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-sessions-refresh":
            self._set_status("")
            self.run_worker(self._load(), group="sessions-load", exclusive=True)
        elif event.button.id == "btn-sessions-auto":
            self._cycle_auto_refresh()
        elif event.button.id == "btn-sessions-cancel":
            self._prompt_cancel(terminate=False)
        elif event.button.id == "btn-sessions-kill":
            self._prompt_cancel(terminate=True)
        elif event.button.id == "btn-sessions-close":
            self.dismiss(None)
