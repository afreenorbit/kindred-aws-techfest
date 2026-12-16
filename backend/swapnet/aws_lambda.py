"""The AWS Lambda entry point. Three kinds of event arrive here:

- HTTP requests from CloudFront through the function URL: the FastAPI app, run by Mangum. CloudFront adds a secret
  header (KINDRED_ORIGIN_SECRET), so requests that skip CloudFront are refused.
- {"kindred_task": "sweep"} every minute from EventBridge Scheduler: the agents' watch (swapnet/agents/watch.py).
- {"kindred_task": "run_week", "world": ...}: "run a week" started by a request, run after the response has gone
  (swapnet/runtime.py invokes the function asynchronously).
- {"kindred_task": "repair_wait" | "repair_escalate" | "repair_record", ...}: the steps of the AWS Step Functions
  workflow that sees a broken swap through to a decision and a record (swapnet/repair_flow.py).
- An Amazon EventBridge event ({"source": "kindred.exchange", "detail-type": ...}) sent here by a rule on the
  kindred event bus, e.g. SwapLocked, which writes the swap's record to Amazon S3 (swapnet/events.py)."""
import hmac
import json
import os

from mangum import Mangum

from swapnet import repair_flow
from swapnet.agents import watch
from swapnet.api.main import app
from swapnet.graph import db

_http = Mangum(app, lifespan="off", api_gateway_base_path="/")
SECRET = os.getenv("KINDRED_ORIGIN_SECRET", "")


def _forbidden() -> dict:
    return {"statusCode": 403, "headers": {"content-type": "application/json"},
            "body": json.dumps({"detail": "requests go through the KindRed site"})}


def handler(event, context):
    if isinstance(event, dict) and "kindred_task" in event:
        task = event["kindred_task"]
        db.invalidate()
        if task == "sweep":
            return watch.scheduled()
        if task == "run_week":
            watch.run_week_now(event.get("world") or "")
            return {"ok": True}
        if task == "repair_wait":
            return repair_flow.wait(event.get("world") or "", event["task_id"], event["token"], bool(event.get("again")))
        if task == "repair_escalate":
            return repair_flow.escalate(event.get("world") or "", event["task_id"], float(event.get("hours") or 24))
        if task == "repair_record":
            return repair_flow.record(event.get("world") or "", event["task_id"])
        return {"error": f"unknown task {task}"}
    if isinstance(event, dict) and str(event.get("source", "")).startswith("kindred.") and "detail-type" in event:
        db.invalidate()
        return repair_flow.on_event(event)
    if SECRET:
        headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
        if not hmac.compare_digest(headers.get("x-origin-verify", ""), SECRET):
            return _forbidden()
    return _http(event, context)
