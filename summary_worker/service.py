"""Trusted HTTP and Spooltail supervisor. The agent exists only in the Cell image."""

import asyncio
from contextlib import asynccontextmanager
import os
from pathlib import Path

from fastapi import FastAPI
from relayna.methods import MethodDescriptor
from relayna.spooltail import SpooltailCellProfile
from relayna.spooltail.delegated import DelegatedAgentService


def create_app():
    method = MethodDescriptor.model_validate_json(Path(__file__).with_name("method.json").read_bytes())
    launcher = Path("/run/relayna-cell/cell-task")
    socket = launcher.with_name("api.sock")
    if not launcher.is_file() or not os.access(launcher, os.X_OK) or not socket.is_socket():
        raise RuntimeError("Cell launcher and operator socket required")
    if os.getenv("CELL_TEST_UNAVAILABLE") == "1":
        socket = launcher.with_name("unavailable.sock")
        if socket.exists():
            raise RuntimeError("The negative control requires a missing socket")
    key = Path(os.environ["SERVICE_KEY_FILE"]).read_text().strip()
    if not key:
        raise ValueError("Empty service credential")
    profile = SpooltailCellProfile(
        launcher=str(launcher),
        socket_path=str(socket),
        image=os.environ["CELL_IMAGE"],
        timeout_seconds=90,
        inference=True,
    )
    service = DelegatedAgentService(
        method=method,
        gateway_origin=os.environ["GATEWAY_ORIGIN"],
        worker_key=key,
        profile=profile,
        allow_internal_http=os.getenv("ALLOW_INTERNAL_HTTP") == "1",
        delay_seconds=int(os.getenv("DELAY_SECONDS", "0")),
        checkpoint_pause_seconds=int(os.getenv("CHECKPOINT_PAUSE_SECONDS", "0")),
    )

    @asynccontextmanager
    async def lifespan(app):
        async with service, asyncio.TaskGroup() as group:
            group.create_task(service.run_forever())
            try:
                yield
            finally:
                service.stop()

    app = FastAPI(lifespan=lifespan, openapi_url=None)
    app.include_router(service.router())
    return app
