"""Exercise actual SSE parsing and cancellation using a controlled transport."""

import asyncio
import json
import os
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from intelligence import consult, suggestion
from rendering import Renderer, RenderError
from workflow import State


def frame(value):
    return ("data: " + json.dumps(value, ensure_ascii=False) + "\n\n").encode()


def delta(text, finish=None):
    return frame({"choices": [{"delta": {"content": text}, "finish_reason": finish}]})


def complete(text):
    return (
        delta(text, "stop")
        + frame({"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 4}})
        + b"data: [DONE]\n\n"
    )


class BlockedStream(httpx.AsyncByteStream):
    def __init__(self):
        self.closed = False

    async def __aiter__(self):
        yield delta("Old")
        await asyncio.sleep(30)
        yield complete(" text")

    async def aclose(self):
        self.closed = True


class StreamTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        key = Path(self.enterContext(tempfile.TemporaryDirectory())) / "token"
        self.token = secrets.token_hex()
        key.write_text(self.token)
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "STREAM_KEY_FILE": str(key),
                    "STREAM_MODEL": "test-model",
                    "STREAM_INTELLIGENCE": "1",
                    "STREAM_BASE_URL": "https://model.test/v1",
                    "STREAM_INPUT_USD_PER_MILLION": "1",
                    "STREAM_OUTPUT_USD_PER_MILLION": "5",
                    "TRANSLATION_KEY_FILE": "missing",
                    "SUMMARY_KEY_FILE": "missing",
                    "INTERACTIVE_SUMMARY_CELL_IMAGE": "unused",
                },
            )
        )
        self.requests = []
        self.state = State({"text": "Hello world.\n\nThanks.", "language": "French"})

    async def renderer(self, respond, service="translate"):
        def handle(request):
            self.assertEqual(request.headers["authorization"], "Bearer " + self.token)
            self.assertEqual(str(request.url), "https://model.test/v1/chat/completions")
            self.requests.append(json.loads(request.content))
            return respond(self.requests[-1])

        client = httpx.AsyncClient
        with patch(
            "streaming.httpx.AsyncClient",
            side_effect=lambda **kw: client(transport=httpx.MockTransport(handle), **kw),
        ):
            return await self.enterAsyncContext(Renderer(service))

    async def test_translation_deltas_usage_and_stable_prefix_on_edit(self):
        def reply(body):
            self.assertTrue(body["stream"])
            self.assertTrue(body["stream_options"]["include_usage"])
            self.assertNotIn(self.token, str(body))
            data = json.loads(body["messages"][1]["content"])
            if data["text"] == "Hello world.":
                chunks = delta("Bonjour") + complete(" le monde.")
            else:
                chunks = complete("Merci." if data["tone"] == "neutral" else "Je vous remercie.")
            return httpx.Response(200, content=chunks)

        render = await self.renderer(reply)
        progress = AsyncMock()
        draft = await render("a", self.state, progress)
        self.assertEqual(draft, "Bonjour le monde.\n\nMerci.")
        self.assertEqual(
            [call.args[0] for call in progress.await_args_list],
            [
                "Bonjour",
                "Bonjour le monde.",
                draft,
            ],
        )
        self.assertEqual(
            self.state.usage,
            {
                "model": "test-model",
                "input_tokens": 20,
                "output_tokens": 8,
                "estimated_cost_usd": 0.00006,
            },
        )
        self.state.apply("preferences", {"scope": "2", "tone": "formal"})
        self.state.usage = {}
        self.assertEqual(await render("a", self.state), "Bonjour le monde.\n\nJe vous remercie.")
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(self.state.usage["reused_segments"], 1)
        self.assertEqual(self.state.usage["input_tokens"], 10)

    async def test_missing_usage_is_not_zero_and_protected_terms_stay_local(self):
        render = await self.renderer(lambda _: httpx.Response(200, content=delta("Salut", "stop")))
        self.state.glossary = {"world": "Earth"}
        self.assertEqual(await render("a", self.state), "Salut Earth.\n\nSalut")
        self.assertEqual(self.state.usage, {"model": "test-model"})
        self.assertNotIn("Earth", str(self.requests))
        render.provider.account(self.state.usage, {"prompt_tokens": 1, "completion_tokens": 2})
        self.assertNotIn("input_tokens", self.state.usage)
        self.assertNotIn("estimated_cost_usd", self.state.usage)

    async def test_cancel_closes_provider_and_never_caches_partial(self):
        stream = BlockedStream()
        render = await self.renderer(lambda _: httpx.Response(200, stream=stream), "summarize")
        started = asyncio.Event()

        async def publish(text):
            self.assertEqual(text, "Old")
            started.set()

        state = State({"text": "Synthetic."})
        work = asyncio.create_task(render("summary", state, publish))
        await asyncio.wait_for(started.wait(), timeout=2)
        work.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await work
        self.assertTrue(stream.closed)
        self.assertEqual(state.cache, {})

    async def test_bad_provider_never_returns_a_truncated_version_or_private_error(self):
        for response in (
            httpx.Response(200, content=delta("cut short")),
            httpx.Response(200, content=delta("cut short", "length")),
            httpx.Response(500, text=self.token),
            httpx.Response(200, content=frame({"error": self.token})),
        ):
            render = await self.renderer(lambda _, r=response: r)
            with self.assertRaises(RenderError) as caught:
                await render("a", self.state)
            self.assertNotIn(self.token, str(caught.exception))
            self.assertFalse(self.state.cache)

    async def test_constrained_suggestions_are_checked_against_source_and_history(self):
        self.state.content_revision = 2
        self.state.draft = "Old.\n\nDraft."
        question = "Tighten the register of the opening and leave Hello alone."
        answer = {"tone": "formal", "paragraph": 1, "keep": ["Hello"]}
        render = await self.renderer(
            lambda _: httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {"content": json.dumps(answer)},
                            "finish_reason": "stop",
                        }
                    ]
                },
            )
        )
        result = await consult(render.provider, self.state, question)
        self.assertEqual(result, "paragraph 1: make it formal and keep Hello in English")
        self.assertEqual(self.state.tone, "neutral")
        for bad in (
            {"action": "finish"},
            {"tone": "formal", "approve": True},
            {"paragraph": True, "version": 1},
            {"paragraph": 3, "tone": "formal"},
            {"paragraph": 2, "keep": ["Hello"]},
            {"paragraph": 1, "version": 1},
            {"keep": ["world"]},
            {"keep": ["new"]},
        ):
            self.assertIsNone(suggestion(bad, self.state, question))
        self.state.payload["approval"] = True
        self.assertIsNone(await consult(render.provider, self.state, question, explain=True))
        self.assertEqual(len(self.requests), 1)

    async def test_reject_misconfigured_rate_or_untrusted_base(self):
        for change in [
            {"STREAM_INPUT_USD_PER_MILLION": "nan"},
            {"STREAM_OUTPUT_USD_PER_MILLION": "-1"},
            {"STREAM_BASE_URL": "http://insecure.test"},
            {"STREAM_BASE_URL": "https://user@model.test/v1"},
        ]:
            with patch.dict(os.environ, change), self.assertRaises(ValueError):
                await self.enterAsyncContext(Renderer("translate"))
