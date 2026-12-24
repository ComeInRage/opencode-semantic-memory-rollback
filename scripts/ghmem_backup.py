#!/usr/bin/env python3
"""Backup / restore of the opencode-semantic-memory data directory.

Thin wrapper for running from a source checkout. Installed package
exposes the same entry point as a console script.
"""

from __future__ import annotations

import sys
from pathlib import Path

PYTHON_DIR = Path(__file__).resolve().parents[1] / "python"
if str(PYTHON_DIR) in sys.path:
    sys.path.remove(str(PYTHON_DIR))
sys.path.insert(0, str(PYTHON_DIR))

from ghmem_rollback.cli_backup import main  # noqa: E402


if __name__ == "__main__":
    sys.exit(main())
