// Called from reading_workspace.cjs on the offline upgrade fixture only.
const assert = require("node:assert/strict");

module.exports = async function chatHistory(ctx, base, pid) {
  assert(process.env.PAPERMAP_DISPOSABLE_FIXTURE === "1" && /^http:\/\/127\.0\.0\.1:\d+$/.test(base));
  const page = await ctx.newPage();
  const endpoint = "/api/paper/" + pid + "/chat";
  const history = {id: 1, role: "assistant", content: "Demo", html: '<p>Local history <a class="chat-page" data-page="2">p.2</a></p>'};
  let catalogs = 0, reads = 0, writes = 0, release, finishRefresh;
  const delayed = new Promise(resolve => { release = resolve; });
  const refreshing = new Promise(resolve => { finishRefresh = resolve; });
  const models = [
    {key:"main", label:"Main", ready:true, efforts:["low"]},
    {key:"test|paper", label:"Other", ready:true, efforts:["low","high"]},
  ];
  await page.route(base + endpoint + "**", async route => {
    const req = route.request(), url = new URL(req.url());
    if (req.method() !== "GET") {
      writes++;
      return route.fulfill({status:403, json:{ok:false}});
    }
    const part = url.searchParams.get("part");
    if (part === "models") {
      catalogs++;
      if (catalogs === 1) {
        await delayed;
        return route.fulfill({status:503, json:{ok:false}});
      }
      if (catalogs === 3) await refreshing;
      return route.fulfill({json:{ok:true, models}});
    }
    if (part !== "history") return route.fulfill({status:400, json:{ok:false}});
    reads++;
    const res = await route.fetch();
    const data = await res.json();
    assert(data.ok && !("models" in data));
    return route.fulfill({json:{...data, messages:[history], model:"test|paper", effort:"high"}});
  });
  try {
    await page.goto(base + "/?id=" + pid, {waitUntil:"domcontentloaded"});
    await page.locator("#reading-panel[data-paper='" + pid + "']").waitFor();
    assert(await page.evaluate(id => window.pmChatAsk(id, "Quoted text", 2), pid));
    const box = page.locator("#reading-panel [data-chat]");
    const model = box.locator("[data-chat-model]");
    const input = box.locator("[data-chat-text]");
    await box.locator('.chat-page[data-page="2"]').waitFor();
    await box.locator("[data-chat-model]:disabled").waitFor();
    await input.fill("Unsent draft");
    await box.locator("[data-chat-send]").click();
    await box.locator("[data-chat-end]").click();
    await box.locator("[data-group-deep]").click();
    await page.locator('#reading-panel [data-action="close-chat"]').click();
    await page.locator('#reading-panel [data-action="toggle-chat"]').click();
    await model.waitFor();
    assert.equal(reads, 1);
    assert.equal(catalogs, 1);
    assert.equal(writes, 0);
    release();
    await box.locator("[data-chat-model]:enabled").waitFor();
    assert.equal(await model.inputValue(), "");
    await model.focus();
    await box.locator('[data-chat-model] option[value="test|paper"]').waitFor({state:"attached"});
    assert.equal(await model.inputValue(), "test|paper");
    assert.equal(await box.locator("[data-chat-effort]").inputValue(), "high");
    assert.equal(await input.inputValue(), "Unsent draft");
    assert.match(await box.locator("[data-chat-quote-text]").textContent(), /Quoted text/);
    assert.equal(await box.locator(".chat-msg.assistant").count(), 1);
    assert.equal(catalogs, 2);
    // Let the catalog expire on this page and change the selection while
    // refresh is pending. The initial transcript preference must not win again.
    const refresh = page.waitForRequest(r => r.url().startsWith(base + endpoint + "?part=models"));
    await box.evaluate(el => {
      const now = Date.now;
      try {
        Date.now = () => now() + 31000;
        window.testRefresh = el._pmLoad();
      } finally { Date.now = now; }
    });
    await refresh;
    await model.selectOption("main");
    await box.locator("[data-chat-effort]").selectOption("low");
    finishRefresh();
    assert(await page.evaluate(() => window.testRefresh));
    assert.equal(await model.inputValue(), "main");
    assert.equal(await box.locator("[data-chat-effort]").inputValue(), "low");
    assert.equal(await input.inputValue(), "Unsent draft");
    assert.equal(catalogs, 3);
    assert.equal(reads, 1);
    assert.equal(writes, 0);
    console.log(JSON.stringify({history_before_catalog:true, draft:true, quote:true, retry:true, selection:true, unsolicited_writes:writes}));
  } finally {
    release();
    finishRefresh();
    await page.close();
  }
};
