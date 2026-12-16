# KindRed on AWS: services, deployment and cost

KindRed runs entirely on AWS in **ap-south-1 (Mumbai)**, serverless and inside the AWS Free Tier. The design goal is
**a monthly bill of a few dollars at most**: everything is on-demand and pay-per-use, so it costs nothing when idle,
the AI calls have a hard daily cap, and an AWS Budget alarm watches the total.

## Architecture

```
Browser ──► CloudFront ──┬── /*      ──► S3 (static Next.js export)
                         └── /api/*  ──► Lambda function URL ──► FastAPI (Mangum) + the agents + the MCP server
                                                │
                     ┌──────────────────────────┼──────────────────────────┐
                     ▼                          ▼                          ▼
               DynamoDB (graphs,          Ask KindRed's model         Polly + Translate
               worlds, kv, TTL)           (Bedrock supported;         (walkthrough voice)
                                           Groq on the live demo)              │
                                                                     S3 (audio/translation cache)
EventBridge Scheduler ──(every minute)──► same Lambda: the background "watch" sweep

The agents ──PutEvents──► EventBridge bus "kindred" ──┬── LabTestFailed ──► Step Functions "kindred-swap-repair"
                          (archive: every event,      │      wait for a person (callback token on the repair Task)
                           90 days, replayable)       │      → escalate if nobody decides in 24 h → wait again (7 days)
                                                      │      → write the record to S3 → PutEvents "RepairClosed"
                                                      └── SwapLocked ────► same Lambda: write the swap's record to S3
S3 "kindred-records-…" (Object Lock, governance, 365 days): one JSON record per decision, linked from the swap page
CloudWatch dashboard "kindred": Lambda, DynamoDB write conflicts, workflows, events, records, recent warnings
```

### Event-driven: EventBridge, Step Functions and the swap records

A broken swap must not be forgotten, and every decision about one must leave a record nobody can quietly change. The
agents only **announce** what happened (`backend/swapnet/events.py`); AWS routes it:

1. A lab test fails. The matching agent proposes a repair in the graph and puts **`LabTestFailed`** on the `kindred`
   event bus. A rule starts the **Step Functions** workflow (`deploy/aws/swap-repair.asl.json`).
2. The workflow's first step is a **callback** (`.waitForTaskToken`): the function keeps the token on the repair's Task
   node (`backend/swapnet/repair_flow.py`). When the exchange coordinator approves or declines in the app, the decision
   goes back to the workflow with `SendTaskSuccess`. If nobody decides within `REPAIR_WAIT_HOURS` (24), the workflow
   records an escalation in the graph and waits again (`REPAIR_ESCALATED_DAYS`, 7).
3. The workflow writes the swap's **record to S3** (`backend/swapnet/records.py`): families, donations and their
   reasons, lab results, the failure, the repair proposed and the decision, with who decided and on what evidence. The
   bucket has **Object Lock** (governance mode, `RECORDS_DAYS`, 365) and versioning, and each upload carries its
   SHA-256 checksum. Only de-identified exchange data goes in a record.
4. The workflow puts **`RepairClosed`** on the bus. A second rule sends **`SwapLocked`** (a swap booked for surgery)
   straight to the function, which writes that swap's record too. The bus's **archive** keeps every event for 90 days,
   so any day can be replayed for an audit.

The swap page lists its records with five-minute download links (`GET /api/loops/{id}/records`). Everything here is off
unless `KINDRED_EVENT_BUS` and `KINDRED_RECORDS_BUCKET` are set, so local development and the tests run as before
(`backend/tests/test_aws_flow.py` runs the whole flow with stand-in AWS clients).

How the graph works without a graph database: the backend runs its own openCypher engine in memory
(`backend/swapnet/graph/engine.py`), so the same 59 named queries run unchanged. Each graph is saved to DynamoDB as a
gzip'd snapshot plus small change records, one per write (`backend/swapnet/graph/persist.py`). Lambda instances catch
up by reading only the change records they haven't applied yet.

## AWS services used

