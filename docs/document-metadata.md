# Look up a synthetic document

This legacy API looks up a title in a fixed table. It accepts a JSON body
over POST and returns the answer immediately. It creates no task, stores
no input and makes no outbound calls.

## Start the service

Use Python 3.13, uv and curl. Run from the Examples root on a trusted host.
Keep the service on loopback because anyone who can reach it can read both
synthetic titles. It needs no SDK, model, broker or credentials.

```sh
uv run --no-project --python 3.13 --with-requirements interactive/requirements.txt \
  uvicorn --app-dir interactive metadata_service:app --host 127.0.0.1 --port 22784
```

In a second terminal, send the lookup directly to the service.

```sh
curl --noproxy '*' -fsS http://127.0.0.1:22784/metadata \
  -H 'Content-Type: application/json' -d '{"document_id":"doc-7"}'
```

Expect HTTP 200 and the following body on every call.

```json
{"title":"Lunar garden"}
```

Try `doc-8` for `{"title":"Orbit atlas"}`. An unknown ID returns 404.
The request must contain only `document_id`, a string of 1 to 64 characters.
Invalid bodies return 422. Inspect `/openapi.json` for the input and output
schemas. Stop Uvicorn with Ctrl+C.

## Check the HTTP contract

From the Examples root, run the same app in memory.

```sh
cd interactive
uv run --no-project --python 3.13 --with-requirements requirements.txt \
  python -m unittest discover -s tests -p test_metadata_service.py -v
```

Expect four passing tests covering both titles, unknown IDs, invalid bodies
and rejection of PUT, PATCH and DELETE. These checks exercise the upstream
only. Caller authentication, filtered discovery and capability revision
checks belong at Gateway. A direct lookup bypasses those checks.

## Compare the preview contracts offline

With sibling [Protocol](https://github.com/Relayna/relayna-protocol) and
[SDK](https://github.com/Relayna/relayna-sdk) checkouts that include the
methods preview, run from the Examples root.

```sh
cd interactive
METHODS_EXAMPLES=../../relayna-protocol/contracts/preview/methods/examples.json \
  uv run --no-project --python 3.13 --with ../../relayna-sdk --with-requirements requirements.txt \
  python -m unittest discover -s tests -p 'test_*metadata*.py' -v
```

Expect eight passing tests. The four additional checks compare the SDK
binding with Protocol, change the advertised method ID and route, and
verify that an empty catalog or a changed revision stops the caller before
POST. They use scripted HTTP responses and require no Gateway.

## Check discovery through Gateway

This optional scenario requires matching **methods preview 1.0** checkouts.
The ordinary worker and portable service pins can stay as they are.

* Use an SDK checkout that provides
  `relayna.methods.MethodsClient` and `read_only_registration`. The commands
  below assume it's beside Examples.
* Use a fresh [Gateway](https://github.com/Relayna/relayna-gateway) with the
  caller-scoped methods preview, an empty disposable database and key-only
  authentication. Run Gateway on the same host as the upstream so both can
  use loopback. Use the proxy and control ports of that instance below.
* Save its test operator token in an owner-only `.local/operator.key` file.
  The operator must be able to create projects, policies, services and keys
  and update services. Use only a disposable instance. The script creates
  project `metadata-demo`, service `demo-metadata`, a project policy and two
  ten-minute keys. It changes the service's permissions and revision.

Start the upstream as above. With it still running, use a second terminal
at the Examples root. Run once against the empty instance.

```sh
uv run --no-project --python 3.13 --with ../relayna-sdk \
  --with-requirements interactive/requirements.txt \
  python interactive/discover_metadata.py --operator-key-file .local/operator.key \
  --proxy-port 22780 --control-port 22781
```

The expected output is one JSON object.

```json
{"method":"demo.document.metadata","result":{"title":"Lunar garden"},"restricted":"hidden","revoked":403,"stale":409}
```

1. Both keys have service access. The reader starts with an empty catalog.
   The script enables the registration and assigns only the reader
   `documents:read`. The caller selects the sole supported read from the
   catalog. The SDK describes it and posts to the advertised route.
2. The restricted key must see an empty list and a `method_not_found` 404
   when describing the same ID.
3. Two new calls test changes between the SDK's description and the POST.
   Removing the reader's permission must yield 403. After permission is
   restored, changing the revision from `1` to `2` must yield 409.
   Only the first successful POST should appear in the upstream access log.

These are direct, authenticated callers. The SDK supplies the methods
version, capability ID, revision and a fresh operation ID for each call.
No delegated grant is involved. Keep the operator token on the control
listener. Stop the upstream and discard the disposable Gateway state after
the run, including after a partial failure. Start fresh before repeating.
