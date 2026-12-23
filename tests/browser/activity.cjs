// Only run against the disposable research-flow server. No service is called by a task click here.
const assert = require("node:assert/strict");

module.exports = async function checkActivity(page, base, shot) {
  const button = page.locator("#activity_fab");
  const panel = page.locator("#activity_panel");
  const ai = page.locator("#ai_fab");
  await page.goto(base + "/tracking/brief");
  await page.waitForSelector("#activity_count:not([hidden])");
  assert.equal(await page.innerText("#activity_count"), "2");
  const positions = () => page.evaluate(() => {
    const b = document.getElementById("activity_fab").getBoundingClientRect();
    const a = document.getElementById("ai_fab").getBoundingClientRect();
    const p = document.getElementById("activity_panel").getBoundingClientRect();
    return {gap:a.left-b.right, center:Math.abs(a.top+a.height/2-b.top-b.height/2),
      buttonInside:b.left >= 0 && b.right <= innerWidth && b.bottom <= innerHeight,
      panelInside:p.left >= 0 && p.top >= 0 && p.right <= innerWidth && p.bottom <= innerHeight,
      overlap:a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom};
  });
  const first = await positions();
  assert(first.gap >= 7 && first.gap <= 11 && first.center <= 1, JSON.stringify(first));
  await button.click();
  const running = panel.locator('[data-state="running"]');
  await running.waitFor();
  assert.equal(await running.locator("progress").getAttribute("max"),"120");
  assert((await running.innerText()).includes("56 / 120"));
  assert.equal(await panel.locator('[data-state="queued"] progress').count(),0);
  assert.match(await running.getAttribute("href"),/^\/\?id=1$/);
  await shot("activity");
  await page.evaluate(() => document.documentElement.dataset.appearance = "dark");
  for (const width of [1440,980,760,545,390,330]) {
    await page.setViewportSize({width,height:795});
    await page.waitForTimeout(100);
    const pos = await positions();
    assert(pos.buttonInside && pos.panelInside && !pos.overlap, JSON.stringify({width,pos}));
    assert(await panel.evaluate(n => n.scrollWidth <= n.clientWidth+1));
    if (width === 390) await shot("activity-small");
  }
  await page.setViewportSize({width:1440,height:915});
  await panel.locator("[data-activity-view=recent]").click();
  await panel.locator('[data-state="error"]').waitFor();
  assert(!(await panel.innerText()).includes("private demo failure"));
  await shot("activity-recent");
  await page.keyboard.press("Escape");
  assert(!(await panel.isVisible()));
  assert(await button.evaluate(n=>document.activeElement===n));
  await page.evaluate(() => document.documentElement.dataset.appearance = "light");
  // Move AI away from the default anchor, then restore it without persisting user data.
  const a = await ai.boundingBox();
  await page.mouse.move(a.x+20,a.y+18);
  await page.mouse.down();
  await page.mouse.move(a.x-290,a.y-140,{steps:10});
  await page.mouse.up();
  await page.waitForTimeout(180);
  const moved = await ai.boundingBox();
  assert(Math.abs(moved.x - a.x + 310) < 1 && Math.abs(moved.y - a.y + 158) < 1);
  assert(!(await positions()).overlap);
  assert(await button.evaluate(n => innerWidth-n.getBoundingClientRect().right < 23));
  // Drag over the sidebar icon, away from it and into the bottom corner.
  // A native image drag underneath must not interrupt the next movement.
  for (const [x,y] of [[1,1],[1439,1],[1439,914],[a.x-290,a.y-140]]) {
    const r=await ai.boundingBox();
    await page.mouse.move(r.x+20,r.y+18);
    await page.mouse.down();
    await page.mouse.move(x,y,{steps:4});
    await page.mouse.up();
    const end=await ai.boundingBox();
    assert(Math.abs(end.x-Math.min(1440-8-end.width,Math.max(8,x-20)))<1);
    assert(Math.abs(end.y-Math.min(915-8-end.height,Math.max(8,y-18)))<1);
  }
  await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  assert(!(await positions()).overlap);
  await ai.click();
  await page.waitForSelector("#ai_drawer:not([hidden])");
  await page.waitForTimeout(120);
  assert(await button.evaluate(n => n.getBoundingClientRect().right < document.getElementById("ai_drawer").getBoundingClientRect().left));
  await page.setViewportSize({width:390,height:795});
  await button.waitFor({state:"hidden"});
  await page.click("#ai_drawer_close");
  await button.waitFor();
  await page.setViewportSize({width:1440,height:915});
  await page.evaluate(() => localStorage.removeItem("pm_ai_position"));
  // A transient error must leave the panel usable without replaying any job.
  await page.route(base + "/api/activity?details=true",r => r.fulfill({status:503,body:"unavailable"}),{times:1});
  await button.click();
  await page.locator("#activity_error:not([hidden])").waitFor();
  await page.click("#activity_retry");
  await running.waitFor();
  await page.click(".sig-stat");
  assert(!(await panel.isVisible()));
  await button.click();
  await running.waitFor();
  await page.evaluate(() => window.pmSaveBeforeQuit = async () => false);
  await running.click();
  assert(page.url().endsWith("/tracking/brief") && await panel.isVisible());
  await page.keyboard.press("Escape");
  await page.goto(base + "/?id=1");
  await page.click('[data-action="toggle-chat"]');
  await page.waitForFunction(() => {
    const chat = document.querySelector("[data-paper-chat-drawer]:not([hidden])");
    const box = document.getElementById("activity_fab").getBoundingClientRect();
    return chat && box.width && box.right < chat.getBoundingClientRect().left;
  });
  await page.click('[data-action="close-chat"]');
  await page.waitForFunction(() => innerWidth-document.getElementById("activity_fab").getBoundingClientRect().right < 23);
  await page.goto(base + "/guide");
  await button.click();
  await panel.locator("[data-activity-view=recent]").click();
  const review = panel.locator('a[href*="&review="]');
  await review.waitFor();
  await review.click();
  await page.waitForURL(/memory\?project=1.*review=/);
  await page.locator(".mem-compare q").nth(5).waitFor({state:"attached"});
  assert.equal(await page.locator(".mem-compare q").count(),6);
  await page.click("#mem-close");
  const released = await page.request.post(base + "/fixture/finish");
  assert(released.ok());
  await page.goto(base + "/tracking/brief");
  await button.click();
  await panel.locator('[data-activity-view=recent][aria-pressed=true]').waitFor();
  await panel.locator("[data-activity-view=current]").click();
  assert.equal(await panel.locator(".activity-item").count(),0);
  assert(!(await page.locator("#activity_count").isVisible()));
  await page.keyboard.press("Escape");
  console.log(JSON.stringify({tasks:"ok", widths:6, centerError:first.center, gap:first.gap,
    retryRead:true, dragAI:true, drawer:true, paperChat:true, unsavedGuard:true, reviewLink:true}));
};
