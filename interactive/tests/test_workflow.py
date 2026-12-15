"""Exercise the worker with SDK validation and no broker, provider or Docker."""

import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

from relayna.contracts import TaskEnvelope
from relayna.spooltail import SpooltailFeedback, SpooltailTaskContext
from relayna_spooltail import FeedbackPendingError
from rendering import Renderer
from schema import descriptor
from workflow import Checkpoints, Worker


def edit(key, action, data=None, **extra):
    return dict(interaction_id=key, action=action, input=data or {}, **extra)


class WorkflowTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = self.enterContext(Checkpoints(":memory:"))
        self.task = TaskEnvelope(task_id="demo", payload={"text": "Hello bank.", "language": "French"})
        self.worker = Worker(
            descriptor("translate"),
            self.store,
            Renderer("translate"),
            window=35,
            latest=AsyncMock(return_value=None),
        )
        self.events = []

    def context(self, *commands):
        ctx = SpooltailTaskContext(
            None, "status", self.task, generation=1, max_retries=3, feedback_topic="feedback"
        )
        updates = [SpooltailFeedback(self.task.task_id, c["interaction_id"], c) for c in commands]
        ctx.feedback_history = AsyncMock(return_value=updates)
        ctx.feedback_history.side_effect = lambda *, after: (
            [] if updates and after == updates[-1].feedback_id else updates
        )
        ctx.seal_feedback = AsyncMock()
        ctx.defer = AsyncMock()
        ctx.publish_status = AsyncMock(side_effect=lambda **event: self.events.append(event))
        return ctx

    def decisions(self):
        return [e["meta"]["interaction"] for e in self.events if e["status"] == "feedback"]

    async def test_manual_finish_requires_a_visible_current_draft_and_seals_once(self):
        self.worker.window = None
        early = edit("early", "finish", expected_revision=0)
        await self.worker(self.task, self.context(early))
        self.assertEqual(self.decisions()[-1]["disposition"], "rejected")
        self.assertIn("finish", self.events[-1]["meta"]["interaction"]["allowed_actions"])
        self.assertIsNone(self.store.load("demo").deadline)
        with patch("workflow.time.time", return_value=10**11):
            await self.worker(self.task, self.context())
        missing = edit("missing", "finish")
        stale = edit("stale", "finish", expected_revision=1)
        await self.worker(self.task, self.context(missing, stale))
        self.assertEqual([d["disposition"] for d in self.decisions()], ["rejected"] * 3)
        draft = self.events[-1]["result"]
        finish = self.context(edit("done", "finish", expected_revision=0))
        finish.seal_feedback.side_effect = FeedbackPendingError()
        await self.worker(self.task, finish)
        self.assertEqual(self.decisions()[-1]["disposition"], "applied")
        later = self.context(edit("late", "change_language", {"language": "Thai"}))
        await self.worker(self.task, later)
        later.seal_feedback.assert_awaited_once_with(after="late")
        self.assertEqual(self.decisions()[-1]["disposition"], "rejected")
        self.assertEqual(self.events[-1]["status"], "completed")
        self.assertEqual(self.events[-1]["result"], draft)
        self.assertEqual(self.events[-1]["meta"]["interaction"]["revision"], 1)

    async def test_edit_arriving_during_render_hides_superseded_result(self):
        change = edit("lang", "change_language", {"language": "Spanish"})
        arriving = self.context(change)
        race = self.context()
        race.feedback_history.side_effect = [[], arriving.feedback_history.return_value]
        await self.worker(self.task, race)
        self.assertIsNone(self.store.load("demo").draft)
        await self.worker(self.task, arriving)
        self.assertNotIn("[French]", json.dumps(self.events))
        self.assertEqual(self.events[-1]["result"], {"text": "[Spanish] hola banco."})

    async def test_pause_preserves_timer_and_edits_recompute_the_draft(self):
        with patch("workflow.time") as clock:
            clock.time.return_value = 100
            await self.worker(self.task, self.context())
            clock.time.return_value = 110
            paused = self.context(edit("p", "pause"))
            await self.worker(self.task, paused)
            paused.defer.assert_awaited_once_with(delay_ms=1000)
            clock.time.return_value = 500
            await self.worker(self.task, self.context(edit("skip", "change_tone", {"tone": "formal"})))
            self.assertEqual(self.events[-1]["status"], "paused")
            self.assertEqual(self.decisions()[-1]["disposition"], "rejected")
            resumed = self.context(edit("r", "resume", expected_revision=1))
            await self.worker(self.task, resumed)
            resumed.feedback_history.assert_awaited_once_with(after="skip")
            self.assertEqual(self.store.load("demo").deadline, 525)
            changes = self.context(
                edit("a", "change_language", {"language": "Thai"}),
                edit("b", "update_glossary", {"source": "Bank", "replacement": "Example"}),
                edit("c", "change_tone", {"tone": "casual"}),
            )
            await self.worker(self.task, changes)
            self.assertEqual(self.events[-1]["result"]["text"], "[Thai] [casual] สวัสดี Example.")
            self.assertEqual([d["revision"] for d in self.decisions()], [1, 1, 2, 3, 4, 5])
            self.assertNotIn("Example", json.dumps([e["meta"] for e in self.events]))
            clock.time.return_value = 536
            finish = self.context()
            await self.worker(self.task, finish)
            finish.seal_feedback.assert_awaited_once_with(after="c")
            self.assertEqual(self.events[-1]["status"], "completed")

    async def test_questions_reject_missing_stale_expired_and_wrong_task_replies(self):
        self.task.payload["ask"] = True
        await self.worker(self.task, self.context())
        state = self.store.load("demo")
        question = state.question["id"]
        data = {"answer": "Riverbank"}
        context = self.context(
            edit("a", "answer", data),
            edit("b", "answer", data, question_id="wrong"),
            edit("c", "answer", data, question_id=question, expected_revision=1),
            edit("d", "answer", {"answer": "other"}, question_id=question),
        )
        context.feedback_history.return_value.append(
            SpooltailFeedback("other", "e", edit("e", "answer", data, question_id=question))
        )
        await self.worker(self.task, context)
        self.assertEqual(self.store.load("demo").question["id"], question)
        state = self.store.load("demo")
        state.question["expires_at"] = "2000-01-01T00:00:00Z"
        self.store.save("demo", state)
        await self.worker(self.task, self.context(edit("f", "answer", data, question_id=question)))
        self.assertEqual(self.events[-1]["status"], "failed")
        self.assertEqual(len(self.decisions()), 6)
        for decision in self.decisions():
            self.assertEqual((decision["disposition"], decision["revision"]), ("rejected", 0))
        self.assertEqual(self.decisions()[-1]["reason"], "question_expired")

    async def test_approval_is_bound_to_the_current_revision_and_never_leaks_a_draft(self):
        self.task.payload = {"text": "One. Two. Three.", "approval": True}
        worker = Worker(
            descriptor("summarize"), self.store, Renderer("summarize"), window=0, latest=AsyncMock()
        )
        await worker(self.task, self.context())
        self.assertNotIn("finish", self.events[-1]["meta"]["interaction"]["allowed_actions"])
        await worker(self.task, self.context(edit("bypass", "finish", expected_revision=0)))
        self.assertEqual(self.decisions()[-1]["disposition"], "rejected")
        old = self.store.load("demo").question["id"]
        await worker(self.task, self.context(edit("short", "set_length", {"bullets": 1})))
        state = self.store.load("demo")
        self.assertEqual(state.draft, "- One.")
        self.assertNotEqual(state.question["id"], old)
        await worker(self.task, self.context(edit("old", "approve", {"approved": True}, question_id=old)))
        self.assertEqual(self.decisions()[-1]["disposition"], "rejected")
        decline = edit("no", "approve", {"approved": False}, question_id=state.question["id"])
        await worker(self.task, self.context(decline))
        self.assertEqual(self.events[-1]["status"], "failed")
        self.assertNotIn("One.", json.dumps(self.events))

    async def test_retry_after_interrupted_publication_does_not_reapply(self):
        first = self.context(edit("p", "pause"))
        first.publish_status.side_effect = [None, ConnectionError()]
        with self.assertRaises(ConnectionError):
            await self.worker(self.task, first)
        retry = self.context()
        await self.worker(self.task, retry)
        retry.feedback_history.assert_awaited_once_with(after="p")
        self.assertEqual(
            self.decisions(),
            [{"interaction_id": "p", "action": "pause", "disposition": "applied", "revision": 1}],
        )
        self.assertEqual(self.events[-1]["status"], "paused")

    async def test_resume_after_lost_acknowledgement_does_not_duplicate_feedback(self):
        first = self.context(edit("p", "pause"))
        first.publish_status.side_effect = [None, ConnectionError()]
        with self.assertRaises(ConnectionError):
            await self.worker(self.task, first)
        decision = self.store.load("demo").pending
        self.worker.latest.return_value = Mock(
            event={"status": "feedback", "meta": {"interaction": decision}}
        )
        await self.worker(self.task, self.context())
        self.assertEqual([e["status"] for e in self.events], ["paused"])
        self.assertIsNone(self.store.load("demo").pending)

    async def test_resolve_full_page_and_seal_race_before_completing(self):
        self.worker.window = 0
        page = self.context(*(edit(f"bad{i}", "resume") for i in range(64)))
        await self.worker(self.task, page)
        page.defer.assert_awaited_once()
        page.seal_feedback.assert_not_awaited()
        race = self.context()
        race.seal_feedback.side_effect = FeedbackPendingError()
        await self.worker(self.task, race)
        race.seal_feedback.assert_awaited_once_with(after="bad63")
        race.defer.assert_awaited_once()
        self.assertNotIn("completed", [event["status"] for event in self.events])
        winner = self.context(edit("last", "change_language", {"language": "Spanish"}))
        await self.worker(self.task, winner)
        winner.seal_feedback.assert_awaited_once_with(after="last")
        self.assertEqual(self.events[-1]["result"], {"text": "[Spanish] hola banco."})
