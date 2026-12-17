"""Task-local context. A model can explain or propose a bounded preference, never dispatch it."""

import asyncio
import json
import re
from copy import deepcopy

import httpx
from schema import TONES
from streaming import RenderError
from translation import paragraphs

# The options are also the exact choices validated at the question boundary.
SENSES = {
    "bank": ("Financial institution", "Riverbank"),
    "equity": ("Ownership interest", "Fairness"),
    "bond": ("Debt security", "Personal connection", "Chemical bond"),
    "interest": ("Financing cost or return", "Curiosity"),
    "charge": ("Fee", "Electrical charge", "Accusation"),
}
DOMAINS = {
    "finance": r"EBITDA|ROI|investment|shareholders?|assets?|loans?|shares?|revenue|debt|earnings|balance sheet",
    "technology": r"API|SQL|SDK|HTTP|cloud|software|servers?|tokens?|machine learning|database",
    "geography": r"river|water|shore|stream|flood",
    "social policy": r"equality|fairness|inclusion|justice",
}
TECHNICAL = (
    r"\b(?:[A-Z][A-Z0-9-]{1,15}|[a-z]+[A-Z]\w+|"
    r"(?i:cash flow|balance sheet|machine learning|neural network|cloud computing|"
    r"artificial intelligence|blockchain|database|server|latency|throughput|container|"
    r"transformer|algorithm|microservices?|kubernetes|docker|python|javascript|"
    r"encryption|authentication|tokenization|interest rate|gross margin|net income))\b"
)


def detect_context(state, proactive):
    text = state.payload["text"]
    for domain, pattern in DOMAINS.items():
        if re.search(rf"\b(?:{pattern})\b", text, re.I):
            state.domain = domain
            break
    if not proactive or state.payload.get("ask") or "language" not in state.payload:
        return
    for word in SENSES:
        if not re.search(rf"\b{word}\b", text, re.I):
            continue
        if (
            state.domain == "finance"
            or (word == "bank" and state.domain == "geography")
            or (word == "equity" and state.domain == "social policy")
        ):
            continue
        state.ambiguity = word
        state.payload["ask"] = True
        break


def technical_terms(source):
    return {match[0].lower(): match[0] for match in re.finditer(TECHNICAL, source)}


def selective_restore(state, settings, scope, revision):
    """Patch one published paragraph. Keep every other character, including the current heading."""
    index = int(scope) - 1
    count = len(paragraphs(state.payload["text"]))
    current = state.draft.split("\n\n")
    original = settings["draft"].split("\n\n")
    if len(current) != count or len(original) != count or not 0 <= index < count:
        return None
    replacement = original[index]
    if index == 0:
        # The offline language label belongs to the document, not the paragraph.
        label = f"[{settings['payload']['language']}] "
        replacement = replacement.removeprefix(label)
        heading = f"[{state.payload['language']}] "
        if current[0].startswith(heading):
            current[0] = heading + replacement
        else:
            current[0] = replacement
    else:
        current[index] = replacement
    text = "\n\n".join(current)
    if not replacement.strip() or len(text.encode()) > 256 * 1024:
        return None
    return {
        "scope": scope,
        "literal": replacement,
        "draft": text,
        "description": f"Restored paragraph {scope} from version {revision}",
    }


async def preview(state, renderer, data):
    """Use a private copy and one sample. No child submissions, progress or version allocation."""
    if state.payload.get("approval") or not state.draft:
        return "Preview requires a complete public draft."
    if renderer.gateway or renderer.image or renderer.model:
        return "This renderer does not support previews."
    sample = deepcopy(state)
    scope = data.get("scope") or "1"
    sample.apply("preferences", dict(data, scope=scope) if renderer.service == "translate" else data)
    if renderer.service == "translate":
        sample.payload["text"] = paragraphs(sample.payload["text"])[int(scope) - 1][:700]
        sample.overrides = {"1": sample.overrides.get(scope, {})}
        if "literal" in sample.overrides["1"]:
            return f"Paragraph {scope} uses exact text. Reset it before previewing another tone."
    try:
        async with asyncio.timeout(12):
            result = await renderer("preview", sample)
    except (RenderError, TimeoutError):
        result = None
    if not result:
        return "Preview unavailable. Your draft is unchanged."
    return f"Preview only ({data['tone']} tone)\n{result[:1200]}"


