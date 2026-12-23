"""SQLite schema of the add-on: change log, write context, state, meta.

Everything here is installed by ``scripts/install_deltas.py`` and is never
registered in the product's migrations or ``schema_version``. The product
keeps running on its own schema version; these are extra objects in the same
database.

Schema version of the add-on:

  1  interim implementation (memory_write_ctx without ts_ms/lease_ms,
     INSERT trigger deleting every reverted delta globally)
  2  this add-on: time-limited write context (lease), redo branch closed only
     by a write of the same session, own version in memory_rollback_meta
"""

from __future__ import annotations

import sqlite3

SCHEMA_VERSION = 2

# Milliseconds since the epoch by SQLite's own clock, so ordering never
# depends on the wall clock of a particular process.
NOW_MS = "CAST((julianday('now') - 2440587.5) * 86400000 AS INTEGER)"

NOT_ROLLING = (
    "COALESCE((SELECT active FROM memory_rollback_state WHERE id = 1), 0) = 0"
)

# Session id of the currently running memory-writing tool call, or NULL when
# there is no mark or the mark's lease has expired.
FRESH = (
    "(SELECT c.session_id FROM memory_write_ctx c "
    "WHERE c.id = 1 AND c.session_id IS NOT NULL AND c.ts_ms IS NOT NULL "
    f"AND c.ts_ms + COALESCE(c.lease_ms, 60000) >= {NOW_MS})"
)

# Columns of the product's ``memories`` table captured in every delta.
MEMORY_COLUMNS: tuple[str, ...] = (
    "id",
    "source_file",
    "source_line",
    "project",
    "category",
    "content",
    "what",
    "why",
    "learned",
    "created_at",
    "expires_at",
    "resolved_at",
    "embedding_id",
    "reminder_at",
    "recurrence",
    "queue_item_id",
    "last_reviewed_at",
    "review_interval_days",
    "concepts_extracted_at",
    "consolidated_at",
    "concept_propagated_at",
    "content_hash",
    "encoder_version",
    "tier",
    "provisional",
    "reinforcement",
    "pinned",
    "owner",
    "visibility",
    "visibility_group",
    "concept_extraction_attempts",
)

# Columns that change the embedded text of a memory.
TEXT_COLUMNS: frozenset[str] = frozenset({"content", "what", "why", "learned", "project"})

ARCHIVE_COLUMNS: tuple[str, ...] = (
    "id",
    "source_file",
    "source_line",
    "category",
    "content",
    "what",
    "why",
    "learned",
    "created_at",
    "expires_at",
    "resolved_at",
    "archived_at",
    "archive_reason",
)

TABLE_STATEMENTS: tuple[tuple[str, str], ...] = (
    (
        "memory_deltas",
        """
        CREATE TABLE IF NOT EXISTS memory_deltas (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            op TEXT NOT NULL CHECK (op IN ('INSERT', 'UPDATE', 'DELETE')),
            memory_id INTEGER NOT NULL,
            old_json TEXT,
            new_json TEXT,
            session_id TEXT,
            created_ms INTEGER NOT NULL,
            reverted INTEGER NOT NULL DEFAULT 0 CHECK (reverted IN (0, 1)),
            reverted_at TEXT,
            reverted_by TEXT,
            note TEXT
        )
        """,
    ),
    (
        "memory_write_ctx",
        """
        CREATE TABLE IF NOT EXISTS memory_write_ctx (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            session_id TEXT,
            ts_ms INTEGER,
            lease_ms INTEGER
        )
        """,
    ),
    (
        "memory_rollback_state",
        """
        CREATE TABLE IF NOT EXISTS memory_rollback_state (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            active INTEGER NOT NULL DEFAULT 0 CHECK (active IN (0, 1)),
            pending_json TEXT
        )
        """,
    ),
    (
        "memory_rollback_meta",
        """
        CREATE TABLE IF NOT EXISTS memory_rollback_meta (
            key TEXT PRIMARY KEY,
            value TEXT
        )
        """,
    ),
)

INDEX_STATEMENTS: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS idx_memory_deltas_created ON memory_deltas(created_ms)",
    "CREATE INDEX IF NOT EXISTS idx_memory_deltas_session ON memory_deltas(session_id, created_ms)",
    "CREATE INDEX IF NOT EXISTS idx_memory_deltas_memory ON memory_deltas(memory_id, reverted)",
)

_SEED_STATE = (
    "INSERT OR IGNORE INTO memory_rollback_state(id, active) VALUES (1, 0)"
)
_SEED_CTX = (
    "INSERT OR IGNORE INTO memory_write_ctx(id, session_id, ts_ms, lease_ms) "
    "VALUES (1, NULL, NULL, NULL)"
)


