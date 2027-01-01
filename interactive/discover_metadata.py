"""Register a synthetic read and check discovery on a fresh, disposable local Gateway."""

import argparse
import json
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
from metadata_service import DocumentLookup, DocumentMetadata
from relayna.methods import MethodsClient, read_only_registration

SERVICE = "demo-metadata"


def scalar_schema(model):
    """Keep the field constraints without Pydantic's generated display titles."""
    schema = model.model_json_schema()
    schema.pop("title", None)
    for field in schema["properties"].values():
        field.pop("title", None)
    return schema


def enable(control, key_ids, revision):
    binding = read_only_registration(
        method_id="demo.document.metadata",
        service=SERVICE,
        revision=revision,
        operation="metadata",
        description="Read the public title of a synthetic document.",
        input_schema=scalar_schema(DocumentLookup),
        output_schema=scalar_schema(DocumentMetadata),
        permission_keys={"documents:read": key_ids},
    )
    control.patch(
        f"services/{SERVICE}",
        json={"enabled": True, "access": {"relayna_method": binding.model_dump(mode="json")}},
    ).raise_for_status()


def prepare(control, upstream):
    """Create a disabled service and two short-lived keys with identical service access."""
    project = control.post("projects", json={"name": "metadata-demo"}).raise_for_status().json()
    control.post(
        "services",
        json={
            "name": SERVICE,
            "project_id": project["id"],
            "route_pattern": f"/services/{SERVICE}/*",
            "upstream_base_url": upstream,
            "credential": secrets.token_hex(32),
            "allowed_methods": ["POST"],
            "cost_mode": "none",
            "enabled": False,
        },
    ).raise_for_status()
    policy = {
        "allowed_routes": ["/services/*"],
        "allowed_providers": ["internal-service"],
        "allowed_services": [SERVICE],
    }
    control.post(
        "policy-layers",
        json={"kind": "project", "scope_id": project["id"], "policy": policy, "guardrail_policy": {}},
    ).raise_for_status()
    key = {
        "owner_type": "project",
        "project_id": project["id"],
        "service_names": [SERVICE],
        "expires_at": (datetime.now(UTC) + timedelta(minutes=10)).isoformat(),
        "policy": policy,
        "guardrail_policy": {},
    }
    reader = control.post("keys", json=key).raise_for_status().json()
    restricted = control.post("keys", json=key).raise_for_status().json()
    return reader, restricted


def discover(client, payload):
    """The caller only knows the input and expects one supported read."""
    page = client.list_methods(limit=2)
    candidates = [item for item in page.items if item.can_invoke]
    if page.next_cursor or len(candidates) != 1:
        raise RuntimeError("Expected one invocable read in a dedicated catalog")
    selected = candidates[0]
    result = client.invoke(selected, payload, operation_id=str(uuid4()))
    return selected, result


class ChangeBeforePost(httpx.HTTPTransport):
    """Change the registration after the SDK's describe and before the actual POST."""

    def __init__(self, change):
        super().__init__(trust_env=False)
        self.change = change

    def handle_request(self, request):
        if request.method == "POST":
            self.change()
        return super().handle_request(request)


def expect_rejection(proxy, key, selected, payload, change, status):
    with MethodsClient(proxy, api_key=key, transport=ChangeBeforePost(change)) as client:
        try:
            client.invoke(selected, payload, operation_id=str(uuid4()))
        except httpx.HTTPStatusError as error:
            if (
                error.request.method != "POST"
                or error.response.status_code != status
                or error.response.json()["error"]["code"] != {403: "policy_denied", 409: "method_conflict"}[status]
            ):
                raise
        else:
            raise RuntimeError(f"Gateway accepted a call that should have returned {status}")


def check(control, proxy, upstream):
    reader, restricted = prepare(control, upstream)
    readers = [reader["key"]["id"]]
    payload = {"document_id": "doc-7"}
    with MethodsClient(proxy, api_key=reader["raw_key"]) as client:
        if client.list_methods(limit=2).items:
            raise RuntimeError("Expected an empty catalog before enabling the service")
        enable(control, readers, "1")
        selected, result = discover(client, payload)
        if result != {"title": "Lunar garden"}:
            raise RuntimeError("Unexpected document metadata")

    with MethodsClient(proxy, api_key=restricted["raw_key"]) as denied:
        if denied.list_methods(limit=2).items:
            raise RuntimeError("Restricted caller saw a method")
        try:
            denied.describe(selected.id)
        except httpx.HTTPStatusError as error:
            if error.response.status_code != 404 or error.response.json()["error"]["code"] != "method_not_found":
                raise
        else:
            raise RuntimeError("Restricted caller described a hidden method")

    # Isolate permission loss from revision change. Each probe is a new operation.
    expect_rejection(proxy, reader["raw_key"], selected, payload, lambda: enable(control, [], "1"), 403)
    enable(control, readers, "1")
    expect_rejection(proxy, reader["raw_key"], selected, payload, lambda: enable(control, readers, "2"), 409)
    return {"method": selected.id, "result": result, "restricted": "hidden", "revoked": 403, "stale": 409}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--operator-key-file", type=Path, required=True)
    parser.add_argument("--control-port", type=int, required=True)
    parser.add_argument("--proxy-port", type=int, required=True)
    parser.add_argument("--upstream-port", type=int, default=22784)
    args = parser.parse_args()
    token = args.operator_key_file.read_text().strip()
    if not token:
        parser.error("Empty operator key file")
    ports = {args.control_port, args.proxy_port, args.upstream_port}
    if len(ports) != 3 or not all(1 <= port <= 65535 for port in ports):
        parser.error("Use three distinct loopback ports in the range 1–65535")
    with httpx.Client(
        base_url=f"http://127.0.0.1:{args.control_port}/admin-ui/admin/",
        headers={"Authorization": f"Bearer {token}"},
        trust_env=False,
    ) as control:
        result = check(control, f"http://127.0.0.1:{args.proxy_port}", f"http://127.0.0.1:{args.upstream_port}")
        print(json.dumps(result))


if __name__ == "__main__":
    main()
