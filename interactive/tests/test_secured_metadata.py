"""Check the Gateway-only service separately from the loopback example."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from secured_metadata import create_app


class ServiceAuthTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.key = root / "service"
        self.enterContext(patch.dict(os.environ, SERVICE_KEY_FILE=str(self.key)))

    def test_empty_key_prevents_startup(self):
        self.key.write_text("  \n")
        with self.assertRaises(ValueError):
            create_app()

    async def test_only_service_credential_is_accepted(self):
        self.key.write_text("synthetic\n")
        transport = httpx.ASGITransport(app=create_app())
        async with httpx.AsyncClient(transport=transport, base_url="http://fixture") as client:
            header = ("authorization", "Bearer synthetic")
            for headers in ([], [("authorization", "Bearer user")], [header, header]):
                response = await client.post("/metadata", json={"document_id": "doc-7"}, headers=headers)
                self.assertEqual(response.status_code, 401)
            response = await client.post("/metadata", json={"document_id": "doc-7"}, headers=[header])
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"title": "Lunar garden"})
