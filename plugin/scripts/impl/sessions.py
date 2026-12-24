"""OpenCode session tree helpers shared by the proxy and rollback code.

A session tree is identified by its root session: OpenCode subagents carry a
``parent_id`` and belong to the root session. Reading ``opencode.db`` is always
best-effort and read-only; without a readable database a session is its own
root and the only member of its scope.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path


def read_session_parents(opencode_db: Path) -> dict[str, str | None]:
    """Map OpenCode session id -> parent id (empty when unavailable)."""
    if not opencode_db.is_file():
        return {}
    try:
        conn = sqlite3.connect(f"file:{opencode_db.as_posix()}?mode=ro", uri=True)
    except sqlite3.Error:
        return {}
    try:
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        table = (
            "session_v2"
            if "session_v2" in tables
            else ("session" if "session" in tables else None)
        )
        if table is None:
            return {}
        rows = conn.execute(f"SELECT id, parent_id FROM {table}").fetchall()
        return {
            str(r[0]): (str(r[1]) if r[1] else None)
            for r in rows
            if r[0] is not None
        }
    except sqlite3.Error:
        return {}
    finally:
        conn.close()


def root_from_parents(parents: dict[str, str | None], session_id: str) -> str:
    current = session_id
    seen: set[str] = set()
    while current in parents and parents[current] and current not in seen:
        seen.add(current)
        parent = parents[current]
        if parent == current:
            break
        current = parent
    return current


def session_scope(
    opencode_db: Path, session_id: str | None
) -> tuple[str | None, set[str]]:
    """Return (root session, root + all its subagent sessions)."""
    if not session_id:
        return None, set()
    parents = read_session_parents(opencode_db)
    root = root_from_parents(parents, session_id)
    family = {root, session_id}
    for sid in parents:
        if root_from_parents(parents, sid) == root:
            family.add(sid)
    return root, family


def session_root(opencode_db: Path, session_id: str | None) -> str | None:
    return session_scope(opencode_db, session_id)[0]
