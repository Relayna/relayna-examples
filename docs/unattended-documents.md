# Verify a scheduled summary after the caller exits

Approve one title lookup and one isolated summary of `doc-7`. Exit the
approving process before either call runs. A later process claims the
schedule, and another verifies completion and records a single inbox
receipt. Each invocation exits. An external scheduler can invoke the
same commands.

## Test locally

From the Examples root with Python 3.13 and the delegated methods preview
of the [SDK](https://github.com/Relayna/relayna-sdk) in a sibling directory,
run the following command.

```sh
uv run --no-project --python 3.13 --with ../relayna-sdk \
  python -m unittest discover -s tests -p test_unattended_documents.py -v
```

The tests use separate CLI processes and a loopback server with scripted
Gateway responses. They check the due time, exact selection, missing
receipts, checkpoint evidence, cursor gaps, duplicate delivery and
revocation. The timing tests use controlled clocks. The planner tests
supply scripted decisions without making model calls. Use the deployment
steps below for actual elapsed time and isolated inference.

## Prepare a disposable deployment

Follow [delegated documents](delegated-documents.md) to install the SDK,
prepare the upstream services and register both methods. Use Gateway
and SDK versions that support shared operation budgets. Expose both
methods on the first page of the synthetic user's catalog. Set
`DELAY_SECONDS=8` and `CHECKPOINT_PAUSE_SECONDS=30` on the trusted worker
so that delayed work and the prelaunch checkpoint are observable. A live
summary can incur a model charge.

Supply the app policy key in an owner-only file. Provide a trusted,
importable Python function such as `test_identity.current_obo` that takes
no arguments and returns a current user OBO token for the same synthetic
user. The SDK calls the function for each request. The identity provider
must support reacquisition after the caller exits. Keep token handling
outside the example and bound the provider's own network timeouts. Use
only trusted modules on the import path.

From the Examples root in the activated environment, set up the following
shell function with your provider module and loopback Gateway port.

```sh
umask 077
mkdir -p .local
function documents() {
  python unattended_documents.py --state .local/schedule.db \
    --gateway http://127.0.0.1:22780 --app-key-file .local/app.key \
    --token-source test_identity:current_obo "$@"
}
```

## Approve, exit and wake

After reviewing the two discovered methods, approve exactly these
revisions and this input. Use a fresh state path for each independent run.

```sh
documents approve --read demo.document.metadata@1 \
  --summary demo.document.summary@3 --document-id doc-7 --delay 12
```

Expect `scheduled`, a qualified task ID and a Unix due time. The
caller exits without invoking either service. The owner-only SQLite file
contains the due time and two private, single-use grant handles. The
lookup starts a two-operation budget with a 30-minute lifetime. The
summary uses the second slot and inherits the earlier expiry. Issuance
consumes both slots even before dispatch. Each method requires its own
approval. Protect the directory across process restarts. The example
never writes the user token, app key or summary text to the database.

To check enforcement before either service runs, explicitly consent to
a probe that attempts to issue one extra lookup grant under the same root.

```sh
documents verify-budget --consent-probe
```

Expect `budget_exhausted: true`. The probe requires an HTTP 403 from grant
issuance and live authorization for both originals before and after the
denial. If the extra grant succeeds, the probe revokes it and fails. It
never invokes the extra lookup. Continue the approved schedule with
separate processes.

```sh
documents wake
documents checkpoint
```

The first process waits until due, claims the schedule once, verifies
the title and submits the summary. It reports `submitted` and
`title_verified: true`. The second waits for `checkpointed` and prints
the attempt ID. The standard delay accepts 1–900 seconds. Status polling
defaults to 180 seconds and accepts `--timeout` values from 1 to 600.

## Run a 15-minute delay

For a fresh schedule, replace `--delay 12` in the approval command with
`--delay 900`. Keep the standard 30-minute grant lifetime by leaving out
`--overnight`. Exit the approving process and run `documents wake` on the
same running host at or just after the printed due time. Expect
`elapsed_seconds` of at least 900. Continue with `documents checkpoint`.

For delays over 300 seconds, an early wake exits with code 1 without
sleeping or claiming the schedule. Both wall time and the monotonic
clock must show the full interval. Wake requires at least ten minutes
left on both grants, so start promptly when the schedule is due.

## Schedule an overnight run with Pilot Runner

For a separate run, use a fresh state file in the shell function and
prepare the [isolated Pilot Runner](pilot-runner.md). The two flags below
are independent. Omit `--planner` to use the fixed order, or omit
`--overnight` and use a short delay to check the planner immediately.

```sh
documents approve --read demo.document.metadata@1 \
  --summary demo.document.summary@3 --document-id doc-7 \
  --overnight --delay 43200 --planner
```

The example records the approval time after both grants arrive. The
overnight delay accepts 3,600–72,000 seconds. The root requests the
delay plus one hour. The child requests at most the remaining root
lifetime. Both must leave at least ten minutes at wake. The approving
process exits. Keep the same trusted host running so its monotonic clock
continues across processes. Arrange a separate invocation of
`documents wake` at or after the printed Unix due time. The application
does not start a background scheduler.

An early overnight wake exits with code 1 before claiming the schedule.
Both wall time and the monotonic clock must show the requested interval.
The successful wake reports `elapsed_seconds` and checks both original
grants. The operator must supply fresh user credentials for the same
application and actor. Wake never mints replacement grants.

With `--planner`, the supervisor asks a fresh Cell to choose each action
from the remaining approved methods. Either method can run first. The
planner sees only the synthetic title or a queued marker as an observation.
Continue with `documents checkpoint` and the recovery steps below. Once
the summary is ready, a third decision must select `finish` before delivery.
The CLI reports the action, Cell ID and execution ID for each decision.
It reserves a decision slot before launch. If the outcome is uncertain,
inspect the original execution. The slot cannot launch a second call.

## Verify recovery and delivery

For a restart drill, have the operator restart only the trusted worker
during the checkpoint pause. Keep broker state and Cell running. The CLI
does not restart anything. After the broker reassigns the task, run the
following commands.

```sh
documents finish --require-reclaim
documents inbox
```

Without a restart, use `documents finish` instead. Both paths require
scheduled work, a checkpoint, one processing event and one completion
with matching attempt, Cell and execution evidence. The restart check
additionally requires a different processing attempt from the checkpoint.
Compare the reported execution with Cell's audit and cleanup records.

Expect `completed`, the original task ID, `gap_recovered: true` and
`receipts: 1`. The CLI checks exclusive replay, supplies an unknown cursor
and verifies that the SDK recovers a fresh snapshot and retained history.
It attempts delivery twice and stores only the task ID and a fingerprint
of the synthetic result in the inbox. In the same SQLite transaction it
records two distinct delivery IDs, one per operation. Inspect the
`deliveries` array in the authorized `finish` or `inbox` response.
Repeating `finish` reports `new_message: false` with the original two
IDs and reuses the recorded final decision. Both grants must still
authorize every delivery and inbox read.

For a trusted local integration, `schedule.lookup` and `schedule.summary`
hold the private SDK handles. The `observations` table records each
operation ID, completion time and fingerprint. Use only committed
`delivery` rows to report delivery. A completed operation may still be
withheld. Keep the database private and use the authorized CLI for reads.

```sh
documents revoke
documents inbox
```

Expect `revoked` and `withheld: true`. The final inbox read exits with
code 1 and prints no receipt. To test withholding before publication,
revoke after the checkpoint instead of running `finish`. Revocation does
not undo work already performed.

If a receipt is lost, keep the original database. A second `wake` fails
even if the first invocation timed out. Use `finish` to check an uncertain
task submission. If no task appears, reconcile both operations with
Gateway before approving any new run.
