// Writes out/kindred-aws.srt from src/captions.json (30 fps), so the voice-over can be recorded to the same timings.
import fs from "node:fs";
const caps = JSON.parse(fs.readFileSync("src/captions.json", "utf8"));
const ts = (f) => {
  const ms = Math.round((f / 30) * 1000);
  const p = (n, w = 2) => String(n).padStart(w, "0");
  return `${p(Math.floor(ms / 3600000))}:${p(Math.floor(ms / 60000) % 60)}:${p(Math.floor(ms / 1000) % 60)},${p(ms % 1000, 3)}`;
};
const srt = caps.map((c, i) => `${i + 1}\n${ts(c.from)} --> ${ts(c.to)}\n${c.text}\n`).join("\n");
fs.mkdirSync("out", { recursive: true });
fs.writeFileSync("out/kindred-aws.srt", srt);
console.log(`out/kindred-aws.srt: ${caps.length} captions, ends at ${ts(caps.at(-1).to)}`);
