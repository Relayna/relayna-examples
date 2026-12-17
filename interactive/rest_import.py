"""Generate an operator review candidate from a local OpenAPI 3 JSON document. No HTTP or registration."""

import argparse
import json
from pathlib import Path

from rest_adapter import NAME, PATH, RESERVED
from schema import form


def candidate(document, operation_id, result):
    if not str(document.get("openapi", "")).startswith("3.") or not PATH.fullmatch(result):
        raise ValueError("Expected OpenAPI 3 and an explicit response projection")
    matches = [
        (path, item, method.upper(), op)
        for path, item in document["paths"].items()
        for method, op in item.items()
        if method in ("get", "post", "put", "patch", "delete") and op.get("operationId") == operation_id
    ]
    if len(matches) != 1:
        raise ValueError("Choose one operationId")
    path, item, method, op = matches[0]
    if "{" in path or "}" in path or not path.startswith("/") or "$ref" in item:
        raise ValueError("Only literal paths are supported")
    params, body, fields, required = {}, {}, {}, []

    def add(mapping, name, prop, needed):
        if not NAME.fullmatch(name) or name in RESERVED or name in fields:
            raise ValueError("Invalid, reserved or duplicate parameter name")
        if prop.get("type") not in ("integer", "string", "boolean") or set(prop) - {
            "type",
            "title",
            "description",
            "enum",
            "default",
            "minimum",
            "maximum",
            "minLength",
            "maxLength",
        }:
            raise ValueError("Review unsupported schema constraints manually")
        fields[name] = prop
        mapping[name] = name
        if needed:
            required.append(name)

    for arg in item.get("parameters", []) + op.get("parameters", []):
        if arg.get("in") != "query" or "$ref" in arg:
            raise ValueError("Only inline query parameters are supported")
        add(params, arg["name"], arg["schema"], arg.get("required", False))
    if "requestBody" in op:
        schema = op["requestBody"].get("content", {}).get("application/json", {}).get("schema", {})
        if (
            schema.get("type") != "object"
            or not schema.get("properties")
            or set(schema)
            - {"type", "properties", "required", "additionalProperties", "description", "title"}
            or set(schema.get("required", [])) - schema["properties"].keys()
        ):
            raise ValueError("Expected an inline JSON object")
        for key, prop in schema["properties"].items():
            add(body, key, prop, key in schema.get("required", []))
    # Deliberately invalid until the operator explicitly chooses a destination and side-effect policy.
    return {
        "title": op.get("summary") or operation_id,
        "description": op.get("description") or operation_id,
        "method": method,
        "endpoint": path,
        "side_effects": "review_required",
        "params": params,
        "body": body,
        "input_schema": form(fields, required),
        "result": result,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("document", type=Path)
    parser.add_argument("operation_id")
    parser.add_argument("result")
    args = parser.parse_args()
    print(
        json.dumps(candidate(json.loads(args.document.read_text()), args.operation_id, args.result), indent=2)
    )
