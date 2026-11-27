FROM python:3.13-slim
WORKDIR /app
COPY text_agent.py .
COPY --chmod=0555 CellTask /opt/relayna-cell/task
USER 65532:65532