def _json_object(prefix: str) -> str:
    args = ", ".join(f"'{c}', {prefix}.{c}" for c in MEMORY_COLUMNS)
    return f"json_object({args})"


def trigger_statements() -> dict[str, str]:
    """CREATE TRIGGER statements (without DROP), keyed by trigger name."""
    new_json = _json_object("new")
    old_json = _json_object("old")
    insert_row = (
        "INSERT INTO memory_deltas(op, memory_id, old_json, new_json, session_id, created_ms) "
        f"VALUES ({{op}}, {{mid}}, {{old}}, {{new}}, {FRESH}, {NOW_MS})"
    )

    ai = "\n".join(
        [
            "CREATE TRIGGER memories_delta_ai AFTER INSERT ON memories",
            f"WHEN {NOT_ROLLING}",
            "BEGIN",
            "    -- A write of session X closes the redo branch of X only.",
            "    DELETE FROM memory_deltas",
            f"     WHERE reverted = 1 AND reverted_by IS NOT NULL AND reverted_by = {FRESH};",
            "    "
            + insert_row.format(
                op="'INSERT'", mid="new.id", old="NULL", new=new_json
            )
            + ";",
            "END",
        ]
    )
    au = "\n".join(
        [
            "CREATE TRIGGER memories_delta_au AFTER UPDATE ON memories",
            f"WHEN {NOT_ROLLING}",
            "BEGIN",
            "    "
            + insert_row.format(
                op="'UPDATE'", mid="old.id", old=old_json, new=new_json
            )
            + ";",
            "END",
        ]
    )
    ad = "\n".join(
        [
            "CREATE TRIGGER memories_delta_ad AFTER DELETE ON memories",
            f"WHEN {NOT_ROLLING}",
            "BEGIN",
            "    "
            + insert_row.format(op="'DELETE'", mid="old.id", old=old_json, new="NULL")
            + ";",
            "END",
        ]
    )
    return {
        "memories_delta_ai": ai,
        "memories_delta_au": au,
        "memories_delta_ad": ad,
    }


TRIGGER_NAMES: tuple[str, ...] = tuple(trigger_statements().keys())


def delta_ddl() -> str:
    """Full idempotent DDL script for a fresh database (drops/recreates triggers)."""
    parts: list[str] = [sql for _name, sql in TABLE_STATEMENTS]
    parts.extend(INDEX_STATEMENTS)
    parts.append(_SEED_STATE)
    parts.append(_SEED_CTX)
    for name, sql in trigger_statements().items():
        parts.append(f"DROP TRIGGER IF EXISTS {name}")
        parts.append(sql)
    return ";\n".join(p.strip().rstrip(";") for p in parts) + ";\n"


def apply_delta_schema(conn: sqlite3.Connection) -> None:
    """Create the add-on tables/triggers on ``conn`` (fresh or upgrade-ready)."""
    conn.executescript(delta_ddl())


# --------------------------------------------------------------------------- #
# Write context (CAS acquire / owner release)
# --------------------------------------------------------------------------- #

CAS_ACQUIRE_SQL = f"""
INSERT INTO memory_write_ctx(id, session_id, ts_ms, lease_ms)
VALUES (1, ?, {NOW_MS}, ?)
ON CONFLICT(id) DO UPDATE SET
    session_id = excluded.session_id,
    ts_ms = excluded.ts_ms,
    lease_ms = excluded.lease_ms
WHERE memory_write_ctx.session_id IS NULL
   OR memory_write_ctx.session_id = excluded.session_id
   OR memory_write_ctx.ts_ms IS NULL
   OR memory_write_ctx.ts_ms + COALESCE(memory_write_ctx.lease_ms, 60000) < excluded.ts_ms
"""

RELEASE_CTX_SQL = (
    "UPDATE memory_write_ctx SET session_id = NULL, ts_ms = NULL, lease_ms = NULL "
    "WHERE id = 1 AND session_id = ?"
)


def acquire_write_ctx(
    conn: sqlite3.Connection, session_id: str, lease_ms: int = 60000
) -> bool:
    """Try to mark ``session_id`` as the writer (conditional swap).

    Returns True when the mark now belongs to this session, False when another
    fresh mark is held (or a mark of another session is still valid).
    """
    cur = conn.execute(CAS_ACQUIRE_SQL, (session_id, int(lease_ms)))
    conn.commit()
    return cur.rowcount > 0


def release_write_ctx(conn: sqlite3.Connection, session_id: str) -> bool:
    """Clear the mark, but only if it still belongs to ``session_id``."""
    cur = conn.execute(RELEASE_CTX_SQL, (session_id,))
    conn.commit()
    return cur.rowcount > 0
