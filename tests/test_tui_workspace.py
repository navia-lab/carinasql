"""Textual Pilot tests for workspace tabs, navigation, history, and layout."""

from __future__ import annotations

from pathlib import Path

from textual.widgets import DataTable, Input, Static, TabbedContent, TextArea, Tree
from tui_helpers import FakeSecretStore, make_demo_app

from carinasql.config import ConnectionProfile, ConnectionStore
from carinasql.db.demo import ensure_demo_db
from carinasql.ui.app import CarinaApp
from carinasql.ui.modals import (
    AboutModal,
    CommandPaletteModal,
    ConfirmSqlModal,
    QueryHistoryModal,
    QuickJumpModal,
)
from carinasql.ui.splitter import PaneSplitter
from carinasql.ui.tabs.query_tab import QueryTabPane
from carinasql.ui.tabs.table_tab import TableTabPane


async def test_multi_table_tabs_independent_state_and_subtabs(tmp_path: Path) -> None:
    app, _ = make_demo_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.2)

        tree = app.query_one("#schema-tree", Tree)
        labels = [str(node.label) for node in tree.root.children]
        assert any("demo [sqlite]" in label for label in labels)

        conn_id = next(iter(app.drivers.keys()))
        await app.open_table_tab(conn_id, "main", "customers", "table")
        await app.open_table_tab(conn_id, "main", "orders", "table")
        await pilot.pause(0.3)

        workspace = app.query_one("#workspace-tabs", TabbedContent)
        table_panes = list(workspace.query(TableTabPane))
        assert len(table_panes) == 2
        customers_pane = next(p for p in table_panes if p.table_name == "customers")
        orders_pane = next(p for p in table_panes if p.table_name == "orders")

        await orders_pane.apply_filter("status = 'paid'")
        await pilot.pause(0.2)
        assert orders_pane.where_clause == "status = 'paid'"
        assert orders_pane.total_rows < 15
        assert customers_pane.where_clause == ""
        assert customers_pane.total_rows == 10

        workspace.active = customers_pane.pane_id
        await pilot.pause(0.1)
        assert workspace.active == customers_pane.pane_id

        cols_grid = customers_pane.query_one(".cols-grid", DataTable)
        assert cols_grid.row_count == 5

        orders_idx_grid = orders_pane.query_one(".idx-grid", DataTable)
        assert orders_idx_grid.row_count >= 1

        orders_fk_grid = orders_pane.query_one(".fk-grid", DataTable)
        assert orders_fk_grid.row_count == 1

        ddl_view = orders_pane.query_one(".ddl-view", TextArea)
        assert "CREATE TABLE" in ddl_view.text


async def test_multi_query_tabs_and_close(tmp_path: Path) -> None:
    app, _ = make_demo_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.2)

        await pilot.press("ctrl+t")
        await pilot.pause(0.2)

        workspace = app.query_one("#workspace-tabs", TabbedContent)
        query_panes = list(workspace.query(QueryTabPane))
        assert len(query_panes) == 2
        q1, q2 = query_panes[0], query_panes[1]

        # Auto-focus lands in the newly opened SQL editor, and Ctrl+W still closes it
        assert app.focused is q2.query_one(".query-editor", TextArea)

        q1.query_one(".query-editor", TextArea).load_text("SELECT COUNT(*) AS cnt FROM customers")
        q2.query_one(".query-editor", TextArea).load_text("SELECT COUNT(*) AS cnt FROM orders")

        workspace.active = q1.pane_id
        await pilot.pause(0.1)
        await q1.execute_current_query()

        workspace.active = q2.pane_id
        await pilot.pause(0.1)
        await q2.execute_current_query()
        await pilot.pause(0.1)

        assert q1.raw_rows == [(10,)]
        assert q2.raw_rows == [(15,)]

        await pilot.press("ctrl+w")
        await pilot.pause(0.2)
        remaining = list(workspace.query(QueryTabPane))
        assert len(remaining) == 1
        assert remaining[0].pane_id == q1.pane_id


