"""Opt-in HTTP round trip with a fresh broker, real SDK and disposable checkpoints."""

import asyncio
import json
import os
import secrets
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient
from relayna.contracts import ConversationSnapshot
from service import create_app
from starlette.websockets import WebSocketDisconnect
from streaming import Provider
from test_streaming import BlockedStream, complete, delta


def wait_for(http, task, status, *, draft=False, content_revision=None):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        response = http.get(f"/status/{task}")
        if response.status_code == 200:
            event = response.json()["event"]
            if (
                content_revision
                and event["meta"].get("conversation", {}).get("content_revision") != content_revision
            ):
                time.sleep(0.1)
                continue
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
                "SPOOLTAIL_WAKE_DEFERRED": "1",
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
                    "STREAM_KEY_FILE": "",
                    "STREAM_INTELLIGENCE": "",
                    "INTERACTIVE_SUMMARY_CELL_IMAGE": "",
                    "SUMMARY_KEY_FILE": "",
                    "INTERACTIVE_FILTER_CELL_IMAGE": "",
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
                "expected_revision": 0,
                "input": {"approved": True},
                "question_id": event["meta"]["interaction"]["question"]["id"],
            }
            http.post(f"/tasks/{child}/interactions", json=approval).raise_for_status()
            result = wait_for(http, child, "completed")
            self.assertEqual(result["result"]["text"], "- [French] bonjour monde.")
            self.assertEqual(result["meta"]["interaction"], dict(lineage, revision=1, allowed_actions=[]))

    def test_search_and_filter_complete_without_a_manual_draft(self):
        os.environ["INTERACTIVE_WINDOW_SECONDS"] = "manual"
        first = {"title": "EV", "url": "https://News.test/news?utm_campaign=one", "snippet": "Thailand"}
        sources = [first, dict(first, url="https://news.test/news#ref")]
        os.environ["INTERACTIVE_SERVICE"] = "search"
        payload = {"query": "EV", "language": "en", "limit": 2, "published_after": "2026-01-01"}
        with (
            patch("adapter.SearchAdapter.search", new=AsyncMock(return_value=sources)) as search,
            TestClient(create_app(), headers=self.auth) as http,
        ):
            self.assertEqual(http.get("/healthz").json(), {"service": "search"})
            caps = http.get("/relayna/capabilities").json()
            self.assertIn("relayna.conversation.v1", caps["feature_flags"])
            self.assertEqual(caps["conversation"]["strategy"], "reexecute")
            self.assertEqual(caps["interaction"]["actions"], [])
            http.post("/tasks", json={"task_id": "search~ev", "payload": payload}).raise_for_status()
            result = wait_for(http, "search~ev", "completed")["result"]
            search.assert_awaited_once_with(payload)
            self.assertEqual(result["sources"], sources)
            self.assertEqual(json.loads(result["text"]), sources)
        os.environ["INTERACTIVE_SERVICE"] = "filter"
        with TestClient(create_app(), headers=self.auth) as http:
            caps = http.get("/relayna/capabilities").json()
            self.assertEqual(caps["conversation"]["strategy"], "postprocess")
            body = {
                "task_id": "filter~ev",
                "payload": {
                    "text": result["text"],
                    "keyword": "THAI",
                    "parent_service": "search",
                    "parent_task_id": "search~ev",
                    "parent_revision": 0,
                },
            }
            http.post("/tasks", json=body).raise_for_status()
            event = wait_for(http, "filter~ev", "completed")
            self.assertEqual(event["result"]["sources"], [first])
            self.assertEqual(event["meta"]["interaction"]["parent_task_id"], "search~ev")
            events = http.get("/history/filter~ev").json()["events"]
            self.assertFalse(any(e.get("result") for e in events[:-1]))
            self.assertNotIn("finish", json.dumps(events))
            body = {"task_id": "filter~bad", "payload": {"text": "bad source"}}
            http.post("/tasks", json=body).raise_for_status()
            failure = wait_for(http, "filter~bad", "failed")
            self.assertNotIn("bad source", json.dumps(failure))

    def test_live_message_during_slow_summary_then_supersede(self):
        started, cancelled = threading.Event(), threading.Event()

        async def slow(self, text, bullets):
            if bullets == 1:
                return "- Short."
            started.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.set()
                raise
            return "- Old draft."

        os.environ["INTERACTIVE_SERVICE"] = "summarize"
        os.environ["SUMMARY_KEY_FILE"] = os.environ["INTERACTIVE_AUTH_FILE"]
        os.environ["INTERACTIVE_WINDOW_SECONDS"] = "manual"
        task = "summarize~slow"
        with (
            patch("rendering.Renderer.model_summary", slow),
            TestClient(create_app(), headers=self.auth) as http,
        ):
            http.post("/tasks", json={"task_id": task, "payload": {"text": "Synthetic."}}).raise_for_status()
            self.assertTrue(started.wait(5))

            def send(key, text):
                http.post(
                    f"/tasks/{task}/interactions",
                    json={
                        "interaction_id": key,
                        "expected_revision": 0,
                        "action": "message",
                        "input": {"text": text},
                    },
                ).raise_for_status()

            send("why", "How are you summarizing this?")
            feedback = wait_for(http, task, "feedback")
            self.assertEqual(feedback["meta"]["conversation"]["reply_to"], "why")
            self.assertIn("model", feedback["message"])
            self.assertFalse(cancelled.is_set())
            send("change", "use 1 bullet")
            draft = wait_for(http, task, "running", draft=True)
            self.assertTrue(cancelled.is_set())
            self.assertEqual(draft["result"]["text"], "- Short.")
            self.assertEqual(draft["meta"]["conversation"]["content_revision"], 1)
            self.assertEqual(draft["meta"]["interaction"]["revision"], 1)
            self.assertNotIn("Old draft", json.dumps(http.get(f"/history/{task}").json()))

    def test_conversation_history_survives_restart_and_restore(self):
        os.environ["INTERACTIVE_WINDOW_SECONDS"] = "manual"
        task = "translate~history"
        route = f"/tasks/{task}/interactions"
        body = {"task_id": task, "payload": {"text": "Hello.\n\nBank.", "language": "French"}}
        with TestClient(create_app(), headers=self.auth) as http:
            http.post("/tasks", json=body).raise_for_status()
            initial = wait_for(http, task, "running", content_revision=1)
            history = http.get(f"/history/{task}").json()["events"]
            prefixes = [
                e["result"]["text"] for e in history if e["meta"].get("conversation", {}).get("partial")
            ]
            self.assertEqual(prefixes, ["[French] bonjour."])
            command = {
                "interaction_id": "tone",
                "action": "message",
                "input": {"text": "Make paragraph 2 formal"},
            }
            self.assertEqual(http.post(route, json=command).status_code, 422)
            http.post(route, json=dict(command, expected_revision=0)).raise_for_status()
            second = wait_for(http, task, "running", content_revision=2)
            self.assertEqual(second["result"]["text"], "[French] bonjour.\n\n[formal] banque.")
        with TestClient(create_app(), headers=self.auth) as http:
            restore = {
                "interaction_id": "restore",
                "action": "restore",
                "input": {"content_revision": 1},
                "expected_revision": 1,
            }
            http.post(route, json=restore).raise_for_status()
            branch = wait_for(http, task, "running", content_revision=3)
            self.assertEqual(branch["meta"]["conversation"]["parent_content_revision"], 1)
            self.assertEqual(branch["result"], initial["result"])
            http.post(
                route,
                json={"interaction_id": "done", "action": "finish", "input": {}, "expected_revision": 2},
            ).raise_for_status()
            terminal = wait_for(http, task, "completed")
            self.assertEqual(terminal["meta"]["conversation"]["content_revision"], 3)
            self.assertEqual(terminal["result"], initial["result"])

    @unittest.skipUnless(
        "usage" in ConversationSnapshot.model_fields, "requires the advanced conversation SDK"
    )
    def test_stream_edit_closes_blocked_response_before_replacement_and_keeps_usage(self):
        os.environ.update(
            STREAM_KEY_FILE=os.environ["INTERACTIVE_AUTH_FILE"],
            WORKER_WAKE="1",
            INTERACTIVE_WINDOW_SECONDS="manual",
            INTERACTIVE_SERVICE="summarize",
            STREAM_INPUT_USD_PER_MILLION="1",
            STREAM_OUTPUT_USD_PER_MILLION="5",
        )
        blocked = BlockedStream()
        replaced = threading.Event()

        def request(req):
            body = json.loads(req.content)
            data = json.loads(body["messages"][1]["content"])
            if data["bullets"] == 3:
                return httpx.Response(200, stream=blocked)
            if blocked.closed:
                replaced.set()
            return httpx.Response(200, content=delta("- New") + complete(" summary."))

        def configure(provider, key_file):
            provider.client = httpx.AsyncClient(
                base_url="https://model.test/", transport=httpx.MockTransport(request)
            )
            provider.model = "test"
            provider.rates = 1, 5

        task = "summarize~stream"
        with (
            patch.object(Provider, "__init__", configure),
            TestClient(create_app(), headers=self.auth) as http,
        ):
            self.assertTrue(http.get("/relayna/capabilities").json()["conversation"]["streaming"])
            http.post("/tasks", json={"task_id": task, "payload": {"text": "Source."}}).raise_for_status()
            partial = wait_for(http, task, "running", draft=True)
            self.assertEqual(partial["result"], {"text": "Old"})
            self.assertTrue(partial["meta"]["conversation"]["partial"])
            self.assertNotIn("revision_usage", partial["meta"])
            route = f"/tasks/{task}/interactions"
            http.post(
                route,
                json={
                    "interaction_id": "short",
                    "expected_revision": 0,
                    "action": "message",
                    "input": {"text": "use 1 bullet"},
                },
            ).raise_for_status()
            self.assertTrue(replaced.wait(3))
            draft = wait_for(http, task, "running", content_revision=1)
            self.assertEqual(draft["result"], {"text": "- New summary."})
            self.assertEqual(draft["meta"]["interaction"]["revision"], 1)
            usage = draft["meta"]["revision_usage"]
            self.assertEqual(usage["estimated_cost_usd"], 0.00003)
            http.post(
                route,
                json={
                    "interaction_id": "finish",
                    "expected_revision": 1,
                    "action": "finish",
                    "input": {},
                },
            ).raise_for_status()
            terminal = wait_for(http, task, "completed")
            self.assertEqual(terminal["meta"]["revision_usage"], usage)
            history = http.get(f"/history/{task}").json()["events"]
            self.assertNotIn("Old", json.dumps(history[history.index(partial) + 1 :]))

            # The same provider must produce no visible partials or usage until approval.
            private = "summarize~private"
            http.post(
                "/tasks",
                json={
                    "task_id": private,
                    "payload": {
                        "text": "Source.",
                        "bullets": 1,
                        "approval": True,
                    },
                },
            ).raise_for_status()
            question = wait_for(http, private, "waiting_for_approval")
            events = http.get(f"/history/{private}").json()["events"]
            self.assertNotIn("New", json.dumps(events))
            self.assertNotIn("revision_usage", json.dumps(events))
            http.post(
                f"/tasks/{private}/interactions",
                json={
                    "interaction_id": "ok",
                    "expected_revision": 0,
                    "action": "approve",
                    "question_id": question["meta"]["interaction"]["question"]["id"],
                    "input": {"approved": True},
                },
            ).raise_for_status()
            approved = wait_for(http, private, "completed")
            self.assertEqual(approved["meta"]["revision_usage"]["output_tokens"], 4)

    def test_custom_rest_service_forwards_only_inputs_and_cancels_in_flight(self):
        os.environ.update(
            INTERACTIVE_SERVICE="custom-report",
            WORKER_WAKE="1",
            REST_CONFIG=str(Path(__file__).resolve().parents[1] / "rest.json"),
        )
        started, closed = threading.Event(), threading.Event()

        async def execute(payload, *, task_id):
            if task_id == "custom-report~slow":
                started.set()
                try:
                    await asyncio.sleep(30)
                finally:
                    closed.set()
            if payload["text"] == "fail":
                raise RuntimeError("private upstream data")
            return "Report text"

        with (
            patch("rest_adapter.RestAdapter.execute", side_effect=execute) as adapter,
            TestClient(create_app(), headers=self.auth) as http,
        ):
            task = "custom-report~ready"
            payload = {
                "text": "Synthetic",
                "parent_service": "translate",
                "parent_task_id": "translate~before",
                "parent_revision": 1,
            }
            http.post("/tasks", json={"task_id": task, "payload": payload}).raise_for_status()
            result = wait_for(http, task, "completed")
            self.assertEqual(result["result"], {"text": "Report text"})
            self.assertNotIn("conversation", result["meta"])
            adapter.assert_awaited_once_with({"text": "Synthetic"}, task_id=task)
            failed = "custom-report~failed"
            http.post("/tasks", json={"task_id": failed, "payload": {"text": "fail"}}).raise_for_status()
            self.assertNotIn("private upstream", json.dumps(wait_for(http, failed, "failed")))
            slow = "custom-report~slow"
            http.post("/tasks", json={"task_id": slow, "payload": payload}).raise_for_status()
            self.assertTrue(started.wait(3))
            http.post(f"/tasks/{slow}/cancel").raise_for_status()
            self.assertTrue(closed.wait(3))
            wait_for(http, slow, "cancelled")
