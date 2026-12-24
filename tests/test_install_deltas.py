#!/usr/bin/env python3
"""Installer tests: install, idempotency, check, uninstall."""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import support as S  # noqa: E402

ROOT = S.ROOT
INSTALL = ROOT / "plugin" / "scripts" / "install_deltas.py"


class InstallDeltasTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp, self.db, self.vectors = S.make_workspace()

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_install(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-X", "utf8", str(INSTALL), "--db", str(self.db), *args],
            capture_output=True,
            text=True,
            timeout=60,
        )

    def connect(self) -> sqlite3.Connection:
        return S.connect(self.db)

    def test_install_is_idempotent_and_creates_no_triggers(self) -> None:
        res = self.run_install()
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertTrue(data["changed"])
        self.assertEqual(
            sorted(data["created"]),
            ["memory_deltas", "memory_rollback_meta", "memory_rollback_state"],
        )
        self.assertEqual(data["schema_version"], 1)
        self.assertTrue(data["up_to_date"])

        res2 = self.run_install()
        self.assertEqual(res2.returncode, 0, res2.stderr)
        data2 = json.loads(res2.stdout)
        self.assertFalse(data2["changed"])
        self.assertEqual(data2["created"], [])

        check = self.run_install("--check")
        self.assertEqual(check.returncode, 0, check.stdout)
        info = json.loads(check.stdout)["check"]
        self.assertTrue(info["up_to_date"])
        self.assertEqual(info["schema_version"], 1)

        conn = self.connect()
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        self.assertNotIn("memory_write_ctx", tables)
        delta_triggers = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger' "
                "AND name LIKE 'memories_delta_%'"
            )
        }
        self.assertEqual(delta_triggers, set())
        conn.close()

    def test_check_reports_missing_schema(self) -> None:
        check = self.run_install("--check")
        self.assertEqual(check.returncode, 1)
        info = json.loads(check.stdout)["check"]
        self.assertFalse(info["installed"])
        self.assertFalse(info["up_to_date"])

    def test_install_preserves_existing_deltas(self) -> None:
        self.assertEqual(self.run_install().returncode, 0)
        conn = self.connect()
        conn.execute(
            "INSERT INTO memory_deltas(op, memory_id, old_json, new_json, session_id, "
            "created_ms) VALUES ('INSERT', 1, NULL, '{}', 'ses_A', 1000)"
        )
        conn.close()
        res = self.run_install()
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertFalse(data["changed"])
        self.assertEqual(data["deltas_preserved"], 1)

    def test_uninstall_backs_up_and_drops_only_addon_objects(self) -> None:
        self.assertEqual(self.run_install().returncode, 0)
        conn = self.connect()
        S.insert_memory(conn, "uninstall probe")
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM memory_deltas").fetchone()[0], 0)
        conn.close()

        res = self.run_install("--uninstall")
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertEqual(
            sorted(data["dropped"]),
            ["memory_deltas", "memory_rollback_meta", "memory_rollback_state"],
        )
        self.assertIsNotNone(data["backup"])
        self.assertTrue(Path(data["backup"]).is_file())

        conn = self.connect()
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertNotIn("memory_deltas", tables)
        self.assertNotIn("memory_write_ctx", tables)
        self.assertNotIn("memory_rollback_state", tables)
        self.assertNotIn("memory_rollback_meta", tables)
        self.assertIn("memories", tables)
        triggers = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
        self.assertFalse({"memories_delta_ai", "memories_delta_au", "memories_delta_ad"} & triggers)
        # The product keeps working and tracking its own schema.
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM schema_migrations WHERE name LIKE '084%'").fetchone()[0], 0)
        conn.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
