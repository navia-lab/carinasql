"""Textual Pilot tests for table tab editing, staging, filtering, and FK navigation."""

from __future__ import annotations

from pathlib import Path

from textual.widgets import Button, DataTable, Input, OptionList, TabbedContent, TextArea
from tui_helpers import make_demo_app, open_table_and_wait, wait_modal, wait_until

from carinasql.ui.modals import CellDetailModal, ConfirmSqlModal, EditCellModal, InsertRowModal
from carinasql.ui.tabs.table_tab import TableTabPane


async def test_inline_cell_edit_persists_to_sqlite(tmp_path: Path) -> None:
    app, _ = make_demo_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await wait_until(pilot, lambda: bool(app.drivers))
        conn_id = next(iter(app.drivers.keys()))
        pane = await open_table_and_wait(app, pilot, conn_id, "main", "customers", "table")

        grid = pane.query_one(".data-grid", DataTable)
        grid.move_cursor(row=0, column=1)
        await pilot.pause(0.05)

        pane.open_edit_selected_cell()
        await wait_modal(app, pilot, EditCellModal)
        assert str(app.screen.query_one("#btn-edit-apply", Button).label) == "Stage"

        edit_input = app.screen.query_one("#edit-cell-input", Input)
        edit_input.value = "An Updated"
        await pilot.click("#btn-edit-apply")
        await wait_until(pilot, lambda: pane.has_staged_changes())

        # Edit is staged in memory; database stays unchanged until Save is confirmed
        assert not pane.query_one(".staged-bar").has_class("hidden")
        check_before = app.drivers[conn_id].execute_query("SELECT name FROM customers WHERE id = 1")
        assert check_before.rows == [("An Nguyen",)]

        await pilot.press("ctrl+s")
        await wait_modal(app, pilot, ConfirmSqlModal)
        preview = str(app.screen.query_one(".modal-preview").render())
        assert 'UPDATE "main"."customers"' in preview
        assert "An Updated" in preview
        await pilot.click("#btn-confirm-ok")
        await wait_until(pilot, lambda: not pane.has_staged_changes())

        assert pane.query_one(".staged-bar").has_class("hidden")
        check = app.drivers[conn_id].execute_query("SELECT name FROM customers WHERE id = 1")
        assert check.rows == [("An Updated",)]


async def test_insert_view_copy_and_page_size(tmp_path: Path) -> None:
    app, _ = make_demo_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await wait_until(pilot, lambda: bool(app.drivers))
        conn_id = next(iter(app.drivers.keys()))
        table_pane = await open_table_and_wait(app, pilot, conn_id, "main", "customers", "table")
        assert table_pane.page_size == 100

        # Cycle page size with 'p'
        await pilot.press("p")
        await wait_until(pilot, lambda: table_pane.page_size == 250)

        # View cell with 'v'
        await pilot.press("v")
        await wait_modal(app, pilot, CellDetailModal)
        await pilot.press("escape")
        await wait_until(pilot, lambda: not isinstance(app.screen, CellDetailModal))

        # View JSON cell directly (must not raise LanguageDoesNotExist)
        app.push_screen(CellDetailModal("payload", '{"a": 1, "b": [2, 3]}'))
        await wait_modal(app, pilot, CellDetailModal)
        assert '"a": 1' in app.screen.query_one("#cell-detail-text", TextArea).text
        await pilot.press("escape")
        await wait_until(pilot, lambda: not isinstance(app.screen, CellDetailModal))

        # Copy cell with 'y'
        await pilot.press("y")
        await wait_until(pilot, lambda: app.clipboard == "1")

        # Insert row with 'i'
        await pilot.press("i")
        await wait_modal(app, pilot, InsertRowModal)
        # Skip col 0 (id PK), fill name, email, country, created_at
        app.screen.query_one("#ins-col-1", Input).value = "New Customer"
        app.screen.query_one("#ins-col-2", Input).value = "new.customer@example.com"
        app.screen.query_one("#ins-col-3", Input).value = "JP"
        app.screen.query_one("#ins-col-4", Input).value = "2026-07-01"
        await pilot.pause(0.1)
        await pilot.click("#btn-ins-ok")
        await wait_until(pilot, lambda: table_pane.total_rows == 11)


