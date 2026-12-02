"""Verify feedback, reconnect and lease recovery against a dedicated running broker."""

import asyncio
import os
import sys
from contextlib import asynccontextmanager

import httpx
from relayna.spooltail import SpooltailFeedbackError, SpooltailFeedbackSession

from .demo import FEEDBACK_TOPIC, STATUS_TOPIC, TASK_TOPIC


@asynccontextmanager
async def process(*args, **env):
    child = await asyncio.create_subprocess_exec(
        sys.executable, "-m", *args, env=os.environ | env
    )
    try:
        yield child
    finally:
        if child.returncode is None:
            child.terminate()
            try:
                await asyncio.wait_for(child.wait(), timeout=5)
            except TimeoutError:
                child.kill()
                await child.wait()


async def ready(http):
    async with asyncio.timeout(10):
        while True:
            try:
                result = await http.get("/relayna/capabilities")
                result.raise_for_status()
                return
            except httpx.ConnectError:
                await asyncio.sleep(0.1)


async def history(http, task_id):
    response = await http.get(f"/demo/tasks/{task_id}/history")
    response.raise_for_status()
    return response.json()


async def wait_checkpoint(http, task_id, revision):
    async with asyncio.timeout(15):
        while True:
            for event in await history(http, task_id):
                if event["status"] == "failed":
                    raise AssertionError(event)
                if (
                    event["status"] == "processing"
                    and event["meta"]["revision"] == revision
                ):
                    return event
            await asyncio.sleep(0.05)


async def watch_completion(session, task_id, after):
    events = []
    rejected_during_finalization = False
    async with asyncio.timeout(25):
        async for frame in session.watch(task_id, after=after):
            if frame["type"] == "ready":
                continue
            assert frame["type"] == "status", frame
            event = frame["data"]
            events.append(event)
            if event["status"] == "finalizing":
                try:
                    await session.send_feedback(
                        task_id,
                        {"focus_terms": ["late"]},
                        feedback_id="sealed",
                    )
                except SpooltailFeedbackError as exc:
                    assert exc.status == 409 and "closed for finalization" in str(
                        exc
                    ), exc
                    rejected_during_finalization = True
                else:
                    raise AssertionError(
                        "A new feedback ID was accepted during finalization"
                    )
    assert rejected_during_finalization
    assert events and events[-1]["status"] == "completed", events
    return events


async def verify():
    host = "127.0.0.1"
    port = os.getenv("FEEDBACK_DEMO_VERIFY_PORT", "18481")
    base = f"http://{host}:{port}"
    server = (
        "uvicorn",
        "feedback.app:app",
        "--host",
        host,
        "--port",
        port,
        "--log-level",
        "warning",
    )
    text = "Wind sun wind. Rain wind sun. Rain arrives."
    async with httpx.AsyncClient(base_url=base) as http:
        async with process(*server):
            await ready(http)
            async with process(
                "feedback.worker", FEEDBACK_DEMO_STEP_SECONDS="1"
            ) as worker:
                response = await http.post(
                    "/demo/tasks", json={"text": text, "focus_terms": ["sun"]}
                )
                assert response.status_code == 202, response.text
                task_id = response.json()["task_id"]
                await wait_checkpoint(http, task_id, revision=0)
                url = f"ws://{host}:{port}/tasks/{task_id}/feedback/ws"

                def session():
                    return SpooltailFeedbackSession(
                        url,
                        task_topic=TASK_TOPIC,
                        status_topic=STATUS_TOPIC,
                        feedback_topic=FEEDBACK_TOPIC,
                    )

                async with session() as feedback:
                    receipt = await feedback.send_feedback(
                        task_id,
                        {"focus_terms": ["WIND", "rain"]},
                        feedback_id="replace",
                    )
                    await feedback.send_feedback(
                        task_id, {"focus_terms": ["two words"]}, feedback_id="invalid"
                    )
                checkpoint = await wait_checkpoint(http, task_id, revision=1)
                assert (
                    0 < checkpoint["meta"]["step"] < checkpoint["meta"]["total_steps"]
                ), checkpoint
                # SIGKILL leaves the current delivery unacknowledged so the real lease must expire.
                worker.kill()
                await worker.wait()

        async with process(*server):
            await ready(http)
            assert any(
                event["event_id"] == checkpoint["event_id"]
                for event in await history(http, task_id)
            )
            async with (
                process("feedback.worker", FEEDBACK_DEMO_STEP_SECONDS="0.75"),
                session() as feedback,
            ):
                events = await watch_completion(
                    feedback, task_id, after=checkpoint["event_id"]
                )
                completed = events[-1]
                assert all(
                    event["event_id"] != checkpoint["event_id"] for event in events
                )
                resumed = next(
                    event for event in events if event["meta"].get("resumed")
                )
                assert resumed["meta"]["step"] == checkpoint["meta"]["step"], resumed
                assert resumed["attempt_id"] != checkpoint["attempt_id"], resumed
                assert completed["result"] == {
                    "focus_terms": ["wind", "rain"],
                    "term_counts": {"wind": 3, "rain": 2},
                    "word_count": 8,
                    "character_count": len(text),
                    "revision": 1,
                }, completed
                finalizing = events[-2]
                assert finalizing["status"] == "finalizing", finalizing
                finalization_id = completed["meta"]["finalization_id"]
                assert (
                    finalization_id
                    and finalizing["meta"]["finalization_id"] == finalization_id
                ), finalizing
                replay = await feedback.send_feedback(
                    task_id,
                    {"focus_terms": ["WIND", "rain"]},
                    feedback_id="replace",
                )
                assert replay == receipt, (replay, receipt)
                try:
                    await feedback.send_feedback(
                        task_id, {"focus_terms": ["late"]}, feedback_id="late"
                    )
                except SpooltailFeedbackError as exc:
                    assert exc.status == 409, (exc.status, str(exc))
                else:
                    raise AssertionError(
                        "A new feedback ID was accepted after completion"
                    )

            retained = await history(http, task_id)
            outcomes = [
                event["meta"]["spooltail_feedback"]
                for event in retained
                if event["status"] == "feedback"
            ]
            assert [
                (outcome["feedback_id"], outcome["disposition"]) for outcome in outcomes
            ] == [
                ("replace", "applied"),
                ("invalid", "rejected"),
            ], outcomes
            assert {event["task_id"] for event in retained} == {task_id}
            print(
                f"Verified {task_id}: applied and rejected outcomes, lease recovery, HTTP and WebSocket replay, "
                "changed result, seal event, identical receipt, and late feedback rejected with 409."
            )


if __name__ == "__main__":
    asyncio.run(verify())
