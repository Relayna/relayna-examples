"""Summarize a text task using only its supplied input."""

import json
import sys


def analyze(payload):
    text = payload.get("text") if isinstance(payload, dict) else None
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Provide a nonempty text field")
    return {"word_count": len(text.split()), "character_count": len(text)}


if __name__ == "__main__":
    json.dump(analyze(json.load(sys.stdin)), sys.stdout)
    sys.stdout.write("\n")
