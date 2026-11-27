// The opening story, told with animation instead of a presenter. Characters are the app's own Kin family drawings.
import { AbsoluteFill, Img, interpolate, staticFile, useCurrentFrame } from "remotion";
import { Kin, Guide } from "./art/Kin";
import { C, EASE, LAND, mono, sans, serif } from "./theme";

const clamp = { extrapolateLeft: "clamp", extrapolateRight: "clamp" } as const;
const ease = (f: number, a: number, b: number) => EASE(interpolate(f, [a, b], [0, 1], clamp));

/** Fades a beat in and out and gives it a slow push-in, so the stills breathe. */
const Beat: React.FC<{ dur: number; children: React.ReactNode; first?: boolean }> = ({ dur, children, first }) => {
  const f = useCurrentFrame();
  const inn = first ? ease(f, 0, 18) : ease(f, 0, 12);
  const out = 1 - ease(f, dur - 10, dur);
  const push = interpolate(f, [0, dur], [1.18, 1.22]);
  return (
    <AbsoluteFill style={{ opacity: Math.min(inn, out), transform: `scale(${push})`, alignItems: "center", justifyContent: "center" }}>
      {children}
    </AbsoluteFill>
  );
};

const Card: React.FC<{ w: number; h: number; children: React.ReactNode }> = ({ w, h, children }) => (
  <div style={{
    position: "relative", width: w, height: h, borderRadius: 28, background: C.white, border: `1px solid ${C.border}`,
    boxShadow: "0 50px 90px -50px rgba(16,42,36,0.5)",
  }}>{children}</div>
);

const Person: React.FC<{ x: number; y: number; size: number; palette: "peach" | "sky" | "sand" | "lilac" | "mint"; acc: "bow" | "tuft" | "glasses" | "none"; name: string; role: string; bead?: string; pose?: "wave" | "idle" | "cheer" | "think"; appear?: number }> = ({ x, y, size, palette, acc, name, role, bead = "#2C5A4B", pose = "idle", appear = 1 }) => (
  <div style={{ position: "absolute", left: x - Math.max(size, 240) / 2, top: y, width: Math.max(size, 240), display: "flex", flexDirection: "column", alignItems: "center", textAlign: "center", opacity: appear, transform: `translateY(${(1 - appear) * 20}px)` }}>
    <Kin size={size} pose={pose} palette={palette} accessory={acc} thread="bead" bead={bead} />
    <div style={{ fontFamily: sans, fontWeight: 700, fontSize: 26, color: C.ink, marginTop: 6 }}>{name}</div>
    <div style={{ fontFamily: sans, fontWeight: 600, fontSize: 15, letterSpacing: 1.4, color: C.muted, textTransform: "uppercase" }}>{role}</div>
  </div>
);

const Stamp: React.FC<{ text: string; at: number; x: number; y: number; rot?: number; size?: number }> = ({ text, at, x, y, rot = -7, size = 40 }) => {
  const f = useCurrentFrame();
  const t = interpolate(f, [at, at + 10], [0, 1], clamp);
  if (t <= 0) return null;
  const sc = interpolate(LAND(t), [0, 1], [1.9, 1]);
  return (
    <div style={{
      position: "absolute", left: x, top: y, transform: `translate(-50%,-50%) rotate(${rot}deg) scale(${sc})`, opacity: Math.min(1, t * 2),
      border: `4px solid ${C.coral}`, color: C.bad, borderRadius: 10, padding: "6px 20px", fontFamily: sans, fontWeight: 700, fontSize: size,
      letterSpacing: 1.5, background: "rgba(255,255,255,0.88)", whiteSpace: "nowrap",
    }}>✕ {text}</div>
  );
};

