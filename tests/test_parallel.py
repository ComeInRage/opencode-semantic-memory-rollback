#!/usr/bin/env python3
"""Parallel-session scenarios: independent branches, background ownership,
boundary moves, redo conflicts."""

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


class ParallelSessionsTest(unittest.TestCase):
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

    def test_rollback_of_A_does_not_touch_B(self) -> None:
        boundary = int(time.time() * 1000) - 1000
        self.assertTrue(S.acquire_ctx(self.conn, "ses_A"))
        a1 = S.insert_memory(self.conn, "A one")
        self.assertTrue(S.release_ctx(self.conn, "ses_A"))

        self.assertTrue(S.acquire_ctx(self.conn, "ses_B"))
        b1 = S.insert_memory(self.conn, "B one")
        S.update_content(self.conn, b1, "B one changed")
        b2 = S.insert_memory(self.conn, "B two")
        self.assertTrue(S.release_ctx(self.conn, "ses_B"))

        res = self.tool.rollback_since(boundary, session_id="ses_A")
        self.assertEqual(res["deltas"], 1)
        self.assertIsNone(S.row(self.conn, a1))
        self.assertIsNotNone(S.row(self.conn, b1))
        self.assertEqual(S.row(self.conn, b1)["content"], "B one changed")
        self.assertIsNotNone(S.row(self.conn, b2))
        st = self.tool.status()
        self.assertEqual(st["reverted"], 1)
        self.assertEqual(st["reverted_branches"], {"ses_A": 1})

        # B's deltas are still active; A's redo restores only A's memory.
        res = self.tool.redo(session_id="ses_A")
        self.assertEqual(res["deltas"], 1)
        self.assertIsNotNone(S.row(self.conn, a1))
        self.assertEqual(self.tool.status()["reverted"], 0)

    def test_background_delta_is_left_untouched_by_rollback(self) -> None:
        boundary = int(time.time() * 1000) - 1000
        bg = S.insert_memory(self.conn, "background change")
        self.assertTrue(S.acquire_ctx(self.conn, "ses_A"))
        a1 = S.insert_memory(self.conn, "A probe")
        self.assertTrue(S.release_ctx(self.conn, "ses_A"))
        self.assertTrue(S.acquire_ctx(self.conn, "ses_B"))
        b1 = S.insert_memory(self.conn, "B probe")
        self.assertTrue(S.release_ctx(self.conn, "ses_B"))

        res_a = self.tool.rollback_since(boundary, session_id="ses_A")
        self.assertEqual(res_a["deltas"], 1)  # only A's own probe
        self.assertIsNotNone(S.row(self.conn, bg))
        self.assertIsNone(S.row(self.conn, a1))
        self.assertIsNotNone(S.row(self.conn, b1))

        res_b = self.tool.rollback_since(boundary, session_id="ses_B")
        self.assertEqual(res_b["deltas"], 1)  # only B's own probe
        self.assertIsNotNone(S.row(self.conn, bg))
        self.assertIsNone(S.row(self.conn, b1))
        self.assertEqual(
            self.tool.status()["reverted_branches"], {"ses_A": 1, "ses_B": 1}
        )
        bg_delta = self.conn.execute(
            "SELECT reverted, reverted_by FROM memory_deltas WHERE memory_id = ? AND op='INSERT'",
            (bg,),
        ).fetchone()
        self.assertEqual((bg_delta["reverted"], bg_delta["reverted_by"]), (0, None))

        res = self.tool.redo(session_id="ses_A")
        self.assertEqual(res["deltas"], 1)
        self.assertIsNotNone(S.row(self.conn, bg))
        self.assertIsNotNone(S.row(self.conn, a1))
        self.assertIsNone(S.row(self.conn, b1))

        res = self.tool.redo(session_id="ses_B")
        self.assertEqual(res["deltas"], 1)
        self.assertIsNotNone(S.row(self.conn, b1))
        self.assertIsNotNone(S.row(self.conn, bg))
        self.assertEqual(self.tool.status()["reverted"], 0)

    def test_subagent_deltas_belong_to_root_session(self) -> None:
        now = int(time.time() * 1000)
        opencode = S.make_opencode_db(
            self.tmp / "opencode.db",
            [
                ("msg_root", "ses_root", now - 2000),
                ("msg_child", "ses_child", now - 2000),
            ],
            sessions=[
                ("ses_root", None),
                ("ses_child", "ses_root"),
                ("ses_grandchild", "ses_child"),
                ("ses_other", None),
            ],
        )
        tool = MemoryRollback(self.db, self.vectors, opencode_db=opencode)
        boundary = now - 1000

        self.assertEqual(tool.session_root("ses_grandchild"), "ses_root")
        self.assertEqual(tool.session_root("ses_other"), "ses_other")

        self.assertTrue(S.acquire_ctx(self.conn, "ses_child"))
        child_id = S.insert_memory(self.conn, "child probe")
        self.assertTrue(S.release_ctx(self.conn, "ses_child"))
        self.assertTrue(S.acquire_ctx(self.conn, "ses_grandchild"))
        grandchild_id = S.insert_memory(self.conn, "grandchild probe")
        self.assertTrue(S.release_ctx(self.conn, "ses_grandchild"))
        self.assertTrue(S.acquire_ctx(self.conn, "ses_root"))
        root_id = S.insert_memory(self.conn, "root probe")
        self.assertTrue(S.release_ctx(self.conn, "ses_root"))
        self.assertTrue(S.acquire_ctx(self.conn, "ses_other"))
        other_id = S.insert_memory(self.conn, "other session probe")
        self.assertTrue(S.release_ctx(self.conn, "ses_other"))

        res = tool.rollback_since(boundary, session_id="ses_root")
        self.assertEqual(res["deltas"], 3)
        for mid in (root_id, child_id, grandchild_id):
            self.assertIsNone(S.row(self.conn, mid))
        self.assertIsNotNone(S.row(self.conn, other_id))
        self.assertEqual(tool.status()["reverted_branches"], {"ses_root": 3})

        # Redo requested through a subagent id resolves to the same root branch.
        res = tool.redo(session_id="ses_grandchild")
        self.assertEqual(res["deltas"], 3)
        for mid in (root_id, child_id, grandchild_id, other_id):
            self.assertIsNotNone(S.row(self.conn, mid))

        # A message from a subagent is a valid boundary for the root session.
        res = tool.rollback_to_message("msg_child", session_id="ses_root")
        self.assertEqual(res["deltas"], 3)
        self.assertIsNone(S.row(self.conn, child_id))
        self.assertIsNotNone(S.row(self.conn, other_id))

    def test_boundary_moves_converge(self) -> None:
        self.assertTrue(S.acquire_ctx(self.conn, "ses_A"))
        m1 = S.insert_memory(self.conn, "message one")
        time.sleep(1.1)
        m2 = S.insert_memory(self.conn, "message two")
        time.sleep(1.1)
        m3 = S.insert_memory(self.conn, "message three")
        created = {
            r["memory_id"]: r["created_ms"]
            for r in self.conn.execute(
                "SELECT memory_id, created_ms FROM memory_deltas WHERE op='INSERT'"
            )
        }
        boundary0 = created[m1]
        mid = created[m2]
        late = created[m3] + 1

        # Roll back everything.
        res = self.tool.rollback_since(boundary0, session_id="ses_A")
        self.assertEqual(res["deltas"], 3)
        for m in (m1, m2, m3):
            self.assertIsNone(S.row(self.conn, m))

        # Move the boundary right: m1 comes back, m2/m3 stay rolled back.
        res = self.tool.rollback_since(mid, session_id="ses_A")
        self.assertEqual(res["replayed_before"], 3)
        self.assertEqual(res["deltas"], 2)
        self.assertIsNotNone(S.row(self.conn, m1))
        self.assertIsNone(S.row(self.conn, m2))
        self.assertIsNone(S.row(self.conn, m3))
        self.assertEqual(self.tool.status()["reverted_branches"], {"ses_A": 2})

        # Move the boundary past everything: all three are back.
        res = self.tool.rollback_since(late, session_id="ses_A")
        self.assertEqual(res["replayed_before"], 2)
        self.assertEqual(res["deltas"], 0)
        for m in (m1, m2, m3):
            self.assertIsNotNone(S.row(self.conn, m))
        self.assertEqual(self.tool.status()["reverted"], 0)

        # And back to mid again.
        res = self.tool.rollback_since(mid, session_id="ses_A")
        self.assertEqual(res["deltas"], 2)
        self.assertIsNotNone(S.row(self.conn, m1))
        self.assertIsNone(S.row(self.conn, m2))
        self.assertIsNone(S.row(self.conn, m3))

    def test_redo_conflict_keeps_delta_reverted(self) -> None:
        boundary = int(time.time() * 1000) - 1000
        self.assertTrue(S.acquire_ctx(self.conn, "ses_A"))
        a1 = S.insert_memory(self.conn, "A original")
        res = self.tool.rollback_since(boundary, session_id="ses_A")
        self.assertEqual(res["deltas"], 1)
        self.assertIsNone(S.row(self.conn, a1))

        # Another writer occupies the same id with different content.
        self.assertTrue(S.release_ctx(self.conn, "ses_A"))
        self.conn.execute(
            "INSERT INTO memories(id, source_file, project, category, content, created_at) "
            "VALUES (?, ?, ?, 'fact', ?, datetime('now'))",
            (a1, "other:source", "other-project", "occupied by another row"),
        )
        self.conn.commit()

        res = self.tool.redo(session_id="ses_A")
        self.assertEqual(res["deltas"], 0)
        self.assertEqual(len(res["conflicts"]), 1)
        self.assertEqual(S.row(self.conn, a1)["content"], "occupied by another row")
        self.assertEqual(self.tool.status()["reverted"], 1)

        # Once the occupying row is gone, the same redo succeeds.
        S.delete_memory(self.conn, a1)
        res = self.tool.redo(session_id="ses_A")
        self.assertEqual(res["deltas"], 1)
        self.assertEqual(res["conflicts"], [])
        self.assertEqual(S.row(self.conn, a1)["content"], "A original")
        self.assertEqual(self.tool.status()["reverted"], 0)

    def test_background_write_during_tool_call_gets_session(self) -> None:
        # While a tool call holds the mark, a background insert is stamped with
        # that session (documented residual risk, accepted by the plan).
        self.assertTrue(S.acquire_ctx(self.conn, "ses_A"))
        S.insert_memory(self.conn, "background insert during call")
        d = self.conn.execute(
            "SELECT session_id FROM memory_deltas ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        self.assertEqual(d["session_id"], "ses_A")


if __name__ == "__main__":
    unittest.main(verbosity=2)
