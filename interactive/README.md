# Interactive translation and summarization

Ask which meaning of “bank” to use, answer after a restart, then approve
a summary of the translated text. Both services run [the same FastAPI
app](service.py). The default renderers need no model, provider key or
network outside the private stack. Use synthetic input. The broker and
SQLite retain task content, including drafts.

## Run the example in isolation

Use Python 3.13, uv and Git. The preview needs an SDK with
`InteractionDescriptor` and `SpooltailTaskContext.defer`, plus a matching
Spooltail broker and Python client with `SettlementAction.DEFER`. The
[ordinary worker](../worker/requirements.txt) uses older revisions.

From the root of a fresh Examples checkout, install the two projects
separately from the [extra runtime dependencies](requirements.txt).
If you already have the matching preview source checkouts, skip the
clone and checkout commands. Substitute their directories for `.local/sdk`
and `.local/spooltail` below, including the broker build path.

```sh
mkdir -p .local
git clone https://github.com/Relayna/relayna-sdk.git .local/sdk
git -C .local/sdk checkout 8903814908d6498f00352cfe1eb1edd52fb95588
git clone https://github.com/Relayna/relayna-spooltail.git .local/spooltail
git -C .local/spooltail checkout f0b0ae1633dc477ca863577521b03fdc4a9f9562
uv venv --python 3.13
uv pip install .local/sdk .local/spooltail/python -r interactive/requirements.txt
. .venv/bin/activate
cd interactive
python -m unittest discover -s tests -v
```

Expect the offline tests to pass with one broker test skipped. They exercise
command validation, restart recovery, approval, deadlines and the race
between a new command and a seal. The optional Gateway and Cell calls use
test doubles.

For the full round trip, use a current Rust toolchain and a C compiler.
Still in `interactive/`, build the pinned broker or set `SPOOLTAIL_BIN` to
your matching executable.

```sh
cargo build --locked --manifest-path ../.local/spooltail/Cargo.toml
SPOOLTAIL_BIN="$PWD/../.local/spooltail/target/debug/spooltail" \
  python -m unittest discover -s tests -v
```

Expect all tests to pass. [The HTTP test](tests/test_service.py) starts a
disposable broker on loopback and runs both apps with temporary credentials.
It checks that a second task finishes while the first waits, restarts the
translation app, answers “Riverbank”, replays the receipt and tests cancellation.
It then submits a new summary task with the translation's ID, service and
revision in the payload. After approval, the two terminal events contain
these values.

| Task | Status | `result.text` |
| --- | --- | --- |
| `translate~demo` | `completed` | `[French] bonjour monde. rive.` |
| `summarize~demo` | `completed` | `- [French] bonjour monde.` |

## Run behind Gateway

Use a private network with a matching Spooltail broker. Register one
instance as `translate` and another as `summarize`. Run one Uvicorn process
per instance. From `interactive/`, with the environment below, start each
container with the same command.

```sh
uvicorn service:app --host 0.0.0.0 --port 8080
```

| Variable | Value |
| --- | --- |
| `INTERACTIVE_SERVICE` | `translate` (default) or `summarize` |
| `INTERACTIVE_AUTH_FILE` | Required file holding that service's raw Gateway upstream bearer token |
| `INTERACTIVE_STATE_DIR` | Writable persistent directory, default `/state` |
| `INTERACTIVE_WINDOW_SECONDS` | Default `manual` keeps a draft editable until Finish. A nonnegative number auto-completes after that many seconds from draft readiness. Zero completes immediately. Approval always takes precedence. |
| `SPOOLTAIL_TARGET` | Private plaintext gRPC endpoint, default `spooltail:7443` |
| `SPOOLTAIL_WS_URL` | Private broker WebSocket, default `ws://spooltail:7474/ws` |

Check `GET /healthz` for the service name and `GET /relayna/capabilities`
for `relayna.interactions.v1` and the [forms and actions](schema.py).
Each service has its own `.tasks`, `.status`, `.feedback` and `.cancel` topics.
Keep its SQLite volume with its broker data across restarts.

Keep the broker and service ports private. Studio can read status, history
and results without a token on this network. Writes require the upstream
credential. The raw feedback WebSocket is disabled. Expose only the
authorized application path to users. Gateway enforces grants, and the
calling application must check session ownership of every task and parent.

## Follow a decision

Using a scoped Gateway client, prefix service routes with
`/services/translate` or `/services/summarize`. For example, submit
`POST /tasks` with a fresh ID.

