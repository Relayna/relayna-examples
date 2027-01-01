"""Run a synthetic document goal from a trusted Cell host."""

import argparse
import sys
import time
from pathlib import Path
from uuid import uuid4

from .cell import launch
from .plan import READ, SUMMARY, TITLES
from .supervisor import Approval, run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gateway", required=True)
    parser.add_argument("--app-key-file", type=Path, required=True)
    parser.add_argument("--obo-file", type=Path, required=True)
    parser.add_argument("--document", choices=TITLES, required=True)
    parser.add_argument(
        "--goal", required=True, help="Synthetic goal sent to the approved model"
    )
    parser.add_argument(
        "--approve",
        required=True,
        action="append",
        choices=[READ + "@1", SUMMARY + "@3"],
    )
    parser.add_argument(
        "--require", required=True, action="append", choices=[READ, SUMMARY]
    )
    parser.add_argument(
        "--summary-title-term",
        help="Require a summary only on a case-insensitive title match",
    )
    args = parser.parse_args()

    import httpx
    from relayna.delegation import DelegatedMethodsClient

    from delegated_documents import status_report

    approval = Approval(
        args.document,
        args.goal,
        frozenset(m.split("@")[0] for m in args.approve),
        frozenset(args.require),
        args.summary_title_term,
    )
    deadline = time.monotonic() + 180
    operation = uuid4().hex
    print("Operation", operation, file=sys.stderr, flush=True)

    def active():
        if time.monotonic() >= deadline:
            raise TimeoutError()

    def decide(snapshot):
        decision = launch(snapshot)
        print("Decision Cell", decision["cell_id"], file=sys.stderr, flush=True)
        return decision["result"]

    def wait_summary(grant):
        while True:
            active()
            try:
                event = client.status(grant)["event"]
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 404:
                    raise
            else:
                if event and event["status"] == "completed":
                    return status_report(grant, event)["result"]["text"]
                if event and event["status"] in {"failed", "cancelled"}:
                    raise RuntimeError("Summary unavailable")
            time.sleep(1)

    with DelegatedMethodsClient(
        args.gateway,
        api_key=args.app_key_file.read_text().strip(),
        token_supplier=lambda: args.obo_file.read_text().strip(),
    ) as client:
        print(run(client, approval, operation, decide, wait_summary, active))


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001 - never expose provider or credential details
        sys.exit(
            "Run unavailable. Inspect the original operation before submitting another request."
        )
