# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""Modal dialogs package re-exporting all public CarinaSQL dialog classes."""

from __future__ import annotations

from carinasql.ui.modals.base import BaseModal
from carinasql.ui.modals.common import (
    AboutModal,
    ActionOption,
    CommandPaletteModal,
    ConfirmSqlModal,
    DatabasePickerModal,
    FilePathModal,
    HistorySelection,
    ObjectActionsModal,
    QueryHistoryModal,
    QuickJumpModal,
    SqlNameModal,
    TransactionPromptModal,
)
from carinasql.ui.modals.connection import ConnectionModal, PasswordPromptModal
from carinasql.ui.modals.data import (
    CellDetailModal,
    CopyRowModal,
    EditCellModal,
    FkLookupModal,
    InsertRowModal,
    ObjectDdlModal,
)
from carinasql.ui.modals.files import (
    FileBrowserModal,
    PathInput,
    complete_filesystem_path,
)
from carinasql.ui.modals.io import (
    CsvImportModal,
    ExportConfig,
    ExportModal,
    RunScriptConfig,
    RunScriptModal,
)
from carinasql.ui.modals.queries import (
    QueryParamsModal,
    SavedQueriesModal,
    SavedQuerySelection,
    SaveQueryModal,
)
from carinasql.ui.modals.sessions import SessionsModal
from carinasql.ui.modals.table_designer import (
    TableDesignerModal,
    TableDesignResult,
    TableDesignState,
)

__all__ = [
    "AboutModal",
    "ActionOption",
    "BaseModal",
    "CellDetailModal",
    "CommandPaletteModal",
    "ConfirmSqlModal",
    "ConnectionModal",
    "CopyRowModal",
    "CsvImportModal",
    "DatabasePickerModal",
    "EditCellModal",
    "ExportConfig",
    "ExportModal",
    "FileBrowserModal",
    "FilePathModal",
    "FkLookupModal",
    "HistorySelection",
    "InsertRowModal",
    "ObjectActionsModal",
    "ObjectDdlModal",
    "PasswordPromptModal",
    "PathInput",
    "QueryHistoryModal",
    "QueryParamsModal",
    "QuickJumpModal",
    "RunScriptConfig",
    "RunScriptModal",
    "SaveQueryModal",
    "SavedQueriesModal",
    "SavedQuerySelection",
    "SessionsModal",
    "SqlNameModal",
    "TableDesignResult",
    "TableDesignState",
    "TableDesignerModal",
    "TransactionPromptModal",
    "complete_filesystem_path",
]
