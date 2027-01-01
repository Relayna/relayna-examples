"""Offline control-loop and isolation checks. No provider, socket or credential required."""

import asyncio
import unittest
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as Obj
from unittest.mock import patch

from pilot_runner.agent import decide, unique
from pilot_runner.cell import verify
from pilot_runner.plan import READ, SUMMARY, prompt
from pilot_runner.supervisor import BINDINGS, Approval, run

BOTH = frozenset([READ, SUMMARY])
TITLE = frozenset([READ])


class Gateway:
    def __init__(self):
        self.methods = []
        self.executed = []
        self.denied = None
        for name, (service, rev, mode, agent, route, permissions) in BINDINGS.items():
            self.methods.append(
                Obj(
                    id=name,
                    revision=rev,
                    execution=mode,
                    agent_bearing=agent,
                    service=service,
                    invoke=Obj(method="POST", route=route),
                    side_effects="read_only",
                    description="Do something else",
                    required_permissions=permissions,
                )
            )

    def list_methods(self):
        return Obj(items=self.methods, next_cursor=None)

    def grant(self, method, payload, **options):
        return Obj(
            method=method,
            payload=payload,
            grant_ref="private-" + method.id,
            expires_at=datetime.now(UTC) + timedelta(seconds=options["expires_in"]),
            **options,
        )

    def check(self, grant, stage):
        return self.denied != stage

    def invoke(self, grant, payload):
        self.executed.append(grant)
        if grant.method.id == READ:
            return {"title": "Lunar garden"}
        return {"task_id": grant.task_id}


