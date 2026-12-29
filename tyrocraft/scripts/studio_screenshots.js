"use strict";
// The browser part of studio_screenshots.py: takes the screenshots of the job in argv[2]
// and prints the names of those that changed. Times, durations and run IDs differ on every
// run of the demo, so they are replaced by fixed ones: an unchanged page gives an equal image.
const fs = require("fs");
const path = require("path");
const { chromium } = require("playwright");

const job = JSON.parse(process.argv[2]);
const DEMO_START = Date.parse("2026-01-05T09:00:00Z");
const DEMO_NOW = DEMO_START + 12 * 60_000; // the browser's clock
const STEP = 5 * 60_000; // the demo's own seconds are rounded away

const steady = (text) => text
  .replace(/\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d:\d\d)/g, (iso) => new Date(
    DEMO_START + Math.floor((Date.parse(iso) - job.seededAt) / STEP) * STEP).toISOString())
  .replace(/"duration_ms":\s*[\d.]+/g, '"duration_ms":2400')
  .replace(/"duration_ms":\s*\{[^{}]*\}/g, (spread) => spread.replace(/:\s*[\d.]+/g, ":2400"))
  .replace(/"p95_ms":\s*[\d.]+/g, '"p95_ms":2400')
  .replace(/"duration_p95":\s*[\d.]+/g, '"duration_p95":2400')
  .replace(/\[[^[\]]*"duration_ms"[^[\]]*\]/g, "[]") // marked as slower than usual
  .replace(/"p95_seconds":\s*[\d.]+/g, '"p95_seconds":2.4')
  .replace(/"timezone":\s*"[^"]*"/g, '"timezone":"Etc/UTC"') // the server's
  .replace(/"next_runs":\s*\[[^\]]*\]/g, '"next_runs":["2026-01-06T09:00:00Z","2026-01-07T09:00:00Z","2026-01-08T09:00:00Z"]');

// In the page: is a visible part of the new PNG different from the old image? The new one as WebP
async function compare([png, old]) {
  const pixels = async (url) => {
    const image = new Image();
    image.src = url;
    await image.decode();
    const canvas = Object.assign(document.createElement("canvas"), { width: image.width, height: image.height });
    const context = canvas.getContext("2d");
    context.drawImage(image, 0, 0);
    return { canvas, width: image.width, height: image.height, data: context.getImageData(0, 0, image.width, image.height).data };
  };
  const now = await pixels(png);
  const webp = now.canvas.toDataURL("image/webp", 0.9);
  if (!old) return webp;
  // Compared as compressed as the old one, so the compression itself is no difference
  const [a, b] = [await pixels(webp), await pixels(old)];
  if (a.width !== b.width || a.height !== b.height) return webp;
  let different = 0;
  for (let i = 0; i < a.data.length; i += 4) {
    if ([0, 1, 2].some((c) => Math.abs(a.data[i + c] - b.data[i + c]) > 48)) different += 1;
  }
  return different > 50 ? webp : null;
}

(async () => {
  const browser = await chromium.launch();
  const blank = await browser.newPage();
  const take = async ([name, shot]) => {
    // Its own context: the draft the editor stores would show up on the page for a new workflow
    const context = await browser.newContext({
      viewport: { width: 1360, height: 800 }, deviceScaleFactor: 2, // wide enough for the sections' names
      colorScheme: "light", reducedMotion: "reduce", locale: "en-GB", timezoneId: "UTC",
    });
    await context.addInitScript(() => localStorage.setItem("workflow-studio.responder", "Alex Kim"));
    await context.clock.setFixedTime(DEMO_NOW);
    let [inFlight, lastRequest] = [0, 0]; // the page's API requests, but for its event stream
    await context.route(/\/api\//, async (route) => {
      if (/\/events(\?|$)/.test(route.request().url())) return route.continue();
      inFlight += 1;
      const response = await route.fetch();
      await route.fulfill({ response, body: steady(await response.text()) });
      inFlight -= 1;
      lastRequest = Date.now();
    });
    const page = await context.newPage();
    if (shot.login) {
      await page.goto(shot.login);
      await page.waitForURL((url) => url.hash === "#/"); // logged in
    }
    await page.goto(`${shot.url}#${shot.page}`);
    await page.locator("#view > *").first().waitFor();
    if (shot.menu) await page.locator(shot.menu).click();
    if (shot.click) await page.getByRole("button", { name: shot.click, exact: true }).click();
    for (const [name, value] of shot.choose) await page.getByLabel(name, { exact: true }).selectOption(value);
    // Parts that load after the page, some with one request after the other
    lastRequest = Date.now();
    while (inFlight || Date.now() - lastRequest < 1000) await page.waitForTimeout(50);
    await page.evaluate((runs) => {
      const texts = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      while (texts.nextNode()) {
        runs.forEach((id, i) => {
          const fixed = `${i + 1}`.repeat(id.length).slice(0, id.length);
          const node = texts.currentNode;
          const text = node.data.replaceAll(id, fixed).replaceAll(id.slice(0, 8), fixed.slice(0, 8));
          if (text !== node.data) node.data = text;
        });
      }
    }, job.runs);
    const target = shot.clip ? page.locator(shot.clip).first() : page;
    const png = (await target.screenshot({ animations: "disabled", caret: "hide" })).toString("base64");
    const file = path.join(job.images, `${name}.webp`);
    const old = fs.existsSync(file) ? `data:image/webp;base64,${fs.readFileSync(file, "base64")}` : null;
    const webp = await blank.evaluate(compare, [`data:image/png;base64,${png}`, old]);
    if (webp) fs.writeFileSync(file, Buffer.from(webp.split(",")[1], "base64"));
    await context.unrouteAll({ behavior: "ignoreErrors" }); // a request may still be in flight
    await context.close();
    return webp ? name : null;
  };
  const changed = (await Promise.all(Object.entries(job.shots).map(take))).filter(Boolean);
  await browser.close();
  process.stdout.write(JSON.stringify(changed));
})().catch((error) => { console.error(error); process.exit(1); });
