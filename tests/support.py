"""Shared helpers for the Python test-suite.

Every test gets its own temporary database built from scratch with the schema of
the installed opencode-semantic-memory package (SQLiteStorage). The fixture is
seeded with a few memories and their vectors; the live memory.db, the live
vector index and user backups are never read or touched.
"""

from __future__ import annotations

import atexit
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

FIXTURE_MEMORIES = (
    ("opencode:session:test", "test-project", "fact", "fixture memory one"),
    ("opencode:session:test", "test-project", "fact", "fixture memory two"),
    ("opencode:session:test", "test-project", "decision", "fixture memory three"),
)

_FIXTURE_DIR: Path | None = None


def _build_fixture(root: Path) -> None:
    """Create a fresh product DB + vectors for the tests in ``root``."""
    from opencode_memory.ingestion.embeddings import EmbeddingEngine
    from opencode_memory.storage.sqlite import SQLiteStorage
    from opencode_memory.storage.vectors import VectorStorage

    db = root / "memory.db"
    vectors = root / "vectors"

    storage = SQLiteStorage(db)
    try:
        storage.close_all()
    except Exception:  # noqa: BLE001 - best effort; connection is closed below
        pass

    conn = sqlite3.connect(db)
    rows: list[tuple[int, str]] = []
    try:
        for source_file, project, category, content in FIXTURE_MEMORIES:
            cur = conn.execute(
                "INSERT INTO memories(source_file, project, category, content, created_at) "
                "VALUES (?, ?, ?, ?, datetime('now'))",
                (source_file, project, category, content),
            )
            rows.append((int(cur.lastrowid), f"[{project}] {content}"))
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()

    vectors_out = EmbeddingEngine().embed_batch([text for _, text in rows])
    store = VectorStorage(vectors)
    for (memory_id, text), vector in zip(rows, vectors_out):
        store.add(f"mem_{memory_id}", memory_id, text, vector)


def _fixture_template() -> Path:
    global _FIXTURE_DIR
    if _FIXTURE_DIR is None:
        root = Path(tempfile.mkdtemp(prefix="gsm_rollback_fixture_"))
        _build_fixture(root)
        atexit.register(shutil.rmtree, root, ignore_errors=True)
        _FIXTURE_DIR = root
    return _FIXTURE_DIR


def make_workspace() -> tuple[Path, Path, Path]:
    """Create a temp workspace with a fresh memory.db + vectors.

    Returns (tmp, db, vectors). Nothing outside the temp directory is used.
    """
    template = _fixture_template()
    tmp = Path(tempfile.mkdtemp(prefix="gsm_rollback_test_"))
    db = tmp / "memory.db"
    shutil.copy2(template / "memory.db", db)
    vectors = tmp / "vectors"
    shutil.copytree(template / "vectors", vectors)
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


def make_opencode_db(
    path: Path,
    rows: list[tuple[str, str, int]],
    sessions: list[tuple[str, str | None]] | None = None,
) -> Path:
    """Create a minimal OpenCode database with messages and optional sessions."""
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
        if sessions is not None:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS session_v2 ("
                "id TEXT PRIMARY KEY, parent_id TEXT)"
            )
            conn.executemany(
                "INSERT OR REPLACE INTO session_v2(id, parent_id) VALUES (?, ?)",
                sessions,
            )
        conn.commit()
    finally:
        conn.close()
    return path
