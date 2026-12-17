# Conversational services

For the opt-in **portable preview**, follow the [setup, HTTP contract and
broker tests](../docs/portable-services.md). It runs this app on Spooltail
or RabbitMQ with Redis and adds a standard report and an approval-only
review. The instructions below use the original Spooltail stack.

Search a synthetic collection, remove duplicate sources, translate a passage
and edit a summary. The four built-in services and optional
[REST operations](ADAPTER.md) run [the same FastAPI app](service.py).
Search and filter return immediately. Translate and summarize wait for
Finish by default. Use synthetic input. The broker and SQLite retain task
content, including previous versions. The default setup needs no provider
key or network outside the private stack.

## Run the example in isolation

Use Python 3.13, uv and Git. The preview needs an SDK with
`ConversationDescriptor` and `SpooltailTaskContext.run_with_feedback`, plus a matching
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
git -C .local/sdk checkout 461b29dabacd3eb151ca606b2f896f3f136a0e6c
git clone https://github.com/Relayna/relayna-spooltail.git .local/spooltail
git -C .local/spooltail checkout 9daf4a68aba9cff5054664c093f85c3918f74355
uv venv --python 3.13
uv pip install .local/sdk .local/spooltail/python -r interactive/requirements.txt
. .venv/bin/activate
cd interactive
python -m unittest discover -s tests -v
```

Expect the offline tests to pass with the broker tests skipped. They exercise
command validation, restart recovery, approval, deadlines and the race
between a new command and a seal. Gateway, model and Cell calls use
test doubles.

For typed usage and subscription-based cancellation, switch the local
preview SDK to the advanced conversation branch. From `interactive/`
with the virtual environment above active, run the following commands.

```sh
git -C ../.local/sdk checkout feat/advanced-conversations
uv pip install --reinstall-package relayna ../.local/sdk
python -m unittest discover -s tests -p test_streaming.py -v
```

The streaming tests read synthetic Chat Completions events through HTTPX.
Expect incremental text for one paragraph, a cache hit after a local edit,
no token totals when a provider omits counts, and a closed HTTP response
on cancellation. They use no provider account or live model. The earlier
SDK still runs the examples and omits usage from public snapshots.

For the full round trip, use a current Rust toolchain and a C compiler.
Still in `interactive/`, build the pinned broker or set `SPOOLTAIL_BIN` to
your matching executable.

```sh
cargo build --locked --manifest-path ../.local/spooltail/Cargo.toml
SPOOLTAIL_BIN="$PWD/../.local/spooltail/target/debug/spooltail" \
  python -m unittest discover -s tests -v
```

Expect all tests to pass with the advanced SDK. The earlier SDK skips the
streamed usage integration test. [The HTTP test](tests/test_service.py) starts a
disposable broker on loopback and runs all four services with temporary credentials.
It checks that a second task finishes while the first waits, restarts the
translation app, answers “Riverbank”, replays the receipt and tests cancellation.
It then submits a new summary task with the translation's ID, service and
revision in the payload. After approval, the two terminal events contain
these values.

| Task | Status | `result.text` |
| --- | --- | --- |
| `translate~demo` | `completed` | `[French] bonjour monde. rive.` |
| `summarize~demo` | `completed` | `- [French] bonjour monde.` |

The suite also checks that a slow summary answers a question before an edit
supersedes it, that `search~ev` completes with two records from a test double
and that `filter~ev` completes with the first of the two duplicates.
The advanced test interrupts a blocked response before replacement,
checks that `summarize~stream` finishes with `- New summary.` and verifies
the same usage on the draft and terminal event. A custom REST service
returns only `result.text` and cancels an in-flight request.

## Run behind Gateway

Use a private network with a matching Spooltail broker. Register each
enabled service separately with its own key. Run one Uvicorn process
per instance. From `interactive/`, with the environment below, start each
container with the same command.

```sh
uvicorn service:app --host 0.0.0.0 --port 8080
```

| Variable | Value |
| --- | --- |
| `INTERACTIVE_SERVICE` | `translate` (default), `summarize`, `search`, `filter`, or a distinct REST service name with `REST_CONFIG` |
| `INTERACTIVE_AUTH_FILE` | Required file holding that service's raw Gateway upstream bearer token |
| `INTERACTIVE_STATE_DIR` | Writable persistent directory, default `/state` |
| `INTERACTIVE_WINDOW_SECONDS` | For translation and summary, default `manual` keeps a draft editable until Finish. A nonnegative number auto-completes after that many seconds from draft readiness. Zero completes immediately. Approval always takes precedence. |
| `WORKER_WAKE` | Set to `1` only with `SPOOLTAIL_WAKE_DEFERRED=1` on the broker. Park until feedback, cancellation, question expiry or the edit deadline, with a one-hour maximum deferral. The default rechecks parked tasks every second. |
| `SPOOLTAIL_TARGET` | Private plaintext gRPC endpoint, default `spooltail:7443` |
| `SPOOLTAIL_WS_URL` | Private broker WebSocket, default `ws://spooltail:7474/ws` |

