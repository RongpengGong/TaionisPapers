// Figures the AI draws in its answers (figspec.py renders them as SVG): zoom, copy, save, keep as a jot.
(() => {
  const t = window.t || (s => s);
  const toast = msg => (window.pmToast ? window.pmToast(msg) : alert(msg));
  const csrf = () => document.body.dataset.csrf || "";

  // a standalone copy for slides and papers: dark text on white, fixed size, whatever the app theme
  function standalone(fig, scale = 1) {
    const svg = fig.querySelector("svg.pm-fig-svg");
    const clone = svg.cloneNode(true);
    const box = svg.viewBox.baseVal;
    const font = getComputedStyle(svg).fontFamily.replace(/"/g, "'");
    clone.setAttribute("width", box.width * scale);
    clone.setAttribute("height", box.height * scale);
    clone.setAttribute("style", `color:#1f2937;font-family:${font};--fig-bg:#ffffff`);
    const bg = document.createElementNS("http://www.w3.org/2000/svg", "rect");
    bg.setAttribute("x", box.x); bg.setAttribute("y", box.y);
    bg.setAttribute("width", box.width); bg.setAttribute("height", box.height);
    bg.setAttribute("fill", "#ffffff");
    clone.insertBefore(bg, clone.firstChild);
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + new XMLSerializer().serializeToString(clone);
  }

  function png(fig) {
    return new Promise((resolve, reject) => {
      const text = standalone(fig, 2);
      const img = new Image();
      img.onload = () => {
        const c = document.createElement("canvas");
        c.width = img.naturalWidth; c.height = img.naturalHeight;
        c.getContext("2d").drawImage(img, 0, 0);
        c.toBlob(b => (b ? resolve({ blob: b, url: c.toDataURL("image/png") }) : reject(new Error("png"))), "image/png");
      };
      img.onerror = () => reject(new Error("svg"));
      img.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(text);
    });
  }

  function fileName(fig, ext) {
    let spec = {};
    try { spec = JSON.parse(fig.dataset.spec || "{}"); } catch (_) { /* keep default */ }
    const base = String(spec.title || spec.caption || "figure").replace(/[\\/:*?"<>|\n]+/g, " ").trim().slice(0, 40) || "figure";
    return `${base}.${ext}`;
  }

  async function save(fig, kind) {
    const api = window.pywebview && window.pywebview.api;
    const name = fileName(fig, kind);
    try {
      if (kind === "svg") {
        const text = standalone(fig);
        if (api && api.save_text) { const p = await api.save_text(name, text); if (p) toast(t("已保存到 ") + p); return; }
        download(URL.createObjectURL(new Blob([text], { type: "image/svg+xml" })), name);
      } else {
        const { blob, url } = await png(fig);
        if (api && api.save_data) { const p = await api.save_data(name, url); if (p) toast(t("已保存到 ") + p); return; }
        download(URL.createObjectURL(blob), name);
      }
    } catch (_) { toast(t("保存失败")); }
  }

  function download(href, name) {
    const a = document.createElement("a");
    a.href = href; a.download = name; document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(href), 4000);
  }

  async function copy(fig) {
    try {
      if (!navigator.clipboard || !window.ClipboardItem) throw new Error("clipboard");
      await navigator.clipboard.write([new ClipboardItem({ "image/png": png(fig).then(r => r.blob) })]);
      toast(t("图片已复制"));
    } catch (_) { toast(t("没能复制到剪贴板，可以改用「存为 PNG」")); }
  }

  function zoom(fig) {
    const shade = document.createElement("div");
    shade.className = "pm-fig-zoom";
    const card = document.createElement("div");
    card.className = "pm-fig-zoom-card md";
    const svg = fig.querySelector("svg.pm-fig-svg").cloneNode(true);
    svg.removeAttribute("width"); svg.removeAttribute("height");
    card.appendChild(svg);
    const cap = fig.querySelector("figcaption");
    if (cap) card.appendChild(cap.cloneNode(true));
    const close = document.createElement("button");
    close.type = "button"; close.className = "pm-fig-zoom-x"; close.textContent = "×"; close.title = t("关闭");
    card.appendChild(close);
    shade.appendChild(card);
    const done = () => { shade.remove(); document.removeEventListener("keydown", onKey, true); };
    const onKey = e => { if (e.key === "Escape") { e.stopPropagation(); done(); } };
    shade.addEventListener("click", e => { if (e.target === shade || e.target === close) done(); });
    document.addEventListener("keydown", onKey, true);
    document.body.appendChild(shade);
  }

  async function keep(fig, btn) {
    btn.disabled = true;
    try {
      const r = await fetch("/api/figure/jot", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ csrf: csrf(), spec: fig.dataset.spec || "", title: document.title.replace(/\s+[-·–]\s+Taionis Papers$/, ""),
          path: location.pathname + location.search }) }).then(x => x.json());
      if (!r.ok) throw new Error(r.error || "");
      toast(t("已存成随笔"));
      btn.textContent = t("已存成随笔");
    } catch (_) { btn.disabled = false; toast(t("保存失败")); }
  }

  window.pmFigure = { standalone, png };

  document.addEventListener("click", e => {
    const btn = e.target.closest("[data-fig-act]");
    if (btn) {
      const fig = btn.closest(".pm-fig");
      if (!fig || !fig.querySelector("svg.pm-fig-svg")) return;
      e.preventDefault();
      const act = btn.dataset.figAct;
      if (act === "zoom") zoom(fig);
      else if (act === "copy") copy(fig);
      else if (act === "png" || act === "svg") save(fig, act);
      else if (act === "jot") keep(fig, btn);
      return;
    }
    const svg = e.target.closest(".pm-fig svg.pm-fig-svg");
    if (svg && !e.target.closest(".pm-fig-zoom")) zoom(svg.closest(".pm-fig"));
  });
})();
