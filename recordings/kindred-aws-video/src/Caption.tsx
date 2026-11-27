// The caption bar from the Graph Hacks video: a dark forest pill at the bottom centre. Long lines are split into
// phrases of up to 8 words; within a phrase, words light up one by one at reading pace (the voice-over follows this).
import { interpolate, useCurrentFrame } from "remotion";
import { C, sans } from "./theme";
import captions from "./captions.json";

export type Cap = { from: number; to: number; text: string };
export const CAPTIONS = captions as Cap[];

const MAX_WORDS = 8;

function phrases(text: string): string[][] {
  const words = text.split(" ");
  const n = Math.ceil(words.length / MAX_WORDS);
  const per = Math.ceil(words.length / n); // even phrases, never a lonely last word
  const out: string[][] = [];
  for (let i = 0; i < words.length; i += per) out.push(words.slice(i, i + per));
  return out;
}

/** Time a caption's phrases by their word count (with a small hold at the end of each phrase). */
export function phraseTimes(c: Cap) {
  const ps = phrases(c.text);
  const total = ps.reduce((a, p) => a + p.length, 0);
  const span = c.to - c.from;
  let t = c.from;
  return ps.map((p) => {
    const d = (span * p.length) / total;
    const r = { words: p, from: t, to: t + d };
    t += d;
    return r;
  });
}

export const Captions: React.FC = () => {
  const f = useCurrentFrame();
  const cap = CAPTIONS.find((c) => f >= c.from && f < c.to);
  if (!cap) return null;
  const ph = phraseTimes(cap).find((p) => f >= p.from && f < p.to) ?? phraseTimes(cap).at(-1)!;
  const local = f - ph.from;
  const dur = ph.to - ph.from;
  const speak = dur * 0.82; // words finish lighting before the phrase ends
  const appear = interpolate(local, [0, 6], [0, 1], { extrapolateRight: "clamp" });
  return (
    <div style={{ position: "absolute", left: 0, right: 0, bottom: 34, display: "flex", justifyContent: "center", pointerEvents: "none" }}>
      <div
        style={{
          background: C.forest, borderRadius: 14, padding: "12px 26px 14px", maxWidth: 1500,
          boxShadow: "0 14px 34px -16px rgba(16,42,36,0.55)", opacity: appear,
          transform: `translateY(${(1 - appear) * 8}px)`,
          fontFamily: sans, fontWeight: 600, fontSize: 40, letterSpacing: -0.4, lineHeight: 1.15, whiteSpace: "nowrap",
        }}
      >
        {ph.words.map((w, i) => {
          const at = (i / ph.words.length) * speak;
          const lit = interpolate(local, [at, at + 5], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp" });
          const color = `rgba(247,246,240,${0.38 + 0.62 * lit})`;
          return (
            <span key={i} style={{ color }}>
              {w}
              {i < ph.words.length - 1 ? " " : ""}
            </span>
          );
        })}
      </div>
    </div>
  );
};
