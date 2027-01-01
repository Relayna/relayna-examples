"""Opt-in contract checks with the preview SDK and local Protocol examples."""

import json
import os
import unittest
from pathlib import Path
from unittest.mock import Mock

import httpx

EXAMPLES = os.getenv("METHODS_EXAMPLES")


@unittest.skipUnless(EXAMPLES, "set METHODS_EXAMPLES to Protocol's methods examples.json")
class DiscoveryTest(unittest.TestCase):
    def setUp(self):
        self.wire = json.loads(Path(EXAMPLES).read_text())
        self.call = self.wire["first_party"]
        self.page = self.wire["list"]["response"]
        self.method = next(item for item in self.page["items"] if item["invoke"]["route"] == self.call["route"])

    def test_binding_matches_protocol(self):
        from discover_metadata import enable

        key_id = "10000000-0000-4000-8000-000000000001"
        control = Mock()
        enable(control, [key_id], "1")
        binding = {"descriptor": self.method, "permission_keys": {"documents:read": [key_id]}}
        control.patch.assert_called_once_with(
            "services/demo-metadata", json={"enabled": True, "access": {"relayna_method": binding}}
        )

    def client(self, *responses):
        from relayna.methods import MethodsClient

        replies = iter(responses)
        self.requests = []

        def reply(request):
            self.requests.append(request)
            return httpx.Response(200, json=next(replies))

        return self.enterContext(
            MethodsClient("https://gateway.example", api_key="test", transport=httpx.MockTransport(reply))
        )

    def test_caller_follows_new_registration(self):
        from discover_metadata import discover

        # A different registration must work without editing the caller.
        self.method.update(id="demo.document.lookup", service="lookup", revision="7")
        self.method["invoke"]["route"] = "/services/lookup/title"
        client = self.client(self.page, self.method, self.call["response"])
        selected, result = discover(client, self.call["body"])
        self.assertEqual(selected.id, "demo.document.lookup")
        self.assertEqual(result, self.call["response"])
        self.assertEqual(
            [(r.method, r.url.path) for r in self.requests],
            [
                ("GET", "/v1/methods"),
                ("GET", "/v1/methods/demo.document.lookup"),
                ("POST", "/services/lookup/title"),
            ],
        )
        post = self.requests[-1]
        self.assertEqual(json.loads(post.content), self.call["body"])
        self.assertEqual(post.headers["Relayna-Capability-Revision"], "7")
        self.assertNotIn("Relayna-Grant-Ref", post.headers)

    def test_restricted_catalog_stops_selection(self):
        from discover_metadata import discover

        client = self.client(self.wire["restricted"]["response"])
        with self.assertRaisesRegex(RuntimeError, "Expected one invocable read"):
            discover(client, self.call["body"])
        self.assertEqual([r.method for r in self.requests], ["GET"])

    def test_changed_description_stops_before_post(self):
        from discover_metadata import discover

        client = self.client(self.page, dict(self.method, revision="2"))
        with self.assertRaisesRegex(ValueError, "Stale"):
            discover(client, self.call["body"])
        self.assertEqual([r.method for r in self.requests], ["GET", "GET"])
