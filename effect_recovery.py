"""Approve one synthetic archive operation and recover a lost destination receipt."""

import argparse
import asyncio
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sqlite3
import time
from uuid import uuid4

import httpx
from relayna.bridge import EffectBridge
from relayna.contracts import TaskEnvelope

from archive_service import authorization

REVISION = "1"
DOCUMENT = "doc-7"
SCHEMA = """
CREATE TABLE request (
    id TEXT PRIMARY KEY, revision TEXT, document TEXT, expires INTEGER,
    state TEXT, deliveries INTEGER DEFAULT 0, dispatch_key TEXT, archive_port INTEGER
);
CREATE TABLE checkpoint (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE archive (key TEXT PRIMARY KEY, operation TEXT UNIQUE, document TEXT);
CREATE TABLE inbox (operation TEXT PRIMARY KEY, receipt TEXT);
"""


@contextmanager
def transaction(db):
    with db:
        db.execute("BEGIN IMMEDIATE")
        yield


class Checkpoints:
    """The SDK owns the checkpoint format and state transitions."""

    def __init__(self, db):
        self.db = db

    async def read(self, key):
        row = self.db.execute("SELECT value FROM checkpoint WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    async def compare_and_set(self, key, expected, value):
        with self.db:
            if expected is None:
                result = self.db.execute("INSERT OR IGNORE INTO checkpoint VALUES (?,?)", (key, value))
            else:
                result = self.db.execute(
                    "UPDATE checkpoint SET value=? WHERE key=? AND value=?", (value, key, expected)
                )
            return result.rowcount == 1


def live_request(db):
    row = db.execute("SELECT * FROM request").fetchone()
    if row["state"] in ("cancelled", "revoked"):
        raise PermissionError(row["state"])
    if row["expires"] <= time.time():
        raise PermissionError("expired")
    if (row["revision"], row["document"]) != (REVISION, DOCUMENT):
        raise PermissionError("selection_changed")
    return row


def require_approval(db, operation):
    row = live_request(db)
    if row["id"] != operation or row["state"] != "approved":
        raise PermissionError("approval_required")
    return row


def archive(db, operation, key):
    # A prior dispatch without a verifiable receipt is ambiguous. Never
    # turn a missing receipt into permission for a second destination write.
    with transaction(db):
        previous = require_approval(db, operation)["dispatch_key"]
        if previous is not None:
            receipt = db.execute(
                "SELECT document FROM archive WHERE key=? AND operation=?", (key, operation)
            ).fetchone()
            if previous != key or not receipt or receipt[0] != DOCUMENT:
                raise ValueError("Uncertain destination outcome")
            return "Archived " + receipt[0]
        db.execute("UPDATE request SET dispatch_key=?", (key,))

    # Separate commit from both the dispatch marker and the SDK checkpoint.
    with transaction(db):
        require_approval(db, operation)
        db.execute("INSERT INTO archive VALUES (?,?,?)", (key, operation, DOCUMENT))
    return "Archived " + DOCUMENT


async def http_archive(db, operation, key, port, credential, crash):
    with transaction(db):
        previous = require_approval(db, operation)["dispatch_key"]
        if previous is None:
            db.execute("UPDATE request SET dispatch_key=?", (key,))
        elif previous != key:
            raise ValueError("Unexpected request key")

    url = f"http://127.0.0.1:{port}/archive/{key}"
    body = {"operation": operation, "revision": REVISION, "document": DOCUMENT}
    async with httpx.AsyncClient(
        headers={"Authorization": credential}, trust_env=False, follow_redirects=False, timeout=5
    ) as client:
        require_approval(db, operation)
        if previous is None:
            try:
                response = await client.put(url, json=body)
            except httpx.RemoteProtocolError:
                if crash:
                    os._exit(75)  # Simulate process death on a lost HTTP response.
                raise
        else:
            response = await client.get(url)
        if response.raise_for_status().json() != dict(body, key=key, title="Lunar garden"):
            raise ValueError("Unverified archive receipt")
    return "Archived " + DOCUMENT


class Delivery:
    """Local status sink for one call to the SDK handler, without a broker."""

    retry_attempt = max_retries = 0

    def __init__(self, db, operation, redelivered):
        self.db = db
        self.operation = operation
        self.redelivered = redelivered

    async def publish_status(self, *, status, result=None, meta=None):
        self.report = {"status": status}
        if status == "failed":
            self.report["reason"] = meta["bridge"]["code"]
        if status == "completed":
            with transaction(self.db):
                require_approval(self.db, self.operation)
                inserted = self.db.execute(
                    "INSERT OR IGNORE INTO inbox VALUES (?,?)", (self.operation, result["text"])
                )
                self.report["new_message"] = bool(inserted.rowcount)


async def run(db, *, crash=False, port=None, key_file=None):
    with transaction(db):
        row = live_request(db)
        if row["state"] == "waiting_for_approval":
            return {
                "status": row["state"],
                "operation": row["id"],
                "revision": REVISION,
                "document": DOCUMENT,
            }
        operation = row["id"]
        require_approval(db, operation)
        destination = row["archive_port"] if "archive_port" in row.keys() else None
        if port != destination:
            raise PermissionError("destination_changed")
        if port:
            credential = authorization(key_file)
        db.execute("UPDATE request SET deliveries=deliveries+1")

    payload = {"document_id": DOCUMENT}

    async def authorize(task_id, arguments):
        require_approval(db, operation)
        return task_id == operation and arguments == payload

    async def dispatch(arguments, key):
        if arguments != payload:
            raise PermissionError("selection_changed")
        if port:
            return await http_archive(db, operation, key, port, credential, crash)
        receipt = archive(db, operation, key)
        if crash:
            os._exit(75)  # The destination committed. The SDK never received its reply.
        return receipt

    delivery = Delivery(db, operation, redelivered=row["deliveries"] > 0)
    async with EffectBridge(
        name="demo-archive",
        deployment="local",
        operation_version=REVISION,
        backend="spooltail",
        descriptor={
            "version": "1.0",
            "title": "Archive a synthetic document",
            "input_schema": {
                "type": "object",
                "properties": {"document_id": {"type": "string"}},
                "required": ["document_id"],
            },
            "actions": [],
        },
        side_effects="external",
        checkpoints=Checkpoints(db),
        approval_prompt=None,  # The local application records explicit consent before handing off.
        authorize=authorize,
        dispatch=dispatch,
        idempotent=True,
    ) as bridge:
        await bridge.handle(TaskEnvelope(task_id=operation, payload=payload), delivery)
    return delivery.report


def command(db, action, approval=None, *, port=None, key_file=None):
    db.row_factory = sqlite3.Row
    if action == "create":
        db.executescript(SCHEMA)
        with db:
            db.execute(
                "INSERT INTO request (id,revision,document,expires,state,archive_port) VALUES (?,?,?,?,?,?)",
                (uuid4().hex, REVISION, DOCUMENT, int(time.time()) + 3600, "waiting_for_approval", port),
            )
    if action in ("create", "run", "crash"):
        return asyncio.run(run(db, crash=action == "crash", port=port, key_file=key_file))

    with transaction(db):
        if action in ("cancel", "revoke"):
            state = "cancelled" if action == "cancel" else "revoked"
            db.execute("UPDATE request SET state=?", (state,))
            return {"status": state}
        row = live_request(db)
        if action == "approve":
            if row["state"] != "waiting_for_approval" or approval != [row["id"], REVISION, DOCUMENT]:
                raise PermissionError("approval_mismatch")
            db.execute("UPDATE request SET state='approved'")
            return {"status": "approved"}
        require_approval(db, row["id"])
        message = db.execute("SELECT receipt FROM inbox WHERE operation=?", (row["id"],)).fetchone()
        return {"inbox": [message[0]] if message else []}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("--archive-port", type=int)
    parser.add_argument("--archive-key-file", type=Path)
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("create", "run", "crash", "cancel", "revoke", "inbox"):
        actions.add_parser(action)
    approval = actions.add_parser("approve")
    approval.add_argument("operation")
    approval.add_argument("revision")
    approval.add_argument("document")
    args = parser.parse_args()
    if (args.archive_port is None) != (args.archive_key_file is None) or (
        args.archive_port is not None and not 1 <= args.archive_port <= 65535
    ):
        parser.error("Supply a loopback --archive-port and --archive-key-file together")
    mode = "rwc" if args.action == "create" else "rw"
    try:
        with closing(sqlite3.connect(args.database.resolve().as_uri() + "?mode=" + mode, uri=True)) as db:
            selection = [args.operation, args.revision, args.document] if args.action == "approve" else None
            report = command(
                db, args.action, selection, port=args.archive_port, key_file=args.archive_key_file
            )
    except (FileNotFoundError, ValueError):
        parser.error("Check the archive credential file")
    except PermissionError as exc:
        report = {"status": "denied", "reason": str(exc)}
    except sqlite3.Error:
        parser.error("Use a fresh database for create and the same initialized database for later commands")
    print(json.dumps(report))
    return int(report.get("status") in ("denied", "failed"))


if __name__ == "__main__":
    raise SystemExit(main())
