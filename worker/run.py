"""Submit, execute, and replay a text task using the native Spooltail client."""

import argparse
import asyncio
import json
from uuid import uuid4

from relayna.contracts import TaskEnvelope
from relayna.spooltail import SpooltailTaskConsumer, spooltail_task_event
from relayna_spooltail import SpooltailClient

from text_agent import analyze


async def handle(task, context):
    await context.publish_status(status="processing")
    await context.publish_status(status="completed", result=analyze(task.payload))


async def run(text, target, tls):
    task_id = f"text-{uuid4().hex}"
    task_topic = f"{task_id}.work"
    status_topic = f"{task_id}.status"
    task = TaskEnvelope(task_id=task_id, payload={"text": text})
    async with SpooltailClient(target, tls=tls) as client:
        await client.publish(task_topic, spooltail_task_event(task))
        worker = SpooltailTaskConsumer(
            client=client,
            handler=handle,
            task_topic=task_topic,
            status_topic=status_topic,
            group="text-analysis",
        )
        await worker.run_once()
        latest = await client.latest(status_topic, task_id)
        if latest is None or latest.event["status"] != "completed":
            raise RuntimeError("The worker did not complete the text task")
        history = [record.event for record in await client.history(status_topic, task_id)]
        return {"task_id": task_id, "result": latest.event["result"], "history": history}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("text")
    parser.add_argument("--target", default="127.0.0.1:17443")
    parser.add_argument("--tls", action="store_true")
    args = parser.parse_args()
    print(json.dumps(asyncio.run(run(args.text, args.target, args.tls)), indent=2))
