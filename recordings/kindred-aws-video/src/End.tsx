// The end card: Kin waves, the wordmark lands, then the tagline, the live link, the code and the team.
import { AbsoluteFill, interpolate, useCurrentFrame } from "remotion";
import { Guide } from "./art/Kin";
import { C, EASE, LAND, mono, sans, serif } from "./theme";

const clamp = { extrapolateLeft: "clamp", extrapolateRight: "clamp" } as const;

export const End: React.FC = () => {
  const f = useCurrentFrame();
  const logo = interpolate(f, [0, 18], [0, 1], clamp);
  const line = (a: number) => EASE(interpolate(f, [a, a + 14], [0, 1], clamp));
  const row = (a: number): React.CSSProperties => ({ opacity: line(a), transform: `translateY(${(1 - line(a)) * 12}px)` });
  return (
    <AbsoluteFill style={{ alignItems: "center", justifyContent: "center", paddingBottom: 90 }}>
      <div style={{ display: "flex", alignItems: "center", gap: 24, opacity: Math.min(1, logo * 1.5), transform: `scale(${interpolate(LAND(logo), [0, 1], [0.85, 1])})` }}>
        <Guide size={130} pose={f > 20 ? "cheer" : "wave"} />
        <div style={{ fontFamily: sans, fontWeight: 700, fontSize: 128, letterSpacing: -4 }}>
          <span style={{ color: C.forest }}>Kind</span><span style={{ color: "#B4564C" }}>Red</span>
        </div>
      </div>
      <div style={{ fontFamily: serif, fontSize: 50, color: C.ink, marginTop: 18, ...row(12) }}>When a donor can't match, there's still a way.</div>
      <div style={{ marginTop: 40, display: "flex", flexDirection: "column", alignItems: "center", gap: 12, fontFamily: sans, fontSize: 28, color: C.slate }}>
        <div style={row(24)}>Live: <b style={{ color: C.forest }}>d2m0nien988zxy.cloudfront.net</b></div>
        <div style={row(30)}>Code: <b style={{ color: C.forest }}>github.com/abhishiv17/Graph-hacks</b></div>
        <div style={row(36)}>Team KindRed: <b style={{ color: C.forest }}>Abhishek M S · Afreen Hossain · Akshay R</b></div>
        <div style={{ ...row(42), fontFamily: mono, fontSize: 17, letterSpacing: 1.5, color: C.muted, marginTop: 10 }}>
          BUILT FOR GRAPH HACKS 2026 · RUNS ON AWS · KIDNEY AND LIVER
        </div>
        <div style={{ ...row(46), fontSize: 18, color: C.muted }}>Synthetic demo data. Decision support, not a clinical tool.</div>
      </div>
    </AbsoluteFill>
  );
};
