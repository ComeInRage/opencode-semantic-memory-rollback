"""Path resolution for the add-on scripts and helper commands.

Every path can be overridden through the environment; defaults match a
standard opencode-memory installation on Windows (and POSIX).

  OPENCODE_MEMORY_PYTHON     python executable of the product venv
  GSM_ROLLBACK_DB            memory.db path
  GSM_ROLLBACK_VECTORS       LanceDB vectors directory
  GSM_ROLLBACK_OPENCODE_DB   OpenCode database (read-only)
  GSM_ROLLBACK_STATE_DIR     log / lock directory
"""

from __future__ import annotations

import os
from pathlib import Path


def home() -> Path:
    return Path(os.environ.get("USERPROFILE") or os.environ.get("HOME") or "~").expanduser()


def install_dir() -> Path:
    return Path(
        os.environ.get("OPENCODE_MEMORY_INSTALL_DIR")
        or (home() / ".local" / "share" / "opencode-memory-install")
    ).expanduser()


def venv_python() -> Path:
    override = os.environ.get("OPENCODE_MEMORY_PYTHON")
    if override:
        return Path(override).expanduser()
    base = install_dir() / ".venv"
    if os.name == "nt":
        return base / "Scripts" / "python.exe"
    return base / "bin" / "python"


def data_dir() -> Path:
    return Path(
        os.environ.get("GSM_ROLLBACK_DATA_DIR")
        or (home() / ".local" / "share" / "opencode-memory")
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
    return home() / ".local" / "share" / "opencode" / "opencode.db"


def state_dir() -> Path:
    return Path(
        os.environ.get("GSM_ROLLBACK_STATE_DIR")
        or (home() / ".local" / "state" / "opencode-memory")
    ).expanduser()


def lock_path() -> Path:
    return state_dir() / "rollback.lock"


def log_path() -> Path:
    return state_dir() / "rollback.log"
