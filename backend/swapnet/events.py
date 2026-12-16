"""Amazon EventBridge: KindRed's agents announce what happened to a swap on a custom event bus (KINDRED_EVENT_BUS), and
AWS routes each kind of event to whoever needs it (deploy/aws/deploy.sh sets the rules up):

  LabTestFailed          → AWS Step Functions starts the repair workflow for the broken swap (swapnet/repair_flow.py)
  SwapLocked             → this Lambda function writes the swap's record to Amazon S3 (swapnet/records.py)
  every event            → the bus's archive, kept 90 days, so any day's events can be replayed for an audit

The agents never call those services themselves: they only say what happened. Events go out after the graph write
they describe is saved (db.after_save), so whoever receives one can already read it. Each event carries the world
(private copy) it happened in. Without KINDRED_EVENT_BUS (local development, tests) nothing is sent, and a failure to
send never stops the agents: the graph stays the source of truth."""
import json
import logging
import os
import time

from swapnet import config
from swapnet.graph import db

BUS = os.getenv("KINDRED_EVENT_BUS", "")
SOURCE = "kindred.exchange"
log = logging.getLogger(__name__)

# Every event this process tried to send, newest last (tests, and the "How it works" screen if it wants them).
SENT: list[dict] = []
_client = None


def _events():
    global _client
    if _client is None:
        import boto3
        _client = boto3.client("events", region_name=config.AWS_REGION)
    return _client


def enabled() -> bool:
    return bool(BUS)


def emit(detail_type: str, detail: dict) -> None:
    """Announce one thing that happened, e.g. emit("LabTestFailed", {"loop_id": "S-0031", ...})."""
    entry = {"detail_type": detail_type, "detail": {**detail, "world": db.world(), "at": int(time.time() * 1000)}}
    db.after_save(lambda: _send([entry]))


def _send(entries: list[dict]) -> None:
    SENT.extend(entries)
    del SENT[:-200]
    if not BUS:
        return
    try:
        for i in range(0, len(entries), 10):  # PutEvents takes at most 10 entries a call
            batch = [{"Source": SOURCE, "DetailType": e["detail_type"], "EventBusName": BUS,
                      "Detail": json.dumps(e["detail"], default=str)} for e in entries[i:i + 10]]
            out = _events().put_events(Entries=batch)
            if out.get("FailedEntryCount"):
                log.warning("EventBridge refused %s of %s events", out["FailedEntryCount"], len(batch))
    except Exception as e:  # never let a lost announcement break the agents
        log.warning("EventBridge put_events failed: %s", e)
