# Run the workload in Cell

First verify what the image reads and writes. Then, on a prepared Linux
host, hand the image to the SDK supervisor. The Docker check is sufficient
if your goal is to test the workload’s input and output.

## Check the workload image

From `relayna-examples/` with Python 3.13 and Docker, build the
[workload image](https://github.com/Relayna/relayna-examples/blob/main/worker/Dockerfile).
Check that the local tag is free. If you change it, update both the run command and
`RELAYNA_CELL_IMAGE` below.

```sh
docker build -t relayna-examples/text-agent:local worker
```

Run the same input on the host and through the image’s executable.
`-i` keeps stdin open. The image has no default command for this workload,
so pass the executable path explicitly.

```sh
git log -1 --format=%h -- submit_task.py worker
printf '%s\n' '{"text":"Relayna makes work visible"}' \
  | python3 worker/text_agent.py
printf '%s\n' '{"text":"Relayna makes work visible"}' \
  | docker run --rm -i --network none relayna-examples/text-agent:local \
    /opt/relayna-cell/task
```

![Terminal at fc12c13 running the Python handler and Docker executable, each returning four words and 26 characters](assets/handler.png)

*Local host and Docker runs at fc12c13 with identical synthetic input.
The container ran with networking disabled. This capture stops before Cell
launch, sandbox execution and cleanup.*

Both commands should print `{"word_count": 4, "character_count": 26}`.
[CellTask](https://github.com/Relayna/relayna-examples/blob/main/worker/CellTask)
executes `/app/text_agent.py` as the image’s unprivileged user. If the
counts differ, check the build context and image tag. If JSON decoding
fails, check stdin and keep diagnostics off stdout.

## Follow the handoff

| Boundary | What crosses it |
| --- | --- |
| Client → SDK service | A task ID and a payload such as `{"text":"Relayna makes work visible"}`. |
| SDK supervisor → trusted `cell-task` launcher | The task ID, attempt ID and payload. The supervisor holds the Spooltail lease and uses the operator-configured image and socket. |
| Cell → `/opt/relayna-cell/task` | Only the payload on stdin. The workload returns one JSON object on stdout. The broker connection and operator socket stay outside the workload. |
| Launcher → SDK supervisor | Status, task and attempt identity, Cell identity and result. The supervisor checks the response and publishes the terminal event. |

## Use a prepared Cell host

Continue only on a dedicated Linux host or VM with [Cell](https://github.com/Relayna/relayna-cell)
and its supported gVisor runtime already working. Follow the
[launcher guide](https://github.com/Relayna/relayna-cell/blob/2577b048da3833f26ee03c6ebc75386e22d6a9f2/examples/relayna-sdk-task/README.md)
at the Cell revision in [Deploy’s source pins](https://github.com/Relayna/relayna-deploy/blob/main/sources.json).
Build the Linux `cell-task` launcher in `relayna-cell/bin/` and make the
tested image available to **the controller’s container engine**.

On that host, [prepare the Deploy workspace](local-stack.md#prepare-a-disposable-workspace)
without starting the echo service. Keep the exported ports and project
name. These commands assume `relayna-cell/` is another sibling checkout.
From `relayna-deploy/`, check the trusted launcher and operator socket.

```sh
export RELAYNA_CELL_HOST_LAUNCHER="$PWD/../relayna-cell/bin/cell-task"
export RELAYNA_CELL_HOST_SOCKET_DIR=/run/relayna-cell
export RELAYNA_CELL_IMAGE=relayna-examples/text-agent:local
test -x "$RELAYNA_CELL_HOST_LAUNCHER" && test -S "$RELAYNA_CELL_HOST_SOCKET_DIR/api.sock"
```

Stop if either check fails or the socket is inaccessible. Ask the host
operator to verify the installation. Do not broaden socket permissions or
mount the socket into the workload. The [Cell override](https://github.com/Relayna/relayna-deploy/blob/main/profiles/cell.compose.yaml)
gives the trusted supervisor operator access. This handler needs no inference.

From `relayna-deploy/`, start the supervisor and wait for readiness.

```sh
python3 build.py --image sdk --image spooltail
docker compose -f compose.yaml -f profiles/developer.compose.yaml \
  -f profiles/cell.compose.yaml up -d --wait
```

From `relayna-examples/`, submit once to the SDK. The longer polling window
allows time for launch and cleanup.

```sh
python3 submit_task.py --sdk http://127.0.0.1:22779 --timeout 120 \
  --payload '{"text":"Relayna makes work visible"}'
```

Check for `event.status` of `completed`, both counts under `event.result`
and a nonempty `event.meta.cell.cell_id`. Keep the task and Cell IDs for
audit lookup. These are expected checks for the
[pinned SDK supervisor](https://github.com/Relayna/relayna-sdk/blob/828b20a0b833fc90733632f5a87b9992b81c82f9/src/relayna/spooltail/profiles.py).

- **An echo comes back.** Verify the target SDK and Cell override. A
  successful echo means the default handler answered.
- **Missing identity, failure or timeout.** Stop. Check the original task
  and the Cell audit for the attempt and cleanup before submitting more
  work. Docker output alone cannot confirm sandbox execution.

After confirming completion and cleanup, stop only this Compose project
from `relayna-deploy/` in the same shell.

```sh
docker compose -f compose.yaml -f profiles/developer.compose.yaml \
  -f profiles/cell.compose.yaml down
```
