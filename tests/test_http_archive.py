"""Real loopback HTTP, independent archive and worker processes, no external accounts."""

from contextlib import closing
import json
from pathlib import Path
import secrets
import select
import sqlite3
import subprocess
import sys
import tempfile
import unittest

import httpx


class HTTPArchiveTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = root / "worker.db"
        self.directory = root / "destination"
        self.key = root / "archive.key"
        self.key.write_text(secrets.token_hex(24))
        self.port = 0
        self.start()
        self.addCleanup(self.stop)
        waiting = self.run_worker("create")
        self.operation = waiting["operation"]
        self.run_worker("approve", self.operation, "1", "doc-7")

    def start(self):
        self.server = subprocess.Popen(
            [
                sys.executable,
                "archive_service.py",
                "--directory",
                self.directory,
                "--key-file",
                self.key,
                "--port",
                str(self.port),
                "--drop-reply",
            ],
            stdout=subprocess.PIPE,
            text=True,
        )
        self.assertTrue(select.select([self.server.stdout], [], [], 10)[0])
        self.port = int(self.server.stdout.readline())

    def stop(self):
        self.server.terminate()
        return self.server.communicate(timeout=10)[0].splitlines()

    def run_worker(self, *args, code=0):
        result = subprocess.run(
            [
                sys.executable,
                "effect_recovery.py",
                self.db,
                "--archive-port",
                str(self.port),
                "--archive-key-file",
                self.key,
                *args,
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, code, result.stderr)
        if code == 75:
            self.assertEqual(result.stdout, "")
            return
        return json.loads(result.stdout)

    def lose_response(self):
        self.run_worker("crash", code=75)
        with closing(sqlite3.connect(self.db)) as db:
            key = db.execute("SELECT dispatch_key FROM request").fetchone()[0]
            self.assertEqual(db.execute("SELECT count(*) FROM inbox").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM archive").fetchone()[0], 0)
        path = self.directory / (key + ".json")
        self.assertEqual(list(self.directory.iterdir()), [path])
        self.assertEqual(
            json.loads(path.read_bytes()),
            {
                "key": key,
                "operation": self.operation,
                "document": "doc-7",
                "revision": "1",
                "title": "Lunar garden",
            },
        )
        self.assertEqual(self.stop(), ["PUT"])
        self.start()
        return path

    def test_restart_reconciles_by_get_and_revocation_blocks_inbox(self):
        path = self.lose_response()
        original = path.stat().st_ino
        self.assertEqual(self.run_worker("run"), {"status": "completed", "new_message": True})
        self.assertEqual(self.run_worker("run"), {"status": "completed", "new_message": False})
        self.assertEqual(self.run_worker("inbox"), {"inbox": ["Archived doc-7"]})
        self.run_worker("revoke")
        self.assertEqual(self.run_worker("inbox", code=1)["reason"], "revoked")
        self.assertEqual(path.stat().st_ino, original)
        self.assertEqual(self.stop(), ["GET"])

    def test_revoked_before_reconciliation(self):
        self.lose_response()
        self.run_worker("revoke")
        self.assertEqual(self.run_worker("run", code=1)["reason"], "revoked")
        self.assertEqual(self.stop(), [])

    def test_missing_receipt_never_repeats_put(self):
        self.lose_response().unlink()
        for _ in range(2):
            self.assertEqual(self.run_worker("run", code=1)["reason"], "outcome_unknown")
        self.assertEqual(self.stop(), ["GET"])

    def test_authentication_and_conflicting_receipt(self):
        path = self.lose_response()
        url = f"http://127.0.0.1:{self.port}/archive/{path.stem}"
        body = {"operation": self.operation, "revision": "1", "document": "doc-7"}
        with httpx.Client(trust_env=False) as client:
            self.assertEqual(client.get(url).status_code, 401)
            self.assertEqual(client.put(url, json=body).status_code, 401)
            client.headers["Authorization"] = "Bearer " + self.key.read_text()
            self.assertEqual(client.put(url, json=body).status_code, 200)
            self.assertEqual(client.put(url, json=body | {"operation": "a" * 32}).status_code, 409)
            self.assertEqual(client.put(url, json=body | {"document": "doc-8"}).status_code, 400)
        self.assertEqual(json.loads(path.read_bytes())["operation"], self.operation)
