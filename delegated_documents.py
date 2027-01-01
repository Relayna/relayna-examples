"""Discover document operations and approve one exact call as a synthetic user."""

import argparse
import json
import os
from pathlib import Path
import sys
from uuid import uuid4

import httpx
from relayna.delegation import DelegatedMethodsClient, Grant


def submit(client, approval, document_id, state):
    method_id, separator, revision = approval.partition("@")
    if not separator or not revision:
        raise ValueError("Expected an exact method and revision")
    method = client.describe(method_id)
    if method.revision != revision:
        raise ValueError("Revision changed")
    payload = {"document_id": document_id}
    operation_id = uuid4().hex
    task_id = f"{method.service}~{operation_id}" if method.execution == "async" else None
    # Reserve the operation before asking for consent to be recorded. Never
    # overwrite an earlier handle or automatically resubmit an uncertain call.
    with open(state, "x", opener=lambda path, flags: os.open(path, flags, 0o600)) as output:
        grant = client.grant(
            method, payload, consent=True, operation_id=operation_id, task_id=task_id, expires_in=600
        )
        output.write(grant.model_dump_json())
        output.flush()
        os.fsync(output.fileno())
    response = client.invoke(grant, payload)
    if task_id is None:
        client.check(grant, stage="deliver")
    return response


def status_report(grant, event):
    report = {"task_id": grant.task_id, "status": event["status"]}
    if event["status"] == "completed":
        meta = event.get("meta")
        cell = meta.get("cell") if isinstance(meta, dict) else None
        if not isinstance(cell, dict) or not all(
            isinstance(cell.get(name), str) and cell[name] for name in ("cell_id", "execution_id")
        ):
            raise ValueError("Missing Cell execution evidence")
        report.update(cell_id=cell["cell_id"], execution_id=cell["execution_id"], result=event["result"])
    return report


def read_status(client, grant):
    report = status_report(grant, client.status(grant)["event"])
    client.check(grant, stage="deliver")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gateway", required=True)
    parser.add_argument("--app-key-file", type=Path, required=True)
    parser.add_argument("--obo-file", type=Path, required=True, help="Current user OBO token file")
    parser.add_argument("--state", type=Path, help="Private file for one operation")
    parser.add_argument("--document-id", choices=("doc-7", "doc-8"))
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--list", action="store_true")
    action.add_argument("--approve", metavar="METHOD@REVISION", help="Consent to one lookup or summary")
    action.add_argument("--status", action="store_true")
    action.add_argument("--revoke", action="store_true")
    args = parser.parse_args()
    if not args.list and not args.state:
        parser.error("Each operation requires --state")
    if (args.approve is not None) != bool(args.document_id):
        parser.error("Supply --document-id with --approve only")

    try:
        with DelegatedMethodsClient(
            args.gateway,
            api_key=args.app_key_file.read_text().strip(),
            token_supplier=lambda: args.obo_file.read_text().strip(),
        ) as client:
            if args.list:
                result = client.list_methods().model_dump(mode="json", exclude_none=True)
            elif args.approve is not None:
                result = submit(client, args.approve, args.document_id, args.state)
            else:
                grant = Grant.model_validate_json(args.state.read_bytes())
                if args.revoke:
                    result = {"revoked": client.revoke(grant)}
                else:
                    result = read_status(client, grant)
    except FileExistsError:
        print("Operation file already exists. Check the original operation.", file=sys.stderr)
        return 1
    except (OSError, ValueError, httpx.HTTPError):
        print(
            "Request failed. Keep the operation file and check the original task before retrying.",
            file=sys.stderr,
        )
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
