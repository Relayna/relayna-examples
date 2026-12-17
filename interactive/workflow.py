"""A single-process supervisor. A wait never holds a broker lease open."""

import json
import math
import re
import sqlite3
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from uuid import uuid4

from relayna.contracts import (
    InteractionDescriptor,
    InteractionMeta,
    InteractionRejected,
)
from relayna_spooltail import FeedbackPendingError
from rendering import RenderError
from schema import TONES

PARENT_FIELDS = ("parent_task_id", "parent_service", "parent_revision")


@dataclass
class State:
    payload: dict
    revision: int = 0
    cursor: str | None = None
    pending: dict | None = None
    dirty: bool = True
    paused: bool = False
    remaining: float | None = None
    deadline: float | None = None
    question: dict | None = None
    approved: bool = False
    finished: bool = False
    superseded: list[str] = field(default_factory=list)
    failure: str | None = None
    draft: str | None = None
    meaning: str | None = None
    tone: str = "neutral"
    glossary: dict = field(default_factory=dict)
    cache: dict = field(default_factory=dict)
    children: dict = field(default_factory=dict)

    @property
    def parent(self):
        return {k: self.payload[k] for k in PARENT_FIELDS if self.payload.get(k) is not None}

    @property
    def phase(self):
        if self.failure or self.approved or self.finished:
            return "finalizing"
        if self.paused:
            return "paused"
        if self.payload.get("ask"):
            return "waiting_for_input"
        if self.draft is not None and self.payload.get("approval"):
            return "waiting_for_approval"
        return "revising" if self.revision and self.draft is None else "running"

    def prepare_question(self):
        if self.question or self.phase not in {"waiting_for_input", "waiting_for_approval"}:
            return
        self.question = {
            "id": "q-" + uuid4().hex,
            "expires_at": datetime.fromtimestamp(time.time() + 300, UTC).isoformat(),
        }
        if self.phase == "waiting_for_approval":
            self.question["prompt"] = "Approve this revision for release?"
        elif re.search(r"\bbank\b", self.payload["text"], re.IGNORECASE):
            self.question.update(prompt="Which bank?", choices=["Financial institution", "Riverbank"])
        else:
            self.question.update(prompt="Which tone should the translation use?", choices=TONES)

    def expired(self):
        return self.question is not None and datetime.fromisoformat(
            self.question["expires_at"]
        ) <= datetime.now(UTC)

    def apply(self, command):
        action, data = command.action, command.input
        if self.expired():
            raise InteractionRejected("question_expired")
        if any(isinstance(value, str) and not value.strip() for value in data.values()):
            raise InteractionRejected("empty_input")
        if action == "pause":
            self.paused = True
            if self.deadline is not None:
                self.remaining = max(0, self.deadline - time.time())
                self.deadline = None
        elif action == "resume":
            self.paused = False
            if self.remaining is not None:
                self.deadline = time.time() + self.remaining
                self.remaining = None
        elif action == "finish":
            if command.expected_revision is None:
                raise InteractionRejected("revision_required")
            self.finished = True
        elif action == "approve":
            self.approved = data["approved"]
            if not self.approved:
                self.failure = "Approval declined"
        else:
            if action == "answer":
                self.payload["ask"] = False
                if data["answer"] in TONES:
                    self.tone = data["answer"]
                else:
                    self.meaning = data["answer"]
            elif action == "change_language":
                self.payload["language"] = data["language"]
            elif action == "change_tone":
                self.tone = data["tone"]
            elif action == "update_glossary":
                self.glossary[data["source"].lower()] = data["replacement"]
            elif action == "set_length":
                self.payload["bullets"] = data["bullets"]
            else:
                raise InteractionRejected("unknown_action")
            self.draft = self.deadline = None
            # A child from a previous revision can never supply this draft.
            self.superseded.extend(child["id"] for child in self.children.values())
            self.children.clear()
        self.revision += 1
        self.question = None  # A question can only authorize this exact task revision.
        self.prepare_question()


class Checkpoints:
    """One SQLite file per service on the worker's persistent volume."""

    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute("CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY, state TEXT NOT NULL)")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.db.close()

    def load(self, task_id):
        row = self.db.execute("SELECT state FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return State(**json.loads(row[0])) if row else None

    def save(self, task_id, state):
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO tasks VALUES (?, ?)", (task_id, json.dumps(asdict(state)))
            )


