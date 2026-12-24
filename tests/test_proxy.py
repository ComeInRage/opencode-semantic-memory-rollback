#!/usr/bin/env python3
"""End-to-end tests of the local MCP proxy with a fake memory daemon."""

from __future__ import annotations

import hashlib
import http.client
import json
import logging
import shutil
import sqlite3
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import support as S  # noqa: E402
from impl.deltas import apply_delta_schema  # noqa: E402
from impl.lockfile import FileLock  # noqa: E402
from ghmem_mcp_proxy import (  # noqa: E402
    ProxyConfig,
    SERVICE_NAME,
    create_server,
)


class FakeMemoryDaemon:
    """Small HTTP upstream mimicking the product's MCP result shapes."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.requests: list[dict] = []
        self.fail_next = False
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args) -> None:  # noqa: ANN002
                pass

            def _read(self) -> bytes:
                length = int(self.headers.get("Content-Length") or 0)
                return self.rfile.read(length) if length else b""

            def _send(self, payload: object) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:  # noqa: N802
                raw = self._read()
                payload = json.loads(raw.decode("utf-8"))
                outer.requests.append(
                    {
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "payload": payload,
                    }
                )
                if outer.fail_next:
                    outer.fail_next = False
                    body = b'{"error": "upstream failed"}'
                    self.send_response(500)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                messages = payload if isinstance(payload, list) else [payload]
                responses = [outer.handle_message(m) for m in messages]
                self._send(responses if isinstance(payload, list) else responses[0])

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)

    def _db(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    def handle_message(self, message: dict) -> dict:
        msg_id = message.get("id")
        method = message.get("method")
        if method != "tools/call":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": []}}
        params = message.get("params") or {}
        name = params.get("name")
        args = params.get("arguments") or {}
        text = self._call_tool(name, args)
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {"content": [{"type": "text", "text": text}]},
        }

    def _call_tool(self, name: str, args: dict) -> str:
        conn = self._db()
        try:
            if name == "remember":
                content = args.get("content", "")
                category = args.get("category", "fact")
                content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
                row = conn.execute(
                    "SELECT id FROM memories WHERE category = ? AND content_hash = ? LIMIT 1",
                    (category, content_hash),
                ).fetchone()
                if row is not None:
                    mid = int(row["id"])
                else:
                    cur = conn.execute(
                        "INSERT INTO memories(source_file, project, category, content, "
                        "content_hash, created_at) VALUES (?, ?, ?, ?, ?, datetime('now'))",
                        (
                            "opencode:session:test",
                            args.get("project", "test-project"),
                            category,
                            content,
                            content_hash,
                        ),
                    )
                    mid = int(cur.lastrowid)
                return repr({"status": "stored", "memory_id": mid})
            if name == "edit_memory":
                mid = int(args["memory_id"])
                conn.execute(
                    "UPDATE memories SET content = ? WHERE id = ?",
                    (args.get("content"), mid),
                )
                return repr(
                    {
                        "status": "updated",
                        "memory_id": mid,
                        "updated_fields": ["content"],
                    }
                )
            if name == "archive_memory":
                mid = int(args["memory_id"])
                row = conn.execute(
                    "SELECT * FROM memories WHERE id = ?", (mid,)
                ).fetchone()
                if row is None:
                    return repr({"error": f"Memory {mid} not found"})
                conn.execute(
                    "INSERT INTO archived_memories(id, source_file, source_line, category, "
                    "content, what, why, learned, created_at, expires_at, resolved_at, "
                    "archived_at, archive_reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
                    "datetime('now'), ?)",
                    (
                        row["id"],
                        row["source_file"],
                        row["source_line"],
                        row["category"],
                        row["content"],
                        row["what"],
                        row["why"],
                        row["learned"],
                        row["created_at"],
                        row["expires_at"],
                        row["resolved_at"],
                        args.get("reason", "test"),
                    ),
                )
                conn.execute("DELETE FROM memories WHERE id = ?", (mid,))
                return repr({"status": "archived", "memory_id": mid})
            if name == "delete_memory":
                mid = int(args["memory_id"])
                cur = conn.execute("DELETE FROM memories WHERE id = ?", (mid,))
                if cur.rowcount:
                    return repr({"status": "deleted", "memory_id": mid})
                return repr({"error": f"Memory {mid} not found"})
            if name == "fail_tool":
                return repr({"error": "boom"})
            return repr({"error": f"Unknown tool: {name}"})
        finally:
            conn.close()


class ProxyTest(unittest.TestCase):
    def setUp(self) -> None:
        logging.getLogger("ghmem_mcp_proxy").addHandler(logging.NullHandler())
        self.tmp, self.db, self.vectors = S.make_workspace()
        self.conn = S.connect(self.db)
        apply_delta_schema(self.conn)
        self.opencode = S.make_opencode_db(
            self.tmp / "opencode.db",
            [],
            sessions=[
                ("ses_root", None),
                ("ses_child", "ses_root"),
                ("ses_other", None),
            ],
        )
        self.upstream = FakeMemoryDaemon(self.db)
        self.state = self.tmp / "state"
        self.config = ProxyConfig(
            port=0,
            upstream_url=self.upstream.url,
            db_path=self.db,
            opencode_db=self.opencode,
            state_dir=self.state,
            lock_timeout=0.3,
            request_timeout=5.0,
        )
        self.server = create_server(self.config)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.config.port

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.upstream.stop()
        self.conn.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def request(
        self,
        payload: object,
        *,
        session: str | None = "ses_root",
        path: str = "/mcp",
        method: str = "POST",
    ) -> tuple[int, dict | str]:
        body = json.dumps(payload).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if session:
            headers["x-opencode-session"] = session
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(method, path, body=body if method == "POST" else None, headers=headers)
            response = conn.getresponse()
            raw = response.read().decode("utf-8")
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = raw
            return response.status, parsed
        finally:
            conn.close()

    def tool_call(self, name: str, args: dict, *, session: str | None = "ses_root", msg_id: int = 1):
        return self.request(
            {
                "jsonrpc": "2.0",
                "id": msg_id,
                "method": "tools/call",
                "params": {"name": name, "arguments": args},
            },
            session=session,
        )

    def deltas(self) -> list[dict]:
        return [
            dict(r)
            for r in self.conn.execute("SELECT * FROM memory_deltas ORDER BY seq")
        ]

    def test_health_endpoint(self) -> None:
        status, data = self.request({}, path="/health", method="GET")
        self.assertEqual(status, 200)
        self.assertEqual(data["service"], SERVICE_NAME)
        self.assertEqual(data["status"], "ok")

    def test_remember_creates_delta_with_exact_session_and_forwards_headers(self) -> None:
        status, data = self.tool_call(
            "remember",
            {"content": "proxy insert", "category": "fact"},
            session="ses_child",
        )
        self.assertEqual(status, 200)
        self.assertIn("'status': 'stored'", data["result"]["content"][0]["text"])
        self.assertEqual(self.upstream.requests[0]["path"], "/mcp")
        self.assertEqual(
            self.upstream.requests[0]["headers"].get("x-opencode-session"), "ses_child"
        )
        deltas = self.deltas()
        self.assertEqual(len(deltas), 1)
        d = deltas[0]
        self.assertEqual(d["op"], "INSERT")
        # The proxy resolves the subagent session to the root session.
        self.assertEqual(d["session_id"], "ses_root")
        self.assertIsNone(d["old_json"])
        self.assertIn("proxy insert", d["new_json"])

    def test_duplicate_remember_through_proxy_does_not_create_second_delta(self) -> None:
        first = self.tool_call(
            "remember", {"content": "dup content", "category": "fact"}, session="ses_root"
        )
        second = self.tool_call(
            "remember", {"content": "dup content", "category": "fact"}, session="ses_other"
        )
        self.assertEqual(first[0], 200)
        self.assertEqual(second[0], 200)
        deltas = self.deltas()
        self.assertEqual(len(deltas), 1)
        self.assertEqual(deltas[0]["session_id"], "ses_root")
        rows = self.conn.execute(
            "SELECT COUNT(*) FROM memories WHERE content = 'dup content'"
        ).fetchone()[0]
        self.assertEqual(rows, 1)

    def test_edit_archive_delete_create_deltas(self) -> None:
        mid = 1
        old_content = S.row(self.conn, mid)["content"]
        status, _ = self.tool_call(
            "edit_memory", {"memory_id": mid, "content": "edited via proxy"}
        )
        self.assertEqual(status, 200)
        status, _ = self.tool_call("archive_memory", {"memory_id": 2})
        self.assertEqual(status, 200)
        status, _ = self.tool_call("delete_memory", {"memory_id": 3})
        self.assertEqual(status, 200)
        deltas = self.deltas()
        self.assertEqual([d["op"] for d in deltas], ["UPDATE", "DELETE", "DELETE"])
        self.assertEqual([d["memory_id"] for d in deltas], [mid, 2, 3])
        self.assertTrue(all(d["session_id"] == "ses_root" for d in deltas))
        self.assertIn(old_content, deltas[0]["old_json"])
        self.assertIn("edited via proxy", deltas[0]["new_json"])
        self.assertIsNone(deltas[1]["new_json"])
        self.assertIsNone(S.row(self.conn, 2))

    def test_error_result_and_untracked_tool_create_no_delta(self) -> None:
        status, _ = self.tool_call("fail_tool", {})
        self.assertEqual(status, 200)
        # Tracked tool whose upstream result is an error: no delta.
        status, _ = self.tool_call("edit_memory", {"memory_id": 999999, "content": "x"})
        self.assertEqual(status, 200)
        status, _ = self.request(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
        )
        self.assertEqual(status, 200)
        status, _ = self.tool_call("recall", {"query": "x"})
        self.assertEqual(status, 200)
        self.assertEqual(self.deltas(), [])

    def test_no_session_header_forwards_without_delta(self) -> None:
        status, _ = self.tool_call(
            "remember",
            {"content": "background via proxy", "category": "fact"},
            session=None,
        )
        self.assertEqual(status, 200)
        self.assertEqual(self.deltas(), [])
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM memories WHERE content = 'background via proxy'"
            ).fetchone()[0],
            1,
        )

    def test_outdated_schema_forwards_without_delta(self) -> None:
        self.conn.execute(
            "UPDATE memory_rollback_meta SET value = '999' WHERE key = 'schema_version'"
        )
        status, _ = self.tool_call(
            "remember", {"content": "while outdated", "category": "fact"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(self.deltas(), [])
        self.conn.execute(
            "UPDATE memory_rollback_meta SET value = '1' WHERE key = 'schema_version'"
        )

    def test_busy_rollback_lock_forwards_without_delta(self) -> None:
        lock = FileLock(self.state / "rollback.lock", timeout=2.0)
        lock.acquire()
        try:
            status, _ = self.tool_call(
                "remember", {"content": "while locked", "category": "fact"}
            )
        finally:
            lock.release()
        self.assertEqual(status, 200)
        self.assertEqual(self.deltas(), [])
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM memories WHERE content = 'while locked'"
            ).fetchone()[0],
            1,
        )
        # Once the lock is free the next tracked call is attributed again.
        status, _ = self.tool_call(
            "remember", {"content": "after lock", "category": "fact"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(self.deltas()), 1)

    def test_batch_json_rpc_is_attributed(self) -> None:
        status, data = self.request(
            [
                {
                    "jsonrpc": "2.0",
                    "id": 10,
                    "method": "tools/call",
                    "params": {
                        "name": "remember",
                        "arguments": {"content": "batch one", "category": "fact"},
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 11,
                    "method": "tools/call",
                    "params": {
                        "name": "remember",
                        "arguments": {"content": "batch two", "category": "fact"},
                    },
                },
            ]
        )
        self.assertEqual(status, 200)
        self.assertIsInstance(data, list)
        deltas = self.deltas()
        self.assertEqual([d["op"] for d in deltas], ["INSERT", "INSERT"])
        self.assertTrue(all(d["session_id"] == "ses_root" for d in deltas))


if __name__ == "__main__":
    unittest.main(verbosity=2)