/** An arrow drawn along a path from `a` to `b` frames. */
const Arrow: React.FC<{ d: string; a: number; b: number; color?: string; dash?: boolean; width?: number; len?: number; head?: boolean }> = ({ d, a, b, color = C.forestMid, dash, width = 6, len = 900, head = true }) => {
  const f = useCurrentFrame();
  const t = ease(f, a, b);
  return (
    <path d={d} fill="none" stroke={color} strokeWidth={width} strokeLinecap="round"
      strokeDasharray={dash ? "14 14" : `${len}`} strokeDashoffset={dash ? 0 : len * (1 - t)} opacity={dash ? t : 1}
      markerEnd={head && t > 0.92 ? `url(#head-${color.replace("#", "")})` : undefined} />
  );
};

const Heads = () => (
  <defs>
    {[C.forestMid, C.coral, "#b9c4bb"].map((c) => (
      <marker key={c} id={`head-${c.replace("#", "")}`} viewBox="0 0 10 10" refX="6" refY="5" markerWidth="4" markerHeight="4" orient="auto-start-reverse">
        <path d="M0 0 L10 5 L0 10 Z" fill={c} />
      </marker>
    ))}
  </defs>
);

// ---------- beat 1: mother -> child, then "can't donate" (0-210) ----------
export const MotherChild: React.FC = () => {
  const f = useCurrentFrame();
  const broken = ease(f, 92, 102);
  return (
    <Beat dur={165} first>
      <Card w={1000} h={560}>
        <Person x={250} y={70} size={190} palette="peach" acc="bow" name="Mother" role="wants to donate" appear={ease(f, 4, 24)} pose="wave" />
        <Person x={750} y={110} size={150} palette="sky" acc="tuft" name="Her child" role="needs a transplant" appear={ease(f, 14, 34)} />
        <svg width={1000} height={560} style={{ position: "absolute", inset: 0 }}>
          <Heads />
          <g opacity={1 - broken}><Arrow d="M380 190 Q500 120 640 190" a={14} b={36} /></g>
          <g opacity={broken}><Arrow d="M380 190 Q500 120 640 190" a={92} b={93} color={C.coral} dash head={false} /></g>
        </svg>
        {/* both programs: a kidney, or part of a liver */}
        <div style={{ position: "absolute", left: 0, right: 0, top: 250, display: "flex", justifyContent: "center", gap: 14, opacity: (1 - broken) }}>
          {[["Kidney", C.forestMid, 30], ["Part of a liver", "#9a6a2c", 44]].map(([t, col, at]) => {
            const k = interpolate(f, [at as number, (at as number) + 12], [0, 1], clamp);
            return (
              <div key={t as string} style={{ display: "flex", alignItems: "center", gap: 10, padding: "10px 18px", borderRadius: 999, border: `2px solid ${col}`,
                color: col as string, fontFamily: sans, fontWeight: 700, fontSize: 22, background: C.white, opacity: k, transform: `translateY(${(1 - LAND(k)) * 16}px) scale(${0.85 + 0.15 * LAND(k)})` }}>
                <span style={{ width: 12, height: 12, borderRadius: 6, background: col as string }} />{t}
              </div>
            );
          })}
        </div>
        <Stamp text="CAN'T DONATE" at={96} x={510} y={170} />
        {f >= 108 && (
          <div style={{
            position: "absolute", left: 120, right: 120, bottom: 46, height: 62, borderRadius: 31, background: C.badSoft,
            display: "flex", alignItems: "center", gap: 12, padding: "0 28px", fontFamily: sans, fontWeight: 600, fontSize: 26, color: C.bad,
            opacity: ease(f, 108, 120), transform: `translateY(${(1 - ease(f, 108, 120)) * 12}px)`,
          }}>✕ Blood types don't match (A → O)</div>
        )}
      </Card>
    </Beat>
  );
};

