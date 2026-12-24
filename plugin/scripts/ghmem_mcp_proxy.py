#!/usr/bin/env python3
"""Local MCP proxy of opencode-semantic-memory-rollback.

OpenCode talks to this proxy (default http://127.0.0.1:9825/mcp); the proxy
forwards every request unchanged to the opencode-semantic-memory daemon
(default http://127.0.0.1:9824) and attributes memory-writing tool calls to
the OpenCode session from the ``x-opencode-session`` header.

Attribution happens AFTER the memory tool returns and BEFORE its response is
returned to OpenCode: the proxy inserts the delta into ``memory_deltas`` with
the exact session id. Any attribution error is logged and swallowed; the daemon
response is always forwarded unchanged.
"""

from __future__ import annotations

import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) in sys.path:
    sys.path.remove(str(SCRIPTS_DIR))
sys.path.insert(0, str(SCRIPTS_DIR))

import argparse
import http.client
import json
import logging
import os
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

from impl import attribution, paths, sessions  # noqa: E402
from impl.lockfile import FileLock, LockError  # noqa: E402

SERVICE_NAME = "opencode-semantic-memory-rollback-proxy"
PROXY_VERSION = "1"

logger = logging.getLogger("ghmem_mcp_proxy")

_HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
    }
)


class ProxyConfig:
    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int | None = None,
        upstream_url: str | None = None,
        db_path: Path | None = None,
        opencode_db: Path | None = None,
        state_dir: Path | None = None,
        lock_timeout: float = 10.0,
        request_timeout: float = 120.0,
        db_timeout: float = 5.0,
    ) -> None:
        self.host = host
        self.port = int(port if port is not None else paths.proxy_port())
        self.upstream_url = (upstream_url or paths.upstream_url()).rstrip("/")
        parsed = urlsplit(self.upstream_url)
        self.upstream_scheme = parsed.scheme or "http"
        self.upstream_host = parsed.hostname or "127.0.0.1"
        self.upstream_port = parsed.port or (
            443 if self.upstream_scheme == "https" else 80
        )
        self.upstream_base_path = parsed.path.rstrip("/")
        self.db_path = Path(db_path) if db_path else paths.db_path()
        self.opencode_db = (
            Path(opencode_db) if opencode_db else paths.opencode_db_path()
        )
        self.state_dir = Path(state_dir) if state_dir else paths.state_dir()
        self.lock_path = self.state_dir / "rollback.lock"
        self.pid_path = self.state_dir / "mcp-proxy.pid"
        self.log_path = self.state_dir / "mcp-proxy.log"
        self.lock_timeout = float(lock_timeout)
        self.request_timeout = float(request_timeout)
        self.db_timeout = float(db_timeout)
        self.process_lock = threading.Lock()

    def upstream_path(self, request_path: str) -> str:
        path = request_path if request_path.startswith("/") else "/" + request_path
        if not self.upstream_base_path:
            return path
        if path == self.upstream_base_path or path.startswith(
            self.upstream_base_path + "/"
        ) or path.startswith(self.upstream_base_path + "?"):
            return path
        return self.upstream_base_path + path


def setup_logging(log_file: Path, *, level: int = logging.INFO) -> None:
    logger.setLevel(level)
    logger.propagate = False
    log_file.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(log_file, encoding="utf-8")
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    )
    for old in list(logger.handlers):
        logger.removeHandler(old)
        try:
            old.close()
        except Exception:  # noqa: BLE001
            pass
    logger.addHandler(handler)


def _connect_db(config: ProxyConfig) -> sqlite3.Connection:
    conn = sqlite3.connect(
        str(config.db_path),
        timeout=config.db_timeout,
        isolation_level=None,
    )
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout={int(config.db_timeout * 1000)}")
    return conn