async def test_keyboard_navigation_and_table_shortcuts(tmp_path: Path) -> None:
    app, _ = make_demo_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.2)
        conn_id = next(iter(app.drivers.keys()))

        # F6 cycles out of the SQL editor into result grid then sidebar
        query_pane = app.query_one(QueryTabPane)
        assert app.focused is query_pane.query_one(".query-editor", TextArea)
        await pilot.press("f6")
        assert app.focused is query_pane.query_one(".query-grid", DataTable)
        await pilot.press("f6")
        assert app.focused is app.query_one("#schema-tree", Tree)

        # Opening a table tab focuses its data grid
        await app.open_table_tab(conn_id, "main", "orders", "table")
        await pilot.pause(0.3)
        table_pane = app.query_one(TableTabPane)
        assert app.focused is table_pane.query_one(".data-grid", DataTable)

        # '/' focuses filter input; typing s/d/1 must not trigger table shortcuts
        await pilot.press("slash")
        assert app.focused is table_pane.query_one(".filter-input", Input)
        await pilot.press(*list("status = 'paid' AND id > 1"))
        await pilot.pause(0.1)
        assert table_pane.query_one(".filter-input", Input).value == "status = 'paid' AND id > 1"
        assert table_pane.sort_col is None

        # Escape returns focus to the grid; 's' sorts current column
        await pilot.press("escape")
        assert app.focused is table_pane.query_one(".data-grid", DataTable)

        # Apply valid filter via Enter returns focus to grid; 'c' clears it
        await pilot.press("slash")
        table_pane.query_one(".filter-input", Input).value = "status = 'paid'"
        await pilot.press("enter")
        await pilot.pause(0.2)
        assert table_pane.where_clause == "status = 'paid'"
        assert table_pane.total_rows == 7
        assert app.focused is table_pane.query_one(".data-grid", DataTable)

        await pilot.press("c")
        await pilot.pause(0.2)
        assert table_pane.where_clause == ""
        assert table_pane.total_rows == 15

        # Invalid filter keeps focus in filter input; Ctrl+L clears and returns to grid
        await pilot.press("slash")
        table_pane.query_one(".filter-input", Input).value = "status ==="
        await pilot.press("enter")
        await pilot.pause(0.2)
        assert app.focused is table_pane.query_one(".filter-input", Input)
        assert table_pane.query_one(".table-error").has_class("visible")

        await pilot.press("ctrl+l")
        await pilot.pause(0.2)
        assert table_pane.where_clause == ""
        assert table_pane.total_rows == 15
        assert app.focused is table_pane.query_one(".data-grid", DataTable)

        await pilot.press("s")
        await pilot.pause(0.2)
        assert table_pane.sort_col == table_pane.columns[0]
        assert table_pane.sort_dir == "ASC"

        # '2' switches to Columns sub-tab and focuses it; '1' switches back
        await pilot.press("2")
        await pilot.pause(0.2)
        subtabs = table_pane.query_one(".table-subtabs", TabbedContent)
        assert subtabs.active == f"{table_pane.pane_id}-tab-columns"
        assert app.focused is table_pane.query_one(".cols-grid", DataTable)

        await pilot.press("1")
        await pilot.pause(0.2)
        assert subtabs.active == f"{table_pane.pane_id}-tab-data"


