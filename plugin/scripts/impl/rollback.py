"""Rollback / redo of persistent memory driven by OpenCode session revert.

SQLite is the source of truth. Every change to ``memories`` is logged by
triggers in ``memory_deltas`` (see ``deltas.py``). This module replays that
log backwards (rollback) or forwards again (redo).

A session tree is identified by its root session: OpenCode subagents carry a
``parent_id`` and belong to the root session, so their deltas roll back and
redo together with it. Deltas whose ``session_id`` is NULL are background
changes and are never rolled back automatically.

Ordering rule that keeps SQLite and LanceDB in sync:

1. All SQLite work happens in ONE transaction. Either every inverse operation
   is applied or none is. For a boundary move the previous redo branch of the
   session is replayed and the new rollback is applied in the same
   transaction, so no intermediate state is visible.
2. The vector work is recorded in ``memory_rollback_state.pending_json``
   inside the same transaction.
3. Only after that transaction commits are vectors touched, through the public
   classes of the installed product: ``VectorStorage.delete_ids`` for rows
   that no longer exist and ``EmbeddingEngine`` + ``add_batch`` (upsert on
   ``mem_<id>``) for rows that must exist.
4. If the vector step fails, ``pending_json`` stays and the next run (or
   ``--repair``) completes it first, so SQLite and LanceDB cannot stay apart
   for longer than one interrupted run.

The tool never writes a vector for a memory row that does not exist and never
leaves a ``mem_<id>`` vector for a row that was removed.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .deltas import (
    ARCHIVE_COLUMNS,
    MEMORY_COLUMNS,
    SCHEMA_VERSION,
    TEXT_COLUMNS,
)
from .paths import opencode_db_path

logger = logging.getLogger(__name__)


class RollbackError(RuntimeError):
    """A rollback / redo could not be completed; nothing was changed."""


@dataclass
class VectorWork:
    """Vector operations still to do for a set of memory ids."""

    delete: set[int] = field(default_factory=set)
    upsert: set[int] = field(default_factory=set)

    def as_dict(self) -> dict[str, list[int]]:
        return {"delete": sorted(self.delete), "upsert": sorted(self.upsert)}

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "VectorWork":
        work = cls()
        if data:
            work.delete = {int(x) for x in data.get("delete", [])}
            work.upsert = {int(x) for x in data.get("upsert", [])}
        return work


def embedding_text(row: dict[str, Any]) -> str:
    """Same text the embedding worker embeds for this memory row."""
    project = row.get("project")
    content = row.get("content") or ""
    return f"[{project}] {content}" if project else content


class MemoryRollback:
    """Rollback, redo and maintenance of the ``memory_deltas`` log."""

    def __init__(
        self,
        db_path: Path,
        vectors_path: Path,
        *,
        opencode_db: Path | None = None,
        busy_timeout_s: float = 30.0,
    ) -> None:
        self.db_path = Path(db_path)
        self.vectors_path = Path(vectors_path)
        self.opencode_db = (
            Path(opencode_db) if opencode_db else opencode_db_path()
        )
        self.busy_timeout_s = busy_timeout_s
        self._vectors: Any = None
        self._embeddings: Any = None

    # ------------------------------------------------------------------ #
    # Connections and helpers
    # ------------------------------------------------------------------ #

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            self.db_path, timeout=self.busy_timeout_s, isolation_level=None
        )
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout={int(self.busy_timeout_s * 1000)}")
        return conn

    def _has_delta_schema(self, conn: sqlite3.Connection) -> bool:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'memory_deltas'"
        ).fetchone()
        return row is not None

    @staticmethod
    def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
        return (
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
            ).fetchone()
            is not None
        )

    def _vectors_api(self) -> Any:
        if self._vectors is None:
            from opencode_memory.storage.vectors import VectorStorage

            self._vectors = VectorStorage(self.vectors_path)
        return self._vectors

    def _embed(self, texts: list[str]) -> list[list[float]]:
        if self._embeddings is None:
            from opencode_memory.ingestion.embeddings import EmbeddingEngine

            self._embeddings = EmbeddingEngine()
        return self._embeddings.embed_batch(texts)

    def message_time(self, message_id: str) -> tuple[int, str | None]:
        """Creation time (ms) and session of an OpenCode message."""
        if not self.opencode_db.is_file():
            raise RollbackError(f"OpenCode database not found: {self.opencode_db}")
        conn = sqlite3.connect(f"file:{self.opencode_db.as_posix()}?mode=ro", uri=True)
        try:
            row = conn.execute(
                "SELECT time_created, session_id FROM session_message WHERE id = ?",
                (message_id,),
            ).fetchone()
        except sqlite3.Error as exc:
            raise RollbackError(f"cannot read OpenCode database: {exc}") from exc
        finally:
            conn.close()
        if not row:
            raise RollbackError(
                f"Message {message_id} not found in {self.opencode_db}; "
                "the boundary cannot be located, nothing was changed"
            )
        return int(row[0]), row[1]

    def _session_parents(self) -> dict[str, str | None]:
        """Map OpenCode session id -> parent id (empty when unavailable)."""
        if not self.opencode_db.is_file():
            return {}
        try:
            conn = sqlite3.connect(
                f"file:{self.opencode_db.as_posix()}?mode=ro", uri=True
            )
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

    @staticmethod
    def _root_from_parents(
        parents: dict[str, str | None], session_id: str
    ) -> str:
        current = session_id
        seen: set[str] = set()
        while current in parents and parents[current] and current not in seen:
            seen.add(current)
            parent = parents[current]
            if parent == current:
                break
            current = parent
        return current

    def session_scope(self, session_id: str | None) -> tuple[str | None, set[str]]:
        """Return (root session, root + all its subagent sessions).

        Without a readable OpenCode database the session is its own root and
        the only member of its scope.
        """
        if not session_id:
            return None, set()
        parents = self._session_parents()
        root = self._root_from_parents(parents, session_id)
        family = {root, session_id}
        for sid in parents:
            if self._root_from_parents(parents, sid) == root:
                family.add(sid)
        return root, family

    def session_root(self, session_id: str | None) -> str | None:
        return self.session_scope(session_id)[0]

    # ------------------------------------------------------------------ #
    # Row helpers
    # ------------------------------------------------------------------ #

    @staticmethod
    def _columns_of(row_json: dict[str, Any]) -> list[str]:
        return [c for c in MEMORY_COLUMNS if c in row_json]

    def _row(self, conn: sqlite3.Connection, memory_id: int) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT * FROM memories WHERE id = ?", (memory_id,)
        ).fetchone()
        return dict(row) if row is not None else None

    def _snapshot(
        self, conn: sqlite3.Connection, ids: set[int]
    ) -> dict[int, dict[str, Any] | None]:
        return {int(i): self._row(conn, int(i)) for i in ids}

    @staticmethod
    def _plan_work(
        before: dict[int, dict[str, Any] | None],
        after: dict[int, dict[str, Any] | None],
    ) -> VectorWork:
        """Vector work from how the row images changed between two snapshots."""
        work = VectorWork()
        for mid in set(before) | set(after):
            b, a = before.get(mid), after.get(mid)
            if b is not None and a is None:
                work.delete.add(mid)
            elif b is None and a is not None:
                work.upsert.add(mid)
            elif b is not None and a is not None and any(
                b.get(c) != a.get(c) for c in TEXT_COLUMNS
            ):
                work.upsert.add(mid)
        return work

    def _insert_row(self, conn: sqlite3.Connection, row_json: dict[str, Any]) -> None:
        cols = self._columns_of(row_json)
        placeholders = ", ".join("?" for _ in cols)
        conn.execute(
            f"INSERT INTO memories({', '.join(cols)}) VALUES ({placeholders})",
            [row_json[c] for c in cols],
        )

    def _restore_row(self, conn: sqlite3.Connection, row_json: dict[str, Any]) -> None:
        """Put the row back exactly as it was, whether or not it still exists."""
        exists = conn.execute(
            "SELECT 1 FROM memories WHERE id = ?", (row_json["id"],)
        ).fetchone()
        if exists:
            self._update_row(conn, row_json)
        else:
            self._insert_row(conn, row_json)

    def _update_row(self, conn: sqlite3.Connection, row_json: dict[str, Any]) -> None:
        cols = [c for c in MEMORY_COLUMNS if c in row_json and c != "id"]
        assignments = ", ".join(f"{c} = ?" for c in cols)
        cur = conn.execute(
            f"UPDATE memories SET {assignments} WHERE id = ?",
            [*[row_json[c] for c in cols], row_json["id"]],
        )
        if cur.rowcount != 1:
            raise RollbackError(f"memory {row_json['id']} disappeared during rollback")

    def _delete_row(self, conn: sqlite3.Connection, memory_id: int) -> None:
        conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))

    def _take_archive(
        self, conn: sqlite3.Connection, memory_id: int
    ) -> dict[str, Any] | None:
        """Read and remove the soft-delete copy of a memory, if there is one."""
        if not self._table_exists(conn, "archived_memories"):
            return None
        row = conn.execute(
            "SELECT * FROM archived_memories WHERE id = ?", (memory_id,)
        ).fetchone()
        if not row:
            return None
        conn.execute("DELETE FROM archived_memories WHERE id = ?", (memory_id,))
        return {k: row[k] for k in row.keys()}

    def _put_archive(self, conn: sqlite3.Connection, archive: dict[str, Any]) -> None:
        if not self._table_exists(conn, "archived_memories"):
            return
        cols = [c for c in ARCHIVE_COLUMNS if c in archive]
        placeholders = ", ".join("?" for _ in cols)
        conn.execute(
            f"INSERT OR REPLACE INTO archived_memories({', '.join(cols)}) "
            f"VALUES ({placeholders})",
            [archive[c] for c in cols],
        )

    # ------------------------------------------------------------------ #
    # Pending vector repair
    # ------------------------------------------------------------------ #

    def _load_pending(self, conn: sqlite3.Connection) -> VectorWork:
        row = conn.execute(
            "SELECT pending_json FROM memory_rollback_state WHERE id = 1"
        ).fetchone()
        if not row or not row["pending_json"]:
            return VectorWork()
        return VectorWork.from_dict(json.loads(row["pending_json"]))

    def _save_pending(self, work: VectorWork) -> None:
        conn = self._connect()
        try:
            conn.execute(
                "UPDATE memory_rollback_state SET pending_json = ? WHERE id = 1",
                (json.dumps(work.as_dict()) if (work.delete or work.upsert) else None,),
            )
        finally:
            conn.close()

    def repair_pending(self) -> dict[str, Any]:
        """Finish vector work left over by an interrupted run."""
        conn = self._connect()
        try:
            if not self._has_delta_schema(conn):
                return {"repaired": False, "reason": "memory_deltas schema missing"}
            work = self._load_pending(conn)
        finally:
            conn.close()
        if not work.delete and not work.upsert:
            return {"repaired": False, "reason": "nothing pending"}
        self._apply_vectors(work)
        self._save_pending(VectorWork())
        return {"repaired": True, **work.as_dict()}

    # ------------------------------------------------------------------ #
    # Vector phase
    # ------------------------------------------------------------------ #

    def _apply_vectors(self, work: VectorWork) -> None:
        """Bring LanceDB in line with the committed SQLite state.

        Every id is re-checked against SQLite first, so a repaired or retried
        run can never delete the vector of a live row or add a vector for a
        row that is gone.
        """
        vectors = self._vectors_api()
        conn = self._connect()
        try:
            live = {
                int(r[0])
                for r in conn.execute("SELECT id FROM memories").fetchall()
            }
        finally:
            conn.close()

        to_delete = sorted(i for i in work.delete if i not in live)
        if to_delete:
            vectors.delete_ids([f"mem_{i}" for i in to_delete])

        to_upsert = sorted(i for i in work.upsert if i in live)
        for i in sorted(i for i in work.upsert if i not in live):
            # The row is gone again: make sure no vector is left behind.
            vectors.delete_ids([f"mem_{i}"])
        if to_upsert:
            conn = self._connect()
            try:
                rows = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT id, project, content FROM memories "
                        f"WHERE id IN ({', '.join('?' for _ in to_upsert)})",
                        to_upsert,
                    ).fetchall()
                ]
            finally:
                conn.close()
            texts = [embedding_text(r) for r in rows]
            vecs = self._embed(texts)
            vectors.add_batch(
                [
                    {"id": f"mem_{r['id']}", "memory_id": r["id"], "text": t, "vector": v}
                    for r, t, v in zip(rows, texts, vecs, strict=True)
                ]
            )

    # ------------------------------------------------------------------ #
    # Transaction helpers
    # ------------------------------------------------------------------ #

    @staticmethod
    def _branch_rows(
        conn: sqlite3.Connection,
        session_id: str | None,
        family: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        if session_id is None:
            rows = conn.execute(
                "SELECT seq, op, memory_id, old_json, new_json, note "
                "FROM memory_deltas WHERE reverted = 1 ORDER BY seq"
            ).fetchall()
        else:
            ids = sorted(family or {session_id})
            placeholders = ", ".join("?" for _ in ids)
            rows = conn.execute(
                "SELECT seq, op, memory_id, old_json, new_json, note "
                f"FROM memory_deltas WHERE reverted = 1 AND reverted_by IN ({placeholders}) "
                "ORDER BY seq",
                tuple(ids),
            ).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def _unmark(conn: sqlite3.Connection, seq: int) -> None:
        conn.execute(
            "UPDATE memory_deltas SET reverted = 0, reverted_at = NULL, "
            "reverted_by = NULL, note = NULL WHERE seq = ?",
            (seq,),
        )

    @staticmethod
    def _same_row(existing: dict[str, Any], wanted: dict[str, Any]) -> bool:
        """Whether an existing row is already the row the INSERT brought."""
        if existing.get("content_hash") is not None and wanted.get("content_hash") is not None:
            return existing["content_hash"] == wanted["content_hash"]
        return existing.get("content") == wanted.get("content")

    def _apply_redo_in_txn(
        self,
        conn: sqlite3.Connection,
        session_id: str | None,
        family: set[str] | None = None,
    ) -> tuple[list[dict[str, Any]], list[int]]:
        """Replay the redo branch of ``session_id``; returns (applied, conflicts)."""
        branch = self._branch_rows(conn, session_id, family)
        applied: list[dict[str, Any]] = []
        conflicts: list[int] = []
        for d in branch:
            new = json.loads(d["new_json"]) if d["new_json"] else None
            mid = int(d["memory_id"])
            if d["op"] == "INSERT":
                existing = self._row(conn, mid)
                if existing is not None:
                    if self._same_row(existing, new):
                        self._unmark(conn, d["seq"])
                        applied.append(d)
                    else:
                        conflicts.append(int(d["seq"]))
                        logger.warning(
                            "redo conflict: memory id %s is occupied by another row (delta seq %s)",
                            mid,
                            d["seq"],
                        )
                    continue
                self._insert_row(conn, new)
            elif d["op"] == "DELETE":
                note = json.loads(d["note"]) if d["note"] else {}
                if note.get("archive"):
                    self._put_archive(conn, note["archive"])
                self._delete_row(conn, mid)
            else:  # UPDATE
                self._restore_row(conn, new)
            self._unmark(conn, d["seq"])
            applied.append(d)
        return applied, conflicts

    def _apply_rollback_in_txn(
        self,
        conn: sqlite3.Connection,
        boundary_ms: int,
        session_id: str | None,
        family: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Roll back deltas of this session tree at/after ``boundary_ms``.

        Deltas without a session (background work, manual CLI, failed
        attribution) are deliberately left untouched.
        """
        deltas: list[dict[str, Any]] = []
        if session_id is not None:
            ids = sorted(family or {session_id})
            if ids:
                placeholders = ", ".join("?" for _ in ids)
                deltas = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT seq, op, memory_id, old_json, new_json FROM memory_deltas "
                        "WHERE reverted = 0 AND created_ms >= ? "
                        f"AND session_id IN ({placeholders}) ORDER BY seq DESC",
                        (boundary_ms, *ids),
                    ).fetchall()
                ]
        now_iso = datetime.now(UTC).isoformat()
        for d in deltas:
            old = json.loads(d["old_json"]) if d["old_json"] else None
            mid = int(d["memory_id"])
            if d["op"] == "INSERT":
                self._delete_row(conn, mid)
            elif d["op"] == "DELETE":
                self._restore_row(conn, old)
                archive = self._take_archive(conn, mid)
                if archive is not None:
                    conn.execute(
                        "UPDATE memory_deltas SET note = ? WHERE seq = ?",
                        (json.dumps({"archive": archive}), d["seq"]),
                    )
            else:  # UPDATE
                self._restore_row(conn, old)
            conn.execute(
                "UPDATE memory_deltas SET reverted = 1, reverted_at = ?, reverted_by = ? "
                "WHERE seq = ?",
                (now_iso, session_id, d["seq"]),
            )
        return deltas

    @staticmethod
    def _rollback_ids(
        conn: sqlite3.Connection,
        boundary_ms: int,
        session_id: str | None,
        family: set[str] | None = None,
    ) -> set[int]:
        ids: set[int] = set()
        if session_id is None:
            for r in conn.execute(
                "SELECT memory_id FROM memory_deltas WHERE reverted = 1"
            ):
                ids.add(int(r[0]))
            return ids
        members = sorted(family or {session_id})
        placeholders = ", ".join("?" for _ in members)
        for r in conn.execute(
            "SELECT memory_id FROM memory_deltas WHERE reverted = 1 "
            f"AND reverted_by IN ({placeholders})",
            tuple(members),
        ):
            ids.add(int(r[0]))
        for r in conn.execute(
            "SELECT memory_id FROM memory_deltas WHERE created_ms >= ? "
            f"AND session_id IN ({placeholders})",
            (boundary_ms, *members),
        ):
            ids.add(int(r[0]))
        return ids

    # ------------------------------------------------------------------ #
    # Operations
    # ------------------------------------------------------------------ #

    def rollback_to_message(
        self,
        message_id: str,
        *,
        session_id: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Undo memory changes made at/after ``message_id`` for its session tree."""
        boundary_ms, message_session = self.message_time(message_id)
        requested_root = self.session_root(session_id)
        message_root = self.session_root(message_session)
        if requested_root and message_root and requested_root != message_root:
            raise RollbackError(
                f"message {message_id} belongs to session {message_root}, "
                f"not {requested_root}; nothing was changed"
            )
        session = requested_root or message_root
        if not session:
            raise RollbackError(
                f"message {message_id} has no session; pass --session explicitly"
            )
        return self._rollback_unified(boundary_ms, session, dry_run=dry_run)

    def rollback_since(
        self,
        boundary_ms: int,
        *,
        session_id: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Undo memory changes at/after an explicit boundary (ms)."""
        return self._rollback_unified(boundary_ms, session_id, dry_run=dry_run)

    def _rollback_unified(
        self, boundary_ms: int, session_id: str | None, *, dry_run: bool
    ) -> dict[str, Any]:
        if not dry_run:
            self.repair_pending()
        root, family = self.session_scope(session_id)
        conn = self._connect()
        try:
            if not self._has_delta_schema(conn):
                raise RollbackError(
                    "memory_deltas is not installed in this database; "
                    "run scripts/install_deltas.py first"
                )
            ids = self._rollback_ids(conn, boundary_ms, root, family)
            before = self._snapshot(conn, ids)
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute("UPDATE memory_rollback_state SET active = 1 WHERE id = 1")
                replayed, conflicts = self._apply_redo_in_txn(conn, root, family)
                deltas = self._apply_rollback_in_txn(conn, boundary_ms, root, family)
                after = self._snapshot(conn, set(before))
                work = self._plan_work(before, after)
                pending = (
                    json.dumps(work.as_dict())
                    if (work.delete or work.upsert)
                    else None
                )
                conn.execute(
                    "UPDATE memory_rollback_state SET active = 0, pending_json = ? "
                    "WHERE id = 1",
                    (pending,),
                )
                if dry_run:
                    conn.execute("ROLLBACK")
                else:
                    conn.execute("COMMIT")
            except BaseException:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
        finally:
            conn.close()

        result = self._summary(
            "dry-run" if dry_run else "rollback", deltas, root, boundary_ms
        )
        result["replayed_before"] = len(replayed)
        result["conflicts"] = conflicts
        result["dry_run"] = dry_run
        if dry_run:
            result["vectors"] = work.as_dict()
            return result
        return self._finish(result, work)

    def redo(
        self,
        *,
        session_id: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Replay reverted deltas of ``session_id``'s branch forward again."""
        if not dry_run:
            self.repair_pending()
        root, family = self.session_scope(session_id)
        conn = self._connect()
        try:
            if not self._has_delta_schema(conn):
                raise RollbackError(
                    "memory_deltas is not installed in this database; "
                    "run scripts/install_deltas.py first"
                )
            ids = {
                int(d["memory_id"])
                for d in self._branch_rows(conn, root, family)
            }
            before = self._snapshot(conn, ids)
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute("UPDATE memory_rollback_state SET active = 1 WHERE id = 1")
                applied, conflicts = self._apply_redo_in_txn(conn, root, family)
                after = self._snapshot(conn, set(before))
                work = self._plan_work(before, after)
                pending = (
                    json.dumps(work.as_dict())
                    if (work.delete or work.upsert)
                    else None
                )
                conn.execute(
                    "UPDATE memory_rollback_state SET active = 0, pending_json = ? "
                    "WHERE id = 1",
                    (pending,),
                )
                if dry_run:
                    conn.execute("ROLLBACK")
                else:
                    conn.execute("COMMIT")
            except BaseException:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
        finally:
            conn.close()

        result = self._summary(
            "dry-run" if dry_run else "redo", applied, root, None, reverted=True
        )
        result["conflicts"] = conflicts
        result["dry_run"] = dry_run
        if dry_run:
            result["vectors"] = work.as_dict()
            return result
        return self._finish(result, work)

    def commit(self, *, session_id: str | None = None) -> dict[str, Any]:
        """Give up the redo branch of ``session_id`` for good."""
        self.repair_pending()
        root, family = self.session_scope(session_id)
        conn = self._connect()
        try:
            if root is None:
                cur = conn.execute(
                    "DELETE FROM memory_deltas WHERE reverted = 1"
                )
            else:
                members = sorted(family or {root})
                placeholders = ", ".join("?" for _ in members)
                cur = conn.execute(
                    "DELETE FROM memory_deltas WHERE reverted = 1 "
                    f"AND reverted_by IN ({placeholders})",
                    tuple(members),
                )
            deleted = cur.rowcount
        finally:
            conn.close()
        return {"operation": "commit", "session_id": root, "deleted": deleted}

    def gc(self, *, max_age_days: int = 30) -> dict[str, Any]:
        """Drop applied deltas older than the retention window.

        Reverted deltas (redo branches) are never removed by GC.
        """
        cutoff_ms = int((datetime.now(UTC).timestamp() - max_age_days * 86400) * 1000)
        conn = self._connect()
        try:
            cur = conn.execute(
                "DELETE FROM memory_deltas WHERE reverted = 0 AND created_ms < ?",
                (cutoff_ms,),
            )
            deleted = cur.rowcount
        finally:
            conn.close()
        return {"max_age_days": max_age_days, "deleted": deleted}

    def status(self) -> dict[str, Any]:
        conn = self._connect()
        try:
            if not self._has_delta_schema(conn):
                return {"installed": False}
            counts = {
                r["reverted"]: r["n"]
                for r in conn.execute(
                    "SELECT reverted, COUNT(*) AS n FROM memory_deltas GROUP BY reverted"
                )
            }
            oldest = conn.execute("SELECT MIN(created_ms) FROM memory_deltas").fetchone()[0]
            null_session = conn.execute(
                "SELECT COUNT(*) FROM memory_deltas WHERE session_id IS NULL"
            ).fetchone()[0]
            branches = {
                r[0] or "": r[1]
                for r in conn.execute(
                    "SELECT reverted_by, COUNT(*) FROM memory_deltas "
                    "WHERE reverted = 1 GROUP BY reverted_by"
                )
            }
            pending = self._load_pending(conn)
            triggers = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'trigger' "
                    "AND name LIKE 'memories_delta_%'"
                )
            }
            schema_version = None
            if self._table_exists(conn, "memory_rollback_meta"):
                row = conn.execute(
                    "SELECT value FROM memory_rollback_meta WHERE key = 'schema_version'"
                ).fetchone()
                if row:
                    schema_version = int(row[0])
            ctx: dict[str, Any] = {}
            if self._table_exists(conn, "memory_write_ctx"):
                row = conn.execute(
                    "SELECT session_id, ts_ms, lease_ms FROM memory_write_ctx WHERE id = 1"
                ).fetchone()
                if row:
                    now_ms = conn.execute(
                        "SELECT CAST((julianday('now') - 2440587.5) * 86400000 AS INTEGER)"
                    ).fetchone()[0]
                    fresh = bool(
                        row["session_id"]
                        and row["ts_ms"] is not None
                        and row["ts_ms"] + (row["lease_ms"] or 60000) >= now_ms
                    )
                    ctx = {
                        "session_id": row["session_id"],
                        "ts_ms": row["ts_ms"],
                        "lease_ms": row["lease_ms"],
                        "fresh": fresh,
                    }
        finally:
            conn.close()
        return {
            "installed": True,
            "schema_version": schema_version,
            "expected_schema_version": SCHEMA_VERSION,
            "deltas": counts.get(0, 0),
            "reverted": counts.get(1, 0),
            "unattributed": null_session,
            "reverted_branches": branches,
            "oldest_ms": oldest,
            "pending_vectors": pending.as_dict(),
            "triggers": sorted(triggers),
            "write_ctx": ctx,
        }

    # ------------------------------------------------------------------ #
    # Consistency check
    # ------------------------------------------------------------------ #

    def verify(self) -> dict[str, Any]:
        """Compare SQLite rows with ``mem_<id>`` vectors."""
        conn = self._connect()
        try:
            live = {int(r[0]) for r in conn.execute("SELECT id FROM memories")}
            fts = conn.execute("SELECT count(*) FROM memories_fts").fetchone()[0]
        finally:
            conn.close()
        vector_ids = {
            int(i[len("mem_"):])
            for i in self._vectors_api().iter_ids(prefix="mem_")
            if i[len("mem_"):].isdigit()
        }
        return {
            "memories": len(live),
            "fts_rows": fts,
            "fts_ok": fts == len(live),
            "memory_vectors": len(vector_ids),
            "orphan_vectors": sorted(vector_ids - live),
            "memories_without_vector": sorted(live - vector_ids),
        }

    # ------------------------------------------------------------------ #
    # Internals
    # ------------------------------------------------------------------ #

    @staticmethod
    def _summary(
        kind: str,
        deltas: list[dict[str, Any]],
        session_id: str | None,
        boundary_ms: int | None,
        *,
        reverted: bool = False,
    ) -> dict[str, Any]:
        ops: dict[str, int] = {}
        for d in deltas:
            ops[d["op"]] = ops.get(d["op"], 0) + 1
        return {
            "operation": kind,
            "session_id": session_id,
            "boundary_ms": boundary_ms,
            "deltas": len(deltas),
            "by_op": ops,
            "memory_ids": sorted({int(d["memory_id"]) for d in deltas}),
            "reverted": reverted,
        }

    def _finish(self, result: dict[str, Any], work: VectorWork) -> dict[str, Any]:
        result["vectors"] = work.as_dict()
        if not (work.delete or work.upsert):
            return result
        try:
            self._apply_vectors(work)
            self._save_pending(VectorWork())
        except Exception as exc:  # noqa: BLE001 - SQLite is committed, report drift
            result["vector_error"] = repr(exc)
            result["pending_repair"] = True
            logger.error("vector phase failed, left for repair: %r", exc)
        return result
