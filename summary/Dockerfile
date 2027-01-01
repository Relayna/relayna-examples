FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 OPENAI_AGENTS_DISABLE_TRACING=1
WORKDIR /app
COPY requirements.txt .
RUN python -m pip install --no-cache-dir -q -r requirements.txt
ARG SUMMARY_MODEL=approved-model
ENV SUMMARY_MODEL=${SUMMARY_MODEL}
COPY --chmod=0555 agent.py /opt/relayna-cell/task
USER 65532:65532
RUN python -c 'from agents import Agent, OpenAIChatCompletionsModel, Runner; from openai import AsyncOpenAI'
