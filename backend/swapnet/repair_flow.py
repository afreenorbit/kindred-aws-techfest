"""AWS Step Functions: repairing a broken swap, as a workflow that waits for a person.

When a lab test breaks a swap, the matching agent finds a repair in the graph and opens a task for the exchange
coordinator (agents/core.py). It also announces "LabTestFailed" on EventBridge (swapnet/events.py), and a rule starts
one execution of the state machine `kindred-swap-repair` (deploy/aws/swap-repair.asl.json) for that swap:

  1. Wait for the coordinator   a callback step (.waitForTaskToken): this function keeps the token on the Task node,
                                and approving or declining the repair in the app hands the decision back (decided()).
  2. Escalate                   if nobody decides within the time limit (default 24 hours), the workflow records an
                                escalation in the graph and waits again (up to 7 days).
  3. Write the record           the swap's record goes to Amazon S3 under Object Lock (swapnet/records.py).
  4. Announce                   the workflow puts "RepairClosed" on the event bus, for whoever needs to know next.

Each step is this same Lambda function, called with {"kindred_task": "repair_wait" | "repair_escalate" |
"repair_record", "world": ..., "task_id": ...}. The graph stays the source of truth: the workflow never decides
anything, it only makes sure no broken swap is forgotten, and that every outcome leaves a record. Without AWS (local
development, tests) none of this runs and approving a repair works exactly as before."""
import json
import logging

from swapnet import config, records
from swapnet.graph import db

AGENT = "Repair workflow"
log = logging.getLogger(__name__)
_client = None


def _sfn():
    global _client
    if _client is None:
        import boto3
        _client = boto3.client("stepfunctions", region_name=config.AWS_REGION)
    return _client


def _task(task_id: str) -> dict | None:
    r = db.raw("""MATCH (t:Task {task_id: $t}) OPTIONAL MATCH (t)-[:ABOUT]->(l:Loop)
                  RETURN t.status AS status, t.kind AS kind, t.result AS result, t.declined_by AS declined_by,
                         t.done_at AS done_at, t.payload AS payload, t.sfn_token AS token, l.loop_id AS loop_id""",
               {"t": task_id})
    return r[0] if r else None


def _outcome(task_id: str, t: dict) -> dict:
    decision = {"open": "open", "done": "approved", "declined": "declined"}.get(t["status"], t["status"])
    out = {"decision": decision, "task_id": task_id, "loop_id": t["loop_id"], "decided_at": t["done_at"]}
    if decision == "approved":
        out["new_loop"] = t["result"]
    if decision == "declined":
        out["reason"], out["by"] = t["result"], t["declined_by"]
    return out


def _answer(token: str, output: dict) -> None:
    try:
        _sfn().send_task_success(taskToken=token, output=json.dumps(output, default=str))
    except Exception as e:  # the execution timed out or was stopped: the graph already holds the decision
        log.warning("Step Functions send_task_success failed: %s", e)


def _say(text: str, kind: str = "info") -> None:
    db.raw("MERGE (g:Agent {name: $n}) SET g.kind = 'workflow'", {"n": AGENT})
    db.event(AGENT, text, kind)


# ------------------------------------------------------------------ steps of the state machine

def wait(world: str, task_id: str, token: str, again: bool = False) -> dict:
    """Step 1: keep the token where approve/decline will find it. If a person has already decided, answer now."""
    with db.in_world(world):
        t = _task(task_id)
        if not t:
            _sfn().send_task_failure(taskToken=token, error="KindRed.TaskGone",
                                     cause=f"task {task_id} is not in the graph (the private copy may have expired)")
            return {"gone": True}
        if t["status"] != "open":
            _answer(token, _outcome(task_id, t))
            return {"answered": True}
        db.raw("MATCH (t:Task {task_id: $t}) SET t.sfn_token = $k, t.sfn_since = timestamp()", {"t": task_id, "k": token})
        t = _task(task_id)
        if t["status"] != "open":  # decided while we were saving the token
            _answer(token, _outcome(task_id, t))
            return {"answered": True}
        if again:
            _say(f"{t['loop_id']}: the repair workflow is still waiting for a decision after escalating it.", "warn")
        else:
            _say(f"{t['loop_id']}: repair workflow started (AWS Step Functions). Waiting for the exchange coordinator "
                 "to approve or decline the repair; it escalates if nobody does.")
        return {"waiting": True}


def decided(task_id: str) -> None:
    """Called when a person approves or declines a repair: hand the decision to the waiting workflow, if there is one."""
    t = _task(task_id)
    if not t or not t["token"] or t["status"] == "open":
        return
    db.raw("MATCH (t:Task {task_id: $t}) SET t.sfn_token = null", {"t": task_id})
    _answer(t["token"], _outcome(task_id, t))


def escalate(world: str, task_id: str, hours: float) -> dict:
    """Step 2: nobody decided in time. Record it in the graph, then the workflow waits again."""
    from swapnet.agents import core
    with db.in_world(world):
        t = _task(task_id)
        if not t:
            return {"decision": "gone", "task_id": task_id}
        if t["status"] != "open":
            return _outcome(task_id, t)
        db.raw("MATCH (t:Task {task_id: $t}) SET t.sfn_token = null, t.escalated_at = timestamp()", {"t": task_id})
        _say(f"{t['loop_id']}: nobody has approved or declined the repair in {hours:g} hours. Escalated to the "
             "transplant program's lead coordinator; the released families keep their place in line.", "warn")
        core.decide(AGENT, "escalate_repair", f"No decision on the repair for {t['loop_id']} within {hours:g} hours",
                    [("Loop", "loop_id", t["loop_id"])])
        return {**_outcome(task_id, t), "escalated": True}


def record(world: str, task_id: str) -> dict:
    """Step 3: write the broken swap's record, with the repair and the decision, to Amazon S3."""
    with db.in_world(world):
        t = _task(task_id)
        if not t:
            return {"stored": False, "decision": "gone", "loop_id": None, "key": None, "sha256": None}
        outcome = _outcome(task_id, t)
        proposal = json.loads(t["payload"] or "{}")
        proposal.pop("queries", None)
        return {**records.write(t["loop_id"], f"repair_{outcome['decision']}",
                                {"repair": {"task_id": task_id, "kind": t["kind"], "proposal": proposal, "outcome": outcome}}),
                "decision": outcome["decision"], "loop_id": t["loop_id"]}


# ------------------------------------------------------------------ events routed here by EventBridge rules

def on_event(event: dict) -> dict:
    """An EventBridge event sent to this function by a rule (deploy/aws/deploy.sh): {"source", "detail-type", "detail"}."""
    kind, d = event.get("detail-type"), event.get("detail") or {}
    if kind == "SwapLocked":
        with db.in_world(d.get("world") or ""):
            return records.write(d["loop_id"], "swap_locked", {"surgery_at": d.get("surgery_at")})
    return {"ignored": kind}
