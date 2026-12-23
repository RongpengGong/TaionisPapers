// Run only from benchmarks/upgrade.py --workspace. Uses a disposable library.
const {chromium} = require("playwright");
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const [base, count] = process.argv.slice(2);
const n = Number(count);
assert(process.env.PAPERMAP_DISPOSABLE_FIXTURE === "1" && /^http:\/\/127\.0\.0\.1:\d+$/.test(base));
assert(Number.isSafeInteger(n) && n >= 501);
const report = data => console.log(JSON.stringify(data));
const errors = [];

async function library(ctx) {
  const page = await ctx.newPage();
  const first = n-2;
  await page.goto(base + "/?id=" + first, {waitUntil:"domcontentloaded"});
  const list = page.locator("#paper_list.virtual-papers");
  const rows = list.locator(".paper-row");
  const row = i => list.locator('[data-index="' + i + '"]');
  const panel = id => page.locator('#reading-panel[data-paper="' + id + '"]');
  await panel(first).waitFor();
  const appearance = readFileSync(require.resolve("./workspace_appearance.js"),"utf8");
  report({chromium_appearance:JSON.parse(await page.evaluate(appearance))});
  assert.equal(await list.getAttribute("data-total"), String(n));
  const jumps = [];
  async function jump(indices) {
    const index = indices.at(-1), before = performance.now();
    await page.evaluate(async indices => {
      const area = document.querySelector(".library-list-scroll"), list = document.querySelector("#paper_list");
      const y = list.getBoundingClientRect().top - area.getBoundingClientRect().top + area.scrollTop;
      for (const i of indices) {
        const start = Number(list.dataset.start), total = Number(list.dataset.total);
        const inside = Math.min(80, Math.max(0, i-start));
        const pitch = parseFloat(list.style.getPropertyValue("--paper-pitch"));
        const stride = Math.min(pitch, 12000000 / total);
        area.scrollTop = i === total-1 ? area.scrollHeight : Math.ceil(y + (i-inside)*stride + inside*pitch);
        await new Promise(requestAnimationFrame);
      }
    }, indices);
    await page.waitForFunction(i => {
      const area = document.querySelector(".library-list-scroll"), list = document.querySelector("#paper_list");
      const visible = list.querySelector('[data-index="' + i + '"]');
      if (!visible || list.hasAttribute("aria-busy")) return false;
      const rect = visible.getBoundingClientRect(), box = area.getBoundingClientRect();
      return rect.bottom > box.top && rect.top < box.bottom;
    }, index);
    jumps.push(+(performance.now()-before).toFixed(1));
    const mounted = await rows.evaluateAll(nodes => nodes.map(r => [Number(r.dataset.index),Number(r.dataset.id),r.getBoundingClientRect().height]));
    assert.equal(mounted.length, 80);
    for (const [k,[i, id, h]] of mounted.entries()) {
      assert.equal(i, mounted[0][0]+k);
      assert.equal(id, n-i);
      assert.equal(h, 86);
    }
  }
  for (const i of [60,108,66,8,Math.floor(n/2),n-1,n-86,0]) await jump([i]);
  await jump([191, n-11, 92, 0, n-301, 330, 10, 284]);
  await row(284).click({modifiers:["Shift"]});
  await page.waitForFunction(() => window.pmSelectedPaperIds().length === 283);
  assert.deepEqual(await page.evaluate(() => window.pmSelectedPaperIds()),
    Array.from({length:283}, (_,k) => String(first-k)));
  // Follow the same native save flow without showing a real file sheet.
  await page.evaluate(() => {
    window.pywebview = {api:{save_text(name, data) {
      window.savedReferences = {name, count:data.split(/^TY  - /m).length-1};
      return name;
    }}};
  });
  const exported = page.waitForResponse(r => r.url() === base + "/export.ris" && r.request().method() === "POST");
  await page.locator("#export_btn").click();
  await page.locator("#ctx_menu button").filter({hasText:"RIS"}).click();
  const response = await exported;
  assert.equal(response.status(),200);
  assert.deepEqual(response.request().postDataJSON().ids, Array.from({length:283}, (_,k) => first-k));
  await page.waitForFunction(() => window.savedReferences);
  assert.deepEqual(await page.evaluate(() => window.savedReferences), {name:"papermap.ris", count:283});
  await jump([8]);
  assert.equal(await row(8).evaluate(e => e.classList.contains("multi")), true);
  await row(8).click({modifiers:["Meta"]});
  assert.equal(await page.evaluate(() => window.pmSelectedPaperIds().length), 282);
  await page.locator("#library-selection [data-clear-selection]").click();
  assert.equal(await page.evaluate(() => window.pmSelectedPaperIds().length),0);
  await jump([0]);
  const seek = page.locator("[data-library-position] input");
  for (const ordinal of [n,Math.round(n/3),1,3]) {
    await seek.fill(String(ordinal));await seek.press("Enter");
    await panel(n-ordinal+1).waitFor();
    assert.equal(await row(ordinal-1).getAttribute("aria-current"),"true");
    assert.equal(await rows.count(),80);
  }
  const q = page.locator("#q");
  await q.fill("discard stale results");
  await q.fill("no-result-in-this-fixture-563");
  await page.waitForFunction(() => document.getElementById("paper_list").dataset.total === "0");
  assert.equal(await rows.count(), 0);
  await q.fill("");
  await page.waitForFunction(n => document.getElementById("paper_list").dataset.total === String(n), n);
  await row(2).focus();
  await page.keyboard.press("ArrowDown");
  await panel(n-3).waitFor();
  await page.keyboard.press("ArrowUp");
  await panel(first).waitFor();
  await page.locator(".library-sidebar-button").click();
  assert.equal(await page.locator("body > .sidebar").isVisible(), false);
  await page.locator(".list-toggle").click();
  await page.locator(".sidebar-restore").click();
  await page.locator(".list-toggle").click();
  assert.equal(await page.locator("body > .sidebar").isVisible(), true);
  await page.goto(base + "/?id=3",{waitUntil:"domcontentloaded"});
  await page.locator('#paper_list .paper-row.selected[data-id="3"]').waitFor();
  await page.waitForFunction(() => document.querySelectorAll("#paper_list .paper-row").length === 80);
  await jump([0]);
  report({library:n, mounted_max:80, jumps:jumps.length, largest_jump_ms:Math.max(...jumps), cross_window_selection:283, ris_export:283, numeric_seek:4});
  await page.close();
}

