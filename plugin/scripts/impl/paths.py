"""
Path resolution for the add-on scripts and helper commands.

Every path can be overridden through the environment.

  GSM_ROLLBACK_SHARE_DIR     local share root (default: ~/.local/share)
  GSM_ROLLBACK_DATA_DIR      base data directory (db + vectors)
                             (default: SHARE_DIR/opencode-memory)
  GSM_ROLLBACK_DB            memory.db path (default: DATA_DIR/memory.db)
  GSM_ROLLBACK_VECTORS       LanceDB vectors directory (default: DATA_DIR/vectors)
  GSM_ROLLBACK_OPENCODE_DB   OpenCode database (read-only)
                             (default: SHARE_DIR/opencode/opencode.db)
  GSM_ROLLBACK_STATE_DIR     local state root (default: ~/.local/state);
                             state files live in STATE_DIR/opencode-memory
  GSM_ROLLBACK_PYTHON        Python interpreter that can import opencode_memory
                             (default: SHARE_DIR/opencode-memory-install/.venv/bin/python;
                             Windows: .venv/Scripts/python.exe)
  GSM_ROLLBACK_PROXY_PORT    local MCP proxy port (default 9825)
  GSM_ROLLBACK_UPSTREAM_URL  memory daemon base URL (default 127.0.0.1:9824)
"""

from __future__ import annotations

import os
from pathlib import Path


def home() -> Path:
    return Path(os.environ.get("USERPROFILE") or os.environ.get("HOME") or "~").expanduser()


def share_dir() -> Path:
    return Path(
        os.environ.get("GSM_ROLLBACK_SHARE_DIR") or (home() / ".local" / "share")
    ).expanduser()


def install_dir() -> Path:
    return share_dir() / "opencode-memory-install"


def data_dir() -> Path:
    return Path(
        os.environ.get("GSM_ROLLBACK_DATA_DIR") or (share_dir() / "opencode-memory")
    ).expanduser()


def db_path() -> Path:
    override = os.environ.get("GSM_ROLLBACK_DB")
    return Path(override).expanduser() if override else data_dir() / "memory.db"


def vectors_path() -> Path:
    override = os.environ.get("GSM_ROLLBACK_VECTORS")
    return Path(override).expanduser() if override else data_dir() / "vectors"


def opencode_db_path() -> Path:
    override = os.environ.get("GSM_ROLLBACK_OPENCODE_DB")
    if override:
        return Path(override).expanduser()
    return share_dir() / "opencode" / "opencode.db"


def state_root() -> Path:
    return Path(
        os.environ.get("GSM_ROLLBACK_STATE_DIR") or (home() / ".local" / "state")
    ).expanduser()


def state_dir() -> Path:
    return state_root() / "opencode-memory"


def python_path() -> Path:
    override = os.environ.get("GSM_ROLLBACK_PYTHON")
    if override:
        return Path(override).expanduser()
    venv = install_dir() / ".venv"
    if os.name == "nt":
        return venv / "Scripts" / "python.exe"
    return venv / "bin" / "python"


def lock_path() -> Path:
    return state_dir() / "rollback.lock"


def log_path() -> Path:
    return state_dir() / "rollback.log"


def proxy_log_path() -> Path:
    return state_dir() / "mcp-proxy.log"


def proxy_pid_path() -> Path:
    return state_dir() / "mcp-proxy.pid"


def proxy_port() -> int:
    raw = os.environ.get("GSM_ROLLBACK_PROXY_PORT", "9825")
    try:
        port = int(raw)
    except ValueError:
        port = 9825
    return port if 1 <= port <= 65535 else 9825


def upstream_url() -> str:
    override = os.environ.get("GSM_ROLLBACK_UPSTREAM_URL")
    if override:
        return override.rstrip("/")
    port = os.environ.get("OPENCODE_MEMORY_PORT", "9824")
    return f"http://127.0.0.1:{port}"