async def test_workspace_restore_and_persisted_query_history(tmp_path: Path) -> None:
    db_path = ensure_demo_db(tmp_path / "demo.db")
    cfg_path = tmp_path / "connections.json"
    secrets = FakeSecretStore()
    store = ConnectionStore(cfg_path, secrets=secrets)
    profile = ConnectionProfile(id="demo1", name="demo", dialect="sqlite", file_path=str(db_path))
    store.upsert(profile)

    # Run 1: open table tab with filter/sort and query tab with executed SQL
    app1 = CarinaApp(store=store)
    async with app1.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.3)
        await app1.open_table_tab("demo1", "main", "orders", "table")
        await pilot.pause(0.2)
        t_pane = app1.query_one(TableTabPane)
        await t_pane.apply_filter("status = 'paid'")
        await t_pane._toggle_sort("total")
        await pilot.pause(0.2)

        await app1.open_query_tab("demo1", initial_sql="SELECT COUNT(*) FROM customers")
        await pilot.pause(0.2)
        q_pane = app1.query_one(QueryTabPane)
        await q_pane.execute_current_query()
        await pilot.pause(0.2)

    # Run 2: relaunch without target; state and history must be restored
    app2 = CarinaApp(store=store)
    async with app2.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.4)
        workspace = app2.query_one("#workspace-tabs", TabbedContent)
        restored_table = workspace.query_one(TableTabPane)
        restored_query = workspace.query_one(QueryTabPane)

        assert restored_table.table_name == "orders"
        assert restored_table.where_clause == "status = 'paid'"
        assert restored_table.sort_col == "total"
        assert restored_table.sort_dir == "ASC"
        assert restored_query.current_sql() == "SELECT COUNT(*) FROM customers"
        assert workspace.active == restored_query.pane_id

        # Alt+H opens QueryHistoryModal with persisted entry, metadata, preview, and modes
        await pilot.press("alt+h")
        await pilot.pause(0.2)
        assert isinstance(app2.screen, QueryHistoryModal)
        assert "SELECT COUNT(*) FROM customers" in app2.screen.query_one("#history-preview", TextArea).text
        assert "Executed:" in str(app2.screen.query_one("#history-meta").render())

        # Down arrow updates preview across entries; filtering by database matches
        app2.history_store.record("demo1", "SELECT 42", database="analytics_db")
        await pilot.press("escape")
        await pilot.pause(0.1)
        await pilot.press("alt+h")
        await pilot.pause(0.2)
        assert "SELECT 42" in app2.screen.query_one("#history-preview", TextArea).text
        await pilot.press("down")
        await pilot.pause(0.1)
        assert "SELECT COUNT(*) FROM customers" in app2.screen.query_one("#history-preview", TextArea).text
        app2.screen.query_one("#history-filter", Input).value = "analytics_db"
        await pilot.pause(0.1)
        assert "SELECT 42" in app2.screen.query_one("#history-preview", TextArea).text
        await pilot.click("#btn-history-load")  # Replace mode
        await pilot.pause(0.15)
        assert restored_query.current_sql() == "SELECT 42"

        # Insert mode inserts at cursor without wiping existing text
        editor = restored_query.query_one(".query-editor", TextArea)
        editor.load_text("-- note\n")
        editor.move_cursor((1, 0))
        await pilot.press("alt+h")
        await pilot.pause(0.2)
        await pilot.click("#btn-history-insert")
        await pilot.pause(0.15)
        assert restored_query.current_sql() == "-- note\nSELECT 42"

        # New Tab mode opens a new QueryTabPane with the selected SQL
        await pilot.press("alt+h")
        await pilot.pause(0.2)
        await pilot.click("#btn-history-new-tab")
        await pilot.pause(0.25)
        assert len(list(workspace.query(QueryTabPane))) == 2
        active_pane = workspace.get_pane(workspace.active)
        assert isinstance(active_pane, QueryTabPane)
        assert active_pane.current_sql() == "SELECT 42"

        # Alt+Up recalls history directly in the editor
        workspace.active = restored_query.pane_id
        restored_query.focus_primary()
        await pilot.pause(0.05)
        restored_query.query_one(".query-editor", TextArea).load_text("")
        await pilot.press("alt+up")
        await pilot.pause(0.1)
        assert restored_query.current_sql() == "SELECT 42"