async def test_table_filter_autocomplete(tmp_path: Path) -> None:
    app, _ = make_demo_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await wait_until(pilot, lambda: bool(app.drivers))
        conn_id = next(iter(app.drivers.keys()))
        table_pane = await open_table_and_wait(app, pilot, conn_id, "main", "customers", "table")

        inp = table_pane.query_one(".filter-input", Input)
        popup = table_pane.query_one(".filter-autocomplete", OptionList)

        await pilot.press("slash")
        assert app.focused is inp

        # Tab opens popup with columns; Tab/Shift+Tab cycle; Enter accepts without submitting
        await pilot.press("tab")
        await wait_until(pilot, lambda: popup.display is True)
        assert popup.highlighted == 0
        await pilot.press("tab")
        await wait_until(pilot, lambda: popup.highlighted == 1)
        await pilot.press("shift+tab")
        await wait_until(pilot, lambda: popup.highlighted == 0)

        await pilot.press("enter")
        await wait_until(pilot, lambda: popup.display is False)
        assert app.focused is inp
        assert inp.value == "country"
        assert table_pane.where_clause == ""

        # Typing inside quotes suppresses popup; Enter applies filter and returns to grid
        await pilot.press(*list(" = 'VN'"))
        await pilot.pause(0.05)
        assert popup.display is False
        await pilot.press("enter")
        await wait_until(pilot, lambda: table_pane.where_clause == "country = 'VN'")
        await wait_until(pilot, lambda: table_pane.total_rows == 5)
        assert app.focused is table_pane.query_one(".data-grid", DataTable)


