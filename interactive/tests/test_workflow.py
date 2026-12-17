"""Exercise the worker with SDK validation and no broker, provider or Docker."""

import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

from relayna.contracts import TaskEnvelope
from relayna.spooltail import SpooltailFeedback, SpooltailTaskContext
from relayna_spooltail import FeedbackPendingError
from rendering import Renderer
from schema import descriptor
from workflow import Checkpoints, Report, Worker


def edit(key, action, data=None, **extra):
    extra.setdefault("expected_revision", 0)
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
            pending_error=FeedbackPendingError,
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

    async def test_report_redelivery_uses_saved_result_without_feedback(self):
        self.task.payload = {"text": "Synthetic sample"}
        render = AsyncMock(return_value="Saved report")
        # The report accepts text and declares no actions.
        spec = dict(descriptor("review"), actions=[])
        report = Report(spec, self.store, render)
        failed = self.context()
        failed.publish_status.side_effect = ConnectionError
        with self.assertRaises(ConnectionError):
            await report(self.task, failed)
        retry = self.context()
        await report(self.task, retry)
        self.assertEqual(self.events[-1]["result"], {"text": "Saved report"})
        render.assert_awaited_once()
        retry.feedback_history.assert_not_awaited()
        retry.seal_feedback.assert_not_awaited()
        self.task.payload["text"] = "Different input"
        with self.assertRaises(ValueError):
            await report(self.task, retry)

    async def test_review_expiry_never_renders_or_releases_text(self):
        self.task.payload = {"text": "Unpublished input"}
        render = AsyncMock()
        worker = Worker(
            descriptor("review"),
            self.store,
            render,
            window=0,
            review=True,
            pending_error=FeedbackPendingError,
            latest=AsyncMock(),
        )
        await worker(self.task, self.context())
        state = self.store.load("demo")
        self.assertIsNone(state.draft)
        state.question["expires_at"] = "2000-01-01T00:00:00Z"
        self.store.save("demo", state)
        approve = edit("late", "approve", {"approved": True}, question_id=state.question["id"])
        await worker(self.task, self.context(approve))
        self.assertEqual(self.decisions()[-1]["reason"], "question_expired")
        self.assertEqual(self.events[-1]["status"], "failed")
        self.assertNotIn(self.task.payload["text"], json.dumps(self.events))
        render.assert_not_awaited()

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
        del missing["expected_revision"]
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
            await self.worker(
                self.task, self.context(edit("skip", "change_tone", {"tone": "formal"}, expected_revision=1))
            )
            self.assertEqual(self.events[-1]["status"], "paused")
            self.assertEqual(self.decisions()[-1]["disposition"], "rejected")
            resumed = self.context(edit("r", "resume", expected_revision=1))
            await self.worker(self.task, resumed)
            resumed.feedback_history.assert_awaited_once_with(after="skip")
            self.assertEqual(self.store.load("demo").deadline, 525)
            changes = self.context(
                edit("a", "change_language", {"language": "Thai"}, expected_revision=2),
                edit(
                    "b", "update_glossary", {"source": "Bank", "replacement": "Example"}, expected_revision=3
                ),
                edit("c", "change_tone", {"tone": "casual"}, expected_revision=4),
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
            descriptor("summarize"),
            self.store,
            Renderer("summarize"),
            window=0,
            pending_error=FeedbackPendingError,
            latest=AsyncMock(),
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
        await worker(
            self.task,
            self.context(edit("old", "approve", {"approved": True}, question_id=old, expected_revision=1)),
        )
        self.assertEqual(self.decisions()[-1]["disposition"], "rejected")
        decline = edit(
            "no", "approve", {"approved": False}, question_id=state.question["id"], expected_revision=1
        )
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

    async def test_cumulative_segments_are_unfinishable_and_reset_on_supersession(self):
        self.task.payload["text"] = "Hello. " * 400
        await self.worker(self.task, self.context())
        first = self.events[-1]
        self.assertEqual(first["meta"]["conversation"], {"partial": True, "sequence": 1})
        for action in ("finish", "restore"):
            self.assertNotIn(action, first["meta"]["interaction"]["allowed_actions"])
        await self.worker(self.task, self.context(edit("early", "finish")))
        self.assertEqual(self.decisions()[-1]["disposition"], "rejected")
        self.assertEqual(self.events[-1]["meta"]["conversation"]["sequence"], 2)
        self.assertTrue(self.events[-1]["result"]["text"].startswith(first["result"]["text"]))
        await self.worker(self.task, self.context(edit("switch", "change_language", {"language": "Thai"})))
        self.assertEqual(self.events[-1]["meta"]["conversation"]["sequence"], 1)
        self.assertTrue(self.events[-1]["result"]["text"].startswith("[Thai]"))
        for _ in range(3):
            await self.worker(self.task, self.context())
        self.assertEqual(self.events[-1]["result"]["text"], "[Thai] " + ("สวัสดี. " * 400).strip())
        self.assertEqual(self.events[-1]["meta"]["conversation"]["content_revision"], 1)

    async def test_no_partial_when_feedback_arrives_during_render_or_approval_is_required(self):
        self.task.payload.update(text="Hello.\n\nBank.")
        race = self.context()
        race.feedback_history.side_effect = [[], [object()]]
        await self.worker(self.task, race)
        self.assertNotIn("bonjour", json.dumps(self.events))
        await self.worker(self.task, self.context(edit("new", "change_language", {"language": "Spanish"})))
        self.assertEqual(self.events[-1]["result"]["text"], "[Spanish] hola.")

        self.task.task_id = "private"
        self.task.payload["approval"] = True
        self.events.clear()
        await self.worker(self.task, self.context())
        await self.worker(self.task, self.context())
        question = self.events[-1]["meta"]["interaction"]["question"]
        await self.worker(
            self.task,
            self.context(
                edit("undo", "message", {"text": "undo"}),
                edit("restore", "restore", {"content_revision": 1}),
            ),
        )
        self.assertNotIn("bonjour", json.dumps(self.events))
        self.assertFalse(any("content_revision" in e["meta"].get("conversation", {}) for e in self.events))
        self.assertEqual(self.decisions()[-1]["disposition"], "rejected")
        self.assertEqual(self.store.load("private").content_revision, 0)
        await self.worker(
            self.task, self.context(edit("ok", "approve", {"approved": True}, question_id=question["id"]))
        )
        self.assertEqual(self.events[-1]["status"], "completed")
        self.assertEqual(self.events[-1]["meta"]["conversation"]["content_revision"], 1)
        self.assertEqual(self.events[-1]["result"]["text"], "[French] bonjour.\n\nbanque.")

    async def test_messages_scope_explanation_and_immutable_restore(self):
        self.task.payload["text"] = "Hello bank.\n\nBank."
        await self.worker(self.task, self.context())
        await self.worker(self.task, self.context())
        original = self.events[-1]["result"]

        async def message(key, text, revision):
            await self.worker(
                self.task, self.context(edit(key, "message", {"text": text}, expected_revision=revision))
            )
            reply = next(e for e in self.events if e["meta"].get("conversation", {}).get("reply_to") == key)
            self.assertTrue(reply["message"])
            return reply

        await message("term", 'use "shore" for "bank" in paragraph 2', 0)
        await self.worker(self.task, self.context())
        self.assertEqual(self.events[-1]["result"]["text"], "[French] bonjour banque.\n\nshore.")
        reply = await message("why", "Explain paragraph 2", 1)
        self.assertIn("shore", reply["message"])
        self.assertEqual(reply["meta"]["interaction"]["revision"], 1)
        await message("unknown", "improve it somehow", 1)
        await message("missing", "make paragraph 3 formal", 1)
        self.assertEqual(self.store.load("demo").content_revision, 2)
        await message("style", "make paragraph 2 formal", 1)
        await self.worker(self.task, self.context())
        self.assertEqual(self.events[-1]["result"]["text"], "[French] bonjour banque.\n\n[formal] shore.")
        await message("literal", "paragraph 2: replace with My version.", 2)
        await self.worker(self.task, self.context())
        self.assertEqual(self.events[-1]["result"]["text"], "[French] bonjour banque.\n\nMy version.")
        await message("undo", "undo", 3)
        self.assertEqual(self.events[-1]["meta"]["conversation"]["parent_content_revision"], 3)
        self.assertEqual(self.events[-1]["meta"]["conversation"]["content_revision"], 5)
        self.assertEqual(self.store.settings("demo", 4)["overrides"]["2"], {"literal": "My version."})
        await self.worker(
            self.task, self.context(edit("branch", "restore", {"content_revision": 1}, expected_revision=4))
        )
        self.assertEqual(self.events[-1]["result"], original)
        self.assertEqual(self.events[-1]["meta"]["conversation"]["parent_content_revision"], 1)
        self.assertEqual(self.store.load("demo").overrides, {})
        await self.worker(self.task, self.context(edit("finish", "finish", expected_revision=5)))
        self.assertEqual(self.events[-1]["meta"]["conversation"]["content_revision"], 6)
        self.assertEqual(self.events[-1]["result"], original)

    async def test_message_clarification_and_answer(self):
        await self.worker(self.task, self.context(edit("ask", "message", {"text": "ask for clarification"})))
        q = self.events[-1]["meta"]["interaction"]["question"]
        self.assertEqual(q["prompt"], "Which bank?")
        await self.worker(
            self.task,
            self.context(
                edit("choice", "answer", {"answer": "Riverbank"}, question_id=q["id"], expected_revision=1)
            ),
        )
        self.assertEqual(self.events[-1]["result"]["text"], "[French] bonjour rive.")

    async def test_summary_restore_does_not_reexecute_the_model(self):
        self.task.payload = {"text": "One. Two. Three."}
        render = Renderer("summarize")
        worker = Worker(
            descriptor("summarize"),
            self.store,
            render,
            window=None,
            pending_error=FeedbackPendingError,
            latest=AsyncMock(),
        )
        await worker(self.task, self.context())
        await worker(self.task, self.context(edit("short", "message", {"text": "use 1 bullet"})))
        self.assertEqual(self.events[-1]["result"]["text"], "- One.")
        with patch.object(render, "render", side_effect=AssertionError):
            await worker(
                self.task,
                self.context(edit("restore", "restore", {"content_revision": 1}, expected_revision=1)),
            )
        self.assertEqual(self.events[-1]["result"]["text"], "- One.\n- Two.\n- Three.")
        self.assertEqual(self.events[-1]["meta"]["conversation"]["parent_content_revision"], 1)

    async def test_compound_preferences_are_atomic_and_scoped(self):
        self.task.payload["text"] = "EBITDA. Bank.\n\nEBITDA, ROI and cash flow. Bank."

        async def send(text, revision):
            key = str(len(self.events))
            await self.worker(
                self.task, self.context(edit(key, "message", {"text": text}, expected_revision=revision))
            )
            await self.worker(self.task, self.context())
            return self.store.load("demo")

        state = await send("This is for our board of directors. Make it more professional.", 0)
        self.assertEqual(state.tone, "formal")
        state = await send("change the language to Thai", 1)
        self.assertTrue(state.draft.startswith("[Thai]"))
        state = await send("Keep EBITDA, ROI and cash flow in English", 2)
        self.assertEqual(state.glossary, {"ebitda": "EBITDA", "roi": "ROI", "cash flow": "cash flow"})
        state = await send("Make it casual", 3)
        state = await send("Make paragraph 2 formal and keep EBITDA in English", 4)
        self.assertEqual(state.revision, 5)
        self.assertEqual(state.overrides, {"2": {"tone": "formal", "terms": {"ebitda": "EBITDA"}}})
        self.assertIn("[casual] EBITDA. ธนาคาร.\n\n[formal] EBITDA", state.draft)
        for text in (
            "Make paragraph 2 casual and keep XYZ in English",
            "Make it formal and make it casual",
            "Make it formal and rewrite the introduction",
            "Keep EBITDA, ROI and a missing term in English",
            "make paragraph 2 formal and change the language to German",
            'use "one" for "bank" and use "two" for "bank"',
        ):
            same = await send(text, 5)
            self.assertEqual((same.revision, same.content_revision, same.draft), (5, 5, state.draft), text)
            self.assertEqual(same.overrides, state.overrides)
            self.assertEqual(same.glossary, state.glossary)

    async def message(self, text, revision):
        key = str(len(self.events))
        await self.worker(
            self.task, self.context(edit(key, "message", {"text": text}, expected_revision=revision))
        )
        state = self.store.load("demo")
        for _ in range(3):
            if state.draft or state.phase not in {"running", "revising"}:
                break
            await self.worker(self.task, self.context())
            state = self.store.load("demo")
        event = next(e for e in self.events if e["meta"].get("conversation", {}).get("reply_to") == key)
        return state, event["message"]

    async def test_scoped_memory_protected_terms_and_selective_restore(self):
        self.task.payload["text"] = "Hello world.\n\nEBITDA thanks.\n\nEBITDA hello."
        for _ in range(3):
            await self.worker(self.task, self.context())
        first = self.store.settings("demo", 1)
        state, _ = await self.message(
            "Give the second paragraph a more executive tone but preserve EBITDA.", 0
        )
        self.assertEqual(state.overrides["2"], {"tone": "formal", "terms": {"ebitda": "EBITDA"}})
        state, _ = await self.message("Apply that to the next paragraph", 1)
        self.assertEqual(state.overrides["3"], state.overrides["2"])
        state, _ = await self.message("Use the previous tone", 2)
        self.assertEqual(state.overrides["3"]["tone"], "neutral")
        with patch.object(self.worker.render, "render", side_effect=AssertionError):
            state, _ = await self.message("Restore paragraph 2 from version 1", 3)
        self.assertEqual(state.draft, "[French] bonjour monde.\n\nEBITDA merci.\n\nEBITDA bonjour.")
        self.assertEqual((state.content_revision, state.parent_content_revision), (5, 4))
        self.assertEqual(self.store.settings("demo", 1), first)
        self.assertEqual(self.store.settings("demo", 4)["overrides"]["2"]["tone"], "formal")
        self.assertEqual(state.overrides["2"]["literal"], "EBITDA merci.")
        for invalid in (
            "restore paragraph 2 from version 10",
            "restore paragraph 0 from version 1",
            "finish",
            "apply that to the next paragraph",
        ):
            same, _ = await self.message(invalid, 4)
            self.assertEqual((same.revision, same.content_revision, same.draft), (4, 5, state.draft))

    async def test_preview_context_and_historical_references(self):
        self.task.payload["text"] = "Equity and shares.\n\nEBITDA and API."
        await self.worker(self.task, self.context())
        await self.worker(self.task, self.context())
        original = self.store.load("demo")
        state, reply = await self.message("Preview a more formal version", 0)
        self.assertIn("[formal]", reply)
        self.assertEqual((state.draft, state.revision, state.content_revision), (original.draft, 0, 1))
        state, _ = await self.message("Keep technical terms in English", 0)
        self.assertEqual(state.glossary, {"ebitda": "EBITDA", "api": "API"})
        state, _ = await self.message("Make it appropriate for the board", 1)
        self.assertEqual(state.tone, "formal")
        state, reply = await self.message(
            "Can you put back the opening from v1 without changing the rest? Why was equity translated like that?",
            2,
        )
        self.assertIn("ownership interest", reply)
        self.assertEqual(state.draft, "[French] Equity and shares.\n\n[formal] EBITDA and API.")
        state, reply = await self.message(
            "I preferred the introduction from the first version. Bring that back, keep everything else, "
            "and explain why you translated equity that way.",
            3,
        )
        self.assertIn("equity", reply)
        self.assertEqual(state.revision, 4)

    async def test_proactive_question_wake_expiration_and_manual_park(self):
        self.worker.render.intelligence = True
        self.worker.window = None
        self.worker.wake = True
        self.task.payload["text"] = "Equity."
        ctx = self.context()
        await self.worker(self.task, ctx)
        question = self.store.load("demo").question
        self.assertEqual(question["choices"], ["Ownership interest", "Fairness"])
        self.assertTrue(295000 <= ctx.defer.await_args.kwargs["delay_ms"] <= 300000)
        ctx = self.context(edit("choose", "answer", {"answer": "Fairness"}, question_id=question["id"]))
        await self.worker(self.task, ctx)
        self.assertEqual(self.store.load("demo").draft, "[French] Fairness.")
        ctx.defer.assert_awaited_once_with(delay_ms=3600000)
        await self.worker(self.task, self.context(edit("finish", "finish", expected_revision=1)))
        self.assertEqual(self.events[-1]["status"], "completed")

    async def test_no_preview_or_explanation_leaks_private_text(self):
        self.task.payload.update(approval=True, text="Confidential EBITDA.")
        await self.worker(self.task, self.context())
        for request in (
            "preview a more formal version",
            "why did you translate this?",
            "restore paragraph 1 from version 1",
            "approve",
        ):
            state, _ = await self.message(request, 0)
            self.assertEqual(state.content_revision, 0)
            self.assertFalse(state.approved)
        self.assertNotIn("Confidential", json.dumps(self.events))
        self.assertNotIn("revision_usage", json.dumps(self.events))
