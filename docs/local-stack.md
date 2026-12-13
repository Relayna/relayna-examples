# Start a local stack

Choose **Developer** for the native worker or direct SDK. Choose **Gateway and
Studio** to submit with a scoped key and compare the result in Studio.
The [handler check](index.md) and [image check](cell.md#check-the-workload-image)
work without this stack.

## Prepare a disposable workspace

Use Git, Python 3.13, Docker with Buildx and Compose v2, and network access
to fetch sources and images. The Studio images target Linux AMD64. On
Apple Silicon, enable emulation or follow [Deploy’s native build instructions](https://github.com/Relayna/relayna-deploy).
Use a local Docker context on a trusted machine. Stop if the project name,
image tags or ports below already belong to another stack.

From `relayna-examples/`, clone [Relayna Deploy](https://github.com/Relayna/relayna-deploy)
beside it. Use a fresh checkout for the examples. Keep the same shell for
setup and shutdown. If the sibling checkout is already prepared, skip the clone.

```sh
git clone https://github.com/Relayna/relayna-deploy.git ../relayna-deploy
cd ../relayna-deploy
export COMPOSE_PROJECT_NAME=relayna-examples
export RELAYNA_SDK_PORT=22779 RELAYNA_SPOOLTAIL_PORT=22743
export RELAYNA_GATEWAY_PORT=22780 RELAYNA_GATEWAY_CONTROL_PORT=22781
export RELAYNA_STUDIO_PORT=22782
python3 build.py --init-env
```

Deploy creates `.env` or keeps the existing one. Leave it private. This
guide uses alternate loopback ports so the commands match the terminal runs.

| Listener | Guide | Deploy default |
| --- | --- | --- |
| SDK HTTP | `22779` | `18379` |
| Spooltail gRPC | `22743` | `17443` |
| Gateway proxy | `22780` | `18380` |
| Gateway control | `22781` | `18381` |
| Studio | `22782` | `18382` |

Choose **one** startup path. The developer override publishes the SDK and
broker on loopback. Leave it out of a governed stack when you only need
Gateway and Studio.

## Developer

From `relayna-deploy/`, build the two reference images and start the SDK and
broker.

```sh
python3 build.py --image sdk --image spooltail
docker compose -f compose.yaml -f profiles/developer.compose.yaml up -d --wait
curl -fsS http://127.0.0.1:22779/relayna/capabilities
```

Check for `"topology_kind":"spooltail"` and `spooltail.task_history.v1`.
Then run `cd ../relayna-examples` and choose the [direct SDK client](task-client.md#use-the-developer-sdk)
or the [native worker](worker.md).

## Gateway and Studio

From `relayna-deploy/`, build the reference images and start the governed
profile. Wait for startup to succeed before running the smoke test.

```sh
python3 build.py
docker compose --profile gateway --profile studio up -d --wait --wait-timeout 300
```

Still in `relayna-deploy/`, register the `reference` service, create the scoped
key and check a separate echo task through Gateway and Studio.

```sh
python3 smoke.py --gateway http://127.0.0.1:22780 \
  --control http://127.0.0.1:22781 --studio http://127.0.0.1:22782
test -s .local/reference.key
```

Continue only after `Reference workflow passed for reference-…` and a
successful file check. Keep `.local/reference.key` private. If smoke reports
a conflicting registration, project or key, stop and verify the Deploy
checkout and project. Preserve the original key and data volumes.

Run `cd ../relayna-examples` and [submit your own task](task-client.md).

## Check startup and stop

For a refused connection or slow startup, check `docker compose ps -a` in
`relayna-deploy/` with the same project name. Wait for a healthy SDK.
On the governed stack, a successful `studio-migrate` exits with code 0.
If a service fails, inspect its local logs before submitting. Keep raw logs
and expanded Compose configuration private.

After the task finishes, return to `relayna-deploy/` and use the command
for the profile you started. Both keep named volumes.

**Developer**

```sh
docker compose -f compose.yaml -f profiles/developer.compose.yaml down
```

**Gateway and Studio**

```sh
docker compose --profile gateway --profile studio down
```