async def test_staged_batch_edits_deletes_revert_and_rollback(tmp_path: Path) -> None:
    app, _ = make_demo_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await wait_until(pilot, lambda: bool(app.drivers))
        conn_id = next(iter(app.drivers.keys()))
        # Insert an unreferenced customer row so DELETE is not blocked by FK RESTRICT
        app.drivers[conn_id].insert_row(
            "main",
            "customers",
            {
                "name": "Temp Row",
                "email": "temp.row@example.com",
                "country": "VN",
                "created_at": "2026-07-10",
            },
        )
        pane = await open_table_and_wait(app, pilot, conn_id, "main", "customers", "table")

        grid = pane.query_one(".data-grid", DataTable)
        staged_bar = pane.query_one(".staged-bar")
        assert staged_bar.has_class("hidden")

        # Stage 2 column edits on row 0 + 1 row delete on row 10, then revert with 'u'
        grid.move_cursor(row=0, column=1)
        pane.open_edit_selected_cell()
        await wait_modal(app, pilot, EditCellModal)
        app.screen.query_one("#edit-cell-input", Input).value = "An Batch"
        await pilot.click("#btn-edit-apply")
        await wait_until(pilot, lambda: not isinstance(app.screen, EditCellModal))

        grid.move_cursor(row=0, column=3)
        pane.open_edit_selected_cell()
        await wait_modal(app, pilot, EditCellModal)
        app.screen.query_one("#edit-cell-input", Input).value = "SG"
        await pilot.click("#btn-edit-apply")
        await wait_until(pilot, lambda: not isinstance(app.screen, EditCellModal))

        grid.move_cursor(row=10, column=0)
        await pilot.press("d")
        await wait_until(pilot, lambda: not staged_bar.has_class("hidden"))
        assert "2 cell edit(s), 1 row delete(s)" in str(pane.query_one(".staged-info").render())
        assert str(grid.get_cell_at((0, 1))).startswith("* ")
        assert str(grid.get_cell_at((10, 0))).startswith("- ")

        await pilot.press("u")
        await wait_until(pilot, lambda: not pane.has_staged_changes())
        assert staged_bar.has_class("hidden")
        assert str(grid.get_cell_at((0, 1))) == "An Nguyen"
        assert str(grid.get_cell_at((10, 0))) == "11"

        # Re-stage 2 edits on row 0 + delete on row 10, verify combined preview and commit
        grid.move_cursor(row=0, column=1)
        pane.open_edit_selected_cell()
        await wait_modal(app, pilot, EditCellModal)
        app.screen.query_one("#edit-cell-input", Input).value = "An Batch"
        await pilot.click("#btn-edit-apply")
        await wait_until(pilot, lambda: not isinstance(app.screen, EditCellModal))

        grid.move_cursor(row=0, column=3)
        pane.open_edit_selected_cell()
        await wait_modal(app, pilot, EditCellModal)
        app.screen.query_one("#edit-cell-input", Input).value = "SG"
        await pilot.click("#btn-edit-apply")
        await wait_until(pilot, lambda: not isinstance(app.screen, EditCellModal))

        grid.move_cursor(row=10, column=0)
        await pilot.press("d")
        await wait_until(pilot, lambda: "1 row delete(s)" in str(pane.query_one(".staged-info").render()))

        await pilot.press("ctrl+s")
        await wait_modal(app, pilot, ConfirmSqlModal)
        preview = str(app.screen.query_one(".modal-preview").render())
        assert preview.count("UPDATE ") == 1
        assert '"name" = \'An Batch\', "country" = \'SG\'' in preview
        assert 'DELETE FROM "main"."customers" WHERE "id" = 11;' in preview
        await pilot.click("#btn-confirm-ok")
        await wait_until(pilot, lambda: not pane.has_staged_changes() and pane.total_rows == 10)

        assert app.drivers[conn_id].execute_query(
            "SELECT name, country FROM customers WHERE id = 1"
        ).rows == [("An Batch", "SG")]

        # Failing batch (UNIQUE email collision on row 1) rolls back row 0 and retains staged state
        grid.move_cursor(row=0, column=1)
        pane.open_edit_selected_cell()
        await wait_modal(app, pilot, EditCellModal)
        app.screen.query_one("#edit-cell-input", Input).value = "ShouldRollback"
        await pilot.click("#btn-edit-apply")
        await wait_until(pilot, lambda: not isinstance(app.screen, EditCellModal))

        grid.move_cursor(row=1, column=2)
        pane.open_edit_selected_cell()
        await wait_modal(app, pilot, EditCellModal)
        app.screen.query_one("#edit-cell-input", Input).value = "an.nguyen@example.com"
        await pilot.click("#btn-edit-apply")
        await wait_until(pilot, lambda: not isinstance(app.screen, EditCellModal))

        await pilot.press("ctrl+s")
        await wait_modal(app, pilot, ConfirmSqlModal)
        await pilot.click("#btn-confirm-ok")
        await wait_until(pilot, lambda: not isinstance(app.screen, ConfirmSqlModal))

        assert pane.has_staged_changes() is True
        assert app.drivers[conn_id].execute_query(
            "SELECT name FROM customers WHERE id = 1"
        ).rows == [("An Batch",)]

        # Closing tab with staged changes asks confirmation
        await pilot.press("ctrl+w")
        await wait_modal(app, pilot, ConfirmSqlModal)
        await pilot.click("#btn-confirm-cancel")
        await wait_until(pilot, lambda: not isinstance(app.screen, ConfirmSqlModal))
        assert len(list(app.query(TableTabPane))) == 1


