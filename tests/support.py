"""Shared helpers for the Python test-suite.

Every test gets its own temporary database built from scratch with the schema of
the installed opencode-semantic-memory package (SQLiteStorage). The fixture is
seeded with a few memories and their vectors; the live memory.db, the live
vector index and user backups are never read or touched.
"""

from __future__ import annotations

import atexit
import hashlib
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "plugin" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from impl.attribution import attribute_response, snapshot_before  # noqa: E402
from impl.rollback import MemoryRollback  # noqa: E402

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


def insert_memory(
    conn: sqlite3.Connection,
    content: str,
    project: str = "test-project",
    *,
    category: str = "fact",
    commit: bool = True,
) -> int:
    cur = conn.execute(
        "INSERT INTO memories(source_file, project, category, content, content_hash, created_at) "
        "VALUES (?, ?, ?, ?, ?, datetime('now'))",
        (
            "opencode:session:test",
            project,
            category,
            content,
            hashlib.sha256((content or "").encode("utf-8")).hexdigest(),
        ),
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


def attributed_remember(
    conn: sqlite3.Connection,
    session: str | None,
    content: str,
    project: str = "test-project",
    *,
    category: str = "fact",
) -> int:
    """Simulate a proxy-intercepted ``remember`` tool call."""
    args = {"content": content, "category": category, "project": project}
    snap = snapshot_before(conn, "remember", args)
    if snap is None:
        raise AssertionError("remember must be tracked")
    existing = snap.get("dedup_id")
    if existing is not None:
        memory_id = int(existing)
    else:
        memory_id = insert_memory(conn, content, project, category=category)
    if session is not None:
        attribute_response(
            conn,
            snap,
            repr({"status": "stored", "memory_id": memory_id}),
            session,
        )
    return memory_id


def attributed_update(
    conn: sqlite3.Connection, session: str | None, memory_id: int, content: str
) -> None:
    """Simulate a proxy-intercepted ``edit_memory`` tool call."""
    snap = snapshot_before(conn, "edit_memory", {"memory_id": memory_id})
    if snap is None:
        raise AssertionError("edit_memory must be tracked")
    update_content(conn, memory_id, content)
    if session is not None:
        attribute_response(
            conn,
            snap,
            repr({"status": "updated", "memory_id": memory_id, "updated_fields": ["content"]}),
            session,
        )


def attributed_delete(
    conn: sqlite3.Connection, session: str | None, memory_id: int
) -> None:
    """Simulate a proxy-intercepted ``delete_memory`` tool call."""
    snap = snapshot_before(conn, "delete_memory", {"memory_id": memory_id})
    if snap is None:
        raise AssertionError("delete_memory must be tracked")
    delete_memory(conn, memory_id)
    if session is not None:
        attribute_response(
            conn,
            snap,
            repr({"status": "deleted", "memory_id": memory_id}),
            session,
        )


def attributed_archive(
    conn: sqlite3.Connection, session: str | None, memory_id: int, reason: str
) -> None:
    """Simulate a proxy-intercepted ``archive_memory`` tool call."""
    snap = snapshot_before(conn, "archive_memory", {"memory_id": memory_id})
    if snap is None:
        raise AssertionError("archive_memory must be tracked")
    archive_memory(conn, memory_id, reason)
    if session is not None:
        attribute_response(
            conn,
            snap,
            repr({"status": "archived", "memory_id": memory_id}),
            session,
        )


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
