#!/usr/bin/env python3
"""CLI, lock file, auto-backup rotation, pending vector work."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import support as S  # noqa: E402
from ghmem_rollback.backup import auto_backup  # noqa: E402
from ghmem_rollback.deltas import apply_delta_schema  # noqa: E402
from ghmem_rollback.lockfile import FileLock, LockError  # noqa: E402
from ghmem_rollback.rollback import MemoryRollback  # noqa: E402

ROOT = S.ROOT
CLI = ROOT / "plugin" / "scripts" / "ghmem_rollback.py"


class CliTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp, self.db, self.vectors = S.make_workspace()
        self.state = self.tmp / "state"
        self.opencode = S.make_opencode_db(
            self.tmp / "opencode.db",
            [
                ("msg_1", "ses_A", int(time.time() * 1000) - 2000),
                ("msg_2", "ses_B", int(time.time() * 1000) - 1000),
            ],
        )
        conn = S.connect(self.db)
        conn.close()
        install = subprocess.run(
            [sys.executable, "-X", "utf8", str(ROOT / "plugin" / "scripts" / "install_deltas.py"), "--db", str(self.db)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(install.returncode, 0, install.stderr)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_cli(self, *args: str) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["GSM_ROLLBACK_STATE_DIR"] = str(self.state)
        return subprocess.run(
            [
                sys.executable,
                "-X",
                "utf8",
                str(CLI),
                "--db",
                str(self.db),
                "--vectors",
                str(self.vectors),
                "--opencode-db",
                str(self.opencode),
                *args,
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=120,
        )

    def test_status_returns_json_and_exit_zero(self) -> None:
        res = self.run_cli("--status")
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertTrue(data["status"]["installed"])
        self.assertEqual(data["status"]["schema_version"], 2)

    def test_bad_arguments_exit_2(self) -> None:
        res = self.run_cli("--no-such-option")
        self.assertEqual(res.returncode, 2)

    def test_wrong_session_exit_1_and_nothing_changed(self) -> None:
        conn = S.connect(self.db)
        S.acquire_ctx(conn, "ses_A")
        S.insert_memory(conn, "probe")
        conn.close()
        res = self.run_cli("--to-msg", "msg_1", "--session", "ses_B")
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("belongs to session", res.stderr)
        conn = S.connect(self.db)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM memory_deltas WHERE reverted=1").fetchone()[0], 0)
        conn.close()

    def test_missing_message_exit_1(self) -> None:
        res = self.run_cli("--to-msg", "msg_missing", "--session", "ses_A")
        self.assertEqual(res.returncode, 1)
        self.assertIn("not found", res.stderr)

    def test_dry_run_changes_nothing_and_creates_no_backup(self) -> None:
        conn = S.connect(self.db)
        S.acquire_ctx(conn, "ses_A")
        mid = S.insert_memory(conn, "probe dry")
        conn.close()
        res = self.run_cli("--to-msg", "msg_1", "--session", "ses_A", "--dry-run")
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertTrue(data["dry_run"])
        self.assertEqual(data["deltas"], 1)
        conn = S.connect(self.db)
        self.assertIsNotNone(S.row(conn, mid))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM memory_deltas WHERE reverted=1").fetchone()[0], 0)
        conn.close()
        self.assertFalse((self.db.parent / "backups").exists() and any((self.db.parent / "backups").iterdir()))

    def test_lock_waits_and_stale_lock_is_taken_over(self) -> None:
        lock_path = self.state / "rollback.lock"
        first = FileLock(lock_path, timeout=2.0)
        first.acquire()
        try:
            second = FileLock(lock_path, timeout=0.3, poll=0.05)
            with self.assertRaises(LockError):
                second.acquire()
        finally:
            first.release()
        self.assertFalse(lock_path.exists())

        # A lock whose pid is dead is stale and can be taken over at once.
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path.write_text(json.dumps({"pid": 999999, "ts": time.time()}), encoding="utf-8")
        third = FileLock(lock_path, timeout=1.0)
        third.acquire()
        self.assertTrue(lock_path.exists())
        third.release()
        self.assertFalse(lock_path.exists())

        # An old lock is stale even if the pid is alive.
        lock_path.write_text(json.dumps({"pid": os.getpid(), "ts": time.time() - 10_000}), encoding="utf-8")
        fourth = FileLock(lock_path, timeout=1.0, stale_after=5.0)
        fourth.acquire()
        fourth.release()

    def test_auto_backup_rotation_and_integrity(self) -> None:
        for _ in range(3):
            dest = auto_backup(self.db, keep=2)
            self.assertIsNotNone(dest)
            self.assertTrue(dest.is_file())
        backups = sorted((self.db.parent / "backups").glob("auto_before_rollback_*.db"))
        self.assertEqual(len(backups), 2)
        import sqlite3

        con = sqlite3.connect(f"file:{backups[-1].as_posix()}?mode=ro", uri=True)
        try:
            self.assertEqual(con.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        finally:
            con.close()

    def test_vector_failure_leaves_pending_and_repair_finishes(self) -> None:
        conn = S.connect(self.db)
        S.acquire_ctx(conn, "ses_A")
        boundary = int(time.time() * 1000) - 1000
        mid = S.insert_memory(conn, "probe pending")
        conn.close()

        tool = MemoryRollback(
            self.db, self.vectors, opencode_db=self.tmp / "missing-opencode.db"
        )
        original_apply = tool._apply_vectors  # noqa: SLF001

        def boom(work):  # noqa: ANN001
            raise RuntimeError("vector phase interrupted")

        tool._apply_vectors = boom  # type: ignore[method-assign]
        res = tool.rollback_since(boundary, session_id="ses_A")
        self.assertTrue(res.get("pending_repair"))
        self.assertIn("vector phase interrupted", res.get("vector_error", ""))
        pending = tool.status()["pending_vectors"]
        self.assertEqual(pending["delete"], [mid])
        # SQLite change is committed even though vectors failed.
        conn = S.connect(self.db)
        self.assertIsNone(S.row(conn, mid))
        conn.close()

        tool._apply_vectors = original_apply  # type: ignore[method-assign]
        rep = tool.repair_pending()
        self.assertTrue(rep["repaired"])
        self.assertEqual(tool.status()["pending_vectors"], {"delete": [], "upsert": []})
        self.assertNotIn(mid, S.vector_ids(tool))


if __name__ == "__main__":
    unittest.main(verbosity=2)
