"""Work on a draft only. The worker owns approval, feedback and completion."""

import asyncio
import hashlib
import json
import os
import re
import time
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

import httpx


def sentences(text):
    return [s for s in re.split(r"(?<=[.!?])\s+|(?<=[。！？])\s*", " ".join(text.split())) if s]


def summarize(text, bullets):
    return "\n".join("- " + sentence for sentence in sentences(text)[:bullets])


# Small deterministic vocabulary for the offline demo. Unknown words pass through.
WORDS = {
    "es": ("hola", "mundo", "banco", "orilla", "gracias", "río"),
    "fr": ("bonjour", "monde", "banque", "rive", "merci", "rivière"),
    "de": ("hallo", "Welt", "Bank", "Ufer", "danke", "Fluss"),
    "th": ("สวัสดี", "โลก", "ธนาคาร", "ริมฝั่ง", "ขอบคุณ", "แม่น้ำ"),
}
LANGUAGES = {"spanish": "es", "french": "fr", "german": "de", "thai": "th"}


def offline(text, language):
    code = LANGUAGES.get(language.lower(), language.lower())
    vocabulary = dict(
        zip(("hello", "world", "bank", "riverbank", "thanks", "river"), WORDS.get(code, ()), strict=False)
    )
    vocabulary["financial institution"] = vocabulary.get("bank", "financial institution")
    return re.sub(
        r"\b(?:financial institution|\w+)\b",
        lambda match: vocabulary.get(match[0].lower(), match[0]),
        text,
        flags=re.IGNORECASE,
    )


class RenderError(Exception):
    """A safe message for a terminal failure. Never include upstream response bodies."""


