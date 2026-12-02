"""Run the leased SDK worker with incremental, steerable text analysis."""

import asyncio
import logging
import os
from collections import Counter
from math import isfinite

from pydantic import ValidationError
from relayna.contracts import TaskEnvelope
from relayna.spooltail import SpooltailTaskConsumer, SpooltailTaskContext
from relayna_spooltail import FeedbackPendingError, SpooltailClient

from .demo import (
    FEEDBACK_TOPIC,
    STATUS_TOPIC,
    STEPS,
    TASK_TOPIC,
    WORD,
    AnalysisRequest,
    FocusTerms,
    broker_client,
    status_events,
)


async def analyze(
    task: TaskEnvelope,
    context: SpooltailTaskContext,
    client: SpooltailClient,
    step_seconds: float,
):
    request = AnalysisRequest.model_validate(task.payload)
    focus_terms = request.focus_terms
    revision = 0
    cursor = None
    step = 0
    reported = set()

    if context.redelivered:
        async for event in status_events(client, task.task_id):
            if event["status"] == "processing":
                step = event["meta"]["step"]
            elif event["status"] == "feedback":
                reported.add(event["meta"]["spooltail_feedback"]["feedback_id"])

    words = WORD.findall(request.text)
    counts = Counter(word.casefold() for word in words[: len(words) * step // STEPS])

    async def resolve_feedback():
        nonlocal cursor, focus_terms, revision
        while updates := await context.feedback_history(after=cursor):
            for update in updates:
                try:
                    replacement = FocusTerms.model_validate(update.payload)
                except ValidationError:
                    if update.feedback_id not in reported:
                        await context.publish_feedback_outcome(
                            update.feedback_id,
                            "rejected",
                            revision=revision,
                            reason="Send up to eight focus terms, each a single word of 1–40 characters.",
                        )
                else:
                    focus_terms = replacement.focus_terms
                    revision += 1
                    if update.feedback_id not in reported:
                        await context.publish_feedback_outcome(
                            update.feedback_id, "applied", revision=revision
                        )
                cursor = update.feedback_id

    async def checkpoint():
        await context.publish_status(
            status="processing",
            meta={
                "step": step,
                "total_steps": STEPS,
                "focus_terms": focus_terms,
                "revision": revision,
                "resumed": context.redelivered,
            },
        )

    await resolve_feedback()
    await checkpoint()
    while step < STEPS:
        await asyncio.sleep(step_seconds)
        start = len(words) * step // STEPS
        step += 1
        end = len(words) * step // STEPS
        counts.update(word.casefold() for word in words[start:end])
        await resolve_feedback()
        await checkpoint()

    # The broker atomically checks the cursor and closes admission. Drain again if a send won the race.
    while True:
        try:
            finalization_id = await context.seal_feedback(after=cursor)
            break
        except FeedbackPendingError:
            await resolve_feedback()

    await context.publish_status(
        status="finalizing", meta={"finalization_id": finalization_id}
    )
    # Let the browser observe the sealed phase before the report is published.
    await asyncio.sleep(step_seconds)
    await context.publish_status(
        status="completed",
        meta={"finalization_id": finalization_id},
        result={
            "focus_terms": focus_terms,
            "term_counts": {term: counts[term] for term in focus_terms},
            "word_count": len(words),
            "character_count": len(request.text),
            "revision": revision,
        },
    )


async def main():
    step_seconds = float(os.getenv("FEEDBACK_DEMO_STEP_SECONDS", "2.25"))
    if not isfinite(step_seconds) or step_seconds <= 0:
        raise ValueError("FEEDBACK_DEMO_STEP_SECONDS must be finite and positive")

    async with broker_client() as client:

        async def handle(task: TaskEnvelope, context: SpooltailTaskContext):
            await analyze(task, context, client, step_seconds)

        worker = SpooltailTaskConsumer(
            client=client,
            handler=handle,
            task_topic=TASK_TOPIC,
            status_topic=STATUS_TOPIC,
            feedback_topic=FEEDBACK_TOPIC,
            group="feedback-demo.workers",
            lease_ms=5_000,
        )
        logging.getLogger(__name__).info("Waiting for Relayna feedback tasks")
        await worker.run_forever()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
