"""No external network or real credentials."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

import httpx

from fixture import app
from rest_adapter import CONFIRM, RestAdapter
from rest_import import candidate
from schema import form

CONFIG = json.loads((Path(__file__).parents[1] / "rest.json").read_text())
HOST = "https://api.example.org/reports"


class RestTest(unittest.IsolatedAsyncioTestCase):
    async def test_report_fixture(self):
        adapter = RestAdapter(CONFIG, transport=httpx.ASGITransport(app=app))
        self.assertEqual(adapter.conversation()["side_effects"], "read_only")
        for prompt in ("Example {title}", "สวัสดี"):
            self.assertEqual(
                await adapter.execute({"text": prompt}, task_id="x"), f"# Research brief\n\n{prompt}"
            )

    async def test_query_and_body(self):
        schema = form(
            {"text": {"type": "string"}, "count": {"type": "integer"}, "active": {"type": "boolean"}},
            ["text"],
        )
        config = dict(
            CONFIG,
            endpoint=HOST,
            params={"q": "text"},
            body={"ctx.n": "count", "ctx.active": "active"},
            input_schema=schema,
            result="data.0",
        )

        def handle(request):
            self.assertEqual(request.url.params["q"], "a&b={x}")
            self.assertEqual(json.loads(request.content), {"ctx": {"n": 3, "active": False}})
            return httpx.Response(200, json={"data": [{"ok": True}]})

        adapter = RestAdapter(config, transport=httpx.MockTransport(handle))
        self.assertEqual(
            await adapter.execute({"text": "a&b={x}", "count": 3, "active": False}, task_id="x"),
            '{"ok": true}',
        )
        for invalid in ({"text": "t", "active": 1}, {"text": "t", "url": "bad"}, {}):
            with self.assertRaises(ValueError):
                await adapter.execute(invalid, task_id="x")

    async def test_writes_require_confirmation_and_stable_key(self):
        seen = []

        def handle(request):
            seen.append(request.headers["Idempotency-Key"])
            self.assertEqual(request.headers["X-API-Key"], "test-key")
            self.assertNotIn(CONFIRM, request.content.decode())
            return httpx.Response(200, json={"document": {"text": "ok"}})

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        key = root / "key"
        key.write_text("test-key\n")
        for method in ("PUT", "PATCH", "DELETE", "POST"):
            cfg = dict(
                CONFIG,
                endpoint=HOST,
                method=method,
                side_effects="external",
                retries=0,
                honors_idempotency_key=True,
                auth_header="X-API-Key",
            )
            if method == "DELETE":
                cfg.update(body={}, params={"q": "text", "name": "title"})
            a = RestAdapter(cfg, transport=httpx.MockTransport(handle), key_file=key)
            self.assertEqual(a.conversation()["side_effects"], "external")
            for data in ({"text": "x"}, {"text": "x", CONFIRM: False}):
                with self.assertRaises(ValueError):
                    await a.execute(data, task_id="one")
            for tid in ("one", "one", "two"):
                await a.execute({"text": "x", CONFIRM: True}, task_id=tid)
            self.assertEqual(seen[-3], seen[-2])
            self.assertNotEqual(seen[-2], seen[-1])
        self.assertEqual(len(seen), 12)

    async def test_operator_guards(self):
        for change in (
            {"endpoint": "http://other/report"},
            {"endpoint": "https://u:p@example.org/x"},
            {"endpoint": HOST + "?key=h"},
            {"endpoint": HOST + "/{text}"},
            {"method": "PATCH", "endpoint": HOST},
            {"side_effects": "external", "endpoint": HOST, "retries": 0},
            {"body": {"doc": "title", "doc.a": "text"}},
            {"params": {"q": "bad"}},
            {"auth_header": "Host"},
            {"retries": 7},
            {"method": "GET"},
            {"extra": 1},
        ):
            with self.assertRaises(ValueError):
                RestAdapter({**CONFIG, **change})

    async def test_retries_and_no_redirect(self):
        calls = []

        def provider(request):
            calls.append(request.url.host)
            if len(calls) == 1:
                return httpx.Response(503)
            return httpx.Response(302, headers={"Location": "https://other.example/secret"})

        cfg = dict(CONFIG, endpoint=HOST, method="GET", params={"q": "text", "title": "title"}, body={})
        a = RestAdapter(cfg, transport=httpx.MockTransport(provider))
        with self.assertRaisesRegex(ValueError, "^REST operation failed or returned invalid data$"):
            await a.execute({"text": "sample"}, task_id="x")
        self.assertEqual(calls, ["api.example.org"] * 2)

    async def test_provider_invalid_data(self):
        for body in (b"invalid", b"{}", b"x" * 2100000):

            def reply(request, body=body):
                return httpx.Response(200, content=body)

            a = RestAdapter(CONFIG, transport=httpx.MockTransport(reply))
            with self.assertRaisesRegex(ValueError, "REST operation failed"):
                await a.execute({"text": "sample"}, task_id="x")

    async def test_cancellation(self):
        async def provider(request):
            raise asyncio.CancelledError

        with self.assertRaises(asyncio.CancelledError):
            await RestAdapter(CONFIG, transport=httpx.MockTransport(provider)).execute(
                {"text": "x"}, task_id="x"
            )

    def test_import_review(self):
        operation = {
            "operationId": "make",
            "parameters": [{"name": "title", "in": "query", "schema": {"type": "string"}}],
            "requestBody": {
                "content": {"application/json": {"schema": form({"text": {"type": "string"}}, ["text"])}}
            },
        }
        doc = {"openapi": "3.1.0", "paths": {"/render": {"post": operation}}}
        draft = candidate(doc, "make", "out.text")
        with self.assertRaises(ValueError):
            RestAdapter(draft)
        reviewed = RestAdapter(dict(draft, endpoint=HOST, side_effects="read_only"))
        self.assertEqual(reviewed.config.body, {"text": "text"})
        self.assertEqual(reviewed.config.params, {"title": "title"})
        operation["parameters"][0]["in"] = "path"
        with self.assertRaises(ValueError):
            candidate(doc, "make", "out.text")
