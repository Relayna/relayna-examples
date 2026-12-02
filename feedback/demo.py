"""Task input and shared Spooltail configuration for the feedback example."""

import os
import re
from collections.abc import AsyncIterator
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator
from relayna_spooltail import SpooltailClient

TASK_TOPIC = "feedback-demo.tasks"
STATUS_TOPIC = "feedback-demo.status"
FEEDBACK_TOPIC = "feedback-demo.feedback"
SERVICE = "feedback-demo"
STEPS = 8
WORD = re.compile(r"\w+(?:['’]\w+)*")


class FocusTerms(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    focus_terms: list[str] = Field(max_length=8)

    @field_validator("focus_terms")
    @classmethod
    def normalize(cls, values: list[str]) -> list[str]:
        terms = [term.strip().casefold() for term in values]
        if any(len(term) > 40 or WORD.fullmatch(term) is None for term in terms):
            raise ValueError("Use single words of 1–40 characters as focus terms")
        return list(dict.fromkeys(terms))


class AnalysisRequest(FocusTerms):
    text: str = Field(max_length=20_000)

    @field_validator("text")
    @classmethod
    def require_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Enter some text to analyze")
        return value


def broker_client() -> SpooltailClient:
    return SpooltailClient(
        os.getenv("FEEDBACK_DEMO_GRPC", "127.0.0.1:19443"), tls=False
    )


async def status_events(
    client: SpooltailClient, task_id: str
) -> AsyncIterator[dict[str, Any]]:
    after = None
    while records := await client.history(STATUS_TOPIC, task_id, after=after):
        for record in records:
            yield record.event
        after = records[-1].event["event_id"]
