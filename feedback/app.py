"""Local HTTP service and Relayna SDK feedback gateway."""

import os
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, HTTPException, WebSocket
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from grpc.aio import AioRpcError
from relayna.contracts import TaskEnvelope
from relayna.spooltail import create_spooltail_status_router, spooltail_task_event
from relayna_spooltail import CursorGapError

from .demo import (
    FEEDBACK_TOPIC,
    SERVICE,
    STATUS_TOPIC,
    TASK_TOPIC,
    AnalysisRequest,
    broker_client,
    status_events,
)

UI = Path(__file__).with_name("ui")


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with broker_client() as client:
        app.state.broker = client
        yield


app = FastAPI(title="Relayna feedback example", lifespan=lifespan)


async def authorize_feedback(websocket: WebSocket, task_id: str) -> bool:
    # This local demo gives its single user access to all tasks in the demo topic.
    return await websocket.app.state.broker.latest(TASK_TOPIC, task_id) is not None


app.include_router(
    create_spooltail_status_router(
        get_client=lambda: app.state.broker,
        task_topic=TASK_TOPIC,
        status_topic=STATUS_TOPIC,
        feedback_topic=FEEDBACK_TOPIC,
        service=SERVICE,
        spooltail_ws_url=os.getenv(
            "FEEDBACK_DEMO_BROKER_WS", "ws://127.0.0.1:19474/ws"
        ),
        authorize_feedback=authorize_feedback,
    )
)
app.mount("/ui", StaticFiles(directory=UI, check_dir=False), name="ui")


@app.get("/", include_in_schema=False)
async def index():
    return FileResponse(UI / "index.html")


@app.post("/demo/tasks", status_code=202)
async def submit(body: AnalysisRequest) -> dict[str, str]:
    task_id = f"feedback-{uuid4().hex}"
    task = TaskEnvelope(task_id=task_id, service=SERVICE, payload=body.model_dump())
    try:
        await app.state.broker.publish(TASK_TOPIC, spooltail_task_event(task))
    except AioRpcError as exc:
        raise HTTPException(503, "Spooltail could not confirm task submission") from exc
    return {"task_id": task_id}


@app.get("/demo/tasks/{task_id}/history")
async def history(task_id: str):
    client = app.state.broker
    try:
        events = [event async for event in status_events(client, task_id)]
        if not events and await client.latest(TASK_TOPIC, task_id) is None:
            raise HTTPException(404, "Task not found")
    except CursorGapError as exc:
        raise HTTPException(410, {"earliest_event_id": exc.earliest_event_id}) from exc
    except AioRpcError as exc:
        raise HTTPException(503, "Spooltail could not read task history") from exc
    return events
