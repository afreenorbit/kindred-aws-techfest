"""The event-driven AWS pieces, with stand-in AWS clients (no AWS account needed): a failed lab test is announced on
EventBridge, the Step Functions repair workflow's callback gets the coordinator's decision, and the swap's record is
written to S3 under Object Lock. Same demo as test_demo_flow (S-0031's Bengaluru -> Kolkata link fails)."""
import json
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from swapnet import aws_lambda, events, records, repair_flow
from swapnet.api.main import app

c = TestClient(app)


class FakeEvents:
    def __init__(self):
        self.sent = []

    def put_events(self, Entries):
        self.sent += Entries
        return {"FailedEntryCount": 0}


class FakeSFN:
    def __init__(self):
        self.success, self.failure = [], []

    def send_task_success(self, taskToken, output):
        self.success.append((taskToken, json.loads(output)))

    def send_task_failure(self, taskToken, error, cause):
        self.failure.append((taskToken, error))


class FakeS3:
    def __init__(self):
        self.objects = {}

    def put_object(self, Bucket, Key, Body, ContentType, ChecksumAlgorithm, Metadata):
        assert ChecksumAlgorithm == "SHA256"  # S3 Object Lock needs a checksum on every upload
        self.objects[Key] = (Body, Metadata)
        return {"VersionId": f"v{len(self.objects)}"}

    def list_objects_v2(self, Bucket, Prefix):
        return {"Contents": [{"Key": k, "Size": len(b), "LastModified": datetime.now(timezone.utc)}
                             for k, (b, _) in self.objects.items() if k.startswith(Prefix)]}

    def head_object(self, Bucket, Key):
        return {"Metadata": self.objects[Key][1], "VersionId": "v1", "ObjectLockMode": "GOVERNANCE",
                "ObjectLockRetainUntilDate": datetime(2027, 12, 17, tzinfo=timezone.utc)}

    def generate_presigned_url(self, op, ExpiresIn, Params):
        return f"https://{Params['Bucket']}.s3.example/{Params['Key']}?sig"


@pytest.fixture
def aws(monkeypatch):
    fe, sfn, s3 = FakeEvents(), FakeSFN(), FakeS3()
    monkeypatch.setattr(events, "BUS", "kindred")
    monkeypatch.setattr(events, "_client", fe)
    monkeypatch.setattr(repair_flow, "_client", sfn)
    monkeypatch.setattr(records, "BUCKET", "kindred-records-test")
    monkeypatch.setattr(records, "_client", s3)
    return fe, sfn, s3


def _break_the_demo_swap() -> tuple[str, dict]:
    assert c.post("/api/demo/reset").json()["ok"]
    pool = c.get("/api/pool").json()
    loop_id = next(l for l in pool["loops"] if {p["pair_id"] for p in l["pairs"]} == {"P-0154", "P-0211", "P-0388"})["loop_id"]
    assert c.post("/api/demo/add-chennai").json()["published"]
    assert c.post(f"/api/loops/{loop_id}/lab").json()["results"][-1]["result"] == "positive"
    return loop_id, c.get(f"/api/loops/{loop_id}").json()["proposal"]


