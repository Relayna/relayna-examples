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