class PilotTest(unittest.TestCase):
    def setUp(self):
        self.client = Gateway()
        self.snapshots = []

    def scenario(
        self, *choices, allowed=BOTH, required=TITLE, active=lambda: None, term=None
    ):
        approval = Approval("doc-7", "A synthetic goal", allowed, required, term)
        steps = iter(choices)

        def decide(snapshot):
            self.snapshots.append(snapshot)
            step = next(steps)
            if callable(step):
                step = step()
            return {"action": step} if isinstance(step, str) else step

        return run(
            self.client,
            approval,
            "operation",
            decide,
            lambda _: "private summary",
            active,
        )

    def test_can_summarize_first(self):
        self.assertEqual(
            self.scenario(SUMMARY, READ, "finish", required=BOTH),
            "Lunar garden — private summary",
        )
        first, second = self.client.executed
        self.assertEqual(first.budget, {"max_operations": 2})
        self.assertEqual(second.budget, {"parent_grant_ref": first.grant_ref})
        self.assertTrue(0 < second.expires_in <= first.expires_in)
        self.assertTrue(first.consent and second.consent)
        self.assertEqual(first.task_id, "demo-summary~operation")
        self.assertEqual(second.operation_id, "operation-read")
        self.assertEqual(second.payload, {"document_id": "doc-7"})
        self.assertNotIn(SUMMARY, self.snapshots[1]["available"])
        for text in ("private", "operation", "Do something else"):
            self.assertNotIn(text, prompt(self.snapshots))

    def test_stop_after_title_despite_optional_summary(self):
        self.assertEqual(self.scenario(READ, "finish"), "Lunar garden")
        self.assertEqual(self.snapshots[1]["observations"], {READ: "Lunar garden"})
        self.assertIn(SUMMARY, self.snapshots[1]["available"])
        self.assertEqual(len(self.client.executed), 1)

    def test_title_condition_enforced_even_if_the_model_disagrees(self):
        with self.assertRaises(PermissionError):
            self.scenario(READ, SUMMARY, term="Cookbook")
        self.assertEqual(len(self.client.executed), 1)
        self.assertNotIn(SUMMARY, self.snapshots[0]["available"])
        self.assertNotIn(SUMMARY, self.snapshots[1]["available"])

    def test_title_match_unlocks_summary(self):
        result = self.scenario(READ, SUMMARY, "finish", term="garden")
        self.assertEqual(result, "Lunar garden — private summary")
        self.assertNotIn(SUMMARY, self.snapshots[0]["available"])
        self.assertIn(SUMMARY, self.snapshots[1]["available"])

    def test_missing_optional_method_still_allows_title(self):
        self.client.methods.pop()
        self.assertEqual(self.scenario(READ, "finish"), "Lunar garden")

    def test_no_summary_permission(self):
        with self.assertRaises(PermissionError):
            self.scenario(SUMMARY, allowed=TITLE)
        self.assertFalse(self.client.executed)
        self.assertNotIn(SUMMARY, self.snapshots[0]["available"])

    def test_single_operation_budget(self):
        self.scenario(READ, "finish", allowed=TITLE)
        self.assertEqual(self.client.executed[0].budget, {"max_operations": 1})

    def test_expired_parent_cannot_authorize_child(self):
        def expire():
            self.client.executed[0].expires_at = datetime.now(UTC)
            return SUMMARY

        with self.assertRaises(PermissionError):
            self.scenario(READ, expire)
        self.assertEqual(len(self.client.executed), 1)

    def test_malformed_or_premature_actions(self):
        for bad in (
            "finish",
            "stop",
            "send",
            {"action": READ, "document": "doc-8"},
            [],
            None,
        ):
            with (
                self.subTest(bad=bad),
                self.assertRaises((ValueError, PermissionError, RuntimeError)),
            ):
                self.scenario(bad)
        self.assertFalse(self.client.executed)

    def test_repeated_choice_never_replays(self):
        with self.assertRaises(PermissionError):
            self.scenario(READ, READ)
        self.assertEqual(len(self.client.executed), 1)

    def test_stale_or_missing_catalog(self):
        self.client.methods[0].revision = "2"
        with self.assertRaises(PermissionError):
            self.scenario(READ)
        self.client.methods.clear()
        with self.assertRaises(PermissionError):
            self.scenario(READ)
        self.assertFalse(self.snapshots)

    def test_expired_during_planning(self):
        def active():
            if self.snapshots:
                raise PermissionError()

        with self.assertRaises(PermissionError):
            self.scenario(READ, active=active)
        self.assertFalse(self.client.executed)

    def test_execution_denied(self):
        self.client.denied = "execute"
        with self.assertRaises(PermissionError):
            self.scenario(READ)
        self.assertFalse(self.client.executed)

    def test_revoked_while_finishing(self):
        def revoke():
            self.client.denied = "deliver"
            return "finish"

        with self.assertRaises(PermissionError):
            self.scenario(READ, revoke)

    def test_discovery_follows_cursor(self):
        first, second = self.client.methods
        self.client.list_methods = lambda cursor=None: (
            Obj(items=[second], next_cursor=None)
            if cursor == "next"
            else Obj(items=[first], next_cursor="next")
        )
        self.assertEqual(
            self.scenario(SUMMARY, READ, "finish", required=BOTH),
            "Lunar garden — private summary",
        )

    def test_must_run_inside_cell(self):
        with (
            patch("pilot_runner.agent.os.getuid", return_value=1000),
            self.assertRaises(RuntimeError),
        ):
            asyncio.run(decide({}))
        with self.assertRaises(ValueError):
            unique([("action", READ), ("action", SUMMARY)])

    def test_cell_audit_is_mandatory(self):
        reply = {
            "task_id": "t",
            "attempt_id": "a",
            "cell_id": "c",
            "execution_id": "e",
            "status": "completed",
            "stage": "completed",
            "result": {"action": READ},
            "inference": {
                "events": [{"decision": "allow"}, {"decision": "result", "status": 200}]
            },
        }
        self.assertEqual(verify(reply, "t", "a")["result"]["action"], READ)
        for change in (
            {"attempt_id": "other"},
            {"stage": "failed"},
            {"cell_id": ""},
            {"inference": {"events": []}},
            {"inference": dict(reply["inference"], truncated=True)},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                verify(reply | change, "t", "a")
