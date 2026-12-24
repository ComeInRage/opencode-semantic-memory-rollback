"""Shared helpers for the Python test-suite.

All tests work on a temporary copy of a real backup taken by ghmem_backup.py.
The live memory.db and the live vector index are never touched.
"""

from __future__ import annotations

import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTHON_DIR = ROOT / "plugin" / "python"
if str(PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(PYTHON_DIR))

from ghmem_rollback.deltas import acquire_write_ctx, release_write_ctx  # noqa: E402
from ghmem_rollback.rollback import MemoryRollback  # noqa: E402

DATA_DIR = Path("~/.local/share/opencode-memory").expanduser()


def find_backup() -> Path:
    backups = sorted(p for p in (DATA_DIR / "backups").glob("ghmem_backup_*") if p.is_dir())
    if not backups:
        raise RuntimeError("no ghmem_backup_* found in ~/.local/share/opencode-memory/backups")
    return backups[-1]


def make_workspace(source: Path | None = None) -> tuple[Path, Path, Path]:
    """Create a temp workspace with memory.db + vectors; returns (tmp, db, vectors)."""
    backup = source or find_backup()
    tmp = Path(tempfile.mkdtemp(prefix="gsm_rollback_test_"))
    db = tmp / "memory.db"
    shutil.copy2(backup / "memory.db", db)
    vectors = tmp / "vectors"
    if (backup / "vectors").is_dir():
        shutil.copytree(backup / "vectors", vectors)
    else:
        vectors.mkdir()
    # A backup may already contain add-on objects (taken after installation)
    # or the interim product migration 084. Tests always start from a pristine
    # product database without them.
    conn = sqlite3.connect(db)
    try:
        for trg in ("memories_delta_ai", "memories_delta_au", "memories_delta_ad"):
            conn.execute(f"DROP TRIGGER IF EXISTS {trg}")
        for table in ("memory_deltas", "memory_write_ctx", "memory_rollback_state", "memory_rollback_meta"):
            conn.execute(f"DROP TABLE IF EXISTS {table}")
        conn.execute("DELETE FROM schema_migrations WHERE name = '084_memory_deltas'")
        conn.execute("DELETE FROM schema_version WHERE version = 84")
        conn.commit()
        live_ids = {int(r[0]) for r in conn.execute("SELECT id FROM memories")}
    finally:
        conn.close()
    # Drop stale vectors of a hot-copied backup so tests start with a clean
    # SQLite <-> LanceDB invariant.
    try:
        from opencode_memory.storage.vectors import VectorStorage

        store = VectorStorage(vectors)
        stale = [
            rid
            for rid in store.iter_ids(prefix="mem_")
            if rid[4:].isdigit() and int(rid[4:]) not in live_ids
        ]
        if stale:
            store.delete_ids(stale)
    except Exception:  # noqa: BLE001 - tests that do not touch vectors still work
        pass
    return tmp, db, vectors


def connect(db: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def acquire_ctx(conn: sqlite3.Connection, session: str | None, lease_ms: int = 3_600_000) -> bool:
    """Set the session mark through the same CAS SQL the plugin uses."""
    if session is None:
        row = conn.execute("SELECT session_id FROM memory_write_ctx WHERE id = 1").fetchone()
        if row and row["session_id"]:
            return release_write_ctx(conn, row["session_id"])
        return False
    return acquire_write_ctx(conn, session, lease_ms)


def release_ctx(conn: sqlite3.Connection, session: str) -> bool:
    return release_write_ctx(conn, session)


def insert_memory(
    conn: sqlite3.Connection, content: str, project: str = "test-project", *, commit: bool = True
) -> int:
    cur = conn.execute(
        "INSERT INTO memories(source_file, project, category, content, created_at) "
        "VALUES (?, ?, 'fact', ?, datetime('now'))",
        ("opencode:session:test", project, content),
    )
    if commit:
        conn.commit()
    return int(cur.lastrowid)


def update_content(conn: sqlite3.Connection, memory_id: int, content: str) -> None:
    conn.execute("UPDATE memories SET content = ? WHERE id = ?", (content, memory_id))
    conn.commit()


def delete_memory(conn: sqlite3.Connection, memory_id: int) -> None:
    conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
    conn.commit()


def archive_memory(conn: sqlite3.Connection, memory_id: int, reason: str) -> None:
    row_ = conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
    conn.execute(
        "INSERT INTO archived_memories(id, source_file, source_line, category, content, "
        "what, why, learned, created_at, archived_at, archive_reason) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'), ?)",
        (
            row_["id"],
            row_["source_file"],
            row_["source_line"],
            row_["category"],
            row_["content"],
            row_["what"],
            row_["why"],
            row_["learned"],
            row_["created_at"],
            reason,
        ),
    )
    conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
    conn.commit()


def row(conn: sqlite3.Connection, memory_id: int):
    return conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()


def archived_row(conn: sqlite3.Connection, memory_id: int):
    return conn.execute(
        "SELECT * FROM archived_memories WHERE id = ?", (memory_id,)
    ).fetchone()


def vector_ids(tool: MemoryRollback) -> set[int]:
    ids = set()
    for rid in tool._vectors_api().iter_ids(prefix="mem_"):  # noqa: SLF001
        if rid.startswith("mem_") and rid[4:].isdigit():
            ids.add(int(rid[4:]))
    return ids


def vector_text(tool: MemoryRollback, memory_id: int) -> str | None:
    got = tool._vectors_api().get(f"mem_{memory_id}")  # noqa: SLF001
    return None if got is None else got.get("text")


def make_opencode_db(path: Path, rows: list[tuple[str, str, int]]) -> Path:
    """Create a minimal OpenCode database with session_message rows."""
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS session_message ("
            "id TEXT PRIMARY KEY, session_id TEXT, time_created INTEGER)"
        )
        conn.executemany(
            "INSERT OR REPLACE INTO session_message(id, session_id, time_created) "
            "VALUES (?, ?, ?)",
            rows,
        )
        conn.commit()
    finally:
        conn.close()
    return path
