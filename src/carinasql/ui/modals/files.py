# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""Reusable filesystem path completion input and DirectoryTree file browser modal."""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path
from typing import Literal

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.widgets import Button, Checkbox, DirectoryTree, Input, Label, Static

from carinasql.ui.modals.base import BaseModal

_MAX_SCAN_ENTRIES = 2000
_MAX_CANDIDATES = 50


def complete_filesystem_path(
    raw: str,
    *,
    cwd: Path | None = None,
    show_hidden: bool = False,
) -> tuple[str, list[str]]:
    """Return (completed_text, candidates) for a partial filesystem path."""
    stripped = raw.strip()
    if stripped == ":memory:":
        return (raw, [])
    if raw == "~":
        return ("~/", ["~/"])

    base_cwd = cwd if cwd is not None else Path.cwd()
    preserve_tilde = raw.startswith("~/")
    dir_part, base_part = os.path.split(raw)

    if dir_part:
        expanded_dir = Path(dir_part).expanduser()
        search_dir = expanded_dir if expanded_dir.is_absolute() else (base_cwd / expanded_dir)
    else:
        search_dir = base_cwd

    include_hidden = show_hidden or base_part.startswith(".")
    entries: list[tuple[bool, str]] = []
    try:
        with os.scandir(search_dir) as it:
            for scanned, entry in enumerate(it, 1):
                if scanned > _MAX_SCAN_ENTRIES:
                    break
                name = entry.name
                if not include_hidden and name.startswith("."):
                    continue
                entries.append((_is_dir_safe(entry), name))
    except OSError:
        return (raw, [])

    exact = [(is_dir, name) for is_dir, name in entries if name.startswith(base_part)]
    if exact:
        matched = exact
    elif base_part:
        needle = base_part.lower()
        matched = [(is_dir, name) for is_dir, name in entries if name.lower().startswith(needle)]
    else:
        matched = []

    if not matched:
        return (raw, [])

    matched.sort(key=lambda item: (not item[0], item[1].lower(), item[1]))
    matched = matched[:_MAX_CANDIDATES]

    prefix = ""
    if dir_part:
        if preserve_tilde:
            prefix = dir_part if dir_part.endswith(("/", os.sep)) else f"{dir_part}/"
        elif dir_part.endswith(os.sep):
            prefix = dir_part
        else:
            prefix = f"{dir_part}{os.sep}"

    candidates = [f"{prefix}{name}{os.sep if is_dir else ''}" for is_dir, name in matched]
    if len(candidates) == 1:
        return (candidates[0], candidates)

    common = os.path.commonprefix(candidates)
    completed = common if len(common) > len(raw) else raw
    return (completed, candidates)


def _is_dir_safe(entry: os.DirEntry[str]) -> bool:
    try:
        return entry.is_dir(follow_symlinks=True)
    except OSError:
        return False


