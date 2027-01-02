# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""Context-aware command registry for the Command Palette (Ctrl+P)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from textual.widgets import Input

from carinasql.ui.sidebar import Sidebar
from carinasql.ui.sidebar_actions import open_sidebar_actions
from carinasql.ui.tabs.query_tab import QueryTabPane
from carinasql.ui.tabs.table_tab import TableTabPane

if TYPE_CHECKING:
    from carinasql.ui.app import CarinaApp


@dataclass(slots=True)
class PaletteCommand:
    """Single executable command displayed in CommandPaletteModal."""

    command_id: str
    category: str
    label: str
    shortcut: str = ""
    keywords: str = ""
    action: Callable[[], Any] = field(repr=False, default=lambda: None)


def collect_palette_commands(app: CarinaApp) -> list[PaletteCommand]:
    """Collect global, active-tab, and sidebar commands valid for the current state."""
    commands: list[PaletteCommand] = [
        PaletteCommand("ws.new_conn", "Workspace", "New Connection", "Ctrl+N", "connect add database", app.action_new_connection),
        PaletteCommand("ws.new_query", "Workspace", "New SQL Query Tab", "Ctrl+T", "editor script sql", app.action_new_query_tab),
        PaletteCommand("ws.saved_queries", "Workspace", "Saved Queries...", "Alt+Q", "snippets bookmarks library", app.action_open_saved_queries),
        PaletteCommand("ws.quick_jump", "Workspace", "Jump to Table / View", "Ctrl+K", "search open table", app.action_quick_jump),
        PaletteCommand("ws.close_tab", "Workspace", "Close Active Tab", "Ctrl+W", "remove", app.action_close_active_tab),
        PaletteCommand("ws.prev_tab", "Workspace", "Previous Tab", "Ctrl+PageUp", "switch left", app.action_prev_tab),
        PaletteCommand("ws.next_tab", "Workspace", "Next Tab", "Ctrl+PageDown", "switch right", app.action_next_tab),
        PaletteCommand("ws.toggle_sidebar", "Workspace", "Toggle Sidebar", "Ctrl+B", "tree schema hide show", app.action_toggle_sidebar),
        PaletteCommand("ws.narrow_sidebar", "Workspace", "Narrow Sidebar", "Alt+Left", "resize", lambda: app.action_resize_sidebar(-2)),
        PaletteCommand("ws.widen_sidebar", "Workspace", "Widen Sidebar", "Alt+Right", "resize", lambda: app.action_resize_sidebar(2)),
        PaletteCommand("ws.cycle_focus", "Workspace", "Cycle Focus", "F6", "pane", app.action_cycle_focus),
        PaletteCommand("ws.refresh", "Workspace", "Refresh Schema Tree", "", "reload sync", app.refresh_sidebar),
    ]

    active_conn, _ = app._active_target()
    if active_conn is not None:
        drv = app.drivers.get(active_conn)
        if drv is not None and drv.supports_sessions:
            commands.append(
                PaletteCommand(
                    "ws.sessions",
                    "Workspace",
                    "Active Sessions...",
                    "",
                    "processlist kill cancel",
                    lambda cid=active_conn: app.open_sessions_modal(cid),
                )
            )

    commands.extend(
        [
            PaletteCommand("ws.about", "Workspace", "About / License", "F1", "version gpl", app.action_show_about),
            PaletteCommand("ws.quit", "Workspace", "Quit", "Ctrl+Q", "exit", app.action_quit),
        ]
    )

    tabs = app._workspace_tabs
    active_id = tabs.active
    pane: Any = None
    if active_id:
        try:
            pane = tabs.get_pane(active_id)
        except Exception:
            pane = None

    if isinstance(pane, TableTabPane):
        commands.extend(_table_commands(pane))
    elif isinstance(pane, QueryTabPane):
        commands.extend(_query_commands(pane))

    sidebar = app.query_one("#sidebar", Sidebar)
    target = sidebar.highlighted_target()
    if target is not None:
        commands.append(
            PaletteCommand(
                "sb.actions",
                "Sidebar",
                f"Object Actions: {target.name or target.schema or target.connection_id}",
                "a",
                "menu ddl",
                lambda t=target: open_sidebar_actions(app, t),
            )
        )
        if target.kind == "connection":
            commands.append(
                PaletteCommand(
                    "sb.edit_conn",
                    "Sidebar",
                    "Edit Connection",
                    "e",
                    "profile settings",
                    lambda cid=target.connection_id: app.action_edit_connection(cid),
                )
            )
            if target.connected:
                commands.append(
                    PaletteCommand(
                        "sb.disconnect_conn",
                        "Sidebar",
                        "Disconnect Connection",
                        "d",
                        "close",
                        lambda cid=target.connection_id: app.request_disconnect_connection(cid),
                    )
                )
            commands.append(
                PaletteCommand(
                    "sb.delete_conn",
                    "Sidebar",
                    "Delete Connection",
                    "Delete",
                    "remove profile",
                    lambda cid=target.connection_id: app.request_delete_connection(cid),
                )
            )
        elif target.kind == "database" and target.connected:
            commands.append(
                PaletteCommand(
                    "sb.disconnect_db",
                    "Sidebar",
                    f"Disconnect Database: {target.name}",
                    "d",
                    "close",
                    lambda cid=target.connection_id, db=target.name: app.request_disconnect_database(cid, db),
                )
            )

    return commands


