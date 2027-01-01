"""Exercise an approved, delayed pair of synthetic document calls across caller restarts."""

import argparse
from contextlib import closing
from hashlib import sha256
from importlib import import_module
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
from uuid import uuid4

import httpx
from relayna.delegation import DelegatedMethodsClient, Grant

from delegated_documents import status_report

PAYLOAD = {"document_id": "doc-7"}
READ = "demo.document.metadata@1"
SUMMARY = "demo.document.summary@3"
SCHEMA = """
CREATE TABLE schedule (
    due REAL NOT NULL, lookup TEXT NOT NULL, summary TEXT NOT NULL,
    phase TEXT NOT NULL
);
CREATE TABLE inbox (task TEXT PRIMARY KEY, fingerprint TEXT NOT NULL);
"""


class ScenarioError(Exception):
    """Only fixed diagnostic messages can reach stderr."""


def require(condition, message):
    if not condition:
        raise ScenarioError(message)


def approve(client, db, args):
    page = client.list_methods()
    catalog = {f"{item.id}@{item.revision}": item for item in page.items}
    read = catalog.get(args.read)
    summary = catalog.get(args.summary)
    require(read and read.can_invoke and summary and summary.agent_bearing, "Selection unavailable")
    run = str(uuid4())
    task = f"{summary.service}~{run}"
    lookup = client.grant(read, PAYLOAD, consent=True, operation_id=run + "-read", expires_in=1800)
    agent = client.grant(
        summary, PAYLOAD, consent=True, operation_id=run + "-summary", task_id=task, expires_in=1800
    )
    due = time.time() + args.delay
    with db:
        db.execute(
            "INSERT INTO schedule VALUES (?, ?, ?, 'waiting')",
            (due, lookup.model_dump_json(), agent.model_dump_json()),
        )
    return {"status": "scheduled", "task_id": task, "due": due}


def load(db):
    row = db.execute("SELECT lookup, summary, due, phase FROM schedule").fetchone()
    require(row, "No approved schedule")
    read, agent = (Grant.model_validate_json(value) for value in row[:2])
    run = read.operation_id.removesuffix("-read")
    require(
        read.operation_id == run + "-read"
        and agent.operation_id == run + "-summary"
        and read.origin == agent.origin
        and read.input_digest == agent.input_digest
        and f"{read.method.id}@{read.method.revision}" == READ
        and f"{agent.method.id}@{agent.method.revision}" == SUMMARY
        and read.method.can_invoke
        and agent.method.agent_bearing
        and agent.task_id == f"{agent.method.service}~{run}",
        "Invalid grant pair",
    )
    return read, agent, row[2], row[3]


def wake(client, db, read, agent, due):
    # Claim before any invocation. A lost receipt must never cause a second POST.
    with db:
        claimed = db.execute(
            "UPDATE schedule SET phase='claimed' "
            "WHERE phase='waiting' AND due=? AND due<=? AND lookup=? AND summary=?",
            (due, time.time(), read.model_dump_json(), agent.model_dump_json()),
        )
        require(claimed.rowcount == 1, "Not due or already claimed")
    client.check(read, stage="execute")
    response = client.invoke(read, PAYLOAD)
    client.check(read, stage="deliver")
    require(response == {"title": "Lunar garden"}, "Unexpected title")
    client.check(agent, stage="execute")
    client.invoke(agent, PAYLOAD)
    with db:
        db.execute("UPDATE schedule SET phase='submitted'")
    return {"status": "submitted", "task_id": agent.task_id, "title_verified": True}


