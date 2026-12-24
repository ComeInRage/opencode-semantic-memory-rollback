#!/usr/bin/env python3
"""Installer tests: fresh install, upgrade from v2 schema, idempotency,
check, uninstall."""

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

LEGACY_TRIGGERS = """
CREATE TRIGGER memories_delta_ai AFTER INSERT ON memories
WHEN COALESCE((SELECT active FROM memory_rollback_state WHERE id = 1), 0) = 0
BEGIN
    DELETE FROM memory_deltas WHERE reverted = 1;
    INSERT INTO memory_deltas(op, memory_id, old_json, new_json, session_id, created_ms)
    VALUES ('INSERT', new.id, NULL, '{}', (SELECT session_id FROM memory_write_ctx WHERE id = 1), 1);
END;
CREATE TRIGGER memories_delta_au AFTER UPDATE ON memories
WHEN COALESCE((SELECT active FROM memory_rollback_state WHERE id = 1), 0) = 0
BEGIN
    INSERT INTO memory_deltas(op, memory_id, old_json, new_json, session_id, created_ms)
    VALUES ('UPDATE', old.id, '{}', '{}', (SELECT session_id FROM memory_write_ctx WHERE id = 1), 1);
END;
CREATE TRIGGER memories_delta_ad AFTER DELETE ON memories
WHEN COALESCE((SELECT active FROM memory_rollback_state WHERE id = 1), 0) = 0
BEGIN
    INSERT INTO memory_deltas(op, memory_id, old_json, new_json, session_id, created_ms)
    VALUES ('DELETE', old.id, '{}', NULL, (SELECT session_id FROM memory_write_ctx WHERE id = 1), 1);
END;
"""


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

    def test_fresh_install_is_idempotent_and_has_no_triggers(self) -> None:
        res = self.run_install()
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertTrue(data["changed"])
        self.assertEqual(
            sorted(data["created"]),
            ["memory_deltas", "memory_rollback_meta", "memory_rollback_state"],
        )
        self.assertEqual(data["dropped_triggers"], [])
        self.assertEqual(data["dropped_tables"], [])
        self.assertEqual(data["schema_version"], 3)
        self.assertTrue(data["up_to_date"])
        self.assertEqual(data["triggers"], [])

        res2 = self.run_install()
        self.assertEqual(res2.returncode, 0, res2.stderr)
        data2 = json.loads(res2.stdout)
        self.assertFalse(data2["changed"])
        self.assertEqual(data2["created"], [])
        self.assertEqual(data2["altered"], [])
        self.assertEqual(data2["dropped_triggers"], [])
        self.assertEqual(data2["dropped_tables"], [])
        self.assertIsNone(data2["backup"])

        check = self.run_install("--check")
        self.assertEqual(check.returncode, 0, check.stdout)
        info = json.loads(check.stdout)["check"]
        self.assertTrue(info["up_to_date"])
        self.assertEqual(info["triggers"], [])
        self.assertFalse(info["has_write_ctx"])

        conn = self.connect()
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        self.assertNotIn("memory_write_ctx", tables)
        triggers = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")
        }
        self.assertFalse({"memories_delta_ai", "memories_delta_au", "memories_delta_ad"} & triggers)
        conn.close()

    def test_check_reports_missing_schema(self) -> None:
        check = self.run_install("--check")
        self.assertEqual(check.returncode, 1)
        info = json.loads(check.stdout)["check"]
        self.assertFalse(info["installed"])
        self.assertFalse(info["up_to_date"])

    def test_upgrade_from_v2_layout_drops_triggers_ctx_and_preserves_deltas(self) -> None:
        conn = self.connect()
        conn.executescript(
            """
            CREATE TABLE memory_deltas (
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
            );
            CREATE TABLE memory_write_ctx (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                session_id TEXT,
                ts_ms INTEGER,
                lease_ms INTEGER
            );
            CREATE TABLE memory_rollback_state (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                active INTEGER NOT NULL DEFAULT 0 CHECK (active IN (0, 1)),
                pending_json TEXT
            );
            CREATE TABLE memory_rollback_meta (
                key TEXT PRIMARY KEY,
                value TEXT
            );
            INSERT INTO memory_rollback_state(id, active) VALUES (1, 0);
            INSERT INTO memory_write_ctx(id, session_id, ts_ms, lease_ms)
            VALUES (1, 'stale-session', 1, 60000);
            INSERT INTO memory_rollback_meta(key, value) VALUES ('schema_version', '2');
            INSERT INTO memory_deltas(op, memory_id, old_json, new_json, session_id, created_ms, reverted, reverted_by)
            VALUES
                ('INSERT', 1, NULL, '{}', NULL, 1000, 0, NULL),
                ('UPDATE', 2, '{}', '{}', 'ses_old', 2000, 0, NULL),
                ('DELETE', 3, '{}', NULL, NULL, 3000, 1, 'ses_old');
            """
        )
        conn.executescript(LEGACY_TRIGGERS)
        conn.close()

        res = self.run_install()
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertTrue(data["changed"])
        self.assertEqual(data["deltas_preserved"], 3)
        self.assertEqual(
            sorted(data["dropped_triggers"]),
            ["memories_delta_ad", "memories_delta_ai", "memories_delta_au"],
        )
        self.assertEqual(data["dropped_tables"], ["memory_write_ctx"])
        self.assertEqual(data["schema_version"], 3)
        self.assertTrue(data["up_to_date"])
        self.assertIsNotNone(data["backup"])
        self.assertTrue(Path(data["backup"]).is_file())

        conn = self.connect()
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        self.assertNotIn("memory_write_ctx", tables)
        triggers = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")
        }
        self.assertFalse({"memories_delta_ai", "memories_delta_au", "memories_delta_ad"} & triggers)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM memory_deltas").fetchone()[0], 3)
        # Product schema tracking is untouched.
        versions = [r[0] for r in conn.execute("SELECT version FROM schema_version")]
        self.assertNotIn(84, versions)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM schema_migrations WHERE name LIKE '084%'").fetchone()[0], 0)
        conn.close()

        res2 = self.run_install()
        self.assertEqual(res2.returncode, 0, res2.stderr)
        self.assertFalse(json.loads(res2.stdout)["changed"])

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
