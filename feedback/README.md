# Relayna live feedback

This local example analyzes a block of text in eight checkpoints. Start an analysis, replace the focus terms while it runs, then inspect which terms were used in the completed result. Spooltail retains the original task, feedback receipts, feedback outcomes, and progress checkpoints.

## Run locally

From the repository root, use Python 3.13, uv, and Docker. The requirements pin the Relayna SDK 1.15.0 and Spooltail 0.0.7 source revisions so the demo runs before the matching release assets are published. [Relayna SDK PR #3](https://github.com/Relayna/relayna-sdk/pull/3) · [Spooltail PR #18](https://github.com/Relayna/relayna-spooltail/pull/18)

```sh
uv venv --python 3.13
uv pip install -r feedback/requirements.txt

docker build -t relayna-feedback-broker:demo \
  'https://github.com/Relayna/relayna-spooltail.git#04cdd8bab2c50de55a9df7033059ceda68387463'
docker run -d --name relayna-feedback-broker \
  -p 127.0.0.1:19443:7443 -p 127.0.0.1:19474:7474 \
  -e SPOOLTAIL_GRPC_LISTEN=0.0.0.0:7443 -e SPOOLTAIL_GRPC_TLS=off \
  relayna-feedback-broker:demo
```

Run the API and worker in separate terminals from the repository root.

```sh
.venv/bin/python -m uvicorn feedback.app:app --host 127.0.0.1 --port 18480
```

```sh
.venv/bin/python -m feedback.worker
```

Open [the feedback demo](http://127.0.0.1:18480/). An analysis takes about 20 seconds by default. Send new focus terms during processing and watch for both the durable receipt and the worker's outcome. Use **Disconnect** and **Reconnect** during the run to replay missed progress, or reload the page to recover the same task from its URL. **Retry last update** resends the same feedback ID. When activity shows **Feedback sealed**, a new update receives 409. Set `FEEDBACK_DEMO_STEP_SECONDS` on the worker to change the delay between checkpoints and the time the demo shows the sealed phase. Set `FEEDBACK_DEMO_GRPC` on both processes and `FEEDBACK_DEMO_BROKER_WS` on the API to use different broker ports.

The demo uses a dedicated broker and a single local user. Keep the API and broker listeners on loopback. Restarting the API or worker keeps task history in the broker. A replacement worker claims unfinished work after the previous lease expires and resumes from the last recorded checkpoint. `docker stop relayna-feedback-broker` stops the broker and `docker start relayna-feedback-broker` brings it back with its existing data.

## Verify the backend

With the dedicated broker running and the demo worker stopped, run:

```sh
.venv/bin/python -m feedback.verify
```

The check owns its API on port `18481` and starts its own workers. It sends valid and invalid feedback, kills the worker during analysis, restarts the API, and reconnects after the saved status event. It checks lease recovery and the changed result, verifies that a duplicate feedback ID returns its original receipt, and confirms that the broker returns 409 for a new ID both during finalization and after completion. Set `FEEDBACK_DEMO_VERIFY_PORT` if `18481` is in use.

## HTTP and WebSocket contract

- `GET /` serves the demo and `/ui/` serves its assets.
- `POST /demo/tasks` accepts `{"text":"...","focus_terms":["..."]}` and returns HTTP 202 with `{"task_id":"..."}`.
- `GET /demo/tasks/{task_id}/history` returns an array of raw status events in journal order. Fetch it on refresh and deduplicate replayed status events by `event_id`.
- Connect to the SDK's same-origin `/tasks/{task_id}/feedback/ws` endpoint. The status topic is `feedback-demo.status`. Subscribe with `{"op":"subscribe","topic":"feedback-demo.status","task_id":"...","after":"..."}`. Omit `after` to replay from the start. The cursor is the last status event ID the client processed.
- Send a `send_control` command with `task_topic: "feedback-demo.tasks"`, `status_topic: "feedback-demo.status"`, `control_topic: "feedback-demo.feedback"`, the original `task_id`, a stable `feedback_id`, and `payload: {"focus_terms":["..."]}`. A `control_accepted` receipt confirms durable admission. A status event with `status: "feedback"` records the worker's decision.
- A `processing` event carries `meta.step` (0–8), `meta.total_steps`, `meta.focus_terms`, `meta.revision` (starting at 0), and `meta.resumed`. It also carries the SDK's top-level `attempt_id`.
- A `feedback` event carries `meta.spooltail_feedback` with `feedback_id`, `disposition` (`applied` or `rejected`), `revision`, and an optional `reason`.
- A `finalizing` event means the broker has sealed feedback admission. Its `meta.finalization_id` identifies that seal.
- A `completed` event carries `result.focus_terms`, `result.term_counts` (normalized terms mapped to counts), `result.word_count`, `result.character_count`, and `result.revision`. Its `meta.finalization_id` identifies the feedback seal.

Focus terms are case-insensitive single words, up to eight distinct terms and 40 characters per term. An empty list clears the focus. A replacement applies to the entire text, including portions analyzed before the change.
