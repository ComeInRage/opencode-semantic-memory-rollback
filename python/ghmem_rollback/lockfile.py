"""Cross-process lock for rollback/redo/repair operations.

The lock is a small JSON file (``rollback.lock``) created with O_EXCL in the
state directory. A lock whose owner process is gone, or which is older than
``stale_after`` seconds, is considered stale and is taken over.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path


class LockError(RuntimeError):
    """Could not acquire the lock within the timeout."""


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if handle:
                kernel32.CloseHandle(handle)
                return True
            # Access denied means the process exists but belongs to someone else.
            return int(kernel32.GetLastError()) == 5
        except Exception:  # noqa: BLE001 - cannot check, assume alive
            return True
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


class FileLock:
    def __init__(
        self,
        path: Path,
        *,
        timeout: float = 180.0,
        stale_after: float = 900.0,
        poll: float = 0.2,
    ) -> None:
        self.path = Path(path)
        self.timeout = timeout
        self.stale_after = stale_after
        self.poll = poll
        self._owned = False

    def _write(self) -> None:
        data = json.dumps({"pid": os.getpid(), "ts": time.time()})
        fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        try:
            os.write(fd, data.encode("utf-8"))
        finally:
            os.close(fd)

    def _read_info(self) -> tuple[int | None, float | None]:
        try:
            raw = self.path.read_text(encoding="utf-8").strip()
            info = json.loads(raw)
            pid = info.get("pid")
            ts = info.get("ts")
            return (int(pid) if isinstance(pid, (int, float)) else None,
                    float(ts) if isinstance(ts, (int, float)) else None)
        except (OSError, ValueError):
            return None, None

    def _is_stale(self) -> bool:
        pid, ts = self._read_info()
        now = time.time()
        if ts is not None and now - ts > self.stale_after:
            return True
        if pid is None:
            # Unreadable or partially written lock: stale if old enough.
            try:
                return now - self.path.stat().st_mtime > 5.0
            except OSError:
                return True
        return not _pid_alive(pid)

    def acquire(self) -> "FileLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                self._write()
                self._owned = True
                return self
            except FileExistsError:
                if self._is_stale():
                    try:
                        self.path.unlink()
                    except OSError:
                        pass
                    continue
                if time.monotonic() >= deadline:
                    raise LockError(f"lock is held by another process: {self.path}")
                time.sleep(self.poll)

    def release(self) -> None:
        if not self._owned:
            return
        self._owned = False
        pid, _ts = self._read_info()
        if pid is None or pid == os.getpid():
            try:
                self.path.unlink()
            except OSError:
                pass

    def __enter__(self) -> "FileLock":
        return self.acquire()

    def __exit__(self, *exc: object) -> None:
        self.release()
