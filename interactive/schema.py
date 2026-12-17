"""The service registration supplies the service ID. These describe its forms."""


def string(title, limit=120, **options):
    return {"type": "string", "title": title, "minLength": 1, "maxLength": limit, **options}


def form(properties, required):
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


def action(name, title, **fields):
    return {"name": name, "title": title, "input_schema": form(fields, list(fields))}


TONES = ["neutral", "formal", "casual"]
LANGUAGE = string("Target language", 46)  # Leave room for " (formal register)".
BULLETS = {"type": "integer", "title": "Bullets", "minimum": 1, "maximum": 20, "default": 3}


def conversation(service, *, streaming=False):
    editable = service in {"translate", "summarize"}
    return {
        "version": "1.0",
        "natural_language": editable,
        "strategy": {
            "translate": "incremental",
            "summarize": "live",
            "search": "reexecute",
            "filter": "postprocess",
        }[service],
        "streaming": service == "translate" or (service == "summarize" and streaming),
        "revisions": editable,
        "side_effects": "read_only",
        "output": "text" if editable else "sources",
    }


def descriptor(service):
    if service == "review":
        return {
            "version": "1.0",
            "title": "Review text",
            "description": "Release the original text only after explicit approval.",
            "input_schema": form({"text": string("Text", 20000)}, ["text"]),
            "actions": [action("approve", "Approve", approved={"type": "boolean", "title": "Approved"})],
        }
    if service == "filter":
        return {
            "version": "1.0",
            "title": "Filter sources",
            "description": "Remove duplicate URLs and optionally match a keyword.",
            "input_schema": form(
                {
                    "text": string("Sources (JSON array)", 20000),
                    "limit": {
                        "type": "integer",
                        "title": "Limit",
                        "minimum": 1,
                        "maximum": 10,
                        "default": 10,
                    },
                    "keyword": string("Keyword"),
                },
                ["text"],
            ),
            "actions": [],
        }
    fields = {
        "text": string("Text", 20000),
        "approval": {"type": "boolean", "title": "Require approval", "default": False},
    }
    required = ["text"]
    if service == "translate":
        title = "Translation"
        description = "Translate text and adjust language, terminology or tone."
        fields["language"] = LANGUAGE
        fields["ask"] = {"type": "boolean", "title": "Ask for clarification", "default": False}
        required.append("language")
        actions = [
            action("change_language", "Change language", language=LANGUAGE),
            action(
                "update_glossary",
                "Update glossary",
                source=string("Source"),
                replacement=string("Replacement"),
            ),
            action("change_tone", "Change tone", tone=string("Tone", enum=TONES)),
            action("answer", "Answer", answer=string("Answer")),
        ]
    elif service == "summarize":
        title = "Summary"
        description = "Summarize text as a list of bullets."
        fields["bullets"] = BULLETS
        actions = [action("set_length", "Set length", bullets=BULLETS)]
    else:
        raise ValueError("Unknown INTERACTIVE_SERVICE")

    return {
        "version": "1.0",
        "title": title,
        "description": description,
        "input_schema": form(fields, required),
        "actions": [
            *actions,
            action("message", "Ask or edit", text=string("Message", 4096)),
            action(
                "restore",
                "Restore snapshot",
                content_revision={"type": "integer", "title": "Content revision", "minimum": 1},
            ),
            action("approve", "Approve", approved={"type": "boolean", "title": "Approved"}),
            action("finish", "Finish"),
            action("pause", "Pause"),
            action("resume", "Resume"),
        ],
    }
