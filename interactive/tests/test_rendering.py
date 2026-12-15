"""The two optional backends have narrow inputs and no access to feedback."""

import json
import os
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import httpx
from rendering import Renderer, RenderError, summarize
from workflow import State


class RendererTest(unittest.IsolatedAsyncioTestCase):
    def test_summary_accepts_arbitrary_text(self):
        self.assertEqual(summarize("Apple.\n  Pear? Plum!", 2), "- Apple.\n- Pear?")
        self.assertEqual(summarize("春。夏！秋？", 2), "- 春。\n- 夏！")
        self.assertEqual(summarize("a short fragment", 3), "- a short fragment")

    async def gateway_renderer(self, *, steerable=False):
        submissions = {}
        key = Path(self.enterContext(tempfile.TemporaryDirectory())) / "key"
        key.write_text(secrets.token_hex(32))
        self.enterContext(
            patch.dict(os.environ, {"TRANSLATION_KEY_FILE": str(key), "GATEWAY_URL": "http://gateway"})
        )
        if steerable:
            os.environ["TRANSLATION_STEERABLE"] = "1"
        else:
            os.environ.pop("TRANSLATION_STEERABLE", None)

        def gateway(request):
            self.assertEqual(request.headers["authorization"], "Bearer " + key.read_text())
            if request.method == "POST":
                self.assertEqual(request.url.path, "/services/translation-service/tasks")
                body = json.loads(request.content)
                if not steerable:
                    self.assertEqual(set(body["payload"]), {"text", "language_target"})
                child = body["task_id"]
                self.assertNotIn(child, submissions)
                submissions[child] = body["payload"]
                return httpx.Response(202, json={"task_id": child})
            child = request.url.path.split("/")[-1]
            self.assertEqual(request.url.path, "/services/translation-service/status/" + child)
            result = {"translated_text": submissions[child]["text"].upper()}
            return httpx.Response(200, json={"event": {"status": "completed", "result": result}})

        client = httpx.AsyncClient
        with patch(
            "rendering.httpx.AsyncClient",
            side_effect=lambda **kw: client(transport=httpx.MockTransport(gateway), **kw),
        ):
            render = await self.enterAsyncContext(Renderer("translate"))
        return render, submissions

    async def test_replacement_submits_before_best_effort_cancel_and_ignores_old_id(self):
        render, submissions = await self.gateway_renderer(steerable=True)
        state = State({"text": "Hello.", "language": "French"})
        self.assertIsNone(await render("demo", state))
        old = next(iter(submissions))
        state.apply(Mock(action="change_language", input={"language": "Thai"}))
        post = render.gateway.post

        async def submit(path, **kwargs):
            if path == f"tasks/{old}/cancel":
                self.assertEqual(len(submissions), 2)
                raise httpx.ReadTimeout("cancel unavailable")
            return await post(path, **kwargs)

        with patch.object(render.gateway, "post", side_effect=submit) as calls:
            self.assertIsNone(await render("demo", state))
            self.assertEqual(calls.await_count, 2)
        self.assertNotIn(old, [child["id"] for child in state.children.values()])
        self.assertEqual(await render("demo", state), "HELLO.")

    async def test_gateway_cache_glossary_and_register(self):
        render, submissions = await self.gateway_renderer()
        state = State({"text": "Hello. River bank.", "language": "Thai"})
        self.assertIsNone(await render("demo", state))
        self.assertIsNone(await render("demo", state))
        self.assertEqual(await render("demo", state), "HELLO. RIVER BANK.")
        state.revision += 1
        state.glossary["bank"] = "shore"
        self.assertIsNone(await render("demo", state))
        self.assertEqual(await render("demo", state), "HELLO. RIVER shore.")
        self.assertEqual([p["text"] for p in submissions.values()], ["Hello.", "River bank.", "River"])
        state.revision += 1
        state.tone = "formal"
        self.assertIsNone(await render("demo", state))
        self.assertEqual(
            list(submissions.values())[-1], {"text": "Hello.", "language_target": "Thai (formal register)"}
        )

    async def test_steerable_gateway_batches_text_and_keeps_glossary_replacements_local(self):
        render, submissions = await self.gateway_renderer(steerable=True)
        text = "Hello.\nRiver bank."
        state = State({"text": text, "language": "French"}, tone="formal")
        self.assertIsNone(await render("demo", state))
        self.assertEqual(await render("demo", state), text.upper())
        options = {"language_target": "French (formal register)", "metadata": {"feedback": "on"}}
        self.assertEqual(list(submissions.values()), [dict(options, text=text)])

        state.revision += 1
        state.glossary["bank"] = "shore"
        self.assertIsNone(await render("demo", state))
        self.assertIsNone(await render("demo", state))
        self.assertEqual(await render("demo", state), "HELLO. RIVER shore.")
        self.assertEqual(
            list(submissions.values())[1:], [dict(options, text="Hello."), dict(options, text="River")]
        )

    async def test_uncertain_submission_checks_original_id_before_retry(self):
        requests = []

        def timeout(request):
            requests.append(request)
            if request.method == "POST":
                raise httpx.ReadTimeout("No response")
            return httpx.Response(404)

        render = Renderer("translate")
        render.gateway = await self.enterAsyncContext(
            httpx.AsyncClient(
                base_url="http://gateway/services/translation-service/",
                transport=httpx.MockTransport(timeout),
            )
        )
        state = State({"text": "Hello", "language": "French"})
        for _ in range(3):
            self.assertIsNone(await render("demo", state))
        self.assertEqual([r.method for r in requests], ["POST", "GET", "POST"])
        self.assertEqual(requests[0].content, requests[2].content)
        self.assertTrue(requests[1].url.path.endswith("/" + json.loads(requests[0].content)["task_id"]))

    async def test_cell_receives_only_the_segment_and_uses_fresh_attempts(self):
        calls = []

        async def exchange(data):
            request = json.loads(data)
            calls.append(request)
            self.assertEqual(set(request), {"task_id", "attempt_id", "payload"})
            self.assertEqual(set(request["payload"]), {"text", "bullets"})
            result = {"text": summarize(**request["payload"])}
            return json.dumps(
                {**request, "status": "completed", "result": result, "cell_id": "demo"}
            ).encode(), None

        process = Mock(returncode=0, communicate=AsyncMock(side_effect=exchange))
        create = self.enterContext(patch("rendering.asyncio.create_subprocess_exec", return_value=process))
        render = Renderer("summarize")
        render.image = "relayna-interactive/summary-cell:v1"
        state = State({"text": "One. Two.", "parent_revision": 3, "approval": True})
        self.assertEqual(await render("summarize~task", state), "- One.\n- Two.")
        state.revision += 1
        state.payload["bullets"] = 1
        self.assertEqual(await render("summarize~task", state), "- One.")
        self.assertNotEqual(calls[0]["attempt_id"], calls[1]["attempt_id"])
        self.assertEqual(create.await_args.kwargs["env"], {})
        self.assertIn(render.image, create.await_args.args)
        process.communicate.side_effect = None
        process.communicate.return_value = (b'{"task_id":"different"}', None)
        with self.assertRaises(RenderError):
            await render("summarize~task", state)
