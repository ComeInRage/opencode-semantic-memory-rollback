#!/usr/bin/env python3
"""Install / upgrade / check / uninstall the rollback schema in memory.db.

  install_deltas.py [--db <path>]              install or upgrade (idempotent)
  install_deltas.py --check [--db <path>]      exit 0 when schema is current
  install_deltas.py --uninstall [--db <path>]  backup, then drop add-on objects

The add-on never touches the product's ``schema_migrations`` or
``schema_version``. Its own version is stored in ``memory_rollback_meta``
(current schema version: 3). Existing ``memory_deltas`` rows are preserved;
version 3 removes the legacy delta triggers and ``memory_write_ctx`` table.
"""

from __future__ import annotations

import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) in sys.path:
    sys.path.remove(str(SCRIPTS_DIR))
sys.path.insert(0, str(SCRIPTS_DIR))

import argparse
import json
import sqlite3
import sys
from datetime import datetime, UTC
from pathlib import Path

from impl import paths  # noqa: E402
from impl.backup import auto_backup  # noqa: E402
from impl.deltas import (  # noqa: E402
    INDEX_STATEMENTS,
    LEGACY_TABLE_NAMES,
    LEGACY_TRIGGER_NAMES,
    MEMORY_COLUMNS,
    SCHEMA_VERSION,
    TABLE_STATEMENTS,
)

# Columns earlier layouts may lack in existing tables.
_DELTA_COLUMNS: dict[str, str] = {
    "op": "TEXT",
    "memory_id": "INTEGER",
    "old_json": "TEXT",
    "new_json": "TEXT",
    "session_id": "TEXT",
    "created_ms": "INTEGER",
    "reverted": "INTEGER NOT NULL DEFAULT 0",
    "reverted_at": "TEXT",
    "reverted_by": "TEXT",
    "note": "TEXT",
}
_STATE_COLUMNS: dict[str, str] = {
    "active": "INTEGER NOT NULL DEFAULT 0",
    "pending_json": "TEXT",
}

_CURRENT_TABLES = (
    "memory_deltas",
    "memory_rollback_state",
    "memory_rollback_meta",
)
_DROP_ORDER = (
    "memory_deltas",
    "memory_rollback_state",
    "memory_rollback_meta",
    "memory_write_ctx",
)


def connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
        ).fetchone()
        is not None
    )


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _existing_legacy_triggers(conn: sqlite3.Connection) -> list[str]:
    placeholders = ", ".join("?" for _ in LEGACY_TRIGGER_NAMES)
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'trigger' "
        f"AND name IN ({placeholders}) ORDER BY name",
        LEGACY_TRIGGER_NAMES,
    ).fetchall()
    return [r[0] for r in rows]


def _meta_get(conn: sqlite3.Connection, key: str) -> str | None:
    if not _table_exists(conn, "memory_rollback_meta"):
        return None
    row = conn.execute(
        "SELECT value FROM memory_rollback_meta WHERE key = ?", (key,)
    ).fetchone()
    return row[0] if row else None


def _columns_warning(conn: sqlite3.Connection) -> list[str]:
    if not _table_exists(conn, "memories"):
        return ["table 'memories' does not exist in this database"]
    cols = [r[1] for r in conn.execute("PRAGMA table_info(memories)")]
    warnings: list[str] = []
    missing = [c for c in MEMORY_COLUMNS if c not in cols]
    extra = [c for c in cols if c not in MEMORY_COLUMNS]
    if missing:
        warnings.append(f"memories lacks columns expected by the delta log: {missing}")
    if extra:
        warnings.append(
            f"memories has columns not captured by the delta log: {extra} "
            "(add them to MEMORY_COLUMNS and reinstall)"
        )
    return warnings


def inspect(conn: sqlite3.Connection) -> dict:
    installed = _table_exists(conn, "memory_deltas")
    version = _meta_get(conn, "schema_version")
    version_int = int(version) if version and version.isdigit() else None
    legacy_triggers = _existing_legacy_triggers(conn)
    all_triggers = sorted(
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger' "
            "AND name LIKE 'memories_delta_%'"
        )
    )
    has_write_ctx = any(_table_exists(conn, name) for name in LEGACY_TABLE_NAMES)
    tables = {name: _table_exists(conn, name) for name in _DROP_ORDER}
    return {
        "installed": installed,
        "schema_version": version_int,
        "expected_schema_version": SCHEMA_VERSION,
        "tables": tables,
        "triggers": all_triggers,
        "legacy_triggers": legacy_triggers,
        "has_write_ctx": has_write_ctx,
        "up_to_date": bool(
            installed
            and version_int == SCHEMA_VERSION
            and not legacy_triggers
            and not has_write_ctx
        ),
        "warnings": _columns_warning(conn),
    }


