"""Small, explicit task-local message grammar. Unknown requests never edit a draft."""

import re

from intelligence import technical_terms
from translation import paragraphs


def explain(state, scope, renderer):
    if state.payload.get("approval"):
        return "This revision is private until approval. Edits invalidate any previous approval question."
    if "language" not in state.payload:
        mode = "a model" if renderer.model or renderer.provider else "the first sentences in source order"
        return f"This summary uses {mode} with a target of {state.payload.get('bullets', 3)} bullets."
    local = state.overrides.get(scope, {})
    if "literal" in local:
        return f"Paragraph {scope} uses your exact replacement. Reset it to translate the source again."
    tone = local.get("tone", state.tone)
    target = state.payload["language"]
    terms = state.glossary | local.get("terms", {})
    source = paragraphs(state.payload["text"])[int(scope) - 1] if scope else state.payload["text"]
    details = [f"The target is {target} with {tone} tone."]
    if state.domain != "general":
        details.append(f"The source contains {state.domain} terminology.")
    if re.search(r"\bequity\b", source, re.I):
        if state.ambiguity == "equity" and state.meaning:
            details.append(f"You selected {state.meaning} for “equity”.")
        elif state.domain == "finance":
            details.append("In this financial context, “equity” usually means an ownership interest.")
        elif state.domain == "social policy":
            details.append("The social context suggests fairness for “equity”.")
        else:
            details.append("“Equity” could mean ownership or fairness. Specify the intended sense.")
    if state.ambiguity not in {None, "bank", "equity"} and state.meaning:
        details.append(f"You selected {state.meaning} for “{state.ambiguity}”.")
    if renderer.provider:
        details.append("The model receives the target language, tone, domain and clarification.")
    elif renderer.gateway:
        details.append("The translation service handles text outside protected terms.")
    else:
        details.append("The offline dictionary labels tone and leaves unknown words unchanged.")
    matches = [f"“{key}” → “{value}”" for key, value in terms.items() if key in source.lower()]
    if matches:
        details.append("Literal preferences take priority. " + ", ".join(matches[:5]) + ".")
    if re.search(r"\bbank\b", source, re.IGNORECASE) and "bank" not in terms:
        if state.meaning and state.ambiguity in {None, "bank"}:
            details.append(f"Your clarification selected {state.meaning} for “bank”.")
        elif not renderer.gateway and not renderer.provider:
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
        "suggest",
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

        if re.fullmatch(r"keep (?:the )?technical terms (?:in English|unchanged|untranslated)", clause, re.I):
            detected = technical_terms(source)
            if not detected or len(detected) > 20 or any(terms.get(k, v) != v for k, v in detected.items()):
                return None, {}, "Which technical terms should I keep? Please name up to 20."
            terms.update(detected)
            if len(terms) > 20:
                return unclear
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


ORDINALS = ("first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth")


def normalize_request(text, count):
    """Normalize references and synonyms only in instructions, never in literal data."""
    text = re.sub(r"^(?:(?:can|could|would) you (?:please )?|please )", "", text.strip(), flags=re.I)
    if re.search(r'["“”]|replace .+ with |use exact text |^(?:keep|use|prefer|translate) ', text, re.I):
        return text
    text = re.sub(
        r"\b(?:the )?(?:opening|introduction|intro)(?: paragraph)?\b", "paragraph 1", text, flags=re.I
    )
    text = re.sub(r"\b(?:the )?(?:last|final) paragraph\b", f"paragraph {count}", text, flags=re.I)
    text = re.sub(r"\b(?:the )?(\d+)(?:st|nd|rd|th) paragraph\b", r"paragraph \1", text, flags=re.I)
    for number, ordinal in enumerate(ORDINALS, 1):
        text = re.sub(
            rf"\b(?:the )?{ordinal} (paragraph|version|revision)\b", rf"\1 {number}", text, flags=re.I
        )
    text = re.sub(r"\bv(\d+)\b", r"version \1", text, flags=re.I)
    text = re.sub(r"^(?:give|make|set) (paragraph \d+) (?:a |an )?(?:more )?", r"make \1 ", text, flags=re.I)
    text = re.sub(
        r"\b(?:executive|board-ready|businesslike|corporate)(?: tone| style)?\b", "formal", text, flags=re.I
    )
    text = re.sub(
        r",? (?:but|and) (?:also )?(?:preserve|retain|keep) ([^.,!?]+?)(?:[.!?])?$",
        lambda m: (
            " and keep "
            + m[1]
            + ("" if re.search(r" (?:unchanged|untranslated|in English)$", m[1], re.I) else " unchanged")
        ),
        text,
        flags=re.I,
    )
    return text