async def test_duplicate_row_prefills_non_pk_and_inserts(tmp_path: Path) -> None:
    app, _ = make_demo_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await wait_until(pilot, lambda: bool(app.drivers))
        conn_id = next(iter(app.drivers.keys()))
        pane = await open_table_and_wait(app, pilot, conn_id, "main", "orders", "table")

        grid = pane.query_one(".data-grid", DataTable)
        grid.move_cursor(row=0, column=0)
        await pilot.pause(0.05)

        await pilot.press("ctrl+d")
        await wait_modal(app, pilot, InsertRowModal)
        # col 0 is PK id (left blank); cols 1..5 are pre-filled
        assert app.screen.query_one("#ins-col-0", Input).value == ""
        assert app.screen.query_one("#ins-col-1", Input).value == "1"
        assert app.screen.query_one("#ins-col-2", Input).value == "paid"
        assert app.screen.query_one("#ins-col-3", Input).value == "168.0"
        assert app.screen.query_one("#ins-col-4", Input).value == "Leave at front desk"
        assert app.screen.query_one("#ins-col-5", Input).value == "2026-04-10"

        await pilot.click("#btn-ins-ok")
        await wait_until(pilot, lambda: pane.total_rows == 16)


async def test_fk_navigation_opens_and_reuses_filtered_target_table(tmp_path: Path) -> None:
    app, _ = make_demo_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await wait_until(pilot, lambda: bool(app.drivers))
        conn_id = next(iter(app.drivers.keys()))
        orders_pane = await open_table_and_wait(app, pilot, conn_id, "main", "orders", "table")

        workspace = app.query_one("#workspace-tabs", TabbedContent)
        orders_grid = orders_pane.query_one(".data-grid", DataTable)

        # Follow orders.customer_id = 1 -> opens customers filtered to "id" = 1
        orders_grid.move_cursor(row=0, column=1)
        await pilot.pause(0.05)
        await pilot.press("g")
        await wait_until(
            pilot,
            lambda: len(list(workspace.query(TableTabPane))) == 2,
        )

        tbl_panes = {p.table_name: p for p in workspace.query(TableTabPane)}
        assert set(tbl_panes.keys()) == {"orders", "customers"}
        customers_pane = tbl_panes["customers"]
        await wait_until(
            pilot,
            lambda: workspace.active == customers_pane.pane_id
            and customers_pane.where_clause == '"id" = 1'
            and customers_pane.total_rows == 1,
        )

        # Switch back to orders, follow customer_id = 2 -> reuses existing customers tab
        workspace.active = orders_pane.pane_id
        await pilot.pause(0.05)
        orders_grid.focus()
        orders_grid.move_cursor(row=1, column=1)
        await pilot.pause(0.05)
        await pilot.press("g")
        await wait_until(
            pilot,
            lambda: workspace.active == customers_pane.pane_id
            and customers_pane.where_clause == '"id" = 2'
            and customers_pane.total_rows == 1,
        )
        assert len(list(workspace.query(TableTabPane))) == 2

        # Pressing 'g' on non-FK column keeps active tab on orders without crashing
        workspace.active = orders_pane.pane_id
        await pilot.pause(0.05)
        orders_grid.focus()
        orders_grid.move_cursor(row=0, column=2)
        await pilot.pause(0.05)
        await pilot.press("g")
        await pilot.pause(0.1)
        assert workspace.active == orders_pane.pane_id