// ---------- beat 2: one in three (0-90) ----------
export const OneInThree: React.FC = () => {
  const f = useCurrentFrame();
  return (
    <Beat dur={90}>
      <Card w={1000} h={500}>
        <div style={{ position: "absolute", left: 70, top: 60, fontFamily: serif, fontSize: 190, lineHeight: 1, color: C.amber, letterSpacing: -6 }}>
          <span style={{ opacity: ease(f, 6, 18) }}>1</span>
          <span style={{ fontSize: 90, color: C.ink, margin: "0 20px", opacity: ease(f, 12, 24) }}>in</span>
          <span style={{ opacity: ease(f, 18, 30) }}>3</span>
        </div>
        <div style={{ position: "absolute", left: 76, top: 290, width: 420, fontFamily: sans, fontWeight: 600, fontSize: 30, lineHeight: 1.3, color: C.ink, opacity: ease(f, 26, 40) }}>
          willing family donors in India are ruled out
          <div style={{ fontFamily: mono, fontSize: 19, color: C.muted, fontWeight: 400, marginTop: 14, letterSpacing: 0.5 }}>mostly by blood group alone</div>
        </div>
        {[0, 1, 2].map((i) => {
          const out = i === 2 ? ease(f, 44, 58) : 0;
          return (
            <div key={i} style={{ position: "absolute", left: 560 + i * 140, top: 150, opacity: ease(f, 10 + i * 6, 26 + i * 6) * (1 - out * 0.6), filter: `grayscale(${out})` }}>
              <Kin size={110} pose="idle" palette={(["peach", "sand", "lilac"] as const)[i]} accessory={(["bow", "glasses", "bow"] as const)[i]} thread="bead" bead={["#2C5A4B", "#D99A35", "#E07A6E"][i]} />
              {i === 2 && out > 0 && <div style={{ position: "absolute", left: 18, top: 40, fontSize: 80, color: C.coral, fontWeight: 700, opacity: out, fontFamily: sans }}>✕</div>}
            </div>
          );
        })}
      </Card>
    </Beat>
  );
};

// ---------- beat 3: a swap between two families (0-90) ----------
export const TwoFamilySwap: React.FC = () => {
  const f = useCurrentFrame();
  return (
    <Beat dur={75}>
      <Card w={1200} h={560}>
        <div style={{ position: "absolute", left: 0, right: 0, top: 26, textAlign: "center", fontFamily: mono, fontSize: 19, letterSpacing: 2, color: C.forestMid, opacity: ease(f, 4, 16) }}>A SWAP · EACH DONOR GIVES TO THE OTHER FAMILY'S PATIENT</div>
        <Person x={170} y={110} size={140} palette="peach" acc="bow" name="Mother" role="donor · blood A" bead="#2C5A4B" appear={ease(f, 2, 16)} />
        <Person x={380} y={140} size={110} palette="sky" acc="tuft" name="Her child" role="patient · blood O" bead="#2C5A4B" appear={ease(f, 6, 20)} />
        <Person x={820} y={110} size={140} palette="sand" acc="glasses" name="A stranger" role="donor · blood O" bead="#D99A35" appear={ease(f, 8, 22)} />
        <Person x={1030} y={140} size={110} palette="lilac" acc="bow" name="Their patient" role="patient · blood A" bead="#D99A35" appear={ease(f, 12, 26)} />
        <svg width={1200} height={560} style={{ position: "absolute", inset: 0 }}>
          <Heads />
          <Arrow d="M220 100 Q610 -20 990 130" a={14} b={36} len={1000} />
          <Arrow d="M790 360 Q610 470 400 330" a={26} b={48} len={700} />
        </svg>
      </Card>
    </Beat>
  );
};

