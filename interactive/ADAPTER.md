# Search a read-only HTTP API

Run the interactive worker with `INTERACTIVE_SERVICE=search`. Use the same private
broker, Gateway credentials and command as in the [worker guide](README.md).
The worker calls a fixed JSON endpoint once per search task and returns a JSON
list of sources in `result.text`. The coordinator can start a new task with
different parameters after the previous task has completed.

## Run without a provider

The [sample configuration](search.json) uses the private hostname `fixture`
and port 8080. Start `uvicorn fixture:app --host 0.0.0.0 --port 8080` on the
same isolated container network with that name. The conversation profile
in Relayna Deploy does this automatically. Do not publish the fixture port.

Submit `{"query":"solar energy","limit":4}`. Expect four synthetic records.
The second is a syndicated copy of the first. Passing this array to the
filter worker leaves three. Adding `"published_after":"2026-01-01"` to
the search excludes the 2025 sample. The fixture labels the requested
topic and language and returns sample data for any query.

Run the adapter checks from this directory with the example dependencies installed.

```sh
python -m unittest discover -s tests -p test_adapter.py -v
```

## Configure a provider

Set `SEARCH_CONFIG` to a read-only operator-owned JSON file. The following
example illustrates a nested result list and combined filter parameter.
Replace the placeholder endpoint with an approved provider.

```json
{
  "title": "Research publications",
  "description": "Find publications by keywords and date.",
  "endpoint": "https://provider.example/works",
  "params": {
    "search": "{query}",
    "count": "{limit}",
    "filter": ["language:{language}", "from_date:{published_after}"]
  },
  "items": "data.results",
  "fields": {"title": "title", "url": "links.0.href", "snippet": "description"}
}
```

- This adapter supports GET requests with query parameters. The operator
  controls the destination, parameter names and response projection.
  Use HTTPS outside the local fixture. Restrict network egress to the chosen
  provider. Only send queries that may be shared with that provider.
- Use `{query}` for the required search terms (up to 512 characters).
  The result limit defaults to four and ranges from one through ten.
  Language defaults to `en` and accepts two-letter codes. Dates use
  `YYYY-MM-DD`, inclusive. Lists join with commas, omitting each template
  whose input is absent. Language and date controls appear only when mapped.
- Dotted paths select object keys and zero-based list offsets. For providers
  with a word-to-positions index, optionally set `inverted_abstract` to
  its path within a record to append an excerpt to the snippet.
  Treat all retrieved text as untrusted content. The adapter never fetches
  links from results. Invalid links are omitted.
- For header authentication, use `"auth_header":"X-API-Key"` or
  `"auth_header":"Authorization"` (Bearer) and mount a raw credential at
  `SEARCH_KEY_FILE`. Keep it out of the configuration and task payload.
- The adapter refuses redirects and compressed responses, caps the JSON
  response at 2 MiB and enforces a 12-second total request deadline.
  Connection errors and HTTP 502, 503 and 504 get one retry. Rate limits
  and malformed responses fail the task. An empty list is a valid result.

## Wrap another JSON API

Use [rest.json](rest.json) for a self-contained example. Run the same fixture
and worker commands as above with `INTERACTIVE_SERVICE=report` and
`REST_CONFIG=/app/rest.json` in the worker container. A task with
`{"text":"Demand grew.","title":"Energy update"}` sends a POST request to
the private fixture. The worker extracts `document.text` and returns
`# Energy update` followed by a blank line and the supplied text. This
read-only operation formats text in memory. It does not save a file.

For a new service, mount a reviewed JSON configuration read-only, choose a
distinct service ID and register that worker and its own key. The endpoint
must be a fixed HTTPS URL. Only the private report fixture may use HTTP.
Keep URL credentials, user-controlled hosts and query strings out of the
endpoint. Limit network egress to the approved destination. Redirects are
disabled. Use `REST_KEY_FILE` and `auth_header` set to `Authorization`
(Bearer) or `X-API-Key` for a file-mounted credential. No credential
belongs in a descriptor or task.

- Map query names under `params` and nested object paths under `body` to
  properties of the closed input schema. Values are typed strings,
  integers or booleans. Missing optional fields are omitted unless a
  default is declared. Use dotted keys and numeric array positions in
  `result`. A selected JSON object or list becomes JSON text.
- GET and DELETE take query parameters only. POST, PUT and PATCH can
  combine query parameters with a JSON body. Responses are limited to
  2 MiB of uncompressed JSON and 32,000 characters after selection.
- Mark only pure reads and stateless transformations as `read_only`.
  These support GET or POST and up to two retries on transient responses
  or connection and timeout errors, within a 20-second budget.
- For an operation that changes external state use `side_effects` set to
  `external`, zero retries and a server that durably enforces
  `Idempotency-Key`. Set `honors_idempotency_key` to true only after
  verifying that behavior. Each attempt for the same task sends the same
  key. A new task has a new key. Use an explicitly authorized form
  submission with `confirm_external_action` set to true. Do not grant
  write access to an untrusted caller. A timeout or cancellation cannot
  reverse a completed remote operation. Reconcile the original task
  with the provider before creating another one. No write service is
  enabled in the supplied demo.

### Start from an OpenAPI document

From this directory, use the worker environment to generate a candidate
from a local OpenAPI 3 JSON file. Pass the operation ID and result path.

```sh
python rest_import.py provider.json formatReport document.text > candidate.json
python -m unittest discover -s tests -p 'test_*adapter.py' -v
```

The importer reads inline scalar query parameters and flat JSON request
objects. It never fetches references, calls a server or registers a service.
It emits an unusable relative endpoint and `review_required` policy on
purpose. Inspect all field mappings, constraints and descriptions. Supply
the approved absolute URL, side-effect policy and authentication before
loading the configuration. For complex request structures use a manually
reviewed mapping or a native worker.
