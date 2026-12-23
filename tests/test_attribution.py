#!/usr/bin/env python3
"""Attribution tests: write context, lease, trigger scoping, rollback suppression."""

from __future__ import annotations

import shutil
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import support as S  # noqa: E402
from ghmem_rollback.deltas import apply_delta_schema  # noqa: E402
from ghmem_rollback.rollback import MemoryRollback  # noqa: E402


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

    def test_fresh_mark_stamps_insert_update_delete(self) -> None:
        self.assertTrue(S.acquire_ctx(self.conn, "ses_A"))
        mid = S.insert_memory(self.conn, "attributed insert")
        S.update_content(self.conn, mid, "attributed update")
        S.delete_memory(self.conn, mid)
        deltas = self.deltas()
        self.assertEqual([d["op"] for d in deltas], ["INSERT", "UPDATE", "DELETE"])
        self.assertTrue(all(d["session_id"] == "ses_A" for d in deltas), deltas)

    def test_no_mark_gives_null_session(self) -> None:
        S.insert_memory(self.conn, "unmarked insert")
        d = self.deltas()
        self.assertEqual(len(d), 1)
        self.assertIsNone(d[0]["session_id"])

    def test_stale_lease_is_ignored_by_trigger(self) -> None:
        self.assertTrue(S.acquire_ctx(self.conn, "ses_A", lease_ms=1))
        time.sleep(0.05)
        S.insert_memory(self.conn, "after lease expiry")
        d = self.deltas()
        self.assertEqual(len(d), 1)
        self.assertIsNone(d[0]["session_id"])
        # An expired mark can also be taken by another session.
        self.assertTrue(S.acquire_ctx(self.conn, "ses_B", lease_ms=60000))
        row = self.conn.execute("SELECT session_id FROM memory_write_ctx WHERE id=1").fetchone()
        self.assertEqual(row["session_id"], "ses_B")

    def test_cas_second_session_cannot_overwrite_fresh_mark(self) -> None:
        self.assertTrue(S.acquire_ctx(self.conn, "ses_A", lease_ms=60000))
        self.assertFalse(S.acquire_ctx(self.conn, "ses_B", lease_ms=60000))
        row = self.conn.execute("SELECT session_id FROM memory_write_ctx WHERE id=1").fetchone()
        self.assertEqual(row["session_id"], "ses_A")
        # B cannot release A's mark.
        self.assertFalse(S.release_ctx(self.conn, "ses_B"))
        row = self.conn.execute("SELECT session_id FROM memory_write_ctx WHERE id=1").fetchone()
        self.assertEqual(row["session_id"], "ses_A")
        self.assertTrue(S.release_ctx(self.conn, "ses_A"))
        self.assertTrue(S.acquire_ctx(self.conn, "ses_B", lease_ms=60000))

    def test_active_rollback_suppresses_deltas(self) -> None:
        self.assertTrue(S.acquire_ctx(self.conn, "ses_A"))
        mid = S.insert_memory(self.conn, "first")
        self.assertEqual(len(self.deltas()), 1)
        self.conn.execute("UPDATE memory_rollback_state SET active = 1 WHERE id = 1")
        S.update_content(self.conn, mid, "changed during rollback")
        S.insert_memory(self.conn, "inserted during rollback")
        S.delete_memory(self.conn, mid)
        self.assertEqual(len(self.deltas()), 1)
        self.conn.execute("UPDATE memory_rollback_state SET active = 0 WHERE id = 1")
        S.insert_memory(self.conn, "after rollback")
        self.assertEqual(len(self.deltas()), 2)

    def test_insert_closes_only_same_session_branch(self) -> None:
        boundary = int(time.time() * 1000) - 1000
        self.assertTrue(S.acquire_ctx(self.conn, "ses_A"))
        S.insert_memory(self.conn, "A probe")
        res = self.tool.rollback_since(boundary, session_id="ses_A")
        self.assertEqual(res["deltas"], 1)
        self.assertEqual(self.tool.status()["reverted"], 1)

        # A write of another session must NOT touch A's redo branch.
        self.assertTrue(S.release_ctx(self.conn, "ses_A"))
        self.assertTrue(S.acquire_ctx(self.conn, "ses_B"))
        S.insert_memory(self.conn, "B probe")
        self.assertEqual(self.tool.status()["reverted"], 1)
        self.assertTrue(S.release_ctx(self.conn, "ses_B"))

        # An unmarked write must NOT touch the branch either.
        S.insert_memory(self.conn, "background probe")
        self.assertEqual(self.tool.status()["reverted"], 1)

        # A write of the same session closes its own branch.
        self.assertTrue(S.acquire_ctx(self.conn, "ses_A"))
        fresh = S.insert_memory(self.conn, "A new write")
        self.assertEqual(self.tool.status()["reverted"], 0)
        rows = self.conn.execute(
            "SELECT memory_id, op, session_id FROM memory_deltas WHERE memory_id = ?",
            (fresh,),
        ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["session_id"], "ses_A")


if __name__ == "__main__":
    unittest.main(verbosity=2)
