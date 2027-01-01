# Run the text handler

Start with one sentence. The same Python function runs in the native worker
and inside the Cell image. You can check its answer locally with no network,
credentials or broker once you have the source.

## Get an answer locally

Use Git, Python 3.13 and a Bash or Zsh shell. From a parent directory where
you can keep sibling checkouts, clone Examples. If you already have the
checkout, start at its root.

```sh
git clone https://github.com/Relayna/relayna-examples.git
cd relayna-examples
```

From `relayna-examples/`, send **only the payload** on standard input.

```sh
printf '%s\n' '{"text":"Relayna makes work visible"}' \
  | python3 worker/text_agent.py
```

```json
{"word_count": 4, "character_count": 26}
```

[The handler](https://github.com/Relayna/relayna-examples/blob/main/worker/text_agent.py)
counts whitespace-separated words and Python string characters. Spaces in
the string count. The newline after the JSON object does not. A missing,
blank or non-string `text` raises `ValueError: Provide a nonempty text field`.
Fix the input here before building an image or publishing work.

## Choose what to test next

| Where the work runs | Start here | Where to read the answer |
| --- | --- | --- |
| A read-only HTTP service on loopback | [Look up a synthetic document](document-metadata.md) | The response contains only the document title. |
| A delegated read or isolated agent through Gateway | [Approve a lookup or summary](delegated-documents.md) | A direct title or a queued task with a summary and Cell execution evidence. |
| An agent selecting delegated methods | [Run Pilot Runner](pilot-runner.md) | The approved title or summary, plus a Cell ID for each decision. |
| Scheduled work after the caller exits | [Verify an unattended summary](unattended-documents.md) | Checkpoint recovery, replay and a single inbox receipt. |
| A local archive with the SDK effect handler | [Recover an approved write](effect-recovery.md) | The inbox shows a single receipt after a crash and replay. |
| Deploy’s default SDK service, through Gateway or directly | [Set up a stack](local-stack.md) and [submit a task](task-client.md) | `event.result.echo` holds your input, even if it contains `text`. |
| Your local Python process, with a lease from Spooltail | [Run a native worker](worker.md) | `result` holds the counts and `history` lists status events. |
| Standard, interactive and conversational services on Spooltail or RabbitMQ with Redis | [Run portable services](portable-services.md) | Review publishes the submitted text only after approval. |
| A workload image supervised by the SDK on a Cell host | [Check the image and launch it in Cell](cell.md) | The image prints counts. The supervisor reports `event.result` and `event.meta.cell`. |

Use synthetic data throughout. Arguments can remain in shell history, the
broker retains task data, and Cell can record workload output.

## Source and capture notes

Examples had no release tags at the time of capture. The terminal images
show the latest change to the example code on `main`,
[fc12c13](https://github.com/Relayna/relayna-examples/tree/fc12c139c228f7c3ea2da0812aefa8f6e9b3dc6b).
The commands below identify your checkout and the last change to the scripts.

```sh
git rev-parse HEAD
git log -1 --format=%h -- submit_task.py worker
```

The screenshots show recorded shell sessions replayed in xterm.js. The
local Compose project used existing images matching [Deploy’s pinned sources](https://github.com/Relayna/relayna-deploy/blob/71c6289c5a020a0bbaeac699ab9cde8d4ba9105b/sources.json)
with Gateway, Studio and the developer port override. The native worker
installs its own [SDK and broker client revisions](https://github.com/Relayna/relayna-examples/blob/main/worker/requirements.txt).
Task IDs and timestamps change on each run. Compare results and status order.

For ownership and compatibility, see the [Relayna component map](https://github.com/Relayna/relayna),
[task contracts](https://github.com/Relayna/relayna-protocol/tree/main/contracts/v1.0)
and [deployment profiles](https://github.com/Relayna/relayna-deploy).
