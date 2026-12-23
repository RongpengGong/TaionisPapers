// Run by both desktop benchmark engines on a disposable library.
// Inspect actual painted properties. Checking data attributes alone cannot
// catch a later stylesheet covering an otherwise enabled theme.
(() => {
  const root = document.documentElement;
  const previous = [...root.attributes].map(a => [a.name, a.value]);
  const find = s => document.querySelector(s);
  const css = s => getComputedStyle(find(s));
  const assert = (ok, reason) => { if (!ok) throw Error("Workspace appearance: " + reason); };
  const ctx = document.createElement("canvas").getContext("2d", {willReadFrequently:true});
  const alpha = s => {
    ctx.clearRect(0,0,1,1);
    ctx.fillStyle = css(s).backgroundColor;
    ctx.fillRect(0,0,1,1);
    return ctx.getImageData(0,0,1,1).data[3] / 255;
  };
  const report = {levels:0, native_sidebar:false, reduced:false, wallpaper:false};
  try {
    root.removeAttribute("data-sidebar-collapsed");
    root.setAttribute("data-native-sidebar","");
    assert(css(".library-sidebar-button").display === "none","duplicate sidebar switch");
    const parts = ["#q","#status_filter","#export_btn"].map(s => find(s).getBoundingClientRect());
    assert(parts[1].width >= 85 && parts[0].width >= 75 && parts[2].width >= 24,"hidden search controls");
    assert(Math.max(...parts.map(x=>x.top))-Math.min(...parts.map(x=>x.top)) < 4,"split search controls");
    root.removeAttribute("data-native-sidebar");
    assert(css(".library-sidebar-button").display !== "none","missing fallback switch");
    report.native_sidebar = true;
    const reduced = matchMedia("(prefers-reduced-transparency:reduce), (prefers-contrast:more), (forced-colors:active)").matches;
    if (!reduced) {
      root.removeAttribute("data-bg");
      root.removeAttribute("data-reduce-glass");
      root.dataset.palette = "clear";
      root.dataset.appearance = "light";
      for (const [level,value] of Object.entries({mist:.83,balanced:.49,clear:.12,crystal:.01})) {
        root.dataset.glass = level;
        for (const selector of [".sidebar","#main_content"]) {
          assert(Math.abs(alpha(selector)-value)<.015,selector+" lost "+level);
          assert(css(selector).backgroundImage.includes("gradient"),selector+" needs highlights");
        }
        report.levels++;
      }
      for (const selector of [".nav-group-head",".panel-head",".list-head",".seg[data-read]",".side-col .tabs"]) {
        assert(css(selector).boxShadow !== "none" && css(selector).backgroundImage.includes("gradient"),
               selector+" lost shading");
      }
      const clear = css("body").backgroundImage;
      root.dataset.palette="tide";
      assert(clear !== css("body").backgroundImage,"palette did not reach reading area");
      root.dataset.appearance = "dark";
      assert(Math.abs(alpha("#main_content")-.01)<.015,"dark material");
      root.setAttribute("data-bg","");
      root.style.setProperty("--bg-image","linear-gradient(120deg,teal,blue)");
      root.style.setProperty("--bg-veil","37%");
      assert(Math.abs(alpha("#main_content")-.37)<.015 && css("body").backgroundImage.includes("120deg"),"wallpaper");
      report.wallpaper = true;
    }
    root.removeAttribute("data-bg");
    root.setAttribute("data-reduce-glass","");
    assert(alpha("#main_content") > .99 && alpha(".sidebar") > .99,"reduced transparency");
    report.reduced = true;
    return JSON.stringify(report);
  } finally {
    for (const key of ["data-native-sidebar","data-sidebar-collapsed","data-bg","data-reduce-glass",
                      "data-palette","data-glass","data-appearance","style"]) {
      const pair = previous.find(([name])=>name===key);
      if (pair) root.setAttribute(key,pair[1]);
      else root.removeAttribute(key);
    }
  }
})()
