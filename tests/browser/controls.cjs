// Optional desktop layout regression suite. Run via benchmarks/research_flow.py --layout only.
const assert=require("node:assert/strict");
const { chromium }=require("playwright");
const base=process.argv[2];
assert(process.env.PAPERMAP_DISPOSABLE_FIXTURE==="1" && /^http:\/\/127\.0\.0\.1:\d+$/.test(base));
const appearance=process.env.PM_LAYOUT_DARK==="1"?"dark":"light";
const height=Number(process.env.PM_LAYOUT_HEIGHT||920);
const widths=[1740,1420,1230,1140,960,900,820,717,700,620,560,480,412,390,375,350,330];
const routes=new Set([
  "/", "/?id=2", "/?c=trial&id=1", "/?c=trial&id=4", "/reader/1", "/reader/1?embed=1", "/reader/2",
  "/tracking", "/tracking?lens=1", "/tracking?focus=1&lens=1", "/tracking?focus=1&lens=0",
  "/tracking?status=new&lens=1", "/tracking?status=new&lens=0", "/tracking?status=later",
  "/tracking?origin=pmid&all=1", "/tracking?candidate=11", "/tracking/brief",
  "/projects", "/projects?archived=1", "/project/1", "/memory", "/memory?project=1",
  "/write", "/write?scope=p:1", "/workbench", "/evidence", "/evidence?question=1",
  "/search", "/search?q=sample", "/compare", "/compare?ids=1,2", "/study?ids=1,2",
  "/squads", "/squads/settings", "/squads/member/new", "/squads/team/new", "/squad/1",
  "/meetings", ...["general","weekly","group","seminar","design","writing"].map(s=>"/meetings?space="+s),
  "/qa", "/assistant", "/trial/tidy", "/reading-marks", "/notes", "/digest", "/digest?period=last",
  "/review", "/review?status=new", "/awaiting", "/clips", "/figures", "/resources", "/events",
  "/citecheck", "/citations", "/map", "/concepts", "/fields", "/skills", "/taxonomy", "/handbooks",
  "/costs", "/backup/portable", "/zotero", "/feedback", "/guide", "/extensions/guide", "/status", "/settings"
]);

