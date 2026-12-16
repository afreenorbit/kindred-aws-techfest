# KindRed: Build Summary

**Campus to Cloud Hackathon (sponsored by AWS), Techfest IIT Bombay 2026**  
**Team KindRed:** Abhishek M Shivanagoudar · Afreen Hossain · Akshay R  

**Live prototype:** https://d2m0nien988zxy.cloudfront.net  
**Code repository:** https://github.com/afreenorbit/kindred-aws-techfest  
**Demo video:** https://youtu.be/_lK2sSrfMqQ

This document outlines how we built KindRed: the architecture, the AWS services and why we chose them, the technology
stack, and the development process step by step.

---

## 1. Architecture

KindRed is one serverless stack on AWS, in region ap-south-1 (Mumbai).

![One serverless, event-driven stack on AWS](https://raw.githubusercontent.com/afreenorbit/kindred-aws-techfest/main/screenshots/00-aws-architecture-event-driven.jpg)

```
Browser ──► Amazon CloudFront ──┬── /*      ──► Amazon S3 (the web app, a static Next.js export)
                                └── /api/*  ──► AWS Lambda function URL ──► FastAPI + the agents
                                                     │
                     ┌───────────────────────────────┼───────────────────────────────┐
                     ▼                               ▼                               ▼
              Amazon DynamoDB                 Amazon Polly                   Amazon Translate
           (every graph, saved as           (reads walkthroughs            (walkthroughs and family
            snapshots + changes)              aloud)                         messages, Indian languages)
Amazon EventBridge Scheduler ──(every minute)──► the same Lambda: the agents' background watch

The agents ──► Amazon EventBridge bus ──┬── LabTestFailed ──► AWS Step Functions: the repair workflow
               (archive: every event,   │       waits for a person, escalates after 24 h,
                90 days)                │       then locks the decision in Amazon S3 (Object Lock, 365 days)
                                        └── SwapLocked ─────► the same Lambda: the locked swap's record to Amazon S3
Amazon CloudWatch dashboard: requests, errors, DynamoDB write conflicts blocked, workflows, events, records
```

## 2. AWS services we use, and why

| AWS service | What it does in KindRed | Why we chose it |
|---|---|---|
| **AWS Lambda** (container image) | Runs the whole API (FastAPI via Mangum), the ten agents, and the MCP tool server | No server to keep running: it costs nothing while nobody uses the site, and scales out when judges and teams arrive at once. A container image fits our Python stack (OR-Tools, the graph engine) without packaging tricks. |
| **Lambda function URL** | The API's HTTPS endpoint, used as CloudFront's origin | No API Gateway needed; the function only accepts requests that carry CloudFront's secret header. |
| **Amazon DynamoDB** (on-demand) | Stores every graph: the shared exchange, one private graph per hospital, one memory graph per patient, and each visitor's private copy | Pay per request, nothing to provision. Each graph is a compressed snapshot plus one small change record per write, so a Lambda instance catches up by reading only the changes it hasn't seen. Optimistic version checks keep concurrent agents from losing writes. |
| **DynamoDB TTL** | Expires visitors' private copies, locks and counters | Clean-up for free, with no cron job. |
| **Amazon S3** | Hosts the web app; caches spoken audio and translations | Static hosting with no web server; cached audio means a walkthrough is never paid for twice. A lifecycle rule expires the cache after 30 days. |
| **Amazon S3** (Object Lock) | The swap records bucket: every repair decision and every swap locked for surgery, as one JSON record with its SHA-256 checksum, listed on the swap page | Governance-mode Object Lock and versioning: no record can be changed or deleted for 365 days, so an Authorisation Committee reads exactly what the coordinator saw. Records hold de-identified exchange data only. |
| **Amazon CloudFront** + **CloudFront Functions** | HTTPS and CDN for the whole site; routes `/api/*` to Lambda and everything else to S3; page routing and old-link redirects | One domain for the app and the API (no CORS), fast pages across India, and the S3 bucket stays private behind Origin Access Control. |
| **Amazon EventBridge Scheduler** | Wakes the agents' background watch every minute | The agents keep working when nobody has the site open. The sweep exits early after 20 idle minutes, so an unused demo costs nothing. |
| **Amazon EventBridge** (event bus, rules, archive) | The `kindred` bus: the agents announce what happened to a swap (`LabTestFailed`, `RepairDecided`, `SwapLocked`, ...). One rule starts the repair workflow; another writes a locked swap's record. The archive keeps every event 90 days | The agents never call each other or other services: they only say what happened, and rules decide who acts on it. Adding a consumer (SMS to families, say) needs no change to the agents, and any day's events can be replayed for an audit. |
| **AWS Step Functions** | `kindred-swap-repair`: when a lab test breaks a swap, the workflow waits for the coordinator to approve or decline the repair (a callback token), escalates if nobody decides within 24 hours, then writes the record and announces it | A repair is a long-running process with a person in it. The workflow makes sure no broken swap is forgotten, and every execution can be inspected in the console. The graph stays the source of truth: the workflow never decides anything. |
| **Amazon Polly** | Reads family walkthroughs aloud (English and Hindi) | Families who can't read comfortably can listen. |
| **Amazon Translate** | Translates walkthroughs and family messages into 10 Indian languages | India's families don't all read English. |
| **Amazon ECR** | Stores the API's container image | Lambda pulls the image from here; a lifecycle rule keeps only the last two. |
| **AWS IAM** | One least-privilege role each for the function, the scheduler, the repair workflow and the event rules | Every service reaches only what it needs (the function: DynamoDB, S3, Polly, Translate, the event bus and workflow callbacks), with no keys in code or config. |
| **AWS Systems Manager Parameter Store** | The CloudFront-to-Lambda secret header and other config, as SecureStrings | Secrets stay out of the repo. |
| **Amazon CloudWatch** (Logs and dashboard) | The function's logs, kept 3 days, and the `kindred` dashboard: requests and errors, response times, DynamoDB writes refused because another agent saved first, repair workflows, events and records | Debugging the live demo, and live proof that concurrent agents never overwrite each other (DynamoDB's `ConditionalCheckFailedRequests`). |
| **AWS Budgets** | A monthly budget alarm on the account | A guard against surprise costs. |