| # | Service | What it does for KindRed | Expected cost / month |
|---|---------|--------------------------|-----------------------|
| 1 | **Amazon DynamoDB** (on-demand) | All graphs (snapshots and changes), the graph registry, private-copy "worlds", watch state, pause/busy flags, daily AI-spend counter | $0.05 – $0.50 (25 GB storage free) |
| 2 | **DynamoDB TTL** | Expires private demo copies, locks and counters for free | $0 |
| 3 | **AWS Lambda** (container image) | Runs the FastAPI backend, the ten agents, the MCP server subprocess, and background tasks (self-invoked asynchronously); capped at 25 concurrent instances | $0 (always-free: 1M requests, 400k GB-s) |
| 4 | **Lambda function URL** | HTTPS endpoint for the API, used as a CloudFront origin; accepts only requests carrying CloudFront's secret header | $0 |
| 5 | **Amazon ECR** | Stores the backend container image (a lifecycle rule keeps the last 2) | ~$0.10 |
| 6 | **Amazon S3** | Hosts the static web export, and caches Polly audio and translations so nothing is paid for twice (expires after 30 days) | ~$0.01 – $0.05 |
| 7 | **Amazon CloudFront** | HTTPS, CDN, `/api/*` routing to Lambda, Origin Access Control to S3 | $0 (always-free: 1 TB, 10M requests) |
| 8 | **CloudFront Functions** | Old-URL redirects; rewrites `/case/P-0154` and similar to the static page | $0 (2M free invocations) |
| 9 | **Amazon Bedrock** (supported) | Ask KindRed and the coordinator agent (Converse API with tool use): `openai.gpt-oss-120b-1:0`, falling back to `gpt-oss-20b` when throttled. See "Ask KindRed's model" below | Capped (see below) |
| 10 | **Amazon Polly** | Reads English and Hindi walkthroughs aloud (standard voice Aditi, $4 per 1M characters) | Capped |
| 11 | **Amazon Translate** | Walkthroughs and patient messages in hi, ta, te, kn, ml, bn, mr, gu, pa, or | Capped |
| 12 | **Amazon EventBridge Scheduler** | Triggers the watch sweep every minute; the sweep exits early while the site is idle | $0 (14M free invocations) |
| 13 | **AWS IAM** | One least-privilege role for Lambda covering DynamoDB, Bedrock, Polly, Translate, S3 and self-invoke; one for the scheduler. No keys in code or config | $0 |
| 14 | **Amazon CloudWatch Logs** | Lambda logs, 3-day retention | $0 (5 GB free) |
| 15 | **AWS Systems Manager Parameter Store** | SecureStrings: the CloudFront→Lambda origin-check header value and the Groq key | $0 |
| 16 | **AWS Budgets** | Monthly budget (default $5, `BUDGET_USD`) with alerts at 80% and 100% (set `ALERT_EMAIL`) | $0 |
| 17 | **Amazon EventBridge** (event bus, rules, archive) | The `kindred` bus: agents announce swap events; a rule starts the repair workflow on `LabTestFailed`, another writes a record on `SwapLocked`; the archive keeps every event 90 days | ~$0 ($1 per million events; archive storage is cents) |
| 18 | **AWS Step Functions** (Standard) | `kindred-swap-repair`: waits for a person (callback), escalates, writes the record, announces it | $0 (4,000 free state transitions a month; ~6 per broken swap) |
| 19 | **Amazon S3** (records, Object Lock) | One JSON record per repair decision and locked swap, locked for 365 days (governance mode) | ~$0 (a few KB per record) |
| 20 | **Amazon CloudWatch dashboard** | `kindred`: Lambda requests and errors, DynamoDB write conflicts blocked (`ConditionalCheckFailedRequests`), workflows, events, records, recent warnings | $0 (3 dashboards free) |

### AI spend is capped in code

`backend/swapnet/budget.py` adds the estimated cost of every Bedrock, Polly and Translate call to a daily counter in
DynamoDB. When the day's total reaches `KINDRED_AI_DAILY_USD` (default **$0.10**), AI calls stop until midnight UTC
and the app falls back to rule-based answers, English text, and the browser's own voice. So the worst case for AI is
**about $3 a month**, whatever the traffic.

| Call | Approx. price | Per typical use |
|------|---------------|-----------------|
| Bedrock gpt-oss-120b | $0.18 / $0.72 per 1M input/output tokens | ~$0.002 per question |
| Polly standard | $4 per 1M characters | ~$0.008 per walkthrough (cached afterwards) |
| Translate | $15 per 1M characters | ~$0.03 per walkthrough per language (cached afterwards) |

### Monthly estimate

| Scenario | Total |
|----------|-------|
| Idle demo (nobody visiting) | **~$0.15** (ECR storage plus a few DynamoDB reads) |
| Light use (a few hundred visits, ~100 questions) | **~$0.50 – $1** |
| Heavy use (AI cap hit every day) | **~$3.50 – $4** (the hard ceiling) |

Things that keep costs down:
- No always-on servers: no EC2, RDS, Neptune, NAT Gateway, ALB or ElastiCache.
- DynamoDB is on-demand, and a demo reset is saved as one snapshot (a few hundred write units, ~$0.001), not thousands of item writes.
- The watch sweep does nothing while the site has been idle for 20 minutes.
- Lambda runs outside a VPC, so there are no NAT or endpoint charges.
- Log retention is 3 days, and ECR keeps only the last 2 images.

