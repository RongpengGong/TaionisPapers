// No library or network access. Run in Chromium with Playwright available to Node.
const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require("playwright");
const assets = process.env.READER_ASSETS || path.resolve(__dirname, "../../src/papermap/web/static");
const baseline = process.env.READER_BASELINE === "1";

async function check(browser) {
  const page = await browser.newPage({viewport:{width:1350,height:950}});
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  await page.route("**/*", route => route.fulfill({contentType:"image/svg+xml",
    body:'<svg xmlns="http://www.w3.org/2000/svg" width="600" height="800"/>'}));
  const ids = ["reader_ocr", "page_total", "zoom_label", "zoom_in", "zoom_out", "zoom_fit", "toggle_side",
    "evidence_location_close", "toc", "search_results", "ann_count", "tr_save", "tr_copy",
    "tr_close", "tr_model", "tr_text", "tr_popup"];
  await page.setContent(`<!doctype html><base href="https://long.invalid/"><body data-csrf="test">
    <div id="reader" data-paper="42" data-start=""></div>
    <div id="pages" class="pages" style="width:960px;height:740px"></div>
    <input id="page_no" type="number" value="1"><input id="search_q">
    <div id="sel_toolbar" hidden><button class="dot-btn" data-color="yellow" style="--c:#ffe066"></button></div>
    <div style="width:250px;height:600px;position:absolute;right:8px;top:10px;overflow:auto" id="side">
      <div id="ann_list"></div></div>
    ${ids.map(id => `<div id="${id}"></div>`).join("")}</body>`);
  await page.addStyleTag({path:path.join(assets, "style.css")});
  await page.evaluate(() => {
    window.t = v => v;
    window.pmRegionTool = () => {};
    window.pmMenu = (x,y,items) => { window.items = items; };
    window.pmDialog = async () => "updated note";
    const pages = Array.from({length:3000}, (_,i) => i%3===0 ? {w:842,h:595} : {w:595,h:842});
    const annotations = Array.from({length:9000}, (_,i) => {
      const row = i%3;
      return {id:i+1,page:Math.floor(i/3),color:"yellow",rects:[[50,80+row*20,190,92+row*20]],
              text:"Reading "+(i+1),note:"",style: row===1 ? "underline" : "highlight"};
    });
    window.fetch = async (url,opt) => {
      let body = {ok:true};
      if (url.split("?")[0].endsWith("/info")) body = {pages,annotations,revision:"stress",toc:[]};
      else if (url.includes("/words")) body = {words:[[50,80,190,92,"word","0"]]};
      else if (url.includes("/annotations/")) window.edit = JSON.parse(opt.body);
      return {ok:true,json:async()=>body};
    };
  });
  for (const name of ["reader-position.js","reader.js"]) await page.addScriptTag({path:path.join(assets,name)});
  await page.waitForFunction(() => document.querySelector(".page .text-layer span"));
  const data = await page.evaluate(async () => {
    const id = name => document.getElementById(name), view = id("pages");
    const sheet = i => view.querySelector('.page[data-page="'+i+'"]');
    const settle = async () => { for(let i=0;i<4;i++) await new Promise(requestAnimationFrame); };
    const go = async i => { window.pmGotoPage(i); await settle(); };
    const out = {pages: +id("page_total").innerText, marks:+id("ann_count").innerText, jumps:[]};
    for (const i of [571,1673,41,2988,2001,2753]) {
      await go(i);
      if (!sheet(i)?.querySelector(".text-layer span")) throw new Error("unloaded page " + i);
      out.jumps.push([i,window.pmReaderSnapshot().page]);
    }
    const p = sheet(2753), word = p.querySelector(".text-layer span"), mark = p.querySelector(".hl");
    const rects = () => {
      const box = p.getBoundingClientRect();
      const bounds = p.querySelector(".hl").getBoundingClientRect();
      return [(bounds.left-box.left)*595/box.width,(bounds.top-box.top)*842/box.height,
              bounds.width*595/box.width,bounds.height*842/box.height];
    };
    out.before = rects();
    getSelection().selectAllChildren(word);
    const timings = [];
    for (let r=0;r<5;r++) {
      const start = performance.now();
      for (let n=0;n<8;n++) id(n%2 ? "zoom_out" : "zoom_in").click();
      timings.push(performance.now()-start);
      await settle();
    }
    out.eightZoomMedianMs = timings.sort((a,b)=>a-b)[2];
    id("zoom_in").click();
    await settle();
    out.retained = word.isConnected && mark.isConnected && getSelection().toString().trim()==="word";
    getSelection().removeAllRanges();
    out.after = rects();
    const bounds = p.querySelector(".hl").getBoundingClientRect();
    p.dispatchEvent(new MouseEvent("click",{bubbles:true,clientX:bounds.left+10,clientY:bounds.top+5}));
    await window.items.find(item => item.text?.includes("添加批注")).run();
    await settle();
    out.edit = p.querySelector(".hl.has-note")?.title;
    out.underline = p.querySelectorAll(".hl")[1].getBoundingClientRect().height;
    await go(0);
    await go(2753);
    out.reopened = sheet(2753).querySelector(".hl.has-note")?.title;
    await go(2999);
    out.lastVisible = sheet(2999).getBoundingClientRect().bottom > view.getBoundingClientRect().top;
    out.nodes = view.querySelectorAll(".page").length;
    out.loaded = view.querySelectorAll(".page[data-loaded]").length;
    out.side = id("ann_list").children.length;
    id("side").scrollTop = id("side").scrollHeight;
    await settle();
    out.more = id("ann_list").children.length;
    id("ann_list").lastElementChild.click();
    await settle();
    out.clicked = +id("page_no").value;
    return out;
  });
  console.log(JSON.stringify(data));
  assert.deepEqual(errors,[]);
  assert.equal(data.pages,3000);
  assert.equal(data.marks,9000);
  assert.ok(data.jumps.every(([a,b])=>a===b));
  assert.ok(data.loaded<25 && data.lastVisible);
  assert.equal(data.edit,"updated note");
  assert.equal(data.reopened,data.edit);
  assert.equal(data.underline,2);
  if (!baseline) {
    assert.ok(data.nodes<45 && data.side<300 && data.more>data.side);
    assert.ok(data.retained);
    assert.ok(Math.abs(data.clicked-Math.ceil(data.more/3))<=1);
    for (const geometry of [data.before,data.after]) {
      assert.ok(geometry.every((n,i)=>Math.abs(n-[50,80,140,12][i])<0.25));
    }
  }
  await page.close();
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM_PATH});
  try { await check(browser); } finally { await browser.close(); }
})().catch(err => { console.error(err); process.exitCode = 1; });
