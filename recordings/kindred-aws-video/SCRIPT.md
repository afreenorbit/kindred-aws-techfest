# KindRed on AWS — 70-second demo video

Captions only, no audio (voice-over to be added later; `out/kindred-aws.srt` has the exact timings to read along to).
1920×1080, 30 fps. Built with Remotion from real screenshots of the live site,
https://d2m0nien988zxy.cloudfront.net (synthetic demo data).

## Style (taken from the Graph Hacks video and the app itself)
- Ivory background `#f7f6f0`, forest green `#183b32`, sage `#dce9de`, mint `#a6d8b5`, coral `#c96e64` for failures.
- Fonts from the app: Newsreader (serif headlines), Instrument Sans (UI and captions), Geist Mono (labels).
- Caption bar: dark forest pill at the bottom centre; words light up as they would be spoken (karaoke), up to ~9 words a line.
- Demo shots: the app inside a macOS window (traffic lights, address bar), a "HOW KINDRED WORKS · n / 6" progress header,
  a macOS pointer that moves and clicks, and small white callout cards with a green uppercase label.
- No presenter: the opening story is told with animated cards (the old video's illustrations, now full-screen).

## Script (v2: 69.5 s, denser narration)

| # | Time | On screen | Caption |
|---|------|-----------|---------|
| 1 | 0:00.0–0:05.5 | Mother and child; kidney / part of a liver; CAN'T DONATE stamp | A mother wants to give her child a kidney, or part of her liver. Their blood types don't match. |
| 2 | 0:05.5–0:08.5 | 1 in 3 donors ruled out | One in three family donors in India is ruled out this way. |
| 3 | 0:08.5–0:11.0 | Two families trade donors | A swap fixes it: two families trade donors. |
| 4 | 0:11.0–0:13.5 | Three-family loop; one link fails | But one failed lab test can break the whole chain. |
| 5 | 0:13.5–0:16.5 | KindRed title; Live on AWS | KindRed fixes that, for kidney and liver, live on AWS. |
| 6 | 0:16.5–0:19.5 | Live map (kidney + liver) | One live map shows every hospital, family and swap. |
| 7 | 0:19.5–0:23.5 | Sunita's eGFR, then Rajesh's MELD | Each patient is tracked week by week: kidney function, or a liver patient's MELD score. |
| 8 | 0:23.5–0:27.0 | Family graph: why not her own donor | The graph explains why a donor can't give: blood group, tissue type, antibodies. |
| 9 | 0:27.0–0:30.0 | Swaps list, backup ready | KindRed finds two- and three-way swaps, each with a backup ready. |
| 10 | 0:30.0–0:33.5 | Swap S-0076: replacement family, never failed before | If a lab test fails, KindRed finds a replacement family and never repeats that link. |
| 11 | 0:33.5–0:38.5 | Agents page LIVE (Play on its own) | Ten agents work live in the background: matching, chasing papers, booking tests, updating families. |
| 12 | 0:38.5–0:41.0 | Committee review: missing papers | The committee sees which papers are still missing. |
| 13 | 0:41.0–0:44.5 | Family view, English then Hindi | Each family sees only its own case, in plain words, in English or Hindi. |
| 14 | 0:44.5–0:48.0 | Ask KindRed answer | Coordinators ask in plain English, and every answer is checked against the graph. |
| 15 | 0:48.0–0:52.5 | How it works: graph model in plain words | How it works explains the graph model: families, medical facts, swaps as loops, and nothing forgotten. |
| 16 | 0:52.5–0:57.0 | AWS: CloudFront, S3, Lambda | On AWS, CloudFront and S3 serve the app, and Lambda runs the API and the agents. |
| 17 | 0:57.0–1:02.0 | AWS: DynamoDB, EventBridge, Polly, Translate | DynamoDB holds the graph, EventBridge wakes the agents every minute, Polly and Translate speak to families. |
| 18 | 1:02.0–1:06.0 | Impact: +76%, 14% fewer | In a simulated year: 76% more transplants, and 14% fewer wasted lab tests. |
| 19 | 1:06.0–1:09.5 | End card | KindRed. When a donor can't match, there's still a way. |

## Facts behind each claim
- 198 families, 11 hospitals: the live pool page.
- Polly + Translate, DynamoDB, Lambda, CloudFront + S3, EventBridge every minute: `deploy/aws/README.md` and the live AWS account.
- MELD 18 (Rajesh), eGFR 21 (Sunita), 31 of 32 swaps waiting on papers, replacement-family wording: the live pages captured for the video.
- +76% and 14% fewer: the Impact page (simulated year, `data/generated/sim_results.json`).
- Ask KindRed's model is gpt-oss-120b on Groq (not an AWS service), so the video doesn't name a model provider.
