// The demo: real screenshots of the live site on CloudFront, inside a macOS window. Coordinates are page CSS px
// (pages captured at 1600x900; full-page heights come from public/shots/layout.json, written by scripts/capture.mjs).
// Shots are short and the camera starts moving at once: the narration carries the pace.
import { AbsoluteFill, interpolate, useCurrentFrame } from "remotion";
import { AppWindow, Callout, Cursor, type Cam } from "./AppWindow";
import { C, mono, sans } from "./theme";
import layout from "../public/shots/layout.json";

const URL = "d2m0nien988zxy.cloudfront.net";
const L = layout as Record<string, { pageH: number }>;
const h = (name: string) => L[name]?.pageH ?? 900;

// Callouts sit over the lower right of the window, clear of the caption bar.
const CX = 1210, CY = 690;

export const Pool: React.FC = () => {
  const cam: Cam[] = [{ f: 0, x: 800, y: 450, z: 1 }, { f: 70, x: 860, y: 690, z: 1.2 }];
  return (
    <AppWindow url={`${URL}/pool`} layers={[{ src: "pool", pageH: h("pool"), from: 0 }]} cam={cam} enter={8}>
      <Cursor cam={cam} keys={[{ f: 4, x: 1300, y: 330 }, { f: 60, x: 1170, y: 783 }, { f: 90, x: 1176, y: 788 }]} clicks={[64]} />
      <Callout from={12} x={CX} y={CY} label="KIDNEY + LIVER">11 hospitals · 198 families<br />32 swaps planned this week</Callout>
    </AppWindow>
  );
};

/** Sunita (kidney, eGFR) then Rajesh (liver, MELD): each layer has its own camera on its chart. */
export const Patients: React.FC = () => {
  const cam: Cam[] = [{ f: 0, x: 800, y: 300, z: 1.05 }, { f: 40, x: 800, y: 1250, z: 1.1 }];
  const camR: Cam[] = [{ f: 56, x: 800, y: 260, z: 1.05 }, { f: 100, x: 800, y: 1285, z: 1.1 }];
  return (
    <AppWindow url={`${URL}/patients`} layers={[{ src: "sunita", pageH: h("sunita"), from: 0 }, { src: "rajesh", pageH: h("rajesh"), from: 56, fade: 10, cam: camR }]} cam={cam} enter={6}>
      <Callout from={10} to={58} x={CX} y={CY} label="KIDNEY · SUNITA">eGFR 21 and falling: checked every week</Callout>
      <Callout from={64} x={CX} y={CY} label="LIVER · RAJESH">MELD score 18 and climbing: labs every 30 days</Callout>
    </AppWindow>
  );
};

export const FamilyGraph: React.FC = () => {
  const cam: Cam[] = [{ f: 0, x: 800, y: 450, z: 1 }, { f: 60, x: 540, y: 690, z: 1.3 }];
  return (
    <AppWindow url={`${URL}/families/P-0154`} layers={[{ src: "family", pageH: h("family"), from: 0 }]} cam={cam} enter={6}>
      <Cursor cam={cam} keys={[{ f: 4, x: 900, y: 300 }, { f: 40, x: 300, y: 426 }, { f: 80, x: 452, y: 650 }, { f: 105, x: 454, y: 652 }]} clicks={[84]} />
      <Callout from={14} x={CX} y={CY} label="WHY NOT HER OWN DONOR">Blood group A can't give to B. Tissue types and antibodies are nodes too.</Callout>
    </AppWindow>
  );
};

export const Swaps: React.FC = () => {
  const cam: Cam[] = [{ f: 0, x: 800, y: 450, z: 1 }, { f: 60, x: 720, y: 420, z: 1.22 }];
  return (
    <AppWindow url={`${URL}/swaps`} layers={[{ src: "swaps", pageH: h("swaps"), from: 0 }]} cam={cam} enter={6}>
      <Cursor cam={cam} keys={[{ f: 4, x: 1100, y: 640 }, { f: 50, x: 330, y: 420 }, { f: 90, x: 334, y: 424 }]} clicks={[58]} />
      <Callout from={12} x={CX} y={CY} label="32 SWAPS THIS WEEK">2- and 3-way, kidney and liver. Every 3-way loop keeps a backup ready.</Callout>
    </AppWindow>
  );
};