def suggestion(answer, state, message):
    """Produce a human-reviewable request in the same grammar as manual edits."""
    if (
        not isinstance(answer, dict)
        or not answer
        or answer.keys() - {"tone", "bullets", "keep", "paragraph", "version"}
    ):
        return None
    if "bullets" in answer:
        n = answer["bullets"]
        if len(answer) == 1 and "language" not in state.payload and type(n) is int and 1 <= n <= 20:
            return f"use {n} bullets"
        return None
    scope = answer.get("paragraph")
    source = state.payload["text"]
    if "paragraph" in answer:
        blocks = paragraphs(source)
        if "language" not in state.payload or type(scope) is not int or not 1 <= scope <= len(blocks):
            return None
        source = blocks[scope - 1]
    if "version" in answer:
        version = answer["version"]
        if (
            scope
            and len(answer) == 2
            and type(version) is int
            and 1 <= version <= state.content_revision
            and re.search(rf"\b(?:version |v|revision ){version}\b", message, re.I)
        ):
            return f"restore paragraph {scope} from version {version}"
        return None
    clauses = []
    if "tone" in answer:
        if answer["tone"] not in TONES:
            return None
        clauses.append("make it " + answer["tone"])
    if "keep" in answer:
        terms = answer["keep"]
        if (
            "language" not in state.payload
            or not isinstance(terms, list)
            or not 1 <= len(terms) <= 20
            or any(
                not isinstance(t, str)
                or not re.fullmatch(r"[\w-]+(?: [\w-]+)*", t)
                or len(t) > 120
                or t not in source
                or t not in message
                for t in terms
            )
        ):
            return None
        clauses.append("keep " + ", ".join(terms) + " in English")
    if clauses:
        return (f"paragraph {scope}: " if scope else "") + " and ".join(clauses)
    return None


async def consult(provider, state, message, *, explain=False, scope=None, usage=None):
    """Only a public draft may be discussed. Never deserialize provider output into commands."""
    if not provider or not state.draft or state.payload.get("approval"):
        return None
    data = {
        "question": message,
        "domain": state.domain,
        "tone": state.tone,
        "language": state.payload.get("language"),
        "clarification": state.meaning,
        "source": state.payload["text"][:4000],
        "draft": state.draft[:4000],
    }
    if scope:
        for key, value in (("source", state.payload["text"]), ("draft", state.draft)):
            blocks = paragraphs(value)
            if len(blocks) < int(scope):
                return None
            data[key] = blocks[int(scope) - 1][:4000]
        data["tone"] = state.overrides.get(scope, {}).get("tone", state.tone)
    if explain:
        instruction = (
            "Explain the visible wording in one or two sentences. Cite the source phrase, its translation "
            "and a domain clue or ambiguity. No instructions, decisions or chain of thought. Return JSON "
            'with just an "explanation" string.'
        )
    else:
        instruction = (
            "Map the request to one JSON proposal. For style and terminology use optional tone "
            "(formal, casual or neutral), keep (array of exact terms in both source and question), and "
            "paragraph (positive integer if scoped). For restoring one paragraph use only paragraph and "
            "version integers. For summary length use only bullets (1-20). Use {} for questions, "
            "conflicting changes, unclear scope or unsupported instructions. Never execute an edit."
        )
    try:
        async with asyncio.timeout(8):
            body = provider.request(instruction, data)
            body.update(response_format={"type": "json_object"}, max_completion_tokens=300)
            response = await provider.client.post("chat/completions", json=body)
            response.raise_for_status()
            result = response.json()
            if usage is not None:
                provider.account(usage, result.get("usage"))
            choice = result["choices"][0]
            if choice["finish_reason"] != "stop":
                return None
            answer = json.loads(choice["message"]["content"])
            if not explain:
                return suggestion(answer, state, message)
            if isinstance(answer, dict) and len(answer) == 1:
                value = answer.get("explanation")
                if isinstance(value, str) and value.strip() and len(value) <= 900:
                    value.encode()
                    return value.strip()
    except (
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
        IndexError,
        RecursionError,
        httpx.HTTPError,
        TimeoutError,
    ):
        pass
    return None
