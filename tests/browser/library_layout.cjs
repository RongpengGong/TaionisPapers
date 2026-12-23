// Check the resizable library panes with synthetic text only.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");
const root = path.resolve(__dirname, "../../src/papermap");

async function check(browser) {
  const page = await browser.newPage({ viewport: {width: 1320, height: 860} });
  await page.route("**/*", route => route.abort());
  await page.setContent('<!doctype html><html data-native-glass lang="zh-CN"><body class="app">' +
    '<div style="width:240px" id="list"><section class="today"><div class="today-tabs"></div></section></div>' +
    '<div class="side-col" style="flex:none;width:323px"><div class="tabs"></div></div></body></html>');
  for (const file of ["style.css", "themes.css", "desktop.css"]) {
    await page.addStyleTag({path: path.join(root, "web/static", file)});
  }
  for (const lang of ["zh-CN", "zh-TW", "en", "de"]) {
    const labels = lang === "zh-CN" ? {} : require(path.join(root, "locales", lang + ".json"));
    for (const width of [176, 202, 240, 302, 405]) {
      const result = await page.evaluate(({lang, labels, width}) => {
        document.documentElement.lang = lang;
        document.getElementById("list").style.width = width + "px";
        const box = document.querySelector(".today-tabs");
        box.replaceChildren(...["新文献", "今天读什么", "做了什么"].map((text, i) => {
          const btn = document.createElement("button");
          btn.textContent = labels[text] || text;
          if (!i) btn.append(Object.assign(document.createElement("i"), {textContent: "3"}));
          return btn;
        }));
        const buttons = Array.from(box.children);
        const area = box.getBoundingClientRect();
        return {
          clipped: buttons.some(b => b.scrollWidth > b.clientWidth + 1 || b.scrollHeight > b.clientHeight + 1 ||
            b.getBoundingClientRect().right > area.right + 1),
          rows: new Set(buttons.map(b => b.offsetTop)).size,
        };
      }, {lang, labels, width});
      assert.equal(result.clipped, false, lang + " at " + width);
      if (lang.startsWith("zh") && width >= 240) assert.equal(result.rows, 1, lang + " at " + width);
    }
  }
  const fits = await page.evaluate(() => {
    document.documentElement.lang = "zh-CN";
    const tabs = document.querySelector(".side-col .tabs");
    tabs.replaceChildren(...["卡片", "我的笔记", "译文对照", "变化", "图片", "文件与日志"].map(textContent =>
      Object.assign(document.createElement("button"), {className:"tab", textContent})));
    return {visible:tabs.clientWidth, needed:tabs.scrollWidth};
  });
  assert.ok(fits.needed <= fits.visible + 1, JSON.stringify(fits));
  console.log("20 localized activity layouts and 6 reading tabs passed.");
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM_PATH});
  try { await check(browser); } finally { await browser.close(); }
})().catch(err => { console.error(err); process.exitCode = 1; });