export const Repair: React.FC = () => {
  const cam: Cam[] = [{ f: 0, x: 800, y: 330, z: 1.12 }, { f: 30, x: 800, y: 330, z: 1.12 }, { f: 90, x: 640, y: 900, z: 1.12 }];
  return (
    <AppWindow url={`${URL}/swaps/S-0076`} layers={[{ src: "swap_detail", pageH: h("swap_detail"), from: 0 }]} cam={cam} enter={6}>
      <Cursor cam={cam} keys={[{ f: 4, x: 1000, y: 260 }, { f: 30, x: 860, y: 296 }, { f: 92, x: 520, y: 1256 }, { f: 105, x: 522, y: 1258 }]} />
      <Callout from={10} to={58} x={CX} y={CY} label="IF A TEST FAILS">KindRed finds a replacement family, and a person approves it</Callout>
      <Callout from={64} x={CX} y={CY} label="NEVER FAILED BEFORE" dark>Failed links are kept in the graph and never proposed again</Callout>
    </AppWindow>
  );
};

/** The agents page filmed live ("Play on its own"): five stills a few seconds apart, cross-fading. */
export const AgentsLive: React.FC = () => {
  const cam: Cam[] = [{ f: 0, x: 720, y: 600, z: 1.42 }, { f: 150, x: 760, y: 600, z: 1.5 }];
  const layers = [1, 2, 3, 4, 5].map((i) => ({ src: `live_${i}`, pageH: 900, from: (i - 1) * 30, fade: 12 }));
  return (
    <AppWindow url={`${URL}/agents`} layers={layers} cam={cam} enter={6}>
      <Cursor cam={cam} keys={[{ f: 4, x: 900, y: 520 }, { f: 50, x: 360, y: 470 }, { f: 100, x: 620, y: 560 }, { f: 150, x: 640, y: 570 }]} />
      <LiveTag />
      <Callout from={14} to={84} x={CX} y={CY} label="10 AGENTS, LIVE">Each box is an agent. A moving line is it acting right now.</Callout>
      <Callout from={90} x={CX} y={CY} label="EVERY STEP IS A NODE" dark>Saved in Amazon DynamoDB: who did what, and why</Callout>
    </AppWindow>
  );
};

const LiveTag: React.FC = () => {
  const f = useCurrentFrame();
  const pulse = 0.5 + 0.5 * Math.sin(f / 4);
  return (
    <div style={{ position: "absolute", left: 1560, top: 92, display: "flex", alignItems: "center", gap: 10, padding: "5px 14px", borderRadius: 999, background: C.forest, color: C.ivory, fontFamily: mono, fontSize: 17, letterSpacing: 2 }}>
      <span style={{ width: 12, height: 12, borderRadius: 6, background: "#5fd38a", boxShadow: `0 0 0 ${4 + pulse * 6}px rgba(95,211,138,${0.35 * (1 - pulse)})` }} />LIVE
    </div>
  );
};

export const Committee: React.FC = () => {
  const cam: Cam[] = [{ f: 0, x: 800, y: 430, z: 1.05 }, { f: 50, x: 780, y: 400, z: 1.22 }];
  return (
    <AppWindow url={`${URL}/committee`} layers={[{ src: "committee", pageH: h("committee"), from: 0 }]} cam={cam} enter={6}>
      <Cursor cam={cam} keys={[{ f: 4, x: 600, y: 300 }, { f: 44, x: 1000, y: 442 }, { f: 75, x: 1004, y: 444 }]} />
      <Callout from={10} x={CX} y={CY} label="COMMITTEE REVIEW">31 of 32 swaps waiting on papers, and exactly which ones</Callout>
    </AppWindow>
  );
};

