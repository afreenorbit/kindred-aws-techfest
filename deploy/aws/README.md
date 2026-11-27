# KindRed on AWS: services, build plan and cost

KindRed is moving off FalkorDB and its third-party services (Groq, Ollama, Anthropic, Sarvam) onto AWS. The design
goal is **a monthly bill of a few dollars at most**. Everything runs on on-demand, pay-per-use services that cost
nothing when idle, there are hard daily caps on the AI calls, and an AWS Budget alarm watches the total.

Region: **ap-south-1 (Mumbai)**.

## Architecture

```
Browser ──► CloudFront ──┬── /*      ──► S3 (static Next.js export)
                         └── /api/*  ──► Lambda Function URL ──► FastAPI (Mangum)
                                                │
                     ┌──────────────────────────┼──────────────────────────┐
                     ▼                          ▼                          ▼
               DynamoDB (graphs,          Bedrock (Ask KindRed,      Polly + Translate
               worlds, kv, TTL)           gpt-oss-120b / 20b)        (walkthrough voice)
                                                                           │
                                                                     S3 (audio/translation cache)
EventBridge Scheduler ──(every minute)──► same Lambda: the background "watch" sweep
```

How the graph works without a graph database: the backend runs its own openCypher engine in memory
(`backend/swapnet/graph/engine.py`), so the same ~240 Cypher statements keep running unchanged. Each graph is saved
to DynamoDB as a gzip'd snapshot plus small change records, one per write
(`backend/swapnet/graph/persist.py`). Lambda instances catch up by reading only the change records they haven't
applied yet.

## AWS services used

| # | Service | Replaces | What it does for KindRed | Expected cost / month |
|---|---------|----------|--------------------------|-----------------------|
| 1 | **Amazon DynamoDB** (on-demand) | FalkorDB, Redis keys | All graphs (snapshots and changes), the graph registry, private-copy "worlds", watch state, pause/busy flags, daily AI-spend counter | $0.05 – $0.50 (25 GB storage free) |
| 2 | **DynamoDB TTL** | Redis `EXPIRE` | Expires private demo copies, locks and counters for free | $0 |
| 3 | **AWS Lambda** (container image) | EC2 / Docker host | Runs the FastAPI backend, the MCP server subprocess, and background tasks (self-invoked asynchronously) | $0 (always-free: 1M requests, 400k GB-s) |
| 4 | **Lambda Function URL** | API Gateway / Caddy | HTTPS endpoint for the API, used as a CloudFront origin | $0 |
| 5 | **Amazon ECR** | Docker Hub / local builds | Stores the backend container image (~1 GB; old images expire via a lifecycle rule) | ~$0.10 |
| 6 | **Amazon S3** | Next.js server | Hosts the static web export, and caches Polly audio and translations so nothing is paid for twice | ~$0.01 – $0.05 |
| 7 | **Amazon CloudFront** | Caddy + EC2 | HTTPS, CDN, `/api/*` routing to Lambda, Origin Access Control to S3 | $0 (always-free: 1 TB, 10M requests) |
| 8 | **CloudFront Functions** | Next.js redirects/dynamic routes | Old-URL redirects; rewrites `/case/P-0154` and similar to the static page | $0 (2M free invocations) |
| 9 | **Amazon Bedrock** | Groq / Ollama / Anthropic | Ask KindRed and the coordinator agent (Converse API with tool use): `openai.gpt-oss-120b-1:0`, falling back to `gpt-oss-20b` when throttled | Capped (see below) |
| 10 | **Amazon Polly** | Sarvam TTS | Reads English and Hindi walkthroughs aloud (standard voice Aditi, $4 per 1M characters) | Capped |
| 11 | **Amazon Translate** | Sarvam translate / LLM translation | Walkthroughs and patient messages in hi, ta, te, kn, ml, bn, mr, gu, pa, or | Capped |
| 12 | **Amazon EventBridge Scheduler** | Background thread | Triggers the watch sweep every minute; the sweep exits early while the site is idle | $0 (14M free invocations) |
| 13 | **AWS IAM** | API keys in `.env` | One least-privilege role for Lambda covering DynamoDB, Bedrock, Polly, Translate, S3 and self-invoke. No secrets to store | $0 |
| 14 | **Amazon CloudWatch Logs** | Docker logs | Lambda logs, 3-day retention | $0 (5 GB free) |
| 15 | **AWS Systems Manager Parameter Store** (standard) | `.env` on the server | Non-secret config, e.g. the CloudFront→Lambda origin-check header value | $0 |
| 16 | **AWS Budgets** | — | Monthly budget of $5 with alerts at 50%, 80% and 100% (the first two budgets are free) | $0 |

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
- Log retention is 3 days, and ECR keeps only the last 3 images.

## Revised build plan

1. **Graph engine (done):** openCypher parser and executor, in-memory graph store, WCC/betweenness/PageRank. All 246
   Cypher statements parse and compile, and the demo story (swap S-0076) reproduces.
2. **DynamoDB persistence (done, under test):** snapshots plus change records, cross-instance sync, bulk mode for demo
   loads, and `kv.py` replacing Redis keys (worlds, pause, watch state).
3. **Performance:** cache query files; fast paths for pattern predicates; target a demo load under 15 s.
4. **AI on AWS (code done):** Bedrock provider in `agents/ask.py`; Polly and Translate in `voice.py`; Translate in
   `narrate.py`; daily budget guard.
5. **Lambda packaging:** `aws_lambda.py` handler (Mangum for HTTP; `kindred_task` events for the sweep and run-week).
   The container image is built from `backend/Dockerfile.lambda`.
6. **Web static export:** `output: "export"`; dynamic routes read the id client-side; redirects move to a CloudFront
   Function; the API is called on the same origin (`/api`).
7. **Tests:** run the 79-test suite against DynamoDB Local (`amazon/dynamodb-local`) and match the FalkorDB baseline
   (79/79 pass).
8. **Provision with the AWS CLI:** DynamoDB table + TTL, the S3 buckets (site, cache), ECR repo + lifecycle, IAM role,
   Lambda + Function URL, CloudFront (+ OAC, function), Scheduler rule, log retention, Budget.
9. **Deploy and verify:** push the image, sync the web build to S3, invalidate CloudFront, then smoke-test reset, pool,
   Ask, walkthrough voice and private copies.
10. **Clean up:** remove `falkordb`/`hiredis` dependencies, the FalkorDB container from docker-compose (use
    DynamoDB Local instead), and the old EC2/Caddy deploy scripts; update the docs.

## Ask KindRed's model: Groq (for now)

This AWS account doesn't have Bedrock model access yet ("Access to Bedrock models is not allowed for this account"),
so the live site uses **Groq's free tier** (`openai/gpt-oss-120b`, falling back to `gpt-oss-20b`) at $0. Spoken
walkthroughs still use Amazon Polly and Amazon Translate. The Groq key is kept in SSM Parameter Store, not in the repo:

```bash
aws ssm put-parameter --region ap-south-1 --name /kindred/groq-api-key --type SecureString --overwrite --value "<your key>"
bash deploy/aws/deploy.sh config      # pushes the settings to the Lambda function (no rebuild)
```

Without the key, Ask KindRed answers with its rules. To move to Bedrock later: `ASK_PROVIDER=bedrock bash deploy/aws/deploy.sh config`.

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
