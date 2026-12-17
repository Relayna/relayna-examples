"""Run one private service and its consumer with uvicorn service:app."""

import asyncio
import os
import re
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from secrets import compare_digest

from fastapi import Depends, FastAPI, HTTPException, Request, WebSocketException
from relayna.consumer import RetryPolicy
from rendering import Renderer
from schema import conversation, descriptor
from starlette.requests import HTTPConnection
from workflow import Checkpoints, Report, Worker


def authorized(request: HTTPConnection) -> bool:
    # Gateway checks user grants. This token authenticates the private upstream hop.
    headers = request.headers.getlist("authorization")
    expected = getattr(request.app.state, "authorization", None)
    return bool(expected) and len(headers) == 1 and compare_digest(headers[0].encode(), expected)


async def require_write_access(request: HTTPConnection):
    if request.scope["type"] == "websocket":
        # No alternate path for submitting unvalidated commands.
        raise WebSocketException(code=1008)
    if request.scope["method"] not in {"GET", "HEAD"} and not authorized(request):
        raise HTTPException(403, "Gateway authorization required")


async def authorize_interaction(request: Request, task_id: str, command: dict) -> bool:
    return authorized(request)


async def deny_ws(websocket, task_id):
    return False


def registration(service, portable):
    mode = "conversational"
    if portable:
        mode = {"report": "standard", "review": "interactive"}.get(service, "conversational")
        if os.getenv("RELAYNA_MODE", mode) != mode:
            raise ValueError(f"{service} requires RELAYNA_MODE={mode}")

    if mode == "interactive":
        return mode, descriptor("review"), None, None
    if service == "search":
        from adapter import SearchAdapter

        adapter = SearchAdapter.from_env()
        return mode, adapter.descriptor(), conversation(service), adapter
    if service in {"translate", "summarize", "filter"}:
        capabilities = conversation(service, streaming=bool(os.getenv("STREAM_KEY_FILE")))
        return mode, descriptor(service), capabilities, None
    if service == "report" or os.getenv("REST_CONFIG"):
        from rest_adapter import RestAdapter

        adapter = RestAdapter.from_env()
        if mode == "standard" and adapter.config.side_effects != "read_only":
            raise ValueError("The portable report must be read-only")
        capabilities = adapter.conversation() if mode == "conversational" else None
        return mode, adapter.descriptor(), capabilities, adapter
    raise ValueError("Unknown INTERACTIVE_SERVICE")


def create_app():
    service = os.getenv("INTERACTIVE_SERVICE", "translate")
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", service):
        raise ValueError("Invalid service name")
    portable = os.getenv("INTERACTIVE_PORTABLE", "0")
    if portable not in {"0", "1"}:
        raise ValueError("INTERACTIVE_PORTABLE must be 0 or 1")
    portable = portable == "1"
    mode, spec, capabilities, adapter = registration(service, portable)
    wake = os.getenv("WORKER_WAKE") == "1"
    retry = RetryPolicy(max_retries=3, delay_ms=1000)
    if portable:
        from relayna import FeedbackPendingError, RelaynaService

        backend = os.getenv("RELAYNA_BACKEND", "spooltail")
        runtime = RelaynaService(
            name=service,
            mode=mode,
            backend=backend,
            descriptor=spec,
            conversation=capabilities,
            side_effects=capabilities["side_effects"] if capabilities else "read_only",
            output=capabilities["output"] if capabilities else "text",
            cancellation=True,
            retry_policy=retry,
            cancel_check_seconds=None if wake else 0.25,
            authorize_interaction=authorize_interaction if mode != "standard" else None,
        )
        router = runtime.router()
    else:
        # Legacy SDK revisions predate RelaynaService and expose the native client.
        from relayna.spooltail import (
            SpooltailTaskConsumer,
            SpooltailTaskContext,
            create_spooltail_status_router,
        )
        from relayna_spooltail import FeedbackPendingError, SpooltailClient

        topics = {
            "task_topic": f"{service}.tasks",
            "status_topic": f"{service}.status",
            "feedback_topic": f"{service}.feedback",
            "cancel_topic": f"{service}.cancel",
        }
        router = create_spooltail_status_router(
            get_client=lambda: app.state.client,
            service=service,
            spooltail_ws_url=os.getenv("SPOOLTAIL_WS_URL", "ws://spooltail:7474/ws"),
            authorize_feedback=deny_ws,
            interaction=spec,
            conversation=capabilities,
            authorize_interaction=authorize_interaction,
            **topics,
        )

    @asynccontextmanager
    async def lifespan(app):
        token = Path(os.environ["INTERACTIVE_AUTH_FILE"]).read_bytes().strip()
        if not re.fullmatch(rb"[!-~]+", token):
            raise ValueError("Invalid Gateway token")
        app.state.authorization = b"Bearer " + token
        directory = Path(os.getenv("INTERACTIVE_STATE_DIR", "/state"))
        directory.mkdir(parents=True, exist_ok=True)
        filename = f"{service}.{backend}.sqlite3" if portable else f"{service}.sqlite3"
        policy = os.getenv("INTERACTIVE_WINDOW_SECONDS", "manual").strip().lower()
        window = None if policy == "manual" else float(policy)
        connection = (
            runtime
            if portable
            else SpooltailClient(os.getenv("SPOOLTAIL_TARGET", "spooltail:7443"), tls=False)
        )
        with Checkpoints(directory / filename) as checkpoints:
            async with connection as client, Renderer(service, adapter) as render:
                await client.ping()
                app.state.client = client
                if mode == "standard":
                    handler = Report(spec, checkpoints, render)
                else:
                    handler = Worker(
                        spec,
                        checkpoints,
                        render,
                        window,
                        latest=client.latest if portable else partial(client.latest, topics["status_topic"]),
                        capabilities=capabilities,
                        wake=wake,
                        review=mode == "interactive",
                        pending_error=FeedbackPendingError,
                    )
                if portable:
                    worker = runtime
                    run = worker.run_forever(handler)
                else:
                    worker = SpooltailTaskConsumer(
                        client=client,
                        handler=handler,
                        group=f"{service}.workers",
                        cancel_check_seconds=None
                        if wake and hasattr(SpooltailTaskContext, "stream_with_feedback")
                        else 0.25,
                        retry_policy=retry,
                        **topics,
                    )
                    run = worker.run_forever(claim_wait_ms=500)
                async with asyncio.TaskGroup() as tasks:
                    app.state.worker = tasks.create_task(run)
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

    app.include_router(router)
    return app


app = create_app()