class PathInput(Input):
    """Input widget supporting Tab/Shift+Tab filesystem path completion and cycling."""

    def __init__(
        self,
        value: str = "",
        *,
        placeholder: str = "",
        id: str | None = None,
        classes: str | None = None,
        disabled: bool = False,
    ) -> None:
        self._cycle_candidates: list[str] = []
        self._cycle_index: int = -1
        self._internal_update: bool = False
        super().__init__(
            value=value,
            placeholder=placeholder,
            id=id,
            classes=classes,
            disabled=disabled,
        )

    def _reset_cycle(self) -> None:
        self._cycle_candidates = []
        self._cycle_index = -1

    def _set_value_internal(self, new_value: str) -> None:
        self._internal_update = True
        try:
            self.value = new_value
            self.cursor_position = len(new_value)
        finally:
            self._internal_update = False

    def watch_value(self, value: str) -> None:
        if not self._internal_update:
            self._reset_cycle()

    def check_consume_key(self, key: str, character: str | None = None) -> bool:
        if key == "tab":
            return True
        if self._cycle_candidates and key in ("shift+tab", "escape"):
            return True
        return super().check_consume_key(key, character)

    async def _on_key(self, event: events.Key) -> None:
        key = event.key
        if key == "escape" and self._cycle_candidates:
            self._reset_cycle()
            event.stop()
            event.prevent_default()
            return

        if key == "tab":
            event.stop()
            event.prevent_default()
            if self._cycle_candidates:
                self._cycle_index = (self._cycle_index + 1) % len(self._cycle_candidates)
                self._set_value_internal(self._cycle_candidates[self._cycle_index])
                return
            current = self.value
            stripped = current.strip()
            if not stripped or stripped == ":memory:":
                self.screen.focus_next()
                return
            completed, candidates = complete_filesystem_path(current)
            if not candidates or (len(candidates) == 1 and candidates[0] == current):
                self.screen.focus_next()
                return
            if len(candidates) == 1:
                self._set_value_internal(candidates[0])
                return
            if completed != current:
                self._cycle_candidates = candidates
                self._cycle_index = -1
                self._set_value_internal(completed)
                return
            self._cycle_candidates = candidates
            self._cycle_index = 0
            self._set_value_internal(candidates[0])
            return

        if key == "shift+tab" and self._cycle_candidates:
            event.stop()
            event.prevent_default()
            self._cycle_index = (self._cycle_index - 1) % len(self._cycle_candidates)
            self._set_value_internal(self._cycle_candidates[self._cycle_index])
            return

        self._reset_cycle()
        await super()._on_key(event)


class _FilteredDirectoryTree(DirectoryTree):
    """DirectoryTree using ASCII glyphs and optional dotfile filtering."""

    ICON_NODE_EXPANDED = "v "
    ICON_NODE = "> "
    ICON_FILE = "  "

    def __init__(self, path: str | Path, *, show_hidden: bool = False, id: str | None = None) -> None:
        super().__init__(path, id=id)
        self.show_hidden = show_hidden
        self.show_root = False

    def filter_paths(self, paths: Iterable[Path]) -> Iterable[Path]:
        if self.show_hidden:
            return paths
        return [p for p in paths if not p.name.startswith(".")]


def _resolve_browser_start(
    initial_path: Path | str | None,
    default_filename: str,
) -> tuple[Path, str, bool]:
    raw = str(initial_path).strip() if initial_path is not None else ""
    if not raw or raw == ":memory:":
        return (Path.cwd(), default_filename, False)

    candidate = Path(raw).expanduser()
    needs_hidden = any(part.startswith(".") and part not in (".", "..") for part in candidate.parts)
    try:
        is_dir = candidate.is_dir()
    except OSError:
        is_dir = False

    if is_dir:
        return (candidate, default_filename, needs_hidden)

    filename = candidate.name or default_filename
    curr = candidate.parent
    while True:
        try:
            if curr.is_dir():
                return (curr, filename, needs_hidden)
        except OSError:
            pass
        if curr == curr.parent:
            return (Path.cwd(), filename, needs_hidden)
        curr = curr.parent


