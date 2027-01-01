# Relayna Examples

**Examples 0.1.0** · [Changelog](CHANGELOG.md) · [Run all three service modes](docs/portable-services.md)

Submit a task through Gateway, inspect its result in Studio, or run a Python
worker against Spooltail. The worker and the Cell workload share a text
handler you can test before starting any services.

[Start here](docs/index.md) · [Documentation site](https://relayna.github.io/relayna-examples/) · [Local stack](docs/local-stack.md) · [Task client](docs/task-client.md) · [Worker](docs/worker.md) · [Cell](docs/cell.md)

## Count words without a stack

Use Git, a shell and Python 3.13. From the directory where you keep checkouts,
run these commands with synthetic input.

```sh
git clone https://github.com/Relayna/relayna-examples.git
cd relayna-examples
printf '%s\n' '{"text":"Relayna makes work visible"}' \
  | python3 worker/text_agent.py
```

Expect `{"word_count": 4, "character_count": 26}`. The count includes the
three spaces. This exercises [the handler](worker/text_agent.py) on your host.

## Look up a synthetic document

Run the [read-only metadata API](docs/document-metadata.md) on loopback with
Python 3.13 and uv. Send `{"document_id":"doc-7"}` to `POST /metadata` and
expect `{"title":"Lunar garden"}`. This synchronous lookup needs no broker.
With the methods preview, [register the API and check discovery](docs/document-metadata.md#check-discovery-through-gateway)
on a disposable local Gateway.
For user delegation, [approve a lookup or a queued summary](docs/delegated-documents.md)
and check the result after restarting the caller.
To test a delayed handoff, [schedule both operations and verify one inbox receipt](docs/unattended-documents.md)
after the approving process exits.
To let an isolated agent choose its next action, [run Pilot Runner](docs/pilot-runner.md).

To exercise a write locally, [recover an approved archive operation](docs/effect-recovery.md)
after a process crash and check the inbox for duplicate receipts.

## Follow a task

| Goal | Run from this checkout | What to verify |
| --- | --- | --- |
| [Submit through Gateway or a local SDK](docs/task-client.md) | [submit_task.py](submit_task.py) | The default `reference` service echoes the payload in `event.result.echo`. Compare the task ID and terminal event with history. |
| [Process one broker delivery](docs/worker.md) | [worker/run.py](worker/run.py) | A new `text-` task has the same counts as above and a replayed `completed` event. |
| [Answer a question and approve a summary](interactive/README.md) | [interactive/service.py](interactive/service.py) | A translation resumes after a restart and a separate summary task records its parent revision. |
| [Run portable services on Spooltail or RabbitMQ with Redis](docs/portable-services.md) | [interactive/service.py](interactive/service.py) | Report completes directly, review withholds text until approval, and translation supports edits and Finish. |
| [Check the image and hand it to Cell](docs/cell.md) | [worker/Dockerfile](worker/Dockerfile) and [worker/CellTask](worker/CellTask) | Check stdout locally, then verify `event.meta.cell.cell_id` on a configured Cell host. |

For the Gateway task example, [start the governed stack](docs/local-stack.md#gateway-and-studio)
and wait for Deploy's smoke test to pass. From `relayna-examples/` with the
guide's loopback ports and sibling Deploy checkout, run once.

```sh
python3 submit_task.py --gateway http://127.0.0.1:22780 \
  --key-file ../relayna-deploy/.local/reference.key \
  --payload '{"message":"Hello from Relayna Examples"}'
```

Copy the printed `example-` ID into Studio under `reference`. If the client
times out, [investigate the original task](docs/task-client.md#if-the-client-stops)
before retrying. Each invocation creates a new ID.

![Spooltail worker at fc12c13 returning four words, 26 characters and two replayed statuses](docs/assets/worker.png)

*Local native worker run at [fc12c13](https://github.com/Relayna/relayna-examples/commit/fc12c139c228f7c3ea2da0812aefa8f6e9b3dc6b).
[Repeat this run](docs/worker.md) to see the handler result and broker history together.*

## Read or build the guides

The [guide index](docs/index.md) links to the owning repositories and the
versions used for the captures. From `relayna-examples/` with uv installed,
build the searchable Material site or preview it locally.

```sh
uv run --no-project --python 3.13 --with-requirements docs-requirements.txt mkdocs build --strict
uv run --no-project --python 3.13 --with-requirements docs-requirements.txt mkdocs serve -a 127.0.0.1:22783
```

The build writes to `.local/site/`. Open `http://127.0.0.1:22783/` during
preview and press Ctrl+C to stop it.