def install(db_path: Path) -> dict:
    conn = connect(db_path)
    backup: Path | None = None
    try:
        old_version = _meta_get(conn, "schema_version")
        legacy_triggers_before = _existing_legacy_triggers(conn)
        write_ctx_before = _table_exists(conn, "memory_write_ctx")
        needs_migration = bool(
            old_version in ("1", "2") or legacy_triggers_before or write_ctx_before
        )
        if needs_migration and Path(db_path).is_file():
            conn.close()
            backup = auto_backup(db_path)
            conn = connect(db_path)

        if not _table_exists(conn, "memories"):
            raise RuntimeError(
                f"{db_path}: table 'memories' not found; is this the memory database?"
            )

        created: list[str] = []
        altered: list[str] = []
        dropped_triggers: list[str] = []
        dropped_tables: list[str] = []
        conn.execute("BEGIN IMMEDIATE")
        try:
            for name, sql in TABLE_STATEMENTS:
                if not _table_exists(conn, name):
                    conn.execute(sql)
                    created.append(name)
            for table, wanted in (
                ("memory_deltas", _DELTA_COLUMNS),
                ("memory_rollback_state", _STATE_COLUMNS),
            ):
                if not _table_exists(conn, table):
                    continue
                have = _columns(conn, table)
                for col, decl in wanted.items():
                    if col not in have:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
                        altered.append(f"{table}.{col}")
            for sql in INDEX_STATEMENTS:
                conn.execute(sql)
            conn.execute(
                "INSERT OR IGNORE INTO memory_rollback_state(id, active) VALUES (1, 0)"
            )
            # Legacy cleanup only: schema version 3 never creates triggers.
            # Old triggers must be dropped so they cannot fire alongside the
            # proxy-written deltas (and the old context table must disappear).
            for name in _existing_legacy_triggers(conn):
                conn.execute(f"DROP TRIGGER IF EXISTS {name}")
                dropped_triggers.append(name)
            for name in LEGACY_TABLE_NAMES:
                if _table_exists(conn, name):
                    conn.execute(f"DROP TABLE {name}")
                    dropped_tables.append(name)
            now = datetime.now(UTC).isoformat(timespec="seconds")
            if old_version != str(SCHEMA_VERSION):
                conn.execute(
                    "INSERT INTO memory_rollback_meta(key, value) VALUES ('schema_version', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (str(SCHEMA_VERSION),),
                )
            if _meta_get(conn, "installed_at") is None:
                conn.execute(
                    "INSERT INTO memory_rollback_meta(key, value) VALUES ('installed_at', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (now,),
                )
            if _meta_get(conn, "installed_by") is None:
                conn.execute(
                    "INSERT INTO memory_rollback_meta(key, value) VALUES ('installed_by', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (sys.executable,),
                )
            conn.execute("COMMIT")
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        info = inspect(conn)
        deltas = conn.execute("SELECT COUNT(*) FROM memory_deltas").fetchone()[0]
    finally:
        conn.close()
    return {
        "operation": "install",
        "db": str(db_path),
        "backup": str(backup) if backup else None,
        "changed": bool(
            created
            or altered
            or dropped_triggers
            or dropped_tables
            or old_version != str(SCHEMA_VERSION)
        ),
        "created": created,
        "altered": altered,
        "dropped_triggers": dropped_triggers,
        "dropped_tables": dropped_tables,
        "deltas_preserved": deltas,
        **info,
    }


def uninstall(db_path: Path) -> dict:
    backup = auto_backup(db_path)
    conn = connect(db_path)
    dropped: list[str] = []
    dropped_triggers: list[str] = []
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            for name in _existing_legacy_triggers(conn):
                conn.execute(f"DROP TRIGGER IF EXISTS {name}")
                dropped_triggers.append(name)
            for table in _DROP_ORDER:
                if _table_exists(conn, table):
                    conn.execute(f"DROP TABLE {table}")
                    dropped.append(table)
            conn.execute("COMMIT")
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
    finally:
        conn.close()
    return {
        "operation": "uninstall",
        "db": str(db_path),
        "backup": str(backup) if backup else None,
        "dropped": dropped,
        "dropped_triggers": dropped_triggers,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", help="override memory.db path")
    parser.add_argument("--check", action="store_true", help="only report schema state")
    parser.add_argument("--uninstall", action="store_true", help="backup, then drop add-on objects")
    args = parser.parse_args(argv)

    db = Path(args.db).expanduser() if args.db else paths.db_path()

    if args.check:
        if not db.is_file():
            print(json.dumps({"installed": False, "error": f"{db} not found"}))
            return 1
        conn = connect(db)
        try:
            info = inspect(conn)
        finally:
            conn.close()
        print(json.dumps({"check": info, "db": str(db)}))
        return 0 if info["up_to_date"] else 1

    if args.uninstall:
        print(json.dumps(uninstall(db)))
        return 0

    print(json.dumps(install(db)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
