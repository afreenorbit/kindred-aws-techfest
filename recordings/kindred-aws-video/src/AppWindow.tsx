// The live app inside a macOS window, as in the Graph Hacks video: traffic lights, an address bar with the real
// CloudFront URL, a 2.5D camera over a 2x full-page screenshot, a macOS pointer, and white callout cards.
import { AbsoluteFill, Img, interpolate, staticFile, useCurrentFrame } from "remotion";
import { C, EASE, LAND, mono, sans } from "./theme";

// Window geometry on the 1920x1080 frame. Pages were captured at 1600x900 CSS px (2x textures).
export const VIEW_W = 1600, VIEW_H = 900;
export const S = 0.9; // CSS px -> frame px inside the window
const BAR = 44;
export const WIN = { x: (1920 - VIEW_W * S) / 2, y: 84, w: VIEW_W * S, h: VIEW_H * S + BAR };

/** Camera key: the page point (x, y) in CSS px shown at the window centre, at zoom z (1 = page fills the window). */
export type Cam = { f: number; x: number; y: number; z: number };

const lerp = (a: number, b: number, t: number) => a + (b - a) * t;
export function camAt(keys: Cam[], f: number): Omit<Cam, "f"> {
  if (f <= keys[0].f) return keys[0];
  for (let i = 0; i < keys.length - 1; i++) {
    const a = keys[i], b = keys[i + 1];
    if (f <= b.f) {
      const t = EASE(interpolate(f, [a.f, b.f], [0, 1]));
      return { x: lerp(a.x, b.x, t), y: lerp(a.y, b.y, t), z: lerp(a.z, b.z, t) };
    }
  }
  return keys[keys.length - 1];
}

/** Page CSS point -> frame px, for the current camera. */
export function toFrame(cam: Omit<Cam, "f">, px: number, py: number) {
  return {
    x: WIN.x + (VIEW_W / 2 + (px - cam.x) * cam.z) * S,
    y: WIN.y + BAR + (VIEW_H / 2 + (py - cam.y) * cam.z) * S,
  };
}

/** One screenshot layer under the camera. */
const Page: React.FC<{ src: string; pageH: number; cam: Omit<Cam, "f">; opacity?: number }> = ({ src, pageH, cam, opacity = 1 }) => (
  <div
    style={{
      position: "absolute", left: 0, top: 0, width: VIEW_W, height: pageH, opacity,
      transformOrigin: "0 0",
      transform: `translate(${VIEW_W / 2 - cam.x * cam.z}px, ${VIEW_H / 2 - cam.y * cam.z}px) scale(${cam.z})`,
    }}
  >
    <Img src={staticFile(`shots/${src}.png`)} style={{ width: VIEW_W, height: pageH, display: "block" }} />
  </div>
);

export type Layer = { src: string; pageH: number; from: number; fade?: number; cam?: Cam[] };

