#!/usr/local/bin/python3
"""One synthetic document per isolated Cell attempt."""

import asyncio
import json
import logging
import os
from pathlib import Path
import sys

DOCUMENTS = {
    "doc-7": "Lunar garden. Seedlings grew under simulated moonlight. The gardeners recorded growth each morning.",
    "doc-8": "Orbit atlas. The team mapped three imaginary moons. Their atlas shows the path of each moon.",
}


def document(payload):
    if not isinstance(payload, dict) or set(payload) != {"document_id"}:
        raise ValueError("Expected a document ID")
    return DOCUMENTS[payload["document_id"]]


async def summarize(text):
    # The trusted launcher enforces isolation. Refuse accidental direct execution.
    if os.getuid() != 65532 or not Path("/cell-init").is_file() or not os.getenv("HTTP_PROXY"):
        raise RuntimeError("Cell task inference required")

    import httpx2
    from agents import Agent, ModelSettings, OpenAIChatCompletionsModel, Runner, RunConfig, set_tracing_disabled
    from openai import AsyncOpenAI

    set_tracing_disabled(True)
    async with AsyncOpenAI(
        api_key="unused",
        base_url="http://task-inference.cell/v1",
        max_retries=0,
        http_client=httpx2.AsyncClient(proxy=os.environ["HTTP_PROXY"], trust_env=False, timeout=40),
    ) as client:
        agent = Agent(
            name="Document summary",
            instructions="Summarize the supplied document in one short sentence. Return only that sentence.",
            model=OpenAIChatCompletionsModel(model=os.environ["SUMMARY_MODEL"], openai_client=client),
            model_settings=ModelSettings(max_tokens=128),
        )
        result = await Runner.run(
            agent, text, max_turns=1, run_config=RunConfig(tracing_disabled=True, trace_include_sensitive_data=False)
        )
        output = result.final_output
        if not isinstance(output, str) or not output.strip():
            raise ValueError("Empty summary")
        return {"text": output.strip()}


def main():
    logging.disable(logging.CRITICAL)
    try:
        result = asyncio.run(summarize(document(json.load(sys.stdin))))
    except Exception:
        print("Summary unavailable", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
