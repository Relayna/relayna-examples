"""Small, explicit task-local message grammar. Unknown requests never edit a draft."""

import re

from translation import paragraphs


def explain(state, scope, renderer):
    if "language" not in state.payload:
        mode = "a model" if renderer.model else "the first sentences in source order"
        return f"This summary uses {mode} with a target of {state.payload.get('bullets', 3)} bullets."
    local = state.overrides.get(scope, {})
    if "literal" in local:
        return f"Paragraph {scope} uses your exact replacement. Reset it to translate the source again."
    tone = local.get("tone", state.tone)
    target = state.payload["language"]
    terms = state.glossary | local.get("terms", {})
    source = paragraphs(state.payload["text"])[int(scope) - 1] if scope else state.payload["text"]
    details = [f"The target is {target} with {tone} tone."]
    if renderer.gateway:
        details.append("The translation service handles text outside protected terms.")
    else:
        details.append("The offline dictionary labels tone and leaves unknown words unchanged.")
    matches = [f"“{key}” → “{value}”" for key, value in terms.items() if key in source.lower()]
    if matches and not state.payload.get("approval"):
        details.append("Literal preferences take priority. " + ", ".join(matches[:5]) + ".")
    if re.search(r"\bbank\b", source, re.IGNORECASE) and "bank" not in terms:
        if state.meaning:
            details.append(f"Your clarification selected {state.meaning} for “bank”.")
        elif not renderer.gateway:
            details.append("The dictionary defaults to a financial bank. Ask for clarification to change it.")
    if not scope and state.overrides:
        details.append("Paragraph overrides take precedence. Ask about a specific paragraph for details.")
    return " ".join(details)


def preferences(text, source, scope, where):
    """Parse the entire request before changing any settings. One scope per message."""
    text = text.replace("“", '"').replace("”", '"')
    clauses = re.split(
        r",?\s+and\s+(?=(?:keep|make|use|prefer|translate|change|switch|set)\b)",
        text.rstrip(".!"),
        flags=re.IGNORECASE,
    )
    options = {"scope": scope}
    terms = {}
    unclear = (
        None,
        {},
        f"Which changes should apply to {where}? Try “make it formal and keep EBITDA in English”.",
    )
    if len(clauses) > 8:
        return unclear
    for clause in clauses:
        match = re.fullmatch(
            r"(?:translate (?:it )?(?:into|to)|change (?:the )?language to|switch to) ([a-z-]{2,46})",
            clause,
            re.IGNORECASE,
        )
        if match:
            if scope or "language" in options:
                return None, {}, "Choose one target language for the whole document."
            options["language"] = match[1].capitalize()
            continue
        match = re.fullmatch(
            r"(?:(?:make(?: it| this| the translation)?|use|i prefer|set (?:the )?tone to) )?"
            r"(?:a )?(?:more )?(formal|professional|casual|neutral)(?: tone)?",
            clause,
            re.IGNORECASE,
        )
        if match:
            if "tone" in options:
                return None, {}, f"Which single tone should I use for {where}?"
            tone = match[1].lower()
            options["tone"] = "formal" if tone == "professional" else tone
            continue

        match = re.fullmatch(r"keep (.+) (?:in English|unchanged|untranslated)", clause, re.IGNORECASE)
        if match:
            names = re.split(r",\s*(?:and\s+)?|\s+and\s+", match[1], flags=re.IGNORECASE)
            pairs = []
            for name in names:
                if len(name) >= 2 and name.startswith('"') and name.endswith('"'):
                    name = name[1:-1]
                if not re.fullmatch(r'[^"\n]{1,120}', name):
                    return unclear
                pairs.append((name, name))
        elif (
            match := re.fullmatch(
                r'(?:use|prefer|i prefer) "([^"]{1,120})" (?:for|instead of) "([^"]{1,120})"',
                clause,
                re.IGNORECASE,
            )
        ) or (
            match := re.fullmatch(
                r"(?:use|prefer|i prefer) ([\w-]{1,120}) (?:for|instead of) ([\w-]{1,120})",
                clause,
                re.IGNORECASE,
            )
        ):
            pairs = [(match[2], match[1])]
        elif match := re.fullmatch(
            r'(?:translate|render) "([^"]{1,120})" as "([^"]{1,120})"', clause, re.IGNORECASE
        ):
            pairs = [(match[1], match[2])]
        else:
            return unclear

        for term, replacement in pairs:
            key = term.lower()
            if not term.strip() or not replacement.strip() or key not in source.lower():
                return None, {}, f"Which source terms in {where} should I use? I could not match all of them."
            if key in terms and terms[key] != replacement:
                return None, {}, f"Which replacement should I use for the repeated term in {where}?"
            terms[key] = replacement
            if len(terms) > 20:
                return None, {}, "Please give at most 20 source terms at a time."
    if terms:
        options["terms"] = terms
    changes = []
    if "language" in options:
        changes.append("target language")
    if "tone" in options:
        changes.append(options["tone"] + " tone")
    if terms:
        changes.append(f"{len(terms)} glossary " + ("entry" if len(terms) == 1 else "entries"))
    return "preferences", options, f"Applied {', '.join(changes)} to {where}."


