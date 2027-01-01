"""Unit tests for the pure TableDesignState DDL state machine."""

from __future__ import annotations

import pytest

from carinasql.db import ColumnInfo, IndexInfo
from carinasql.sql_ddl import ColumnDef
from carinasql.ui.modals.table_designer import TableDesignState


def test_table_design_state_create_mode_guards_and_fk_schema() -> None:
    sq = TableDesignState(mode="create", dialect="sqlite", schema="main")
    sq.add_column("id", "INTEGER", nullable=True, is_primary_key=True)
    # PK forces non-null even if caller passed nullable=True
    assert sq.create_cols[0].nullable is False

    sq.add_column("customer_id", "INTEGER", nullable=False)
    sq.add_index("idx_cust", "customer_id")
    sq.add_fk("customer_id", "public.customers", "id")
    assert sq.create_fks[0].ref_schema == ""

    # Dropping a column referenced by an index or FK is blocked in create mode
    with pytest.raises(ValueError, match="referenced"):
        sq.delete_column("", "customer_id", 1)

    sq.delete_index("", "idx_cust", 0)
    with pytest.raises(ValueError, match="referenced"):
        sq.delete_column("", "customer_id", 1)

    sq.delete_fk("", "", 0)
    sq.delete_column("", "customer_id", 1)
    assert [c.name for c in sq.create_cols] == ["id"]

    # PostgreSQL splits schema.table into ref_schema + ref_table
    pg = TableDesignState(mode="create", dialect="postgresql", schema="app")
    pg.add_column("id", "integer", is_primary_key=True)
    pg.add_column("tenant_id", "integer", nullable=False)
    pg.add_fk("tenant_id", "core.tenants", "id")
    assert pg.create_fks[0].ref_schema == "core"
    assert pg.create_fks[0].ref_table == "tenants"


def test_table_design_state_alter_add_rename_drop_and_sqlite_not_null() -> None:
    state = TableDesignState(
        mode="alter",
        dialect="sqlite",
        schema="main",
        table="notes",
        orig_cols=[
            ColumnInfo("id", "INTEGER", False, None, True),
            ColumnInfo("body", "TEXT", True, None, False),
        ],
        orig_idxs=[IndexInfo("idx_body", False, ["body"])],
    )

    # SQLite ADD COLUMN NOT NULL requires DEFAULT
    with pytest.raises(ValueError, match="DEFAULT"):
        state.add_column("req", "TEXT", nullable=False, default="")

    # add -> rename -> drop tracks original added name & blocks unsafe removal
    state.add_column("tag", "TEXT", nullable=True)
    state.rename_column("ADD", "tag", "label")
    with pytest.raises(ValueError, match="later queued ops"):
        state.delete_column("ADD", "label", 0)

    state.alter_ops.append(("drop_col", "label"))
    proj = state.project_alter()
    assert "label" in proj.dropped_columns or "tag" in proj.dropped_columns

    # Fresh state: add -> add_idx -> block deleting pending column
    state2 = TableDesignState(
        mode="alter",
        dialect="sqlite",
        schema="main",
        table="notes",
        orig_cols=[ColumnInfo("id", "INTEGER", False, None, True)],
    )
    state2.add_column("score", "INTEGER")
    state2.add_index("idx_score", "score")
    with pytest.raises(ValueError, match="later queued ops"):
        state2.delete_column("ADD", "score", 0)

    # Case-only rename is allowed and does not collide with itself
    state3 = TableDesignState(
        mode="alter",
        dialect="sqlite",
        schema="main",
        table="notes",
        orig_cols=[ColumnInfo("body", "TEXT", True, None, False)],
    )
    state3.rename_column("", "body", "Body")
    res, preview = state3.build_result()
    assert res is not None
    assert res.renamed_columns == {"body": "Body"}
    assert 'RENAME COLUMN "body" TO "Body"' in preview

    # rename -> drop marks original column name in dropped_columns and clears renamed_columns
    state3.delete_column("REN", "Body", None)
    res2, _ = state3.build_result()
    assert res2 is not None
    assert res2.dropped_columns == {"body"}
    assert res2.renamed_columns == {}


