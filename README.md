# Relayna Examples

Runnable examples that use the same [Relayna Protocol](https://github.com/Relayna/relayna-protocol)
task profile as [Relayna Deploy](https://github.com/Relayna/relayna-deploy).

| Example | Shows |
| --- | --- |
| [HTTP task client](submit_task.py) | Authenticated Gateway submission, terminal status, and task history |
| [Native Spooltail worker](worker/run.py) | SDK task envelopes, leased execution, and a persisted text-analysis result |
| [Cell workload](worker/Dockerfile) | The same text-analysis handler behind the Cell stdin and stdout interface |
| [Live feedback](feedback/README.md) | Steer a running text analysis, replay its feedback outcomes, and see where Spooltail seals feedback before completion |

Clone this repository with `git clone https://github.com/Relayna/relayna-examples.git`.
Run the commands below from its root.

See the [changelog](CHANGELOG.md) for recent example changes.

## Submit through Gateway and inspect the result in Studio

Start the [governed profile](https://github.com/Relayna/relayna-deploy#run-the-reference-stack)
and run Deploy's `smoke.py` once to create the reference registration and
scoped task key. With Deploy cloned next to this repository:

```sh
python3 submit_task.py --gateway http://127.0.0.1:18380 \
  --key-file ../relayna-deploy/.local/reference.key \
  --payload '{"message":"Hello from Relayna Examples"}'
```

The reference handler echoes the payload. Copy `task_id` from the JSON output
and look it up in [Studio](http://127.0.0.1:18382/) under `reference`. Use
`--service` to target a different registration with a matching key, or
`--sdk http://127.0.0.1:18379` to use the local developer SDK endpoint directly.

## Run a native worker against Spooltail

Start Deploy's [developer profile](https://github.com/Relayna/relayna-deploy#deployment-profiles).
With Python 3.13 or later and uv, run:

```sh
uv run --no-project --with-requirements worker/requirements.txt \
  python worker/run.py "Relayna makes work visible"
```

The example creates fresh work and status topics, submits one task, and uses
the SDK worker to complete it. The output includes the replayed history and a result with `word_count: 4` and
`character_count: 26`. Use `--target` to select a different broker.

## Run the same handler in Cell

Build the image in the container engine used by Cell:

```sh
docker build -t relayna-examples/text-agent:local worker
```

Configure [Deploy's Cell profile](https://github.com/Relayna/relayna-deploy#run-the-sdk-supervisor-with-cell)
with this image available to the Cell controller. With its local SDK port
published, send:

```sh
python3 submit_task.py --sdk http://127.0.0.1:18379 \
  --payload '{"text":"Relayna makes work visible"}'
```

The workload reads one JSON payload and returns the counts on stdout. The
terminal status includes the Cell identity when the SDK supervisor captures
it. The prebuilt workload image uses Python's standard library.
