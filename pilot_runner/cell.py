"""Trusted Cell launcher. No caller credentials, supplied executable or custom environment."""

import json
import os
import subprocess
from uuid import uuid4


def verify(reply, task, attempt):
    if (reply.get("task_id"), reply.get("attempt_id")) != (task, attempt):
        raise ValueError("Unexpected attempt")
    if reply.get("status") != "completed" or reply.get("stage") != "completed":
        raise ValueError("Planner did not complete")
    for field in ("cell_id", "execution_id"):
        if not isinstance(reply.get(field), str) or not reply[field]:
            raise ValueError("Missing isolation evidence")
    audit = reply["inference"]
    events = [(e["decision"], e.get("status")) for e in audit["events"]]
    if audit.get("truncated") or events != [("allow", None), ("result", 200)]:
        raise ValueError("Expected exactly one successful inference")
    return {k: reply[k] for k in ("cell_id", "execution_id", "result")}


def launch(snapshot):
    task, attempt = uuid4().hex, uuid4().hex
    body = json.dumps(
        {"task_id": task, "attempt_id": attempt, "payload": snapshot}
    ).encode()
    read_fd, write_fd = os.pipe()
    try:
        # Closing the writer on process death also cancels the Cell attempt.
        result = subprocess.run(
            [
                "/run/relayna-cell/cell-task",
                "--image",
                "pilot-planner:local",
                "--inference",
                "--worker-fd",
                str(read_fd),
                "--timeout",
                "30",
            ],
            input=body,
            env={},
            pass_fds=(read_fd,),
            capture_output=True,
            timeout=40,
            check=True,
        )
        return verify(json.loads(result.stdout), task, attempt)
    finally:
        os.close(read_fd)
        os.close(write_fd)