def wait_for(client, agent, target, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            event = client.status(agent)["event"]
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 404:
                raise
        else:
            if event["status"] == target:
                return event
            require(event["status"] not in ("failed", "cancelled", "completed"), "Unexpected terminal status")
        time.sleep(1)
    raise ScenarioError("Status timeout. Inspect the same task without submitting again")


def verify_history(client, agent, terminal, require_reclaim):
    events = client.history(agent)["events"]
    require(events and events[-1] == terminal, "History and status disagree")
    phases = [event["status"] for event in events]
    require(phases.count("completed") == 1 and phases.count("processing") == 1, "Unexpected execution count")
    require("checkpointed" in phases and "scheduled" in phases, "Missing scheduled work or checkpoint")
    checkpoint = phases.index("checkpointed")
    processing = phases.index("processing")
    require(phases.index("scheduled") < checkpoint < processing, "Unexpected execution order")
    before, after = events[checkpoint].get("attempt_id"), events[processing].get("attempt_id")
    require(before and after and after == terminal.get("attempt_id"), "Missing or inconsistent attempts")
    require(not require_reclaim or before != after, "Checkpoint was not reclaimed")
    tail = client.history(agent, after=events[0]["event_id"])["events"]
    require(tail == events[1:], "Replay cursor was not exclusive")
    gap = client.replay(agent, after="unknown-cursor")
    require(gap.gap and gap.latest["event"] == terminal and gap.events == events, "Gap recovery failed")
    return before != after


def check_delivery(client, read, agent):
    for grant in (read, agent):
        client.check(grant, stage="deliver")


def inbox(client, db, read, agent):
    check_delivery(client, read, agent)
    count = db.execute("SELECT count(*) FROM inbox WHERE task=?", (agent.task_id,)).fetchone()[0]
    return {"task_id": agent.task_id, "receipts": count}


def deliver(client, db, read, agent, fingerprint):
    check_delivery(client, read, agent)
    with db:
        added = db.execute("INSERT OR IGNORE INTO inbox VALUES (?,?)", (agent.task_id, fingerprint))
        rows = db.execute("SELECT task, fingerprint FROM inbox").fetchall()
        require(rows == [(agent.task_id, fingerprint)], "Receipt conflict")
        return bool(added.rowcount)


def finish(client, db, read, agent, args):
    event = wait_for(client, agent, "completed", args.timeout)
    report = status_report(agent, event)
    reclaimed = verify_history(client, agent, event, args.require_reclaim)
    text = report["result"]["text"]
    require(text.strip(), "Empty summary")
    fingerprint = sha256(text.encode()).hexdigest()
    added = deliver(client, db, read, agent, fingerprint)
    require(not deliver(client, db, read, agent, fingerprint), "Duplicate delivery")
    receipt = inbox(client, db, read, agent)
    require(receipt["receipts"] == 1, "Expected one inbox receipt")
    return {
        **receipt,
        "status": "completed",
        "cell_id": report["cell_id"],
        "execution_id": report["execution_id"],
        "reclaimed": reclaimed,
        "gap_recovered": True,
        "new_message": added,
    }


def denied(call):
    try:
        call()
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (403, 404):
            return
        raise
    raise ScenarioError("Expected a denial after revocation")


def revoke(client, db, read, agent):
    client.revoke(agent)
    denied(lambda: client.status(agent))
    denied(lambda: client.history(agent))
    denied(lambda: client.check(agent, stage="deliver"))
    denied(lambda: inbox(client, db, read, agent))
    client.revoke(read)
    denied(lambda: client.check(read, stage="deliver"))
    return {"status": "revoked", "task_id": agent.task_id, "withheld": True}


def execute(args, client_factory):
    path = args.state.resolve()
    if args.action == "approve":
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    require(path.stat().st_mode & 0o077 == 0, "Use owner-only state")
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
        if args.action == "approve":
            db.executescript(SCHEMA)
            with client_factory() as client:
                return approve(client, db, args)
        read, agent, due, phase = load(db)
        if args.action == "wake":
            remaining = due - time.time()
            require(remaining <= 300, "Invalid delay")
            if remaining > 0:
                time.sleep(remaining)
        with client_factory() as client:
            if args.action == "wake":
                return wake(client, db, read, agent, due)
            if args.action == "revoke":
                return revoke(client, db, read, agent)
            if args.action == "inbox":
                return inbox(client, db, read, agent)
            require(phase in ("claimed", "submitted"), "Wake the scheduled work first")
            if args.action == "checkpoint":
                event = wait_for(client, agent, "checkpointed", args.timeout)
                return {"status": "checkpointed", "task_id": agent.task_id, "attempt_id": event["attempt_id"]}
            return finish(client, db, read, agent, args)


def main(argv=None, *, client_factory=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    if client_factory is None:
        parser.add_argument("--gateway", required=True)
        parser.add_argument("--app-key-file", required=True, type=Path)
        parser.add_argument("--token-source", required=True, metavar="MODULE:FUNCTION")
    actions = parser.add_subparsers(dest="action", required=True)
    approval = actions.add_parser("approve")
    approval.add_argument("--read", required=True, choices=[READ])
    approval.add_argument("--summary", required=True, choices=[SUMMARY])
    approval.add_argument("--document-id", required=True, choices=[PAYLOAD["document_id"]])
    approval.add_argument("--delay", type=int, default=12, metavar="SECONDS")
    actions.add_parser("wake")
    actions.add_parser("inbox")
    actions.add_parser("revoke")
    finish_command = actions.add_parser("finish")
    finish_command.add_argument("--require-reclaim", action="store_true")
    for command in (actions.add_parser("checkpoint"), finish_command):
        command.add_argument("--timeout", type=int, default=180, metavar="SECONDS")
    args = parser.parse_args(argv)
    if not 1 <= getattr(args, "delay", 1) <= 300 or not 1 <= getattr(args, "timeout", 1) <= 600:
        parser.error("Use 1–300 seconds of delay and 1–600 seconds of polling")
    try:
        if client_factory is None:
            module, name = args.token_source.split(":")
            supply = getattr(import_module(module), name)

            def client_factory():
                return DelegatedMethodsClient(
                    args.gateway, api_key=args.app_key_file.read_text().strip(), token_supplier=supply
                )

        result = execute(args, client_factory)
    except ScenarioError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except FileExistsError:
        print("State already exists. Keep the original operation.", file=sys.stderr)
        return 1
    except httpx.HTTPStatusError as exc:
        print(f"Gateway returned HTTP {exc.response.status_code}. Keep the original state.", file=sys.stderr)
        return 1
    except Exception:
        print("Scenario failed. Keep the original state and reconcile before retrying.", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