// ---------- beat 4: three families, one failed test breaks the chain (0-90) ----------
export const ChainBreaks: React.FC = () => {
  const f = useCurrentFrame();
  const fail = ease(f, 30, 38);
  const P = [{ x: 500, y: 90 }, { x: 830, y: 420 }, { x: 170, y: 420 }];
  const pal = [["peach", "bow", "#2C5A4B"], ["sand", "glasses", "#D99A35"], ["lilac", "bow", "#E07A6E"]] as const;
  return (
    <Beat dur={75}>
      <Card w={1000} h={600}>
        <svg width={1000} height={600} style={{ position: "absolute", inset: 0 }}>
          <Heads />
          <Arrow d="M570 170 Q760 230 800 360" a={6} b={26} len={400} color={fail > 0.5 ? "#b9c4bb" : C.forestMid} />
          <Arrow d="M240 470 Q500 560 760 470" a={18} b={38} len={600} color={fail > 0.5 ? "#b9c4bb" : C.forestMid} />
          <g opacity={1 - fail}><Arrow d="M200 360 Q240 220 430 160" a={28} b={46} len={400} /></g>
          <g opacity={fail}><Arrow d="M200 360 Q240 220 430 160" a={0} b={1} color={C.coral} dash head={false} /></g>
        </svg>
        {P.map((p, i) => (
          <div key={i} style={{ position: "absolute", left: p.x - 60, top: p.y - 70, opacity: ease(f, i * 4, 14 + i * 4) }}>
            <Kin size={120} pose="idle" palette={pal[i][0]} accessory={pal[i][1]} thread="bead" bead={pal[i][2]} />
          </div>
        ))}
        <Stamp text="LAB TEST FAILED" at={34} x={300} y={250} rot={-14} size={30} />
        <div style={{ position: "absolute", left: 0, right: 0, bottom: 34, textAlign: "center", fontFamily: sans, fontWeight: 600, fontSize: 24, color: C.bad, opacity: ease(f, 44, 54) }}>
          …and today, the whole swap starts over
        </div>
      </Card>
    </Beat>
  );
};

// ---------- beat 5: the title (0-150) ----------
const CHIPS = ["Agents on one shared graph", "Kidney and liver swaps", "Track every patient", "Repair broken swaps"];
export const Title: React.FC = () => {
  const f = useCurrentFrame();
  const logo = ease(f, 0, 20);
  const aws = interpolate(f, [48, 58], [0, 1], clamp);
  return (
    <Beat dur={90}>
      <div style={{ display: "flex", flexDirection: "column", alignItems: "center" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 26, opacity: logo, transform: `translateY(${(1 - logo) * 16}px)` }}>
          <Guide size={150} pose="wave" />
          <div style={{ fontFamily: sans, fontWeight: 700, fontSize: 150, letterSpacing: -5 }}>
            <span style={{ color: C.forest }}>Kind</span><span style={{ color: "#B4564C" }}>Red</span>
          </div>
        </div>
        <div style={{ display: "flex", gap: 14, marginTop: 44 }}>
          {CHIPS.map((c, i) => {
            const t = interpolate(f, [12 + i * 7, 22 + i * 7], [0, 1], clamp);
            return (
              <div key={c} style={{
                display: "flex", alignItems: "center", gap: 10, padding: "12px 20px", borderRadius: 999, background: C.white, border: `1px solid ${C.border}`,
                fontFamily: sans, fontWeight: 600, fontSize: 24, color: C.ink, opacity: t, transform: `translateY(${(1 - LAND(t)) * 14}px)`,
              }}>
                <span style={{ width: 24, height: 24, borderRadius: 12, background: C.forestMid, color: C.white, display: "grid", placeItems: "center", fontSize: 15 }}>✓</span>{c}
              </div>
            );
          })}
        </div>
        <div style={{
          marginTop: 30, display: "flex", alignItems: "center", gap: 18, padding: "14px 28px 14px 22px", borderRadius: 999, background: C.forest,
          opacity: aws, transform: `scale(${0.9 + 0.1 * LAND(aws)})`, fontFamily: sans, fontWeight: 700, fontSize: 30, color: C.ivory,
        }}>
          {["AmazonCloudFront", "AWSLambda", "AmazonDynamoDB"].map((n) => (
            <Img key={n} src={staticFile(`aws/${n}.svg`)} style={{ width: 44, height: 44, borderRadius: 8 }} />
          ))}
          Live on AWS
        </div>
      </div>
    </Beat>
  );
};
