# KindRed on AWS — demo video

- **Video:** `out/kindred-aws.mp4` (69.5 s, 1920×1080, captions burned in, no sound)
- **Captions:** `out/kindred-aws.srt` (the same lines and timings, for recording the voice-over)
- **Script and shot list:** `SCRIPT.md`; caption text lives in `src/captions.json`

## Attach the voice-over
1. Save the recording as `public/voiceover.mp3` (any length up to 70 s; it starts at 0:00).
2. Render: `npx remotion render src/index.ts KindRedAWS out/kindred-aws-voice.mp4 --props=voiceover-props.json`

## Change things
- Preview and scrub: `npm run studio`
- Re-take screenshots of the live site: `npm run capture -- final` (or `final <shot>`; shots are listed in `scripts/shots.json`)
- After editing captions: `npm run srt` and render again (`npm run render`)

AWS icons: official AWS architecture icons via the `aws-icons` package. Characters: KindRed's own Kin drawings (`src/art/Kin.tsx`, copied from the web app).
