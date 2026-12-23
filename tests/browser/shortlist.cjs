// Offline selection, review and responsive layout on an existing, scored library.
const fs=require("node:fs"), path=require("node:path"), assert=require("node:assert/strict");
const measure=fs.readFileSync(path.join(__dirname,"tracking_layout.js"),"utf8");

module.exports = async function shortlist(page, base, shot) {
  const widths=[1740,1440,1220,1140,980,840,760,545,390,330];
  const metrics=[];
  const posts=[];
  const record=r=>{if(r.method()==="POST"&&r.url().includes("/api/tracking/"))posts.push(new URL(r.url()).pathname);};
  page.on("request",record);
  const cards=page.locator(".tr-card");
  const resize=async width=>{
    await page.setViewportSize({width,height:915});
    await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  };
  const measureMode=async focused=>{
    await page.locator('#tracking[data-focus="'+(focused?1:0)+'"]').waitFor();
    assert.equal(await cards.count(),focused?5:25);
    for(const width of widths) {
      await resize(width);
      const m=JSON.parse(await page.evaluate(measure));
      assert(m.controls===6 && m.fields===3 && m.delta<=1 && m.heightDiff<=1 &&
        m.overlap<=1 && m.topDiff<=1 && !m.clipped.length, JSON.stringify(m));
      if(width>=1440)assert(m.pairs>=24,JSON.stringify(m));
      metrics.push(m);
      if(focused && (width===1440||width===545)) await shot(width===1440?"picks":"picks-small");
    }
    await resize(1440);
  };
  await page.evaluate(()=>localStorage.setItem("pm_tracking_lens","1"));
  await page.goto(base+"/tracking/brief");
  await page.locator("aside.sidebar a[href='/tracking?lens=1']").first().click();
  await page.waitForURL(/tracking\?lens=1$/);
  await measureMode(true);
  assert.equal(await page.locator(".tr-why").count(),5);
  assert.equal(await page.locator(".tr-abs[open]").count(),0);
  assert.equal(await page.locator(".tr-side details[open]").count(),0);
  assert.match(await cards.first().locator("[data-tr-title]").innerText(),/取样比较/);
  const first=await cards.first().getAttribute("id");
  await cards.first().locator(".tr-abs > summary").click();
  assert.match(await cards.first().locator("[data-tr-abs]").innerText(),/模拟图谱/);
  await page.locator('.tr-tools [href="#tr-weekly"]').click();
  await page.locator("#tr-weekly[open]").waitFor();
  await page.locator('.tr-tools [href="#tr-scoring"]').click();
  await page.locator("#tr-scoring[open] [data-newest]:enabled").waitFor();
  await page.click('[data-tr-status="new"]');
  await measureMode(false);
  await page.click("[data-tr-focus]");
  await page.locator('#tracking[data-focus="1"]').waitFor();
  await page.waitForLoadState("load");
  await page.selectOption("#tr-min","8");
  await page.waitForURL(u=>u.searchParams.get("min")==="8");
  await page.selectOption("#tr-origin","pmid");
  await page.waitForURL(u=>u.searchParams.get("origin")==="pmid");
  assert(await page.locator(".tr-card-head").evaluateAll(nodes=>nodes.length>0&&nodes.every(n=>n.innerText.includes("PMID"))));
  assert.equal(await page.locator('#tracking[data-focus="1"]').count(),1);
  assert.deepEqual(posts,[]);
  await page.goto(base+"/tracking?focus=1&lens=1");
  const n=await page.locator('[data-tr-status="new"] i').innerText();
  await page.route(base+"/api/tracking/brief",r=>r.fulfill({status:403,json:{ok:false,message:"Denied"}}),{times:1});
  await cards.first().locator("[data-tr-mark]").click();
  await page.locator("#"+first+" [data-tr-mark]:enabled").waitFor();
  assert.equal(await cards.count(),5);
  await cards.first().locator("[data-tr-mark]").click();
  await page.locator("#"+first).waitFor({state:"detached"});
  assert.equal(await cards.count(),4);
  assert.equal(await page.locator('[data-tr-status="new"] i').innerText(),n);
  assert.equal(new URL(await page.locator("[data-next-candidates]").evaluate(a=>a.href)).searchParams.get("offset"),"4");
  const seenGroup=await cards.evaluateAll(ns=>ns.map(n=>n.id));
  await page.click("[data-next-candidates]");
  await page.waitForURL(u=>u.searchParams.get("offset")==="4");
  assert(!(await cards.evaluateAll(ns=>ns.map(n=>n.id))).some(id=>seenGroup.includes(id)||id===first));
  // On slow boots the returned HTML may paint before tracking.js arrives.
  // Pause only the first script request and verify the early controls.
  let release;
  const gate=new Promise(resolve=>{ release=resolve; });
  await page.route("**/static/tracking.js?*",async route=>{ await gate; await route.continue(); },{times:1});
  const opening=page.click("[data-tr-show-read]");
  const undo=page.locator("#"+first+' [data-tr-mark][data-on="0"]');
  try {
    await undo.waitFor({state:"attached"});
    assert(await undo.isDisabled());
    assert(await page.locator("#tr-origin").isDisabled());
    assert(await cards.first().locator('[data-tact="later"]').isDisabled());
  } finally { release(); }
  await opening;
  await undo.click();
  await page.locator("#"+first+' [data-tr-mark][data-on="1"]').waitFor();
  await page.click("[data-tr-show-read]");
  await page.waitForURL(u=>!u.searchParams.has("read"));
  assert.equal(await cards.first().getAttribute("id"),first);
  assert.deepEqual(posts,Array(3).fill("/api/tracking/brief"));
  await page.click("#tr-lens-open");
  await page.locator("#tr-lens-dialog[open]").waitFor();
  for(const width of [1440,960,545,390,330]){
    await resize(width);
    const m=JSON.parse(await page.evaluate(measure));
    assert(!m.clipped.length,JSON.stringify(m));
  }
  await page.keyboard.press("Escape");
  await resize(1440);
  await page.evaluate(()=>localStorage.removeItem("pm_tracking_lens"));
  page.off("request",record);
  console.log(JSON.stringify({shortlist:"ok", widths, modes:2, dialogWidths:5, maxCenterError:Math.max(...metrics.map(m=>m.delta)),
    maxTopError:Math.max(...metrics.map(m=>m.topDiff)), maxHeightError:Math.max(...metrics.map(m=>m.heightDiff)),
    readUndo:true, pageShift:true, noScoring:true, rejectedMarkPreserved:true}));
};
