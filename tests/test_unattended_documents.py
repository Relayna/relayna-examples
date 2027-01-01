"""Exercise separate caller processes against scripted Gateway HTTP responses."""

from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from threading import Thread
import time
import unittest
from urllib.parse import parse_qs, urlsplit

import unattended_documents as scenario

APPROVE = [
    "approve",
    "--read",
    "demo.document.metadata@1",
    "--summary",
    "demo.document.summary@3",
    "--document-id",
    "doc-7",
    "--delay",
    "1",
]


class ScenarioTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = root / "request.db"
        self.key = root / "app.key"
        self.key.write_text("synthetic-app")
        (root / "synthetic_identity.py").write_text('def supply():\n    return "synthetic.user.jwt"\n')
        summary = json.loads(Path("summary_worker/method.json").read_text())
        self.read = dict(
            summary,
            id="demo.document.metadata",
            revision="1",
            service="demo-metadata",
            execution="sync",
            agent_bearing=False,
            required_permissions=["documents:read"],
            invoke={"method": "POST", "route": "/services/demo-metadata/metadata"},
            output_schema={
                "type": "object",
                "properties": {"title": {"type": "string"}},
                "required": ["title"],
                "additionalProperties": False,
            },
        )
        self.catalog = [self.read, summary]
        self.calls = []
        self.revoked = set()
        self.events = []
        self.lost_receipt = False
        self.gap = True
        self.status = "checkpointed"
        reply = self.reply

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = self.rfile.read(int(self.headers.get("content-length", 0)))
                code, payload = reply(urlsplit(self.path), self.headers, json.loads(body or b"{}"))
                self.send_response(code)
                self.send_header("content-type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode())

            do_POST = do_GET

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        thread = Thread(target=server.serve_forever, args=(0.05,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.gateway = f"http://127.0.0.1:{server.server_port}"

    def reply(self, url, headers, body):
        if (
            headers.get("Authorization") != "Bearer synthetic.user.jwt"
            or headers.get("X-Relayna-Key") != "synthetic-app"
        ):
            return 401, {}
        path = url.path
        self.calls.append(path)
        if path == "/v1/methods":
            return 200, {"version": "1.0", "items": self.catalog}
        for method in self.catalog:
            if path == "/v1/methods/" + method["id"]:
                return 200, method
        if path == "/v1/grants":
            if body.get("consent") is not True or body.get("input") != {"document_id": "doc-7"}:
                return 403, {}
            operation = headers["Relayna-Operation-Id"]
            return 200, {
                "grant_ref": "private-" + operation,
                "operation_id": operation,
                "expires_at": "2099-01-01T00:00:00Z",
                "max_uses": 1,
            }
        grant = headers.get("Relayna-Grant-Ref")
        if not grant or grant in self.revoked:
            return 403, {}
        if path == "/v1/grants/revoke":
            self.revoked.add(grant)
            return 200, {"revoked": True}
        if path == "/v1/grants/check":
            return 200, {"allowed": True}
        if path == self.read["invoke"]["route"]:
            self.read_time = time.time()
            return 200, {"title": "Lunar garden"}
        if path == "/v1/tasks":
            self.task = body["task_id"]
            for index, phase in enumerate(("scheduled", "checkpointed", "processing", "completed")):
                self.events.append(
                    {
                        "spec_version": "1.0",
                        "task_id": self.task,
                        "status": phase,
                        "timestamp": "2026-01-01T00:00:00Z",
                        "event_id": str(index),
                        "attempt_id": "before" if index < 2 else "after",
                    }
                )
            self.events[-1].update(
                meta={"cell": {"cell_id": "cell-1", "execution_id": "exec-1"}},
                result={"text": "Private synthetic summary"},
            )
            return (503, {}) if self.lost_receipt else (202, {"task_id": self.task})
        if path == "/v1/tasks/" + self.task:
            event = next(event for event in self.events if event["status"] == self.status)
            return 200, {"task_id": self.task, "event": event}
        if path == f"/v1/tasks/{self.task}/history":
            after = parse_qs(url.query).get("after", [None])[0]
            if after == "unknown-cursor" and self.gap:
                return 410, {}
            events = self.events[1:] if after == "0" else self.events
            return 200, {"task_id": self.task, "events": events, "count": len(events)}
        return 404, {}

    def cli(self, *args, code=0):
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join([str(self.state.parent), env.get("PYTHONPATH", "")])
        result = subprocess.run(
            [
                sys.executable,
                scenario.__file__,
                "--gateway",
                self.gateway,
                "--state",
                self.state,
                "--app-key-file",
                self.key,
                "--token-source",
                "synthetic_identity:supply",
                *args,
            ],
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
        )
        self.assertEqual(result.returncode, code, result.stderr)
        for protected in ("private-", "synthetic.user.jwt", "synthetic-app", "Private synthetic summary"):
            self.assertNotIn(protected, result.stdout + result.stderr)
        if code:
            self.assertEqual(result.stdout, "")
            return
        return json.loads(result.stdout)

    def count(self):
        with closing(sqlite3.connect(self.state)) as db:
            return db.execute("SELECT count(*) FROM inbox").fetchone()[0]

    def test_exit_reclaim_replay_duplicate_and_revoke(self):
        approved = self.cli(*APPROVE)
        self.assertEqual(self.calls.count("/v1/grants"), 2)
        self.assertNotIn("/v1/tasks", self.calls)
        self.assertNotIn(self.read["invoke"]["route"], self.calls)
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o600)
        self.cli(*APPROVE, code=1)
        self.assertTrue(self.cli("wake")["title_verified"])
        self.assertGreaterEqual(self.read_time, approved["due"])
        self.cli("wake", code=1)
        self.assertEqual(self.cli("checkpoint")["attempt_id"], "before")
        self.status = "completed"
        result = self.cli("finish", "--require-reclaim")
        self.assertEqual(result["task_id"], approved["task_id"])
        self.assertTrue(result["reclaimed"] and result["gap_recovered"] and result["new_message"])
        self.assertFalse(self.cli("finish")["new_message"])
        self.assertEqual(self.cli("inbox")["receipts"], 1)
        self.assertTrue(self.cli("revoke")["withheld"])
        self.cli("inbox", code=1)
        self.cli("finish", code=1)
        self.assertEqual(self.count(), 1)
        self.assertEqual(len(self.revoked), 2)
        self.assertEqual(self.calls.count("/v1/tasks"), 1)
        self.assertEqual(self.calls.count(self.read["invoke"]["route"]), 1)
        for value in (b"synthetic.user.jwt", b"synthetic-app", b"Private synthetic summary"):
            self.assertNotIn(value, self.state.read_bytes())

    def test_lost_receipt_cannot_repeat_and_incomplete_proof_cannot_publish(self):
        self.cli(*APPROVE)
        self.lost_receipt = True
        self.cli("wake", code=1)
        self.cli("wake", code=1)
        self.assertEqual(self.calls.count("/v1/tasks"), 1)
        self.status = "completed"
        self.events[1]["attempt_id"] = "after"
        self.cli("finish", "--require-reclaim", code=1)
        self.gap = False
        self.cli("finish", code=1)
        self.gap = True
        del self.events[-1]["meta"]
        self.cli("finish", code=1)
        self.assertEqual(self.count(), 0)
        self.assertTrue(self.cli("revoke")["withheld"])
        self.assertEqual(self.count(), 0)

    def test_stale_selection_never_granted(self):
        self.catalog[-1]["revision"] = "4"
        self.cli(*APPROVE, code=1)
        self.assertEqual(self.calls, ["/v1/methods"])

    def test_swapped_grants_cannot_dispatch(self):
        self.cli(*APPROVE)
        with closing(sqlite3.connect(self.state)) as db, db:
            db.execute("UPDATE schedule SET lookup=summary, summary=lookup")
        self.cli("wake", code=1)
        self.assertNotIn("/v1/tasks", self.calls)
        self.assertNotIn(self.read["invoke"]["route"], self.calls)
