"""Read-only synthetic document API for loopback tests."""

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

app = FastAPI(title="Synthetic document metadata")

TITLES = {"doc-7": "Lunar garden", "doc-8": "Orbit atlas"}


class DocumentLookup(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    document_id: str = Field(min_length=1, max_length=64)


class DocumentMetadata(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    title: str = Field(min_length=1)


@app.post("/metadata")
def metadata(lookup: DocumentLookup) -> DocumentMetadata:
    """Read the public title of a synthetic document."""
    title = TITLES.get(lookup.document_id)
    if title is None:
        raise HTTPException(404, "Document not found")
    return DocumentMetadata(title=title)
