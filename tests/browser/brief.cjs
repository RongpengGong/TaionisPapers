// Called from research_flow.cjs in a disposable local browser session.
const assert = require("node:assert/strict");

module.exports = async function checkBrief(page, base, shot) {
  const box = page.locator("#signals");
  const first = page.locator(".sig-paper").first();
  const widths = [1440, 1150, 980, 840, 760, 545, 390, 330];
  const noOverflow = async selector => {
    const wide = await page.locator(selector).evaluateAll(nodes => nodes.filter(n =>
      n.clientWidth && n.scrollWidth > n.clientWidth+1).map(n => [n.className,n.clientWidth,n.scrollWidth]));
    assert.deepEqual(wide, [], "overflow at " + page.viewportSize().width + ": " + JSON.stringify(wide));
  };
  assert.match(await first.locator("[data-tr-title]").innerText(),/取样比较/);
  assert.equal(await box.locator(".tr-abs[open]").count(), 0);
  const midpoints = await page.locator(".sig-filter select, .sig-filter input, .sig-filter label span, .sig-filter button")
    .evaluateAll(ns => ns.map(n => { const r = n.getBoundingClientRect();return r.top+r.height/2; }));
  assert.equal(midpoints.length,7);
  assert(Math.max(...midpoints)-Math.min(...midpoints) <= 1, JSON.stringify(midpoints));
  await first.locator(".tr-abs > summary").click();
  assert.match(await first.locator("[data-tr-abs]").innerText(),/模拟图谱/);
  assert(!(await first.locator(".tr-abs-orig p").isVisible()));
  await first.locator(".tr-abs-orig summary").focus();
  await page.keyboard.press("Enter");
  await first.locator(".tr-abs-orig p").waitFor();
  assert.match(await first.locator(".tr-abs-orig p").innerText(), /sampling density/);
  await first.evaluate(n => n.scrollIntoView({block:"center"}));
  await shot("brief-expanded");
  await page.evaluate(() => document.documentElement.dataset.appearance = "dark");
  await shot("brief-dark");
  for (const width of widths) {
    await page.setViewportSize({width,height:885});
    await page.waitForTimeout(70);
    await noOverflow(".sig-page,.sig-topic,.sig-paper,.sig-filter,.sig-filter-actions,.sig-page .card,.tr-abs");
    if (width === 390) {
      await first.evaluate(n => n.scrollIntoView({block:"center"}));
      await shot("brief-small");
    }
  }
  await page.setViewportSize({width:1440,height:915});
  await page.evaluate(() => document.documentElement.dataset.appearance = "light");
  const id = await first.getAttribute("data-cand");
  const sig = await first.locator("[data-tr-title]").getAttribute("data-tr-sig");
  const url = await first.locator(":scope > a").getAttribute("href");
  await page.goto(base + url);
  const same = page.locator('#cand-' + id);
  assert.match(await same.locator("[data-tr-title]").innerText(), /取样比较/);
  assert.equal(await same.locator(".tr-abs[open]").count(),0);
  await same.locator(".tr-abs > summary").click();
  assert.match(await same.locator("[data-tr-abs]").innerText(), /模拟图谱/);

  // Simulate a missing translation at first paint. Failed requests must leave the
  // original usable. Retry updates only that row and retains the expanded source.
  let sent, reads = 0;
  await page.route(base + "/tracking/brief",async route => {
    const response = await route.fetch();
    const html = (await response.text())
      .replace(/<p class="tr-title-tr"[^>]+>[^<]+<\/p>/,
        '<p class="tr-title-tr" lang="zh" data-tr-title data-tr-sig="' + sig + '" hidden data-tr-pending></p>')
      .replace(/<p class="tr-abs-tr"[^>]+>[^<]+<\/p>\s*<details class="tr-abs-orig">[\s\S]*?<p lang="en">([^<]+)<\/p><\/details>/,
        '<p lang="en" data-abs-orig>$1</p>');
    await route.fulfill({response,body:html});
  },{times:1});
  await page.route(base + "/api/tracking/translations?ids=*", async route => {
    reads++;
    assert.equal(new URL(route.request().url()).searchParams.get("ids"),id);
    const items = {[id]:{sig:reads === 1 ? "outdated" : sig,title:"新译题 <b>甲</b>",abstract:"补齐的摘要"}};
    await route.fulfill({json:{running:false,items}});
  }, {times:2});
  await page.route(base + "/api/tracking/translate",async route => {
    sent = route.request().postDataJSON().ids;
    await route.fulfill({json:{ok:true,started:true}});
  },{times:1});
  await page.goto(base + "/tracking/brief");
  await page.waitForSelector("[data-tr-retry] button");
  assert(!(await first.locator("[data-tr-title]").isVisible()));
  await first.locator(".tr-abs > summary").click();
  await first.locator("[data-abs-orig]").waitFor();
  await page.click("[data-tr-retry] button");
  await first.locator("[data-tr-abs]").waitFor();
  assert.equal(await first.locator("[data-tr-title]").innerText(),"新译题 <b>甲</b>");
  assert.equal(await first.locator("[data-tr-title] b").count(),0);
  assert.equal(await first.locator("[data-tr-abs]").innerText(),"补齐的摘要");
  assert(await first.locator(".tr-abs-orig p").isVisible());
  assert.deepEqual(sent,[Number(id)]);
  assert.equal(reads,2);

  let requests = 0;
  page.on("request", r => {if (r.url().endsWith("/api/status/storage")) requests++;});
  await page.goto(base + "/status");
  assert.equal(requests,0);
  await page.click("#space-toggle");
  await page.waitForSelector("#space-info[data-ready]");
  await page.locator("#space-info").evaluate(n => n.scrollIntoView({block:"center"}));
  await shot("storage");
  for (const width of widths) {
    await page.setViewportSize({width,height:885});
    await page.waitForTimeout(70);
    await noOverflow(".status-page,.status-row,.space-info,.space-sizes,.status-hero");
  }
  await page.click("#space-toggle");
  await page.click("#space-toggle");
  assert.equal(requests,1);
  await page.setViewportSize({width:1440,height:915});
  await page.goto(base + "/tracking/brief");
  console.log(JSON.stringify({brief:"ok", widths, maxCenterError:Math.max(...midpoints)-Math.min(...midpoints),
    translationRetry:reads===2, sourcePreserved:true, storageRequests:requests}));
};
