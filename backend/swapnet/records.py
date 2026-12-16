"""Amazon S3: a record of every swap decision that nobody can quietly change afterwards.

When a broken swap is repaired or declined (the Step Functions repair workflow, swapnet/repair_flow.py) and when a
swap is locked for surgery (an EventBridge rule, swapnet/events.py), KindRed writes the swap's record to the records
bucket (KINDRED_RECORDS_BUCKET) as one JSON file. It holds the families in the swap, each donation and the reasons it
works, every lab test and its result, the failure that broke it, the repair that was proposed, and who decided what,
when, and on what evidence. The bucket has S3 Object Lock on (governance mode, KINDRED_RECORDS_DAYS, default 365 days)
and versioning, so a record can't be overwritten or deleted while it is retained: an Authorisation Committee or an
auditor reads exactly what the coordinator saw. Each file also carries its SHA-256 checksum, which S3 checks on upload.

Only de-identified data from the shared exchange graph goes in a record: pair ids, hospital cities, blood groups and
test results, never a name, phone number or document (those stay in each hospital's private graph).

Without KINDRED_RECORDS_BUCKET (local development, tests) records are built but not stored."""
import hashlib
import json
import logging
import os
import time

from swapnet import config
from swapnet.graph import db

BUCKET = os.getenv("KINDRED_RECORDS_BUCKET", "")
RETAIN_DAYS = int(os.getenv("KINDRED_RECORDS_DAYS", "365"))
LINK_S = 300  # how long a download link from the swap page works
log = logging.getLogger(__name__)
_client = None


def _s3():
    global _client
    if _client is None:
        import boto3
        from botocore.config import Config
        _client = boto3.client("s3", region_name=config.AWS_REGION,
                               config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}))
    return _client


def enabled() -> bool:
    return bool(BUCKET)


def _prefix(loop_id: str) -> str:
    return f"swaps/{db.world() or 'shared'}/{loop_id}/"


def build(loop_id: str, kind: str, extra: dict | None = None) -> dict:
    """The record of one swap, from the exchange graph as it is now."""
    loop = db.raw("MATCH (l:Loop {loop_id: $l}) RETURN properties(l) AS p", {"l": loop_id})
    if not loop:
        raise LookupError(f"no loop {loop_id} in the graph")
    links = db.run("Q13_explain_loop", {"loop_id": loop_id})
    families = db.raw("""MATCH (p:Pair)-[r:IN_LOOP]->(:Loop {loop_id: $l}) MATCH (p)-[:REGISTERED_AT]->(h:Hospital)
                         RETURN p.pair_id AS pair_id, coalesce(p.organ, 'kidney') AS organ, h.code AS hospital,
                                h.city AS city, p.status AS status ORDER BY r.pos""", {"l": loop_id})
    tests = db.raw("""MATCH (x:Crossmatch)-[:IN]->(:Loop {loop_id: $l})
                      MATCH (x)-[:DONOR_OF]->(a:Pair), (x)-[:PATIENT_OF]->(b:Pair)
                      RETURN x.test_id AS test_id, coalesce(x.kind, 'crossmatch') AS kind, a.pair_id AS donor_pair,
                             b.pair_id AS patient_pair, x.lab AS lab, x.result AS result, x.antibody AS antibody,
                             x.requested_at AS requested_at, x.at AS resulted_at ORDER BY x.test_id""", {"l": loop_id})
    failures = db.raw("MATCH (f:Failure)-[:BROKE]->(:Loop {loop_id: $l}) RETURN properties(f) AS f", {"l": loop_id})
    related = db.raw("""MATCH (l:Loop {loop_id: $l}) OPTIONAL MATCH (l)-[:REPLACED_BY]->(n:Loop)
                        OPTIONAL MATCH (o:Loop)-[:REPLACED_BY]->(l)
                        RETURN n.loop_id AS replaced_by, o.loop_id AS replaces""", {"l": loop_id})[0]
    trail_ids = [loop_id] + [x for x in (related["replaced_by"], related["replaces"]) if x]
    decisions = db.run("Q14_decision_trail", {"loop_ids": trail_ids,
                                             "failure_ids": [f["f"].get("failure_id") for f in failures], "pair_ids": []})
    return {
        "record": kind, "loop_id": loop_id, "world": db.world() or "shared", "written_at": int(time.time() * 1000),
        "synthetic_data": True, "swap": loop[0]["p"], "replaced_by": related["replaced_by"], "replaces": related["replaces"],
        "families": families, "donations": links, "lab_tests": tests, "failures": [f["f"] for f in failures],
        "decisions": decisions, **(extra or {}),
    }


def write(loop_id: str, kind: str, extra: dict | None = None) -> dict:
    """Build the record and store it in S3 under Object Lock. Returns where it went (or that storing is off)."""
    rec = build(loop_id, kind, extra)
    body = json.dumps(rec, default=str, indent=1, sort_keys=True).encode()
    digest = hashlib.sha256(body).hexdigest()
    key = _prefix(loop_id) + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + f"-{kind}.json"
    if not BUCKET:
        return {"stored": False, "key": key, "sha256": digest, "bytes": len(body)}
    out = _s3().put_object(Bucket=BUCKET, Key=key, Body=body, ContentType="application/json",
                           ChecksumAlgorithm="SHA256", Metadata={"sha256": digest, "loop": loop_id, "record": kind})
    db.event("Records", f"{loop_id}: {kind.replace('_', ' ')} record saved to Amazon S3, locked for {RETAIN_DAYS} days "
                        f"(SHA-256 {digest[:12]}…).", "ok")
    return {"stored": True, "bucket": BUCKET, "key": key, "version_id": out.get("VersionId"), "sha256": digest,
            "bytes": len(body)}


def list_for(loop_id: str) -> dict:
    """The stored records of one swap, newest first, each with a short-lived download link."""
    if not BUCKET:
        return {"enabled": False, "records": []}
    s3 = _s3()
    items = s3.list_objects_v2(Bucket=BUCKET, Prefix=_prefix(loop_id)).get("Contents", [])
    out = []
    for it in sorted(items, key=lambda x: x["Key"], reverse=True)[:20]:
        head = s3.head_object(Bucket=BUCKET, Key=it["Key"])
        until = head.get("ObjectLockRetainUntilDate")
        out.append({
            "key": it["Key"], "name": it["Key"].rsplit("/", 1)[-1], "bytes": it["Size"],
            "saved_at": it["LastModified"].isoformat(), "kind": head.get("Metadata", {}).get("record"),
            "sha256": head.get("Metadata", {}).get("sha256"), "version_id": head.get("VersionId"),
            "lock_mode": head.get("ObjectLockMode"), "locked_until": until.isoformat() if until else None,
            "url": s3.generate_presigned_url("get_object", ExpiresIn=LINK_S, Params={
                "Bucket": BUCKET, "Key": it["Key"], **({"VersionId": head["VersionId"]} if head.get("VersionId") else {})}),
        })
    return {"enabled": True, "bucket": BUCKET, "retain_days": RETAIN_DAYS, "link_seconds": LINK_S, "records": out}
