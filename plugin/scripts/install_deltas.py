#!/usr/bin/env python3
"""Install / upgrade / check / uninstall the rollback schema in memory.db.

  install_deltas.py [--db <path>]              install or upgrade (idempotent)
  install_deltas.py --check [--db <path>]      exit 0 when schema is current
  install_deltas.py --uninstall [--db <path>]  backup, then drop add-on objects

The add-on never touches the product's ``schema_migrations`` or
``schema_version``. Its own version is stored in ``memory_rollback_meta``
(current schema version: 2). Existing ``memory_deltas`` rows are preserved.
"""

from __future__ import annotations

import sys
from pathlib import Path

PYTHON_DIR = Path(__file__).resolve().parents[1] / "python"
if str(PYTHON_DIR) in sys.path:
    sys.path.remove(str(PYTHON_DIR))
sys.path.insert(0, str(PYTHON_DIR))

import argparse
import json
import re
import sqlite3
import sys
from datetime import datetime, UTC
from pathlib import Path

from ghmem_rollback import paths  # noqa: E402
from ghmem_rollback.backup import auto_backup  # noqa: E402
from ghmem_rollback.deltas import (  # noqa: E402
    INDEX_STATEMENTS,
    MEMORY_COLUMNS,
    SCHEMA_VERSION,
    TABLE_STATEMENTS,
    TRIGGER_NAMES,
    trigger_statements,
)

# Columns the interim implementation may lack in existing tables.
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
_CTX_COLUMNS: dict[str, str] = {
    "session_id": "TEXT",
    "ts_ms": "INTEGER",
    "lease_ms": "INTEGER",
}
_STATE_COLUMNS: dict[str, str] = {
    "active": "INTEGER NOT NULL DEFAULT 0",
    "pending_json": "TEXT",
}

_DROP_ORDER = (
    "memory_deltas",
    "memory_write_ctx",
    "memory_rollback_state",
    "memory_rollback_meta",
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


def _norm(sql: str | None) -> str:
    if not sql:
        return ""
    # Strip SQL comments so the comparison ignores formatting differences.
    no_comments = re.sub(r"--[^\n]*", " ", sql)
    return re.sub(r"\s+", " ", no_comments).strip().rstrip(";").strip()


def _trigger_sql(conn: sqlite3.Connection, name: str) -> str | None:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'trigger' AND name = ?", (name,)
    ).fetchone()
    return row[0] if row else None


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
    triggers = {
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger' "
            "AND name LIKE 'memories_delta_%'"
        )
    }
    triggers_current = {}
    desired = trigger_statements()
    for name in TRIGGER_NAMES:
        existing = _trigger_sql(conn, name)
        triggers_current[name] = existing is not None and _norm(existing) == _norm(desired[name])
    tables = {name: _table_exists(conn, name) for name in _DROP_ORDER}
    return {
        "installed": installed,
        "schema_version": version_int,
        "expected_schema_version": SCHEMA_VERSION,
        "tables": tables,
        "triggers": sorted(triggers),
        "triggers_current": triggers_current,
        "up_to_date": bool(
            installed
            and version_int == SCHEMA_VERSION
            and all(triggers_current.values())
        ),
        "warnings": _columns_warning(conn),
    }


def install(db_path: Path) -> dict:
    conn = connect(db_path)
    created: list[str] = []
    altered: list[str] = []
    triggers_rebuilt: list[str] = []
    try:
        if not _table_exists(conn, "memories"):
            raise RuntimeError(
                f"{db_path}: table 'memories' not found; is this the memory database?"
            )
        conn.execute("BEGIN IMMEDIATE")
        try:
            for name, sql in TABLE_STATEMENTS:
                if not _table_exists(conn, name):
                    conn.execute(sql)
                    created.append(name)
            # Upgrade tables that exist in the interim (version 1) layout.
            for table, wanted in (
                ("memory_deltas", _DELTA_COLUMNS),
                ("memory_write_ctx", _CTX_COLUMNS),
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
            conn.execute(
                "INSERT OR IGNORE INTO memory_write_ctx(id, session_id, ts_ms, lease_ms) "
                "VALUES (1, NULL, NULL, NULL)"
            )
            # Rebuild triggers only when missing or different from the target.
            desired = trigger_statements()
            for name, sql in desired.items():
                existing = _trigger_sql(conn, name)
                if existing is None or _norm(existing) != _norm(sql):
                    conn.execute(f"DROP TRIGGER IF EXISTS {name}")
                    conn.execute(sql)
                    triggers_rebuilt.append(name)
            # A mark left by the interim implementation (or a crash) is cleared.
            cur = conn.execute(
                "UPDATE memory_write_ctx SET session_id = NULL, ts_ms = NULL, lease_ms = NULL "
                "WHERE id = 1 AND (session_id IS NOT NULL OR ts_ms IS NOT NULL OR lease_ms IS NOT NULL)"
            )
            ctx_reset = cur.rowcount > 0
            old_version = _meta_get(conn, "schema_version")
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
        "changed": bool(created or altered or triggers_rebuilt or ctx_reset or old_version != str(SCHEMA_VERSION)),
        "created": created,
        "altered": altered,
        "triggers_rebuilt": triggers_rebuilt,
        "ctx_reset": ctx_reset,
        "deltas_preserved": deltas,
        **info,
    }


def uninstall(db_path: Path) -> dict:
    backup = auto_backup(db_path)
    conn = connect(db_path)
    dropped: list[str] = []
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            for name in TRIGGER_NAMES:
                conn.execute(f"DROP TRIGGER IF EXISTS {name}")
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
