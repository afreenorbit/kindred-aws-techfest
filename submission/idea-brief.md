# KindRed: Idea Brief

**Campus to Cloud Hackathon (sponsored by AWS), Techfest IIT Bombay 2026**  
**Team KindRed:** Abhishek M Shivanagoudar · Afreen Hossain · Akshay R  

**Live prototype:** https://d2m0nien988zxy.cloudfront.net  
**Code repository:** https://github.com/afreenorbit/kindred-aws-techfest  
**Demo video:** https://youtu.be/_lK2sSrfMqQ

> When a donor can't match, there's still a way.

KindRed coordinates living-donor **kidney and liver swaps** across hospitals in India. When a family's own donor can't
give to their patient, KindRed finds another family to swap with, follows every patient week by week, and repairs a swap
when a lab test fails, instead of starting over. It runs entirely on AWS, serverless, inside the AWS Free Tier.

![KindRed](https://raw.githubusercontent.com/afreenorbit/kindred-aws-techfest/main/screenshots/00-title.jpg)

---

## 1. The problem

A mother is ready to give her child a kidney, or part of her liver. One blood test later she finds out she can't: their
blood types don't match, or the child's body would reject that organ. Many willing family donors in India are ruled out
this way.

The answer is a **paired exchange (a swap)**: her kidney goes to a stranger's patient, and the stranger's donor gives to
her child. Indian law (THOTA) allows these swaps between near-relative pairs, each approved by an Authorisation
Committee. Even so:

- India meets only about **7% of its yearly need for kidneys** and **1.5% for livers**.
- In 24 years India has managed only about **1,839 kidney swaps** and **259 liver swaps**.

Finding a match is the easy part. The swap falls apart afterwards:

- **Each hospital searches only its own pool**, so most compatible families never meet.
- **One late lab test fails and the whole chain breaks.** In a 3-way swap, one failed link stops all three transplants.
- **The coordinator starts again by phone**, while patients get sicker and committee papers expire.
- **Families are left in the dark**, often in a language they don't read.

## 2. Who it is for

| User | What they need |
|---|---|
| **Transplant coordinators** | One view of every pair, swap and deadline, and a fast fix when a swap breaks |
| **Hospitals** | A bigger pool to match from, while keeping their patients' personal details private |
| **Authorisation Committees** | To see exactly which papers are holding each swap up |
| **Patients and families** | To know where their case stands, in plain words, in their own language |

## 3. The proposed solution

KindRed is a shared, graph-based coordination platform with ten software agents working in the background.

### One shared pool across hospitals
Kidney paired donation and living-donor liver paired donation, in one place. Each hospital keeps names, phone numbers
and documents in its **own private graph**. Only what matching needs (blood group, tissue type, antibodies, graft size)
is shared.

### Finds 2-way and 3-way swaps
Swaps are **cycles in a compatibility graph**. An optimiser (Google OR-Tools CP-SAT) ranks them, **plans for failures**,
and keeps a backup ready for each swap.

![Why a family's own donor can't give: blood group, tissue types and antibodies as a graph](https://raw.githubusercontent.com/afreenorbit/kindred-aws-techfest/main/screenshots/05-family-graph.jpg)

### Tracks every patient week by week
Kidney function (eGFR) for kidney patients and the MELD score for liver patients. A health watch notices when a patient
gets worse and starts the right playbook.

| | |
|---|---|
| ![Sunita, a kidney patient: eGFR tracked week by week](https://raw.githubusercontent.com/afreenorbit/kindred-aws-techfest/main/screenshots/03-patient-kidney.jpg) | ![Rajesh, a liver patient: MELD score over six months](https://raw.githubusercontent.com/afreenorbit/kindred-aws-techfest/main/screenshots/04-patient-liver-meld.jpg) |
| **Kidney patient:** kidney function checked every week | **Liver patient:** the MELD score rising, labs every 30 days |

### Repairs a broken swap locally
When a lab test fails, KindRed searches **only two hops around the break**, finds a replacement family in milliseconds,
and leaves every other swap untouched. A person approves every repair, and the failed link is remembered so it is never
proposed again.

![A swap: every donation is tested; if one fails, KindRed finds a replacement family](https://raw.githubusercontent.com/afreenorbit/kindred-aws-techfest/main/screenshots/07-swap-repair.jpg)

### Ten agents, working through the graph
Intake, matching, crossmatch coordinator, committee clerk, exchange coordinator, patient liaison, scheduler, health
watch, the coordinator agent and Ask KindRed. They never call each other. They hand work over through tasks in the graph,
and every step records what it read and why, so every decision can be audited.

![The agents page, live: each agent acting on the graph](https://raw.githubusercontent.com/afreenorbit/kindred-aws-techfest/main/screenshots/08-agents-live.jpg)

### Committee review
Shows exactly which papers are holding each swap up, so the Authorisation Committee can act on them.

![Committee review: which papers are holding each swap up](https://raw.githubusercontent.com/afreenorbit/kindred-aws-techfest/main/screenshots/09-committee.jpg)

### Families see only their own case
In plain words, in English or Hindi (and 10 Indian languages through Amazon Translate), with the option to have it read
aloud by Amazon Polly.

![What a family sees on their phone, in Hindi](https://raw.githubusercontent.com/afreenorbit/kindred-aws-techfest/main/screenshots/10-family-view-hindi.jpg)

### Ask KindRed
Coordinators ask questions in plain English, such as "What breaks if this Bengaluru family withdraws?". The answer comes
from read-only graph tools, and every id in the answer is checked against the graph. The model never writes a query and
never allocates anything.

![Ask KindRed: an answer from graph tools, with the paths behind it](https://raw.githubusercontent.com/afreenorbit/kindred-aws-techfest/main/screenshots/11-ask-kindred.jpg)

## 4. Why AWS

KindRed runs as **one serverless, event-driven stack on AWS** in ap-south-1 (Mumbai). Four AWS choices shape the product:

- **Patient data stays in India.** Every graph is stored and processed in the Mumbai region. For health data about
  Indian families, that matters more than speed.
- **Amazon DynamoDB lets ten agents share one graph safely.** We built our own openCypher engine, so each graph lives in
  DynamoDB as a compressed snapshot plus one small change record per write. Conditional writes (a version check) mean
  two agents acting at the same moment never overwrite each other. We load-tested that: 20 people pressing the same
  button in the same second move the patient exactly once.
- **Amazon Polly and Amazon Translate reach families who don't read English.** A family hears their own case in Hindi,
  or reads it in 10 Indian languages. Every call has a daily spending cap, and the results are cached in Amazon S3, so
  no walkthrough is paid for twice.
- **No broken swap is forgotten, and no decision can be rewritten.** The agents announce what happens to a swap on an
  **Amazon EventBridge** bus. A failed lab test starts an **AWS Step Functions** workflow that waits for the coordinator
  to approve or decline the repair, and escalates if nobody decides within 24 hours. The decision is then written to
  **Amazon S3** with Object Lock: for 365 days nobody, us included, can change or delete it, so the Authorisation
  Committee reads exactly what the coordinator saw. A **CloudWatch** dashboard shows the stack live, including every
  write DynamoDB refused because another agent saved first.

Around them: **AWS Lambda** runs the API and all ten agents, at zero cost while idle. **Amazon EventBridge Scheduler**
wakes the agents every minute, so swaps keep moving when nobody has the site open. **Amazon CloudFront** serves the app
and the API from one HTTPS domain, with a private S3 bucket behind it. **AWS IAM**, **Systems Manager Parameter Store**
and **AWS Budgets** keep keys out of the code and costs under control. There is no EC2, RDS, NAT gateway or load
balancer, and the whole prototype stays within the AWS Free Tier.

Ask KindRed's language model (gpt-oss-120b) is called through the **Amazon Bedrock** Converse API in our code. Our Free
plan account can't call Bedrock models yet, so the live demo runs the same model through Groq's free tier. One setting
moves it to Bedrock.

![One serverless, event-driven stack on AWS](https://raw.githubusercontent.com/afreenorbit/kindred-aws-techfest/main/screenshots/00-aws-architecture-event-driven.jpg)

## 5. Impact

We simulated a year of a national kidney pool: 20 runs of 52 weeks each, on synthetic data.

| Policy | Transplants a year | Lab tests wasted on swaps that broke |
|---|---|---|
| Each hospital alone, 2-way only (today) | 142 | 43 |
| Shared pool, 2-way only | 223 | 76 |
| Shared, 3-way, ignores failures | 249 | 152 |
| **KindRed**: shared, 3-way, plans for failure, repairs live | **250** | **130** |

- A shared pool gives **76% more transplants** than each hospital working alone (142 to 250 a year).
- Compared with a 3-way matcher that ignores failures, KindRed gets the same number of transplants with **14% fewer
  wasted lab tests**, matches that hold about **0.7 weeks sooner**, and about **25 broken swaps repaired a year**.
- The trade-off: it matches slightly fewer highly sensitised patients (39% vs 43%), because their links fail more often.
- Our pool generator reproduces a published result (Saidman et al. 2006) within its 95% range, which gives us
  confidence in the simulation.

![Impact: a simulated year](https://raw.githubusercontent.com/afreenorbit/kindred-aws-techfest/main/screenshots/13-impact.jpg)

Beyond the numbers:

- **Patients** get transplanted sooner, before their health gets worse.
- **Coordinators** fix a broken swap in minutes instead of starting over by phone.
- **Hospitals** match across the country without giving up their patients' privacy.
- **Families** understand their own case in their own language.

## 6. Rules we follow

- **Indian law (THOTA):** swaps only between near-relative pairs, each needing Authorisation Committee approval, and no
  altruistic chains. These are checked before a pair is published to the shared pool.
- **A person decides:** KindRed is decision support. A person approves every swap and every repair.
- **Privacy by design:** personal details stay in each hospital's private graph.
- **Synthetic data only** in this prototype. No real patients.

## 7. What comes next

- Pilot with a small group of transplant hospitals and their coordinators.
- Move Ask KindRed to **Amazon Bedrock** (already supported in the code; one setting switches it), with Bedrock
  Guardrails on its answers.
- Sign-in for coordinators and committees with **Amazon Cognito**. Each hospital's private graph gets its own
  **AWS KMS** key, and an IAM condition limits each hospital to its own rows in DynamoDB.
- Connect to hospital lab systems through **AWS HealthLake** (FHIR), so new results arrive on their own and trigger the
  health watch through **Amazon EventBridge**.
- Send families **SMS updates** in their language through **AWS End User Messaging**.

All of these are available in the Mumbai region.
