# Features

[Back to README](README.md)

## Databases & Connections

- Supported databases: SQLite (stdlib `sqlite3`), PostgreSQL (optional `psycopg`), MySQL/MariaDB (optional `pymysql`).
- Concurrent multi-database browsing on PostgreSQL servers, with per-tab database switching (`Alt+D`) in SQL tabs.
- SSL mode and optional SSH tunnel (`asyncssh[bcrypt]`) configuration for PostgreSQL and MySQL connections, with passwords and SSH passphrases stored only in the OS keyring (`keyring`).
- Connection-level read-only mode (enforced at DB session level and in UI write/DDL actions) and optional environment tags (`development`, `staging`, `production`) displayed in the sidebar and workspace tabs.

## Workspace & Table Browsing

- Multi-tab workspace: open multiple table/view tabs and multiple SQL editor tabs simultaneously, each keeping independent filter, sort, pagination, editor text, history, and result state.
- Per-table sub-tabs: `Data`, `Columns`, `Indexes`, `Foreign Keys`, and `DDL`.
- Extended schema object browsing in collapsible non-empty sidebar groups: triggers (SQLite, PostgreSQL, MySQL), functions and procedures (PostgreSQL, MySQL), materialized views and sequences (PostgreSQL), with read-only DDL viewing and open-in-SQL support.
- Active sessions / processlist viewer (`pg_stat_activity` on PostgreSQL, `SHOW FULL PROCESSLIST` on MySQL) from the connection action menu, with refresh, full query view, and confirmed cancel query / kill session actions (disabled when `read_only` is enabled).
- Paginated table browsing with column-header sort toggle (`ASC` / `DESC` / none), `WHERE` filter autocomplete, and configurable page size (`50` / `100` / `250` / `500`).
- Keyboard-driven focus cycling (`F6` / `Ctrl+G`), context-aware command palette (`Ctrl+P`), clickable recent connections on the Welcome tab, and resizable sidebar width / query editor split (mouse drag or `Alt+Left`/`Alt+Right`, `Ctrl+Up`/`Ctrl+Down`).

## Inline Editing & DDL

- Staged inline cell editing and row deletion (`Ctrl+S` commits atomically in one transaction with SQL preview; `u` reverts), row insertion (`i`), duplicate row (`Ctrl+D`), and foreign-key navigation (`g`).
- Reusable `DirectoryTree` file browser and `Tab`/`Shift+Tab` path autocomplete across file path, export, SQL script, CSV import, and connection (SQLite / SSH identity key) dialogs.
- Sidebar object action menu (`a` / `m`): open data/DDL, copy qualified name, generate `SELECT`/`INSERT` templates, table designer (`Create Table...` / `Alter Table...` for columns including `ALTER COLUMN`/`MODIFY COLUMN` on PostgreSQL/MySQL, indexes, and foreign keys with `SchemaCatalog` pickers and SQL preview), rename/truncate/drop tables and views, and create/drop databases (PostgreSQL and MySQL). Sub-tab action bars on `Columns`, `Indexes`, and `Foreign Keys` provide direct `+ Add Column`, `Alter Table`, `+ Add Index`, `Drop Index`, and `Follow FK` actions.
- Full cell value viewer (with JSON pretty-printing) and clipboard copy.

## SQL Editor & Autocomplete

- Multi-statement SQL execution (`;`-separated) with multiple result sets (`[` / `]` switcher), configurable row fetch limit (`Alt+L`: `1000` / `5000` / `10000` / unlimited), named parameter binding (`:param` prompt with type coercion, `NULL` toggles, live SQL preview, and remembered values), run-statement-at-cursor (`F9` / `Alt+Enter`), query cancellation (`Alt+C`: SQLite `interrupt()`, psycopg `cancel_safe()`/`cancel()`, MySQL `KILL QUERY`), dialect-aware `EXPLAIN` (`F8` / `Alt+E`), `sqlglot` SQL formatting (`Alt+F`), and open/save `.sql` scripts.
- Local case-insensitive result filtering on query grids (`/` with `shown/total` count) and row clipboard copy (`Y`) in `TSV`, `CSV`, `JSON`, and dialect-quoted `SQL INSERT` formats on both query and table grids (reflecting staged cell edits on table tabs).
- Saved queries / snippets library (`Alt+Q` to browse/manage, `Alt+S` to save) stored in `saved_queries.json` (mode `0600`) with tags, dialect metadata, descriptions, parameter detection, and `Replace`/`Insert`/`New Tab` load modes.
- Per-tab manual transaction mode (`Alt+T` toggle, `Alt+M` commit, `Alt+R` rollback) with isolated database sessions, uncommitted/aborted transaction indicators, PostgreSQL aborted-transaction recovery guidance, and confirmation prompts before closing tabs, switching databases, disconnecting, or quitting.
- SQL syntax highlighting via `tree-sitter` and `tree-sitter-sql`, plus `sqlglot`-backed schema-aware autocomplete (multi-line clauses, comment/string suppression, CTEs, derived subqueries, and FK `JOIN ... ON` predicates).

## Import, Export & Persistence

- Import CSV files into tables via a mapping/preview modal (`I` or sidebar `Import CSV...`) with delimiter auto-detection, header toggle, empty-to-`NULL` handling, dialect-aware type coercion, batched parameterized inserts in one transaction, cancellation, and rollback on failure.
- Execute multi-statement `.sql` script files by streaming directly from disk (`Alt+X` or sidebar `Run SQL Script...`) with live statement/byte progress, `Alt+C` cancellation, statement-index error reporting, and single-transaction or per-statement commit modes.
- Export table tabs (full matching dataset or active page) and query result sets (including streaming full export when truncated) in CSV, JSON, and SQL `INSERT INTO` formats.
- Connection profile storage in the platform config directory (`connections.json`, mode `0600`), workspace session restoration including pane sizes (`workspace.json`), per-connection SQL history (`history.json`), and named saved queries (`saved_queries.json`).
