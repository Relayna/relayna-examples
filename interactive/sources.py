"""Source lists shared by search, local filtering and the Cell boundary."""

import json
import re
from urllib.parse import unquote_plus, urlsplit


def url_key(url):
    # Reject ambiguous input before urlsplit can silently strip controls.
    if re.search(r'[\s\x00-\x1f\x7f\\<>"^`{|}]|%(?![0-9a-fA-F]{2})', url):
        return None
    try:
        parts = urlsplit(url)
        host = parts.hostname
        if parts.scheme not in ("http", "https") or not host or parts.username is not None:
            return None
        # urlsplit checks bracketed IPv6 literals but accepts arbitrary DNS labels.
        if not parts.netloc.startswith("["):
            domain = host.encode("idna").removesuffix(b".")
            if len(domain) > 253 or not all(
                re.fullmatch(rb"[a-zA-Z0-9](?:[a-zA-Z0-9-]*[a-zA-Z0-9])?", label)
                for label in domain.split(b".")
            ):
                return None
        # Accessing port checks its syntax and range. Keep explicit ports distinct.
        port = parts.port
    except ValueError:
        return None

    # Preserve order, repeated keys and the encoding of non-tracking parameters.
    query = tuple(
        field
        for field in parts.query.split("&")
        if field and not unquote_plus(field.partition("=")[0]).casefold().startswith("utm_")
    )
    return parts.scheme.lower(), host.lower(), port, parts.path, query


def records(sources):
    if not isinstance(sources, list):
        raise TypeError
    for item in sources:
        if not isinstance(item, dict) or item.keys() != {"title", "url", "snippet"}:
            raise ValueError
        if not all(isinstance(value, str) for value in item.values()):
            raise ValueError
        yield item, url_key(item["url"])


def filter_sources(text, limit, keyword=""):
    seen = set()
    matches = []
    keyword = keyword.casefold()
    for item, key in records(json.loads(text)):
        if key is None or key in seen:
            continue
        seen.add(key)
        if keyword in item["title"].casefold() or keyword in item["snippet"].casefold():
            matches.append(item)
    return matches[:limit]


def encode_sources(sources, limit):
    if any(key is None for _, key in records(sources)) or len(sources) > limit:
        raise ValueError
    return json.dumps(sources, ensure_ascii=False, separators=(",", ":"))
