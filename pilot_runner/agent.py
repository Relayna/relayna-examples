#!/usr/local/bin/python3
"""One decision in a fresh Cell. Only the trusted supervisor can use grants."""

import asyncio
import json
import logging
import os
import sys
from pathlib import Path

if __package__:
    from .plan import INSTRUCTIONS, action, prompt
else:
    from plan import INSTRUCTIONS, action, prompt


def unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("Duplicate key")
    return dict(pairs)


async def decide(snapshot):
    if (
        os.getuid() != 65532
        or not Path("/cell-init").is_file()
        or not os.getenv("HTTP_PROXY")
    ):
        raise RuntimeError("Cell task inference required")

    import httpx2
    from agents import (
        Agent,
        ModelSettings,
        OpenAIChatCompletionsModel,
        RunConfig,
        Runner,
        set_tracing_disabled,
    )
    from openai import AsyncOpenAI

    set_tracing_disabled(True)
    async with AsyncOpenAI(
        api_key="unused",
        base_url="http://task-inference.cell/v1",
        max_retries=0,
        http_client=httpx2.AsyncClient(
            proxy=os.environ["HTTP_PROXY"], trust_env=False, timeout=20
        ),
    ) as client:
        agent = Agent(
            name="Pilot Runner",
            instructions=INSTRUCTIONS,
            model=OpenAIChatCompletionsModel(
                model="approved-model", openai_client=client
            ),
            model_settings=ModelSettings(max_tokens=64, temperature=0),
        )
        result = await Runner.run(
            agent,
            prompt(snapshot),
            max_turns=1,
            run_config=RunConfig(
                tracing_disabled=True, trace_include_sensitive_data=False
            ),
        )
        proposal = json.loads(result.final_output, object_pairs_hook=unique)
        return {"action": action(proposal, snapshot["available"])}


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        print(json.dumps(asyncio.run(decide(json.load(sys.stdin)))))
    except Exception:  # noqa: BLE001 - never expose provider or credential details
        sys.exit("Planner unavailable")
