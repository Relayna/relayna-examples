"""Opt-in parity tests. Use only dedicated disposable brokers (docs/portable-services.md)."""

import asyncio
import json
import os
import secrets
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import fixture
import httpx
from adapter import SearchAdapter
from fastapi.testclient import TestClient
from rest_adapter import RestAdapter
from starlette.websockets import WebSocketDisconnect

BACKENDS = ("rabbitmq_redis", "spooltail")
MODES = {"report": "standard", "review": "interactive"}
LINEAGE = {"parent_task_id": "translate~parent", "parent_service": "translate", "parent_revision": 2}
TEXT = "  A private synthetic sample.  "


class NoNativeImports:
    def find_spec(self, fullname, path, target=None):
        if fullname in {"relayna_spooltail", "grpc"}:
            raise AssertionError(f"RabbitMQ-only worker attempted to import {fullname}")


def wait_for(http, task, status, *, content=None):
    deadline = time.monotonic() + 15
    last = None
    while time.monotonic() < deadline:
        response = http.get(f"/status/{task}")
        if response.status_code == 200:
            event = response.json()["event"]
            last = event["status"]
            meta = event.get("meta", {})
            if (
                event["task_id"] == task
                and last == status
                and (content is None or meta.get("conversation", {}).get("content_revision") == content)
            ):
                return event
            if last in {"failed", "cancelled", "completed"}:
                break
        time.sleep(0.08)
    raise AssertionError(f"{task} expected {status}, last status {last}")


def command(action, data, revision=0, **kwargs):
    return dict(interaction_id=uuid4().hex, action=action, input=data, expected_revision=revision, **kwargs)