def test_table_design_state_update_move_and_flags() -> None:
    sq = TableDesignState(mode="create", dialect="sqlite", schema="main")
    sq.add_column("id", "INTEGER", auto_increment=True)
    assert sq.create_cols[0].is_primary_key is True
    assert sq.create_cols[0].nullable is False

    sq.add_column("owner_id", "INTEGER", nullable=False)
    sq.add_column("email", "TEXT", nullable=False, unique=True)
    sq.add_index("idx_owner", "owner_id")
    sq.add_fk("owner_id", "users", "id")

    # Updating column name syncs index and FK references in Create mode
    sq.update_column(
        "NEW",
        "owner_id",
        1,
        name="user_id",
        dtype="INTEGER",
        nullable=False,
        default="",
        is_primary_key=False,
        auto_increment=False,
        unique=False,
    )
    assert sq.create_idxs[0].columns == ["user_id"]
    assert sq.create_fks[0].column == "user_id"

    # Reorder columns in Create mode
    assert sq.move_column(2, -1) == 1
    assert [c.name for c in sq.create_cols] == ["id", "email", "user_id"]
    assert sq.move_column(0, -1) == 0

    res, preview = sq.build_result("items")
    assert res is not None
    assert "AUTOINCREMENT" in preview
    assert "UNIQUE" in preview

    # Alter mode: SQLite rejects UNIQUE and AI; pending ADD can be edited in-place until depended on
    alt = TableDesignState(
        mode="alter",
        dialect="sqlite",
        schema="main",
        table="items",
        orig_cols=[ColumnInfo("id", "INTEGER", False, None, True)],
    )
    with pytest.raises(ValueError, match="UNIQUE"):
        alt.add_column("code", "TEXT", unique=True)
    with pytest.raises(ValueError, match="AUTOINCREMENT"):
        alt.add_column("seq", "INTEGER", auto_increment=True)

    alt.add_column("tag", "TEXT", nullable=True)
    alt.update_column(
        "ADD",
        "tag",
        0,
        name="label",
        dtype="TEXT",
        nullable=False,
        default="''",
    )
    alt_res, alt_preview = alt.build_result()
    assert alt_res is not None
    assert 'ADD COLUMN "label" TEXT NOT NULL DEFAULT \'\'' in alt_preview

    with pytest.raises(ValueError, match="SQLite does not support ALTER COLUMN"):
        alt.update_column("", "id", None, name="item_id", dtype="TEXT", nullable=False)

    alt.add_index("idx_label", "label")
    with pytest.raises(ValueError, match="later queued ops"):
        alt.update_column("ADD", "label", 0, name="lbl", dtype="TEXT")

    # Case-insensitive dependent-op guard blocks editing/deleting pending 'Tag' when index uses 'tag'
    ci = TableDesignState(
        mode="alter",
        dialect="sqlite",
        schema="main",
        table="items",
        orig_cols=[ColumnInfo("id", "INTEGER", False, None, True)],
    )
    ci.add_column("Tag", "TEXT", nullable=True)
    ci.add_index("idx_tag", "tag")
    with pytest.raises(ValueError, match="later queued ops"):
        ci.update_column("ADD", "Tag", 0, name="tag_v2", dtype="TEXT")
    with pytest.raises(ValueError, match="later queued ops"):
        ci.delete_column("ADD", "Tag", 0)

    # Stale op_idx pointing at a non-add_col op is rejected
    stale = TableDesignState(
        mode="alter",
        dialect="sqlite",
        schema="main",
        table="items",
        orig_cols=[ColumnInfo("id", "INTEGER", False, None, True)],
    )
    stale.add_index("idx_id", "id")
    with pytest.raises(ValueError, match="no longer a pending ADD"):
        stale.update_column("ADD", "ghost", 0, name="ghost2", dtype="TEXT")


def test_table_design_state_alter_column_and_ordered_columns() -> None:
    st = TableDesignState(
        mode="alter",
        dialect="postgresql",
        schema="public",
        table="users",
        orig_cols=[
            ColumnInfo("id", "bigint", False, None, True, auto_increment=True, extra="identity"),
            ColumnInfo("email", "character varying(100)", True, None, False),
        ],
    )
    assert st.active_column_names_ordered() == ["id", "email"]

    # PK cannot be altered to nullable
    with pytest.raises(ValueError, match="Primary key column"):
        st.update_column("", "id", None, name="id", dtype="bigint", nullable=True)

    # Rename + alter existing column queues rename_col before alter_col
    msg = st.update_column(
        "",
        "email",
        None,
        name="email_addr",
        dtype="varchar(255)",
        nullable=False,
        default="''",
    )
    assert "rename" in msg.lower() and "ALTER COLUMN" in msg
    res, preview = st.build_result()
    assert res is not None
    assert len(res.statements) == 2
    assert 'RENAME COLUMN "email" TO "email_addr"' in res.statements[0]
    assert 'ALTER COLUMN "email_addr" TYPE varchar(255)' in res.statements[1]
    assert "SET NOT NULL" in preview
    assert res.renamed_columns == {"email": "email_addr"}

    # SQLite rejects property changes on existing columns
    sq = TableDesignState(
        mode="alter",
        dialect="sqlite",
        schema="main",
        table="users",
        orig_cols=[ColumnInfo("name", "TEXT", True, None, False)],
    )
    with pytest.raises(ValueError, match="SQLite does not support ALTER COLUMN"):
        sq.update_column("", "name", None, name="name", dtype="VARCHAR(100)", nullable=False)

    # Dependent alter_col blocks deleting earlier pending ADD column
    dep = TableDesignState(
        mode="alter",
        dialect="postgresql",
        schema="public",
        table="users",
        orig_cols=[ColumnInfo("id", "bigint", False, None, True)],
    )
    dep.add_column("bio", "text", nullable=True)
    dep.update_column("ADD", "bio", 0, name="bio", dtype="varchar(500)", nullable=True)
    dep.alter_ops.append(
        (
            "alter_col",
            (
                "bio",
                ColumnDef("bio", "varchar(500)", True, ""),
                ColumnDef("bio", "text", True, ""),
            ),
        )
    )
    with pytest.raises(ValueError, match="later queued ops"):
        dep.delete_column("ADD", "bio", 0)
