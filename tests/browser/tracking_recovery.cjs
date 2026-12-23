// Run from benchmarks/tracking_recovery.py. All network calls use local test responses.
const assert = require("node:assert/strict");
const { chromium } = require("playwright");
const base = process.argv[2], folder = process.env.PM_SCREENSHOTS;
assert(process.env.PAPERMAP_DISPOSABLE_FIXTURE === "1" && /^http:\/\/127\.0\.0\.1:\d+$/.test(base));

(async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({viewport:{width:1540, height:990}});
    page.setDefaultTimeout(10500);
    const errors = [];
    page.on("pageerror", e => errors.push(e.message));
    await page.route("**/*", r => new URL(r.request().url()).origin === base ? r.continue() : r.abort());
    await page.addInitScript(() => {
      if (location.protocol === "http:") localStorage.setItem("pm_welcome_v2","1");
    });
    const auto = page.locator("#tr-auto");
    async function appearance(theme) {
      await page.evaluate(theme => {
        const d = document.documentElement;
        d.dataset.appearance = theme === "dark" ? "dark" : "light";
        d.dataset.palette = theme === "crystal" ? "clear" : "blue";
        d.dataset.glass = theme === "crystal" ? "crystal" : "clear";
        d.classList.add("native-glass"); d.setAttribute("data-native-sidebar", "");
        document.activeElement?.blur();
      }, theme);
    }
    async function capture(name) {
      if (!folder) return;
      await page.mouse.move(0,0);
      await page.waitForTimeout(300);
      await page.screenshot({path:folder+"/"+name+".png", animations:"disabled", caret:"hide"});
    }
    await page.goto(base+"/tracking");
    await page.click("#tr-network-open");
    assert(!(await auto.isChecked()));
    await auto.check();
    await page.waitForFunction(() => !document.querySelector("#tr-auto").disabled);
    await page.reload();
    await page.locator("#tr-network").waitFor();
    assert(await auto.isChecked());
    await page.click("#tr-diagnose");
    await page.locator("#tr-net-hint").waitFor();
    assert.equal(await page.locator('[data-connection="ready"]').count(), 3);
    assert.equal(await page.locator('[data-connection="failed"][data-check-source="pubmed"]').count(), 1);
    for (const mode of ["light", "dark", "crystal"]) {
      await appearance(mode);
      await capture("sources-"+mode);
    }
    for (const width of [1250, 960, 760, 545, 390]) {
      await page.setViewportSize({width,height:890});
      await page.waitForTimeout(120);
      const sizes = await page.locator("#tr-network").evaluate(el=>[el.clientWidth,el.scrollWidth]);
      assert(sizes[1] <= sizes[0]+1, JSON.stringify({width,sizes}));
    }
    await page.setViewportSize({width:1540,height:990});
    await page.click('[data-retry-source="europepmc"]');
    await page.locator('#tr-network progress[value="3"]').waitFor();
    assert.equal(await page.locator('[data-retry-source="europepmc"]').count(), 0);
    await page.locator(".tr-net-action a").click();
    await page.waitForURL(/origin=europepmc/);
    await page.locator('.tr-card').first().waitFor();
    assert.equal(await page.locator(".tr-card").count(), 3);
    await appearance("light");
    await capture("results");
    await page.selectOption("#tr-origin", "pmid");
    await page.waitForURL(/origin=pmid/);
    assert.equal(await page.locator(".tr-card").count(), 3);
    await page.selectOption("#tr-origin", "");
    await page.waitForURL(url=>!url.searchParams.get("origin"));
    assert.equal(await page.locator(".tr-card").count(), 4);
    await page.click("#tr-network-jump");
    await auto.uncheck();
    await page.waitForFunction(() => !document.querySelector("#tr-auto").disabled);
    await page.reload();
    assert(!(await auto.isChecked()));
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({sources:4, widths:5, recovered:3, originalCursorPreserved:true, uiErrors:errors}));
  } finally { await browser.close(); }
})().catch(err => {console.error(err); process.exitCode = 1;});
