// KindRed's own design tokens (web/app/globals.css) and fonts (web/app/layout.tsx), so the video looks like the app.
import { loadFont as loadSerif } from "@remotion/google-fonts/Newsreader";
import { loadFont as loadSans } from "@remotion/google-fonts/InstrumentSans";
import { loadFont as loadMono } from "@remotion/google-fonts/GeistMono";
import { Easing } from "remotion";

export const serif = loadSerif("normal", { weights: ["400", "500"], subsets: ["latin"] }).fontFamily;
export const sans = loadSans("normal", { weights: ["400", "500", "600", "700"], subsets: ["latin"] }).fontFamily;
export const mono = loadMono("normal", { weights: ["400", "500"], subsets: ["latin"] }).fontFamily;

export const C = {
  ivory: "#f7f6f0",
  forest: "#183b32",
  forestDeep: "#102a24",
  forestMid: "#2c5a4b",
  sage: "#dce9de",
  sagePale: "#edf3ec",
  mint: "#a6d8b5",
  white: "#ffffff",
  slate: "#34433d",
  ink: "#1f2c27",
  muted: "#66736b",
  border: "#dde4dc",
  amber: "#d99a35",
  coral: "#c96e64",
  bad: "#9e4238",
  badSoft: "#f8e6e3",
  red: "#c0504a", // the "Red" in the KindRed wordmark
};

export const FPS = 30;
export const s = (sec: number) => Math.round(sec * FPS);

// "Calm care" motion: symmetric, unhurried, no bounce except where something lands (a stamp, a tick).
export const EASE = Easing.bezier(0.33, 0, 0.15, 1);
export const EASE_IN_OUT = Easing.bezier(0.45, 0, 0.55, 1);
export const LAND = Easing.bezier(0.34, 1.4, 0.64, 1);
