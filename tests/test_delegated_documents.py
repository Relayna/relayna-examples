"""Check the local operation file and SDK boundary with synthetic HTTP fixtures."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx
from relayna.delegation import DelegatedMethodsClient, Grant

from delegated_documents import read_status, submit
from summary.agent import document, summarize
from summary_worker.service import create_app

METHOD = json.loads(Path("summary_worker/method.json").read_text())


class DocumentTest(unittest.IsolatedAsyncioTestCase):
    def test_missing_launcher_blocks_worker_startup(self):
        with patch.object(Path, "is_file", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "Cell launcher"):
                create_app()

    def test_fixed_documents_only(self):
        self.assertIn("Lunar garden", document({"document_id": "doc-7"}))
        self.assertIn("Orbit atlas", document({"document_id": "doc-8"}))
        for body in ({"document_id": "doc-7", "prompt": "override"}, {"document_id": "unknown"}, {}):
            with self.assertRaises((ValueError, KeyError)):
                document(body)

    async def test_no_host_agent_fallback(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "Cell task inference required"):
                await summarize("Synthetic input")


class ConsentTest(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory())) / "operation"
        self.requests = []
        self.event = None
        self.deliver = True
        self.client = self.enterContext(
            DelegatedMethodsClient(
                "https://gateway.example",
                api_key="synthetic-app",
                token_supplier=lambda: "a.b.c",
                transport=httpx.MockTransport(self.reply),
            )
        )

    def reply(self, request):
        self.assertEqual(request.headers["authorization"], "Bearer a.b.c")
        self.assertEqual(request.headers["x-relayna-key"], "synthetic-app")
        self.requests.append(request.url.path)
        if request.url.path == "/v1/methods/" + METHOD["id"]:
            return httpx.Response(200, json=METHOD)
        if request.url.path == "/v1/grants":
            self.assertTrue(json.loads(request.content)["consent"])
            return httpx.Response(
                200,
                json={
                    "grant_ref": "grant-11",
                    "expires_at": "2099-01-01T00:00:00Z",
                    "operation_id": request.headers["Relayna-Operation-Id"],
                    "max_uses": 1,
                },
            )
        if request.url.path == "/v1/grants/check":
            self.assertEqual(json.loads(request.content)["stage"], "deliver")
            return httpx.Response(200, json={"allowed": True}) if self.deliver else httpx.Response(403)
        if self.event and request.url.path == "/v1/tasks/" + self.event["task_id"]:
            return httpx.Response(200, json={"task_id": self.event["task_id"], "event": self.event})
        self.assertEqual(request.url.path, "/v1/tasks")
        grant = Grant.model_validate_json(self.state.read_bytes())
        self.assertEqual(request.headers["Relayna-Operation-Id"], grant.operation_id)
        self.assertEqual(request.headers["Relayna-Grant-Ref"], grant.grant_ref)
        self.assertEqual(
            json.loads(request.content),
            {
                "task_id": grant.task_id,
                "payload": {"document_id": "doc-7"},
            },
        )
        raise httpx.ReadTimeout("Synthetic lost receipt")

    def test_timeout_preserves_private_handle_and_blocks_repeat(self):
        args = self.client, METHOD["id"] + "@" + METHOD["revision"], "doc-7", self.state
        with self.assertRaises(httpx.ReadTimeout):
            submit(*args)
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o600)
        for value in ("synthetic-app", "a.b.c", "doc-7"):
            self.assertNotIn(value, self.state.read_text())
        with self.assertRaises(FileExistsError):
            submit(*args)
        self.assertEqual(self.requests.count("/v1/grants"), 1)
        self.assertEqual(self.requests.count("/v1/tasks"), 1)

    def test_restart_withholds_result_without_cell_evidence_or_live_authority(self):
        with self.assertRaises(httpx.ReadTimeout):
            submit(self.client, METHOD["id"] + "@3", "doc-7", self.state)
        grant = Grant.model_validate_json(self.state.read_bytes())
        self.event = {
            "task_id": grant.task_id,
            "spec_version": "1.0",
            "event_id": "done",
            "timestamp": "2026-01-01T00:00:00Z",
            "status": "completed",
            "result": {"text": "Seedlings grew."},
        }
        with self.assertRaisesRegex(ValueError, "Cell execution"):
            read_status(self.client, grant)
        self.event["meta"] = {"cell": {"cell_id": "cell-1", "execution_id": "exec-1"}}
        self.assertEqual(read_status(self.client, grant)["result"], self.event["result"])
        self.deliver = False
        with self.assertRaises(httpx.HTTPStatusError):
            read_status(self.client, grant)
        self.assertEqual(self.requests.count("/v1/tasks"), 1)

    def test_revision_mismatch_precedes_consent(self):
        with self.assertRaisesRegex(ValueError, "Revision changed"):
            submit(self.client, METHOD["id"] + "@old", "doc-7", self.state)
        self.assertFalse(self.state.exists())
        self.assertNotIn("/v1/grants", self.requests)
