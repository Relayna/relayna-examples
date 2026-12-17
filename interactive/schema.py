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


def descriptor(service):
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
        description = "Extract the first sentences as a list of bullets."
        fields["bullets"] = BULLETS
        actions = [action("set_length", "Set length", bullets=BULLETS)]
    else:
        raise ValueError("INTERACTIVE_SERVICE must be translate or summarize")

    return {
        "version": "1.0",
        "title": title,
        "description": description,
        "input_schema": form(fields, required),
        "actions": [
            *actions,
            action("approve", "Approve", approved={"type": "boolean", "title": "Approved"}),
            action("finish", "Finish"),
            action("pause", "Pause"),
            action("resume", "Resume"),
        ],
    }
