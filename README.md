# KindRed

**When a donor can't match, there's still a way.**

KindRed coordinates living-donor **kidney and liver swaps** across hospitals in India. When a family's own donor can't
give to their patient, KindRed finds another family to swap with, follows every patient week by week, and repairs a swap
when a lab test fails, instead of starting over. It runs entirely on **AWS**, serverless, inside the **AWS Free Tier**.

Built for the **Campus to Cloud Hackathon (sponsored by AWS) at Techfest, IIT Bombay 2026**.

| | |
|---|---|
| **Live prototype** | **https://d2m0nien988zxy.cloudfront.net** |
| **Demo video** | **https://youtu.be/_lK2sSrfMqQ** |
| **Region** | AWS ap-south-1 (Mumbai) |
| **Team KindRed** | Abhishek M Shivanagoudar · Afreen Hossain · Akshay R |
| **Data** | Synthetic demo data only. No real patients. Decision support, not a clinical tool. |

![KindRed](screenshots/00-title.jpg)

---

## The problem (India)

A mother is ready to give her child a kidney, or part of her liver, and one blood test later she finds out she can't:
their blood types don't match, or the child's body would reject that organ. Many willing family donors in India are
ruled out this way.

The answer is a **paired exchange (a swap)**: her kidney goes to a stranger's patient, and the stranger's donor gives to
her child. India allows these swaps between near-relative pairs, each approved by an Authorisation Committee. Yet India
meets only about **7% of its yearly need for kidneys and 1.5% for livers**, and has managed about **1,839 kidney swaps in
24 years and 259 liver swaps**. Finding a match is the easy part. A swap falls apart afterwards: one late lab test fails,
the whole chain breaks, and a coordinator starts again by phone, while each hospital only searches its own pool.

## What KindRed does

- **One shared pool across hospitals**, for both programs: kidney paired donation and living-donor liver paired
  donation. Each hospital keeps names, phone numbers and documents in its own private graph; only what matching needs is
  shared.
- **Finds 2-way and 3-way swaps** as cycles in a compatibility graph (blood group, tissue type, antibodies; graft size
  for liver), and ranks them with an optimiser that plans for failures and keeps a backup ready.
- **Tracks every patient week by week**: kidney function (eGFR) for kidney patients, the MELD score for liver patients.
  A health watch notices when a patient gets worse and starts the right playbook.
- **Repairs a broken swap locally.** When a lab test fails, KindRed searches only two hops around the break, finds a
  replacement family in milliseconds, and leaves every other swap untouched. A person approves every repair, and the
  failed link is remembered so it is never proposed again.
- **Ten agents work in the background**: intake, matching, crossmatch coordinator, committee clerk, exchange
  coordinator, patient liaison, scheduler, health watch, the coordinator agent and Ask KindRed. They never call each
  other; they hand work over through tasks in the graph, and every step records what it read and why.
- **Families see only their own case**, in plain words, in English or Hindi, and can have it read aloud.
- **Coordinators ask questions in plain English** ("What breaks if this Bengaluru family withdraws?"). The answer comes
  from read-only graph tools, and every id in it is checked against the graph.

## Screenshots (live on AWS)

