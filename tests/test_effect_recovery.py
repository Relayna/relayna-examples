"""Exercise the real SDK effect handler across independent local processes."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import effect_recovery as example


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = root / "archive.db"
        self.db = self.enterContext(closing(sqlite3.connect(self.path)))
        self.wait = example.command(self.db, "create")
        self.selection = [self.wait["operation"], "1", "doc-7"]

    def invoke(self, *args, code=0):
        result = subprocess.run(
            [sys.executable, example.__file__, self.path, *args], capture_output=True, text=True, timeout=60
        )
        self.assertEqual(result.returncode, code, result.stderr)
        if code == 75:
            self.assertEqual(result.stdout, "")
            return
        return json.loads(result.stdout)

    def counts(self):
        return tuple(
            self.db.execute("SELECT (SELECT count(*) FROM archive), (SELECT count(*) FROM inbox)").fetchone()
        )

    def approve(self):
        self.assertEqual(example.command(self.db, "approve", self.selection), {"status": "approved"})

    def test_crash_after_write_before_settlement(self):
        self.assertEqual(self.invoke("run"), self.wait)
        self.assertEqual(self.counts(), (0, 0))
        self.assertEqual(self.invoke("approve", *self.selection), {"status": "approved"})
        self.invoke("crash", code=75)
        self.assertEqual(self.counts(), (1, 0))
        key = self.db.execute("SELECT key FROM archive").fetchone()[0]
        self.assertEqual(self.db.execute("SELECT dispatch_key FROM request").fetchone()[0], key)
        # Fail even an unsuccessful second INSERT attempt, including a deduplicated one.
        self.db.execute(
            "CREATE TRIGGER no_repeat BEFORE INSERT ON archive BEGIN SELECT RAISE(FAIL, 'repeat'); END"
        )
        self.assertEqual(self.invoke("run"), {"status": "completed", "new_message": True})
        self.assertEqual(self.invoke("run"), {"status": "completed", "new_message": False})
        self.assertEqual(self.counts(), (1, 1))
        self.assertEqual(self.invoke("inbox"), {"inbox": ["Archived doc-7"]})
        self.invoke("revoke")
        for action in ("inbox", "run"):
            self.assertEqual(self.invoke(action, code=1), {"status": "denied", "reason": "revoked"})

    def test_lost_receipt_is_uncertain(self):
        self.approve()
        self.invoke("crash", code=75)
        with self.db:
            self.db.execute("DELETE FROM archive")
        for _ in range(2):
            self.assertEqual(
                example.command(self.db, "run"), {"status": "failed", "reason": "outcome_unknown"}
            )
        self.assertEqual(self.counts(), (0, 0))

    def test_missing_checkpoint_after_delivery_does_not_authorize_another_write(self):
        self.approve()
        self.invoke("crash", code=75)
        with self.db:
            self.db.execute("DELETE FROM checkpoint")
        self.assertEqual(example.command(self.db, "run"), {"status": "failed", "reason": "outcome_unknown"})
        self.assertEqual(self.counts(), (1, 0))

    def test_exact_approval_only(self):
        for index, value in enumerate(["other", "2", "doc-8"]):
            bad = self.selection.copy()
            bad[index] = value
            with self.assertRaisesRegex(PermissionError, "approval_mismatch"):
                example.command(self.db, "approve", bad)
        self.assertEqual(example.command(self.db, "run"), self.wait)
        self.approve()
        with self.assertRaisesRegex(PermissionError, "approval_mismatch"):
            self.approve()
        with patch.object(example, "REVISION", "2"):
            with self.assertRaisesRegex(PermissionError, "selection_changed"):
                example.command(self.db, "run")
        self.assertEqual(self.counts(), (0, 0))

    def test_cancel_while_waiting(self):
        example.command(self.db, "cancel")
        with self.assertRaisesRegex(PermissionError, "cancelled"):
            self.approve()
        with self.assertRaisesRegex(PermissionError, "cancelled"):
            example.command(self.db, "run")
        self.assertEqual(self.counts(), (0, 0))

    def test_revocation_before_dispatch(self):
        self.approve()
        example.command(self.db, "revoke")
        with self.assertRaisesRegex(PermissionError, "revoked"):
            example.command(self.db, "run")
        self.assertEqual(self.counts(), (0, 0))

    def test_cancellation_after_dispatch_does_not_undo_or_release(self):
        self.approve()
        self.invoke("crash", code=75)
        example.command(self.db, "cancel")
        with self.assertRaisesRegex(PermissionError, "cancelled"):
            example.command(self.db, "run")
        self.assertEqual(self.counts(), (1, 0))

    def test_expiry_blocks_cached_inbox(self):
        self.approve()
        example.command(self.db, "run")
        with self.db:
            self.db.execute("UPDATE request SET expires=0")
        with self.assertRaisesRegex(PermissionError, "expired"):
            example.command(self.db, "inbox")
        self.assertEqual(self.counts(), (1, 1))

    def test_revocation_between_commit_and_publication(self):
        self.approve()
        archive = example.archive

        def revoke_after_write(db, operation, key):
            receipt = archive(db, operation, key)
            example.command(db, "revoke")
            return receipt

        with patch.object(example, "archive", revoke_after_write):
            with self.assertRaisesRegex(PermissionError, "revoked"):
                example.command(self.db, "run")
        self.assertEqual(self.counts(), (1, 0))
