// Run from benchmarks/upgrade.py --study using a synthetic library and no external network.
const assert = require("node:assert/strict");
const { chromium } = require("playwright");
const [base,count] = process.argv.slice(2), n = Number(count);
assert(process.env.PAPERMAP_DISPOSABLE_FIXTURE === "1" && /^http:\/\/127\.0\.0\.1:\d+$/.test(base));
assert(Number.isSafeInteger(n) && n >= 501);
const errors = [];
const a = n-1, b = n-2, book = n-15;
const side = which => '.study-sheet[data-side="' + which + '"]';
const reader = id => 'iframe[data-study-reader="' + id + '"]';
const waitForReader = (page,id,at) => page.waitForFunction(({id,at}) => {
  const view = document.querySelector('iframe[data-study-reader="' + id + '"]')?.contentWindow;
  return view?.pmStudyLocate && (at === undefined || view.pmReaderSnapshot()?.page === at);
}, {id,at});
const pos = (page,id) => page.locator(reader(id)).evaluate(el => el.contentWindow.pmReaderSnapshot());
const pageAt = async (page,id,index) => {
  const box = page.frameLocator(reader(id)).locator("#page_no");
  await box.fill(String(index + 1)); await box.press("Enter");
  await waitForReader(page,id,index);
};

async function exercise(ctx) {
  const p = await ctx.newPage(), frame = id => p.frameLocator(reader(id));
  await p.goto(base + "/?id=" + a,{waitUntil:"domcontentloaded"});
  const row = id => p.locator('#paper_list .paper-row[data-id="' + id + '"]');
  await row(b).click({modifiers:["Meta"]});
  await p.locator("[data-study-open]").click();
  await waitForReader(p,a); await waitForReader(p,b);
  assert.equal(await p.locator("#study iframe").count(),2);
  assert.equal(await p.locator(side("left") + " select").inputValue(),String(a));
  await frame(a).locator("#zoom_in").click();
  await pageAt(p,a,3); await pageAt(p,b,1);
  const x = await pos(p,a), y = await pos(p,b);
  assert(x.zoom > 1 && y.zoom === 1);
  // Use the reader's real selection toolbar and verify isolation on the server.
  async function mark(id, index, color) {
    const view = frame(id);
    const word = view.locator('.page[data-page="' + index + '"] .text-layer span').first();
    await word.waitFor({state:"attached"});
    await word.evaluate(el => {
      const range = document.createRange();
      range.selectNodeContents(el);
      const selection = getSelection();
      selection.removeAllRanges(); selection.addRange(range);
      el.dispatchEvent(new MouseEvent("mouseup",{bubbles:true}));
    });
    const got = p.waitForResponse(r => r.url().endsWith("/api/reader/" + id + "/annotations") && r.request().method() === "POST");
    await view.locator('#sel_toolbar [data-color="' + color + '"]').click();
    const response = await got;
    assert.equal(response.status(),200);
    assert.equal((await response.json()).ok,true);
  }
  await mark(a,3,"yellow"); await mark(b,1,"green");
  const active = frame(b).locator("#reader");
  await active.evaluate(el => el.dataset.sentinel = "intact");
  await p.locator("#study-swap").click();
  assert.equal(await p.locator(side("left") + " select").inputValue(),String(b));
  assert.equal(await active.getAttribute("data-sentinel"),"intact");
  const handle = p.locator("#study-split"), box = await handle.boundingBox();
  await p.mouse.move(box.x+4,box.y+55); await p.mouse.down();
  await p.mouse.move(box.x+124,box.y+55,{steps:5}); await p.mouse.up();
  assert(Number(await handle.getAttribute("aria-valuenow")) > 54);
  await handle.dblclick();
  assert.equal(await handle.getAttribute("aria-valuenow"), "50");
  await handle.press("ArrowRight");
  await p.waitForTimeout(210);
  assert.equal((await pos(p,a)).page,3); assert.equal((await pos(p,b)).page,1);
  await p.locator("#study-mode").click();
  assert.equal(await p.locator("#study iframe:visible").count(),1);
  await p.locator(".study-choose:visible").click();
  await waitForReader(p,a,3);
  await p.locator("#study-mode").click();
  await waitForReader(p,b,1);
  const snapshot = await p.evaluate(() => window.pmStudyFlush());
  assert.equal(snapshot.ratio,53);
  await p.reload({waitUntil:"domcontentloaded"});
  await waitForReader(p,a,3); await waitForReader(p,b,1);
  assert.equal((await pos(p,a)).zoom,x.zoom);
  for (const [id,index,color] of [[a,3,"yellow"],[b,1,"green"]]) {
    const marks = await frame(id).locator("#reader").evaluate(async el =>
      (await (await fetch("/api/reader/" + el.dataset.paper + "/info")).json()).annotations);
    assert(marks.some(item => item.page === index && item.color === color));
    assert(!marks.some(item => item.page === (id === a ? 1 : 3) && item.color === (id === a ? "green" : "yellow")));
  }
  assert.equal(await handle.getAttribute("aria-valuenow"), "53");
  await p.locator('[data-tool="compare"]').click();
  const evidence = p.locator("#study-comparisons .study-hit").first();
  await evidence.waitFor();
  await p.locator("#study-field").selectOption("methods");
  await p.locator("#study-field").selectOption("all");
  await p.locator("#study-comparisons .study-hit").filter({hasText:"Reader 23 page 2"}).first().locator("button").first().click();
  await waitForReader(p,a,1);
  await frame(a).locator(".flash").first().waitFor();
  await p.locator("#study-close").click();
  await p.locator("#study-back").click();
  await p.waitForSelector("#reading-panel");
  await p.evaluate(async id => {await window.pmOpenPaper(id);},b);
  await p.locator(".study-tabs-open:visible").click();
  await waitForReader(p,b);
  assert.equal(await p.locator(side("left") + " select").inputValue(),String(b));
  await p.close();
}