async def test_table_markup_safety_discard_refresh_binary_block_and_non_nullable_null(
    tmp_path: Path,
) -> None:
    app, _ = make_demo_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await wait_until(pilot, lambda: bool(app.drivers))
        conn_id = next(iter(app.drivers.keys()))
        drv = app.drivers[conn_id]
        drv.execute_ddl(
            'CREATE TABLE "main"."[tag]tbl" ('
            '"id" INTEGER PRIMARY KEY, '
            '"[col]" TEXT NOT NULL, '
            '"blob_c" BLOB'
            ")"
        )
        drv.execute_ddl(
            'INSERT INTO "main"."[tag]tbl" ("id", "[col]", "blob_c") VALUES (1, \'[/]\', X\'dead\')'
        )
        await app.refresh_sidebar()

        pane = await open_table_and_wait(app, pilot, conn_id, "main", "[tag]tbl", "table")
        grid = pane.query_one(".data-grid", DataTable)
        assert app.focused is grid
        assert str(grid.get_cell_at((0, 1))) == "[/]"

        # Inline edit on binary BLOB cell is blocked
        grid.move_cursor(row=0, column=2)
        await pilot.pause(0.05)
        pane.open_edit_selected_cell()
        await pilot.pause(0.1)
        assert not isinstance(app.screen, EditCellModal)

        # EditCellModal with nullable=False and current_value=None leaves input enabled
        app.push_screen(
            EditCellModal(
                dialect="sqlite",
                schema="main",
                table="[tag]tbl",
                column="[col]",
                data_type="TEXT",
                nullable=False,
                current_value=None,
                pk_values={"id": 1},
            )
        )
        await wait_modal(app, pilot, EditCellModal)
        assert app.screen.query_one("#edit-cell-input", Input).disabled is False
        app.pop_screen()

        # Stage edit + delete, then discard via _guard_staged and confirm prefixes clear
        grid.move_cursor(row=0, column=1)
        await pilot.pause(0.05)
        pane.open_edit_selected_cell()
        await wait_modal(app, pilot, EditCellModal)
        app.screen.query_one("#edit-cell-input", Input).value = "Edited"
        await pilot.click("#btn-edit-apply")
        await wait_until(pilot, lambda: not isinstance(app.screen, EditCellModal))
        assert app.focused is grid
        assert str(grid.get_cell_at((0, 1))).startswith("* ")

        grid.move_cursor(row=0, column=0)
        await pilot.press("d")
        await wait_until(pilot, lambda: str(grid.get_cell_at((0, 0))).startswith("- "))

        async def _noop() -> None:
            return None

        pane._guard_staged(_noop)
        await wait_modal(app, pilot, ConfirmSqlModal)
        await pilot.click("#btn-confirm-ok")
        await wait_until(pilot, lambda: not pane.has_staged_changes())
        assert str(grid.get_cell_at((0, 0))) == "1"
        assert str(grid.get_cell_at((0, 1))) == "[/]"