```json
{"task_id":"translate~demo","payload":{"text":"Hello world. Bank.","language":"French","ask":true}}
```

Read `GET /status/{task_id}`. At `waiting_for_input`, copy the question ID
and revision from `event.meta.interaction`. Send a new interaction ID and
the actual question ID to `POST /tasks/{task_id}/interactions`.

```json
{"interaction_id":"reply","action":"answer","input":{"answer":"Riverbank"},"question_id":"REPLACE_WITH_QUESTION_ID","expected_revision":0}
```

A 202 receipt with `status: received` and an offset confirms storage.
Check `GET /history/{task_id}` or the existing `/events/{task_id}` stream for
the matching `feedback` event. Its `meta.interaction` reports the decision.
An applied answer advances revision 0 to 1. A rejection keeps the previous
revision and includes a reason. After a timeout, inspect that task and
retry only the identical command with the same ID. Changing the payload
under that ID or adding a new command after sealing returns 409. Invalid
input returns 422.

Use the current `allowed_actions` to choose the next operation.

- Translation takes `text`, `language` and optional `ask` and `approval`
  booleans. With `ask`, it asks about “bank” or, for other text, tone.
  Edit with `change_language` (`language`), `update_glossary` (`source`,
  `replacement`) or `change_tone` (`tone` of `neutral`, `formal` or `casual`).
  Offline mode labels the target and tone, translates a small English
  vocabulary into French, German, Spanish or Thai, and leaves unknown words
  unchanged.
- Summarization extracts the first sentences of any text. Set `bullets`
  to 1–20 (default 3), or send `set_length` with a new `bullets` value.
  To summarize a completed translation, submit its `result.text` as `text`
  under a **distinct** task ID. Include `parent_task_id`, `parent_service`
  and `parent_revision` in the payload to preserve lineage.
- For either service, a `running` event with `result.text` and `finish` in
  `allowed_actions` is an editable draft. Submit `{"interaction_id":"finish-1",
  "action":"finish","input":{},"expected_revision":1}` with the displayed
  revision to complete it. An edit replaces pending work. The worker ignores
  superseded results and requests cancellation when possible. Already
  dispatched model calls may still incur charges. Finish or cancel idle
  manual tasks to stop the worker checking for feedback.
- Either service accepts `approval: true`. At `waiting_for_approval`, send
  `approve` with `{"approved":true}` and the current question ID. Approval
  releases that revision immediately. Edits invalidate the question.
  Declining or letting a five-minute question expire fails the task without
  publishing the draft.
- Send `pause` or `resume` with `{}`. Pausing preserves the remaining edit
  time. Resuming a question issues a fresh ID. Use the separate
  `POST /tasks/{task_id}/cancel` route to cancel.

[The worker](workflow.py) saves the revision, timers, draft, pending
decision and feedback cursor together. It releases the lease while waiting,
then validates each command against the current state on reclaim. Before
completion it seals feedback at the last resolved ID. If another command
arrived, the worker processes it before trying again.

## Optional renderers

- For live translation, mount a Gateway key scoped to `translation-service`
  at `TRANSLATION_KEY_FILE` and set `GATEWAY_URL` (default
  `http://gateway:8080`). This sends text outside the offline example and
  can incur usage charges. The [renderer](rendering.py) polls stable child
  IDs, reuses unchanged fragments and inserts glossary terms literally.
  A tone change qualifies the target, for example `Thai (formal register)`.
  No provider credential is needed by the worker.
- By default, Gateway translation sends one sentence at a time. If the
  upstream service requires feedback mode to honor language and tone, set
  `TRANSLATION_STEERABLE=1` on the translator. Each child payload then
  includes `"metadata":{"feedback":"on"}`. Without a glossary, the full
  text goes in one child so all sentences share one upstream wait. With
  a glossary, the renderer still splits sentences around protected terms.
  Configure the upstream feedback window to zero when Relayna owns the
  edit session. Otherwise each child can spend that window waiting before
  returning its text. Allow concurrent upstream work so an edit can start
  while an older call winds down. This setting has no effect offline.
- For isolated summaries, set `INTERACTIVE_SUMMARY_CELL_IMAGE` to
  `relayna-interactive/summary-cell:v1` on a [Cell host](../docs/cell.md)
  with the interactive summary image available. Mount the trusted launcher
  at `/usr/local/bin/cell-task` and the operator socket at
  `/run/relayna-cell/api.sock` in the supervisor. Each new summary gets a
  fresh attempt. Only `text` and `bullets` reach the workload. Credentials,
  checkpoints and feedback stay outside the sandbox.
