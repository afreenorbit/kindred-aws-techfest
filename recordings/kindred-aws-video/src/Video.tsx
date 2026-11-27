// The whole film. SHOTS is the one timeline everything else (captions, header marks) lines up with.
import { AbsoluteFill, Audio, Sequence, staticFile } from "remotion";
import { Captions } from "./Caption";
import { Aws } from "./Aws";
import { AgentsLive, Ask, Committee, DemoHeader, FamilyGraph, FamilyView, HowItWorks, Impact, Patients, Pool, Repair, Swaps } from "./Demo";
import { End } from "./End";
import { ChainBreaks, MotherChild, OneInThree, Title, TwoFamilySwap } from "./Intro";
import { C } from "./theme";

export const SHOTS = [
  { id: "motherChild", from: 0, dur: 165, C: MotherChild },
  { id: "oneInThree", from: 165, dur: 90, C: OneInThree },
  { id: "swap", from: 255, dur: 75, C: TwoFamilySwap },
  { id: "chain", from: 330, dur: 75, C: ChainBreaks },
  { id: "title", from: 405, dur: 90, C: Title },
  { id: "pool", from: 495, dur: 90, C: Pool },
  { id: "patients", from: 585, dur: 120, C: Patients },
  { id: "family", from: 705, dur: 105, C: FamilyGraph },
  { id: "swaps", from: 810, dur: 90, C: Swaps },
  { id: "repair", from: 900, dur: 105, C: Repair },
  { id: "agents", from: 1005, dur: 150, C: AgentsLive },
  { id: "committee", from: 1155, dur: 75, C: Committee },
  { id: "familyView", from: 1230, dur: 105, C: FamilyView },
  { id: "ask", from: 1335, dur: 105, C: Ask },
  { id: "howItWorks", from: 1440, dur: 135, C: HowItWorks },
  { id: "aws", from: 1575, dur: 285, C: Aws },
  { id: "impact", from: 1860, dur: 120, C: Impact },
  { id: "end", from: 1980, dur: 105, C: End },
] as const;

export const TOTAL = 2085; // 69.5 s at 30 fps
const DEMO_FROM = 495, DEMO_TO = 1575;
const MARKS = SHOTS.filter((s) => s.from >= DEMO_FROM && s.from < DEMO_TO).map((s) => s.from - DEMO_FROM);

export type VideoProps = { voiceover: string; voiceoverVolume: number };

export const Video: React.FC<VideoProps> = ({ voiceover, voiceoverVolume }) => (
  <AbsoluteFill style={{ background: C.ivory }}>
    {SHOTS.map(({ id, from, dur, C: Shot }) => (
      <Sequence key={id} from={from} durationInFrames={dur} name={id}>
        <Shot />
      </Sequence>
    ))}
    <Sequence from={DEMO_FROM} durationInFrames={DEMO_TO - DEMO_FROM} name="header">
      <DemoHeader marks={MARKS} />
    </Sequence>
    <Captions />
    {/* Voice-over slot: put the file in public/ and pass its name, e.g. --props='{"voiceover":"voiceover.mp3"}'. */}
    {voiceover ? <Audio src={staticFile(voiceover)} volume={voiceoverVolume} /> : null}
  </AbsoluteFill>
);
