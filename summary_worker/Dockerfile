FROM python:3.13-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1
COPY --from=sdk /pyproject.toml /README.md /tmp/sdk/
COPY --from=sdk /src/relayna/ /tmp/sdk/src/relayna/
COPY --from=spooltail /pyproject.toml /README.md /tmp/spooltail/
COPY --from=spooltail /src/relayna_spooltail/ /tmp/spooltail/src/relayna_spooltail/
RUN python -m pip install --no-cache-dir 'uvicorn==0.58.0' '/tmp/sdk[spooltail]' /tmp/spooltail \
    && python -c 'from relayna.spooltail.delegated import DelegatedAgentService'
COPY service.py method.json ./
CMD ["python", "-m", "uvicorn", "--factory", "service:create_app", "--host", "0.0.0.0", "--port", "8090", "--no-access-log"]
