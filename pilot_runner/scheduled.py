"""Three isolated choices against pre-approved handles. Never issue a grant here."""

from .cell import launch
from .plan import READ, SUMMARY, action, state
from .supervisor import catalog, discover

GOAL = "Read the title and queue a one-sentence summary. Finish when both results are ready."


def decisions(db):
    rows = db.execute("SELECT action,cell_id,execution_id FROM decisions ORDER BY ordinal")
    return [dict(row) for row in rows]


def choose(client, db, read, agent, observations, planner=None):
    """Recheck the live catalog and authority before giving the planner an observation."""
    grants = {READ: read, SUMMARY: agent}
    remaining = grants.keys() - observations.keys()
    for name, grant in grants.items():
        stage = "execute" if name in remaining else "deliver"
        if client.check(grant, stage=stage) is not True:
            raise PermissionError("Authorization denied")
    if remaining:
        tools = catalog(discover(client), remaining)
        if any(tools.get(name) != grants[name].method for name in remaining):
            raise PermissionError("Selection changed")

    ordinal = len(observations) + 1
    # Reserve *before* entering Cell. Even an uncertain decision consumes its slot.
    with db:
        reserved = db.execute("INSERT OR IGNORE INTO decisions (ordinal) VALUES (?)", (ordinal,))
    if not reserved.rowcount:
        prior = db.execute("SELECT action FROM decisions WHERE ordinal=?", (ordinal,)).fetchone()
        if not remaining and prior["action"] == "finish":
            return "finish"
        raise RuntimeError("Unsettled or repeated decision")

    snapshot = state(GOAL, "doc-7", remaining, observations)
    reply = (planner or launch)(snapshot)
    if not all(isinstance(reply.get(k), str) and reply[k].strip() for k in ("cell_id", "execution_id")):
        raise PermissionError("Missing planner isolation evidence")
    selected = action(reply["result"], remaining)
    if (remaining and selected not in remaining) or (not remaining and selected != "finish"):
        raise PermissionError("Planner did not complete the approved request")
    with db:
        db.execute(
            "UPDATE decisions SET action=?,cell_id=?,execution_id=? WHERE ordinal=?",
            (selected, reply["cell_id"], reply["execution_id"], ordinal),
        )
    return selected
