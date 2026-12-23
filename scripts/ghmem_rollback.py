#!/usr/bin/env python3
"""Rollback / redo persistent memory when an OpenCode session is reverted.

Called by the opencode-semantic-memory-rollback plugin on the session revert
events; can also be run by hand.

  ghmem_rollback.py --to-msg <messageID> [--session <sessionID>] [--dry-run]
      Undo every memory change made at or after the given OpenCode message was
      created (``session.revert.staged``). The previous redo branch of the
      session is replayed and the new rollback is applied in one transaction.
  ghmem_rollback.py --redo [--session <sessionID>] [--dry-run]
      Replay the reverted deltas of the session's branch forward again
      (``session.revert.cleared``).
  ghmem_rollback.py --commit [--session <sessionID>]
      Drop the redo branch for good (``session.revert.committed``).
  ghmem_rollback.py --status | --verify | --repair

Exit codes: 0 ok; 1 error, nothing changed; 2 bad arguments; 3 SQLite
committed but the vector phase is not finished (pending_json will finish it
on the next run or with --repair).

Run with the product virtualenv:
  %USERPROFILE%\\.local\\share\\opencode-memory-install\\.venv\\Scripts\\python.exe
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

PYTHON_DIR = Path(__file__).resolve().parents[1] / "python"
if str(PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(PYTHON_DIR))

from ghmem_rollback import paths  # noqa: E402
from ghmem_rollback.backup import auto_backup  # noqa: E402
from ghmem_rollback.lockfile import FileLock, LockError  # noqa: E402


def _setup_logging() -> None:
    log_file = paths.log_path()
    log_file.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        filename=log_file,
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--to-msg", metavar="MESSAGE_ID", help="roll back to this OpenCode message")
    parser.add_argument("--redo", action="store_true", help="replay reverted deltas")
    parser.add_argument("--commit", action="store_true", help="delete the redo branch for good")
    parser.add_argument("--session", metavar="SESSION_ID", help="OpenCode session id")
    parser.add_argument("--dry-run", action="store_true", help="only report what would change")
    parser.add_argument("--status", action="store_true", help="show delta log counters")
    parser.add_argument("--verify", action="store_true", help="check SQLite <-> LanceDB consistency")
    parser.add_argument("--repair", action="store_true", help="finish interrupted vector work")
    parser.add_argument("--gc-days", type=int, default=30, help="delta retention in days (0 = keep all)")
    parser.add_argument("--json", action="store_true", help="pretty-print JSON output")
    parser.add_argument("--db", help="override memory.db path")
    parser.add_argument("--vectors", help="override LanceDB directory")
    parser.add_argument("--opencode-db", help="override the OpenCode database path")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    _setup_logging()
    log = logging.getLogger("ghmem_rollback")

    from ghmem_rollback.rollback import MemoryRollback, RollbackError

    tool = MemoryRollback(
        Path(args.db).expanduser() if args.db else paths.db_path(),
        Path(args.vectors).expanduser() if args.vectors else paths.vectors_path(),
        opencode_db=(
            Path(args.opencode_db).expanduser()
            if args.opencode_db
            else paths.opencode_db_path()
        ),
    )

    mutating = bool(args.to_msg or args.redo or args.commit or args.repair)
    lock: FileLock | None = None
    try:
        if mutating:
            lock = FileLock(paths.lock_path())
            lock.acquire()

        repaired = tool.repair_pending()
        if repaired.get("repaired"):
            log.info("repaired pending vectors: %s", repaired)

        result: dict
        if args.status:
            result = {"status": tool.status()}
        elif args.verify:
            result = {"verify": tool.verify()}
        elif args.repair:
            result = {"repair": repaired}
        elif args.to_msg:
            if not args.dry_run:
                backup = auto_backup(tool.db_path)
                if backup:
                    result_backup = str(backup)
                else:
                    result_backup = None
            else:
                result_backup = None
            result = tool.rollback_to_message(
                args.to_msg, session_id=args.session, dry_run=args.dry_run
            )
            if result_backup:
                result["backup"] = result_backup
        elif args.redo:
            if not args.dry_run:
                backup = auto_backup(tool.db_path)
                result_backup = str(backup) if backup else None
            else:
                result_backup = None
            result = tool.redo(session_id=args.session, dry_run=args.dry_run)
            if result_backup:
                result["backup"] = result_backup
        elif args.commit:
            result = tool.commit(session_id=args.session)
        else:
            parser.print_help()
            return 2

        if not args.dry_run and args.gc_days > 0 and not (args.status or args.verify):
            result["gc"] = tool.gc(max_age_days=args.gc_days)
        if not args.dry_run and (args.to_msg or args.redo):
            result["verify"] = tool.verify()
    except (RollbackError, LockError) as exc:
        log.error("%s", exc)
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - vector phase / unexpected
        log.exception("operation failed")
        print(f"ERROR: {exc}", file=sys.stderr)
        return 3
    finally:
        if lock is not None:
            lock.release()

    log.info("%s", json.dumps(result, default=str))
    print(json.dumps(result, indent=2 if args.json else None, default=str))
    if result.get("pending_repair") or result.get("vector_error"):
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
