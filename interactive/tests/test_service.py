"""Opt-in HTTP round trip with a fresh broker, real SDK and disposable checkpoints."""

import os
import secrets
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from service import create_app
from starlette.websockets import WebSocketDisconnect


def wait_for(http, task, status, *, draft=False):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        response = http.get(f"/status/{task}")
        if response.status_code == 200:
            event = response.json()["event"]
            if event["status"] == status and event["task_id"] == task and (not draft or event.get("result")):
                return event
        time.sleep(0.1)
    raise AssertionError(f"{task} never reached {status}")


@unittest.skipUnless(os.getenv("SPOOLTAIL_BIN"), "set SPOOLTAIL_BIN to run the isolated broker test")
class ServiceTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        key = root / "token"
        key.write_text(secrets.token_hex(32))
        self.auth = {"Authorization": "Bearer " + key.read_text()}
        with socket.socket() as ws, socket.socket() as grpc:
            ws.bind(("127.0.0.1", 0))
            grpc.bind(("127.0.0.1", 0))
            addr = f"127.0.0.1:{ws.getsockname()[1]}"
            target = f"127.0.0.1:{grpc.getsockname()[1]}"
        broker = subprocess.Popen(
            [os.environ["SPOOLTAIL_BIN"]],
            env={
                "SPOOLTAIL_LISTEN": addr,
                "SPOOLTAIL_GRPC_LISTEN": target,
                "SPOOLTAIL_GRPC_TLS": "off",
                "SPOOLTAIL_DATA": str(root / "broker"),
            },
            stdout=subprocess.DEVNULL,
        )
        self.addCleanup(broker.wait, timeout=5)
        self.addCleanup(broker.terminate)
        deadline = time.monotonic() + 10
        while True:
            try:
                with socket.create_connection((addr.split(":")[0], int(addr.split(":")[1])), timeout=1):
                    break
            except OSError:
                if broker.poll() is not None or time.monotonic() >= deadline:
                    self.fail("Broker did not start")
                time.sleep(0.1)
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "INTERACTIVE_AUTH_FILE": str(key),
                    "INTERACTIVE_STATE_DIR": str(root),
                    "SPOOLTAIL_TARGET": target,
                    "SPOOLTAIL_WS_URL": f"ws://{addr}/ws",
                    "INTERACTIVE_WINDOW_SECONDS": "1",
                    "INTERACTIVE_SERVICE": "translate",
                    "TRANSLATION_KEY_FILE": "",
                    "INTERACTIVE_SUMMARY_CELL_IMAGE": "",
                },
            )
        )

    def test_default_draft_survives_restart_and_finishes_with_same_receipt(self):
        del os.environ["INTERACTIVE_WINDOW_SECONDS"]
        task = "translate~manual"
        route = f"/tasks/{task}/interactions"
        with TestClient(create_app(), headers=self.auth) as http:
            body = {"task_id": task, "payload": {"text": "Hello.", "language": "French"}}
            http.post("/tasks", json=body).raise_for_status()
            draft = wait_for(http, task, "running", draft=True)
            self.assertIn("finish", draft["meta"]["interaction"]["allowed_actions"])
        with TestClient(create_app(), headers=self.auth) as http:
            command = {"interaction_id": "done", "action": "finish", "input": {}, "expected_revision": 0}
            receipt = http.post(route, json=command)
            self.assertEqual(receipt.status_code, 202)
            result = wait_for(http, task, "completed")
            self.assertEqual(result["result"], draft["result"])
            self.assertEqual(http.post(route, json=command).json(), receipt.json())

    def test_restart_replay_cancel_and_child(self):
        task = "translate~demo"
        payload = {"text": "Hello world. Bank.", "language": "French", "ask": True}
        body = {"task_id": task, "payload": payload}
        route = f"/tasks/{task}/interactions"
        with TestClient(create_app()) as http:
            caps = http.get("/relayna/capabilities").json()
            self.assertIn("relayna.interactions.v1", caps["feature_flags"])
            self.assertNotIn("cancel", [a["name"] for a in caps["interaction"]["actions"]])
            self.assertEqual(http.post("/tasks", json=body).status_code, 403)
            with self.assertRaises(WebSocketDisconnect), http.websocket_connect(f"/tasks/{task}/feedback/ws"):
                self.fail("Raw feedback must stay disabled")
            self.assertEqual(http.post("/tasks", json=body, headers=self.auth).status_code, 202)
            question = wait_for(http, task, "waiting_for_input")["meta"]["interaction"]["question"]
            command = {
                "interaction_id": "reply",
                "action": "answer",
                "question_id": question["id"],
                "expected_revision": 0,
                "input": {"answer": "Riverbank"},
            }
            self.assertEqual(http.post(route, json=command).status_code, 403)
            self.assertEqual(http.post(f"/tasks/{task}/cancel").status_code, 403)
            http.headers.update(self.auth)
            self.assertEqual(http.post(route, json=dict(command, input={})).status_code, 422)
            # A second task can complete while the first one is deferred.
            http.post(
                "/tasks", json={"task_id": "other", "payload": dict(payload, ask=False)}
            ).raise_for_status()
            self.assertEqual(
                wait_for(http, "other", "completed")["result"]["text"], "[French] bonjour monde. banque."
            )

        with TestClient(create_app(), headers=self.auth) as http:
            receipt = http.post(route, json=command)
            self.assertEqual(receipt.status_code, 202)
            self.assertEqual(receipt.json()["status"], "received")
            self.assertEqual(http.post(route, json=command).json(), receipt.json())
            conflict = dict(command, input={"answer": "Financial institution"})
            self.assertEqual(http.post(route, json=conflict).status_code, 409)
            parent = wait_for(http, task, "completed")
            self.assertEqual(parent["result"]["text"], "[French] bonjour monde. rive.")
            self.assertEqual(http.post(route, json=command).json(), receipt.json())
            self.assertEqual(http.post(route, json=dict(command, interaction_id="late")).status_code, 409)
            events = http.get(f"/history/{task}").json()["events"]
            self.assertEqual([e["status"] for e in events].count("feedback"), 1)
            self.assertEqual(events[-1]["event_id"], parent["event_id"])
            http.post("/tasks", json=dict(body, task_id="cancel-me")).raise_for_status()
            wait_for(http, "cancel-me", "waiting_for_input")
            http.post("/tasks/cancel-me/cancel").raise_for_status()
            wait_for(http, "cancel-me", "cancelled")

        os.environ["INTERACTIVE_SERVICE"] = "summarize"
        with TestClient(create_app(), headers=self.auth) as http:
            child = "summarize~demo"
            lineage = {
                "parent_task_id": task,
                "parent_service": "translate",
                "parent_revision": parent["meta"]["interaction"]["revision"],
            }
            payload = {"text": parent["result"]["text"], "bullets": 1, "approval": True, **lineage}
            http.post("/tasks", json={"task_id": child, "payload": payload}).raise_for_status()
            event = wait_for(http, child, "waiting_for_approval")
            self.assertNotIn("result", event)
            approval = {
                "interaction_id": "reply",
                "action": "approve",
                "input": {"approved": True},
                "question_id": event["meta"]["interaction"]["question"]["id"],
            }
            http.post(f"/tasks/{child}/interactions", json=approval).raise_for_status()
            result = wait_for(http, child, "completed")
            self.assertEqual(result["result"]["text"], "- [French] bonjour monde.")
            self.assertEqual(result["meta"]["interaction"], dict(lineage, revision=1, allowed_actions=[]))
