# Recover one approved archive write

What if the destination stores a document and the worker dies before
confirming it? This example commits a synthetic archive row, exits the
process at that boundary and recovers the receipt on the next run.

The SDK's `EffectBridge` owns the reservation, stable request key and
completion checkpoint. A local application records an exact approval
before handing off to the SDK. SQLite stands in for a trusted grant
record, checkpoint store, destination and inbox. They use separate
transactions in one file. A local status sink calls the SDK handler
without opening its broker connection. This exercise uses no Gateway,
live identity, broker lease, model or Cell execution. See
[delegated documents](delegated-documents.md) for the isolated agent.

## Start a request

From the Examples root, use Python 3.13, uv, Git and a fresh directory.
The SDK source is pinned to the commit behind `sdk-v1.19.1`.

```sh
umask 077
mkdir -p .local
work=$(mktemp -d .local/archive.XXXXXX)
uv venv --python 3.13 "$work/env"
. "$work/env/bin/activate"
uv pip install 'git+https://github.com/Relayna/relayna-sdk.git@dd8684db79629666b4e1afeec27cee31213d27e2'
function archive_demo() {
  python effect_recovery.py "$work/request.db" "$@"
}
archive_demo create
archive_demo run
```

Each process prints the same `waiting_for_approval` request. Review the
operation ID, revision `1` and document `doc-7`. There is no destination
write yet. The synthetic grant expires one hour after creation. Run
`archive_demo cancel` to stop here, or approve the exact selection by
replacing the placeholder below. A changed ID, revision or document and
a second approval all fail with `approval_mismatch`.

```sh
archive_demo approve '<operation ID>' 1 doc-7
```

## Lose a receipt and recover it

The `crash` command deliberately exits with code 75 after the archive
commit, before the handler receives the receipt. Use it only on this
disposable fixture. Keep the same file through every restart.

```sh
archive_demo crash || test "$?" -eq 75
archive_demo inbox
archive_demo run
archive_demo run
archive_demo inbox
```

The first inbox is empty. Recovery returns `completed` with
`new_message: true`. Replaying completion returns `new_message: false`.
The last command prints `{"inbox": ["Archived doc-7"]}`.

Before the first write the adapter records the SDK key. On recovery it
looks up the receipt by that key and operation and checks the document.
A missing or conflicting receipt after reservation leaves the outcome
uncertain. The worker reports `outcome_unknown` and stops. Reconcile at
the destination before taking any further action. Do not declare a real
upstream idempotent unless it can enforce this guarantee.

## Withdraw access

```sh
archive_demo revoke
archive_demo inbox
```

The read exits with code 1 and reports `denied` and `revoked`. The
example checks the current grant before dispatch, reconciliation,
inbox publication and each read, even after completion. Cancellation
and revocation cannot undo a committed write.

Run the regression tests in the same environment.

```sh
python -m unittest discover -s tests -p test_effect_recovery.py -v
```

The tests restart real Python processes, reject any second archive
insert with a database trigger, remove a receipt or checkpoint, and
check cancellation, expiry and revocation around the commit boundary.
The local fixture assumes a trusted database and a single operator.
It does not authenticate a reviewer or prove distributed delivery.

## Lose an HTTP response after a filesystem write

Use the same environment to run the external destination tests.

```sh
python -m unittest discover -s tests -p test_http_archive.py -v
```

These tests start a separate authenticated loopback HTTP server and restart
both processes. The destination accepts only revision `1` of the synthetic
`doc-7` archive request. It syncs a private file, links it under the SDK
request key without overwriting any receipt and syncs the directory. It
then drops the HTTP response. The worker exits with code 75. A new worker
uses GET to reconcile the original key, operation and document. The tests
check that a missing receipt produces `outcome_unknown` without another PUT,
that a revoked request cannot reconcile, and that an unauthorized caller
cannot read or write the archive.

To repeat manually, use the private directory created above. Keep the
directory on a local filesystem that supports hard links. Choose an unused
port and start the server in the background.

```sh
python -c 'import secrets; print(secrets.token_hex(24))' > "$work/archive.key"
python archive_service.py --directory "$work/files" --port 23881 \
  --key-file "$work/archive.key" --drop-reply &
archive_pid=$!
function http_archive() {
  python effect_recovery.py "$work/http.db" --archive-port 23881 \
    --archive-key-file "$work/archive.key" "$@"
}
http_archive create
```

Wait for the server to print its port. Review the operation from `create`
and substitute its ID below.

```sh
http_archive approve '<operation ID>' 1 doc-7
http_archive crash || test "$?" -eq 75
http_archive run
http_archive run
http_archive inbox
http_archive revoke
kill "$archive_pid"
```

Expect one PUT, one GET and one inbox receipt. The archive file lives
outside the worker database. Approval and revocation still use the local
fixture. Use only disposable data on a trusted loopback host.
