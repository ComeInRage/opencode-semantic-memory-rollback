#!/usr/bin/env python3
"""Set or release the session mark read by the memory delta triggers.

  ghmem_write_ctx.py set     --session <id> [--lease-ms <n>] [--db <path>]
  ghmem_write_ctx.py release --session <id> [--db <path>]

``set`` is a conditional swap in SQLite: it succeeds (exit 0) when the mark
is free, expired, or already belongs to this session; it exits 3 when another
session holds a fresh mark. ``release`` clears the mark only if it still
belongs to this session (exit 0 always).

Kept stdlib-only and lightweight: the OpenCode plugin spawns it synchronously
as a fallback when node:sqlite is unavailable in the host runtime.
"""

from __future__ import annotations

import sys
from pathlib import Path

PYTHON_DIR = Path(__file__).resolve().parents[1] / "python"
if str(PYTHON_DIR) in sys.path:
    sys.path.remove(str(PYTHON_DIR))
sys.path.insert(0, str(PYTHON_DIR))

import argparse
import sqlite3
import sys
from pathlib import Path

from ghmem_rollback import paths  # noqa: E402
from ghmem_rollback.deltas import acquire_write_ctx, release_write_ctx  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("set", "release"))
    parser.add_argument("--session", required=True)
    parser.add_argument("--lease-ms", type=int, default=60000)
    parser.add_argument("--db", help="override memory.db path")
    args = parser.parse_args(argv)

    db = Path(args.db).expanduser() if args.db else paths.db_path()
    try:
        conn = sqlite3.connect(db, timeout=5.0, isolation_level=None)
        try:
            conn.execute("PRAGMA busy_timeout=5000")
            if args.action == "set":
                ok = acquire_write_ctx(conn, args.session, args.lease_ms)
                return 0 if ok else 3
            release_write_ctx(conn, args.session)
            return 0
        finally:
            conn.close()
    except sqlite3.Error as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