def _focus_table_filter(pane: TableTabPane) -> None:
    pane.select_subtab(0)
    pane.query_one(".filter-input", Input).focus()


def _table_commands(pane: TableTabPane) -> list[PaletteCommand]:
    cmds: list[PaletteCommand] = [
        PaletteCommand("tbl.filter", "Table", "Focus WHERE Filter", "/", "search", lambda p=pane: _focus_table_filter(p)),
    ]
    if pane.where_clause:
        cmds.append(
            PaletteCommand("tbl.clear_filter", "Table", "Clear WHERE Filter", "c", "reset", lambda p=pane: p._run_guarded(lambda: p.apply_filter("")))
        )
    cmds.extend(
        [
            PaletteCommand("tbl.sort", "Table", "Sort Current Column", "s", "order asc desc", pane.sort_current_column),
            PaletteCommand("tbl.prev_page", "Table", "Previous Page", "[", "pager", lambda p=pane: p._run_guarded(lambda: p._step_page(-1))),
            PaletteCommand("tbl.next_page", "Table", "Next Page", "]", "pager", lambda p=pane: p._run_guarded(lambda: p._step_page(1))),
            PaletteCommand("tbl.page_size", "Table", "Cycle Page Size", "p", "limit rows", lambda p=pane: p._run_guarded(p._cycle_page_size_now)),
            PaletteCommand("tbl.reload", "Table", "Reload Table", "r", "refresh", lambda p=pane: p._run_guarded(p.reload_all)),
            PaletteCommand("tbl.view_cell", "Table", "View Cell Value", "v", "detail json", pane.open_view_selected_cell),
            PaletteCommand("tbl.copy_cell", "Table", "Copy Cell Value", "y", "clipboard", pane.copy_selected_cell),
            PaletteCommand("tbl.copy_row", "Table", "Copy Row...", "Y", "clipboard tsv csv json sql", pane.open_copy_selected_row),
            PaletteCommand("tbl.follow_fk", "Table", "Follow Foreign Key", "g", "fk navigate", pane.follow_selected_fk),
            PaletteCommand("tbl.subtab_data", "Table", "Show Data Sub-Tab", "1", "grid", lambda p=pane: p.select_subtab(0)),
            PaletteCommand("tbl.subtab_cols", "Table", "Show Columns Sub-Tab", "2", "schema", lambda p=pane: p.select_subtab(1)),
            PaletteCommand("tbl.subtab_idx", "Table", "Show Indexes Sub-Tab", "3", "index", lambda p=pane: p.select_subtab(2)),
            PaletteCommand("tbl.subtab_fks", "Table", "Show Foreign Keys Sub-Tab", "4", "fk", lambda p=pane: p.select_subtab(3)),
            PaletteCommand("tbl.subtab_ddl", "Table", "Show DDL Sub-Tab", "5", "create sql", lambda p=pane: p.select_subtab(4)),
            PaletteCommand("tbl.export", "Table", "Export Data...", "x", "csv json sql", pane.open_export),
        ]
    )
    if not pane.driver.profile.read_only and pane.object_type == "table":
        cmds.extend(
            [
                PaletteCommand("tbl.edit_cell", "Table", "Edit Selected Cell", "e", "update", pane.open_edit_selected_cell),
                PaletteCommand("tbl.set_null", "Table", "Set Cell NULL", "n", "clear value", pane.stage_selected_cell_null),
                PaletteCommand("tbl.insert", "Table", "Insert Row...", "i", "add new", pane.open_insert_row),
                PaletteCommand("tbl.dup", "Table", "Duplicate Row...", "Ctrl+D", "clone copy", pane.open_duplicate_selected_row),
                PaletteCommand("tbl.delete", "Table", "Toggle Delete Row", "d", "remove", pane.toggle_delete_selected_row),
            ]
        )
        if pane.has_staged_changes():
            cmds.extend(
                [
                    PaletteCommand("tbl.save", "Table", "Save Staged Changes", "Ctrl+S", "commit apply", pane.open_save_staged_changes),
                    PaletteCommand("tbl.revert", "Table", "Revert Staged Changes", "u", "undo discard", pane.revert_staged_changes),
                ]
            )
        cmds.extend(
            [
                PaletteCommand("tbl.import", "Table", "Import CSV...", "I", "upload load", pane.open_import_csv),
                PaletteCommand("tbl.alter", "Table", "Alter Table...", "a", "designer schema", lambda p=pane: p.open_alter_table("columns")),
            ]
        )
    return cmds