## Deploy

With the AWS CLI configured and Docker running, from the repo root (idempotent; run again to update):

```bash
bash deploy/aws/deploy.sh all       # DynamoDB, S3, IAM, ECR, Lambda, EventBridge, Step Functions, CloudFront, Scheduler, dashboard, Budget, demo data
bash deploy/aws/deploy.sh api       # rebuild and push the API image, update the function, then the event bus and workflow
bash deploy/aws/deploy.sh flow      # only the event bus, its rules and archive, and the Step Functions workflow
bash deploy/aws/deploy.sh dashboard # only the CloudWatch dashboard
bash deploy/aws/deploy.sh web       # rebuild and upload only the web app
bash deploy/aws/deploy.sh config    # update only the function's settings (no rebuild)
bash deploy/aws/deploy.sh seed      # reload the demo data
bash deploy/aws/deploy.sh budget    # create or update the monthly budget
```

The API image is built from `deploy/aws/Dockerfile.lambda`; `deploy/aws/cloudfront-router.js` is the CloudFront
Function; `deploy/aws/swap-repair.asl.json` is the Step Functions workflow and `deploy/aws/dashboard.json` the
CloudWatch dashboard (`deploy/aws/render.py` fills in the account's names).

**Adding the event-driven pieces to the running site** (the site keeps working throughout; each step can be run again):

```bash
bash deploy/aws/deploy.sh api        # new image + settings; creates the records bucket, roles, event bus, rules, workflow
bash deploy/aws/deploy.sh dashboard  # the CloudWatch dashboard (prints its console link)
bash deploy/aws/deploy.sh web        # the swap page's "Swap records" section
curl -s https://<site>/api/aws/workflow   # shows the bus and records bucket the function now uses
```

Then break a swap on the live site (open S-0076 and press **Run lab tests**), and approve the repair. In the console:
Step Functions → `kindred-swap-repair` shows the execution go from waiting to done; S3 → `kindred-records-…` holds the
record; the swap page lists it under **Swap records**. To tear down the records bucket later, objects still under
governance-mode Object Lock need `--bypass-governance-retention` (an administrator can do this). Locally, `docker compose up --build -d` runs the same stack with DynamoDB Local in place of DynamoDB.

## Ask KindRed's model: Groq (for now)

This AWS account doesn't have Bedrock model access yet ("Access to Bedrock models is not allowed for this account"),
so the live site uses **Groq's free tier** (`openai/gpt-oss-120b`, falling back to `gpt-oss-20b`) at $0. Spoken
walkthroughs still use Amazon Polly and Amazon Translate. The Groq key is kept in SSM Parameter Store, not in the repo:

```bash
aws ssm put-parameter --region ap-south-1 --name /kindred/groq-api-key --type SecureString --overwrite --value "<your key>"
bash deploy/aws/deploy.sh config      # pushes the settings to the Lambda function (no rebuild)
```

Without the key, Ask KindRed answers with its rules. To move to Bedrock: `ASK_PROVIDER=bedrock bash deploy/aws/deploy.sh config`.

## Configuration

| Variable | Default | Meaning |
|----------|---------|---------|
| `KINDRED_STORE` | `dynamodb` on Lambda, else `memory` | Where graphs are saved |
| `KINDRED_TABLE` | `kindred` | DynamoDB table |
| `KINDRED_DYNAMODB_ENDPOINT` | — | DynamoDB Local for development |
| `KINDRED_ASK_PROVIDER` | `bedrock` on Lambda | Model provider |
| `KINDRED_BEDROCK_MODEL` | `openai.gpt-oss-120b-1:0` | Bedrock model |
| `KINDRED_VOICE` | on, on Lambda | `off` disables Polly and Translate |
| `KINDRED_POLLY_ENGINE` | `standard` | `neural` costs 4× more |
| `KINDRED_CACHE_BUCKET` | — | S3 bucket for the audio/translation cache |
| `KINDRED_AI_DAILY_USD` | `0.10` | Daily AI spend ceiling |
| `KINDRED_IDLE_MINUTES` | `20` | Skip scheduled sweeps after this much idle time |
| `KINDRED_EVENT_BUS` | — (`kindred` on AWS) | EventBridge bus the agents announce swap events on; off when unset |
| `KINDRED_RECORDS_BUCKET` | — (`kindred-records-<account>-<region>` on AWS) | S3 bucket (Object Lock) for swap records; off when unset |
| `KINDRED_RECORDS_DAYS` | `365` | How long records are locked (shown in the app; the bucket's default retention enforces it) |
