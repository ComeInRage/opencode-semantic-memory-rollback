#!/usr/bin/env python3
"""Attribution tests for the MCP proxy: deltas are written from snapshots,
without database triggers or memory_write_ctx."""

from __future__ import annotations

import shutil
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import support as S  # noqa: E402
from impl.attribution import (  # noqa: E402
    attribute_response,
    is_tracked_tool,
    parse_tool_result,
    schema_is_current,
    snapshot_before,
)
from impl.deltas import apply_delta_schema  # noqa: E402
from impl.rollback import MemoryRollback  # noqa: E402


class AttributionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp, self.db, self.vectors = S.make_workspace()
        self.conn = S.connect(self.db)
        apply_delta_schema(self.conn)
        self.tool = MemoryRollback(
            self.db, self.vectors, opencode_db=self.tmp / "missing-opencode.db"
        )

    def tearDown(self) -> None:
        self.conn.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def deltas(self):
        return [dict(r) for r in self.conn.execute("SELECT * FROM memory_deltas ORDER BY seq")]

    def test_schema_has_no_triggers_or_write_ctx(self) -> None:
        self.assertTrue(schema_is_current(self.conn))
        tables = {
            r[0]
            for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        self.assertNotIn("memory_write_ctx", tables)
        triggers = {
            r[0]
            for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")
        }
        self.assertFalse({"memories_delta_ai", "memories_delta_au", "memories_delta_ad"} & triggers)

    def test_remember_insert_has_exact_session_and_row(self) -> None:
        mid = S.attributed_remember(self.conn, "ses_A", "attributed insert")
        deltas = self.deltas()
        self.assertEqual(len(deltas), 1)
        d = deltas[0]
        self.assertEqual((d["op"], d["memory_id"], d["session_id"]), ("INSERT", mid, "ses_A"))
        self.assertIsNone(d["old_json"])
        self.assertIn("attributed insert", d["new_json"])

    def test_duplicate_remember_creates_no_delta(self) -> None:
        first = S.attributed_remember(self.conn, "ses_A", "same content")
        second = S.attributed_remember(self.conn, "ses_B", "same content")
        self.assertEqual(first, second)
        deltas = self.deltas()
        self.assertEqual(len(deltas), 1)
        self.assertEqual(deltas[0]["memory_id"], first)
        self.assertEqual(deltas[0]["session_id"], "ses_A")
        self.assertIsNotNone(S.row(self.conn, first))

    def test_edit_memory_writes_update_and_rollback_restores(self) -> None:
        boundary = int(time.time() * 1000) - 1000
        mid = S.attributed_remember(self.conn, "ses_A", "before edit")
        S.attributed_update(self.conn, "ses_A", mid, "after edit")
        deltas = self.deltas()
        self.assertEqual([d["op"] for d in deltas], ["INSERT", "UPDATE"])
        upd = deltas[1]
        self.assertEqual(upd["session_id"], "ses_A")
        self.assertIn("before edit", upd["old_json"])
        self.assertIn("after edit", upd["new_json"])
        self.tool.rollback_since(boundary, session_id="ses_A")
        self.assertIsNone(S.row(self.conn, mid))

    def test_noop_edit_creates_no_delta(self) -> None:
        mid = S.insert_memory(self.conn, "unchanged")
        snap = snapshot_before(self.conn, "edit_memory", {"memory_id": mid})
        inserted = attribute_response(
            self.conn,
            snap,
            repr({"status": "updated", "memory_id": mid, "updated_fields": []}),
            "ses_A",
        )
        self.assertEqual(inserted, [])
        self.assertEqual(self.deltas(), [])

    def test_archive_and_delete_write_delete_deltas(self) -> None:
        p_arch, p_del = 1, 2
        old_arch = dict(S.row(self.conn, p_arch))
        old_del = dict(S.row(self.conn, p_del))
        S.attributed_archive(self.conn, "ses_A", p_arch, "test archive")
        S.attributed_delete(self.conn, "ses_A", p_del)
        deltas = self.deltas()
        self.assertEqual([d["op"] for d in deltas], ["DELETE", "DELETE"])
        self.assertEqual([d["memory_id"] for d in deltas], [p_arch, p_del])
        self.assertTrue(all(d["session_id"] == "ses_A" for d in deltas))
        self.assertTrue(all(d["new_json"] is None for d in deltas))
        self.assertIn(old_arch["content"], deltas[0]["old_json"])
        self.assertIn(old_del["content"], deltas[1]["old_json"])

    def test_set_reminder_update_and_create(self) -> None:
        mid = S.insert_memory(self.conn, "reminder target")
        snap = snapshot_before(self.conn, "set_reminder", {"memory_id": mid})
        self.conn.execute(
            "UPDATE memories SET reminder_at = '2030-01-01T00:00:00+00:00' WHERE id = ?",
            (mid,),
        )
        self.conn.commit()
        inserted = attribute_response(
            self.conn,
            snap,
            repr({"status": "reminder_set", "memory_id": mid}),
            "ses_A",
        )
        self.assertEqual([d["op"] for d in inserted], ["UPDATE"])
        self.assertEqual(inserted[0]["memory_id"], mid)

        snap = snapshot_before(
            self.conn,
            "set_reminder",
            {"content": "new reminder", "category": "reminder"},
        )
        new_id = S.insert_memory(self.conn, "new reminder", category="reminder")
        inserted = attribute_response(
            self.conn,
            snap,
            repr({"status": "reminder_created", "memory_id": new_id}),
            "ses_B",
        )
        self.assertEqual([d["op"] for d in inserted], ["INSERT"])
        self.assertEqual(inserted[0]["memory_id"], new_id)
        self.assertEqual(inserted[0]["session_id"], "ses_B")

    def test_update_tool_writes_update_only_when_row_changed(self) -> None:
        mid = 1
        snap = snapshot_before(self.conn, "resolve_blocker", {"memory_id": mid})
        inserted = attribute_response(
            self.conn, snap, repr({"status": "already_resolved", "memory_id": mid}), "ses_A"
        )
        self.assertEqual(inserted, [])

        snap = snapshot_before(self.conn, "resolve_blocker", {"memory_id": mid})
        self.conn.execute(
            "UPDATE memories SET resolved_at = '2030-01-01T00:00:00+00:00' WHERE id = ?",
            (mid,),
        )
        self.conn.commit()
        inserted = attribute_response(
            self.conn, snap, repr({"status": "resolved", "memory_id": mid}), "ses_A"
        )
        self.assertEqual([d["op"] for d in inserted], ["UPDATE"])
        self.assertEqual(inserted[0]["memory_id"], mid)

    def test_error_unknown_and_untracked_tools_create_no_delta(self) -> None:
        snap = snapshot_before(
            self.conn, "remember", {"content": "will fail", "category": "fact"}
        )
        self.assertEqual(
            attribute_response(self.conn, snap, "{'error': 'failed'}", "ses_A"), []
        )
        self.assertEqual(
            attribute_response(self.conn, snap, "Error: boom", "ses_A"), []
        )
        self.assertEqual(
            attribute_response(self.conn, snap, "not a dict", "ses_A"), []
        )
        self.assertIsNone(snapshot_before(self.conn, "recall", {"query": "x"}))
        self.assertIsNone(snapshot_before(self.conn, "workflow", {"action": "x"}))
        self.assertFalse(is_tracked_tool("recall"))
        self.assertTrue(is_tracked_tool("memory_remember"))
        self.assertIsNone(parse_tool_result("Error: x"))
        self.assertEqual(self.deltas(), [])

    def test_schema_guard_prevents_deltas_without_current_schema(self) -> None:
        snap = snapshot_before(
            self.conn, "remember", {"content": "guarded", "category": "fact"}
        )
        self.conn.execute(
            "UPDATE memory_rollback_meta SET value = '999' WHERE key = 'schema_version'"
        )
        self.assertFalse(schema_is_current(self.conn))
        mid = S.insert_memory(self.conn, "guarded")
        self.assertEqual(
            attribute_response(
                self.conn, snap, repr({"status": "stored", "memory_id": mid}), "ses_A"
            ),
            [],
        )
        self.assertEqual(self.deltas(), [])
        self.conn.execute(
            "UPDATE memory_rollback_meta SET value = '1' WHERE key = 'schema_version'"
        )
        self.assertTrue(schema_is_current(self.conn))

    def test_insert_closes_only_same_session_branch(self) -> None:
        boundary = int(time.time() * 1000) - 1000
        S.attributed_remember(self.conn, "ses_A", "A probe")
        res = self.tool.rollback_since(boundary, session_id="ses_A")
        self.assertEqual(res["deltas"], 1)
        self.assertEqual(self.tool.status()["reverted"], 1)

        # A write of another session must NOT touch A's redo branch.
        S.attributed_remember(self.conn, "ses_B", "B probe")
        self.assertEqual(self.tool.status()["reverted"], 1)

        # A background write (outside the proxy) must NOT touch the branch either.
        S.insert_memory(self.conn, "background probe")
        self.assertEqual(self.tool.status()["reverted"], 1)

        # A write of the same session closes its own branch.
        fresh = S.attributed_remember(self.conn, "ses_A", "A new write")
        self.assertEqual(self.tool.status()["reverted"], 0)
        rows = self.conn.execute(
            "SELECT memory_id, op, session_id FROM memory_deltas WHERE memory_id = ?",
            (fresh,),
        ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["session_id"], "ses_A")

    def test_bulk_archive_explicit_ids_and_filter_fallback(self) -> None:
        target = 1
        old = dict(S.row(self.conn, target))
        snap = snapshot_before(self.conn, "bulk_archive", {"memory_ids": [target]})
        S.archive_memory(self.conn, target, "bulk")
        inserted = attribute_response(
            self.conn,
            snap,
            repr({"status": "archived", "archived_count": 1}),
            "ses_A",
        )
        self.assertEqual([d["op"] for d in inserted], ["DELETE"])
        self.assertEqual(inserted[0]["memory_id"], target)
        self.assertIn(old["content"], inserted[0]["old_json"])
        self.assertIsNone(
            snapshot_before(self.conn, "bulk_archive", {"category": "fact"})
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