// Use the control inside a captioned label, not the outer label's center.
// The vertical overlap test lets narrow toolbars wrap into separate rows.
function measure() {
  const selector="button,select,input:not([type=hidden],[type=file]),a.button,a.ghost-btn,a[role=button],a.tab,.tr-tab";
  const bounds=n=>n.getBoundingClientRect();
  const shown=n=>n && n.getClientRects().length && bounds(n).width && bounds(n).height &&
    getComputedStyle(n).visibility!=="hidden" && !["absolute","fixed"].includes(getComputedStyle(n).position);
  const name=n=>n.id||n.className||n.localName;
  const rows=new Set(), issues=[];
  let pairs=0, maxDelta=0;
  for(const n of document.querySelectorAll(selector)) {
    if(!shown(n))continue;
    if(n.localName==="button" && n.scrollWidth>n.clientWidth+4 && n.clientWidth && getComputedStyle(n).overflowX!=="hidden")
      issues.push(["button",name(n),n.scrollWidth-n.clientWidth]);
    let p=n.parentElement;
    for(let i=0;p && i<4;i++,p=p.parentElement) {
      if(p.matches("body,main,.content"))break;
      const s=getComputedStyle(p);
      if(s.display.includes("flex")||s.display.includes("grid")) {
        if(s.display.includes("grid")||s.flexDirection.startsWith("row"))rows.add(p);
        break;
      }
      if(p.matches("section,article,.card,dialog,form")&&!p.matches(".inline-form"))break;
    }
  }
  for(const row of rows) {
    const cells=Array.from(row.children).filter(shown).flatMap(c=>{
      if(c.matches(selector))return c;
      if(c.matches("label,form,.grow,span,div,nav,.tr-filters")&&c.childElementCount<=15) {
        const controls=Array.from(c.querySelectorAll(selector)).filter(shown);
        if(controls.length===1 && bounds(c).height<=bounds(controls[0]).height+42)return controls[0];
        // Check the inner controls against the outside cells only for a single line.
        // A wrapped group centers the whole group, not just its first button.
        if(controls.length>1&&getComputedStyle(c).display.includes("flex")) {
          const tops=controls.map(n=>bounds(n).top);
          if(Math.max(...tops)-Math.min(...tops)<12)return controls;
          return [];
        }
        if(controls.length>1 && bounds(c).height<55)return controls[0];
      }
      if(c.matches("h1,h2,h3,h4,label,a,span,b,strong,small")&&bounds(c).height<=38 &&
          (c.innerText?.trim()||c.querySelector("svg")))return c;
    }).filter(Boolean);
    for(let i=0;i<cells.length;i++)for(let j=i+1;j<cells.length;j++) {
      const first=cells[i], second=cells[j];
      if(!first.matches(selector)&&!second.matches(selector))continue;
      const a=bounds(first), b=bounds(second);
      if(Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top)<Math.min(7,Math.min(a.height,b.height)*.32))continue;
      const x=Math.min(a.right,b.right)-Math.max(a.left,b.left);
      const delta=Math.abs(a.top+a.height/2-b.top-b.height/2);
      pairs++;
      maxDelta=Math.max(maxDelta,delta);
      if(delta>1||x>1)issues.push(["row",name(row),name(first),name(second),delta,x]);
    }
  }
  // Skip independent scrollers, PDF page-number gutters and author-supplied Markdown.
  for(const n of document.querySelectorAll("body,.content,main,.card,dialog[open],main :is(div,form,section,article,nav,header,footer,fieldset,h1,h2,h3,label)")){
    if(!n.clientWidth||n.scrollWidth<=n.clientWidth+3||!shown(n))continue;
    if(n.matches("#pages .page,.md,.md *,.table-wrap,.code,.paper-main,.workspace,.reader,.wb-diff-scroll,.today-part,.chat-log,.reader-scroll,.nav"))continue;
    const mode=getComputedStyle(n).overflowX;
    if(["hidden","clip"].includes(mode)||mode!=="visible"&&!n.matches("body,main,.content,dialog"))continue;
    issues.push(["width",name(n),n.scrollWidth-n.clientWidth]);
  }
  for(const n of document.querySelectorAll(".qa-history .qa-h .qa-del")) {
    const item=bounds(n.closest(".qa-h")),button=bounds(n);
    if(!item.height||!button.height)continue;
    const delta=Math.abs(item.top+item.height/2-button.top-button.height/2);
    if(delta>1)issues.push(["history",delta]);
  }
  // Bottom rows must be reachable, including in pages whose scroll pane is
  // inside main. Hit-test both layers, so modal dialogs and clipped rows count
  // only when the floating control actually intercepts clicks.
  const fabs="#activity_fab,#ai_fab";
  const floating=Array.from(document.querySelectorAll(fabs)).filter(n=>n.getClientRects().length&&getComputedStyle(n).visibility==="visible");
  if(floating.length) {
    const panes=[...document.querySelectorAll("main,.qa-layout,.qa-main,.qa-history,.mr-main,.wb,.wb-right,.wb-left,#reading-panel,.panel-split,.side-scroll,.mem-focus,.awaiting-pdf")]
      .filter(n=>n.scrollHeight>n.clientHeight&&["auto","scroll"].includes(getComputedStyle(n).overflowY));
    const positions=panes.map(n=>n.scrollTop);
    for(const n of panes)n.scrollTop=n.scrollHeight;
    for(const fab of floating) {
      const b=bounds(fab);
      const blocked=new Set();
      for(let y=b.top+4;y<b.bottom;y+=8)for(let x=b.left+4;x<b.right;x+=8) {
        const layers=document.elementsFromPoint(x,y);
        if(!fab.contains(layers[0]))continue;
        const target=layers.find(n=>!n.closest(fabs))?.closest("button,a,summary,input,textarea,select,[role=button]");
        if(target?.closest("main"))blocked.add(target);
      }
      for(const n of blocked)issues.push(["covered",name(fab),name(n.parentElement),name(n)]);
    }
    panes.forEach((n,i)=>n.scrollTop=positions[i]);
  }
  const detail=document.querySelector("#detail");
  if(detail?.querySelector(".trial-notice")&&detail.scrollHeight>detail.clientHeight+1)
    issues.push(["clipped trial panel",detail.scrollHeight-detail.clientHeight]);
  const actions=document.querySelector(".import-row");
  if(shown(actions)&&actions.scrollWidth>actions.clientWidth+1)
    issues.push(["clipped import actions",actions.scrollWidth-actions.clientWidth]);
  return {issues,pairs,maxDelta};
}

