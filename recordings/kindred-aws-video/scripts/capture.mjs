// Captures the live KindRed site (on AWS) as sharp 2x screenshots for the video.
// Usage: node scripts/capture.mjs [survey|final]
//   survey: one viewport shot of every candidate page (to choose shots)
//   final:  the shots the video uses, plus element cut-outs and layout.json
// Read-only: it only opens pages and asks Ask KindRed one question; it never changes the shared demo.
import { chromium } from "playwright";
import fs from "node:fs";
import path from "node:path";

const BASE = "https://d2m0nien988zxy.cloudfront.net";
const OUT = path.resolve("public/shots");
const W = 1600, H = 900; // the app window inside the 1920x1080 frame
const mode = process.argv[2] || "survey";
fs.mkdirSync(OUT, { recursive: true });

const browser = await chromium.launch();
const ctx = await browser.newContext({ viewport: { width: W, height: H }, deviceScaleFactor: 2, reducedMotion: "no-preference" });
const page = await ctx.newPage();

async function open(route, settle = 2500) {
  await page.goto(BASE + route, { waitUntil: "networkidle", timeout: 90000 }).catch(() => {});
  await page.evaluate(() => document.fonts.ready);
  await page.waitForTimeout(settle);
  // The floating "Ask Kin" guide covers content in stills; hide it.
  await page.addStyleTag({ content: ".fixed.bottom-5.right-5{display:none!important}" }).catch(() => {});
}

async function shot(name, opts = {}) {
  const file = path.join(OUT, `${name}.png`);
  await page.screenshot({ path: file, fullPage: !!opts.full });
  // The texture's CSS height: the whole page for full shots, the viewport otherwise.
  const pageH = opts.full ? await page.evaluate(() => document.documentElement.scrollHeight) : H;
  console.log(`${name}.png  ${opts.full ? `full ${pageH}px` : "viewport"}`);
  return pageH;
}

if (mode === "survey") {
  for (const [name, route] of [
    ["s_home", "/"], ["s_pool", "/pool"], ["s_patients", "/patients"], ["s_sunita", "/patients/sunita"],
    ["s_family", "/families/P-0154"], ["s_case", "/case/P-0154"], ["s_swaps", "/swaps"], ["s_agents", "/agents"],
    ["s_ask", "/ask"], ["s_impact", "/impact"], ["s_graph", "/graph"], ["s_committee", "/committee"],
  ]) {
    await open(route, 4000);
    await shot(name, { full: true });
  }
} else {
  const layout = {};
  const rect = async (sel) => page.locator(sel).first().boundingBox().catch(() => null);

  // Read the final shot list from shots.json so shots can be re-captured one at a time.
  const plan = JSON.parse(fs.readFileSync(path.resolve("scripts/" + (process.env.SHOTS || "shots.json") + ""), "utf8"));
  const only = process.argv[3];
  for (const s of plan) {
    if (only && s.name !== only) continue;
    await open(s.route, s.settle ?? 4000);
    for (const c of s.clicks || []) {
      await (c.text ? page.getByText(c.text, { exact: true }) : page.getByRole("button", { name: c.button })).first().click({ timeout: 20000 });
      console.log(`  clicked "${c.button ?? c.text}", waiting ${c.wait ?? 3000} ms`);
      await page.waitForTimeout(c.wait ?? 3000);
      if (c.goto) await open(c.goto, 4000);
    }
    if (s.scrollTo) { await page.evaluate((y) => window.scrollTo(0, y), s.scrollTo); await page.waitForTimeout(800); }
    if (s.ask) {
      const box = page.locator("textarea, input[type=text]").first();
      await box.fill(s.ask);
      await page.keyboard.press("Enter");
      await page.waitForTimeout(s.askWait ?? 15000);
    }
    if (s.series) {
      // A live page filmed as a series of stills: name_1, name_2, ... taken `every` ms apart.
      for (let i = 1; i <= s.series.count; i++) {
        if (i > 1) await page.waitForTimeout(s.series.every);
        await page.addStyleTag({ content: ".fixed.bottom-5.right-5{display:none!important}" }).catch(() => {});
        await shot(`${s.name}_${i}`, { full: s.full });
      }
      continue;
    }
    const pageH = await shot(s.name, { full: s.full });
    layout[s.name] = { pageH, els: {} };
    for (const [k, sel] of Object.entries(s.els || {})) layout[s.name].els[k] = await rect(sel);
    for (const c of s.cutouts || []) {
      const el = page.locator(c.sel).first();
      await el.screenshot({ path: path.join(OUT, `${c.name}.png`), omitBackground: true }).then(
        () => console.log(`  cut-out ${c.name}.png`), (e) => console.log(`  cut-out ${c.name} FAILED: ${e.message.split("\n")[0]}`));
    }
  }
  const lf = path.join(OUT, "layout.json");
  const prev = fs.existsSync(lf) ? JSON.parse(fs.readFileSync(lf, "utf8")) : {};
  fs.writeFileSync(lf, JSON.stringify({ ...prev, ...layout }, null, 2));
}
await browser.close();
