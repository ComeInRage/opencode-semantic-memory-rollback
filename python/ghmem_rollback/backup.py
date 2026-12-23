"""Consistent copies of ``memory.db`` before mutating operations.

``VACUUM INTO`` is one SQLite transaction, so the copy includes WAL contents
and is a valid standalone database. Copies are stored in
``<db dir>/backups/auto_before_rollback_<stamp>.db``; the newest ``keep``
copies are retained.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

AUTO_BACKUP_KEEP = 20
AUTO_BACKUP_PREFIX = "auto_before_rollback_"


def auto_backup(db_path: Path, *, keep: int = AUTO_BACKUP_KEEP) -> Path | None:
    """Make a consistent copy of ``db_path`` beside it; None on failure."""
    dest_dir = Path(db_path).parent / "backups"
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        dest = dest_dir / f"{AUTO_BACKUP_PREFIX}{stamp}.db"
        con = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True, timeout=30)
        try:
            con.execute("VACUUM INTO ?", (str(dest),))
        finally:
            con.close()
        if keep > 0:
            old = sorted(dest_dir.glob(f"{AUTO_BACKUP_PREFIX}*.db"))
            for path in old[:-keep]:
                path.unlink(missing_ok=True)
        return dest
    except (sqlite3.Error, OSError) as exc:  # noqa: BLE001
        logger.error("auto backup failed: %s", exc)
        return None