class FileBrowserModal(BaseModal[Path | None]):
    """Reusable DirectoryTree modal for picking an existing file or save destination."""

    dialog_classes = "modal-dialog modal-wide modal-file-browser"

    def __init__(
        self,
        *,
        initial_path: Path | str | None = None,
        mode: Literal["open", "save"] = "open",
        title: str = "Browse Files",
        default_filename: str = "",
        confirm_label: str = "Select",
    ) -> None:
        super().__init__(title)
        self._mode = mode
        self._confirm_label = confirm_label
        start_dir, filename, needs_hidden = _resolve_browser_start(initial_path, default_filename)
        self._current_dir: Path = start_dir
        self._selected_dir: Path = start_dir
        self._filename: str = filename
        self._show_hidden: bool = needs_hidden
        self._selected_file: Path | None = None

    def _selected_file_label(self) -> str:
        if self._selected_file is not None:
            return f"Selected: {self._selected_file}"
        return "Select a file from the list."

    def compose_body(self) -> ComposeResult:
        with Horizontal(id="fb-nav-row"):
            yield Button("Up", id="btn-fb-up")
            yield Button("Home", id="btn-fb-home")
            yield Checkbox("Hidden", value=self._show_hidden, id="fb-show-hidden")
        yield Static(Text(str(self._current_dir)), id="fb-current-dir", classes="modal-meta")
        yield _FilteredDirectoryTree(
            self._current_dir,
            show_hidden=self._show_hidden,
            id="fb-tree",
        )
        if self._mode == "save":
            yield Label("File name", classes="modal-label")
            yield Input(value=self._filename, placeholder="filename", id="fb-save-name")
        else:
            yield Static(Text(self._selected_file_label()), id="fb-selected-path", classes="modal-meta")
        yield Static("", id="fb-status", classes="modal-status")

    def compose_buttons(self) -> ComposeResult:
        yield Button("Cancel", id="btn-fb-cancel")
        yield Button(self._confirm_label, id="btn-fb-ok", classes="btn-primary")

    def on_mount(self) -> None:
        self.query_one("#fb-tree", _FilteredDirectoryTree).focus()

    def _navigate_to(self, target: Path) -> None:
        try:
            if not target.is_dir():
                return
        except OSError:
            return
        self._current_dir = target
        self._selected_dir = target
        self._selected_file = None
        self.query_one("#fb-current-dir", Static).update(Text(str(target)))
        if self._mode == "open":
            self.query_one("#fb-selected-path", Static).update(Text(self._selected_file_label()))
        tree = self.query_one("#fb-tree", _FilteredDirectoryTree)
        tree.path = target
        self.set_status("#fb-status", "")

    def _confirm(self) -> None:
        if self._mode == "save":
            raw_name = self.query_one("#fb-save-name", Input).value.strip()
            if not raw_name:
                self.set_status("#fb-status", "File name cannot be empty.", "error")
                return
            if "/" in raw_name or os.sep in raw_name or raw_name in (".", ".."):
                self.set_status("#fb-status", "Enter a file name without path separators.", "error")
                return
            self.dismiss(self._selected_dir / raw_name)
            return

        candidate = self._selected_file
        if candidate is None:
            tree = self.query_one("#fb-tree", _FilteredDirectoryTree)
            node = tree.cursor_node
            if node is not None and node.data is not None:
                candidate = node.data.path
        if candidate is not None:
            try:
                if candidate.is_file():
                    self.dismiss(candidate)
                    return
            except OSError:
                pass
        self.set_status("#fb-status", "Select a file.", "error")

    def on_key(self, event: events.Key) -> None:
        if event.key == "backspace":
            tree = self.query_one("#fb-tree", _FilteredDirectoryTree)
            if self.app.focused is tree:
                event.stop()
                event.prevent_default()
                self._navigate_to(self._current_dir.parent)

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        if event.checkbox.id == "fb-show-hidden":
            tree = self.query_one("#fb-tree", _FilteredDirectoryTree)
            tree.show_hidden = event.value
            tree.reload()

    def on_directory_tree_directory_selected(
        self,
        event: DirectoryTree.DirectorySelected,
    ) -> None:
        self._selected_dir = event.path
        if self._mode == "save":
            self.query_one("#fb-current-dir", Static).update(Text(str(event.path)))
        self.set_status("#fb-status", "")

    def on_directory_tree_file_selected(
        self,
        event: DirectoryTree.FileSelected,
    ) -> None:
        self._selected_file = event.path
        if self._mode == "open":
            self.dismiss(event.path)
            return
        self._selected_dir = event.path.parent
        self.query_one("#fb-current-dir", Static).update(Text(str(event.path.parent)))
        save_input = self.query_one("#fb-save-name", Input)
        save_input.value = event.path.name
        save_input.focus()
        self.set_status("#fb-status", "")

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "fb-save-name":
            self._confirm()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id
        if btn_id == "btn-fb-cancel":
            self.dismiss(None)
        elif btn_id == "btn-fb-up":
            self._navigate_to(self._current_dir.parent)
        elif btn_id == "btn-fb-home":
            self._navigate_to(Path.home())
        elif btn_id == "btn-fb-ok":
            self._confirm()