(async()=>{
  const browser=await chromium.launch();
  try {
    const ctx=await browser.newContext({viewport:{width:1490,height}, reducedMotion:"reduce"});
    await ctx.route("**/*",route=>new URL(route.request().url()).origin===base ?route.continue():route.abort());
    const page=await ctx.newPage(), failures=[];
    await page.addInitScript(()=>{
      if(window!==window.top)return; // Sandbox previews have no storage or desktop bridge.
      localStorage.setItem("pm_welcome_v2","1");
      window.pmDesktop={engine:"tauri",label:"main"};
    });
    page.setDefaultTimeout(7500);
    page.on("pageerror",err=>failures.push([page.url().slice(base.length),err.message]));
    async function prepare() {
      await page.evaluate(()=>document.fonts.ready);
      await page.addStyleTag({content:"*,*::after,*::before {transition-duration:0s!important;animation-duration:0s!important;}"});
      await page.evaluate(look=>{
        const d=document.documentElement;
        d.classList.add("native-glass"); d.setAttribute("data-native-sidebar",""); d.dataset.appearance=look;
      },appearance);
    }
    let cases=0,pairs=0,maxDelta=0;
    for(const url of routes) {
      await page.setViewportSize({width:1490,height});
      const response=await page.goto(base+url);
      assert(response.ok(),url+" "+response.status());
      await prepare();
      if(url.startsWith("/?c=trial")) {
        await page.waitForSelector(".trial-notice");
        await page.waitForSelector(url.endsWith("4")?".aw-drop":".paper-workbench .pdf-col");
        await page.waitForSelector("#activity_count:not([hidden])");
      }
      if(url==="/squad/1")await page.waitForSelector("#sq_cap");
      if(url==="/squads")await page.waitForSelector(".squad-runs");
      if(url==="/trial/tidy")await page.waitForSelector(".tidy-actions");
      if(url==="/awaiting")await page.waitForSelector(".awq-step");
      if(url==="/review")await page.waitForSelector(".vcheck-head");
      if(url==="/settings") {
        const links=await page.locator("a[data-settings-link]").evaluateAll(ns=>ns.map(n=>n.getAttribute("href")));
        for(const link of links)routes.add(link);
      }
      const states=url==="/tracking?lens=1"?["main","network","dialog"]:
        url==="/review"?["main","new-field"]:
        url==="/write?scope=p:1"?["main","sources","draft","revision"]:["main"];
      for(const state of states) {
        if(state==="network")await page.locator("#tr-network-open").click();
        if(state==="dialog")await page.locator("#tr-lens-open").evaluate(n=>n.click());
        if(state==="new-field") {
          await page.click("[data-pf-open]");
          await page.waitForSelector(".pf-form-foot");
        }
        if(state==="sources") {
          await page.fill("#w_topic","Synthetic draft");
          await page.click("#w-select summary");
          await page.waitForSelector("#w-choices input");
        }
        if(state==="draft"||state==="revision") {
          await page.setViewportSize({width:1490,height});
          if(state==="draft") {
            await page.click("#w-local");
            await page.waitForSelector('#w-raw:read-write');
          } else {
            await page.fill("#w-raw","Sample [P1].");
            await page.click("#w-save");
            await page.waitForSelector('.write-tools a[href^="/write?id="]');
          }
          await prepare();
        }
        for(const width of widths) {
          await page.setViewportSize({width,height});
          await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
          const result=await page.evaluate(measure);
          if(result.issues.length)failures.push([url,state,width,result.issues.slice(0,4)]);
          maxDelta=Math.max(maxDelta,result.maxDelta);
          pairs+=result.pairs;
          cases++;
        }
      }
    }
    console.log(JSON.stringify({layout:failures.length?"check":"ok",appearance,routes:routes.size,widths,height,cases,pairs,maxDelta,
      issues:failures.length}));
    assert.equal(failures.length,0,JSON.stringify(failures.slice(0,12)));
  } finally {await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
