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
revocation. They make no model calls. Run the scenario below to test an
actual deployment.

## Prepare a disposable deployment

Follow [delegated documents](delegated-documents.md) to install the SDK,
prepare the upstream services and register both methods. Expose both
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
contains the due time and two private, single-use, 30-minute grant
handles. Protect the directory across process restarts. The example
never writes the user token, app key or summary text to the database.

```sh
documents wake
documents checkpoint
```

The first process waits until due, claims the schedule once, verifies
the title and submits the summary. It reports `submitted` and
`title_verified: true`. The second waits for `checkpointed` and prints
the attempt ID. The local delay accepts 1–300 seconds. Status polling
defaults to 180 seconds and accepts `--timeout` values from 1 to 600.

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
of the synthetic result in the inbox. Repeating `finish` reports
`new_message: false`. Both grants must still authorize every delivery and
inbox read.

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