export const FamilyView: React.FC = () => {
  const cam: Cam[] = [{ f: 0, x: 700, y: 520, z: 1.2 }, { f: 105, x: 680, y: 560, z: 1.32 }];
  return (
    <AppWindow url={`${URL}/case/P-0154`} layers={[{ src: "case_en", pageH: 900, from: 0 }, { src: "case_hi", pageH: 900, from: 52, fade: 10 }]} cam={cam} enter={6}>
      <Cursor cam={cam} keys={[{ f: 4, x: 900, y: 400 }, { f: 40, x: 420, y: 470 }, { f: 105, x: 430, y: 520 }]} />
      <Callout from={12} x={CX} y={CY} label="WHAT THE FAMILY SEES">Only their own case, written from graph facts, in English or Hindi</Callout>
    </AppWindow>
  );
};

export const Ask: React.FC = () => {
  const cam: Cam[] = [{ f: 0, x: 800, y: 450, z: 1 }, { f: 60, x: 660, y: 600, z: 1.2 }];
  return (
    <AppWindow url={`${URL}/ask`} layers={[{ src: "ask", pageH: h("ask"), from: 0 }]} cam={cam} enter={6}>
      <Cursor cam={cam} keys={[{ f: 4, x: 1300, y: 500 }, { f: 30, x: 1000, y: 322 }, { f: 80, x: 272, y: 541 }, { f: 105, x: 276, y: 543 }]} />
      <Callout from={12} x={CX} y={CY} label="ASK KINDRED">Read-only graph tools, and every id in the answer is checked</Callout>
    </AppWindow>
  );
};

export const HowItWorks: React.FC = () => {
  const cam: Cam[] = [{ f: 0, x: 800, y: 380, z: 1.12 }, { f: 50, x: 800, y: 380, z: 1.12 }, { f: 110, x: 760, y: 860, z: 1.0 }];
  return (
    <AppWindow url={`${URL}/graph`} layers={[{ src: "graph", pageH: h("graph"), from: 0 }]} cam={cam} enter={6}>
      <Cursor cam={cam} keys={[{ f: 4, x: 300, y: 330 }, { f: 24, x: 560, y: 330 }, { f: 44, x: 1190, y: 330 }, { f: 100, x: 520, y: 700 }, { f: 135, x: 524, y: 704 }]} />
      <Callout from={14} x={CX} y={CY} label="THE GRAPH MODEL">Five plain sentences, each numbered on the diagram</Callout>
    </AppWindow>
  );
};

export const Impact: React.FC = () => {
  const cam: Cam[] = [{ f: 0, x: 800, y: 450, z: 1 }, { f: 40, x: 800, y: 380, z: 1.17 }];
  return (
    <AppWindow url={`${URL}/impact`} layers={[{ src: "impact", pageH: h("impact"), from: 0 }]} cam={cam} enter={8}>
      <Callout from={30} x={CX} y={CY} label="SIMULATED YEAR">A national kidney pool, 20 runs of 52 weeks · synthetic data</Callout>
    </AppWindow>
  );
};

/** "HOW KINDRED WORKS · n / 10" with progress dashes, and the "live on AWS" pill, above the window. */
export const DemoHeader: React.FC<{ marks: number[] }> = ({ marks }) => {
  const f = useCurrentFrame();
  const n = marks.filter((m) => f >= m).length;
  const op = interpolate(f, [0, 8], [0, 1], { extrapolateRight: "clamp" });
  return (
    <AbsoluteFill style={{ opacity: op }}>
      <div style={{ position: "absolute", left: 156, top: 32, display: "flex", alignItems: "center", gap: 16, fontFamily: mono, fontSize: 17, letterSpacing: 2, color: C.slate }}>
        HOW KINDRED WORKS · {n} / {marks.length}
        <div style={{ display: "flex", gap: 5 }}>
          {marks.map((m, i) => (
            <span key={m} style={{ width: 22, height: 4, borderRadius: 2, background: i < n ? C.forest : C.border }} />
          ))}
        </div>
      </div>
      <div style={{
        position: "absolute", left: "50%", top: 26, transform: "translateX(-50%)", padding: "6px 16px", borderRadius: 999,
        background: C.sage, color: C.forest, fontFamily: sans, fontWeight: 600, fontSize: 18,
      }}>KindRed · live on AWS</div>
    </AbsoluteFill>
  );
};
