# Approve a document lookup or an isolated summary

A synthetic user can read a title immediately or queue a one-sentence
summary. Both calls use the same SDK client. The agent sees one fixed
document through a lookup inside its image. The worker keeps the broker
lease, the grant reference and the Cell launcher outside that image.

This example requires matching **delegated methods preview** checkouts of
[Protocol](https://github.com/Relayna/relayna-protocol),
[Gateway](https://github.com/Relayna/relayna-gateway),
[SDK](https://github.com/Relayna/relayna-sdk),
[Spooltail](https://github.com/Relayna/relayna-spooltail) and
[Cell](https://github.com/Relayna/relayna-cell). Use a disposable test
environment, synthetic accounts and the fabricated documents only.
For a standalone API without these prerequisites, use the
[loopback lookup](document-metadata.md).

## Check the contracts locally

Start in the Examples root with Python 3.13, uv and the sibling checkouts.
Use a fresh virtual environment. The tests run without a model or broker.

```sh
uv venv --python 3.13
. .venv/bin/activate
uv pip install '../relayna-sdk[spooltail]' ../relayna-spooltail/python -r interactive/requirements.txt
python -m unittest discover -s tests -p test_delegated_documents.py -v
(
  cd interactive
  METHODS_EXAMPLES=../../relayna-protocol/contracts/preview/methods/examples.json \
    python -m unittest discover -s tests -p 'test_*metadata*.py' -v
)
```

The first suite exercises synthetic document selection, refusal outside
Cell, revision changes, lost receipts and withholding a result on missing
evidence or lost authority. The ten metadata tests include checks for
missing, duplicate and incorrect service credentials. Scripted HTTP
responses exercise the client contract. A live run also needs the services
below.

## Prepare the upstream services

Build three images with BuildKit. Keep the worker and workload separate.
The worker build reads the local SDK and Spooltail Python source.

```sh
docker build -t demo-metadata:local -f interactive/Dockerfile.metadata interactive
docker build -t demo-summary:local --build-arg SUMMARY_MODEL=approved-model summary
docker build -t demo-worker:local --build-context sdk=../relayna-sdk \
  --build-context spooltail=../relayna-spooltail/python summary_worker
```

Run the metadata container privately on port 8080. Mount its dedicated
Gateway upstream credential read-only and set `SERVICE_KEY_FILE` to its
path. Only an authenticated `POST /metadata` can retrieve a title.
The unauthenticated developer fixture must stay on loopback.

Load the **summary** image into the Cell controller's engine. Use a
[prepared gVisor host](cell.md#use-a-prepared-cell-host) with task inference
enabled for the summary registration and the same model alias. Configure
the trusted Cell inference proxy for a scoped Chat Completions endpoint
that permits one nonstreaming, tool-free call. Keep any provider key at
that endpoint. A model call can incur charges. Cell runs
`/opt/relayna-cell/task` with just the payload on stdin. The OpenAI Agents
SDK runs one turn with tracing disabled. A missing proxy, failed inference
or invalid output fails the attempt. Never run the agent as the worker.

Run the **worker** privately on port 8090 as a single trusted supervisor.
Give only this supervisor access to the operator directory on the Cell
host, including `/run/relayna-cell/cell-task` and
`/run/relayna-cell/api.sock`. Use a read-only mount, drop Linux capabilities
and disable privilege escalation. The launcher must support worker-death
notification and inference. The worker refuses startup without the launcher
or socket. Set the following in trusted deployment configuration.

| Setting | Value |
| --- | --- |
| `CELL_IMAGE` | Immutable image reference or ID of the summary workload in Cell's engine |
| `SERVICE_KEY_FILE` | Read-only file with the summary registration's dedicated upstream credential for incoming requests and grant checks |
| `GATEWAY_ORIGIN` | Trusted Gateway proxy origin using HTTPS. For an isolated test cluster only, `ALLOW_INTERNAL_HTTP=1` permits an internal service origin supported by the SDK. |
| `SPOOLTAIL_TARGET` | Private TLS gRPC endpoint of a Spooltail 2.0 broker with leased checkpoints and deferred settlement |
| `GRPC_DEFAULT_SSL_ROOTS_FILE_PATH` | Broker CA file |
| `SPOOLTAIL_WORKER_TOKEN_FILE` | Broker worker credential file |
| `SPOOLTAIL_CHECKPOINT_FILE` and `SPOOLTAIL_CHECKPOINT_NAMESPACE` | Checkpoint credential file and matching private namespace |

Use dedicated credentials for each service and purpose. Never put raw
user, operator, app, broker or model credentials in payloads, images,
logs or task metadata.

## Register and discover

Use Gateway's delegated methods configuration with a trusted test issuer,
a designated consent broker, an authorized user and a dedicated policy
key. Require an on-behalf-of (OBO) user token with the Gateway audience,
tenant, user, authorized party and invocation scope. An application key
alone cannot represent the user. Follow the Gateway preview guide for
the required policy, binding and authentication checks.

| Registration | Descriptor | Private upstream |
| --- | --- | --- |
| `demo-metadata` | Protocol methods example `demo.document.metadata`, revision `1`, permission `documents:read` | Metadata service. Permit POST only. |
| `demo-summary` | `summary_worker/method.json`, revision `3`, permissions `documents:read` and `summaries:create` | Trusted worker. Enable task routes and the isolated launcher. Permit GET and POST. |

Use a different upstream bearer credential for each registration. Assign
the policy key to both services and explicitly include its ID in every
required permission. Keep the raw worker routes private.

From the Examples root in the activated environment, provide the test
application policy key and current user OBO token in separate owner-only
files. The test identity application must supply and refresh the OBO token
for the **same** user. The client rereads the token for every request.
Use a trusted HTTPS origin or a loopback port-forward to Gateway.

```sh
umask 077
mkdir -p .local
function document_client() {
  python delegated_documents.py --gateway http://127.0.0.1:22780 \
    --app-key-file .local/app.key --obo-file .local/user.obo "$@"
}
document_client --list
```

Inspect the returned IDs, revisions, permissions and schemas. These
commands assume both advertised operations match the table. Run each
approval only with explicit consent for that exact input and revision.

```sh
document_client --approve demo.document.metadata@1 --document-id doc-7 --state .local/title.json
document_client --approve demo.document.summary@3 --document-id doc-7 --state .local/summary.json
document_client --status --state .local/summary.json
```

Expect `{"title":"Lunar garden"}` for the lookup and a qualified task ID
for the summary. Check status again using the same file until terminal.
A successful summary reports `completed`, the original task ID, a Cell ID,
an execution ID and a nonempty sentence in `result.text`. Wording varies.
Verify the matching execution and cleanup in the Cell audit.

Each approval reserves a new owner-only file, saves the single-use
ten-minute grant before invocation and sends the business input once.
Keep the file private. After a lost receipt, inspect the existing task
using `--status`. If the file is empty or a synchronous outcome is
uncertain, reconcile with Gateway before requesting another operation.
Never replace the file to force a retry.

## Exercise the failure paths

- Revoke using `document_client --revoke --state .local/summary.json`.
  Expect `{"revoked":true}`. A subsequent status check must fail with no
  result. Revocation cannot undo an already dispatched action.
- For a separate recovery run, configure `DELAY_SECONDS=8` and
  `CHECKPOINT_PAUSE_SECONDS=30` on the trusted supervisor. Restart only
  that worker at the prelaunch checkpoint. Preserve broker and checkpoint
  storage. Verify a new attempt, the original task ID and just one Cell
  execution. Never infer completion from a submission receipt.
- For a negative control on a separate disposable worker, set
  `CELL_TEST_UNAVAILABLE=1` at startup. It selects an absent operator
  socket for the attempt. A new approved task must fail without a result.
  This exercises missing launcher connectivity. Confirm an unavailable
  gVisor runtime separately with Cell's runtime checks.