## 3. Technology stack

| Layer | Technology |
|---|---|
| **Web app** | Next.js, React, TypeScript, Tailwind CSS, GSAP; exported as static files to Amazon S3 |
| **API** | Python, FastAPI, run on AWS Lambda through Mangum |
| **Graph engine** | Our own openCypher parser and executor, in memory, saved to Amazon DynamoDB |
| **Matching and optimisation** | Google OR-Tools (CP-SAT solver) |
| **Agents** | Ten agents, plus an MCP tool server with read-only graph tools |
| **Language model** | gpt-oss-120b for Ask KindRed and the coordinator agent. The code calls it through the Amazon Bedrock Converse API; our Free plan account can't call Bedrock models yet, so the live demo uses the same model on Groq's free tier |
| **Voice and language** | Amazon Polly and Amazon Translate |
| **Local development** | Docker Compose with DynamoDB Local |
| **Testing** | pytest for the backend; Artillery load tests |
| **Demo video** | Remotion, using captures of the live site |

## 4. Development process

### Step 1: Research and problem framing
We studied India's living-donor transplant system and the law that governs it (THOTA), paired-exchange programs around
the world, and the people involved: coordinators, hospitals, Authorisation Committees and families. We also defined how
to generate realistic **synthetic data** (blood groups, tissue types and antibody levels based on Indian frequencies), so
no real patient data is ever used. These notes are in the `research/` folder.

### Step 2: Graph model design
We modelled the whole problem as graphs: patients, donors, hospitals, compatibility links, swaps, tasks and every
agent's reasoning. We wrote the schema and **59 named Cypher queries** (finding loops, repairing swaps, patient memory,
integrity checks) before writing application code. These are in `docs/` and `backend/queries/`.

### Step 3: Graph engine and storage
KindRed was first built on a graph database. To run fully on AWS without one, we wrote our **own openCypher engine**
(`backend/swapnet/graph/engine.py`) that runs in memory, so the same 59 queries run unchanged. **Amazon DynamoDB** saves
every graph as a compressed snapshot plus small change records, with version checks so agents never overwrite each
other's work. Graph algorithms (weakly connected components, betweenness, PageRank, shortest path) run in the same
engine.

