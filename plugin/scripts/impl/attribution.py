"""Attribution of memory tool calls to an OpenCode session.

The MCP proxy uses this module after a memory tool has returned: it takes a
snapshot of the affected ``memories`` rows before forwarding the call, reads
the rows again after the response, and writes the corresponding delta with
the exact session id. No SQLite triggers are involved.

Every function is best-effort and safe to call with malformed input: an
unknown tool, an error response, an unparsable result or an ambiguous change
produces no delta.
"""

from __future__ import annotations

import ast
import hashlib
import json
import sqlite3
from typing import Any

from .deltas import (
    LEGACY_TABLE_NAMES,
    LEGACY_TRIGGER_NAMES,
    MEMORY_COLUMNS,
    NOW_MS,
    SCHEMA_VERSION,
)

# Tools whose memory changes are tracked in schema version 3.
TRACKED_TOOLS: frozenset[str] = frozenset(
    {
        "remember",
        "edit_memory",
        "archive_memory",
        "delete_memory",
        "bulk_archive",
        "set_reminder",
        "clear_reminder",
        "advance_reminder",
        "mark_procedure_reviewed",
        "set_review_interval",
        "resolve_blocker",
        "unresolve_blocker",
        "mark_feedback_addressed",
        "log_session",
    }
)

# Tools that only update an existing row identified by ``memory_id``.
UPDATE_TOOLS: frozenset[str] = frozenset(
    {
        "edit_memory",
        "clear_reminder",
        "advance_reminder",
        "mark_procedure_reviewed",
        "set_review_interval",
        "resolve_blocker",
        "unresolve_blocker",
        "mark_feedback_addressed",
    }
)


def normalize_tool_name(tool: str) -> str:
    """Return the raw memory tool name without OpenCode's server prefix."""
    name = (tool or "").strip()
    if name.startswith("memory_"):
        name = name[len("memory_") :]
    elif name.startswith("memory."):
        name = name[len("memory.") :]
    return name


def is_tracked_tool(tool: str) -> bool:
    return normalize_tool_name(tool) in TRACKED_TOOLS


def _int_id(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
        return number if number > 0 else None
    return None


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
        ).fetchone()
        is not None
    )


def schema_is_v3(conn: sqlite3.Connection) -> bool:
    """True when the add-on schema is current and legacy objects are gone."""
    if not _table_exists(conn, "memory_deltas"):
        return False
    if not _table_exists(conn, "memory_rollback_meta"):
        return False
    for name in LEGACY_TABLE_NAMES:
        if _table_exists(conn, name):
            return False
    placeholders = ", ".join("?" for _ in LEGACY_TRIGGER_NAMES)
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'trigger' "
        f"AND name IN ({placeholders}) LIMIT 1",
        LEGACY_TRIGGER_NAMES,
    ).fetchone()
    if row is not None:
        return False
    row = conn.execute(
        "SELECT value FROM memory_rollback_meta WHERE key = 'schema_version'"
    ).fetchone()
    return bool(row and str(row[0]) == str(SCHEMA_VERSION))


def _content_hash(content: Any) -> str:
    return hashlib.sha256((content or "").encode("utf-8")).hexdigest()


