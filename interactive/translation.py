"""Paragraph scopes and stable translation boundaries."""

import re


def paragraphs(text):
    return re.split(r"\n[ \t]*\n(?:[ \t]*\n)*", text.replace("\r\n", "\n").strip())


def segments(text, overrides, glossary):
    """Keep short paragraphs intact and bound long upstream requests."""
    for number, paragraph in enumerate(paragraphs(text), 1):
        scope = overrides.get(str(number), {})
        separator = "\n\n" if number > 1 else ""
        if "literal" in scope:
            yield separator, scope["literal"], scope
            continue
        terms = glossary | scope.get("terms", {})
        while len(paragraph) > 800:
            # Prefer a sentence or word boundary. Unbroken strings still make progress.
            boundaries = [m for m in re.finditer(r"(?<=[.!?。！？])\s+", paragraph[:800]) if m.start() > 400]
            if not boundaries:
                boundaries = list(re.finditer(r"\s+", paragraph[:800]))
            end = boundaries[-1].start() if boundaries and boundaries[-1].start() > 400 else 800
            # A multi-word glossary entry must stay in a single segment.
            if terms:
                pattern = "|".join(map(re.escape, sorted(terms, key=len, reverse=True)))
                for match in re.finditer(pattern, paragraph[: end + 120], re.IGNORECASE):
                    if match.start() < end < match.end():
                        end = match.start()
                        break
            if paragraph[end - 1].isspace():
                end -= 1
            yield separator, paragraph[:end], scope
            separator = " " if paragraph[end].isspace() else ""
            paragraph = paragraph[end:].lstrip()
        if paragraph:
            yield separator, paragraph, scope