Check `GET /healthz` for the service name and `GET /relayna/capabilities`
for `relayna.conversation.v1`, `relayna.interactions.v1` and the [forms and actions](schema.py).
Each service has its own `.tasks`, `.status`, `.feedback` and `.cancel` topics.
Keep its SQLite volume with its broker data across restarts.

Keep the broker and service ports private. Studio can read status, history
and results without a token on this network. Writes require the upstream
credential. The raw feedback WebSocket is disabled. Expose only the
authorized application path to users. Gateway enforces grants, and the
calling application must check session ownership of every task and parent.

## Search and filter

Start the private fixture as described in the [HTTP adapter guide](ADAPTER.md).
Send this body to `POST /services/search/tasks` with a scoped Gateway client.

```json
{"task_id":"search~solar","payload":{"query":"solar energy","limit":4}}
```

Expect `completed` with four records in `result.sources`. The same array is
JSON-encoded in `result.text`. For `POST /services/filter/tasks`, use a new
ID and copy that string into `payload.text`. For example, construct the
request from the completed search event in Python.

```python
body = {
    "task_id": "filter~solar",
    "payload": {
        "text": event["result"]["text"],
        "limit": 10,
        "parent_task_id": event["task_id"],
        "parent_service": "search",
        "parent_revision": event["meta"]["interaction"]["revision"],
    },
}
```

Expect three records and `completed` with no draft. A source must contain
exactly three strings named `title`, `url` and `snippet`. The filter skips
invalid and non-HTTP(S) URLs. It keeps the first URL, ignoring scheme and
host case, fragments and `utm_*` parameters for comparison. It then matches
an optional `keyword` anywhere in the title or snippet, ignoring case, and
returns up to `limit` results (1–10, default 10). An empty array is valid.
Treat retrieved text as untrusted. Neither service follows result links.
Start a new task to change search parameters or refilter the original list.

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

Every conversation command requires `expected_revision` from
`meta.interaction.revision`, including questions, pause, resume and approval.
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

## Ask, edit and compare

After the “Riverbank” answer above, wait for the complete draft, then post
this command to `/tasks/translate~demo/interactions`.

```json
{"interaction_id":"why","action":"message","input":{"text":"Why did you translate bank that way?"},"expected_revision":1}
```

The `feedback` event has `meta.conversation.reply_to` set to `why` and an
explanation in `message` referring to the earlier choice. Both revisions
stay unchanged. Now send an edit with a new interaction ID.

```json
{"interaction_id":"style","action":"message","input":{"text":"Make it more professional."},"expected_revision":1}
```

The interaction revision becomes 2. Offline, the next complete draft is
`[French] [formal] bonjour monde. rive.`. Compare its `content_revision`
of 2 with the first draft's 1 in history. To restore the first draft, send

```json
{"interaction_id":"back","action":"restore","input":{"content_revision":1},"expected_revision":2}
```

This creates content revision 3 with `parent_content_revision` 1. Restoring
uses the stored text and settings without another provider call. The
`undo` message selects the current draft's parent. Finish republishes
the current content ID. Deduplicate snapshots by task ID and content ID,
and use event IDs as history or stream cursors.

The [message handler](messages.py) recognizes a limited set of instructions.
It asks for details on unsupported or ambiguous edits. One message can
apply several preferences in a single revision. If any term is missing or
two instructions conflict, none of those changes apply.

| Message | Effect |
| --- | --- |
| `Change the language to Thai` | Changes the document target |
| `Use "shore" for "bank"` | Inserts the replacement literally throughout this task |
| `Keep EBITDA, ROI and cash flow in English` | Protects all three terms when present |
| `Make paragraph 2 formal and keep EBITDA in English` | Applies both preferences only to the second paragraph |
| `Replace paragraph 2 with Merci.` | Uses the exact supplied text instead of translating that paragraph |
| `Reset paragraph 2` | Removes that paragraph's overrides |
| `Explain paragraph 2` | Describes the settings used there |
| `Ask for clarification` | Opens the bank or tone question on a translation |
| `Use 2 bullets` | Changes summary length |

Count paragraphs from 1 using blank lines. Choose one scope per message.
Document settings persist within the task. Paragraph overrides take precedence.
The offline dictionary marks tone with a label. For long translations, each
`partial: true` event replaces the previous prefix with cumulative `result.text`.
Check `sequence` within a revision and clear old progress on an edit. Only
complete drafts have content IDs and offer Finish and Restore. With approval
enabled, draft text, progress and snapshots stay private until approval.

## Restore part of a translation