async def cell_summary(image, task_id, payload):
    attempt = uuid4().hex
    request = {"task_id": task_id, "attempt_id": attempt, "payload": payload}
    process = await asyncio.create_subprocess_exec(
        "/usr/local/bin/cell-task",
        "--image",
        image,
        "--socket",
        "/run/relayna-cell/api.sock",
        "--timeout",
        "60",
        env={},
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    exchange = asyncio.create_task(process.communicate(json.dumps(request, ensure_ascii=False).encode()))
    try:
        output, _ = await asyncio.wait_for(asyncio.shield(exchange), 100)
    except (asyncio.CancelledError, TimeoutError):
        # Give the launcher time to destroy the sandbox on cancellation.
        with suppress(ProcessLookupError):
            process.terminate()
        try:
            await asyncio.wait_for(asyncio.shield(exchange), 35)
        except TimeoutError:
            with suppress(ProcessLookupError):
                process.kill()
            await exchange
        raise
    response = json.loads(output)
    if (
        process.returncode
        or response.get("task_id") != task_id
        or response.get("attempt_id") != attempt
        or response.get("status") != "completed"
        or not response.get("cell_id")
    ):
        raise RenderError("Cell summary failed")
    text = response["result"]["text"]
    if not isinstance(text, str) or not text.strip():
        raise RenderError("Invalid Cell result")
    return text


class Renderer:
    def __init__(self, service):
        self.service = service
        self.image = os.getenv("INTERACTIVE_SUMMARY_CELL_IMAGE")
        self.steerable = os.getenv("TRANSLATION_STEERABLE") == "1"
        self.gateway = None

    async def __aenter__(self):
        key_file = os.getenv("TRANSLATION_KEY_FILE")
        if self.service == "translate" and key_file:
            token = Path(key_file).read_text().strip()
            if not token:
                raise ValueError("Empty translation key")
            url = os.getenv("GATEWAY_URL", "http://gateway:8080").rstrip("/")
            self.gateway = httpx.AsyncClient(
                base_url=url + "/services/translation-service/",
                headers={"Authorization": f"Bearer {token}"},
                timeout=5,
                follow_redirects=False,
                trust_env=False,
            )
        return self

    async def __aexit__(self, *exc):
        if self.gateway:
            await self.gateway.aclose()

    async def __call__(self, task_id, state):
        try:
            return await self.render(task_id, state)
        finally:
            # Submit the replacement first. Correctness never depends on cancellation.
            while state.superseded:
                child_id = state.superseded.pop()
                if self.gateway:
                    with suppress(httpx.HTTPError, TimeoutError):
                        async with asyncio.timeout(0.3):
                            await self.gateway.post(f"tasks/{child_id}/cancel")

    async def render(self, task_id, state):
        if not state.payload["text"].strip():
            raise RenderError("Provide text to process")
        if self.service == "summarize":
            payload = {"text": state.payload["text"], "bullets": state.payload.get("bullets", 3)}
            if self.image:
                return await cell_summary(self.image, task_id, payload)
            return summarize(**payload)

        language = state.payload["language"].strip()
        if not language:
            raise RenderError("Provide a target language")
        if self.gateway and state.tone != "neutral":
            language += f" ({state.tone} register)"
        text = state.payload["text"]
        # Keep replacements literal. Only untranslated fragments cross the Gateway.
        terms = state.glossary
        pattern = "|".join(map(re.escape, sorted(terms, key=len, reverse=True)))
        output = []
        # A steerable child has its own feedback window. Share one across the document.
        whole_text = self.gateway is not None and self.steerable and not terms
        for index, sentence in enumerate([text] if whole_text else sentences(text)):
            parts = re.split(f"({pattern})", sentence, flags=re.IGNORECASE) if terms else [sentence]
            for position, fragment in enumerate(parts):
                if position % 2:
                    parts[position] = terms[fragment.lower()]
                    continue
                if state.meaning:
                    fragment = re.sub(r"\bbank\b", state.meaning, fragment, flags=re.IGNORECASE)
                if self.gateway is None:
                    parts[position] = offline(fragment, language)
                elif whole_text or re.search(r"\w", fragment):
                    source = fragment if whole_text else fragment.strip()
                    translated = await self.segment(task_id, state, index, position, source, language)
                    if translated is None:
                        return None  # Checkpoint and defer instead of waiting on the child.
                    parts[position] = fragment.replace(source, translated, 1)
            output.append("".join(parts))
        prefix = "" if self.gateway else f"[{language}] "
        if not self.gateway and state.tone != "neutral":
            prefix += f"[{state.tone}] "
        result = prefix + " ".join(output)
        if len(result.encode()) > 256 * 1024:
            raise RenderError("Translation exceeds the demo output limit")
        return result

    async def segment(self, task_id, state, index, position, text, language):
        payload = {"text": text, "language_target": language}
        if self.steerable:
            payload["metadata"] = {"feedback": "on"}
        # Preserve existing default-mode checkpoints and isolate steerable children.
        key = hashlib.sha256(json.dumps(list(payload.values())).encode()).hexdigest()
        if key in state.cache:
            return state.cache[key]
        if key not in state.children:
            identity = f"{task_id}:{state.revision}:{index}:{position}:{key}"
            child_id = "segment-" + hashlib.sha256(identity.encode()).hexdigest()
            state.children[key] = {"id": child_id, "started": time.time(), "phase": "submit"}
        child = state.children[key]
        if time.time() - child["started"] > 180:
            raise RenderError("Translation timed out")
        try:
            if child["phase"] == "submit":
                # A timeout may hide a durable receipt. Look up this ID before retrying.
                child["phase"] = "uncertain"
                response = await self.gateway.post("tasks", json={"task_id": child["id"], "payload": payload})
                response.raise_for_status()
                if response.json()["task_id"] != child["id"]:
                    raise RenderError("Translation task ID mismatch")
                child["phase"] = "accepted"
                return None
            response = await self.gateway.get(f"status/{child['id']}")
            if response.status_code == 404:
                if child["phase"] == "uncertain":
                    child["phase"] = "submit"
                return None
            response.raise_for_status()
            body = response.json()
            event = body["event"]
            if any(obj.get("task_id", child["id"]) != child["id"] for obj in (body, event)):
                raise RenderError("Translation status ID mismatch")
            if event["status"] in {"failed", "cancelled"}:
                raise RenderError("Translation failed")
            if event["status"] != "completed":
                return None
            result = event["result"]["translated_text"]
            if not isinstance(result, str) or not result.strip():
                raise RenderError("Invalid translation result")
            state.cache[key] = result
            del state.children[key]
            return result
        except httpx.TransportError:
            return None
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code >= 500 or exc.response.status_code == 429:
                return None
            raise RenderError("Translation request rejected") from None
