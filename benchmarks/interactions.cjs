// Called only by upgrade.py on a temporary, local fixture.
const { chromium } = require("playwright");
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const [base, count] = process.argv.slice(2);
const n = Number(count);
assert(/^http:\/\/127\.0\.0\.1:\d+$/.test(base));
const median = xs => {
  const sorted = [...xs].sort((a,b) => a-b);
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[middle] : (sorted[middle-1] + sorted[middle]) / 2;
};
const summary = xs => ({n:xs.length, median_ms:+median(xs).toFixed(1), max_ms:+Math.max(...xs).toFixed(1)});
const report = data => console.log(JSON.stringify(data));

async function run(browser) {
  const ctx = await browser.newContext({ viewport: {width:1400, height:920} });
  await ctx.route("**/*", route => {
    const url = new URL(route.request().url());
    return url.origin === base || ["blob:", "data:"].includes(url.protocol) ? route.continue() : route.abort();
  });
  const errors = [];
  ctx.on("page", page => {
    page.setDefaultTimeout(12000);
    page.on("pageerror", e => errors.push(e.message));
    page.on("response", r => { if(r.status() >= 500) errors.push(r.status()+" "+new URL(r.url()).pathname); });
  });
  const lib = await ctx.newPage();
  await lib.goto(base + "/?id=" + (n-1), {waitUntil:"domcontentloaded"});
  const welcome = lib.locator("[data-welcome-ok]");
  if (await welcome.isVisible()) await welcome.click();
  const script = fs.readFileSync(path.resolve(__dirname, "../tests/browser/paper_switch.js"), "utf8");
  const switches = await lib.evaluate(script);
  assert.equal(switches.papers, 24);
  report({switch_to_frame:summary(switches.clickToFrameMs), rapid_switch_last:switches.lastPaper});
  const done = lib.locator('[data-today="done"]');
  if (await done.getAttribute("aria-expanded") !== "true") await done.click();
  await lib.locator("#today_done .today-sum").waitFor();
  await lib.goto(base + "/?id=" + (n-1) + "&tab=notes", {waitUntil:"domcontentloaded"});
  const root = lib.locator("#detail [data-note-stream]").first();
  await root.locator("[data-compose-start]").click();
  const editor = root.locator('[data-compose-editor] [contenteditable=true], [data-compose-editor] textarea').first();
  await editor.waitFor();
  const reading = await ctx.newPage();
  await reading.goto(base + "/reader/" + (n-1) + "?evidence=1");
  await reading.waitForFunction(() => document.getElementById("page_no").value === "2");
  await reading.waitForSelector("#pages .page[data-page='1'] img[src]");
  assert.equal(await reading.locator("#pages .page").count(), 6);
  await lib.bringToFront();
  await editor.click();
  await lib.evaluate(() => {
    window.inputFrames = [];
    document.addEventListener("input", e => {
      if (!e.target.closest("[data-compose-editor]")) return;
      const start = performance.now();
      requestAnimationFrame(() => window.inputFrames.push(performance.now()-start));
    }, true);
  });
  const csrf = await lib.locator("body").getAttribute("data-csrf");
  const job = await ctx.request.post(base+"/paper/"+n+"/translate", {data:{csrf, service:"fixture"}});
  assert.deepEqual(await job.json(), {ok:true});
  const note = "保留输入 " + "Notebook entry while translating. ".repeat(3) + "不丢字";
  const type = async () => {
    for (const char of note) {
      await lib.keyboard.insertText(char);
      await lib.waitForTimeout(11);
    }
    const value = await editor.evaluate(e => e.value ?? e.innerText);
    assert.equal(value.trim(), note);
    await root.locator("[data-compose-finish]").click();
    await root.locator(".note-card").filter({hasText:"保留输入"}).first().waitFor();
    return await lib.evaluate(() => window.inputFrames);
  };
  const pageTurns = async () => {
    const timings = [];
    for (const page of [5, 0, 3, 1, 4, 2]) {
      const t = performance.now();
      await reading.evaluate(i => {
        const input = document.getElementById("page_no");
        input.value = String(i+1);
        input.dispatchEvent(new Event("change"));
      }, page);
      await reading.waitForFunction(i => {
        const node = document.querySelector(".page[data-page='"+i+"']");
        const img = node.querySelector("img");
        const box = node.getBoundingClientRect();
        return img.complete && img.naturalWidth && box.bottom>0 && box.top<innerHeight;
      }, page, {polling:30});
      timings.push(performance.now() - t);
    }
    return timings;
  };
  const state = async () => {
    const samples = [], pending = [];
    for (let i=0; i<15; ++i) {
      const t = performance.now();
      const response = await ctx.request.get(base+"/api/state");
      const data = await response.json();
      assert.equal(data.papers,n);
      pending.push(data.pending);
      samples.push(performance.now()-t);
      await lib.waitForTimeout(80);
    }
    assert(pending.some(p => p>0));
    return samples;
  };
  const [frames, turns, requests] = await Promise.all([type(), pageTurns(), state()]);
  assert(frames.length>80);
  report({input_to_next_animation_frame:summary(frames), flip_to_loaded_image:summary(turns),
          state_http:summary(requests), note_matches:true});
  assert.deepEqual(errors, []);
  await ctx.close();
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM_PATH, headless:true,
    args:["--disable-background-timer-throttling", "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows"]});
  try { await run(browser); } finally { await browser.close(); }
})().catch(err => {console.error(err);process.exitCode=1;});
