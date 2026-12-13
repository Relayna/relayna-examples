# Run a native worker

Use this path to follow one delivery from publication to replay. Your Python
process submits the task **and** consumes it. It only needs Spooltail.
The SDK HTTP service in the [developer stack](local-stack.md#developer)
uses different topics and will not pick up this work.

## Publish and read back a result

Start the developer stack first. Install Git and uv with access to GitHub
and the Python package index. Use Python 3.13 or later. The command pins
the interpreter to 3.13 and loads the [worker requirements](https://github.com/Relayna/relayna-examples/blob/main/worker/requirements.txt)
in an isolated environment. Use jq for the compact view below.

From `relayna-examples/` in Bash or Zsh, run once. Remove the pipe to jq
and the preceding line continuation to see the full JSON.

```sh
set -o pipefail
git log -1 --format=%h -- submit_task.py worker
uv run --no-project --python 3.13 --with-requirements worker/requirements.txt \
  python worker/run.py --target 127.0.0.1:22743 'Relayna makes work visible' \
  | jq -C '{task_id, result, statuses: [.history[].status]}'
```

![Terminal showing revision fc12c13, a text task with 26 characters and four words, and processing followed by completed](assets/worker.png)

*One local delivery at fc12c13. The Python worker read the latest result
and replayed status events from the running Spooltail broker.*

Look for a fresh `text-` ID and both counts. The `statuses` array comes
from `history` in the jq filter. The worker itself returns `task_id`,
`result` and `history`. The counts should match the [local handler](index.md)
and the last event should say `completed`.

## Trace the delivery

1. [worker/run.py](https://github.com/Relayna/relayna-examples/blob/main/worker/run.py)
   puts the string in the `text` field of a task envelope’s payload and
   publishes it to `<task_id>.work`.
2. The script calls `run_once()` on the
   [SDK consumer](https://github.com/Relayna/relayna-sdk/blob/10e431c06b841a5cad55318258572b5fdf6e3149/src/relayna/spooltail/worker.py)
   for group `text-analysis`. The consumer claims a lease. The
   handler reports `processing` and calls `analyze(task.payload)`.
3. The SDK completes the lease with the terminal result on `<task_id>.status`.
   The script checks `latest` for `completed`, reads `history` for the
   same ID and exits.

This process handles one delivery. Running it again creates new topics and
a new task. The `reference` service in Studio reads its own status topic,
so use the worker’s output to verify this run.

## If the worker stops

- **Dependency installation fails.** Check access to the SDK archive and
  Spooltail Git commit in the requirements file. The direct HTTP client
  needs neither package.
- **gRPC reports `UNAVAILABLE`.** Check the published broker port and use
  `host:port` without a URL scheme. The script defaults to `127.0.0.1:17443`.
  Deploy’s local gRPC listener uses plaintext. Use `--tls` only with a
  configured TLS listener.
- **`The worker did not complete the text task`.** The latest status was
  missing or not completed after that poll. Check for blank input with the
  [handler check](index.md) and inspect the local [broker](https://github.com/Relayna/relayna-spooltail)
  before creating more work. A new run cannot resume this task.

[Stop the developer stack](local-stack.md#check-startup-and-stop) when finished.