async function workspace(ctx, fallback) {
  const page = await ctx.newPage();
  if (fallback) await page.addInitScript(() => Object.defineProperty(Element.prototype, "moveBefore", {value:undefined}));
  const a = n-(fallback ? 5 : 2), b = n-3, c = n-4;
  const panel = id => page.locator('#reading-panel[data-paper="' + id + '"]');
  const tab = id => page.locator('[data-open-paper="' + id +'"]');
  const close = id => page.locator('[data-close-paper="' + id +'"]');
  const open = async id => {await page.evaluate(i => window.pmOpenPaper(i),id);await panel(id).waitFor();};
  const frame = page.frameLocator("#reading-panel .pdf-col iframe");
  async function ready(id) {
    await panel(id).waitFor();
    await frame.locator('#reader[data-paper="' + id + '"] #pages .page[data-page="3"]').waitFor({state:"attached"});
    await page.waitForFunction(() => document.querySelector("#reading-panel iframe")?.contentWindow.pmReaderSnapshot?.());
  }
  await page.goto(base + "/?id=" + a,{waitUntil:"domcontentloaded"});
  await ready(a);
  await page.locator("[data-paper-details]").click();
  assert.equal(await page.locator("[data-purposes]").isVisible(),true);
  await page.locator('.tab[data-tab="notes"]').click();
  await frame.locator("#zoom_in").click();
  await frame.locator("#page_no").fill("4");
  await frame.locator("#page_no").press("Enter");
  await page.waitForFunction(() => document.querySelector("#reading-panel iframe").contentWindow.pmReaderSnapshot().page === 3);
  const position = await page.evaluate(() => {
    const w = document.querySelector("#reading-panel iframe").contentWindow;
    w.pmTestMarker = "live";
    return w.pmReaderSnapshot();
  });
  assert(position.zoom > 1);
  await open(b); await ready(b);
  await tab(a).click();await ready(a);
  const live = await page.evaluate(() => document.querySelector("#reading-panel iframe").contentWindow.pmTestMarker);
  assert.equal(live,"live");
  assert.equal(await page.locator(".reader-parking [id], .reader-parking button, .reader-parking form").count(),0);
  assert.equal(await page.locator("#detail .panel").count(),1);
  assert.equal(await page.locator(".tab.active").getAttribute("data-tab"),"notes");
  assert.equal(await page.locator("[data-paper-details]").getAttribute("aria-expanded"),"true");
  await open(b); await ready(b); await open(c); await ready(c);
  assert((await page.locator("iframe").count()) <= 2);
  await tab(a).click(); await ready(a);
  await page.waitForFunction(z => {
    const w = document.querySelector("#reading-panel iframe")?.contentWindow;
    const pos = w?.pmReaderSnapshot?.();
    return pos && pos.page === 3 && pos.zoom === z;
  }, position.zoom);
  assert.equal(await page.evaluate(() => document.querySelector("#reading-panel iframe").contentWindow.pmTestMarker),undefined);
  const root = panel(a).locator("[data-note-stream]").first();
  await root.locator("[data-compose-start]:visible, [data-compose-preview]:visible").first().click();
  const editor = root.locator('[data-compose-editor] [contenteditable=true], [data-compose-editor] textarea').first();
  await editor.waitFor();
  const url = new URL(await root.getAttribute("data-save"),base).href;
  const line = "跨标签保存验证 " + (fallback ? "fallback" : "native");
  let failures = 0;
  await page.route(url, route => {failures++;return route.fulfill({status:503,json:{ok:false}});});
  await editor.press("End");await page.keyboard.insertText(line);
  assert.equal(await page.evaluate(() => window.pmSaveBeforeQuit()),false);
  const failed = page.waitForResponse(r => r.url() === url && r.status() === 503);
  await close(a).click();await failed;
  // Blurring the editor can issue its own save before the close request
  // has loaded the adjacent panel. Keep returning 503 until the failed
  // navigation restores the original selection, even on a slow machine.
  await page.waitForFunction(id => document.getElementById("paper_list").dataset.selected === String(id)
    && document.querySelector("#reading-panel")?._pmNotes?.pending
    && document.querySelector("#reading-panel [data-note-status]")?.textContent.length > 0, a);
  assert(failures > 0 && await panel(a).isVisible() && await tab(a).isVisible());
  assert((await editor.evaluate(e => e.value ?? e.innerText)).includes(line));
  await page.unroute(url);
  assert.equal(await page.evaluate(() => window.pmSaveBeforeQuit()),true);
  await close(a).click();
  await tab(a).waitFor({state:"detached"});
  await open(a);
  await panel(a).locator('.tab[data-tab="notes"]').click();
  await page.waitForFunction(line => document.querySelector("#reading-panel")._pmNotes?.composing().includes(line),line);
  for (let i=3;i<14;i++) await open(n-i);
  assert.equal(await page.locator(".paper-tab").count(),8);
  assert((await page.locator("iframe").count()) <= 2);
  await page.reload({waitUntil:"domcontentloaded"});
  await panel(n-13).waitFor();
  assert.equal(await page.locator(".paper-tab").count(),8);
  await tab(n-13).focus();await page.keyboard.press("ArrowLeft");
  await panel(n-12).waitFor();
  await page.keyboard.press("Delete");
  await tab(n-12).waitFor({state:"detached"});
  report({move_before:!fallback, live_reader:true, resume_page:position.page+1, zoom:position.zoom, tabs_limit:8, save_failure_guard:true});
  await page.close();
}

(async () => {
  const browser = await chromium.launch();
  try {
    const ctx = await browser.newContext({viewport:{width:1420,height:900}});
    await ctx.addInitScript(() => {
      if (window === window.top && location.protocol === "http:") localStorage.setItem("pm_welcome_v2","1");
    });
    ctx.on("page", p => {
      p.setDefaultTimeout(7500);
      p.on("pageerror", e => errors.push(e.message));
    });
    await ctx.route("**/*",route => {
      const url = new URL(route.request().url());
      return url.origin === base || ["blob:","data:"].includes(url.protocol) ? route.continue() : route.abort();
    });
    await library(ctx);
    if (!process.argv.includes("--list-only")) {
      await workspace(ctx, false);
      await workspace(ctx, true);
      await require("./chat_history.cjs")(ctx, base, n-4);
    }
    assert.deepEqual(errors,[]);
  } finally {await browser.close();}
})().catch(err => {console.error(err,errors);process.exitCode=1;});