def test_failed_test_runs_the_repair_workflow_and_leaves_a_locked_record(aws):
    fe, sfn, s3 = aws
    loop_id, prop = _break_the_demo_swap()

    # EventBridge: the failure is announced with what the workflow needs to find the task.
    failed = [e for e in fe.sent if e["DetailType"] == "LabTestFailed"]
    assert failed and all(e["EventBusName"] == "kindred" and e["Source"] == "kindred.exchange" for e in failed)
    d = json.loads(failed[-1]["Detail"])
    assert d["loop_id"] == loop_id and d["task_id"] == prop["task_id"] and d["world"] == ""
    assert d["failed_link"] == ["P-0211", "P-0388"]

    # Step Functions step 1, as the state machine calls it: the token is kept, nothing is answered yet.
    out = aws_lambda.handler({"kindred_task": "repair_wait", "world": "", "task_id": prop["task_id"], "token": "tok-1"}, None)
    assert out == {"waiting": True} and sfn.success == []

    # The coordinator approves in the app: the decision goes back to the waiting workflow.
    new = c.post(f"/api/tasks/{prop['task_id']}/approve", json={"choice": "recommended"}).json()
    assert sfn.success and sfn.success[-1][0] == "tok-1"
    outcome = sfn.success[-1][1]
    assert outcome["decision"] == "approved" and outcome["new_loop"] == new["loop_id"] and outcome["loop_id"] == loop_id
    assert any(e["DetailType"] == "RepairDecided" and json.loads(e["Detail"])["decision"] == "approved" for e in fe.sent)

    # Step 3: the record of the broken swap, the repair and the decision, in S3.
    rec = aws_lambda.handler({"kindred_task": "repair_record", "world": "", "task_id": prop["task_id"]}, None)
    assert rec["stored"] and rec["decision"] == "approved" and rec["key"].startswith(f"swaps/shared/{loop_id}/")
    body, meta = s3.objects[rec["key"]]
    doc = json.loads(body)
    assert meta["sha256"] == rec["sha256"] and meta["record"] == "repair_approved"
    assert doc["repair"]["outcome"]["decision"] == "approved" and doc["replaced_by"] == new["loop_id"]
    assert {f["pair_id"] for f in doc["families"]} == {"P-0154", "P-0211", "P-0388"}
    assert any(t["result"] == "positive" for t in doc["lab_tests"]) and doc["failures"]
    assert "approve_repair" in [x["action"] for x in doc["decisions"]]
    assert doc["synthetic_data"] is True and "queries" not in doc["repair"]["proposal"]

    # The swap page lists it, with a short-lived link and its lock.
    listed = c.get(f"/api/loops/{loop_id}/records").json()
    assert listed["enabled"] and listed["records"][0]["key"] == rec["key"]
    assert listed["records"][0]["lock_mode"] == "GOVERNANCE" and listed["records"][0]["url"].startswith("https://")

    # A step that arrives after the decision (escalation, or a late wait) answers at once instead of waiting.
    late = aws_lambda.handler({"kindred_task": "repair_escalate", "world": "", "task_id": prop["task_id"], "hours": 24}, None)
    assert late["decision"] == "approved"
    aws_lambda.handler({"kindred_task": "repair_wait", "world": "", "task_id": prop["task_id"], "token": "tok-2"}, None)
    assert sfn.success[-1][0] == "tok-2" and sfn.success[-1][1]["decision"] == "approved"


def test_nobody_decides_so_the_workflow_escalates(aws):
    fe, sfn, s3 = aws
    loop_id, prop = _break_the_demo_swap()
    aws_lambda.handler({"kindred_task": "repair_wait", "world": "", "task_id": prop["task_id"], "token": "tok-9"}, None)
    out = aws_lambda.handler({"kindred_task": "repair_escalate", "world": "", "task_id": prop["task_id"], "hours": 24}, None)
    assert out["decision"] == "open" and out["escalated"]
    detail = c.get(f"/api/loops/{loop_id}").json()
    assert "escalate_repair" in [x["action"] for x in detail["decisions"]]
    # A decline after escalating still reaches the workflow, which then records it.
    aws_lambda.handler({"kindred_task": "repair_wait", "again": True, "world": "", "task_id": prop["task_id"], "token": "tok-10"}, None)
    c.post(f"/api/tasks/{prop['task_id']}/decline", json={"reason": "Chennai family not reachable"})
    assert sfn.success[-1][0] == "tok-10" and sfn.success[-1][1]["decision"] == "declined"
    rec = aws_lambda.handler({"kindred_task": "repair_record", "world": "", "task_id": prop["task_id"]}, None)
    assert rec["decision"] == "declined" and json.loads(s3.objects[rec["key"]][0])["repair"]["outcome"]["reason"] == "Chennai family not reachable"


def test_a_task_that_is_gone_ends_the_workflow(aws):
    fe, sfn, s3 = aws
    aws_lambda.handler({"kindred_task": "repair_wait", "world": "", "task_id": "T-nothere", "token": "tok-x"}, None)
    assert sfn.failure == [("tok-x", "KindRed.TaskGone")]


def test_eventbridge_swap_locked_writes_a_record(aws):
    fe, sfn, s3 = aws
    loop_id, _ = _break_the_demo_swap()
    out = aws_lambda.handler({"source": "kindred.exchange", "detail-type": "SwapLocked",
                              "detail": {"world": "", "loop_id": loop_id, "surgery_at": 1}}, None)
    assert out["stored"] and s3.objects[out["key"]][1]["record"] == "swap_locked"


def test_without_aws_nothing_is_sent_and_records_are_off():
    assert not events.BUS and not records.BUCKET
    assert c.get("/api/pool").status_code == 200
    loops = c.get("/api/pool").json()["loops"]
    assert c.get(f"/api/loops/{loops[0]['loop_id']}/records").json() == {"enabled": False, "records": []}
