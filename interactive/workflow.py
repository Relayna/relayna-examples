"""A single-process supervisor. A wait never holds a broker lease open."""

import asyncio
import json
import math
import re
import sqlite3
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from uuid import uuid4

from intelligence import SENSES, consult, detect_context, preview, selective_restore
from messages import explain, interpret
from relayna.contracts import (
    ConversationSnapshot,
    InteractionDescriptor,
    InteractionMeta,
    InteractionRejected,
)
from rendering import RenderError, checked_text
from schema import TONES, conversation

PARENT_FIELDS = ("parent_task_id", "parent_service", "parent_revision")


@dataclass
class State:
    payload: dict
    revision: int = 0
    content_revision: int = 0
    parent_content_revision: int | None = None
    description: str = "Initial draft"
    overrides: dict = field(default_factory=dict)
    segment_index: int = 0
    partial: str = ""
    sequence: int = 0
    pending_message: str | None = None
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
    domain: str = "general"
    usage: dict = field(default_factory=dict)
    previous_tones: dict = field(default_factory=dict)
    last_edit: dict = field(default_factory=dict)
    ambiguity: str | None = None
    instant: bool = False
    review: bool = False

    @property
    def parent(self):
        return {k: self.payload[k] for k in PARENT_FIELDS if self.payload.get(k) is not None}

    @property
    def phase(self):
        if self.failure or self.approved or self.finished:
            return "finalizing"
        if self.review:
            return "waiting_for_approval"
        if self.instant:
            return "running"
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
            self.question["prompt"] = (
                "Release the submitted text?" if self.review else "Approve this revision for release?"
            )
        elif self.ambiguity:
            word = self.ambiguity
            self.question.update(prompt=f"Which meaning of “{word}”?", choices=list(SENSES[word]))
        elif re.search(r"\bbank\b", self.payload["text"], re.IGNORECASE):
            self.question.update(prompt="Which bank?", choices=["Financial institution", "Riverbank"])
        else:
            self.question.update(prompt="Which tone should the translation use?", choices=TONES)

    def expired(self):
        return self.question is not None and datetime.fromisoformat(
            self.question["expires_at"]
        ) <= datetime.now(UTC)

    def snapshot(self, task_id):
        return ConversationSnapshot(
            task_id=task_id,
            text=self.draft,
            content_revision=self.content_revision,
            parent_content_revision=self.parent_content_revision,
            description=self.description,
            **({"usage": self.usage} if self.usage and "usage" in ConversationSnapshot.model_fields else {}),
        )

    def apply(self, action, data):
        """Apply a validated command or a task-local edit parsed from a message."""
        if any(isinstance(value, str) and not value.strip() for value in data.values()):
            raise InteractionRejected("empty_input")
        if action == "restore_paragraph":
            self.draft = data["draft"]
            self.overrides[data["scope"]] = {"literal": data["literal"]}
            self.description = data["description"]
            self.last_edit = {}
        elif action == "restore":
            self.previous_tones = {}
            self.last_edit = {}
            for key, value in data["settings"].items():
                setattr(self, key, value)
            self.description = "Restored draft"
        elif action == "pause":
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
            self.finished = True
        elif action == "approve":
            self.approved = data["approved"]
            if not self.approved:
                self.failure = "Approval declined"
        else:
            scope = data.get("scope")
            if "tone" in data:
                current = self.overrides.get(scope, {}).get("tone", self.tone)
                if current != data["tone"]:
                    self.previous_tones[scope or "document"] = current
            if action == "preferences" and scope:
                self.last_edit = data
            else:
                self.last_edit = {}
            if action == "clarify":
                self.payload["ask"] = True
            elif action == "answer":
                self.payload["ask"] = False
                if data["answer"] in TONES:
                    self.previous_tones["document"] = self.tone
                    self.tone = data["answer"]
                else:
                    self.meaning = data["answer"]
            elif action == "change_language":
                self.payload["language"] = data["language"]
            elif action == "change_tone":
                self.tone = data["tone"]
            elif action == "update_glossary":
                self.glossary[data["source"].lower()] = data["replacement"]
            elif action == "preferences":
                if scope:
                    local = self.overrides.setdefault(scope, {})
                    if "tone" in data:
                        local["tone"] = data["tone"]
                    local.setdefault("terms", {}).update(data.get("terms", {}))
                else:
                    if "language" in data:
                        self.payload["language"] = data["language"]
                    self.tone = data.get("tone", self.tone)
                    self.glossary.update(data.get("terms", {}))
            elif action == "literal":
                self.overrides[scope] = {"literal": data["literal"]}
            elif action == "reset_paragraph":
                self.overrides.pop(scope, None)
            elif action == "set_length":
                self.payload["bullets"] = data["bullets"]
            else:
                raise InteractionRejected("unknown_action")
            self.description = action.replace("_", " ").capitalize()
            if scope:
                self.description += f" (paragraph {scope})"
            self.draft = self.deadline = None
            self.partial = ""
            self.segment_index = self.sequence = 0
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

        self.db.execute(
            "CREATE TABLE IF NOT EXISTS snapshots (task TEXT, revision INTEGER, settings TEXT NOT NULL, "
            "PRIMARY KEY(task, revision))"
        )

    def settings(self, task_id, revision):
        row = self.db.execute(
            "SELECT settings FROM snapshots WHERE task = ? AND revision = ?", (task_id, revision)
        ).fetchone()
        if row is None:
            raise InteractionRejected("unknown_content_revision")
        return json.loads(row[0])

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.db.close()

    def load(self, task_id):
        row = self.db.execute("SELECT state FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return State(**json.loads(row[0])) if row else None

    def save(self, task_id, state, *, snapshot=False, restored_from=None):
        with self.db:
            if snapshot:
                state.parent_content_revision = restored_from or state.content_revision or None
                state.content_revision += 1
                keys = (
                    "draft",
                    "payload",
                    "tone",
                    "meaning",
                    "glossary",
                    "overrides",
                    "domain",
                    "previous_tones",
                    "last_edit",
                    "ambiguity",
                )
                settings = {key: getattr(state, key) for key in keys}
                self.db.execute(
                    "INSERT INTO snapshots VALUES (?, ?, ?)",
                    (task_id, state.content_revision, json.dumps(settings)),
                )
            self.db.execute(
                "INSERT OR REPLACE INTO tasks VALUES (?, ?)", (task_id, json.dumps(asdict(state)))
            )


class Report:
    """A one-shot handler. Recover a saved result without repeating the REST call."""

    def __init__(self, spec, checkpoints, render):
        self.descriptor = InteractionDescriptor.model_validate(spec)
        self.store = checkpoints
        self.render = render

    async def __call__(self, task, context):
        task_id = task.task_id
        self.descriptor.validate_submission(task_id, task.payload)
        state = self.store.load(task_id)
        if state is not None and state.payload != task.payload:
            raise ValueError("Report checkpoint does not match submission")
        if state is None:
            state = State(task.payload.copy())
            try:
                state.draft = await self.render(task_id, state)
            except RenderError as exc:
                state.failure = str(exc)
            self.store.save(task_id, state)
        meta = {"interaction": {"revision": 0, "allowed_actions": [], **state.parent}}
        if state.failure:
            await context.publish_status(status="failed", message=state.failure, meta=meta)
        else:
            await context.publish_status(status="completed", result={"text": state.draft}, meta=meta)


class Worker:
    def __init__(
        self,
        spec,
        checkpoints,
        render,
        window,
        *,
        latest,
        pending_error,
        capabilities=None,
        wake=False,
        review=False,
    ):
        if window is not None and (not math.isfinite(window) or window < 0):
            raise ValueError("INTERACTIVE_WINDOW_SECONDS must be manual or finite and nonnegative")
        self.descriptor = InteractionDescriptor.model_validate(spec)
        self.pending_error = pending_error
        self.review = review
        self.conversation = (
            None
            if review
            else (capabilities or conversation(render.service, streaming=bool(render.provider)))
        )
        self.instant = not review and not self.conversation["revisions"]
        self.wake = wake
        self.edits = [
            a.name
            for a in self.descriptor.actions
            if a.name not in {"answer", "approve", "finish", "pause", "resume", "restore"}
        ]
        self.store = checkpoints
        self.render = render
        self.window = window
        self.latest = latest

    def metadata(self, state):
        match state.phase:
            case _ if self.instant:
                allowed = ["cancel"]
            case "paused":
                allowed = ["resume", "cancel"]
            case "finalizing":
                allowed = []
            case "waiting_for_input":
                allowed = ["answer", "pause", "cancel"]
            case "waiting_for_approval":
                allowed = (
                    ["approve", "cancel"] if self.review else ["approve", *self.edits, "pause", "cancel"]
                )
            case _:
                allowed = [*self.edits, "pause", "cancel"]
                if state.draft is not None:
                    allowed.extend(["restore", "finish"])
        return InteractionMeta(
            revision=state.revision, allowed_actions=allowed, question=state.question, **state.parent
        )

    async def announce(self, context, task_id, state):
        if not state.dirty or state.phase == "finalizing":
            return
        self.store.save(task_id, state)
        if state.draft is not None and state.phase == "running" and not state.payload.get("approval"):
            await context.publish_snapshot(
                status=state.phase, state=self.metadata(state), snapshot=state.snapshot(task_id)
            )
        else:
            await context.publish_interaction(status=state.phase, state=self.metadata(state))
        state.dirty = False
        self.store.save(task_id, state)

    async def deliver_decision(self, context, task_id, state, *, replay=False):
        # A crash can leave a committed event with its local acknowledgement missing.
        # This single supervisor publishes nothing else until that decision is resolved.
        record = await self.latest(task_id) if replay else None
        event = record.event if record else {}
        if event.get("status") != "feedback" or event["meta"]["interaction"] != state.pending:
            await context.publish_interaction(
                status="feedback",
                state=InteractionMeta(**state.pending),
                message=state.pending_message,
                conversation={"reply_to": state.cursor} if state.pending_message else None,
            )
        state.pending_message = None
        state.pending = None
        self.store.save(task_id, state)

    async def resolve(self, context, task_id, state, update, *, during_render=False):
        """Resolve immediately, or signal that rendering must stop before applying a mutation."""
        action = update.payload.get("action")
        if not any(action == a.name for a in self.descriptor.actions):
            action = "unknown"
        decision = {"interaction_id": update.feedback_id, "action": action, **state.parent}
        restored_from = None
        restored = False
        extra_usage = {}
        try:
            command = context.validate_interaction(
                update, descriptor=self.descriptor, state=self.metadata(state), conversation=self.conversation
            )
            if state.expired():
                raise InteractionRejected("question_expired")
            data = command.input
            reply = None
            if action == "message":
                message = data["text"]
                action, data, reply = interpret(message, state, self.render)
                if action == "preview":
                    reply = await preview(state, self.render, data)
                    action = None
                elif action == "explain":
                    if self.render.intelligence:
                        detail = await consult(
                            self.render.provider, state, data["question"], explain=True, scope=data["scope"]
                        )
                        if detail:
                            reply += " " + detail
                    action = None
                elif action == "suggest":
                    action = None
                    proposal = (
                        await consult(self.render.provider, state, message)
                        if self.render.intelligence
                        else None
                    )
                    if proposal:
                        candidate, _, _ = interpret(proposal, state, self.render)
                        if candidate in {"preferences", "set_length", "restore_paragraph"}:
                            reply = f"Did you mean “{proposal}”? Send that exact edit to apply it."
            if during_render and action:
                return True
            start = time.perf_counter()
            if action == "restore_paragraph":
                target = data["content_revision"]
                settings = self.store.settings(task_id, target)
                scope = data["scope"]
                patch = selective_restore(state, settings, scope, target)
                if patch is None:
                    raise InteractionRejected("incompatible_paragraphs")
                if data["question"]:
                    historical = State(**settings)
                    reply += " " + explain(historical, scope, self.render)
                    if self.render.intelligence:
                        detail = await consult(
                            self.render.provider,
                            historical,
                            data["question"],
                            explain=True,
                            scope=scope,
                            usage=extra_usage,
                        )
                        if detail:
                            reply += " " + detail
                data = patch
                restored = True
            elif action == "restore":
                target = data["content_revision"]
                if state.payload.get("approval") or not state.draft or target > state.content_revision:
                    raise InteractionRejected("unknown_content_revision")
                data = {"settings": self.store.settings(task_id, target)}
                restored_from = target
                restored = True
            state.pending_message = reply
            if action:
                state.apply(action, data)
                if action not in {"pause", "resume", "approve", "finish"}:
                    state.usage = extra_usage
                if restored:
                    state.usage["latency_ms"] = int((time.perf_counter() - start) * 1000)
                    state.deadline = None if self.window is None else time.time() + self.window
            decision["disposition"] = "applied"
        except InteractionRejected as exc:
            state.pending_message = None
            decision.update(disposition="rejected", reason=exc.reason)
        # Commit the decision, revision and cursor together before any public event.
        state.cursor = update.feedback_id
        state.pending = dict(decision, revision=state.revision)
        state.dirty = True
        self.store.save(task_id, state, snapshot=restored, restored_from=restored_from)
        await self.deliver_decision(context, task_id, state)
        if restored:
            await self.announce(context, task_id, state)
        return False

    async def render_draft(self, context, task_id, state):
        if self.instant or not (
            self.render.gateway or self.render.model or self.render.image or self.render.provider
        ):
            return await self.render(task_id, state), False

        last = None
        lock = asyncio.Lock()

        async def progress(text):
            nonlocal last
            if state.payload.get("approval") or (last is not None and time.monotonic() - last < 0.08):
                return
            async with lock:
                # The live subscription may still be catching up with a durable edit.
                if await context.feedback_history(after=state.cursor):
                    return
                checked_text(text)
                state.sequence += 1
                self.store.save(task_id, state)
                await context.publish_partial(
                    status=state.phase, state=self.metadata(state), text=text, sequence=state.sequence
                )
                last = time.monotonic()

        interrupted = None

        async def interrupt(update):
            nonlocal interrupted
            # Keep a model call alive for read-only questions. For an edit, stop
            # the old call before applying the retained command.
            async with lock:
                if await self.resolve(context, task_id, state, update, during_render=True):
                    interrupted = update
                    return True
                return False

        draft = await context.run_with_feedback(
            lambda: self.render(task_id, state, progress),
            after=state.cursor,
            on_feedback=interrupt,
        )
        if interrupted:
            # The provider response is closed now. Resolve exactly once against the same cursor.
            await self.resolve(context, task_id, state, interrupted)
            await self.announce(context, task_id, state)
        return draft, interrupted is not None

    def wait_ms(self, state):
        if state.phase in {"running", "revising"} and state.draft is None:
            return 200
        if not self.wake:
            return 1000
        deadline = state.deadline if state.phase == "running" else None
        if state.question:
            deadline = datetime.fromisoformat(state.question["expires_at"]).timestamp()
        if deadline is None:
            return 3_600_000
        return max(1, math.ceil(min(3600, deadline - time.time()) * 1000))

    async def __call__(self, task, context):
        task_id = task.task_id
        state = self.store.load(task_id)
        if state is None:
            self.descriptor.validate_submission(task_id, task.payload)
            state = State(task.payload.copy(), instant=self.instant, review=self.review)
            if not self.instant and not self.review:
                detect_context(state, self.render.intelligence)
            state.prepare_question()
        elif self.review != state.review or (self.review and state.payload != task.payload):
            raise ValueError("Review checkpoint does not match submission")
        elif (
            state.draft
            and not state.content_revision
            and not state.payload.get("approval")
            and not self.instant
        ):
            # Adopt a visible draft left by a pre-conversation worker.
            state.dirty = True
            self.store.save(task_id, state, snapshot=True)
        if state.pending:
            await self.deliver_decision(context, task_id, state, replay=True)
        if state.draft is not None or state.cursor is None:
            await self.announce(context, task_id, state)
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
            previous = state.partial
            start = time.perf_counter()
            try:
                draft, interrupted = await self.render_draft(context, task_id, state)
                if interrupted:
                    await context.defer(delay_ms=1)
                    return
                state.usage["latency_ms"] = state.usage.get("latency_ms", 0) + int(
                    (time.perf_counter() - start) * 1000
                )
                failure = None
            except RenderError as exc:
                draft, failure = None, str(exc)
            # Apply edits received during rendering before exposing a result or error.
            progress = state.partial != previous
            if (draft is not None or failure or progress) and await context.feedback_history(
                after=state.cursor
            ):
                self.store.save(task_id, state)
                await context.defer(delay_ms=100)
                return
            state.failure = failure
            if draft is not None:
                state.draft = draft
                state.partial = ""
                state.segment_index = 0
                if self.instant:
                    state.finished = True
                state.prepare_question()
                state.deadline = None if self.window is None else time.time() + self.window
                state.dirty = True
                self.store.save(
                    task_id, state, snapshot=not self.instant and not state.payload.get("approval")
                )
                await self.announce(context, task_id, state)
            elif progress and not failure and not state.payload.get("approval"):
                state.sequence += 1
                self.store.save(task_id, state)
                await context.publish_partial(
                    status=state.phase,
                    state=self.metadata(state),
                    text=state.partial,
                    sequence=state.sequence,
                )
            self.store.save(task_id, state)

        ready = state.phase == "running" and state.deadline is not None and time.time() >= state.deadline
        if state.phase != "finalizing" and not ready:
            await context.defer(delay_ms=self.wait_ms(state))
            return
        self.store.save(task_id, state)
        try:
            await context.seal_feedback(after=state.cursor)
        except self.pending_error:
            # A command arrived between the last page and the seal. Resolve it on reclaim.
            await context.defer(delay_ms=1000)
            return
        meta = {"interaction": {"revision": state.revision, "allowed_actions": [], **state.parent}}
        await context.publish_status(status="finalizing", meta=meta)
        if state.failure:
            await context.publish_status(status="failed", message=state.failure, meta=meta)
        elif self.review:
            if not state.approved:
                raise RuntimeError("Review requires approval")
            await context.publish_status(
                status="completed", result={"text": state.payload["text"]}, meta=meta
            )
        else:
            result = {"text": state.draft}
            if self.conversation["output"] == "sources":
                result["sources"] = json.loads(state.draft)
            elif not self.instant:
                if not state.content_revision:
                    # Gated drafts acquire their first public ID only after approval and sealing.
                    self.store.save(task_id, state, snapshot=True)
                snapshot = state.snapshot(task_id)
                meta = dict(meta, conversation=snapshot.metadata.model_dump())
                if getattr(snapshot, "usage", None):
                    meta["revision_usage"] = snapshot.usage.model_dump()
            await context.publish_status(status="completed", result=result, meta=meta)
