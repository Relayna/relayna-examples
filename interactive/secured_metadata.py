"""Serve the synthetic lookup behind a dedicated Gateway service credential."""

import os
from pathlib import Path
from secrets import compare_digest

from fastapi import Depends, FastAPI, HTTPException, Request

from metadata_service import metadata


def create_app():
    key = Path(os.environ["SERVICE_KEY_FILE"]).read_text().strip()
    if not key or not key.isascii() or any(char.isspace() for char in key):
        raise ValueError("Invalid service credential file")
    expected = f"Bearer {key}".encode("ascii")

    def authenticate(request: Request):
        values = request.headers.getlist("authorization")
        if len(values) != 1 or not compare_digest(values[0].encode("latin-1"), expected):
            raise HTTPException(401, "Service credential required")

    app = FastAPI(openapi_url=None, dependencies=[Depends(authenticate)])
    app.post("/metadata")(metadata)
    return app