async def test_quick_jump_disconnect_and_delete_connection(tmp_path: Path) -> None:
    db_path = ensure_demo_db(tmp_path / "demo.db")
    cfg_path = tmp_path / "connections.json"
    secrets = FakeSecretStore()
    store = ConnectionStore(cfg_path, secrets=secrets)
    demo = ConnectionProfile(id="demo1", name="demo", dialect="sqlite", file_path=str(db_path))
    store.upsert(demo)
    secrets.set_password("pg1", "secret")
    pg = ConnectionProfile(
        id="pg1",
        name="prod-pg",
        dialect="postgresql",
        host="db.local",
        database="app",
        username="alice",
        save_password=True,
    )
    store.upsert(pg)

    app = CarinaApp(store=store)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.3)

        # Quick jump via Ctrl+K opens orders table
        await pilot.press("ctrl+k")
        await pilot.pause(0.2)
        assert isinstance(app.screen, QuickJumpModal)
        app.screen.query_one("#jump-filter", Input).value = "orders"
        await pilot.pause(0.1)
        await pilot.press("enter")
        await pilot.pause(0.3)
        table_pane = app.query_one(TableTabPane)
        assert table_pane.table_name == "orders"

        # Disconnect closes demo's tabs and removes driver
        await app.disconnect_connection("demo1")
        await pilot.pause(0.2)
        assert "demo1" not in app.drivers
        assert list(app.query(TableTabPane)) == []

        # Delete pg1 via confirmation modal removes profile and keyring secret
        app.request_delete_connection("pg1")
        await pilot.pause(0.2)
        assert isinstance(app.screen, ConfirmSqlModal)
        await pilot.click("#btn-confirm-ok")
        await pilot.pause(0.2)
        assert "pg1" not in app.profiles
        assert "pg1" not in secrets.data
        assert [p.id for p in store.load()] == ["demo1"]


async def test_resizable_sidebar_and_query_editor_persist_in_workspace(tmp_path: Path) -> None:
    db_path = ensure_demo_db(tmp_path / "demo.db")
    store = ConnectionStore(tmp_path / "connections.json", secrets=FakeSecretStore())
    store.upsert(ConnectionProfile(id="d1", name="demo", dialect="sqlite", file_path=str(db_path)))

    app1 = CarinaApp(store=store)
    async with app1.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.3)
        await app1.open_query_tab("d1", initial_sql="SELECT 1")
        await pilot.pause(0.2)
        q_pane = app1.query_one("#workspace-tabs", TabbedContent).query_one(QueryTabPane)

        # Keyboard resize: sidebar +4 cols, editor +10%
        await pilot.press("alt+right", "alt+right")
        await pilot.pause(0.1)
        assert app1._sidebar_width == 34

        await pilot.press("ctrl+down", "ctrl+down")
        await pilot.pause(0.1)
        assert q_pane._editor_percent == 50

        # Mouse drag simulation via PaneSplitter callbacks
        sidebar_splitter = app1.query_one("#sidebar-splitter", PaneSplitter)
        sidebar_splitter._on_drag(4)
        sidebar_splitter._on_drag_end()  # type: ignore[misc]
        await pilot.pause(0.1)
        assert app1._sidebar_width == 38

        editor_splitter = q_pane.query_one(".editor-splitter", PaneSplitter)
        editor_splitter._on_drag(3)
        editor_splitter._on_drag_end()  # type: ignore[misc]
        await pilot.pause(0.1)
        assert q_pane._editor_percent > 50
        saved_pct = q_pane._editor_percent

        # Toggling sidebar hides splitter too
        await pilot.press("ctrl+b")
        await pilot.pause(0.1)
        assert sidebar_splitter.has_class("hidden")
        await pilot.press("ctrl+b")
        await pilot.pause(0.1)
        assert not sidebar_splitter.has_class("hidden")

    # Restart restores sidebar_width and query_editor_percent from workspace.json
    app2 = CarinaApp(store=store)
    async with app2.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.4)
        assert app2._sidebar_width == 38
        assert app2._query_editor_percent == saved_pct
        q_pane2 = app2.query_one("#workspace-tabs", TabbedContent).query_one(QueryTabPane)
        assert q_pane2._editor_percent == saved_pct


