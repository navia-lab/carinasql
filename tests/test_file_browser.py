"""Tests for path autocomplete, PathInput cycling, FileBrowserModal, and Browse integration."""

from __future__ import annotations

from pathlib import Path

from textual.widgets import Checkbox, Input
from tui_helpers import FakeSecretStore, make_demo_app

from carinasql.config import ConnectionProfile, ConnectionStore
from carinasql.ui.app import CarinaApp
from carinasql.ui.modals import (
    ConnectionModal,
    CsvImportModal,
    ExportModal,
    FileBrowserModal,
    FilePathModal,
    PathInput,
    RunScriptModal,
    complete_filesystem_path,
)
from carinasql.ui.modals.files import _FilteredDirectoryTree


def test_complete_filesystem_path_edge_cases(tmp_path: Path, monkeypatch) -> None:
    sub = tmp_path / "alpha"
    sub.mkdir()
    (sub / "data.csv").write_text("a\n", encoding="utf-8")
    (tmp_path / "alpha_two.sql").write_text("SELECT 1;\n", encoding="utf-8")
    (tmp_path / ".secret").write_text("x", encoding="utf-8")
    broken_link = tmp_path / "broken_link"
    broken_link.symlink_to(tmp_path / "does_not_exist")

    # :memory: stays untouched
    assert complete_filesystem_path(":memory:", cwd=tmp_path) == (":memory:", [])
    # ~ expands to ~/
    assert complete_filesystem_path("~", cwd=tmp_path) == ("~/", ["~/"])

    # Trailing slash lists directory contents (hidden excluded by default)
    completed, candidates = complete_filesystem_path(f"{tmp_path}/", cwd=tmp_path)
    assert f"{tmp_path}/alpha/" in candidates
    assert f"{tmp_path}/alpha_two.sql" in candidates
    assert f"{tmp_path}/broken_link" in candidates
    assert f"{tmp_path}/.secret" not in candidates
    assert completed == f"{tmp_path}/"

    # Leading dot includes hidden entries
    completed_hidden, cands_hidden = complete_filesystem_path(f"{tmp_path}/.s", cwd=tmp_path)
    assert completed_hidden == f"{tmp_path}/.secret"
    assert cands_hidden == [f"{tmp_path}/.secret"]

    # Common prefix + multiple matches (directory sorted first)
    completed_multi, cands_multi = complete_filesystem_path(f"{tmp_path}/al", cwd=tmp_path)
    assert completed_multi == f"{tmp_path}/alpha"
    assert cands_multi == [f"{tmp_path}/alpha/", f"{tmp_path}/alpha_two.sql"]

    # Tilde prefix is preserved in results
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    (fake_home / ".ssh").mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    comp_tilde, cands_tilde = complete_filesystem_path("~/.s", cwd=tmp_path)
    assert comp_tilde == "~/.ssh/"
    assert cands_tilde == ["~/.ssh/"]


async def test_path_input_tab_cycling_and_focus_next(tmp_path: Path) -> None:
    (tmp_path / "report_a.sql").write_text("SELECT 1;", encoding="utf-8")
    (tmp_path / "report_b.sql").write_text("SELECT 2;", encoding="utf-8")
    app, _ = make_demo_app(tmp_path)
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.2)
        app.push_screen(FilePathModal("Open SQL", tmp_path / "report_", must_exist=True))
        await pilot.pause(0.15)
        inp = app.screen.query_one("#file-path-input", PathInput)
        assert app.focused is inp

        # First Tab enters cycling on multiple matches
        await pilot.press("tab")
        await pilot.pause(0.05)
        assert inp.value == str(tmp_path / "report_a.sql")

        await pilot.press("tab")
        await pilot.pause(0.05)
        assert inp.value == str(tmp_path / "report_b.sql")

        # Shift+Tab cycles backward
        await pilot.press("shift+tab")
        await pilot.pause(0.05)
        assert inp.value == str(tmp_path / "report_a.sql")

        # Escape clears cycling without dismissing FilePathModal
        await pilot.press("escape")
        await pilot.pause(0.05)
        assert isinstance(app.screen, FilePathModal)

        # No new completion moves focus to next widget
        inp.value = ":memory:"
        await pilot.press("tab")
        await pilot.pause(0.05)
        assert app.focused is not inp


async def test_file_browser_modal_open_save_hidden_and_ascii_icons(tmp_path: Path) -> None:
    (tmp_path / "visible.sql").write_text("SELECT 1;", encoding="utf-8")
    (tmp_path / ".hidden.sql").write_text("SELECT 2;", encoding="utf-8")
    store = ConnectionStore(tmp_path / "connections.json", FakeSecretStore())
    app = CarinaApp(store=store)
    results: list[Path | None] = []

    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.2)
        app.push_screen(
            FileBrowserModal(initial_path=tmp_path / "missing_dir" / "new.sql", mode="save"),
            results.append,
        )
        await pilot.pause(0.2)
        assert isinstance(app.screen, FileBrowserModal)
        tree = app.screen.query_one("#fb-tree", _FilteredDirectoryTree)
        assert tree.ICON_NODE_EXPANDED == "v "
        assert tree.ICON_NODE == "> "
        assert tree.ICON_FILE == "  "
        assert tree.show_root is False
        assert app.screen.query_one("#fb-save-name", Input).value == "new.sql"

        # Toggle Hidden updates DirectoryTree filter flag
        cb = app.screen.query_one("#fb-show-hidden", Checkbox)
        cb.value = True
        await pilot.pause(0.1)
        assert tree.show_hidden is True

        # Up navigates to parent directory
        await pilot.click("#btn-fb-up")
        await pilot.pause(0.1)
        assert tree.path == tmp_path.parent

        # Navigate back via save button using existing directory
        await pilot.click("#btn-fb-ok")
        await pilot.pause(0.1)
        assert results[-1] == tmp_path.parent / "new.sql"


async def test_browse_buttons_present_across_all_file_modals(tmp_path: Path) -> None:
    app, _ = make_demo_app(tmp_path)
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.2)
        driver = next(iter(app.drivers.values()))

        modals = [
            FilePathModal("Open", tmp_path / "a.sql", must_exist=True),
            ExportModal(default_stem="orders", default_table="orders"),
            RunScriptModal(tmp_path / "script.sql"),
            CsvImportModal(driver=driver, schema="main", table="orders", columns=[]),
            ConnectionModal(
                ConnectionProfile(
                    name="pg",
                    dialect="postgresql",
                    host="localhost",
                    ssh_enabled=True,
                    ssh_host="bastion",
                )
            ),
        ]
        expected_btns = [
            "#btn-file-browse",
            "#btn-export-browse",
            "#btn-script-browse",
            "#btn-csv-browse",
            "#btn-conn-ssh-key-browse",
        ]
        for modal, btn_sel in zip(modals, expected_btns, strict=True):
            app.push_screen(modal)
            await pilot.pause(0.1)
            btn = app.screen.query_one(btn_sel)
            btn.scroll_visible(animate=False)
            await pilot.pause(0.05)
            await pilot.click(btn_sel)
            await pilot.pause(0.15)
            assert isinstance(app.screen, FileBrowserModal)
            await pilot.click("#btn-fb-cancel")
            await pilot.pause(0.1)
            await pilot.press("escape")
            await pilot.pause(0.1)