class Worker:
    def __init__(self, spec, checkpoints, render, window, *, latest):
        if window is not None and (not math.isfinite(window) or window < 0):
            raise ValueError("INTERACTIVE_WINDOW_SECONDS must be manual or finite and nonnegative")
        self.descriptor = InteractionDescriptor.model_validate(spec)
        self.edits = [
            a.name
            for a in self.descriptor.actions
            if a.name not in {"answer", "approve", "finish", "pause", "resume"}
        ]
        self.store = checkpoints
        self.render = render
        self.window = window
        self.latest = latest

    def metadata(self, state):
        match state.phase:
            case "paused":
                allowed = ["resume", "cancel"]
            case "finalizing":
                allowed = []
            case "waiting_for_input":
                allowed = ["answer", "pause", "cancel"]
            case "waiting_for_approval":
                allowed = ["approve", *self.edits, "pause", "cancel"]
            case _:
                allowed = [*self.edits, "pause", "cancel"]
                if state.draft is not None:
                    allowed.append("finish")
        return InteractionMeta(
            revision=state.revision, allowed_actions=allowed, question=state.question, **state.parent
        )

    async def announce(self, context, task_id, state):
        if not state.dirty or state.phase == "finalizing":
            return
        self.store.save(task_id, state)
        preview = state.draft if not state.payload.get("approval") else None
        await context.publish_interaction(
            status=state.phase, state=self.metadata(state), result={"text": preview} if preview else None
        )
        state.dirty = False
        self.store.save(task_id, state)

    async def deliver_decision(self, context, task_id, state, *, replay=False):
        # A crash can leave a committed event with its local acknowledgement missing.
        # This single supervisor publishes nothing else until that decision is resolved.
        record = await self.latest(task_id) if replay else None
        event = record.event if record else {}
        if event.get("status") != "feedback" or event["meta"]["interaction"] != state.pending:
            await context.publish_interaction(status="feedback", state=InteractionMeta(**state.pending))
        state.pending = None
        self.store.save(task_id, state)

    async def resolve(self, context, task_id, state, update):
        action = update.payload.get("action")
        if not any(action == a.name for a in self.descriptor.actions):
            action = "unknown"
        decision = {"interaction_id": update.feedback_id, "action": action, **state.parent}
        try:
            command = context.validate_interaction(
                update, descriptor=self.descriptor, state=self.metadata(state)
            )
            state.apply(command)
            decision["disposition"] = "applied"
        except InteractionRejected as exc:
            decision.update(disposition="rejected", reason=exc.reason)
        # Commit the decision, revision and cursor together before any public event.
        state.cursor = update.feedback_id
        state.pending = dict(decision, revision=state.revision)
        state.dirty = True
        self.store.save(task_id, state)
        await self.deliver_decision(context, task_id, state)

    async def __call__(self, task, context):
        task_id = task.task_id
        state = self.store.load(task_id)
        if state is None:
            self.descriptor.validate_submission(task_id, task.payload)
            state = State(task.payload.copy())
            state.prepare_question()
            await self.announce(context, task_id, state)
        if state.pending:
            await self.deliver_decision(context, task_id, state, replay=True)
        page = await context.feedback_history(after=state.cursor)
        for update in page:
            await self.resolve(context, task_id, state, update)
        await self.announce(context, task_id, state)
        if len(page) == 64:
            # Share the worker with other tasks during long replays.
            await context.defer(delay_ms=1000)
            return

        if state.expired():
            state.failure = "Question expired"
            state.question = None
        if state.phase in {"running", "revising"} and state.draft is None:
            try:
                draft = await self.render(task_id, state)
                failure = None
            except RenderError as exc:
                draft, failure = None, str(exc)
            # Apply edits received during rendering before exposing a result or error.
            if (draft is not None or failure) and await context.feedback_history(after=state.cursor):
                self.store.save(task_id, state)
                await context.defer(delay_ms=100)
                return
            state.failure = failure
            if draft is not None:
                state.draft = draft
                state.prepare_question()
                state.deadline = None if self.window is None else time.time() + self.window
                state.dirty = True
                await self.announce(context, task_id, state)
            self.store.save(task_id, state)

        ready = state.phase == "running" and state.deadline is not None and time.time() >= state.deadline
        if state.phase != "finalizing" and not ready:
            rendering = state.phase in {"running", "revising"} and state.draft is None
            await context.defer(delay_ms=200 if rendering else 1000)
            return
        self.store.save(task_id, state)
        try:
            await context.seal_feedback(after=state.cursor)
        except FeedbackPendingError:
            # A command arrived between the last page and the seal. Resolve it on reclaim.
            await context.defer(delay_ms=1000)
            return
        meta = {"interaction": {"revision": state.revision, "allowed_actions": [], **state.parent}}
        await context.publish_status(status="finalizing", meta=meta)
        if state.failure:
            await context.publish_status(status="failed", message=state.failure, meta=meta)
        else:
            await context.publish_status(status="completed", result={"text": state.draft}, meta=meta)
