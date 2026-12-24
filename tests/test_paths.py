#!/usr/bin/env python3
"""Path derivation tests: share/data/state directories and explicit overrides."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import support as S  # noqa: E402
from impl import paths  # noqa: E402


def expected_python(install_dir: Path) -> Path:
    if os.name == "nt":
        return install_dir / ".venv" / "Scripts" / "python.exe"
    return install_dir / ".venv" / "bin" / "python"


class PathsTest(unittest.TestCase):
    def test_defaults(self) -> None:
        env = {"USERPROFILE": "C:/Users/tester", "HOME": "C:/Users/tester"}
        with mock.patch.dict(os.environ, env, clear=True):
            home = paths.home()
            share = home / ".local" / "share"
            self.assertEqual(paths.share_dir(), share)
            self.assertEqual(paths.data_dir(), share / "opencode-memory")
            self.assertEqual(paths.db_path(), paths.data_dir() / "memory.db")
            self.assertEqual(paths.vectors_path(), paths.data_dir() / "vectors")
            self.assertEqual(paths.opencode_db_path(), share / "opencode" / "opencode.db")
            self.assertEqual(paths.install_dir(), share / "opencode-memory-install")
            self.assertEqual(paths.python_path(), expected_python(paths.install_dir()))
            self.assertEqual(paths.state_root(), home / ".local" / "state")
            self.assertEqual(paths.state_dir(), home / ".local" / "state" / "opencode-memory")
            self.assertEqual(paths.lock_path(), paths.state_dir() / "rollback.lock")
            self.assertEqual(paths.log_path(), paths.state_dir() / "rollback.log")
            self.assertEqual(paths.proxy_log_path(), paths.state_dir() / "mcp-proxy.log")
            self.assertEqual(paths.proxy_pid_path(), paths.state_dir() / "mcp-proxy.pid")

    def test_share_dir_derives_data_install_and_python(self) -> None:
        env = {
            "USERPROFILE": "C:/Users/tester",
            "HOME": "C:/Users/tester",
            "GSM_ROLLBACK_SHARE_DIR": "D:/share",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(paths.data_dir(), Path("D:/share/opencode-memory"))
            self.assertEqual(paths.db_path(), Path("D:/share/opencode-memory/memory.db"))
            self.assertEqual(paths.vectors_path(), Path("D:/share/opencode-memory/vectors"))
            self.assertEqual(paths.opencode_db_path(), Path("D:/share/opencode/opencode.db"))
            self.assertEqual(paths.install_dir(), Path("D:/share/opencode-memory-install"))
            self.assertEqual(paths.python_path(), expected_python(Path("D:/share/opencode-memory-install")))
            # State has its own base and does not silently move with share.
            self.assertEqual(
                paths.state_dir(),
                Path("C:/Users/tester/.local/state/opencode-memory"),
            )

    def test_explicit_overrides_win(self) -> None:
        env = {
            "USERPROFILE": "C:/Users/tester",
            "HOME": "C:/Users/tester",
            "GSM_ROLLBACK_SHARE_DIR": "D:/share",
            "GSM_ROLLBACK_DATA_DIR": "D:/memory-data",
            "GSM_ROLLBACK_DB": "E:/custom/memory.db",
            "GSM_ROLLBACK_VECTORS": "E:/custom/vectors",
            "GSM_ROLLBACK_OPENCODE_DB": "E:/custom/opencode.db",
            "GSM_ROLLBACK_STATE_DIR": "F:/state",
            "GSM_ROLLBACK_PYTHON": "G:/custom/python.exe",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(paths.db_path(), Path("E:/custom/memory.db"))
            self.assertEqual(paths.vectors_path(), Path("E:/custom/vectors"))
            self.assertEqual(paths.opencode_db_path(), Path("E:/custom/opencode.db"))
            self.assertEqual(paths.python_path(), Path("G:/custom/python.exe"))
            self.assertEqual(paths.state_root(), Path("F:/state"))
            self.assertEqual(paths.state_dir(), Path("F:/state/opencode-memory"))
            self.assertEqual(paths.lock_path(), Path("F:/state/opencode-memory/rollback.lock"))
            self.assertEqual(paths.log_path(), Path("F:/state/opencode-memory/rollback.log"))
            self.assertEqual(paths.proxy_log_path(), Path("F:/state/opencode-memory/mcp-proxy.log"))
            self.assertEqual(paths.proxy_pid_path(), Path("F:/state/opencode-memory/mcp-proxy.pid"))

    def test_state_dir_is_derived_from_state_root(self) -> None:
        env = {
            "USERPROFILE": "C:/Users/tester",
            "HOME": "C:/Users/tester",
            "GSM_ROLLBACK_STATE_DIR": "F:/state",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(paths.state_root(), Path("F:/state"))
            self.assertEqual(paths.state_dir(), Path("F:/state/opencode-memory"))
            self.assertEqual(paths.lock_path(), Path("F:/state/opencode-memory/rollback.lock"))
            self.assertEqual(paths.log_path(), Path("F:/state/opencode-memory/rollback.log"))
            self.assertEqual(paths.proxy_log_path(), Path("F:/state/opencode-memory/mcp-proxy.log"))
            self.assertEqual(paths.proxy_pid_path(), Path("F:/state/opencode-memory/mcp-proxy.pid"))

    def test_proxy_settings(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(paths.proxy_port(), 9825)
            self.assertEqual(paths.upstream_url(), "http://127.0.0.1:9824")
        with mock.patch.dict(
            os.environ,
            {
                "GSM_ROLLBACK_PROXY_PORT": "9911",
                "OPENCODE_MEMORY_PORT": "9830",
            },
            clear=True,
        ):
            self.assertEqual(paths.proxy_port(), 9911)
            self.assertEqual(paths.upstream_url(), "http://127.0.0.1:9830")
        with mock.patch.dict(
            os.environ,
            {
                "GSM_ROLLBACK_UPSTREAM_URL": "http://127.0.0.1:9999/",
                "OPENCODE_MEMORY_PORT": "9830",
            },
            clear=True,
        ):
            self.assertEqual(paths.upstream_url(), "http://127.0.0.1:9999")


if __name__ == "__main__":
    unittest.main(verbosity=2)