export const AppWindow: React.FC<{
  url: string;
  layers: Layer[]; // later layers cross-fade in over earlier ones from `from` (a page change after a click)
  cam: Cam[];
  enter?: number; // frames for the window to settle in
  children?: React.ReactNode; // overlays in frame px (cursor, callouts)
}> = ({ url, layers, cam, enter = 14, children }) => {
  const f = useCurrentFrame();
  const c = camAt(cam, f);
  const t = EASE(interpolate(f, [0, enter], [0, 1], { extrapolateRight: "clamp" }));
  return (
    <AbsoluteFill>
      <div
        style={{
          position: "absolute", left: WIN.x, top: WIN.y, width: WIN.w, height: WIN.h,
          borderRadius: 14, overflow: "hidden", background: C.white,
          border: `1px solid ${C.border}`,
          boxShadow: "0 40px 80px -40px rgba(16,42,36,0.45), 0 12px 28px -18px rgba(16,42,36,0.35)",
          opacity: t, transform: `translateY(${(1 - t) * 24}px) scale(${0.985 + 0.015 * t})`,
        }}
      >
        {/* title bar */}
        <div style={{ height: BAR, background: "#f3f2ec", borderBottom: `1px solid ${C.border}`, display: "flex", alignItems: "center", padding: "0 16px", gap: 8 }}>
          {["#ff5f57", "#febc2e", "#28c840"].map((col) => (
            <span key={col} style={{ width: 13, height: 13, borderRadius: 7, background: col, display: "inline-block" }} />
          ))}
          <div style={{ marginLeft: 18, fontFamily: sans, fontWeight: 600, fontSize: 15, color: C.ink }}>KindRed</div>
          <div
            style={{
              marginLeft: 18, flex: 1, maxWidth: 760, height: 28, borderRadius: 8, background: C.white, border: `1px solid ${C.border}`,
              display: "flex", alignItems: "center", gap: 8, padding: "0 12px", fontFamily: mono, fontSize: 14, color: C.muted,
            }}
          >
            <svg width="12" height="14" viewBox="0 0 12 14"><rect x="1" y="6" width="10" height="7.5" rx="1.6" fill={C.muted} /><path d="M3.3 6V4.3a2.7 2.7 0 0 1 5.4 0V6" stroke={C.muted} strokeWidth="1.6" fill="none" /></svg>
            {url}
          </div>
        </div>
        {/* content */}
        <div style={{ position: "relative", width: VIEW_W, height: VIEW_H, transform: `scale(${S})`, transformOrigin: "0 0", overflow: "hidden", background: C.ivory }}>
          {layers.map((l, i) => {
            const op = i === 0 ? 1 : interpolate(f, [l.from, l.from + (l.fade ?? 12)], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp" });
            if (op <= 0) return null;
            return <Page key={l.src} src={l.src} pageH={l.pageH} cam={l.cam ? camAt(l.cam, f) : c} opacity={op} />;
          })}
        </div>
      </div>
      {children}
    </AbsoluteFill>
  );
};

/** macOS arrow pointer. Keys are page CSS points (they follow the camera); `click` frames get a press and a ripple. */
export type Pt = { f: number; x: number; y: number };
export const Cursor: React.FC<{ keys: Pt[]; cam: Cam[]; clicks?: number[]; show?: [number, number] }> = ({ keys, cam, clicks = [], show }) => {
  const f = useCurrentFrame();
  if (show && (f < show[0] || f > show[1])) return null;
  let p = { x: keys[0].x, y: keys[0].y };
  if (f >= keys[keys.length - 1].f) p = keys[keys.length - 1];
  else
    for (let i = 0; i < keys.length - 1; i++) {
      const a = keys[i], b = keys[i + 1];
      if (f >= a.f && f <= b.f) {
        const t = EASE(interpolate(f, [a.f, b.f], [0, 1]));
        p = { x: lerp(a.x, b.x, t), y: lerp(a.y, b.y, t) };
        break;
      }
    }
  const pos = toFrame(camAt(cam, f), p.x, p.y);
  const press = clicks.reduce((m, c) => Math.max(m, interpolate(f, [c - 3, c, c + 5], [0, 1, 0], { extrapolateLeft: "clamp", extrapolateRight: "clamp" })), 0);
  const fadeIn = show ? interpolate(f, [show[0], show[0] + 8], [0, 1], { extrapolateRight: "clamp" }) : 1;
  return (
    <>
      {clicks.map((c) => {
        const r = interpolate(f, [c, c + 18], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp" });
        if (f < c || r >= 1) return null;
        return (
          <div key={c} style={{
            position: "absolute", left: pos.x - 26, top: pos.y - 26, width: 52, height: 52, borderRadius: 26,
            border: `3px solid ${C.forestMid}`, opacity: (1 - r) * 0.7, transform: `scale(${0.4 + r})`,
          }} />
        );
      })}
      <svg width="30" height="40" viewBox="0 0 30 40" style={{ position: "absolute", left: pos.x - 3, top: pos.y - 2, opacity: fadeIn, transform: `scale(${1 - press * 0.12})`, transformOrigin: "3px 2px", filter: "drop-shadow(0 3px 4px rgba(0,0,0,0.3))" }}>
        <path d="M3 2 L3 30 L10 23.5 L14.6 34 L19.4 32 L14.9 21.8 L24 21.8 Z" fill="#111" stroke="#fff" strokeWidth="2.2" strokeLinejoin="round" />
      </svg>
    </>
  );
};

/** A callout card: green uppercase label + one or two lines, rising in from `from`. Positioned in frame px. */
export const Callout: React.FC<{ from: number; to?: number; x: number; y: number; label: string; children: React.ReactNode; w?: number; dark?: boolean }> = ({ from, to = 1e9, x, y, label, children, w = 420, dark }) => {
  const f = useCurrentFrame();
  const t = interpolate(f, [from, from + 14], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp" });
  const out = interpolate(f, [to - 10, to], [1, 0], { extrapolateLeft: "clamp", extrapolateRight: "clamp" });
  if (t <= 0 || out <= 0) return null;
  const e = LAND(t);
  return (
    <div style={{
      position: "absolute", left: x, top: y, width: w, padding: "16px 20px 18px", borderRadius: 14,
      background: dark ? C.forest : C.white, border: dark ? "none" : `1px solid ${C.border}`,
      boxShadow: "0 24px 48px -22px rgba(16,42,36,0.45)", opacity: Math.min(t * 1.5, 1) * out,
      transform: `translateY(${(1 - e) * 18}px) scale(${0.96 + 0.04 * e})`, transformOrigin: "left bottom",
      fontFamily: sans,
    }}>
      <div style={{ fontFamily: mono, fontSize: 14, letterSpacing: 1.6, fontWeight: 500, color: dark ? C.mint : C.forestMid, marginBottom: 6 }}>{label}</div>
      <div style={{ fontSize: 22, lineHeight: 1.3, fontWeight: 500, color: dark ? C.ivory : C.ink }}>{children}</div>
    </div>
  );
};