| | |
|---|---|
| ![Home page](screenshots/01-home.jpg) | ![The live map: every hospital and swap, kidney and liver](screenshots/02-live-map.jpg) |
| **Home** | **Live map:** 11 hospitals, 198 families, 32 swaps this week, kidney and liver on one map |
| ![Sunita, a kidney patient: eGFR tracked week by week](screenshots/03-patient-kidney.jpg) | ![Rajesh, a liver patient: MELD score over six months](screenshots/04-patient-liver-meld.jpg) |
| **Kidney patient:** kidney function checked every week, with what the agents remember | **Liver patient:** the MELD score rising, labs every 30 days |
| ![Why a family's own donor can't give: blood group, tissue types and antibodies as a graph](screenshots/05-family-graph.jpg) | ![All swaps: 2- and 3-way, kidney and liver, each with a backup](screenshots/06-swaps.jpg) |
| **Family graph:** why the donor can't give (blood group A to B), and who they can swap with | **Swaps:** where each stands, the chance it works, backup ready |
| ![A swap: every donation is tested; if one fails, KindRed finds a replacement family](screenshots/07-swap-repair.jpg) | ![The agents page, live: each agent acting on the graph](screenshots/08-agents-live.jpg) |
| **A swap in detail:** every donation tested first; if one fails, a replacement family is found | **Agents, live:** every agent and the graphs it reads and writes, saved in Amazon DynamoDB |
| ![Committee review: which papers are holding each swap up](screenshots/09-committee.jpg) | ![What a family sees on their phone, in Hindi](screenshots/10-family-view-hindi.jpg) |
| **Committee review:** 31 of 32 swaps waiting on papers, and exactly which | **Family view:** only their own case, in English or Hindi |
| ![Ask KindRed: an answer from graph tools, with the paths behind it](screenshots/11-ask-kindred.jpg) | ![How it works: the graph model in five plain sentences](screenshots/12-how-it-works.jpg) |
| **Ask KindRed:** answers from read-only graph tools, every id checked | **How it works:** the graph model in plain words |

![Impact: a simulated year](screenshots/13-impact.jpg)

## Built on AWS

![One serverless, event-driven stack on AWS](screenshots/00-aws-architecture-event-driven.jpg)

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

### Build summary: the AWS services we use, and why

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

### In the AWS console

The live deployment in our account, region ap-south-1 (Mumbai):

| | |
|---|---|
| ![AWS Lambda: the kindred-api function, triggered by EventBridge Scheduler, with its function URL](screenshots/aws-01-lambda-function.jpg) | ![AWS Lambda monitoring: invocations, duration, and zero errors with a 100% success rate](screenshots/aws-02-lambda-monitoring.jpg) |
| **AWS Lambda:** `kindred-api`, a container-image function, woken by EventBridge Scheduler | **Lambda monitoring:** real traffic, 0 errors, 100% success rate |
| ![Amazon DynamoDB: the kindred table, one snapshot and change records per graph (hosp_pun, hosp_jai, hosp_che, ...)](screenshots/aws-03-dynamodb-items.jpg) | ![Amazon CloudFront: two origins, the S3 web app and the Lambda API](screenshots/aws-04-cloudfront-origins.jpg) |
| **Amazon DynamoDB:** every graph as a snapshot plus change records (here the private hospital graphs) | **Amazon CloudFront:** one site, two origins: S3 for the app, Lambda for `/api/*` |
| ![Amazon S3: the web app bucket and the audio/translation cache bucket](screenshots/aws-05-s3-buckets.jpg) | ![Amazon EventBridge Scheduler: kindred-watch, enabled](screenshots/aws-06-eventbridge-schedule.jpg) |
| **Amazon S3:** the web app, and the cache for spoken and translated walkthroughs | **EventBridge Scheduler:** `kindred-watch`, the agents' every-minute watch |
| ![Amazon ECR: the kindred-api container image](screenshots/aws-07-ecr-image.jpg) | |
| **Amazon ECR:** the API's container image | |

### AWS Free Tier

The prototype is built and deployed on the AWS Free Tier. Nothing runs all the time: there is no EC2, RDS, NAT gateway or
load balancer. Lambda, DynamoDB, CloudFront, EventBridge, Step Functions and CloudWatch stay within their free allowances
at demo traffic; S3, ECR, Polly and Translate within their 12-month free tiers. In code, every Polly and Translate call
counts against a daily ceiling (`KINDRED_AI_DAILY_USD`); past it, the app falls back to English text and the browser's
own voice until the next day. Lambda is capped at 25 concurrent copies.

### Event-driven repair: EventBridge, Step Functions and S3 records

The agents announce what happens to a swap on an **Amazon EventBridge** bus, and AWS routes it. A failed lab test starts
an **AWS Step Functions** workflow that waits for the exchange coordinator to approve or decline the repair (a callback
token on the repair task). It escalates if nobody decides within 24 hours, then writes the swap's record to **Amazon S3**
under Object Lock, so it can't be changed or deleted for 365 days. A swap booked for surgery gets its record the same
way. The swap page lists its records, and the bus's archive keeps every event for 90 days. Details:
[deploy/aws/README.md](deploy/aws/README.md).