def restoration(request, state):
    """Resolve a named historical paragraph, optionally followed by a wording question."""
    parts = re.split(r"(?:[.?!] +|,? and )(?=(?:explain |why |how ))", request, maxsplit=1)
    instruction = re.sub(
        r"[, .]*(?:and )?(?:keep everything else|(?:keep|leave) the rest (?:unchanged|as is)|"
        r"without (?:changing|touching) (?:anything else|the rest))$",
        "",
        parts[0],
    )
    match = re.fullmatch(
        r"(?:(?:restore|bring back|put back|revert|use|recover|return to) |i (?:preferred|liked) )"
        r"(?:the )?paragraph (\d{1,5}) (?:from|in|to|as in) (?:version|revision) (\d{1,9})"
        r"(?:[.,] (?:bring|put) (?:it|that) back)?",
        instruction,
    )
    if not match or (instruction.startswith("i ") and not instruction.endswith(" back")):
        return None
    scope, version = str(int(match[1])), int(match[2])
    if (
        state.payload.get("approval")
        or not state.draft
        or not 1 <= version <= state.content_revision
        or not 1 <= int(scope) <= len(paragraphs(state.payload["text"]))
    ):
        return None, {}, "Select a paragraph and an available public version."
    question = parts[1] if len(parts) == 2 else None
    reply = f"Restored paragraph {scope} from version {version}. Other paragraphs are unchanged."
    return "restore_paragraph", {"scope": scope, "content_revision": version, "question": question}, reply


def interpret(text, state, renderer):
    """Return an internal action, its validated arguments and the public response."""
    text = normalize_request(text, len(paragraphs(state.payload["text"])))
    translating = "language" in state.payload
    text = re.sub(r"^this is for (?:our |the )?board of directors[.,]\s*", "", text, flags=re.IGNORECASE)
    scope = None
    request = text.lower().rstrip(".?!")
    if request in {"finish", "approve", "cancel", "release", "finish it", "approve it"}:
        return None, {}, "Use the corresponding button to confirm this action."
    if translating:
        if restored := restoration(request, state):
            return restored
        if request in {"apply that to the next paragraph", "do the same for the next paragraph"}:
            prior = state.last_edit
            if not prior.get("scope"):
                return None, {}, "Make a paragraph preference first so I know which change to repeat."
            number = int(prior["scope"]) + 1
            blocks = paragraphs(state.payload["text"])
            if number > len(blocks) or "literal" in state.overrides.get(str(number), {}):
                return None, {}, "There is no next editable paragraph."
            if any(term not in blocks[number - 1].lower() for term in prior.get("terms", {})):
                return None, {}, "The next paragraph does not contain all those terms. Which should I use?"
            return "preferences", dict(prior, scope=str(number)), f"Repeated your edit on paragraph {number}."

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
        return "explain", {"scope": scope, "question": text}, explain(state, scope, renderer)
    if match := re.fullmatch(
        r"preview (?:a )?(?:more )?(formal|casual|neutral|professional)(?: version| tone)?", request
    ):
        tone = "formal" if match[1] == "professional" else match[1]
        return "preview", {"scope": scope, "tone": tone}, None
    if request in {"use the previous tone", "use my previous tone", "go back to the previous tone"}:
        if not scope and state.last_edit.get("tone"):
            scope = state.last_edit["scope"]
            source = paragraphs(state.payload["text"])[int(scope) - 1]
            where = f"paragraph {scope}"
        previous = state.previous_tones.get(scope or "document")
        if previous is None:
            return None, {}, f"There is no earlier tone for {where}."
        text = "make it " + previous
    if request in {
        "make it appropriate for the board",
        "make it board-ready",
        "make it suitable for the board",
        "make it appropriate for the board of directors",
        "make appropriate for the board",
    }:
        text = "make it formal"
    if not translating and (renderer.provider or not (renderer.gateway or renderer.image or renderer.model)):
        if re.fullmatch(r"make it (?:more )?(professional|formal|casual|neutral)", text, re.I):
            return preferences(text, source, scope, where)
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
        return (
            "suggest",
            {},
            "How many bullets would you like? Try “use 3 bullets” or ask how the summary works.",
        )

    if scope and request == "reset":
        return "reset_paragraph", {"scope": scope}, f"Removed the overrides for {where}."
    if scope and (match := re.fullmatch(r"(?:replace with|use exact text)\s+(.+)", text, re.IGNORECASE)):
        return "literal", {"scope": scope, "literal": match[1]}, f"Using your exact text for {where}."
    if "literal" in state.overrides.get(scope, {}):
        return None, {}, f"Reset {where} first. It has an exact replacement."
    if not scope and request in {"ask for clarification", "ask me", "clarify", "clarify bank"}:
        return "clarify", {}, "Choose an answer to the new question."
    return preferences(text, source, scope, where)
