// Run with Playwright available to Node: node tests/browser/reader_interactions.cjs
// Set CHROMIUM_PATH to use a local browser. All responses are synthetic and local.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");
const assets = path.resolve(__dirname, "../../src/papermap/web/static");

async function check(browser) {
  const page = await browser.newPage({ viewport: {width:1180, height:840} });
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  await page.route("**/*", route => route.fulfill({
    contentType: "image/svg+xml", body: '<svg xmlns="http://www.w3.org/2000/svg" width="600" height="800"/>'
  }));
  const ids = ["reader_ocr", "page_total", "zoom_label", "zoom_in", "zoom_out", "zoom_fit", "toggle_side",
    "evidence_location_close", "toc", "search_results", "search_nav", "search_range", "search_count", "search_window",
    "search_prev", "search_next", "search_back", "search_more", "ann_count", "ann_list", "tr_save", "tr_copy",
    "tr_close", "tr_model", "tr_text", "tr_popup"];
  await page.setContent(`<!doctype html><base href="https://reader.invalid/">
    <body data-csrf="test"><div id="reader" data-paper="42" data-start=""></div>
    <div class="pages" style="height:760px" id="pages"></div>
    <input id="page_no" type="number" value="1"><input id="search_q">
    <div id="sel_toolbar" hidden><button class="dot-btn" data-color="yellow"></button>
      <button data-act="translate"></button></div>
    ${ids.map(id => `<div id="${id}"></div>`).join("")}</body>`);
  await page.addStyleTag({path: path.join(assets, "style.css")});
  await page.evaluate(() => {
    window.t = v => v;
    window.pmRegionTool = () => {};
    window.delays = {words:{}, searches:{}, annotations:[], translations:[]};
    // Ignore abort to exercise the stale-result guard as well as cancellation.
    window.fetch = async url => {
      let body = {};
      if (url.split("?")[0].endsWith("/info")) body = {
        pages: Array.from({length:250}, () => ({w:600,h:800})), revision:"test", annotations:[], toc:[]
      };
      if (url.includes("/words")) {
        const i = Number(url.split("/").at(-2));
        if (i === 0 || i === 80) await new Promise(done => delays.words[i] = done);
        body = {words: Array.from({length:500}, (_, k) => {
          const x = 35 + (k % 10)*50, y = 40 + Math.floor(k / 10)*14;
          return [x,y,x+40,y+11,"word"+k,Math.floor(k/10)];
        })};
      }
      if (url.includes("/search?")) body = await new Promise(done => delays.searches[url.split("=")[1]] = done);
      if (url.endsWith("/annotations")) body = await new Promise(done => delays.annotations.push(done));
      if (url.endsWith("/translate-text")) body = await new Promise(done => delays.translations.push(done));
      return {ok: body !== null, json: async () => body};
    };
  });
  for (const name of ["reader-position.js", "reader.js"]) await page.addScriptTag({path:path.join(assets, name)});
  await page.waitForFunction(() => window.delays.words[0]);
  const data = await page.evaluate(async () => {
    const out = {}, byId = id => document.getElementById(id);
    const settle = async () => { for (let i=0; i<3; i++) await new Promise(requestAnimationFrame); };
    const go = async i => { window.pmGotoPage(i); await settle(); };
    const el = i => document.querySelector(`.page[data-page="${i}"]`);
    const no = () => byId("page_no").valueAsNumber, box = byId("pages");
    await go(140);
    delays.words[0]();
    await settle();
    out.evicted = !el(0).dataset.loaded && !el(0).querySelector(".text-layer span");
    const viewport = box.getBoundingClientRect(), sheet = () => el(140).getBoundingClientRect();
    const point = () => (viewport.top + 280 - sheet().top) / sheet().height;
    const before = point(), first = el(140).querySelector(".text-layer span");
    box.dispatchEvent(new WheelEvent("wheel", {clientX:viewport.left+380,clientY:viewport.top+280,ctrlKey:true,deltaY:-50}));
    await settle();
    out.drift = Math.abs((point()-before) * sheet().height);
    out.retained = first.isConnected;
    const word = el(140).querySelector(".text-layer span").getBoundingClientRect();
    out.left = (word.left-sheet().left)/sheet().width*600;
    out.top = (word.top-sheet().top)/sheet().height*800;
    const start = performance.now();
    for (let i=0; i<8; i++) byId(i%2 ? "zoom_in" : "zoom_out").click();
    out.zoomMs = performance.now()-start;

    const input = byId("search_q");
    function search(q) {
      input.value = q;
      input.dispatchEvent(new Event("input"));
      input.dispatchEvent(new KeyboardEvent("keydown", {key:"Enter"}));
    }
    const hit = page => ({page,rect:[33,44,55,66],context:"match"});
    search("first"); search("second");
    delays.searches.second([hit(17),hit(80)]); await settle();
    delays.searches.first([hit(66)]); await settle();
    out.search = no();
    document.querySelectorAll(".hit")[1].click(); await settle();
    out.clicked = no();
    await go(120); delays.words[80](); await settle();
    out.afterLoad = no();
    search("error"); delays.searches.error(null); await settle();
    out.failure = byId("search_results").textContent;

    await go(12);
    async function select(i) {
      const span = el(12).querySelectorAll(".text-layer span")[i], range = new Range();
      range.selectNodeContents(span);
      getSelection().removeAllRanges(); getSelection().addRange(range);
      box.dispatchEvent(new MouseEvent("mouseup"));
      await new Promise(resolve => setTimeout(resolve,35));
    }
    await select(0); document.querySelector(".dot-btn").click();
    await select(1); delays.annotations[0]({ok:true,id:1001}); await settle();
    out.annotation = document.querySelector(".ann-item").textContent;
    out.selection = getSelection().toString().trim();
    for (const i of [0,1]) { await select(i); document.querySelector('[data-act="translate"]').click(); }
    delays.translations[1]({ok:true,translation:"new"}); await settle();
    delays.translations[0]({ok:true,translation:"old"}); await settle();
    out.translation = byId("tr_text").textContent;
    for (let i=0; i<180; i+=7) await go(i);
    out.cached = [...document.querySelectorAll(".page")].filter(el => el._words && !el.dataset.loaded).length;
    const indicator = byId("page_no");
    indicator.focus(); indicator.value = "999"; indicator.dispatchEvent(new Event("change"));
    out.clamped = no();

    // Fragmented NDJSON, late frames and navigation across the old 300-hit boundary.
    const streams = {};
    window.fetch = ((original) => (url, opts) => {
      if (!url.includes("/search?")) return original(url, opts);
      const q = url.split("=")[1];
      if (opts.headers.Accept !== "application/x-ndjson") throw Error("not streaming");
      const source = new ReadableStream({start(controller) {
        streams[q] = {
          signal: opts.signal,
          emit(frame) {
            const b = new TextEncoder().encode(JSON.stringify(frame) + "\n");
            for (let i=0; i<b.length; i+=127) controller.enqueue(b.slice(i,i+127));
          },
          end() { controller.close(); }
        };
      }});
      return Promise.resolve(new Response(source, {headers: {"Content-Type":"application/x-ndjson"}}));
    })(window.fetch);
    input.focus(); search("old");
    streams.old.emit({hits:[hit(10)], scanned:11, pages:250, done:false});
    await settle(); out.early = [no(),byId("search_count").textContent];
    search("many"); out.aborted = streams.old.signal.aborted;
    streams.old.emit({hits:[hit(42)], scanned:250, pages:250, done:true}); streams.old.end();
    const rows = Array.from({length:721}, (_,i) => ({...hit(Math.floor(i/3)),context:"中文🧪 <tag> "+i}));
    for (let i=0;i<rows.length;i+=100)
      streams.many.emit({hits:rows.slice(i,i+100),scanned:Math.min(250,Math.ceil((i+100)/3)),
        pages:250,done:i+100>=rows.length});
    streams.many.end(); await settle();
    const press = (key,shiftKey=false) => input.dispatchEvent(new KeyboardEvent("keydown",{key,shiftKey}));
    const active = () => document.querySelector(".hit[aria-current]")?.textContent;
    out.many = [document.querySelectorAll(".hit").length, byId("search_count").textContent, active()];
    press("Enter",true); await settle();
    out.last = [no(), active()];
    press("Enter"); await settle();
    out.wrap = [no(), active()];
    byId("search_next").click();
    out.next = active();
    for (let i=0;i<5;i++) byId("search_more").click();
    document.querySelector(".hit").click(); await settle();
    out.boundary = [no(), active()];
    document.dispatchEvent(new KeyboardEvent("keydown",{key:"g",ctrlKey:true,shiftKey:true}));
    out.previous = active();
    search("incomplete");
    streams.incomplete.emit({hits:[hit(88)],scanned:91,pages:250,done:false});
    streams.incomplete.end(); await settle();
    out.incomplete = byId("search_results").textContent;
    search("changed");
    streams.changed.emit({error:"revision"}); streams.changed.end(); await settle();
    out.changed = byId("search_results").textContent;
    search("cancel"); press("Escape"); await settle();
    out.cancel = [streams.cancel.signal.aborted, input.value, byId("search_nav").hidden];
    return out;
  });
  console.log(data);
  assert.deepEqual(errors, []);
  assert.ok(data.evicted && data.cached <= 16);
  assert.ok(data.retained && data.drift < 1);
  assert.ok(Math.abs(data.left-35) < .1 && Math.abs(data.top-40) < .1);
  assert.deepEqual([data.search,data.clicked,data.afterLoad], [18,81,121]);
  assert.equal(data.failure, "资料加载失败");
  assert.match(data.annotation, /word0/);
  assert.equal(data.selection, "word1");
  assert.equal(data.translation, "new");
  assert.equal(data.clamped, 250);
  assert.equal(data.early[0], 11);
  assert.match(data.early[1], /11\/250/);
  assert.ok(data.aborted);
  assert.deepEqual(data.many, [60, "1 / 721 处", "p.1 中文🧪 <tag> 0"]);
  assert.deepEqual(data.last,[241, "p.241 中文🧪 <tag> 720"]);
  assert.deepEqual(data.wrap,[1, "p.1 中文🧪 <tag> 0"]);
  assert.equal(data.next,"p.1 中文🧪 <tag> 1");
  assert.deepEqual(data.boundary,[101, "p.101 中文🧪 <tag> 300"]);
  assert.equal(data.previous,"p.100 中文🧪 <tag> 299");
  assert.equal(data.incomplete, "资料加载失败");
  assert.match(data.changed, /版本已更换/);
  assert.deepEqual(data.cancel, [true, "", true]);
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM_PATH});
  try { await check(browser); } finally { await browser.close(); }
})().catch(err => { console.error(err); process.exitCode = 1; });
