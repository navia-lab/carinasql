"""Unit tests for WorkspaceStore and HistoryStore."""

from __future__ import annotations

import stat
from pathlib import Path

from carinasql.state import HistoryStore, SavedTab, WorkspaceState, WorkspaceStore


def test_workspace_store_roundtrip_and_invalid_json(tmp_path: Path) -> None:
    ws_path = tmp_path / "workspace.json"
    store = WorkspaceStore(ws_path)
    assert store.load() == WorkspaceState()

    state = WorkspaceState(
        active_index=1,
        sidebar_width=38,
        query_editor_percent=55,
        tabs=[
            SavedTab(
                kind="table",
                connection_id="c1",
                database="comic_dev",
                schema="main",
                table_name="orders",
                object_type="table",
                where_clause="status = 'paid'",
                sort_col="total",
                sort_dir="DESC",
                page=2,
            ),
            SavedTab(
                kind="query",
                connection_id="c1",
                database="verina",
                title="Sales",
                sql="SELECT * FROM orders",
            ),
        ],
    )
    store.save(state)
    assert stat.S_IMODE(ws_path.stat().st_mode) == 0o600
    assert store.load() == state

    # Backward compatibility: legacy JSON without database or pane sizes loads defaults
    ws_path.write_text(
        '{"active_index": 0, "tabs": [{"kind": "table", "connection_id": "c1", '
        '"schema": "main", "table_name": "orders"}]}',
        encoding="utf-8",
    )
    legacy = store.load()
    assert len(legacy.tabs) == 1
    assert legacy.tabs[0].database == ""
    assert legacy.sidebar_width == 30
    assert legacy.query_editor_percent == 40

    # Out-of-range and invalid pane sizes clamp/fallback cleanly
    ws_path.write_text(
        '{"active_index": 0, "sidebar_width": 999, "query_editor_percent": "bad", "tabs": []}',
        encoding="utf-8",
    )
    clamped = store.load()
    assert clamped.sidebar_width == 60
    assert clamped.query_editor_percent == 40

    ws_path.write_text("{invalid json", encoding="utf-8")
    assert store.load() == WorkspaceState()


def test_history_store_dedupe_cap_and_isolation(tmp_path: Path) -> None:
    hist_path = tmp_path / "history.json"
    store = HistoryStore(hist_path, max_per_connection=3)

    store.record("c1", "SELECT 1")
    store.record("c1", "SELECT 2")
    store.record("c2", "SELECT 'other'")
    store.record("c1", "SELECT 1")  # moves to end without duplicating
    assert stat.S_IMODE(hist_path.stat().st_mode) == 0o600
    assert store.list_for("c1") == ["SELECT 2", "SELECT 1"]
    assert store.list_for("c2") == ["SELECT 'other'"]

    store.record("c1", "SELECT 3")
    store.record("c1", "SELECT 4")
    assert store.list_for("c1") == ["SELECT 1", "SELECT 3", "SELECT 4"]


def test_history_store_caps_oversized_entry(tmp_path: Path) -> None:
    from carinasql.state import MAX_HISTORY_ENTRY_CHARS

    store = HistoryStore(tmp_path / "history.json")
    huge = "SELECT '" + ("x" * (MAX_HISTORY_ENTRY_CHARS + 500)) + "'"
    store.record("c1", huge)
    entries = store.list_for("c1")
    assert entries == []


def test_history_store_metadata_and_legacy_strings(tmp_path: Path) -> None:
    from carinasql.state import HistoryEntry

    hist_path = tmp_path / "history.json"
    hist_path.write_text('{"c1": ["SELECT 0"]}', encoding="utf-8")
    store = HistoryStore(hist_path)

    legacy = store.list_entries_for("c1")
    assert legacy == [HistoryEntry(sql="SELECT 0", executed_at="", database="")]
    assert store.list_for("c1") == ["SELECT 0"]

    store.record("c1", "SELECT 1", database="shop", executed_at="2026-12-28 23:00:00")
    entries = store.list_entries_for("c1")
    assert entries == [
        HistoryEntry(sql="SELECT 0", executed_at="", database=""),
        HistoryEntry(sql="SELECT 1", executed_at="2026-12-28 23:00:00", database="shop"),
    ]
    assert store.list_for("c1") == ["SELECT 0", "SELECT 1"]


def test_workspace_store_recent_connections_dedupe_cap_and_legacy(tmp_path: Path) -> None:
    from carinasql.state import MAX_RECENT_CONNECTIONS

    ws_path = tmp_path / "workspace.json"
    store = WorkspaceStore(ws_path)
    raw_ids = [f"c{i}" for i in range(MAX_RECENT_CONNECTIONS + 3)]
    raw_ids.insert(2, "c0")  # duplicate should be removed
    store.save(WorkspaceState(recent_connection_ids=raw_ids))
    loaded = store.load()
    assert loaded.recent_connection_ids == [f"c{i}" for i in range(MAX_RECENT_CONNECTIONS)]

    # Invalid entries are skipped safely
    ws_path.write_text(
        '{"active_index": 0, "tabs": [], "recent_connection_ids": ["a", "", 123, "b", "a"]}',
        encoding="utf-8",
    )
    assert store.load().recent_connection_ids == ["a", "b"]


def test_saved_query_store_crud_permissions_and_resilience(tmp_path: Path) -> None:
    import pytest

    from carinasql.state import SavedQuery, SavedQueryStore

    sq_path = tmp_path / "saved_queries.json"
    store = SavedQueryStore(sq_path)
    assert store.list_all() == []

    q1 = store.save(
        SavedQuery(
            id="",
            name="Paid orders",
            sql="SELECT * FROM orders WHERE status = :status",
            tags=["Reports", "  sales ", "reports"],
            dialect="SQLite",
            description="Orders by status",
        )
    )
    assert stat.S_IMODE(sq_path.stat().st_mode) == 0o600
    assert q1.id
    assert q1.tags == ["reports", "sales"]
    assert q1.dialect == "sqlite"
    assert q1.updated_at

    q2 = store.save(
        SavedQuery(
            id="fixed-id",
            name="Alpha query",
            sql="SELECT 1",
            tags=["util"],
            dialect="invalid-dialect",
        )
    )
    assert q2.dialect == ""
    listed = store.list_all()
    assert [q.id for q in listed] == [q2.id, q1.id]

    updated = store.save(
        SavedQuery(
            id=q1.id,
            name="Paid orders v2",
            sql="SELECT id FROM orders WHERE status = :status",
            tags=["finance"],
            dialect="postgresql",
        )
    )
    assert updated.id == q1.id
    assert store.get(q1.id) == updated

    with pytest.raises(ValueError, match="name"):
        store.save(SavedQuery(id="", name="   ", sql="SELECT 1"))
    with pytest.raises(ValueError, match="SQL"):
        store.save(SavedQuery(id="", name="Empty", sql="  "))

    assert store.delete(q2.id) is True
    assert store.delete("missing") is False
    assert [q.id for q in store.list_all()] == [q1.id]

    sq_path.write_text("{corrupt", encoding="utf-8")
    assert store.list_all() == []
