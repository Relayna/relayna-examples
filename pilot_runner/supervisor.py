"""Trusted control loop for two read-only document capabilities."""

from dataclasses import dataclass
from datetime import UTC, datetime

from .plan import READ, SUMMARY, TITLES, action, state

BINDINGS = {
    READ: (
        "demo-metadata",
        "1",
        "sync",
        False,
        "/services/demo-metadata/metadata",
        {"documents:read"},
    ),
    SUMMARY: (
        "demo-summary",
        "3",
        "async",
        True,
        "/v1/tasks?service=demo-summary",
        {"documents:read", "summaries:create"},
    ),
}


@dataclass(frozen=True)
class Approval:
    """Created only by a trusted consent adapter. A goal cannot extend this scope."""

    document: str
    goal: str
    allowed: frozenset[str]
    required: frozenset[str]
    summary_title_term: str | None = None

    def __post_init__(self):
        if self.document not in TITLES or not self.goal.strip() or len(self.goal) > 256:
            raise ValueError("Unsupported document or goal")
        if not self.required or not self.required <= self.allowed <= BINDINGS.keys():
            raise ValueError("Invalid approval")
        if self.summary_title_term is not None and (
            not self.summary_title_term.strip()
            or READ not in self.required
            or SUMMARY not in self.allowed
            or SUMMARY in self.required
        ):
            raise ValueError("Invalid conditional approval")


def discover(client):
    page = client.list_methods()
    for _ in range(10):
        yield from page.items
        if not page.next_cursor:
            return
        page = client.list_methods(cursor=page.next_cursor)
    raise ValueError("Discovery page limit reached")


def catalog(methods, allowed):
    result = {}
    for m in methods:
        if m.id not in allowed:
            continue
        binding = (
            m.service,
            m.revision,
            m.execution,
            m.agent_bearing,
            m.invoke.route,
            set(m.required_permissions),
        )
        if (
            m.id in result
            or binding != BINDINGS[m.id]
            or m.side_effects != "read_only"
            or m.invoke.method != "POST"
        ):
            raise PermissionError("Unexpected capability binding")
        result[m.id] = m
    return result


def child_lifetime(parent):
    remaining = int((parent.expires_at - datetime.now(UTC)).total_seconds())
    if remaining < 1:
        raise PermissionError("Parent grant expired")
    return remaining


def run(
    client,
    approval,
    operation,
    decide,
    wait_summary,
    check_active,
    record=lambda *_: None,
):
    """Plan, authorize, act and observe. Never retry a possibly dispatched call."""
    grants, observations, results = {}, {}, {}

    def authorize():
        check_active()
        for grant in grants.values():
            if client.check(grant, stage="deliver") is not True:
                raise PermissionError("Delivery denied")

    for _ in range(len(approval.allowed) + 1):
        authorize()
        remaining = approval.allowed - grants.keys()
        required = approval.required
        if approval.summary_title_term is not None:
            if (
                approval.summary_title_term.casefold()
                in observations.get(READ, "").casefold()
            ):
                required = required | {SUMMARY}
            else:
                remaining = remaining - {SUMMARY}
        tools = catalog(discover(client), remaining) if remaining else {}
        if not required <= tools.keys() | grants.keys():
            raise PermissionError("Required method unavailable")
        snapshot = state(approval.goal, approval.document, tools, observations)
        proposal = decide(snapshot)
        name = action(proposal, tools)
        authorize()
        if name == "stop":
            raise RuntimeError("Planner could not satisfy the goal")
        if name == "finish":
            if not required <= results.keys():
                raise ValueError("Premature finish")
            return " — ".join(results[k] for k in (READ, SUMMARY) if k in results)

        method = tools[name]
        payload = {"document_id": approval.document}
        root = next(iter(grants.values()), None)
        grant = client.grant(
            method,
            payload,
            consent=True,
            expires_in=360 if root is None else child_lifetime(root),
            budget=(
                {"max_operations": len(approval.allowed)}
                if root is None
                else {"parent_grant_ref": str(root.grant_ref)}
            ),
            operation_id=operation + ("-read" if name == READ else "-summary"),
            task_id=method.service + "~" + operation if name == SUMMARY else None,
        )
        check_active()
        if client.check(grant, stage="execute") is not True:
            raise PermissionError("Execution denied")
        grants[name] = grant
        result = client.invoke(grant, payload)
        if name == READ:
            if result != {"title": TITLES[approval.document]}:
                raise ValueError("Unexpected synthetic metadata")
            observations[name] = results[name] = result["title"]
            record(grant, "completed")
        else:
            record(grant, "queued")
            text = wait_summary(grant)
            if not isinstance(text, str) or not text.strip() or len(text) > 4096:
                raise ValueError("Invalid summary")
            results[name] = text
            observations[name] = "Summary ready for delivery"
    raise RuntimeError("Decision budget exhausted")