def _query_commands(pane: QueryTabPane) -> list[PaletteCommand]:
    cmds: list[PaletteCommand] = [
        PaletteCommand("qry.run", "Query", "Run SQL", "F5", "execute", pane.action_run_query),
        PaletteCommand("qry.run_stmt", "Query", "Run Statement at Cursor", "F9", "execute", pane.action_run_statement),
        PaletteCommand("qry.explain", "Query", "Explain Statement", "F8", "plan query", pane.action_explain_query),
        PaletteCommand("qry.format", "Query", "Format SQL", "Alt+F", "prettify sqlglot", pane.action_format_sql),
        PaletteCommand("qry.cancel", "Query", "Cancel Running Query", "Alt+C", "stop abort", pane.action_cancel_query),
        PaletteCommand("qry.limit", "Query", "Cycle Row Fetch Limit", "Alt+L", "rows", pane.action_cycle_row_limit),
        PaletteCommand("qry.txn_toggle", "Query", "Toggle Manual Transaction", "Alt+T", "autocommit begin", pane.action_toggle_autocommit),
    ]
    if pane.is_manual_mode():
        if pane.transaction_state() != "aborted":
            cmds.append(
                PaletteCommand("qry.commit", "Query", "Commit Transaction", "Alt+M", "save txn", pane.action_commit_transaction)
            )
        cmds.append(
            PaletteCommand("qry.rollback", "Query", "Rollback Transaction", "Alt+R", "abort undo txn", pane.action_rollback_transaction)
        )
    if pane.driver.supports_multi_database:
        cmds.append(
            PaletteCommand("qry.switch_db", "Query", "Switch Database...", "Alt+D", "use db", pane.action_switch_database)
        )
    cmds.extend(
        [
            PaletteCommand("qry.open_sql", "Query", "Open .sql File...", "Ctrl+O", "load", pane.action_open_sql_file),
            PaletteCommand("qry.save_sql", "Query", "Save .sql File...", "Ctrl+S", "write", pane.action_save_sql_file),
        ]
    )
    if not pane.driver.profile.read_only:
        cmds.append(
            PaletteCommand("qry.run_script", "Query", "Run .sql Script File...", "Alt+X", "stream execute", pane.action_run_sql_script)
        )
    cmds.extend(
        [
            PaletteCommand("qry.history", "Query", "Query History...", "Alt+H", "recent past", pane.action_open_history),
            PaletteCommand("qry.save_snippet", "Query", "Save Query as Snippet...", "Alt+S", "bookmark library", pane.open_save_query),
            PaletteCommand("qry.saved_queries", "Query", "Saved Queries...", "Alt+Q", "snippets bookmarks library", pane.open_saved_queries),
            PaletteCommand("qry.filter_results", "Query", "Filter Results", "/", "search rows grid", pane.open_result_filter),
        ]
    )
    if pane._result_filter_text:
        cmds.append(
            PaletteCommand("qry.clear_result_filter", "Query", "Clear Result Filter", "c", "reset search", pane.clear_result_filter)
        )
    cmds.extend(
        [
            PaletteCommand("qry.prev_set", "Query", "Previous Result Set", "[", "results", lambda p=pane: p.step_result_set(-1)),
            PaletteCommand("qry.next_set", "Query", "Next Result Set", "]", "results", lambda p=pane: p.step_result_set(1)),
            PaletteCommand("qry.view_cell", "Query", "View Cell Value", "v", "detail json", pane.open_view_selected_cell),
            PaletteCommand("qry.copy_cell", "Query", "Copy Cell Value", "y", "clipboard", pane.copy_selected_cell),
            PaletteCommand("qry.copy_row", "Query", "Copy Row...", "Y", "clipboard tsv csv json sql", pane.open_copy_selected_row),
            PaletteCommand("qry.export", "Query", "Export Results...", "x", "csv json sql", pane.open_export),
            PaletteCommand("qry.shrink_editor", "Query", "Shrink Editor", "Ctrl+Up", "resize split", lambda p=pane: p.action_resize_editor(-5)),
            PaletteCommand("qry.grow_editor", "Query", "Grow Editor", "Ctrl+Down", "resize split", lambda p=pane: p.action_resize_editor(5)),
        ]
    )
    return cmds
