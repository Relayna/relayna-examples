"""Exercise separate caller processes against scripted Gateway HTTP responses."""

from contextlib import closing, redirect_stdout, redirect_stderr
from datetime import UTC, datetime, timedelta
from io import StringIO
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
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from relayna.delegation import DelegatedMethodsClient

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
        self.issued = []
        self.reject_excess = True
        self.deny_delivery = False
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
            if len(self.issued) == 2 and self.reject_excess:
                return 403, {}
            grant_ref = str(uuid4())
            self.issued.append((grant_ref, body))
            expiry = datetime.now(UTC) + timedelta(seconds=body["expires_in"])
            return 200, {
                "grant_ref": grant_ref,
                "operation_id": operation,
                "expires_at": expiry.isoformat().replace("+00:00", "Z"),
                "max_uses": 1,
            }
        grant = headers.get("Relayna-Grant-Ref")
        if not grant or grant in self.revoked:
            return 403, {}
        if path == "/v1/grants/revoke":
            self.revoked.add(grant)
            return 200, {"revoked": True}
        if path == "/v1/grants/check":
            if self.deny_delivery and body["stage"] == "deliver":
                return 403, {}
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
        self.assertEqual(self.issued[0][1]["budget"], {"max_operations": 2})
        self.assertEqual(self.issued[1][1]["budget"], {"parent_grant_ref": self.issued[0][0]})
        self.assertEqual(self.issued[0][1]["expires_in"], 1800)
        self.assertTrue(self.cli("verify-budget", "--consent-probe")["budget_exhausted"])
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
        self.assertEqual(len({item["receipt_id"] for item in result["deliveries"]}), 2)
        replay = self.cli("finish")
        self.assertFalse(replay["new_message"])
        self.assertEqual(replay["deliveries"], result["deliveries"])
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

    def injected(self, planner, *args, code=0):
        def client():
            return DelegatedMethodsClient(
                self.gateway, api_key="synthetic-app", token_supplier=lambda: "synthetic.user.jwt"
            )

        with redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()) as errors:
            result = scenario.main(
                ["--state", str(self.state), *args], client_factory=client, planner=planner
            )
        self.assertEqual(result, code, errors.getvalue())
        if code == 0:
            return json.loads(output.getvalue())
        self.assertEqual(output.getvalue(), "")

    def test_planner_summary_first_and_final_decision_is_not_recharged(self):
        snapshots = []
        choices = iter(["demo.document.summary", "demo.document.metadata", "finish"])

        def planner(snapshot):
            snapshots.append(snapshot)
            return {
                "cell_id": str(uuid4()),
                "execution_id": str(uuid4()),
                "result": {"action": next(choices)},
            }

        self.cli(*APPROVE, "--planner")
        wake = self.injected(planner, "wake")
        self.assertEqual(len(wake["decisions"]), 2)
        self.assertEqual(snapshots[1]["observations"], {"demo.document.summary": "Summary queued"})
        self.assertEqual(len(self.issued), 2)
        self.cli("checkpoint")
        self.status = "completed"
        result = self.injected(planner, "finish", "--require-reclaim")
        self.assertEqual(result["decisions"][-1]["action"], "finish")
        self.assertEqual(snapshots[-1]["available"], {})
        self.assertEqual(
            snapshots[-1]["observations"],
            {
                "demo.document.summary": "Summary ready for delivery",
                "demo.document.metadata": "Lunar garden",
            },
        )
        self.assertNotIn("Private synthetic summary", json.dumps(snapshots))
        for grant_ref, _ in self.issued:
            self.assertNotIn(grant_ref, json.dumps(snapshots))
        self.assertEqual(self.cli("finish")["deliveries"], result["deliveries"])
        self.assertEqual(len(snapshots), 3)
        self.assertEqual(len(self.issued), 2)

    def test_planner_cannot_repeat_or_select_outside_grants(self):
        def planner(snapshot):
            return {
                "cell_id": str(uuid4()),
                "execution_id": str(uuid4()),
                "result": {"action": "demo.document.metadata"},
            }

        self.cli(*APPROVE, "--planner")
        self.injected(planner, "wake", code=1)
        self.cli("wake", code=1)
        self.assertEqual(self.calls.count(self.read["invoke"]["route"]), 1)
        self.assertNotIn("/v1/tasks", self.calls)
        self.assertEqual(self.count(), 0)

    def test_revocation_during_last_decision_blocks_both_receipts(self):
        def planner(snapshot):
            if not snapshot["available"]:
                self.deny_delivery = True
            return {
                "cell_id": str(uuid4()),
                "execution_id": str(uuid4()),
                "result": {"action": next(iter(snapshot["available"]), "finish")},
            }

        self.cli(*APPROVE, "--planner")
        self.injected(planner, "wake")
        self.status = "completed"
        self.injected(planner, "finish", code=1)
        self.assertEqual(self.count(), 0)
        with closing(sqlite3.connect(self.state)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM delivery").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM observations").fetchone()[0], 2)

    def test_fifteen_minute_wake_requires_both_clocks_without_sleeping(self):
        approved = self.cli(*APPROVE[:-1], "900")
        self.assertEqual(approved["due"] - approved["approved"], 900)
        self.assertEqual(self.issued[0][1]["expires_in"], 1800)
        self.assertLessEqual(self.issued[1][1]["expires_in"], 1800)
        with closing(sqlite3.connect(self.state)) as db, patch.object(scenario, "time") as clock:
            tick = db.execute("SELECT approved_tick FROM schedule").fetchone()[0]
            clock.time.return_value = approved["due"] - 1
            clock.monotonic.return_value = tick + 899
            self.injected(None, "wake", code=1)
            clock.sleep.assert_not_called()
            clock.time.return_value = approved["due"]
            self.injected(None, "wake", code=1)
            self.assertEqual(db.execute("SELECT phase,woke FROM schedule").fetchone(), ("waiting", None))
            self.assertNotIn(self.read["invoke"]["route"], self.calls)
            clock.monotonic.return_value = tick + 900
            self.assertEqual(self.injected(None, "wake")["elapsed_seconds"], 900)
        self.assertEqual(self.calls.count("/v1/tasks"), 1)

    def test_standard_delay_above_fifteen_minutes_is_rejected_before_consent(self):
        self.cli(*APPROVE[:-1], "901", code=2)
        self.assertFalse(self.state.exists())
        self.assertFalse(self.calls)

    def test_overnight_early_wake_and_clock_jump_do_not_claim(self):
        args = [*APPROVE[:-1], "72000", "--overnight"]
        approved = self.cli(*args)
        self.assertEqual(approved["due"] - approved["approved"], 72000)
        self.assertEqual(self.issued[0][1]["expires_in"], 75600)
        self.assertLessEqual(self.issued[1][1]["expires_in"], 75600)
        self.cli("wake", code=1)
        with patch.object(
            scenario, "time", SimpleNamespace(time=lambda: approved["due"] + 1, monotonic=time.monotonic)
        ):
            self.injected(None, "wake", code=1)
        with closing(sqlite3.connect(self.state)) as db:
            self.assertEqual(db.execute("SELECT phase,woke FROM schedule").fetchone(), ("waiting", None))
        self.assertEqual(len(self.issued), 2)
        self.assertNotIn(self.read["invoke"]["route"], self.calls)

    def test_overnight_elapsed_and_headroom(self):
        approved = self.cli(*APPROVE[:-1], "3600", "--overnight")

        def clock(seconds):
            return SimpleNamespace(
                time=lambda: approved["due"] + seconds, monotonic=lambda: time.monotonic() + 3600 + seconds
            )

        with patch.object(scenario, "time", clock(3200)):
            self.injected(None, "wake", code=1)
        with patch.object(scenario, "time", clock(1)):
            result = self.injected(None, "wake")
        self.assertEqual(result["elapsed_seconds"], 3601)
        self.assertEqual(len(self.issued), 2)
        self.assertEqual(self.calls.count("/v1/tasks"), 1)

    def test_unexpected_excess_grant_is_revoked(self):
        self.cli(*APPROVE)
        self.reject_excess = False
        self.cli("verify-budget", "--consent-probe", code=1)
        self.assertEqual(self.revoked, {self.issued[-1][0]})
        self.assertNotIn("/v1/tasks", self.calls)

    def test_second_receipt_failure_rolls_back_inbox_without_replanning(self):
        calls = []

        def planner(snapshot):
            calls.append(snapshot)
            return {
                "cell_id": str(uuid4()),
                "execution_id": str(uuid4()),
                "result": {"action": next(iter(snapshot["available"]), "finish")},
            }

        self.cli(*APPROVE, "--planner")
        self.injected(planner, "wake")
        self.status = "completed"
        with closing(sqlite3.connect(self.state)) as db:
            db.execute(
                "CREATE TRIGGER fail_second BEFORE INSERT ON delivery WHEN EXISTS (SELECT 1 FROM delivery) "
                "BEGIN SELECT RAISE(ABORT,'second receipt'); END"
            )
            self.injected(planner, "finish", code=1)
            self.assertEqual(self.count(), 0)
            self.assertEqual(db.execute("SELECT count(*) FROM delivery").fetchone()[0], 0)
            db.execute("DROP TRIGGER fail_second")
        self.assertEqual(len(self.injected(planner, "finish")["deliveries"]), 2)
        self.assertEqual(len(calls), 3)
