#!/usr/bin/env python3
"""Integration test for rollback/redo of persistent memory (ported 39 checks).

Runs against a temporary database created from scratch in a temp directory
(see tests/support.py). The live memory.db and the live vector index are never
touched.

Run with a Python 3.11+ interpreter from PATH where opencode-semantic-memory is installed.
  python -m unittest tests.test_memory_rollback -v
"""

from __future__ import annotations

import json
import shutil
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import support as S  # noqa: E402
from impl.deltas import apply_delta_schema  # noqa: E402
from impl.rollback import MemoryRollback  # noqa: E402

SESSION = "ses_rollback_test"


class MemoryRollbackTest(unittest.TestCase):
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

    def test_rollback_redo_commit_cycle(self) -> None:
        tool, conn = self.tool, self.conn
        before = tool.verify()
        with_vectors = sorted(set(range(1, 100)) - set(before["memories_without_vector"]))
        with_vectors = [i for i in with_vectors if S.row(conn, i) is not None]
        self.assertGreaterEqual(len(with_vectors), 3, with_vectors[:5])
        p_upd, p_del, p_arch = with_vectors[:3]
        originals = {i: dict(S.row(conn, i)) for i in (p_upd, p_del, p_arch)}

        boundary_ms = int(time.time() * 1000) - 1000  # before all test writes

        # --- writes a session makes inside the reverted range ---------------
        new_id = S.attributed_remember(conn, SESSION, "rollback probe alpha")
        S.attributed_update(conn, SESSION, p_upd, "rollback probe CHANGED")
        S.attributed_delete(conn, SESSION, p_del)
        S.attributed_archive(conn, SESSION, p_arch, "test archive")
        # Sleep across a whole second so created_ms separates the ranges.
        time.sleep(1.1)
        after_boundary = int(time.time() * 1000)
        time.sleep(0.05)
        outside_id = S.attributed_remember(
            conn, SESSION, "rollback probe AFTER boundary range"
        )

        deltas = conn.execute("SELECT * FROM memory_deltas ORDER BY seq").fetchall()
        ops = [d["op"] for d in deltas]
        self.assertEqual(len(deltas), 5, ops)
        self.assertTrue(all(d["session_id"] == SESSION for d in deltas), ops)

        # --- partial rollback: only the write made after the inner boundary --
        res = tool.rollback_since(after_boundary, session_id=SESSION)
        self.assertEqual(res.get("deltas"), 1)
        self.assertIsNone(S.row(conn, outside_id))
        self.assertIsNotNone(S.row(conn, new_id))
        self.assertEqual(S.row(conn, p_upd)["content"], "rollback probe CHANGED")
        self.assertEqual(tool.redo(session_id=SESSION).get("deltas"), 1)
        self.assertIsNotNone(S.row(conn, outside_id))

        # --- rollback to the boundary ---------------------------------------
        res = tool.rollback_since(boundary_ms, session_id=SESSION)
        self.assertEqual(res.get("deltas"), 5, json.dumps(res, default=str))
        st = tool.status()
        self.assertEqual((st["reverted"], st["deltas"]), (5, 0), st)

        self.assertIsNone(S.row(conn, new_id))
        got = S.row(conn, p_upd)
        self.assertIsNotNone(got)
        self.assertEqual(dict(got), originals[p_upd])
        got = S.row(conn, p_del)
        self.assertIsNotNone(got)
        self.assertEqual(dict(got), originals[p_del])
        got = S.row(conn, p_arch)
        self.assertIsNotNone(got)
        self.assertEqual(dict(got), originals[p_arch])
        self.assertIsNone(S.archived_row(conn, p_arch))

        vids = S.vector_ids(tool)
        self.assertNotIn(new_id, vids)
        self.assertTrue({p_upd, p_del, p_arch} <= vids, sorted({p_upd, p_del, p_arch} - vids))

        def expect_text(i: int) -> str:
            r = originals[i]
            return f"[{r['project']}] {r['content']}" if r["project"] else r["content"]

        for i in (p_upd, p_del, p_arch):
            self.assertEqual(S.vector_text(tool, i), expect_text(i), i)
        v = tool.verify()
        self.assertTrue(v["fts_ok"], v)
        self.assertFalse(v["orphan_vectors"], v["orphan_vectors"][:10])

        # --- redo ------------------------------------------------------------
        res = tool.redo(session_id=SESSION)
        self.assertEqual(res.get("deltas"), 5, res.get("deltas"))
        self.assertIsNotNone(S.row(conn, new_id))
        self.assertEqual(S.row(conn, p_upd)["content"], "rollback probe CHANGED")
        self.assertIsNone(S.row(conn, p_del))
        self.assertIsNone(S.row(conn, p_arch))
        got = S.archived_row(conn, p_arch)
        self.assertIsNotNone(got)
        self.assertEqual(got["archive_reason"], "test archive")
        vids = S.vector_ids(tool)
        self.assertIn(new_id, vids)
        text = S.vector_text(tool, p_upd)
        self.assertIsNotNone(text)
        self.assertIn("CHANGED", text)
        self.assertFalse({p_del, p_arch} & vids)
        self.assertEqual(tool.status()["reverted"], 0)
        v = tool.verify()
        self.assertFalse(v["orphan_vectors"], v["orphan_vectors"][:10])

        # --- rollback again, then a NEW insert of the same session closes the
        # --- redo branch ------------------------------------------------------
        tool.rollback_since(boundary_ms, session_id=SESSION)
        self.assertEqual(tool.status()["reverted"], 5)
        vids = S.vector_ids(tool)
        self.assertNotIn(new_id, vids)
        self.assertTrue({p_del, p_arch} <= vids)
        fresh = S.attributed_remember(conn, SESSION, "rollback probe epsilon")
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM memory_deltas WHERE reverted=1").fetchone()[0], 0
        )
        self.assertEqual(
            conn.execute(
                "SELECT COUNT(*) FROM memory_deltas WHERE memory_id=? AND op='INSERT'",
                (fresh,),
            ).fetchone()[0],
            1,
        )
        self.assertEqual(tool.redo(session_id=SESSION).get("deltas"), 0)

        # --- commit ----------------------------------------------------------
        st = tool.status()
        res = tool.commit(session_id=SESSION)
        self.assertEqual(res["deleted"], st["reverted"])
        self.assertEqual(tool.status()["reverted"], 0)

        # --- retention -------------------------------------------------------
        n_before = tool.status()["deltas"]
        S.attributed_remember(conn, SESSION, "rollback probe zeta")
        res = tool.gc(max_age_days=0)
        self.assertEqual(res["deleted"], n_before + 1, (res, n_before))

        v = tool.verify()
        self.assertFalse(v["orphan_vectors"], v["orphan_vectors"][:10])


if __name__ == "__main__":
    unittest.main(verbosity=2)
