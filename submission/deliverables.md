# KindRed: Deliverables

**Campus to Cloud Hackathon (sponsored by AWS), Techfest IIT Bombay 2026**  
**Team KindRed:** Abhishek M Shivanagoudar · Afreen Hossain · Akshay R  

> When a donor can't match, there's still a way.

![KindRed](https://raw.githubusercontent.com/afreenorbit/kindred-aws-techfest/main/screenshots/00-title.jpg)

## Links

| # | Deliverable | Link |
|---|---|---|
| 1 | **Live working prototype** | https://d2m0nien988zxy.cloudfront.net |
| 2 | **Idea Brief** | `idea-brief.md` (in this folder) |
| 3 | **Build Summary** | `build-summary.md` (in this folder) |
| 4 | **Code repository** | https://github.com/afreenorbit/kindred-aws-techfest |
| 5 | **Demo video** | https://youtu.be/_lK2sSrfMqQ |

## About the prototype

- Hosted on AWS in region **ap-south-1 (Mumbai)**: Amazon CloudFront, Amazon S3, AWS Lambda, Amazon DynamoDB, Amazon
  EventBridge Scheduler, Amazon Polly and Amazon Translate. It stays within the AWS Free Tier.
- It uses **synthetic demo data only**. There are no real patients. KindRed is a decision-support tool, not a clinical
  tool.
- No login is needed. Press **Shared demo · make my own copy** in the top bar to get your own private copy of the demo,
  so you don't change the shared patients.

## A 2-minute walkthrough for judges

1. Open the prototype and pick **Meet the patients**.
2. Open **Sunita** (kidney) and press **Next week**. A new lab result arrives, the health watch reacts, and the
   coordinator agent forms a swap.
3. Open **Rajesh** (liver). No family fits him directly, so the agent looks one step further and finds a 3-way loop.
4. Open the **Live map**, then a swap such as **S-0076**, and press **Run lab tests**. One test fails and KindRed
   proposes a repair.
5. Open **Agents** and press **Play on its own** to watch the agents work. Use **Ask KindRed** to ask the graph a
   question in plain English.

![The live map: every hospital and swap, kidney and liver](https://raw.githubusercontent.com/afreenorbit/kindred-aws-techfest/main/screenshots/02-live-map.jpg)
