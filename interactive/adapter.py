"""Operator-configured GET adapter with a bounded, read-only source projection."""

import asyncio
import json
import os
import re
from datetime import date
from pathlib import Path

import httpx
from relayna.contracts import InteractionDescriptor

from schema import form, string
from sources import url_key

MAX_BYTES = 2 * 1024 * 1024
FIELD = re.compile(r"\{(query|language|limit|published_after)\}")
PATH = re.compile(r"[a-zA-Z0-9_-]+(?:\.[a-zA-Z0-9_-]+)*")
LANGUAGES = {"english": "en", "thai": "th", "french": "fr", "german": "de", "spanish": "es", "japanese": "ja"}


def at(obj, path):
    for key in path.split("."):
        if isinstance(obj, dict):
            obj = obj.get(key)
        elif isinstance(obj, list) and key.isdecimal() and len(key) < 6 and int(key) < len(obj):
            obj = obj[int(key)]
        else:
            return None
    return obj


def project(params, values):
    """Omit optional fields without ever interpreting user data as a template."""
    result = {}
    for name, templates in params.items():
        parts = []
        for template in templates if isinstance(templates, list) else [templates]:
            if all(key in values for key in FIELD.findall(template)):
                parts.append(FIELD.sub(lambda match: str(values[match[1]]), template))
        if parts:
            result[name] = ",".join(parts)
    return result


def words(index):
    """Decode a provider's inverted abstract without allocating by untrusted offsets."""
    if not isinstance(index, dict):
        return ""
    first = {}
    for word, positions in index.items():
        if isinstance(positions, list):
            for pos in positions:
                if type(pos) is int and 0 <= pos < 100:
                    first[pos] = word[:300]
    return " ".join(first[i] for i in sorted(first))


def clean(value, length):
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split())
    return text if len(text) <= length else text[: length - 1].rstrip() + "…"


class SearchAdapter:
    @classmethod
    def from_env(cls):
        filename = os.getenv("SEARCH_CONFIG") or Path(__file__).with_name("search.json")
        return cls(json.loads(Path(filename).read_text()), key_file=os.getenv("SEARCH_KEY_FILE"))

    def __init__(self, config, *, key_file=None, transport=None):
        required = {"endpoint", "title", "description", "params", "items", "fields"}
        if (
            not isinstance(config, dict)
            or not required <= config.keys()
            or config.keys() - required - {"auth_header", "inverted_abstract"}
        ):
            raise ValueError("Invalid search configuration")
        url = httpx.URL(config["endpoint"])
        if (url.scheme != "https" or not url.host) and str(url) != "http://fixture:8080/search":
            raise ValueError("Use a fixed HTTPS endpoint or the local fixture")
        if url.userinfo or url.query or url.fragment or not url_key(config["endpoint"]):
            raise ValueError("Keep credentials and parameters outside the endpoint URL")
        auth = config.get("auth_header")
        if auth is not None and (
            auth not in ("Authorization", "X-API-Key") or not key_file or url.scheme != "https"
        ):
            raise ValueError("Authentication requires HTTPS and a key file")
        fields = config["fields"]
        if not isinstance(fields, dict) or set(fields) != {"title", "url", "snippet"}:
            raise ValueError("Map title, url and snippet")
        for path in [config["items"], *fields.values(), config.get("inverted_abstract", "none")]:
            if not isinstance(path, str) or not PATH.fullmatch(path):
                raise ValueError("Invalid response field path")
        params = config["params"]
        if not isinstance(params, dict):
            raise TypeError("Expected a query parameter mapping")
        mapped = set()
        for name, templates in params.items():
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", name) or not templates:
                raise ValueError("Invalid query parameter")
            for template in templates if isinstance(templates, list) else [templates]:
                if not isinstance(template, str) or re.search("[{}]", FIELD.sub("", template)):
                    raise ValueError("Invalid parameter template")
                mapped.update(FIELD.findall(template))
        if "query" not in mapped:
            raise ValueError("Search requires a query parameter")
        self.url = url
        self.config = config
        self.mapped = mapped
        self.transport = transport
        self.key_file = key_file
        self.spec = InteractionDescriptor.model_validate(self.descriptor())

    def descriptor(self):
        fields = {
            "query": string("Search terms", 512),
            "limit": {
                "type": "integer",
                "title": "Maximum results",
                "minimum": 1,
                "maximum": 10,
                "default": 4,
            },
        }
        if "language" in self.mapped:
            fields["language"] = string("Language code", 32, default="en")
        if "published_after" in self.mapped:
            fields["published_after"] = string("Published on or after (YYYY-MM-DD)", 10)
        return {
            "version": "1.0",
            "title": self.config["title"],
            "description": self.config["description"],
            "input_schema": form(fields, ["query"]),
            "actions": [],
        }

    async def fetch(self, params):
        headers = {
            "Accept": "application/json",
            "Accept-Encoding": "identity",
            "User-Agent": "RelaynaSearch/1.0",
        }
        if auth := self.config.get("auth_header"):
            key = Path(self.key_file).read_text().strip()
            if not key or not key.isascii() or not key.isprintable():
                raise ValueError("Invalid search credential")
            headers[auth] = ("Bearer " if auth == "Authorization" else "") + key
        async with httpx.AsyncClient(
            transport=self.transport, timeout=7, trust_env=False, follow_redirects=False, headers=headers
        ) as client:
            for attempt in range(2):
                try:
                    async with client.stream("GET", self.url, params=params) as response:
                        if response.status_code in (502, 503, 504) and not attempt:
                            continue
                        response.raise_for_status()
                        if response.headers.get("content-encoding", "identity").lower() != "identity":
                            raise ValueError("Compressed response is unsupported")
                        body = bytearray()
                        async for chunk in response.aiter_bytes():
                            if len(body) + len(chunk) > MAX_BYTES:
                                raise ValueError("Response too large")
                            body.extend(chunk)
                        return json.loads(body)
                except (httpx.ConnectError, httpx.ConnectTimeout):
                    if attempt:
                        raise
        raise ValueError("No response")

    async def search(self, payload):
        self.spec.input_schema.validate_input(payload)
        values = {"limit": 4, **payload}
        if not values["query"].strip():
            raise ValueError("Enter search terms")
        lang = values.get("language", "en").strip().lower()
        values["language"] = LANGUAGES.get(lang, lang)
        if not re.fullmatch("[a-z]{2}", values["language"]):
            raise ValueError("Use a two-letter language code")
        if "published_after" in values:
            since = values["published_after"]
            if date.fromisoformat(since).isoformat() != since:
                raise ValueError("Use a calendar date in YYYY-MM-DD format")
        try:
            async with asyncio.timeout(12):
                data = await self.fetch(project(self.config["params"], values))
            rows = at(data, self.config["items"])
            if not isinstance(rows, list):
                raise TypeError("Invalid source list")
            results = []
            for row in rows:
                item = {name: at(row, path) for name, path in self.config["fields"].items()}
                url = item["url"]
                title = clean(item["title"], 240)
                if not title or not isinstance(url, str) or len(url) > 768 or not url_key(url):
                    continue
                snippet = clean(item["snippet"], 320)
                if path := self.config.get("inverted_abstract"):
                    abstract = clean(words(at(row, path)), 320)
                    snippet = clean(f"{snippet} {abstract}", 320)
                results.append({"title": title, "url": url, "snippet": snippet})
                if len(results) == values["limit"]:
                    break
            if rows and not results:
                raise ValueError("Source mapping produced no valid records")
            return results
        except (OSError, httpx.HTTPError, ValueError, TypeError, RecursionError):
            raise ValueError("Search provider unavailable or invalid response") from None