async def test_null_styling_quick_null_cell_detail_edit_and_json_editor(tmp_path: Path) -> None:
    app, _ = make_demo_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await wait_until(pilot, lambda: bool(app.drivers))
        conn_id = next(iter(app.drivers.keys()))
        drv = app.drivers[conn_id]
        drv.execute_ddl(
            'CREATE TABLE "main"."docs" ('
            '"id" INTEGER PRIMARY KEY, '
            '"title" TEXT NOT NULL, '
            '"payload" JSON, '
            '"note" TEXT'
            ")"
        )
        drv.execute_ddl(
            'INSERT INTO "main"."docs" ("id", "title", "payload", "note") '
            'VALUES (1, \'alpha\', \'{"k":1}\', NULL), (2, \'beta\', \'[]\', \'NULL\')'
        )
        await app.refresh_sidebar()

        pane = await open_table_and_wait(app, pilot, conn_id, "main", "docs", "table")
        grid = pane.query_one(".data-grid", DataTable)

        # SQL NULL has italic muted style; literal string "NULL" does not
        null_cell = grid.get_cell_at((0, 3))
        literal_null_cell = grid.get_cell_at((1, 3))
        assert str(null_cell) == "NULL"
        assert str(literal_null_cell) == "NULL"
        assert "italic" in str(null_cell.style)
        assert "italic" not in str(literal_null_cell.style)

        # Quick Set-NULL 'n' rejected on NOT NULL column, works on nullable column
        grid.move_cursor(row=0, column=1)
        await pilot.press("n")
        await pilot.pause(0.1)
        assert not pane.has_staged_changes()

        grid.move_cursor(row=1, column=3)
        await pilot.press("n")
        await wait_until(pilot, lambda: pane.has_staged_changes())
        assert pane._effective_cell_value(1, "note") is None
        await pilot.press("u")
        await wait_until(pilot, lambda: not pane.has_staged_changes())

        # CellDetailModal highlights JSON and Edit button jumps to EditCellModal
        grid.move_cursor(row=0, column=2)
        await pilot.press("v")
        await wait_modal(app, pilot, CellDetailModal)
        detail_ta = app.screen.query_one("#cell-detail-text", TextArea)
        assert detail_ta.language == "json"
        await pilot.click("#btn-cell-edit")
        await wait_modal(app, pilot, EditCellModal)
        edit_ta = app.screen.query_one("#edit-cell-textarea", TextArea)
        assert not edit_ta.has_class("hidden")
        assert edit_ta.language == "json"
        assert '"k": 1' in edit_ta.text

        # Invalid JSON on JSON column blocks staging
        edit_ta.load_text("{bad json")
        await pilot.pause(0.1)
        await pilot.click("#btn-edit-apply")
        await pilot.pause(0.1)
        assert isinstance(app.screen, EditCellModal)
        assert "Invalid JSON" in str(app.screen.query_one("#edit-cell-status").render())

        # Valid minified JSON formats and stages via Ctrl+S
        edit_ta.load_text('{"k":2,"ok":true}')
        await pilot.pause(0.05)
        await pilot.click("#btn-edit-format-json")
        await pilot.pause(0.1)
        assert '"k": 2' in edit_ta.text
        await pilot.press("ctrl+s")
        await wait_until(pilot, lambda: not isinstance(app.screen, EditCellModal))
        assert pane.has_staged_changes()


async def test_insert_row_null_toggle_multiline_and_fk_lookup(tmp_path: Path) -> None:
    from carinasql.ui.modals import FkLookupModal

    app, _ = make_demo_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await wait_until(pilot, lambda: bool(app.drivers))
        conn_id = next(iter(app.drivers.keys()))
        pane = await open_table_and_wait(app, pilot, conn_id, "main", "orders", "table")

        await pilot.press("i")
        await wait_modal(app, pilot, InsertRowModal)

        # FK lookup button on customer_id (col 1) picks customer row
        await pilot.click("#ins-fk-1")
        await wait_modal(app, pilot, FkLookupModal)
        await wait_until(
            pilot, lambda: app.screen.query_one("#fk-lookup-list", OptionList).option_count == 10
        )
        app.screen.query_one("#fk-lookup-filter", Input).value = "Binh Tran"
        await pilot.pause(0.1)
        await pilot.press("enter")
        await wait_modal(app, pilot, InsertRowModal)
        assert app.screen.query_one("#ins-col-1", Input).value == "2"

        # Fill required fields; uncheck NULL on notes (col 4) with empty string -> inserts ''
        app.screen.query_one("#ins-col-2", Input).value = "paid"
        app.screen.query_one("#ins-col-3", Input).value = "55.0"
        app.screen.query_one("#ins-null-4").value = False
        app.screen.query_one("#ins-col-5", Input).value = "2026-12-20"
        await pilot.pause(0.05)

        # Toggle multiline on notes field and back
        app.screen.query_one("#ins-ml-4").scroll_visible(animate=False)
        await pilot.pause(0.1)
        await pilot.click("#ins-ml-4")
        await pilot.pause(0.15)
        assert isinstance(app.screen.query_one("#ins-col-4"), TextArea)
        await pilot.click("#ins-ml-4")
        await pilot.pause(0.15)
        assert isinstance(app.screen.query_one("#ins-col-4"), Input)

        await pilot.click("#btn-ins-ok")
        await wait_until(pilot, lambda: pane.total_rows == 16)
        row = app.drivers[conn_id].execute_query(
            "SELECT customer_id, notes FROM orders WHERE ordered_at = '2026-12-20'"
        ).rows
        assert row == [(2, "")]

        # SQLite PK column omits #ins-null-0 checkbox
        await pilot.press("i")
        await wait_modal(app, pilot, InsertRowModal)
        assert len(app.screen.query("#ins-null-0")) == 0
        await pilot.press("escape")
        await wait_until(pilot, lambda: not isinstance(app.screen, InsertRowModal))


