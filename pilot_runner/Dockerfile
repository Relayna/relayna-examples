FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 OPENAI_AGENTS_DISABLE_TRACING=1
WORKDIR /app
COPY summary/requirements.txt .
RUN python -m pip install --no-cache-dir -q -r requirements.txt
RUN mkdir -p /opt/relayna-cell && chmod 0755 /opt/relayna-cell
COPY --chmod=0444 pilot_runner/plan.py /opt/relayna-cell/plan.py
COPY --chmod=0555 pilot_runner/agent.py /opt/relayna-cell/task
USER 65532:65532
RUN test -x /opt/relayna-cell/task && test -r /opt/relayna-cell/plan.py && python -c 'from agents import Agent, OpenAIChatCompletionsModel, Runner; from openai import AsyncOpenAI'