def _get_row(conn: sqlite3.Connection, memory_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
    if row is None:
        return None
    return dict(row)


def _row_json(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {col: row.get(col) for col in MEMORY_COLUMNS}


def _max_id(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COALESCE(MAX(id), 0) FROM memories").fetchone()
    return int(row[0] or 0)


def _dedup_id(conn: sqlite3.Connection, category: Any, content: Any) -> int | None:
    if not isinstance(category, str) or not isinstance(content, str):
        return None
    row = conn.execute(
        "SELECT id FROM memories WHERE category = ? AND content_hash = ? LIMIT 1",
        (category, _content_hash(content)),
    ).fetchone()
    return int(row[0]) if row is not None else None


def snapshot_before(
    conn: sqlite3.Connection, tool: str, args: Any
) -> dict[str, Any] | None:
    """Capture the state needed to attribute one tool call.

    Returns ``None`` for tools/arguments that are not tracked. Raises on a
    database error; the proxy treats that as "forward without attribution".
    """
    name = normalize_tool_name(tool)
    if name not in TRACKED_TOOLS:
        return None
    if not isinstance(args, dict):
        args = {}

    snapshot: dict[str, Any] = {
        "tool": name,
        "args": args,
        "rows": {},
        "dedup_id": None,
        "max_id": _max_id(conn),
    }

    if name == "remember":
        snapshot["dedup_id"] = _dedup_id(
            conn, args.get("category"), args.get("content")
        )
        return snapshot

    if name == "set_reminder":
        memory_id = _int_id(args.get("memory_id"))
        if memory_id is not None:
            snapshot["rows"][memory_id] = _get_row(conn, memory_id)
            return snapshot
        if args.get("content") is not None:
            snapshot["dedup_id"] = _dedup_id(conn, "reminder", args.get("content"))
            return snapshot
        return snapshot

    if name == "bulk_archive":
        raw_ids = args.get("memory_ids")
        if not isinstance(raw_ids, list) or not raw_ids:
            return None
        ids = [mid for mid in (_int_id(v) for v in raw_ids) if mid is not None]
        if not ids:
            return None
        for mid in dict.fromkeys(ids):
            snapshot["rows"][mid] = _get_row(conn, mid)
        return snapshot

    if name == "log_session":
        return snapshot

    memory_id = _int_id(args.get("memory_id"))
    if memory_id is None:
        return None
    snapshot["rows"][memory_id] = _get_row(conn, memory_id)
    return snapshot


def parse_tool_result(text: Any) -> dict[str, Any] | None:
    """Parse the text payload of an MCP memory tool result.

    The product returns Python ``str(dict)`` for most tools and JSON for a few
    dispatchers. Only dict-shaped successful results are accepted.
    """
    if not isinstance(text, str):
        return None
    raw = text.strip()
    if not raw or raw.startswith("Error:"):
        return None
    value: Any
    try:
        value = json.loads(raw)
    except (ValueError, TypeError):
        try:
            value = ast.literal_eval(raw)
        except (ValueError, SyntaxError, TypeError):
            return None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            return None
    if not isinstance(value, dict):
        return None
    if value.get("error"):
        return None
    return value


def _changed(old: dict[str, Any] | None, new: dict[str, Any] | None) -> bool:
    if old is None or new is None:
        return old is not new
    return any(old.get(col) != new.get(col) for col in MEMORY_COLUMNS)


def _delta(
    op: str,
    memory_id: int,
    old: dict[str, Any] | None,
    new: dict[str, Any] | None,
) -> dict[str, Any]:
    return {"op": op, "memory_id": int(memory_id), "old": old, "new": new}


def _build_deltas(
    conn: sqlite3.Connection,
    snapshot: dict[str, Any],
    payload: dict[str, Any],
) -> list[dict[str, Any]]:
    tool = snapshot["tool"]
    args = snapshot["args"]
    rows: dict[int, dict[str, Any] | None] = snapshot["rows"]
    deltas: list[dict[str, Any]] = []

    if tool == "remember":
        if payload.get("status") != "stored":
            return []
        memory_id = _int_id(payload.get("memory_id"))
        if memory_id is None:
            return []
        # Duplicate remember returns an existing id and changes nothing.
        if snapshot.get("dedup_id") == memory_id:
            return []
        if memory_id <= int(snapshot.get("max_id") or 0):
            return []
        new = _get_row(conn, memory_id)
        if new is None:
            return []
        return [_delta("INSERT", memory_id, None, new)]

    if tool == "log_session":
        if payload.get("status") != "logged":
            return []
        memory_id = _int_id(payload.get("memory_id"))
        if memory_id is None or memory_id <= int(snapshot.get("max_id") or 0):
            return []
        new = _get_row(conn, memory_id)
        if new is None:
            return []
        return [_delta("INSERT", memory_id, None, new)]

    if tool == "set_reminder":
        status = payload.get("status")
        memory_id = _int_id(payload.get("memory_id"))
        if status == "reminder_set":
            memory_id = memory_id or _int_id(args.get("memory_id"))
            if memory_id is None:
                return []
            old = rows.get(memory_id)
            if old is None:
                return []
            new = _get_row(conn, memory_id)
            if new is None or not _changed(old, new):
                return []
            return [_delta("UPDATE", memory_id, old, new)]
        if status == "reminder_created":
            if memory_id is None:
                return []
            if snapshot.get("dedup_id") == memory_id:
                return []
            if memory_id <= int(snapshot.get("max_id") or 0):
                return []
            new = _get_row(conn, memory_id)
            if new is None:
                return []
            return [_delta("INSERT", memory_id, None, new)]
        return []

    if tool == "bulk_archive":
        if payload.get("status") != "archived":
            return []
        for memory_id, old in rows.items():
            if old is None:
                continue
            if _get_row(conn, memory_id) is not None:
                continue
            if not _table_exists(conn, "archived_memories"):
                continue
            archived = conn.execute(
                "SELECT 1 FROM archived_memories WHERE id = ?", (memory_id,)
            ).fetchone()
            if archived is not None:
                deltas.append(_delta("DELETE", memory_id, old, None))
        return deltas

    if tool == "archive_memory":
        if payload.get("status") != "archived":
            return []
        memory_id = _int_id(payload.get("memory_id")) or _int_id(args.get("memory_id"))
        if memory_id is None:
            return []
        old = rows.get(memory_id)
        if old is None or _get_row(conn, memory_id) is not None:
            return []
        return [_delta("DELETE", memory_id, old, None)]

    if tool == "delete_memory":
        if payload.get("status") != "deleted":
            return []
        memory_id = _int_id(payload.get("memory_id")) or _int_id(args.get("memory_id"))
        if memory_id is None:
            return []
        old = rows.get(memory_id)
        if old is None or _get_row(conn, memory_id) is not None:
            return []
        return [_delta("DELETE", memory_id, old, None)]

    if tool in UPDATE_TOOLS:
        memory_id = _int_id(payload.get("memory_id")) or _int_id(args.get("memory_id"))
        if memory_id is None:
            return []
        old = rows.get(memory_id)
        if old is None:
            return []
        new = _get_row(conn, memory_id)
        if new is None or not _changed(old, new):
            return []
        return [_delta("UPDATE", memory_id, old, new)]

    return []


def attribute_response(
    conn: sqlite3.Connection,
    snapshot: dict[str, Any] | None,
    response_text: Any,
    session_id: str | None,
) -> list[dict[str, Any]]:
    """Write deltas for a successful tool response in one transaction.

    Returns the inserted delta rows (with ``seq``) or ``[]`` when nothing is
    attributable. The caller must hold the cross-process rollback lock.
    """
    if not snapshot or not session_id:
        return []
    if not schema_is_v3(conn):
        return []
    payload = parse_tool_result(response_text)
    if payload is None:
        return []

    conn.execute("BEGIN IMMEDIATE")
    try:
        deltas = _build_deltas(conn, snapshot, payload)
        inserted: list[dict[str, Any]] = []
        for item in deltas:
            old_json = (
                json.dumps(item["old"], ensure_ascii=False, sort_keys=True)
                if item["old"] is not None
                else None
            )
            new_json = (
                json.dumps(item["new"], ensure_ascii=False, sort_keys=True)
                if item["new"] is not None
                else None
            )
            if item["op"] == "INSERT":
                # A new memory of this session closes only its own redo branch.
                conn.execute(
                    "DELETE FROM memory_deltas WHERE reverted = 1 "
                    "AND reverted_by IS NOT NULL AND reverted_by = ?",
                    (session_id,),
                )
            cur = conn.execute(
                "INSERT INTO memory_deltas"
                "(op, memory_id, old_json, new_json, session_id, created_ms) "
                f"VALUES (?, ?, ?, ?, ?, {NOW_MS})",
                (
                    item["op"],
                    item["memory_id"],
                    old_json,
                    new_json,
                    session_id,
                ),
            )
            inserted.append(
                {
                    "seq": int(cur.lastrowid),
                    "op": item["op"],
                    "memory_id": item["memory_id"],
                    "session_id": session_id,
                    "old_json": old_json,
                    "new_json": new_json,
                }
            )
        conn.execute("COMMIT")
        return inserted
    except BaseException:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
