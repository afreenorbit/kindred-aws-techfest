// How KindRed runs on AWS: the services build up in step with the captions, connections draw themselves and data
// pulses travel along them. Icons are the official AWS architecture icons (aws-icons package).
import { AbsoluteFill, Img, interpolate, staticFile, useCurrentFrame } from "remotion";
import { Guide } from "./art/Kin";
import { C, EASE, LAND, mono, sans, serif } from "./theme";

const clamp = { extrapolateLeft: "clamp", extrapolateRight: "clamp" } as const;

type Node = { id: string; x: number; y: number; at: number; icon?: string; name: string; role: string; small?: boolean };
const NODES: Node[] = [
  { id: "users", x: 200, y: 430, at: 0, name: "Families & teams", role: "any browser" },
  { id: "cf", x: 545, y: 430, at: 8, icon: "AmazonCloudFront", name: "CloudFront", role: "HTTPS + CDN" },
  { id: "s3", x: 905, y: 250, at: 26, icon: "AmazonSimpleStorageService", name: "Amazon S3", role: "the web app" },
  { id: "lambda", x: 905, y: 580, at: 46, icon: "AWSLambda", name: "AWS Lambda", role: "API + 10 agents" },
  { id: "ddb", x: 1290, y: 580, at: 136, icon: "AmazonDynamoDB", name: "DynamoDB", role: "the graph" },
  { id: "eb", x: 545, y: 770, at: 160, icon: "AmazonEventBridge", name: "EventBridge", role: "every minute" },
  { id: "polly", x: 1290, y: 250, at: 190, icon: "AmazonPolly", name: "Amazon Polly", role: "reads aloud" },
  { id: "tr", x: 1660, y: 250, at: 204, icon: "AmazonTranslate", name: "Translate", role: "Indian languages" },
];
const N = Object.fromEntries(NODES.map((n) => [n.id, n]));

type Edge = { a: string; b: string; from: number; label?: string };
const EDGES: Edge[] = [
  { a: "users", b: "cf", from: 12 },
  { a: "cf", b: "s3", from: 30, label: "/*" },
  { a: "cf", b: "lambda", from: 50, label: "/api/*" },
  { a: "lambda", b: "ddb", from: 142, label: "reads · writes" },
  { a: "eb", b: "lambda", from: 166, label: "wake the agents" },
  { a: "lambda", b: "polly", from: 196 },
  { a: "polly", b: "tr", from: 210 },
];
const DRAW = 18;

// Card edge point toward another node, so lines start and end at the card border, not the centre.
const W = 250, Hh = 150;
function border(n: Node, toward: Node) {
  const dx = toward.x - n.x, dy = toward.y - n.y;
  const sx = Math.abs(dx) / (W / 2 + 8), sy = Math.abs(dy) / (Hh / 2 + 8);
  const k = 1 / Math.max(sx, sy, 1e-6);
  return { x: n.x + dx * k, y: n.y + dy * k };
}

const NodeCard: React.FC<{ n: Node; glow: number }> = ({ n, glow }) => {
  const f = useCurrentFrame();
  const t = interpolate(f, [n.at, n.at + 16], [0, 1], clamp);
  if (t <= 0) return null;
  const sc = interpolate(LAND(t), [0, 1], [0.6, 1]);
  const ring = interpolate(f, [n.at + 4, n.at + 28], [0, 1], clamp);
  const w = n.small ? 230 : W;
  return (
    <div style={{ position: "absolute", left: n.x - w / 2, top: n.y - Hh / 2, width: w, height: Hh }}>
      {ring > 0 && ring < 1 && (
        <div style={{ position: "absolute", inset: -6, borderRadius: 24, border: `3px solid ${C.mint}`, opacity: 1 - ring, transform: `scale(${1 + ring * 0.18})` }} />
      )}
      <div style={{
        position: "absolute", inset: 0, borderRadius: 20, background: C.white, opacity: Math.min(1, t * 1.6), transform: `scale(${sc})`,
        border: `1.5px solid ${glow > 0 ? C.forestMid : C.border}`,
        boxShadow: `0 26px 50px -30px rgba(16,42,36,0.55), 0 0 0 ${glow * 6}px rgba(166,216,181,${0.55 * glow})`,
        display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", gap: 6, fontFamily: sans,
      }}>
        {n.icon ? (
          <Img src={staticFile(`aws/${n.icon}.svg`)} style={{ width: n.small ? 52 : 62, height: n.small ? 52 : 62, borderRadius: 10 }} />
        ) : (
          <div style={{ height: 62, display: "flex", alignItems: "flex-end" }}><Guide size={50} pose="wave" /></div>
        )}
        <div style={{ fontWeight: 700, fontSize: n.small ? 21 : 24, color: C.ink, letterSpacing: -0.3 }}>{n.name}</div>
        <div style={{ fontFamily: mono, fontSize: 14, color: C.muted, letterSpacing: 0.4 }}>{n.role}</div>
      </div>
    </div>
  );
};

