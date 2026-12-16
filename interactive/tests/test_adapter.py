"""Exercise provider and mapping behavior without network calls."""

import json
import tempfile
import unittest
from pathlib import Path

import httpx

from adapter import SearchAdapter
from fixture import app
from sources import filter_sources

CONFIG = json.loads((Path(__file__).parents[1] / "search.json").read_text())
SOURCE = {"title": "Demand", "url": "https://example.org/one", "snippet": "A synthetic record."}


class AdapterTest(unittest.IsolatedAsyncioTestCase):
    async def test_local_upstream_and_filter(self):
        adapter = SearchAdapter(CONFIG, transport=httpx.ASGITransport(app=app))
        payload = {"query": "electric vehicles in Thailand"}
        rows = await adapter.search(payload)
        self.assertEqual(len(rows), 4)
        self.assertEqual(len(filter_sources(json.dumps(rows), 10)), 3)
        rows = await adapter.search(dict(payload, language="Thai", published_after="2026-01-01"))
        self.assertTrue(
            all(row["snippet"].startswith("2026") and "Sample th" in row["title"] for row in rows)
        )

    async def test_nested_mapping_and_no_query_injection(self):
        def respond(request):
            self.assertEqual(request.url.params["q"], "x&limit=20 {limit}")
            self.assertEqual(request.url.params["filter"], "lang:en")
            self.assertNotIn("since", request.url.params)
            self.assertNotIn("limit", request.url.params)
            return httpx.Response(200, json={"data": {"items": [{"entry": [SOURCE]}]}})

        config = dict(
            CONFIG,
            items="data.items",
            fields={k: "entry.0." + k for k in SOURCE},
            params={"q": "{query}", "filter": ["lang:{language}", "since:{published_after}"]},
        )
        adapter = SearchAdapter(config, transport=httpx.MockTransport(respond))
        self.assertEqual(await adapter.search({"query": "x&limit=20 {limit}"}), [SOURCE])

    async def test_provider_error_sanitized_and_no_redirect(self):
        calls = []

        def respond(request):
            calls.append(request.url.host)
            self.assertEqual(request.headers["authorization"], "Bearer test-value")
            return httpx.Response(302, headers={"Location": "https://unrelated.example/"})

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        key = root / "key"
        key.write_text("test-value")
        config = dict(CONFIG, endpoint="https://provider.example/search", auth_header="Authorization")
        adapter = SearchAdapter(config, key_file=key, transport=httpx.MockTransport(respond))
        with self.assertRaisesRegex(ValueError, "^Search provider unavailable or invalid response$"):
            await adapter.search({"query": "test"})
        self.assertEqual(calls, ["provider.example"])

    async def test_abstract_and_bounded_retry(self):
        replies = [
            httpx.Response(503),
            httpx.Response(
                200,
                json={
                    "items": [
                        dict(SOURCE, url="javascript:ignore"),
                        dict(SOURCE, index={"source": [1], "One": [0], "skip": [100000000]}),
                        SOURCE,
                    ]
                },
            ),
        ]
        adapter = SearchAdapter(
            dict(CONFIG, inverted_abstract="index"), transport=httpx.MockTransport(lambda _: replies.pop(0))
        )
        result = await adapter.search({"query": "x", "limit": 1})
        self.assertEqual(result, [dict(SOURCE, snippet=SOURCE["snippet"] + " One source")])

    async def test_invalid_payloads_never_reach_upstream(self):
        adapter = SearchAdapter(
            CONFIG, transport=httpx.MockTransport(lambda _: self.fail("Unexpected request"))
        )
        for payload in [
            {"query": " "},
            {"query": "x", "limit": True},
            {"query": "x", "url": "https://example.org"},
            {"query": "x", "language": "th,filter"},
            {"query": "x", "published_after": "2025-02-29"},
        ]:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                await adapter.search(payload)

    async def test_bad_configuration(self):
        for changes in [
            {"auth_header": "Authorization"},
            {"endpoint": "http://untrusted.example"},
            {"endpoint": "https://name:secret@example.org"},
            {"params": {"q": "{query.__class__}"}},
            {"endpoint": "https://example.org/?key=value"},
        ]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                SearchAdapter(dict(CONFIG, **changes))

    async def test_bad_and_empty_results(self):
        for response in [
            httpx.Response(200, json={"bad": []}),
            httpx.Response(200, content=b"x" * 2100000),
            httpx.Response(200, json={"items": [dict(SOURCE, url="file:///abc")]}),
            httpx.Response(429),
        ]:
            adapter = SearchAdapter(CONFIG, transport=httpx.MockTransport(lambda _, res=response: res))
            with self.assertRaisesRegex(ValueError, "Search provider unavailable"):
                await adapter.search({"query": "test"})
        adapter = SearchAdapter(
            CONFIG, transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"items": []}))
        )
        self.assertEqual(await adapter.search({"query": "test"}), [])