### The graph, without a graph database

KindRed was first built on a graph database. On AWS, the backend runs its **own openCypher engine** in memory
(`backend/swapnet/graph/engine.py`), so the same 59 named Cypher queries run unchanged, and **DynamoDB** saves every
graph. Graph algorithms (weakly connected components, betweenness, PageRank, shortest path) run in the same engine.

### Ask KindRed's model

Ask KindRed and the coordinator agent use **gpt-oss-120b**. The backend supports **Amazon Bedrock** (Converse API with
tool use, called with the Lambda role); this account doesn't have Bedrock model access yet, so the live demo calls the
same model through Groq's free tier. Switching back is one setting: `ASK_PROVIDER=bedrock bash deploy/aws/deploy.sh config`.
The model never writes a query and never allocates anything: it picks from read-only graph tools, and every id in its
answer is checked against the graph.

## Results (simulated, synthetic data)

A simulated year of a national kidney pool, 20 runs of 52 weeks (95% intervals in the app):

| Policy | Transplants a year | Lab tests wasted on swaps that broke |
|---|---|---|
| Each hospital alone, 2-way only (today) | 142 | 43 |
| Shared pool, 2-way only | 223 | 76 |
| Shared, 3-way, ignores failures | 249 | 152 |
| **KindRed**: shared, 3-way, plans for failure, repairs live | **250** | **130** |

- A shared pool gives **76% more transplants** than each hospital working alone.
- Against a 3-way matcher that ignores failures, KindRed gets the same number of transplants with **14% fewer wasted lab
  tests**, matches that hold about 0.7 weeks sooner, and about 25 broken swaps repaired a year.
- The trade-off: it matches fewer highly sensitised patients (39% vs 43%), because their links fail more often.
- The pool generator reproduces a published result (Saidman et al. 2006) within its 95% range.

## Try the live demo

1. Open **https://d2m0nien988zxy.cloudfront.net** and pick **Meet the patients**.
2. Open **Sunita** (kidney) and press **Next week**: a new lab result arrives, the health watch reacts, and the
   coordinator agent forms a swap.
3. Open **Rajesh** (liver): no family fits him directly, so the agent looks one step further and finds a 3-way loop.
4. Open the **Live map**, then a swap such as **S-0076**, and press **Run lab tests**: one test fails and KindRed
   proposes a repair.
5. Open **Agents** and press **Play on its own** to watch them work; **Ask KindRed** to ask the graph a question.

Press **Shared demo · make my own copy** in the top bar first to get a private copy of the whole demo, so you don't move
the shared patients.

## Run it yourself

Everything runs locally with Docker (DynamoDB Local stands in for DynamoDB):

```bash
git clone https://github.com/afreenorbit/kindred-aws-techfest kindred && cd kindred
docker compose up --build -d          # http://localhost:3001
```

Deploy to your own AWS account with the AWS CLI and Docker (idempotent; run again to update):

```bash
bash deploy/aws/deploy.sh all          # DynamoDB, S3, IAM, ECR, Lambda, EventBridge, Step Functions, CloudFront, Scheduler, dashboard, Budget, demo data
bash deploy/aws/deploy.sh web          # rebuild and upload only the web app
bash deploy/aws/deploy.sh config       # update only the function's settings
```

`deploy/aws/README.md` lists every resource and setting.

## Rules we follow

Indian law (THOTA): swaps only between near-relative pairs, each needing Authorisation Committee approval, and no
altruistic chains. These are checked before a pair is published to the shared pool. KindRed is decision support: a
person approves every swap and every repair.

## Team

**Team KindRed:** Abhishek M Shivanagoudar, Afreen Hossain, Akshay R.

We used an AI coding assistant (Claude Code) while building KindRed, for writing and refactoring code, tests and
documentation. The idea, the graph model, the matching and repair approach and the decisions are the team's.
