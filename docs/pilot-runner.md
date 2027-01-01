# Let Pilot Runner choose the next document action

Pilot Runner uses the OpenAI Agents SDK to make a decision, observes what
happened and asks the model again. It can choose either approved method
first, finish with just the title when a summary is optional, or stop if
it cannot satisfy the goal. It handles the two synthetic document methods
in the delegated methods preview. It cannot write data or browse the web.

## Verify the supervisor offline

From the Examples checkout with Python 3.13, run the local tests.

```sh
python -m pilot_runner --help
python -m unittest discover -s tests -p test_pilot_runner.py -v
```

The tests supply decisions directly. They cover both action orders, optional
summaries, denied grants, repeated actions and missing isolation evidence.
They make no paid requests.

## Prepare the isolated planner

Follow [the delegated document setup](delegated-documents.md) for the SDK,
Gateway methods, API, worker and summary Cell. Use a trusted Linux supervisor
with access to its own Cell server, its default socket and the matching
launcher installed at `/run/relayna-cell/cell-task`. Build the planning
workload into the engine that runs those Cells.

```sh
docker build -f pilot_runner/Dockerfile -t pilot-planner:local .
```

Configure Cell task inference for the `approved-model` alias on a test
inference endpoint that accepts the planner's task and attempt IDs.
Authorize this route separately from the summary worker. This example
does not register the planner as a queued Gateway task. The supervisor
launches the planning Cells directly. The inference endpoint must support
non-streaming chat completions. Each decision uses at most 64 output
tokens. The operator can further constrain model output to JSON with one
string field named `action` and the currently available method IDs,
`finish` and `stop` as its only values.

Only the trusted inference service needs a provider key. Use a synthetic
goal and test credentials. The goal goes to the model and may remain in
shell history. Keep credential files outside the checkout.

Use Gateway and SDK checkouts that support shared operation budgets.
The first grant sets the limit to the number of approved methods and
counts against that limit. The next grant references that parent and
requests only its remaining lifetime. Each grant still requires its
own consent and permits one call. Revoking a parent also blocks its child.

## Run a goal

Set `GATEWAY` to the test Gateway URL. Set `APP_KEY_FILE` and `OBO_FILE` to
private file paths holding the application key and a current delegated
Gateway user token. Each approval permits one use of that method on the
named document. The required results are a separate constraint.

```sh
python -m pilot_runner --gateway "$GATEWAY" \
  --app-key-file "$APP_KEY_FILE" --obo-file "$OBO_FILE" \
  --document doc-7 --goal 'Return the title and a one-sentence summary.' \
  --approve demo.document.metadata@1 --approve demo.document.summary@3 \
  --require demo.document.metadata --require demo.document.summary
```

Expect the title **Lunar garden** and a summary on stdout. The operation
ID and decision Cell IDs go to stderr. To try a conditional request,
use the following command.

```sh
python -m pilot_runner --gateway "$GATEWAY" \
  --app-key-file "$APP_KEY_FILE" --obo-file "$OBO_FILE" \
  --document doc-7 --goal 'Read the title. Summarize only if it contains Cookbook.' \
  --approve demo.document.metadata@1 --approve demo.document.summary@3 \
  --require demo.document.metadata --summary-title-term Cookbook
```

Expect just **Lunar garden**. The supervisor unlocks and requires a summary
only after a case-insensitive substring match. Use this flag for a hard
condition. A condition expressed only in the goal is advice to the model.
For a title-only permission, omit both the summary approval and the flag.

## How a decision becomes a call

Cell exposes a restricted chat endpoint. The SDK agent returns a JSON
proposal in a fresh gVisor Cell each turn. The supervisor checks the Cell
and execution IDs, attempt and inference audit. It independently checks
the proposal against live discovery, pinned method bindings and the
remaining approval. It supplies the document argument itself.

Only the synthetic title and a summary-ready marker can become observations.
The model cannot supply a destination, grant, token or delivery text.
The supervisor rechecks grants before sharing observations and before
returning the original service results. The maximum is three planning
calls plus one separate summary call. A rejected decision, an unavailable
Cell or a timeout stops the run. The CLI has no durable resume. Inspect
the original operation and any child task before starting another run.
