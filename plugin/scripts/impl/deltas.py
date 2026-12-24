"""SQLite schema of the add-on: change log, state and meta.

Everything here is installed by ``scripts/install_deltas.py`` and is never
registered in the product's migrations or ``schema_version``. The product
keeps running on its own schema version; these are extra objects in the same
database.

Schema version of the add-on:

  1  interim implementation (memory_write_ctx without ts_ms/lease_ms,
     INSERT trigger deleting every reverted delta globally)
  2  trigger-based attribution with time-limited write context (lease)
  3  MCP proxy attribution: no triggers, no memory_write_ctx; the proxy
     writes memory_deltas itself after the memory tool returns
"""

from __future__ import annotations

import sqlite3

SCHEMA_VERSION = 3

# Milliseconds since the epoch by SQLite's own clock, so ordering never
# depends on the wall clock of a particular process.
NOW_MS = "CAST((julianday('now') - 2440587.5) * 86400000 AS INTEGER)"

# Trigger names used by schema versions 1 and 2. They are dropped by the
# version 3 installer and must never be recreated.
LEGACY_TRIGGER_NAMES: tuple[str, ...] = (
    "memories_delta_ai",
    "memories_delta_au",
    "memories_delta_ad",
)

# Table used by schema versions 1 and 2; dropped by the version 3 installer.
LEGACY_TABLE_NAMES: tuple[str, ...] = ("memory_write_ctx",)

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
_SEED_META = (
    f"INSERT INTO memory_rollback_meta(key, value) VALUES ('schema_version', '{SCHEMA_VERSION}') "
    "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
)


def delta_ddl() -> str:
    """Full idempotent DDL script for a fresh database.

    Also removes legacy triggers and ``memory_write_ctx`` so applying the
    schema directly always leaves a version 3 database.
    """
    parts: list[str] = [sql for _name, sql in TABLE_STATEMENTS]
    parts.extend(INDEX_STATEMENTS)
    parts.append(_SEED_STATE)
    parts.append(_SEED_META)
    for name in LEGACY_TRIGGER_NAMES:
        parts.append(f"DROP TRIGGER IF EXISTS {name}")
    for name in LEGACY_TABLE_NAMES:
        parts.append(f"DROP TABLE IF EXISTS {name}")
    return ";\n".join(p.strip().rstrip(";") for p in parts) + ";\n"


def apply_delta_schema(conn: sqlite3.Connection) -> None:
    """Create the add-on tables on ``conn`` (fresh or upgrade-ready)."""
    conn.executescript(delta_ddl())
