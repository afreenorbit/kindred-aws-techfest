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
```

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
bash deploy/aws/deploy.sh all       # DynamoDB, S3, IAM, ECR, Lambda, CloudFront, Scheduler, Budget, demo data
bash deploy/aws/deploy.sh api       # rebuild and push the API image, update the function
bash deploy/aws/deploy.sh web       # rebuild and upload only the web app
bash deploy/aws/deploy.sh config    # update only the function's settings (no rebuild)
bash deploy/aws/deploy.sh seed      # reload the demo data
bash deploy/aws/deploy.sh budget    # create or update the monthly budget
```

The API image is built from `deploy/aws/Dockerfile.lambda`; `deploy/aws/cloudfront-router.js` is the CloudFront
Function. Locally, `docker compose up --build -d` runs the same stack with DynamoDB Local in place of DynamoDB.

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