async function search(ctx) {
  const p = await ctx.newPage();
  const request = base + "/study?ids=" + [a,b,book,n-27].join(",");
  const start = performance.now();
  await p.goto(request,{waitUntil:"domcontentloaded"});
  await waitForReader(p,a); await waitForReader(p,b);
  const loaded = performance.now();
  await p.frameLocator(reader(a)).locator("#page_no").press("Control+Shift+f");
  await p.locator("#study-q").waitFor();
  const query = async q => {
    await p.fill("#study-q",q);
    await p.locator("#study-q").press("Enter");
    await p.waitForFunction(() => document.getElementById("study-search-state").innerText.includes("372"));
  };
  const t0 = performance.now();
  await query("document");
  await p.locator("#study-nav:visible").waitFor();
  const latency = performance.now() - t0;
  assert.equal(await p.locator("#study-results .study-hit").count(),24);
  await p.locator("#study-more").click();
  assert((await p.locator("#study-nav").textContent()).includes("25–48"));
  await p.locator("#study-prev").click();
  await p.fill("#study-q","document"); await p.locator("#study-q").press("Enter");
  await query("marker0316");
  assert.equal(await p.locator("#study-results .study-hit").count(),1);
  await p.locator("#study-results .study-actions button").last().click();
  await waitForReader(p,book,315);
  await p.frameLocator(reader(book)).locator(".flash").first().waitFor();
  assert.equal(await p.locator(side("right") + " select").inputValue(),String(book));
  assert.equal(await p.locator("#study iframe").count(),2);
  await p.locator(side("right") + " select").selectOption(String(b)); await waitForReader(p,b);
  await p.locator(side("right") + " select").selectOption(String(book)); await waitForReader(p,book,315);
  await p.setViewportSize({width:980,height:720});
  await p.waitForFunction(() => document.querySelector("#study").classList.contains("single"));
  await waitForReader(p,book,315);
  await p.setViewportSize({width:620,height:680});
  await p.waitForFunction(() => document.querySelector("#study").classList.contains("overlay"));
  await p.locator("#study-close").click();
  await p.setViewportSize({width:1540,height:940});
  await waitForReader(p,book,315);
  await p.locator('[data-tool="ask"]').click();
  if (process.env.PAPERMAP_TEST_FAKE_ANSWER === "1") {
    await p.fill("#study-question textarea", "Compare original passages");
    await p.fill("#study-question input", "document");
    await p.locator("#study-question button").click();
    await p.locator("#study-answer .study-hit").first().locator("button").last().click();
    const evidence = p.frameLocator(reader(a));
    await evidence.locator("#evidence-dialog[open]").waitFor();
    assert((await evidence.locator("#capture-quote").textContent()).includes("Reader 23"));
    await evidence.locator("#capture-question").selectOption("");
    await evidence.locator("#capture-title").fill("Study test");
    await evidence.locator("#capture-save").click();
    await evidence.locator("#evidence-dialog").waitFor({state:"hidden"});
  }
  const state = await p.evaluate(() => window.pmStudyFlush());
  assert(!JSON.stringify(state).includes("marker0316"));
  assert.equal(state.group.length,4);
  console.log(JSON.stringify({study:{two_pdfs_ms:+(loaded-start).toFixed(1),query_ui_ms:+latency.toFixed(1),
    pages:372,located:316,visible_rows_max:24,restore:true,resize:true,swap:true,independent_annotations:true,selected:4}}));
  await p.close();
}

(async () => {
  const browser = await chromium.launch();
  try {
    const ctx = await browser.newContext({viewport:{width:1540,height:940}});
    await ctx.addInitScript(() => {
      if (location.protocol === "http:") localStorage.setItem("pm_welcome_v2","1");
    });
    ctx.on("page",p => {p.setDefaultTimeout(7500);p.on("pageerror",e => errors.push(e.message));});
    await ctx.route("**/*",route => new URL(route.request().url()).origin === base ? route.continue() : route.abort());
    await exercise(ctx); await search(ctx); assert.deepEqual(errors,[]);
  } finally { await browser.close(); }
})().catch(err => {console.error(err,errors); process.exitCode = 1;});
