#!/usr/bin/env python3
"""Backup / restore of the opencode-semantic-memory data directory (SQLite + LanceDB).

Why
---
Rollback rewrites rows in `memory.db` and rows in the LanceDB vector index.
A consistent copy of both stores lets you restore the data directory if
something goes wrong; a copy of only one of them would break the
SQLite <-> LanceDB invariant (every `memories` row with a vector has exactly
one vector row, and there are no vector rows without a memory row).

How it works
------------
Hot mode (default), used while the daemon is running:
  1. `memory.db` is copied with `VACUUM INTO`. That is a single SQLite
     transaction, so the copy is a consistent image including the WAL contents.
     A plain file copy of a live WAL database can give a corrupt image.
  2. The `vectors/` directory (LanceDB) and `bg-jobs/` are copied file by file.
     LanceDB appends new version files instead of rewriting old ones, so a
     copy taken while the daemon is idle is consistent.
  3. `manifest.json` records sizes, row counts and an integrity check.

Cold mode (`--cold`), fully consistent:
  Stops the memory daemon and worker, copies everything, starts them again.
  Use it when the daemon is busy (embeddings are being written).

Restore (`--restore DIR`):
  Stops the services, moves the current data directory to
  `<data>.pre-restore-<timestamp>`, copies the backup in, runs
  `PRAGMA integrity_check`, starts the services. Nothing is deleted, so a
  restore can itself be undone by restoring the `pre-restore` directory.

Usage
-----
  python ghmem_backup.py                     # hot backup, default location
  python ghmem_backup.py --cold              # stop services, copy, restart
  python ghmem_backup.py --out D:\\mem-backups
  python ghmem_backup.py --list
  python ghmem_backup.py --verify <backup-dir>
  python ghmem_backup.py --restore <backup-dir>
  python ghmem_backup.py --keep 20           # retention (default 10)

Backups go to `<data-dir>/backups/ghmem_backup_<YYYYmmdd_HHMMSS>/`.
Run it with the setup.sh virtualenv (or the interpreter from GSM_ROLLBACK_PYTHON).
"""

from __future__ import annotations

import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) in sys.path:
    sys.path.remove(str(SCRIPTS_DIR))
sys.path.insert(0, str(SCRIPTS_DIR))

import argparse
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from impl import paths

DEFAULT_DATA_DIR = paths.data_dir()
STATE_DIR = paths.state_dir()
SUBDIRS = ("vectors", "bg-jobs")
DB_NAME = "memory.db"


def _log(msg: str) -> None:
    print(msg, flush=True)


def _dir_size(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def _lance_memory_ids(vectors_dir: Path) -> set[int] | None:
    """Memory ids that have a ``mem_<id>`` vector, or None when unavailable."""
    try:
        from opencode_memory.storage.vectors import VectorStorage

        return {
            int(i[4:])
            for i in VectorStorage(vectors_dir).iter_ids(prefix="mem_")
            if i[4:].isdigit()
        }
    except Exception as exc:  # noqa: BLE001 - informational only
        _log(f"  ! vector check unavailable: {exc}")
        return None


def _db_counts(db_path: Path) -> dict:
    """Row counts and integrity of a copied database (opened read-only)."""
    con = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    try:
        integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
        counts = {}
        for table in ("memories", "memory_links", "memory_deltas"):
            try:
                counts[table] = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            except sqlite3.Error:
                counts[table] = None
        counts["memories_with_vector"] = None
        lance_ids = _lance_memory_ids(db_path.parent / "vectors")
        if lance_ids is not None:
            live_ids = {r[0] for r in con.execute("SELECT id FROM memories")}
            counts["lance_memory_vectors"] = len(lance_ids)
            counts["orphan_vectors"] = sorted(lance_ids - live_ids)
        return {"integrity_check": integrity, **counts}
    finally:
        con.close()


def _service_pids() -> dict[str, int | None]:
    pids: dict[str, int | None] = {}
    for name in ("server", "daemon", "worker"):
        pid_file = STATE_DIR / f"{name}.pid"
        pid = None
        if pid_file.exists():
            try:
                pid = int(pid_file.read_text().strip().splitlines()[0])
            except (ValueError, IndexError):
                pid = None
        pids[name] = pid
    return pids


def _stop_services() -> None:
    """Stop the memory server, daemon and worker processes listed in the pid files."""
    for name, pid in _service_pids().items():
        if not pid:
            continue
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    capture_output=True,
                    check=False,
                )
            else:
                os.kill(pid, signal.SIGTERM)
            _log(f"  stopped {name} (pid {pid})")
        except OSError as exc:  # noqa: BLE001
            _log(f"  ! could not stop {name}: {exc}")
        try:
            (STATE_DIR / f"{name}.pid").unlink()
        except OSError:
            pass
    time.sleep(1.5)