async def test_audit_regressions_json_dict_pk_null_subtabs_and_fk_skip_null(
    tmp_path: Path,
) -> None:
    from carinasql.db import ColumnInfo, ForeignKeyInfo
    from carinasql.ui.helpers import format_full_cell, raw_cell_text
    from carinasql.ui.modals import FkLookupModal

    # 1. PostgreSQL dict/list JSON values serialize cleanly (not Python repr)
    pg_doc = {"active": True, "missing": None, "tags": ["a", "b"]}
    assert raw_cell_text(pg_doc) == '{"active": true, "missing": null, "tags": ["a", "b"]}'
    disp, lang = format_full_cell(pg_doc)
    assert lang == "json"
    assert '"active": true' in disp and '"missing": null' in disp

    app, _ = make_demo_app(tmp_path)
    async with app.run_test(size=(120, 40)) as pilot:
        await wait_until(pilot, lambda: bool(app.drivers))
        conn_id = next(iter(app.drivers.keys()))
        drv = app.drivers[conn_id]

        # CellDetailModal shows formatted JSON for dict values
        app.push_screen(CellDetailModal("payload", pg_doc))
        await wait_modal(app, pilot, CellDetailModal)
        detail_ta = app.screen.query_one("#cell-detail-text", TextArea)
        assert detail_ta.language == "json"
        assert '"missing": null' in detail_ta.text
        assert len(app.screen.query("#btn-cell-edit")) == 0
        app.pop_screen()

        # EditCellModal on non-JSON TEXT column edited to plain text clears error status
        app.push_screen(
            EditCellModal(
                dialect="sqlite",
                schema="main",
                table="docs",
                column="note",
                data_type="TEXT",
                nullable=True,
                current_value='{"a":1}',
                pk_values={"id": 1},
            )
        )
        await wait_modal(app, pilot, EditCellModal)
        ta = app.screen.query_one("#edit-cell-textarea", TextArea)
        ta.load_text("plain text now")
        await pilot.pause(0.1)
        status = app.screen.query_one("#edit-cell-status")
        assert not status.has_class("error")
        app.pop_screen()

        # EditCellModal toggling Multiline reveals Format JSON button
        app.push_screen(
            EditCellModal(
                dialect="sqlite",
                schema="main",
                table="docs",
                column="note",
                data_type="TEXT",
                nullable=True,
                current_value="short",
                pk_values={"id": 1},
            )
        )
        await wait_modal(app, pilot, EditCellModal)
        assert app.screen.query_one("#btn-edit-format-json").has_class("hidden")
        await pilot.click("#btn-edit-toggle-mode")
        await pilot.pause(0.1)
        assert not app.screen.query_one("#btn-edit-format-json").has_class("hidden")
        app.pop_screen()

        # InsertRowModal Duplicate Row serializes dict JSON value cleanly and focuses first enabled input
        app.push_screen(
            InsertRowModal(
                dialect="postgresql",
                schema="public",
                table="docs",
                columns=[
                    ColumnInfo("note", "TEXT", True, None, False),
                    ColumnInfo("payload", "JSONB", True, None, False),
                ],
                initial_values={"note": None, "payload": pg_doc},
            )
        )
        await wait_modal(app, pilot, InsertRowModal)
        assert '"missing": null' in app.screen.query_one("#ins-col-1", TextArea).text
        assert app.focused is app.screen.query_one("#ins-col-1")
        app.pop_screen()

        # When every preferred column starts NULL (disabled), focus falls back to #ins-null-0
        app.push_screen(
            InsertRowModal(
                dialect="postgresql",
                schema="public",
                table="docs",
                columns=[
                    ColumnInfo("note", "TEXT", True, None, False),
                    ColumnInfo("payload", "JSONB", True, None, False),
                ],
                initial_values={"note": None, "payload": None},
            )
        )
        await wait_modal(app, pilot, InsertRowModal)
        assert app.focused is app.screen.query_one("#ins-null-0")
        app.pop_screen()

        # Quick Set-NULL 'n' blocked on SQLite PK column and ignored on non-Data sub-tabs
        pane = await open_table_and_wait(app, pilot, conn_id, "main", "orders", "table")
        grid = pane.query_one(".data-grid", DataTable)
        grid.move_cursor(row=0, column=0)  # id PK
        await pilot.press("n")
        await pilot.pause(0.1)
        assert not pane.has_staged_changes()

        grid.move_cursor(row=0, column=4)  # notes (nullable)
        pane.select_subtab(1)  # Columns tab
        await pilot.pause(0.1)
        await pilot.press("n")
        await pilot.pause(0.1)
        assert not pane.has_staged_changes()

        # FkLookupModal skips NULL referenced values and passes cached_total=0
        drv.execute_ddl('CREATE TABLE "main"."ref_p" ("code" TEXT UNIQUE, "label" TEXT)')
        drv.execute_ddl(
            'INSERT INTO "main"."ref_p" ("code", "label") VALUES (NULL, \'empty\'), (\'A\', \'alpha\')'
        )
        seen_cached: list[int | None] = []
        orig_fetch = drv.fetch_page

        def _spy_fetch(*args, **kwargs):
            seen_cached.append(args[7] if len(args) > 7 else kwargs.get("cached_total"))
            return orig_fetch(*args, **kwargs)

        drv.fetch_page = _spy_fetch  # type: ignore[method-assign]
        try:
            app.push_screen(
                FkLookupModal(
                    driver=drv,
                    schema="main",
                    fk=ForeignKeyInfo("p_code", "ref_p", "code", "", ""),
                )
            )
            await wait_modal(app, pilot, FkLookupModal)
            await wait_until(
                pilot, lambda: app.screen.query_one("#fk-lookup-list", OptionList).option_count == 1
            )
            assert seen_cached == [0]
            opt_text = str(app.screen.query_one("#fk-lookup-list", OptionList).get_option_at_index(0).prompt)
            assert "alpha" in opt_text and "empty" not in opt_text
        finally:
            drv.fetch_page = orig_fetch  # type: ignore[method-assign]