async def test_about_modal_keybinding_and_welcome_button(tmp_path: Path) -> None:
    store = ConnectionStore(tmp_path / "connections.json", FakeSecretStore())
    app = CarinaApp(store=store)
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.2)

        await pilot.press("f1")
        await pilot.pause(0.1)
        assert isinstance(app.screen, AboutModal)
        body_text = "\n".join(str(w.render()) for w in app.screen.query(Static))
        assert "Copyright (C)" in body_text
        assert "GPL-3.0-or-later" in body_text
        assert "NO WARRANTY" in body_text

        await pilot.click("#btn-about-close")
        await pilot.pause(0.1)
        assert not isinstance(app.screen, AboutModal)

        await pilot.click("#btn-welcome-about")
        await pilot.pause(0.1)
        assert isinstance(app.screen, AboutModal)

        await pilot.press("escape")
        await pilot.pause(0.1)
        assert not isinstance(app.screen, AboutModal)


async def test_command_palette_context_guard_and_input_execution(tmp_path: Path) -> None:
    app, _ = make_demo_app(tmp_path)
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.25)

        # Ctrl+P opens CarinaSQL CommandPaletteModal (not Textual default)
        await pilot.press("ctrl+p")
        await pilot.pause(0.15)
        assert isinstance(app.screen, CommandPaletteModal)

        # Stacking guard: Ctrl+P while a modal is open does not push a second palette
        stack_len = len(app.screen_stack)
        await pilot.press("ctrl+p")
        await pilot.pause(0.1)
        assert len(app.screen_stack) == stack_len
        await pilot.press("escape")
        await pilot.pause(0.1)

        # Open table tab and focus WHERE filter input; invoke command from palette
        conn_id = next(iter(app.drivers.keys()))
        await app.open_table_tab(conn_id, "main", "orders", "table")
        await pilot.pause(0.3)
        table_pane = app.query_one(TableTabPane)
        await pilot.press("slash")
        assert app.focused is table_pane.query_one(".filter-input", Input)

        await pilot.press("ctrl+p")
        await pilot.pause(0.15)
        assert isinstance(app.screen, CommandPaletteModal)
        flt = app.screen.query_one("#palette-filter", Input)
        flt.value = "table indexes sub-tab"
        await pilot.pause(0.1)
        await pilot.press("enter")
        await pilot.pause(0.2)
        assert not isinstance(app.screen, CommandPaletteModal)
        subtabs = table_pane.query_one(".table-subtabs", TabbedContent)
        assert subtabs.active == f"{table_pane.pane_id}-tab-indexes"


async def test_welcome_recent_connections_and_startup_mru(tmp_path: Path) -> None:
    db1 = ensure_demo_db(tmp_path / "one.db")
    db2 = ensure_demo_db(tmp_path / "two.db")
    store = ConnectionStore(tmp_path / "connections.json", FakeSecretStore())
    p1 = ConnectionProfile(id="c1", name="first-db", dialect="sqlite", file_path=str(db1))
    p2 = ConnectionProfile(id="c2", name="second-db", dialect="sqlite", file_path=str(db2))
    store.upsert(p1)
    store.upsert(p2)

    from carinasql.state import WorkspaceState, WorkspaceStore

    ws_store = WorkspaceStore(tmp_path / "workspace.json")
    ws_store.save(WorkspaceState(recent_connection_ids=["c2", "c1"]))

    app = CarinaApp(store=store, workspace_store=ws_store)
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.35)
        # Startup auto-connect must preserve MRU order (c2 before c1)
        assert app._recent_connection_ids == ["c2", "c1"]
        btns = list(app.query("#welcome-recent-list .btn-recent-conn"))
        assert len(btns) == 2
        assert "second-db" in str(btns[0].label)
        assert "first-db" in str(btns[1].label)

        # Clicking a connected recent connection opens a new SQL tab on it
        await pilot.click(btns[0])
        await pilot.pause(0.25)
        tabs = app.query_one("#workspace-tabs", TabbedContent)
        active = tabs.get_pane(tabs.active)
        assert isinstance(active, QueryTabPane)
        assert active.connection_id == "c2"
