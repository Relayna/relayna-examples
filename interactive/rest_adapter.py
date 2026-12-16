"""Map a service's validated scalar inputs to one operator-selected HTTP operation."""

import asyncio
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field
from relayna.contracts import InteractionDescriptor

from adapter import MAX_BYTES, PATH, at

CONFIRM = "confirm_external_action"
RESERVED = {CONFIRM, "parent_task_id", "parent_revision", "parent_service"}
NAME = re.compile(r"[a-zA-Z0-9_-]{1,128}")


class Operation(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)
    title: str
    description: str
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
    endpoint: str
    side_effects: Literal["read_only", "external"]
    input_schema: dict
    params: dict[str, str] = Field(default_factory=dict)
    body: dict[str, str] = Field(default_factory=dict)
    result: str
    auth_header: Literal["Authorization", "X-API-Key"] | None = None
    retries: int = Field(default=0, ge=0, le=2)
    honors_idempotency_key: bool = False


def assemble(mapping, values):
    """Keys are operator-owned paths. Never parse a user value as a template."""
    obj = {}
    for path, field in mapping.items():
        if field not in values:
            continue
        *parents, name = path.split(".")
        cursor = obj
        for parent in parents:
            cursor = cursor.setdefault(parent, {})
        cursor[name] = values[field]
    return obj


class RestAdapter:
    @classmethod
    def from_env(cls):
        config = json.loads(Path(os.environ["REST_CONFIG"]).read_text())
        return cls(config, key_file=os.getenv("REST_KEY_FILE"))

    def __init__(self, config, *, key_file=None, transport=None):
        self.config = c = Operation.model_validate(config)
        self.key_file, self.transport = key_file, transport
        url = httpx.URL(c.endpoint)
        fixture = c.endpoint == "http://fixture:8080/report" and c.side_effects == "read_only"
        if (
            (url.scheme != "https" and not fixture)
            or not url.host
            or url.userinfo
            or url.query
            or url.fragment
            or re.search(r"[{}\s]", c.endpoint)
            or (c.auth_header and (not key_file or fixture))
        ):
            raise ValueError("Use a fixed HTTPS endpoint and file credentials")
        if c.method in ("GET", "DELETE") and c.body:
            raise ValueError("This method takes query parameters only")
        if c.side_effects == "external":
            if c.method == "GET" or c.retries or not c.honors_idempotency_key:
                raise ValueError("Writes require an idempotent upstream and no automatic retries")
        elif c.method not in ("GET", "POST"):
            raise ValueError("Use external for write operations")
        if not PATH.fullmatch(c.result) or any(not NAME.fullmatch(k) for k in c.params):
            raise ValueError("Invalid projection or parameter name")
        for path in c.body:
            if (
                not PATH.fullmatch(path)
                or len(path.split(".")) > 12
                or any(other.startswith(path + ".") for other in c.body)
            ):
                raise ValueError("Invalid or overlapping request body paths")
        fields = set(c.input_schema.get("properties", {}))
        if fields & RESERVED or fields != set(c.params.values()) | set(c.body.values()):
            raise ValueError("Each declared input must be mapped and non-reserved")
        self.spec = InteractionDescriptor.model_validate(self.descriptor())

    def descriptor(self):
        c = self.config
        schema = {**c.input_schema, "additionalProperties": False}
        if c.side_effects == "external":
            schema["properties"] = {
                **schema.get("properties", {}),
                CONFIRM: {"type": "boolean", "title": "Confirm this external action", "enum": [True]},
            }
            schema["required"] = [*schema.get("required", []), CONFIRM]
        return {
            "version": "1.0",
            "title": c.title,
            "description": c.description,
            "input_schema": schema,
            "actions": [],
        }

    def conversation(self):
        return {
            "version": "1.0",
            "natural_language": False,
            "strategy": "reexecute",
            "streaming": False,
            "revisions": False,
            "side_effects": self.config.side_effects,
            "output": "text",
        }

    async def execute(self, payload, *, task_id):
        schema = self.spec.input_schema
        schema.validate_input(payload)
        values = {k: p.default for k, p in schema.properties.items() if p.default is not None}
        values.update(payload)
        c = self.config
        headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
        if c.side_effects == "external":
            if values.get(CONFIRM) is not True or not task_id:
                raise ValueError("Explicit confirmation and task identity required")
            headers["Idempotency-Key"] = hashlib.sha256(task_id.encode()).hexdigest()
        params = {name: values[key] for name, key in c.params.items() if key in values}
        body = assemble(c.body, values) if c.body else None
        try:
            if c.auth_header:
                key = Path(self.key_file).read_text().strip()
                if not key or not key.isascii() or not key.isprintable():
                    raise ValueError("Invalid credential")
                headers[c.auth_header] = ("Bearer " if c.auth_header == "Authorization" else "") + key
            async with (
                asyncio.timeout(20),
                httpx.AsyncClient(
                    transport=self.transport, timeout=8, follow_redirects=False, trust_env=False
                ) as client,
            ):
                for attempt in range(c.retries + 1):
                    try:
                        async with client.stream(
                            c.method, c.endpoint, headers=headers, params=params, json=body
                        ) as response:
                            if response.status_code not in (429, 502, 503, 504):
                                response.raise_for_status()
                                return await self.project(response)
                    except (httpx.ConnectError, httpx.TimeoutException):
                        if attempt == c.retries:
                            raise
                    if attempt < c.retries:
                        await asyncio.sleep(0.25 * (2**attempt))
        except (OSError, ValueError, httpx.HTTPError, RecursionError):
            pass
        raise ValueError("REST operation failed or returned invalid data")

    async def project(self, response):
        if response.headers.get("content-encoding", "identity") != "identity":
            raise ValueError("Unexpected compression")
        data = bytearray()
        async for chunk in response.aiter_bytes():
            if len(data) + len(chunk) > MAX_BYTES:
                raise ValueError("Response too large")
            data.extend(chunk)
        value = at(json.loads(data), self.config.result)
        if value is None:
            raise ValueError("Missing mapped response")
        text = value if isinstance(value, str) else json.dumps(value, allow_nan=False, ensure_ascii=False)
        if not text.strip() or len(text) > 32000:
            raise ValueError("Empty or oversized projection")
        text.encode("utf-8")
        return text
