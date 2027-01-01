"""Exercise the legacy HTTP contract without a broker or Gateway."""

import unittest

import httpx
from metadata_service import app


class MetadataTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.http = await self.enterAsyncContext(
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture")
        )

    async def test_title_only(self):
        for document_id, title in (("doc-7", "Lunar garden"), ("doc-8", "Orbit atlas")):
            response = await self.http.post("/metadata", json={"document_id": document_id})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"title": title})

    async def test_unknown_document(self):
        response = await self.http.post("/metadata", json={"document_id": "a" * 64})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"detail": "Document not found"})

    async def test_closed_input(self):
        for body in (
            {},
            {"document_id": None},
            {"document_id": 7},
            {"document_id": ""},
            {"document_id": "a" * 65},
            {"document_id": "doc-7", "title": "Replacement"},
        ):
            with self.subTest(body=body):
                response = await self.http.post("/metadata", json=body)
                self.assertEqual(response.status_code, 422)

    async def test_read_only(self):
        for method in ("PUT", "PATCH", "DELETE"):
            response = await self.http.request(method, "/metadata", json={"document_id": "doc-7"})
            self.assertEqual(response.status_code, 405)
        response = await self.http.post("/metadata", json={"document_id": "doc-7"})
        self.assertEqual(response.json(), {"title": "Lunar garden"})