def _start_services() -> None:
    if os.name == "nt":
        script = paths.home() / ".local/share/opencode-memory-install/start-memory.ps1"
        if not script.is_file():
            _log("  ! start-memory.ps1 not found; start the memory service manually")
            return
        try:
            subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                capture_output=True,
                check=False,
                timeout=120,
            )
            _log("  services started (start-memory.ps1)")
        except (OSError, subprocess.SubprocessError) as exc:  # noqa: BLE001
            _log(f"  ! could not start services: {exc}. Run start-memory.ps1 yourself.")
        return
    if shutil.which("systemctl"):
        try:
            res = subprocess.run(
                ["systemctl", "--user", "start", "opencode-memory"],
                capture_output=True,
                check=False,
                timeout=120,
            )
            if res.returncode == 0:
                _log("  services started (systemctl --user start opencode-memory)")
                return
        except (OSError, subprocess.SubprocessError):
            pass
    _log("  ! start the opencode-semantic-memory service manually")


def _copy_tree(src: Path, dst: Path) -> list[str]:
    """Copy a directory tree; returns the relative paths that were skipped."""
    skipped: list[str] = []
    for root, _dirs, files in os.walk(src):
        root_path = Path(root)
        rel_root = root_path.relative_to(src)
        (dst / rel_root).mkdir(parents=True, exist_ok=True)
        for name in files:
            src_file = root_path / name
            try:
                shutil.copy2(src_file, dst / rel_root / name)
            except OSError as exc:  # noqa: BLE001
                skipped.append(f"{(rel_root / name).as_posix()}: {exc}")
    return skipped


def _snapshot_db(db_path: Path, dst: Path) -> None:
    """VACUUM INTO: one-transaction consistent copy of a live WAL database."""
    con = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=30)
    try:
        con.execute("VACUUM INTO ?", (str(dst),))
    finally:
        con.close()
    if not dst.is_file():
        raise RuntimeError(f"VACUUM INTO did not write {dst}")


