"""Submit a task through Relayna Gateway or a local SDK service and read its result."""

import argparse
import json
from pathlib import Path
import time
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen
from uuid import uuid4

TERMINAL = {"completed", "failed", "cancelled"}


def request(url, token, payload=None, timeout=10):
    data = json.dumps(payload).encode() if payload is not None else None
    call = Request(url, data=data)
    if data is not None:
        call.add_header("Content-Type", "application/json")
    if token:
        call.add_unredirected_header("Authorization", f"Bearer {token}")
    with urlopen(call, timeout=timeout) as response:
        return json.load(response)


def wait_for_result(base, task_id, token, timeout):
    deadline = time.monotonic() + timeout
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            response = request(f"{base}/status/{task_id}", token, timeout=min(10, remaining))
        except HTTPError as error:
            if error.code != 404:
                raise
        else:
            if response["event"]["status"] in TERMINAL:
                return response["event"]
        time.sleep(min(0.25, max(0, deadline - time.monotonic())))
    raise TimeoutError(f"Task {task_id} has no terminal result yet")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--gateway", help="Gateway proxy URL, such as http://127.0.0.1:18380")
    target.add_argument("--sdk", help="Local SDK URL, such as http://127.0.0.1:18379")
    parser.add_argument("--service", default="reference")
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--payload", required=True, help="Task payload as a JSON object")
    parser.add_argument("--timeout", type=float, default=60)
    args = parser.parse_args()
    if args.gateway and not args.key_file:
        parser.error("--gateway requires --key-file with a scoped task key")
    if args.sdk and args.key_file:
        parser.error("--key-file is for Gateway submissions")
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    try:
        payload = json.loads(args.payload)
    except json.JSONDecodeError as error:
        parser.error(f"Invalid --payload JSON at character {error.pos}")
    if not isinstance(payload, dict):
        parser.error("--payload must be a JSON object")

    token = args.key_file.read_text().strip() if args.key_file else None
    base = args.gateway.rstrip("/") + "/services/" + quote(args.service, safe="") if args.gateway else args.sdk.rstrip("/")
    task_id = f"example-{uuid4().hex}"
    result = request(f"{base}/tasks", token, {"task_id": task_id, "payload": payload})
    if result["task_id"] != task_id:
        raise RuntimeError("Task acceptance returned an unexpected ID")
    event = wait_for_result(base, task_id, token, args.timeout)
    history = request(f"{base}/history/{task_id}", token)
    print(json.dumps({"task_id": task_id, "event": event, "history_page": history}, indent=2))
    return 0 if event["status"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
