# Run a service on either backend

The portable preview runs the same Python handlers on Spooltail or
RabbitMQ with Redis. Start with **review**. It needs no model or HTTP
upstream. Submit a short string, restart the worker while it waits, then
approve the original task.

| `INTERACTIVE_SERVICE` | `RELAYNA_MODE` | Input and expected behavior |
| --- | --- | --- |
| `report` | `standard` | `{"text":"Solar."}` produces `# Research brief\n\nSolar.` in `result.text`. Optional `title` replaces the heading. No interaction endpoint. |
| `review` | `interactive` | `{"text":"Solar."}` waits for approval. Approval returns exactly `Solar.`. Declining or timing out fails with no result. |
| `translate` | `conversational` | `{"text":"Hello world.","language":"French"}` yields an editable `[French] bonjour monde.` draft offline. |
| `summarize` | `conversational` | `{"text":"One. Two.","bullets":1}` yields an editable `- One.` draft offline. |
| `search` | `conversational` | `{"query":"Solar"}` returns four sample sources immediately. |
| `filter` | `conversational` | Copy the search result's JSON string into `text`. Expect three distinct sources immediately. |

These are read-only examples with graceful cancellation. Search and filter
have no edit actions. Use Deploy's private fixture for search and report
and set `REST_CONFIG` to the path of `interactive/rest.json` for report.
The [adapter guide](https://github.com/Relayna/relayna-examples/blob/feat/portable-services/interactive/ADAPTER.md)
explains the mappings. Use synthetic inputs. The broker, Redis and SQLite
can retain the original material even when public results are withheld.

## Install the preview

From the root of the Examples `feat/portable-services` checkout, use Git,
uv and Python 3.13. The SDK preview branch supplies `RelaynaService` and
`FeedbackPendingError`. The ordinary [worker](worker.md) keeps its release
pins. Without `INTERACTIVE_PORTABLE=1`, the existing conversational stack
continues to use its native Spooltail router and checkpoint files.

```sh
mkdir -p .local
git clone --branch feat/portable-services https://github.com/Relayna/relayna-sdk.git .local/sdk
uv venv --python 3.13
. .venv/bin/activate
uv pip install .local/sdk -r interactive/requirements.txt
```

Choose **one** backend for this service. Keep brokers private. Use a
separate project and empty state for tests. Never attach a test worker to
a live queue or switch the backend under running tasks.

### Spooltail (preview default)

Install the optional client. For a disposable local broker, use a Rust
toolchain and C compiler. Run the broker in a separate terminal from the
Examples root. Pick unused loopback ports and a fresh data directory.

```sh
git clone https://github.com/Relayna/relayna-spooltail.git .local/spooltail
git -C .local/spooltail checkout ab97cbfb452300d3174d6644e8d2054ec8efb714
uv pip install .local/spooltail/python
cargo build --locked --manifest-path .local/spooltail/Cargo.toml
SPOOLTAIL_DATA="$PWD/.local/broker" SPOOLTAIL_LISTEN=127.0.0.1:17474 \
  SPOOLTAIL_GRPC_LISTEN=127.0.0.1:17443 SPOOLTAIL_GRPC_TLS=off \
  SPOOLTAIL_WAKE_DEFERRED=1 .local/spooltail/target/debug/spooltail
```

In the service terminal with the virtual environment active, run

```sh
export RELAYNA_BACKEND=spooltail
export SPOOLTAIL_TARGET=127.0.0.1:17443 SPOOLTAIL_WS_URL=ws://127.0.0.1:17474/ws
```

### RabbitMQ and Redis

Use the base installation alone. It needs no native client or gRPC.
Provision an isolated RabbitMQ 4 virtual host with permission to declare
and use queues, and a dedicated Redis 7 instance with persistence (AOF).
Put one full connection URL in each owner-only file. Use an AMQP URL
including the virtual host and a Redis URL including the database. Keep
credentials out of shell history and unset any direct URL overrides.

```sh
unset RELAYNA_AMQP_URL RELAYNA_REDIS_URL
export RELAYNA_BACKEND=rabbitmq_redis
export RELAYNA_AMQP_URL_FILE="$PWD/.local/service.amqp"
export RELAYNA_REDIS_URL_FILE="$PWD/.local/service.redis"
```

RabbitMQ carries deliveries. Redis retains task state and history.
Preserve both with the worker's SQLite volume across restarts.

## Start review

Run from the Examples root after selecting a backend. Generate a private
test credential once. With Gateway, mount its service-specific upstream
token file instead. Use a single Uvicorn process per service.

```sh
umask 077
python -c 'import secrets; open(".local/review.key", "x").write(secrets.token_hex(32))'
export INTERACTIVE_AUTH_FILE="$PWD/.local/review.key"
export INTERACTIVE_STATE_DIR="$PWD/.local/state"
export INTERACTIVE_PORTABLE=1 INTERACTIVE_SERVICE=review RELAYNA_MODE=interactive
export WORKER_WAKE=1 INTERACTIVE_WINDOW_SECONDS=manual
uvicorn --app-dir interactive service:app --host 127.0.0.1 --port 28193
```

Expect `GET /healthz` to return `{"service":"review"}`. All writes require
one matching bearer header. Missing or empty credentials stop startup.
GETs, including task data, are readable on this private network for Studio.
Expose only an authorized application path. Through Gateway, prefix task
routes with `/services/review` and use a scoped client key. Check ownership
of the task and any parents in the calling application.

## Submit, restart and decide

Open a second terminal at the Examples root. Activate the environment and
start a Python session with `. .venv/bin/activate` and `python`. Keep the
printed ID even if the request times out.

```python
import time
from pathlib import Path
from uuid import uuid4
import httpx

key = Path(".local/review.key").read_text().strip()
http = httpx.Client(base_url="http://127.0.0.1:28193", trust_env=False,
                    headers={"Authorization": "Bearer " + key})
task = "review~" + uuid4().hex
print(task)
body = {"task_id": task, "payload": {"text": "Synthetic sample."}}
receipt = http.post("/tasks", json=body).raise_for_status().json()
assert receipt["task_id"] == task
```

Read status until the question appears. An initial 404 can mean the worker
has yet to publish its first event. If desired, stop Uvicorn with Ctrl+C
and repeat just the Uvicorn command with the same environment. Leave the
broker and state directory intact.

```python
def wait_for(*statuses):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        response = http.get(f"/status/{task}")
        if response.status_code != 404:
            event = response.raise_for_status().json()["event"]
            if event["status"] in statuses:
                return event
        time.sleep(0.25)
    raise TimeoutError(f"Check history for {task}")

event = wait_for("waiting_for_approval")
assert event["task_id"] == task and event["status"] == "waiting_for_approval"
assert "result" not in event
state = event["meta"]["interaction"]
print(state["question"]["prompt"], state["allowed_actions"])
```

Expect the actions `approve` and `cancel`. To release this exact input,
send the following decision once. To decline, use `False` instead.

```python
decision = {"interaction_id": uuid4().hex, "action": "approve",
            "question_id": state["question"]["id"], "expected_revision": state["revision"],
            "input": {"approved": True}}
reply = http.post(f"/tasks/{task}/interactions", json=decision).raise_for_status()
assert reply.status_code == 202 and reply.json()["status"] == "received"
```

A receipt confirms storage. Read history again until terminal. Expect a
`feedback` event with `disposition` set to `applied`, then `completed` at
interaction revision 1 with `result.text` equal to `Synthetic sample.`.
There is no draft, preview or Finish. The question expires after five
minutes. A stale or mismatched reply cannot authorize another revision.

```python
terminal = wait_for("completed", "failed", "cancelled")
assert terminal["task_id"] == task
events = http.get(f"/history/{task}").raise_for_status().json()["events"]
print([(e["task_id"], e["status"], e.get("result")) for e in events])
```

## HTTP contract and recovery

Use `GET /openapi.json` on the running instance for its route schemas.
The [SDK OpenAPI contract](https://github.com/Relayna/relayna-protocol/blob/feat/portable-services/contracts/v1.0/openapi.yaml)
and [Gateway OpenAPI contract](https://github.com/Relayna/relayna-protocol/blob/feat/portable-services/contracts/v1.0/gateway.openapi.yaml)
describe both sides of the proxy. The [developer guide](https://github.com/Relayna/relayna-protocol/blob/feat/portable-services/docs/portable-services.md)
shows how to port another handler.
Discover forms and actions with `GET /relayna/capabilities`. Opt in only
when both `relayna.service.v1` and `service_profile` are present. The profile
contains `version` (`1.0`), `backend` (matching `topology_kind`), `mode`,
`title`, `description`, a closed flat `input_schema`, `side_effects`,
`output` (`text` or `sources`) and `cancellation`. Interactive services add
`relayna.interactions.v1` and `interaction`. Conversational services also
add `relayna.conversation.v1` and `conversation`. Read the advertised
actions and the task's current `allowed_actions` together.

| Request | What to check |
| --- | --- |
| `POST /tasks` | 202 and matching qualified ID. On timeout, check the **original ID** and history before retrying the identical submission. A changed submission under that ID conflicts. |
| `GET /status/{task_id}` | Latest `event`. Terminal statuses are `completed`, `failed` and `cancelled`. |
| `GET /history/{task_id}?after={event_id}` | `relayna.task_history.v1`. Read up to 64 events per page. Continue after the last event ID. |
| `GET /events/{task_id}` | SSE. Resume with the last processed event ID in `Last-Event-ID`. If retention creates a gap, reconcile against latest status and available history. |
| `POST /tasks/{task_id}/interactions` | Interactive and conversational only. Inspect the matching feedback event. Retry an uncertain receipt with the same interaction ID and body. A conflicting command returns 409. Invalid commands return 422. |
| `POST /tasks/{task_id}/cancel` | `relayna.cancel.v1`. Send an empty request. A 202 acknowledges graceful cancellation. Check terminal status before assuming work stopped. |

For translation and summary, send edits and `finish` with the current
`expected_revision`. A snapshot's `meta.conversation.content_revision`
identifies content separately from the command revision. A restore creates
a new snapshot. See the [edit and restore examples](https://github.com/Relayna/relayna-examples/blob/feat/portable-services/interactive/README.md#ask-edit-and-compare).

For follow-ups, use a fresh qualified child ID and copy the approved,
completed parent's `result.text` into the child's declared text input.
Include `parent_task_id`, `parent_service` and `parent_revision` from the
parent's identity and interaction revision in the payload. These describe
lineage. They grant no access and stay outside the REST request. Report
records revision 0 and has no feedback loop. The worker reuses its saved
report on redelivery. A crash before saving can repeat the read-only call.

## Verify both infrastructures

Use disposable instances with no other consumers of these six service
names. Export the four endpoint variables above (both Spooltail addresses
and both URL file paths) in one terminal. Install the optional client for
the combined run. From the Examples root with the environment active, run

```sh
cd interactive
PORTABLE_TEST_BACKENDS=rabbitmq_redis,spooltail \
  python -m unittest discover -s tests -p test_portable.py -v
```

Expect five tests, each running serially on both backends. They use the
real SDK and brokers with temporary keys and checkpoints. HTTPX runs the
synthetic search and report fixture in process. The cancellation test
delays a report call. The suite checks discovery, authorization, replay,
restart, SSE cursors, approval and decline, edits, restore, explicit Finish,
source filtering and cancellation in every mode. For a native-free check,
run the same command with `PORTABLE_TEST_BACKENDS=rabbitmq_redis` in a
fresh base environment. This also guards against native imports.

The [Deploy preview](https://github.com/Relayna/relayna-deploy/tree/feat/portable-services)
uses `profiles/portable.compose.yaml` with the portable profile and defaults
all six registrations to Spooltail. The extra `portable-rabbit.compose.yaml`
overlay is for isolated tests. Select `PORTABLE_BACKEND=rabbitmq_redis` or
a per-service override such as `TRANSLATE_BACKEND` only in a fresh test
project. The legacy reference service can still use Spooltail. These
service tests do not exercise Gateway grants, Studio, external models or
a live deployment.