@unittest.skipUnless(os.getenv("PORTABLE_TEST_BACKENDS"), "requires isolated portable brokers")
class PortableTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        token = root / "auth"
        token.write_text(secrets.token_hex(32))
        self.auth = {"Authorization": "Bearer " + token.read_text()}
        self.backends = os.environ["PORTABLE_TEST_BACKENDS"].split(",")
        self.assertTrue(set(self.backends) <= set(BACKENDS))
        env = {
            "INTERACTIVE_PORTABLE": "1",
            "INTERACTIVE_AUTH_FILE": str(token),
            "INTERACTIVE_STATE_DIR": str(root),
            "INTERACTIVE_WINDOW_SECONDS": "manual",
            "WORKER_WAKE": "1",
            "REST_CONFIG": str(Path(__file__).resolve().parents[1] / "rest.json"),
        }
        for backend in self.backends:
            names = (
                ("RELAYNA_AMQP_URL_FILE", "RELAYNA_REDIS_URL_FILE")
                if backend == "rabbitmq_redis"
                else ("SPOOLTAIL_TARGET", "SPOOLTAIL_WS_URL")
            )
            for key in names:
                env[key] = os.environ[key]
        # No inherited model, Cell, Gateway, custom adapter or production broker configuration.
        self.enterContext(patch.dict(os.environ, env, clear=True))
        if self.backends == ["rabbitmq_redis"]:
            self.assertFalse({"relayna_spooltail", "grpc"} & sys.modules.keys())
            self.enterContext(patch.object(sys, "meta_path", [NoNativeImports(), *sys.meta_path]))

    @contextmanager
    def service(self, backend, name):
        mode = MODES.get(name, "conversational")
        os.environ.update(INTERACTIVE_SERVICE=name, RELAYNA_MODE=mode, RELAYNA_BACKEND=backend)
        from service import create_app

        with TestClient(create_app()) as http:
            self.assertEqual(http.get("/healthz").json(), {"service": name})
            caps = http.get("/relayna/capabilities").json()
            self.assertEqual(caps["topology_kind"], backend)
            profile = caps["service_profile"]
            self.assertEqual((profile["mode"], profile["backend"]), (mode, backend))
            self.assertEqual(profile["side_effects"], "read_only")
            self.assertEqual(profile["output"], "sources" if name in {"search", "filter"} else "text")
            self.assertIs(profile["cancellation"], True)
            flags = set(caps["feature_flags"])
            self.assertTrue({"relayna.service.v1", "relayna.task_history.v1", "relayna.cancel.v1"} <= flags)
            self.assertEqual(any(f.startswith("spooltail.") for f in flags), backend == "spooltail")
            for field, flag, present in (
                ("interaction", "relayna.interactions.v1", mode != "standard"),
                ("conversation", "relayna.conversation.v1", mode == "conversational"),
            ):
                self.assertEqual(field in caps, present)
                self.assertEqual(flag in flags, present)
            if name == "review":
                self.assertEqual([a["name"] for a in caps["interaction"]["actions"]], ["approve"])
            yield http

    def submit(self, http, name, **payload):
        task = f"{name}~{uuid4().hex}"
        body = {"task_id": task, "payload": payload}
        self.assertEqual(http.post("/tasks", json=body).status_code, 403)
        duplicate = [*self.auth.items(), *self.auth.items()]
        self.assertEqual(http.post("/tasks", json=body, headers=duplicate).status_code, 403)
        response = http.post("/tasks", json=body, headers=self.auth)
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["task_id"], task)
        return task

    def cancel(self, http, task):
        path = f"/tasks/{task}/cancel"
        self.assertEqual(http.post(path).status_code, 403)
        http.post(path, headers=self.auth).raise_for_status()
        self.assertNotIn("result", wait_for(http, task, "cancelled"))

    def interact(self, http, task, body):
        path = f"/tasks/{task}/interactions"
        self.assertEqual(http.post(path, json=body).status_code, 403)
        response = http.post(path, json=body, headers=self.auth)
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["status"], "received")
        return response.json()

    def test_reject_invalid_configuration(self):
        for backend in self.backends:
            with self.subTest(backend=backend):
                os.environ.update(
                    INTERACTIVE_SERVICE="review", RELAYNA_MODE="interactive", RELAYNA_BACKEND=backend
                )
                from service import create_app

                for key, value in (
                    ("RELAYNA_MODE", "standard"),
                    ("RELAYNA_BACKEND", ""),
                    ("INTERACTIVE_PORTABLE", "yes"),
                ):
                    with patch.dict(os.environ, {key: value}), self.assertRaises(ValueError):
                        create_app()
                Path(os.environ["INTERACTIVE_AUTH_FILE"]).write_bytes(b" \n")
                with self.assertRaises(ValueError), TestClient(create_app()):
                    self.fail("Empty token accepted")

    def test_report_and_inflight_cancellation(self):
        for backend in self.backends:
            with self.subTest(backend=backend):
                adapter = RestAdapter.from_env()
                adapter.transport = httpx.ASGITransport(app=fixture.app)
                with (
                    patch.object(RestAdapter, "from_env", return_value=adapter),
                    patch.object(adapter, "execute", wraps=adapter.execute) as execute,
                    self.service(backend, "report") as http,
                ):
                    task = self.submit(http, "report", text=TEXT, **LINEAGE)
                    result = wait_for(http, task, "completed")
                    original = {"task_id": task, "payload": {"text": TEXT, **LINEAGE}}
                    self.assertEqual(http.post("/tasks", json=original, headers=self.auth).status_code, 202)
                    original["payload"]["text"] = "Different input"
                    self.assertEqual(http.post("/tasks", json=original, headers=self.auth).status_code, 409)
                    execute.assert_awaited_once_with({"text": TEXT}, task_id=task)
                    self.assertEqual(result["result"], {"text": "# Research brief\n\n" + TEXT.strip()})
                    self.assertEqual(
                        result["meta"]["interaction"], dict(LINEAGE, revision=0, allowed_actions=[])
                    )
                    path = f"/tasks/{task}/interactions"
                    self.assertEqual(http.post(path, json={}, headers=self.auth).status_code, 404)

                    started = threading.Event()

                    async def slow(*args, started=started, **kwargs):
                        started.set()
                        await asyncio.sleep(20)

                    execute.side_effect = slow
                    other = self.submit(http, "report", text=TEXT, title="Cancelled")
                    self.assertTrue(started.wait(5))
                    self.cancel(http, other)

    def test_review_approval_after_restart_decline_and_cancel(self):
        for backend in self.backends:
            with self.subTest(backend=backend):
                with self.service(backend, "review") as http:
                    task = self.submit(http, "review", text=TEXT, **LINEAGE)
                    event = wait_for(http, task, "waiting_for_approval")
                    meta = event["meta"]["interaction"]
                    self.assertEqual(set(meta["allowed_actions"]), {"approve", "cancel"})
                    question = meta["question"]["id"]
                    with (
                        self.assertRaises(WebSocketDisconnect),
                        http.websocket_connect(f"/tasks/{task}/feedback/ws"),
                    ):
                        self.fail("Raw feedback must stay disabled")

                with self.service(backend, "review") as http:
                    route = f"/tasks/{task}/interactions"
                    finish = command("finish", {})
                    self.assertEqual(http.post(route, json=finish, headers=self.auth).status_code, 422)
                    wrong = command("approve", {"approved": True}, question_id="wrong")
                    self.interact(http, task, wrong)
                    # The same question must still be open after rejecting a mismatched reply.
                    approval = command("approve", {"approved": True}, question_id=question)
                    receipt = self.interact(http, task, approval)
                    done = wait_for(http, task, "completed")
                    self.assertEqual(done["result"], {"text": TEXT})
                    self.assertEqual(
                        done["meta"]["interaction"], dict(LINEAGE, revision=1, allowed_actions=[])
                    )
                    self.assertEqual(self.interact(http, task, approval), receipt)
                    events = http.get(f"/history/{task}").json()["events"]
                    self.assertEqual(events[-1]["event_id"], done["event_id"])
                    self.assertNotIn(TEXT.strip(), json.dumps(events[:-1]))
                    self.assertFalse(
                        any("result" in e or "conversation" in e.get("meta", {}) for e in events[:-1])
                    )
                    self.assertEqual(
                        [
                            e["meta"]["interaction"]["disposition"]
                            for e in events
                            if e["status"] == "feedback"
                        ],
                        ["rejected", "applied"],
                    )
                    for decline in (True, False):
                        task = self.submit(http, "review", text=TEXT)
                        event = wait_for(http, task, "waiting_for_approval")
                        if decline:
                            q = event["meta"]["interaction"]["question"]["id"]
                            self.interact(http, task, command("approve", {"approved": False}, question_id=q))
                            wait_for(http, task, "failed")
                        else:
                            self.cancel(http, task)
                        history = http.get(f"/history/{task}").json()["events"]
                        self.assertNotIn(TEXT.strip(), json.dumps(history))
                        self.assertFalse(any("result" in e for e in history))

    def test_edit_restore_finish_and_cancel(self):
        for backend in self.backends:
            with self.subTest(backend=backend):
                with self.service(backend, "translate") as http:
                    task = self.submit(http, "translate", text="Hello world.", language="French")
                    first = wait_for(http, task, "running", content=1)
                    self.assertEqual(first["result"]["text"], "[French] bonjour monde.")
                    self.interact(http, task, command("message", {"text": "Make it more professional."}))
                    edited = wait_for(http, task, "running", content=2)
                    self.assertIn("[formal]", edited["result"]["text"])
                    self.assertEqual(edited["meta"]["interaction"]["revision"], 1)
                with self.service(backend, "translate") as http:
                    self.interact(http, task, command("restore", {"content_revision": 1}, 1))
                    restored = wait_for(http, task, "running", content=3)
                    self.assertEqual(restored["result"], first["result"])
                    self.assertEqual(restored["meta"]["conversation"]["parent_content_revision"], 1)
                    self.interact(http, task, command("finish", {}, 2))
                    done = wait_for(http, task, "completed", content=3)
                    self.assertEqual(done["result"], first["result"])
                    history = http.get(f"/history/{task}", params={"after": restored["event_id"]}).json()
                    self.assertEqual(history["events"][-1]["event_id"], done["event_id"])
                    self.assertNotIn(restored["event_id"], [e["event_id"] for e in history["events"]])
                    stream = http.get(f"/events/{task}", headers={"Last-Event-ID": restored["event_id"]})
                    self.assertEqual(
                        [line[4:] for line in stream.iter_lines() if line.startswith("id: ")],
                        [e["event_id"] for e in history["events"]],
                    )
                    other = self.submit(http, "translate", text="Bank.", language="French", ask=True)
                    wait_for(http, other, "waiting_for_input")
                    self.cancel(http, other)
                with self.service(backend, "summarize") as http:
                    child = self.submit(
                        http,
                        "summarize",
                        text=done["result"]["text"],
                        approval=True,
                        parent_task_id=task,
                        parent_service="translate",
                        parent_revision=done["meta"]["interaction"]["revision"],
                    )
                    gated = wait_for(http, child, "waiting_for_approval")
                    self.assertNotIn("result", gated)
                    q = gated["meta"]["interaction"]["question"]["id"]
                    self.interact(http, child, command("approve", {"approved": True}, question_id=q))
                    result = wait_for(http, child, "completed")
                    self.assertEqual(result["result"]["text"], "- " + first["result"]["text"])

    def test_sources(self):
        for backend in self.backends:
            with self.subTest(backend=backend):
                adapter = SearchAdapter.from_env()
                adapter.transport = httpx.ASGITransport(app=fixture.app)
                with (
                    patch.object(SearchAdapter, "from_env", return_value=adapter),
                    self.service(backend, "search") as http,
                ):
                    task = self.submit(http, "search", query="Solar")
                    result = wait_for(http, task, "completed")["result"]
                    self.assertEqual(len(result["sources"]), 4)
                with self.service(backend, "filter") as http:
                    child = self.submit(
                        http,
                        "filter",
                        text=result["text"],
                        parent_task_id=task,
                        parent_service="search",
                        parent_revision=0,
                    )
                    filtered = wait_for(http, child, "completed")["result"]
                    self.assertEqual(len(filtered["sources"]), 3)
                    self.assertEqual(json.loads(filtered["text"]), filtered["sources"])