export const Aws: React.FC = () => {
  const f = useCurrentFrame();
  // A slow push-in while the stack builds, then a pull back when the cost lands.
  const z = interpolate(f, [0, 285], [0.97, 1.03], { ...clamp, easing: EASE });
  const title = EASE(interpolate(f, [0, 16], [0, 1], clamp));
  // Which services the caption is talking about right now.
  const glowIds = f < 135 ? ["cf", "s3", "lambda"] : ["ddb", "eb", "polly", "tr"];
  const out = interpolate(f, [276, 285], [1, 0], clamp);
  return (
    <AbsoluteFill style={{ opacity: Math.min(title, out) }}>
      {/* faint dot grid */}
      <AbsoluteFill style={{ backgroundImage: `radial-gradient(${C.border} 1.6px, transparent 1.6px)`, backgroundSize: "34px 34px", opacity: 0.7 }} />
      <div style={{ position: "absolute", left: 0, right: 0, top: 46, textAlign: "center", transform: `translateY(${(1 - title) * 14}px)` }}>
        <div style={{ fontFamily: serif, fontSize: 60, color: C.forest, letterSpacing: -1.2 }}>One serverless stack on AWS</div>
        <div style={{ fontFamily: mono, fontSize: 17, letterSpacing: 2, color: C.muted, marginTop: 4 }}>AP-SOUTH-1 · MUMBAI · FULLY SERVERLESS</div>
      </div>
      <AbsoluteFill style={{ transform: `scale(${z})`, transformOrigin: "960px 520px" }}>
        <svg width={1920} height={1080} style={{ position: "absolute", inset: 0 }}>
          <defs>
            <marker id="aw" viewBox="0 0 10 10" refX="7" refY="5" markerWidth="5" markerHeight="5" orient="auto"><path d="M0 0 L10 5 L0 10 Z" fill={C.forestMid} /></marker>
          </defs>
          {EDGES.map((e) => {
            const A = border(N[e.a], N[e.b]), B = border(N[e.b], N[e.a]);
            const len = Math.hypot(B.x - A.x, B.y - A.y);
            const t = EASE(interpolate(f, [e.from, e.from + DRAW], [0, 1], clamp));
            if (t <= 0) return null;
            const pulses = f > e.from + DRAW ? [0, 0.5].map((o) => ((f - e.from - DRAW) / 40 + o) % 1) : [];
            return (
              <g key={e.a + e.b}>
                <line x1={A.x} y1={A.y} x2={A.x + (B.x - A.x) * t} y2={A.y + (B.y - A.y) * t} stroke={C.forestMid} strokeWidth={3.5} strokeLinecap="round" markerEnd={t > 0.95 ? "url(#aw)" : undefined} />
                {pulses.map((p, i) => (
                  <circle key={i} cx={A.x + (B.x - A.x) * p} cy={A.y + (B.y - A.y) * p} r={7} fill={C.mint} stroke={C.forestMid} strokeWidth={2} opacity={Math.sin(p * Math.PI)} />
                ))}
                {e.label && t > 0.6 && (
                  <text x={(A.x + B.x) / 2 + (Math.abs(B.y - A.y) > 40 ? (B.x > A.x ? -22 : 22) : 0)} y={(A.y + B.y) / 2 - (Math.abs(B.y - A.y) > 40 ? -6 : 16)} fontFamily={mono} fontSize={16} fill={C.forestMid}
                    textAnchor={Math.abs(B.y - A.y) > 40 ? (B.x > A.x ? "end" : "start") : "middle"} opacity={interpolate(t, [0.6, 1], [0, 1])}>{e.label}</text>
                )}
                {len > 0 ? null : null}
              </g>
            );
          })}
        </svg>
        {NODES.map((n) => (
          <NodeCard key={n.id} n={n} glow={glowIds.includes(n.id) && f > n.at + 16 ? 1 : 0} />
        ))}
      </AbsoluteFill>
    </AbsoluteFill>
  );
};