def create_backup(data_dir: Path, out_root: Path, keep: int, cold: bool) -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    dest = out_root / f"ghmem_backup_{stamp}"
    if dest.exists():
        dest = out_root / f"ghmem_backup_{stamp}_{int(time.time() * 1000) % 10000}"
    dest.mkdir(parents=True)

    if cold:
        _log("Cold backup: stopping memory services")
        _stop_services()
    try:
        db_src = data_dir / DB_NAME
        if not db_src.is_file():
            raise FileNotFoundError(f"{db_src} not found")
        _log(f"SQLite: VACUUM INTO {dest / DB_NAME}")
        _snapshot_db(db_src, dest / DB_NAME)

        skipped_all: dict[str, list[str]] = {}
        for sub in SUBDIRS:
            src = data_dir / sub
            if not src.is_dir():
                continue
            _log(f"Copying {sub}{os.sep}")
            skipped = _copy_tree(src, dest / sub)
            if skipped:
                skipped_all[sub] = skipped

        manifest = {
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "mode": "cold" if cold else "hot",
            "data_dir": str(data_dir),
            "db": _db_counts(dest / DB_NAME),
            "skipped_files": skipped_all,
            "contents": sorted(p.name for p in dest.iterdir()),
        }
        (dest / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

        _log(f"Done: {dest}")
        _log(
            f"  memories: {manifest['db'].get('memories')}, "
            f"memory vectors: {manifest['db'].get('lance_memory_vectors')}, "
            f"integrity: {manifest['db']['integrity_check']}"
        )
        if skipped_all:
            _log(f"  ! skipped files (see manifest.json): {skipped_all}")
    finally:
        if cold:
            _log("Restarting memory services")
            _start_services()

    _prune(out_root, keep)
    return dest


def _prune(out_root: Path, keep: int) -> None:
    if keep <= 0:
        return
    backups = sorted(p for p in out_root.glob("ghmem_backup_*") if p.is_dir())
    for old in backups[:-keep]:
        shutil.rmtree(old, ignore_errors=True)
        _log(f"  pruned old backup {old.name}")


def list_backups(out_root: Path) -> None:
    backups = sorted(p for p in out_root.glob("ghmem_backup_*") if p.is_dir())
    if not backups:
        _log(f"No backups in {out_root}")
        return
    for b in backups:
        manifest_file = b / "manifest.json"
        mode = "?"
        created = b.name
        if manifest_file.is_file():
            try:
                m = json.loads(manifest_file.read_text(encoding="utf-8"))
                mode, created = m.get("mode", "?"), m.get("created_at", b.name)
            except (OSError, ValueError):
                pass
        _log(f"{b.name}  {created}  mode={mode}  size={_dir_size(b) / 1e6:.1f} MB")


def verify_backup(backup: Path) -> bool:
    db = backup / DB_NAME
    ok = True
    if not db.is_file():
        _log(f"FAIL: {db} missing")
        return False
    info = _db_counts(db)
    _log(f"integrity_check: {info['integrity_check']}")
    ok &= info["integrity_check"] == "ok"
    _log(f"memories: {info['memories']}")
    lance = _lance_memory_ids(backup / "vectors")
    _log(f"memory vectors: {len(lance) if lance is not None else '?'}")
    if lance is not None:
        if not info.get("orphan_vectors"):
            _log("SQLite <-> LanceDB: no orphan vectors")
        else:
            _log(
                f"SQLite <-> LanceDB: ORPHAN VECTORS {info['orphan_vectors'][:20]} "
                "(a hot copy raced a write; take a --cold backup if you need this one)"
            )
            ok = False
    _log("VERIFY OK" if ok else "VERIFY FAILED")
    return ok


def restore_backup(backup: Path, restart: bool = True) -> None:
    db = backup / DB_NAME
    if not db.is_file():
        raise FileNotFoundError(f"{db} not found; is this a backup directory?")
    data_dir = DEFAULT_DATA_DIR
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    _log("Restore: stopping services")
    _stop_services()
    try:
        for name in (DB_NAME, f"{DB_NAME}-wal", f"{DB_NAME}-shm", *SUBDIRS):
            src = data_dir / name
            if src.exists():
                target = data_dir / f"{name}.pre-restore-{stamp}"
                shutil.move(str(src), str(target))
                _log(f"  moved {name} -> {target.name}")
        shutil.copy2(db, data_dir / DB_NAME)
        for sub in SUBDIRS:
            if (backup / sub).is_dir():
                _copy_tree(backup / sub, data_dir / sub)
        info = _db_counts(data_dir / DB_NAME)
        _log(f"  integrity_check: {info['integrity_check']}, memories: {info['memories']}")
    finally:
        if restart:
            _start_services()


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--data-dir", default=str(DEFAULT_DATA_DIR), help="memory data directory")
    parser.add_argument("--out", default=None, help="backup root directory (default <data-dir>/backups)")
    parser.add_argument("--keep", type=int, default=10, help="backups to keep (default 10)")
    parser.add_argument("--cold", action="store_true", help="stop services while copying (fully consistent)")
    parser.add_argument("--list", action="store_true", help="list backups")
    parser.add_argument("--verify", metavar="DIR", help="verify a backup directory")
    parser.add_argument("--restore", metavar="DIR", help="restore a backup directory")
    args = parser.parse_args()

    data_dir = Path(args.data_dir).expanduser()
    out_root = Path(args.out).expanduser() if args.out else data_dir / "backups"

    if args.list:
        list_backups(out_root)
        return 0
    if args.verify:
        return 0 if verify_backup(Path(args.verify).expanduser()) else 1
    if args.restore:
        restore_backup(Path(args.restore).expanduser())
        return 0
    create_backup(data_dir, out_root, max(args.keep, 1), args.cold)
    return 0


if __name__ == "__main__":
    sys.exit(main())