async def test_table_copy_row_reflects_staged_edits(tmp_path: Path) -> None:
    from carinasql.ui.modals import CopyRowModal

    app, _ = make_demo_app(tmp_path)
    async with app.run_test(size=(120, 36)) as pilot:
        await wait_until(pilot, lambda: bool(app.drivers))
        conn_id = next(iter(app.drivers.keys()))
        pane = await open_table_and_wait(app, pilot, conn_id, "main", "customers", "table")

        grid = pane.query_one(".data-grid", DataTable)
        grid.move_cursor(row=0, column=1)
        await pilot.pause(0.05)

        pane.open_edit_selected_cell()
        await wait_modal(app, pilot, EditCellModal)
        app.screen.query_one("#edit-cell-input", Input).value = "Staged Copy Name"
        await pilot.click("#btn-edit-apply")
        await wait_until(pilot, lambda: pane.has_staged_changes())

        grid.focus()
        await pilot.pause(0.05)
        await pilot.press("Y")
        await wait_modal(app, pilot, CopyRowModal)
        app.screen.query_one("#copy-row-filter", Input).value = "sql"
        await pilot.pause(0.05)
        await pilot.press("enter")
        await wait_until(
            pilot,
            lambda: "INSERT INTO" in app.clipboard and "Staged Copy Name" in app.clipboard,
        )
