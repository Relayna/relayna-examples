"""Run one private service and its Spooltail consumer with uvicorn service:app."""

import asyncio
import os
import re
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from secrets import compare_digest

from fastapi import Depends, FastAPI, HTTPException, Request
from relayna.consumer import RetryPolicy
from relayna.spooltail import SpooltailTaskConsumer, SpooltailTaskContext, create_spooltail_status_router
from relayna_spooltail import SpooltailClient
from rendering import Renderer
from schema import conversation, descriptor
from starlette.requests import HTTPConnection
from workflow import Checkpoints, Worker


def authorized(request: HTTPConnection) -> bool:
    # Gateway checks user grants. This token authenticates the private upstream hop.
    headers = request.headers.getlist("authorization")
    return len(headers) == 1 and compare_digest(headers[0].encode(), request.app.state.authorization)


async def require_write_access(request: HTTPConnection):
    if (
        request.scope["type"] == "http"
        and request.scope["method"] not in {"GET", "HEAD"}
        and not authorized(request)
    ):
        raise HTTPException(403, "Gateway authorization required")


async def authorize_interaction(request: Request, task_id: str, command: dict) -> bool:
    return authorized(request)


async def deny_ws(websocket, task_id):
    # No alternate path for submitting unvalidated commands.
    return False


def create_app():
    service = os.getenv("INTERACTIVE_SERVICE", "translate")
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", service):
        raise ValueError("Invalid service name")
    adapter = None
    if service == "search":
        from adapter import SearchAdapter

        adapter = SearchAdapter.from_env()
    elif service not in {"translate", "summarize", "filter"} and (
        service == "report" or os.getenv("REST_CONFIG")
    ):
        from rest_adapter import RestAdapter

        adapter = RestAdapter.from_env()
    capabilities = (
        adapter.conversation()
        if adapter and service != "search"
        else conversation(service, streaming=bool(os.getenv("STREAM_KEY_FILE")))
    )
    spec = adapter.descriptor() if adapter else descriptor(service)
    topics = {
        "task_topic": f"{service}.tasks",
        "status_topic": f"{service}.status",
        "feedback_topic": f"{service}.feedback",
        "cancel_topic": f"{service}.cancel",
    }

    @asynccontextmanager
    async def lifespan(app):
        token = Path(os.environ["INTERACTIVE_AUTH_FILE"]).read_bytes().strip()
        if not token:
            raise ValueError("Empty Gateway token")
        app.state.authorization = b"Bearer " + token
        directory = Path(os.getenv("INTERACTIVE_STATE_DIR", "/state"))
        directory.mkdir(parents=True, exist_ok=True)
        target = os.getenv("SPOOLTAIL_TARGET", "spooltail:7443")
        policy = os.getenv("INTERACTIVE_WINDOW_SECONDS", "manual").strip().lower()
        window = None if policy == "manual" else float(policy)
        wake = os.getenv("WORKER_WAKE") == "1"
        with Checkpoints(directory / f"{service}.sqlite3") as checkpoints:
            async with SpooltailClient(target, tls=False) as client, Renderer(service, adapter) as render:
                await client.ping()
                app.state.client = client
                worker = SpooltailTaskConsumer(
                    client=client,
                    handler=Worker(
                        spec,
                        checkpoints,
                        render,
                        window,
                        latest=partial(client.latest, topics["status_topic"]),
                        capabilities=capabilities,
                        wake=wake,
                    ),
                    group=f"{service}.workers",
                    cancel_check_seconds=None
                    if wake and hasattr(SpooltailTaskContext, "stream_with_feedback")
                    else 0.25,
                    retry_policy=RetryPolicy(max_retries=3, delay_ms=1000),
                    **topics,
                )
                async with asyncio.TaskGroup() as tasks:
                    app.state.worker = tasks.create_task(worker.run_forever(claim_wait_ms=500))
                    try:
                        yield
                    finally:
                        worker.stop()

    app = FastAPI(lifespan=lifespan, dependencies=[Depends(require_write_access)])

    @app.get("/healthz")
    async def health():
        if app.state.worker.done():
            raise HTTPException(503, "Worker unavailable")
        await app.state.client.ping()
        return {"service": service}

    app.include_router(
        create_spooltail_status_router(
            get_client=lambda: app.state.client,
            service=service,
            spooltail_ws_url=os.getenv("SPOOLTAIL_WS_URL", "ws://spooltail:7474/ws"),
            authorize_feedback=deny_ws,
            interaction=spec,
            conversation=capabilities,
            authorize_interaction=authorize_interaction,
            **topics,
        )
    )
    return app


app = create_app()
