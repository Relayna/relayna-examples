# Submit and verify a task

[submit_task.py](https://github.com/Relayna/relayna-examples/blob/main/submit_task.py)
uses Python’s standard library. It sends one JSON object, waits for a
terminal event and fetches one page of history. Choose one route below.
Every invocation generates a new `example-` ID, even with identical input.

## Submit through Gateway

Complete [Gateway and Studio setup](local-stack.md#gateway-and-studio).
From `relayna-examples/` in Bash or Zsh, check the file without printing
its contents. Stop if the check fails. The key belongs to the **same**
local stack as the Gateway proxy.

```sh
deploy=../relayna-deploy
test -s "$deploy/.local/reference.key"
```

Use jq to print just the fields in the capture. For the full response,
remove the jq line and the trailing backslash after the payload.

```sh
set -o pipefail
git log -1 --format=%h -- submit_task.py worker
python3 submit_task.py --gateway http://127.0.0.1:22780 \
  --key-file "$deploy/.local/reference.key" \
  --payload '{"message":"Hello from Relayna Examples"}' \
  | jq -C '{task_id, result: .event.result, states: [.history_page.events[].status]}'
```

![Terminal at fc12c13 showing a Gateway submission, the echoed message and a history of processing and completed](assets/gateway.png)

*Live loopback request at fc12c13 using a local scoped key and synthetic
message. Studio’s task API returned the same ID, result and status sequence.*

The jq filter names the replayed statuses `states`. The reference worker
echoed the input and completed. Save **your** full `example-` ID. The
`reference-` ID from Deploy’s smoke test belongs to a different task.

Open `http://127.0.0.1:22782/` and sign in with Deploy’s local
`RELAYNA_STUDIO_OPERATOR_TOKEN` from `.env`. In [Studio](https://github.com/Relayna/relayna-studio),
open `/tasks/reference/<task_id>` on that origin, replacing `<task_id>`
with your ID. Compare the terminal status and result with the client.
You can also search retained summaries by **Service ID** (`reference`) and
**Task ID**. If the summary is missing, try the direct task path first.

## Use the developer SDK

With the [developer stack](local-stack.md#developer) running, use the local
SDK URL directly from `relayna-examples/`. This route skips Gateway
authentication and policy. Keep it on a trusted loopback interface.

```sh
python3 submit_task.py --sdk http://127.0.0.1:22779 \
  --payload '{"message":"Hello from Relayna Examples"}'
```

Expect the same echo on the default stack. A [Cell supervisor](cell.md)
requires the text payload instead. The deployment selects the handler.

## Interpret the full response

| Stage | Client behavior | What to check |
| --- | --- | --- |
| `POST /tasks` | Sends `task_id` and `payload`, then checks the accepted ID. | Acceptance alone does not establish completion. |
| `GET /status/{task_id}` | Polls until `completed`, `failed` or `cancelled`. | Read `event.status` and, on this echo service, `event.result.echo.message`. |
| `GET /history/{task_id}` | Fetches a single page after the terminal event. | Compare `history_page.task_id` with `task_id`. For the short echo run, the last of `history_page.events` has the terminal `event.event_id`. |

In Gateway mode the client prepends `/services/reference` to those routes.
Use `--service` to choose another [registered service](https://github.com/Relayna/relayna-gateway/blob/main/docs/relayna-task-services.md)
with a matching grant. The client sends the scoped key as a bearer token.
It does not implement a second identity header. With `--sdk` the URL
alone selects the service and `--key-file` is rejected.

## If the client stops

- **Usage error (exit 2).** Run `python3 submit_task.py --help`. Choose
  exactly one target. Supply a JSON object, quote it for your shell and
  use a positive `--timeout`.
- **Connection refused or closed.** [Check startup](local-stack.md#check-startup-and-stop)
  and the port. Send Gateway submissions to the proxy on `22780`.
- **401 or 403.** Check the key file, registration and grants together.
  Never substitute an operator token. A 404 on submission warrants
  checking the base URL and service name. Only status polling retries 404.
- **Timeout or unexpected acceptance ID.** Stop before resubmitting. The
  default 60-second `--timeout` covers polling. Submission and history each
  have their own 10-second request timeout. A timeout does not cancel the
  task. Use the ID in `Task … has no terminal result yet` to inspect Studio.
  If no ID was printed, check the local service records before trying again.
- **Terminal failure or missing history.** With a successful history read,
  the script prints JSON and exits 0 for `completed` or 1 for `failed` or
  `cancelled`. Inspect `event` and the last recorded attempt. A request
  exception can also exit nonzero. If history fails, the client can exit
  without printing JSON even after work completed.

[Stop the stack](local-stack.md#check-startup-and-stop) when you finish.