def interpret(text, state, renderer):
    """Return an internal action, its validated arguments and the public response."""
    text = re.sub(r"^please\s+", "", text.strip(), flags=re.IGNORECASE)
    translating = "language" in state.payload
    text = re.sub(r"^this is for (?:our |the )?board of directors[.,]\s*", "", text, flags=re.IGNORECASE)
    scope = None
    match = re.fullmatch(r"(?:in |for )?paragraph (\d{1,5})[:,]?\s+(.+)", text, re.IGNORECASE)
    if match and translating:
        scope, text = str(int(match[1])), match[2]
    elif translating and (
        match := re.fullmatch(r"(.+?) (?:in|for) paragraph (\d{1,5})(?: only)?[.?!]?", text, re.IGNORECASE)
    ):
        text, scope = match[1], str(int(match[2]))
    elif translating and (
        match := re.fullmatch(r"(make|explain|reset|replace) paragraph (\d{1,5})(.*)", text, re.IGNORECASE)
    ):
        scope, text = str(int(match[2])), (match[1] + match[3]).strip()

    source = state.payload["text"]
    where = "the document"
    if scope:
        blocks = paragraphs(source)
        if not 1 <= int(scope) <= len(blocks):
            return (
                None,
                {},
                f"Which paragraph? This document has {len(blocks)}. Count from 1, using blank lines.",
            )
        source = blocks[int(scope) - 1]
        where = f"paragraph {scope}"
    request = text.lower().rstrip(".?!")
    if re.match(r"^(why|explain|what|how|which)\b", request):
        return None, {}, explain(state, scope, renderer)
    if not scope and (request in {"undo", "undo last change", "undo that"} or request.startswith("restore")):
        target = state.parent_content_revision
        if request.startswith("restore"):
            match = re.fullmatch(r"restore (?:revision |version )?(\d{1,9})", request)
            target = int(match[1]) if match else None
        if state.payload.get("approval") or not state.draft or not target or target > state.content_revision:
            return None, {}, "Choose an available published revision while a complete draft is visible."
        return "restore", {"content_revision": target}, f"Restored content revision {target} as a new draft."
    if not translating:
        match = re.fullmatch(
            r"(?:(?:make it|summarize in|use|change to|set length to) )?(\d{1,2}) bullets?", request
        )
        if match and 1 <= int(match[1]) <= 20:
            return "set_length", {"bullets": int(match[1])}, f"Requested {int(match[1])} bullets."
        return None, {}, "How many bullets would you like? Try “use 3 bullets” or ask how the summary works."

    if scope and request == "reset":
        return "reset_paragraph", {"scope": scope}, f"Removed the overrides for {where}."
    if scope and (match := re.fullmatch(r"(?:replace with|use exact text)\s+(.+)", text, re.IGNORECASE)):
        return "literal", {"scope": scope, "literal": match[1]}, f"Using your exact text for {where}."
    if "literal" in state.overrides.get(scope, {}):
        return None, {}, f"Reset {where} first. It has an exact replacement."
    if not scope and request in {"ask for clarification", "ask me", "clarify", "clarify bank"}:
        return "clarify", {}, "Choose an answer to the new question."
    return preferences(text, source, scope, where)