### Step 4: Kidney and liver programs, and the optimiser
We built both programs: kidney paired donation and living-donor liver paired donation (which also checks graft size). A
pool generator creates synthetic families. The **CP-SAT optimiser** finds 2-way and 3-way swaps, plans for the chance
that a link fails, and keeps a backup for each swap.

### Step 5: Agents, MCP server and Ask KindRed
We built the ten agents: intake, matching, crossmatch coordinator, committee clerk, exchange coordinator, patient
liaison, scheduler, health watch, the coordinator agent and Ask KindRed. They never call each other directly. They hand
work to each other through tasks in the graph, and each step records what it read and why. An **MCP server** exposes
read-only graph tools, and Ask KindRed uses these tools to answer questions, with every id checked against the graph.
We added Amazon Polly and Amazon Translate for the family view, with a **daily spending ceiling** on AI calls.

![The agents page, live: each agent acting on the graph](https://raw.githubusercontent.com/afreenorbit/kindred-aws-techfest/main/screenshots/08-agents-live.jpg)

### Step 6: API, simulation and tests
A FastAPI app with an AWS Lambda handler serves everything. A **yearly simulation** (20 runs of 52 weeks) compares
KindRed with today's approach. Our pool generator reproduces a published result (Saidman et al. 2006) within its 95%
range. A backend test suite covers the agents, the demo flow, the liver flow, concurrency, guards, Ask KindRed and the
MCP server.

### Step 7: Web app
We built the screens in Next.js: home, live map of India, patient pages (eGFR and MELD over time), family graph, swaps
and swap repair, committee review, agents (live), the family view in English and Hindi, Ask KindRed, impact, and a
"How it works" guide.

| | |
|---|---|
| ![Home page](https://raw.githubusercontent.com/afreenorbit/kindred-aws-techfest/main/screenshots/01-home.jpg) | ![The live map](https://raw.githubusercontent.com/afreenorbit/kindred-aws-techfest/main/screenshots/02-live-map.jpg) |
| **Home** | **Live map:** 11 hospitals, 198 families, 32 swaps this week |
| ![All swaps](https://raw.githubusercontent.com/afreenorbit/kindred-aws-techfest/main/screenshots/06-swaps.jpg) | ![How it works](https://raw.githubusercontent.com/afreenorbit/kindred-aws-techfest/main/screenshots/12-how-it-works.jpg) |
| **Swaps:** 2- and 3-way, kidney and liver, each with a backup | **How it works:** the graph model in plain words |

### Step 8: AWS deployment
One idempotent script (`deploy/aws/deploy.sh`) creates and updates everything with the AWS CLI and Docker: DynamoDB, S3,
IAM, ECR, Lambda, CloudFront, EventBridge (the scheduler, the event bus and its rules), Step Functions, the CloudWatch
dashboard, the budget alarm and the demo data. Running it again updates the
deployment. Every visitor can make a **private copy** of the demo (stored in DynamoDB and expired with TTL), so judges
never disturb each other.

| | |
|---|---|
| ![AWS Lambda: the kindred-api function](https://raw.githubusercontent.com/afreenorbit/kindred-aws-techfest/main/screenshots/aws-01-lambda-function.jpg) | ![AWS Lambda monitoring: zero errors](https://raw.githubusercontent.com/afreenorbit/kindred-aws-techfest/main/screenshots/aws-02-lambda-monitoring.jpg) |
| **AWS Lambda:** `kindred-api`, woken by EventBridge Scheduler | **Lambda monitoring:** real traffic, 0 errors, 100% success rate |
| ![Amazon DynamoDB items](https://raw.githubusercontent.com/afreenorbit/kindred-aws-techfest/main/screenshots/aws-03-dynamodb-items.jpg) | ![Amazon CloudFront origins](https://raw.githubusercontent.com/afreenorbit/kindred-aws-techfest/main/screenshots/aws-04-cloudfront-origins.jpg) |
| **Amazon DynamoDB:** every graph as a snapshot plus change records | **Amazon CloudFront:** S3 for the app, Lambda for `/api/*` |
| ![Amazon S3 buckets](https://raw.githubusercontent.com/afreenorbit/kindred-aws-techfest/main/screenshots/aws-05-s3-buckets.jpg) | ![Amazon EventBridge Scheduler](https://raw.githubusercontent.com/afreenorbit/kindred-aws-techfest/main/screenshots/aws-06-eventbridge-schedule.jpg) |
| **Amazon S3:** the web app and the audio/translation cache | **EventBridge Scheduler:** `kindred-watch`, every minute |
| ![Amazon ECR image](https://raw.githubusercontent.com/afreenorbit/kindred-aws-techfest/main/screenshots/aws-07-ecr-image.jpg) | |
| **Amazon ECR:** the API's container image | |

### Step 9: Event-driven repair: EventBridge, Step Functions and S3 records
A broken swap must not be forgotten, and every decision about it must leave a record nobody can change. The agents now
announce what happens to a swap on an **Amazon EventBridge** bus. A failed lab test starts an **AWS Step Functions**
workflow (`deploy/aws/swap-repair.asl.json`). It waits for the coordinator through a callback token kept on the repair
task, escalates if nobody decides within 24 hours, then writes the swap's record to an **Amazon S3** bucket with Object
Lock (365 days, with a SHA-256 checksum) and announces that the repair is closed. The swap page lists its records. A
**CloudWatch** dashboard shows the whole stack, including the writes DynamoDB refused because another agent saved first.
`backend/tests/test_aws_flow.py` runs the flow end to end with stand-in AWS clients.

### Step 10: Load testing
We load-tested the live site with Artillery (`loadtest/`), including a contention test where many agents write to the
same graph at once, to make sure version checks prevent lost writes.

### Step 11: Documentation and demo video
We wrote the README, the "How it works" guide and the deployment notes, and made the demo video with Remotion from
captures of the live site.

## 5. Staying within the AWS Free Tier

- Nothing runs all the time: no EC2, RDS, NAT gateway or load balancer.
- Lambda, DynamoDB, CloudFront, EventBridge, Step Functions (4,000 free state transitions a month, about 6 per broken
  swap) and CloudWatch (3 free dashboards) stay within their free allowances at demo traffic; S3, ECR, Polly and
  Translate within their 12-month free tiers. A swap record is a few kilobytes.
- Every Polly and Translate call counts against a daily ceiling (`KINDRED_AI_DAILY_USD`). Past it, the app falls back to
  English text and the browser's own voice until the next day.
- Lambda is capped at 25 concurrent copies, and the background watch stops after 20 idle minutes.
- An AWS Budgets alarm guards against surprise costs.

## 6. Challenges and how we solved them

| Challenge | How we solved it |
|---|---|
| Running a graph workload on AWS without a graph database | We wrote our own openCypher engine and stored graphs in DynamoDB, so all 59 queries ran unchanged |
| Several agents writing to the same graph at once | Optimistic version checks in DynamoDB, plus a contention load test |
| Keeping hospitals' patient details private | One private graph per hospital; only matching data goes to the shared pool |
| Many judges using the demo at the same time | A private copy of the demo per visitor, expired by DynamoDB TTL |
| Keeping AI answers trustworthy | Ask KindRed only uses read-only graph tools, and every id in its answer is checked against the graph |
| Keeping costs at zero when idle | Serverless only, a daily AI spending ceiling, and a scheduler that stops when idle |
| A broken swap waiting on a person could be forgotten, and its decision changed later | EventBridge starts a Step Functions workflow for every broken swap: it waits for a person, escalates after 24 hours, and locks the decision in S3 with Object Lock |

## 7. Run it yourself

Locally, with Docker (DynamoDB Local stands in for DynamoDB):

```bash
git clone https://github.com/afreenorbit/kindred-aws-techfest kindred && cd kindred
docker compose up --build -d          # http://localhost:3001
```

On your own AWS account, with the AWS CLI and Docker:

```bash
bash deploy/aws/deploy.sh all          # DynamoDB, S3, IAM, ECR, Lambda, EventBridge, Step Functions, CloudFront, Scheduler, dashboard, Budget, demo data
```

## 8. Use of AI tools

We used an AI coding assistant (Claude Code) while building KindRed, for writing and refactoring code, tests and
documentation. The idea, the graph model, the matching and repair approach, and the decisions are the team's.