Start a fresh translation with `{"text":"Hello world.\n\nThanks.","language":"French"}`.
Use the manual window, wait for a complete draft after each edit and send a
new interaction ID for each message. Offline, expect the following results.

| Expected interaction revision | Message | Result |
| --- | --- | --- |
| 0 | `Give the first paragraph a more executive tone.` | Version 2 starts with `[French] [formal] bonjour monde.` |
| 1 | `Apply that to the next paragraph` | Version 3 ends with `[formal] merci.` |
| 2 | `Preview a more casual version` | A sample in the reply. Version 3 and interaction revision 2 stay current. |
| 2 | `Restore paragraph 2 from version 1` | Version 4 ends with `merci.` and keeps paragraph 1 formal. Its parent is version 3. |

Selective restore copies exact text from the same task and pins it as a
paragraph replacement. Reset that paragraph to translate it again. The
worker rejects a restore if the rendered paragraph boundaries no longer
match the source. A full restore still branches from the selected version.
Use the Finish action at interaction revision 3 to publish version 4.
Asking to finish in a message only explains how to confirm it.

Preferences and earlier tones are local to the task and scope. Try
`Use the previous tone`, `Make it appropriate for the board` or
`Keep technical terms in English`. Automatic protection covers acronyms,
mixed-case identifiers and a small vocabulary. Name other terms explicitly.
For a financial example use `Equity and shares.\n\nEBITDA increased.`.
After changing the tone, try `Can you put back the opening from v1 without
changing the rest? Why was equity translated like that?`. The reply uses
the historical paragraph's settings. Preview samples the selected or first
paragraph (up to 700 source characters) or a summary using the offline or
streaming renderer. Approval-gated drafts cannot be previewed.

## Stream a model response

On a translate or summarize instance, mount a provider key file and use
a trusted OpenAI-compatible HTTPS Chat Completions API with streaming
usage support. For example, from `interactive/` with the broker, private
authorization file and state directory already configured, run

```sh
INTERACTIVE_SERVICE=summarize STREAM_KEY_FILE=/run/secrets/model-key \
  STREAM_MODEL=gpt-4.1-mini STREAM_INTELLIGENCE=1 \
  uvicorn service:app --host 0.0.0.0 --port 8080
```

The default `STREAM_BASE_URL` is `https://api.openai.com/v1`. This mode takes
precedence over the translation child, summary Cell and `SUMMARY_KEY_FILE`.
It sends source material to the provider and may incur charges. With
`STREAM_INTELLIGENCE=1`, the worker can also send questions and published
excerpts for contextual explanations or suggestions. A model suggestion
requires a separate user edit, checked against the current revision.
The same flag enables local questions for ambiguous terms such as
“equity” or “bank” without clear domain clues, even offline. Answer using
the current question ID and one of the displayed choices.

Submit a synthetic multi-sentence document and watch `/events/{task_id}`.
Expect cumulative prefixes during generation, coalesced about every
80 ms. The final draft has a content revision. An edit closes the old
stream before the replacement runs. Completed matching fragments can
be reused within that task. Already dispatched work may still be billed.
A failed or incomplete response never becomes a complete version.

With the advanced SDK, complete public snapshots include
`meta.revision_usage` alongside `meta.conversation`. Count each task and
content revision once, including when Finish repeats it. The worker
reports rendering time in milliseconds and, when available, the model,
reused segments and provider input and output tokens. Configure both
`STREAM_INPUT_USD_PER_MILLION` and `STREAM_OUTPUT_USD_PER_MILLION` at your
provider's rates for an estimated USD cost. Missing counters or rates
leave the estimate absent. Read-only questions, standalone previews,
superseded work and Gateway charges are outside the version estimate.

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
  includes `"metadata":{"feedback":"on"}`. Without a glossary, each
  segment (up to 800 characters) shares one upstream wait. With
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
- For model summaries, mount a raw OpenAI key at `SUMMARY_KEY_FILE` on
  `summarize` and leave `INTERACTIVE_SUMMARY_CELL_IMAGE` unset. The renderer
  sends the document as a separate user message to Chat Completions.
  The default `SUMMARY_MODEL` is `gpt-4o-mini`. Set `SUMMARY_BASE_URL` only
  for a trusted HTTPS API base (default `https://api.openai.com/v1`).
  This shares the document with that provider and may incur charges.
  Review the result before use. A provider failure fails the task.
- To isolate filtering instead of using the local processor, mount the same
  launcher and socket on `filter` and set `INTERACTIVE_FILTER_CELL_IMAGE` to
  `relayna-conversation/filter-cell:v2`. Build the image following the
  [Cell filter guide](https://github.com/Relayna/relayna-cell/tree/228910449e62f76470259caa3f018c0af16bde8b/examples/conversation-filter).
  Only `text`, `limit` and the optional `keyword` reach the workload.