def _extract_session_id(headers: Any) -> str | None:
    for name in (
        "x-opencode-session",
        "x-opencode-session-id",
        "x-opencode-parent-session-id",
    ):
        value = headers.get(name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _extract_tool_calls(payload: Any) -> list[dict[str, Any]]:
    """Return tracked tools/call entries from a JSON-RPC message or batch."""
    messages = payload if isinstance(payload, list) else [payload]
    calls: list[dict[str, Any]] = []
    for msg in messages:
        if not isinstance(msg, dict) or msg.get("method") != "tools/call":
            continue
        params = msg.get("params")
        if not isinstance(params, dict):
            continue
        name = params.get("name")
        args = params.get("arguments")
        if not isinstance(name, str) or not isinstance(args, dict):
            continue
        if not attribution.is_tracked_tool(name):
            continue
        calls.append(
            {
                "id": msg.get("id"),
                "name": attribution.normalize_tool_name(name),
                "args": args,
            }
        )
    return calls


def _response_messages(payload: Any) -> list[dict[str, Any]]:
    messages = payload if isinstance(payload, list) else [payload]
    return [m for m in messages if isinstance(m, dict)]


def _tool_result_text(message: dict[str, Any]) -> str | None:
    result = message.get("result")
    if not isinstance(result, dict):
        return None
    if message.get("error") is not None:
        return None
    if result.get("isError"):
        return None
    content = result.get("content")
    if not isinstance(content, list):
        return None
    texts: list[str] = []
    for item in content:
        if (
            isinstance(item, dict)
            and item.get("type") == "text"
            and isinstance(item.get("text"), str)
        ):
            texts.append(item["text"])
    return "\n".join(texts) if texts else None


class ProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = f"ghmem-mcp-proxy/{PROXY_VERSION}"

    @property
    def config(self) -> ProxyConfig:
        return self.server.config  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        logger.debug("%s %s", self.address_string(), fmt % args)

    # ------------------------------------------------------------------ #
    # HTTP helpers
    # ------------------------------------------------------------------ #

    def _read_body(self) -> bytes:
        encoding = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in encoding:
            chunks: list[bytes] = []
            while True:
                line = self.rfile.readline()
                if not line:
                    break
                size_text = line.split(b";", 1)[0].strip()
                try:
                    size = int(size_text, 16)
                except ValueError:
                    break
                if size == 0:
                    while True:
                        trailer = self.rfile.readline()
                        if trailer in (b"", b"\r\n", b"\n"):
                            break
                    break
                chunks.append(self.rfile.read(size))
                self.rfile.read(2)
            return b"".join(chunks)
        length_raw = self.headers.get("Content-Length")
        if not length_raw:
            return b""
        try:
            length = int(length_raw)
        except ValueError:
            return b""
        if length <= 0:
            return b""
        return self.rfile.read(length)

    def _send_bytes(
        self,
        status: int,
        reason: str | None,
        headers: list[tuple[str, str]],
        body: bytes,
    ) -> None:
        try:
            self.send_response_only(status, reason or None)
            for key, value in headers:
                if key.lower() in _HOP_BY_HOP or key.lower() == "content-length":
                    continue
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(
            status,
            None,
            [("Content-Type", "application/json")],
            body,
        )

    def _health_payload(self) -> dict[str, Any]:
        return {
            "status": "ok",
            "service": SERVICE_NAME,
            "version": PROXY_VERSION,
            "pid": os.getpid(),
            "port": self.server.server_address[1],  # type: ignore[attr-defined]
            "upstream": self.config.upstream_url,
        }

    # ------------------------------------------------------------------ #
    # Upstream forwarding
    # ------------------------------------------------------------------ #

    def _upstream_headers(self, body: bytes) -> dict[str, str]:
        headers: dict[str, str] = {}
        for key, value in self.headers.items():
            lower = key.lower()
            if lower in _HOP_BY_HOP or lower in ("host", "content-length", "accept-encoding"):
                continue
            headers[key] = value
        headers["Host"] = f"{self.config.upstream_host}:{self.config.upstream_port}"
        headers["Accept-Encoding"] = "identity"
        if body or self.command in ("POST", "PUT", "PATCH"):
            headers["Content-Length"] = str(len(body))
        return headers

    def _forward(self, method: str, body: bytes) -> tuple[int, str, list[tuple[str, str]], bytes] | None:
        config = self.config
        path = config.upstream_path(self.path)
        headers = self._upstream_headers(body)
        conn_cls = (
            http.client.HTTPSConnection
            if config.upstream_scheme == "https"
            else http.client.HTTPConnection
        )
        conn = conn_cls(
            config.upstream_host,
            config.upstream_port,
            timeout=config.request_timeout,
        )
        try:
            conn.request(
                method,
                path,
                body=body if body or method in ("POST", "PUT", "PATCH") else None,
                headers=headers,
            )
            response = conn.getresponse()
            resp_body = response.read()
            resp_headers = response.getheaders()
            return response.status, response.reason or "", resp_headers, resp_body
        except (OSError, http.client.HTTPException) as exc:
            logger.warning("upstream request failed: %s", str(exc)[:300])
            return None
        finally:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass

    def _send_upstream(
        self,
        result: tuple[int, str, list[tuple[str, str]], bytes] | None,
    ) -> None:
        if result is None:
            self._send_json(
                502,
                {"error": "Bad Gateway", "message": "memory daemon is unavailable"},
            )
            return
        status, reason, headers, body = result
        self._send_bytes(status, reason, headers, body)

    # ------------------------------------------------------------------ #
    # MCP attribution
    # ------------------------------------------------------------------ #

    def _process_mcp(
        self, body: bytes
    ) -> tuple[int, str, list[tuple[str, str]], bytes] | None:
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return self._forward("POST", body)

        calls = _extract_tool_calls(payload)
        if not calls:
            return self._forward("POST", body)
        raw_session = _extract_session_id(self.headers)
        if not raw_session:
            logger.info("tracked memory call without session header; forward untracked")
            return self._forward("POST", body)

        config = self.config
        if not config.process_lock.acquire(timeout=config.lock_timeout):
            logger.warning("proxy write queue busy; forward untracked")
            return self._forward("POST", body)

        lock: FileLock | None = None
        conn: sqlite3.Connection | None = None
        try:
            try:
                lock = FileLock(config.lock_path, timeout=config.lock_timeout)
                lock.acquire()
            except LockError as exc:
                logger.warning("rollback lock busy (%s); forward untracked", exc)
                lock = None
                return self._forward("POST", body)

            try:
                conn = _connect_db(config)
                if not attribution.schema_is_current(conn):
                    logger.warning(
                        "add-on schema is missing or outdated; forward untracked "
                        "(run install_deltas.py)"
                    )
                    return self._forward("POST", body)
            except sqlite3.Error as exc:
                logger.warning("cannot open memory.db for attribution: %s", exc)
                return self._forward("POST", body)

            root = raw_session
            try:
                resolved = sessions.session_root(config.opencode_db, raw_session)
                if resolved:
                    root = resolved
            except Exception as exc:  # noqa: BLE001 - fall back to header id
                logger.warning("session root resolution failed: %s", str(exc)[:200])

            snapshots: list[dict[str, Any]] = []
            try:
                for call in calls:
                    snapshot = attribution.snapshot_before(
                        conn, call["name"], call["args"]
                    )
                    if snapshot is not None:
                        snapshots.append({"call": call, "snapshot": snapshot})
            except sqlite3.Error as exc:
                logger.warning("snapshot failed: %s", exc)
                return self._forward("POST", body)

            if not snapshots:
                return self._forward("POST", body)

            result = self._forward("POST", body)
            if result is None:
                return None
            status, _reason, _headers, resp_body = result
            if 200 <= status < 300:
                try:
                    response_payload = json.loads(resp_body.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    response_payload = None
                if response_payload is not None:
                    by_id: dict[Any, dict[str, Any]] = {}
                    for message in _response_messages(response_payload):
                        if "id" in message:
                            by_id[message["id"]] = message
                    for item in snapshots:
                        call = item["call"]
                        response_message = by_id.get(call["id"])
                        if response_message is None:
                            continue
                        text = _tool_result_text(response_message)
                        if text is None:
                            continue
                        try:
                            inserted = attribution.attribute_response(
                                conn,
                                item["snapshot"],
                                text,
                                root,
                            )
                            if inserted:
                                logger.info(
                                    "attributed tool=%s session=%s ops=%s memory_ids=%s",
                                    call["name"],
                                    root,
                                    [d["op"] for d in inserted],
                                    [d["memory_id"] for d in inserted],
                                )
                        except Exception as exc:  # noqa: BLE001
                            logger.warning(
                                "attribution failed for %s: %s",
                                call["name"],
                                str(exc)[:300],
                            )
            return result
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass
            if lock is not None:
                lock.release()
            config.process_lock.release()

    # ------------------------------------------------------------------ #
    # HTTP methods
    # ------------------------------------------------------------------ #

    def _handle(self, method: str) -> None:
        path = urlsplit(self.path).path
        if method == "GET" and path == "/health":
            self._send_json(200, self._health_payload())
            return

        body = b""
        if method in ("POST", "PUT", "PATCH", "DELETE"):
            body = self._read_body()

        if method == "POST" and path.endswith("/mcp"):
            result = self._process_mcp(body)
        else:
            result = self._forward(method, body)
        self._send_upstream(result)

    def do_GET(self) -> None:  # noqa: N802
        self._handle("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._handle("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._handle("PUT")

    def do_PATCH(self) -> None:  # noqa: N802
        self._handle("PATCH")

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle("DELETE")

    def do_HEAD(self) -> None:  # noqa: N802
        self._handle("HEAD")

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._handle("OPTIONS")


class ProxyHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows SO_REUSEADDR allows a second process to bind the same port,
    # which defeats the single-instance health check.
    allow_reuse_address = os.name != "nt"


def create_server(config: ProxyConfig) -> ThreadingHTTPServer:
    httpd = ProxyHTTPServer((config.host, config.port), ProxyHandler)
    httpd.config = config  # type: ignore[attr-defined]
    config.port = int(httpd.server_address[1])
    return httpd


def check_health(port: int, *, timeout: float = 0.5) -> dict[str, Any] | None:
    conn = http.client.HTTPConnection("127.0.0.1", int(port), timeout=timeout)
    try:
        conn.request("GET", "/health")
        response = conn.getresponse()
        body = response.read()
        if response.status != 200:
            return None
        data = json.loads(body.decode("utf-8"))
        if isinstance(data, dict) and data.get("service") == SERVICE_NAME:
            return data
    except (OSError, http.client.HTTPException, ValueError, UnicodeDecodeError):
        return None
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
    return None


def _write_pid(config: ProxyConfig) -> None:
    try:
        config.state_dir.mkdir(parents=True, exist_ok=True)
        config.pid_path.write_text(
            json.dumps(
                {
                    "pid": os.getpid(),
                    "port": config.port,
                    "version": PROXY_VERSION,
                    "upstream": config.upstream_url,
                }
            ),
            encoding="utf-8",
        )
    except OSError as exc:
        logger.warning("cannot write proxy pid file: %s", exc)


def _remove_pid(config: ProxyConfig) -> None:
    try:
        data = json.loads(config.pid_path.read_text(encoding="utf-8"))
        if int(data.get("pid", -1)) == os.getpid():
            config.pid_path.unlink(missing_ok=True)
    except (OSError, ValueError, TypeError):
        pass


def serve(config: ProxyConfig) -> int:
    try:
        httpd = create_server(config)
    except OSError as exc:
        existing = check_health(config.port)
        if existing is not None:
            logger.info(
                "proxy already running on 127.0.0.1:%s (pid %s)",
                config.port,
                existing.get("pid"),
            )
            return 0
        logger.error("cannot bind 127.0.0.1:%s: %s", config.port, exc)
        return 1

    _write_pid(config)
    logger.info(
        "proxy listening on 127.0.0.1:%s upstream=%s db=%s",
        config.port,
        config.upstream_url,
        config.db_path,
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        _remove_pid(config)
        logger.info("proxy stopped")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", nargs="?", default="serve", choices=["serve"])
    parser.add_argument("--port", type=int, help="local proxy port (default 9825)")
    parser.add_argument("--upstream", help="memory daemon base URL")
    parser.add_argument("--db", help="override memory.db path")
    parser.add_argument("--opencode-db", help="override OpenCode database path")
    parser.add_argument("--state-dir", help="override state directory")
    parser.add_argument(
        "--lock-timeout", type=float, default=10.0, help="seconds to wait for rollback lock"
    )
    args = parser.parse_args(argv)

    state_dir = Path(args.state_dir).expanduser() if args.state_dir else paths.state_dir()
    config = ProxyConfig(
        port=args.port,
        upstream_url=args.upstream,
        db_path=Path(args.db).expanduser() if args.db else None,
        opencode_db=Path(args.opencode_db).expanduser() if args.opencode_db else None,
        state_dir=state_dir,
        lock_timeout=args.lock_timeout,
    )
    setup_logging(config.log_path)
    return serve(config)


if __name__ == "__main__":
    sys.exit(main())
