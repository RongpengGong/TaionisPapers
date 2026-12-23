// The queue of papers without a PDF: look for free copies again, then one publisher page after another.
(function () {
  const root = document.getElementById("awq"); if (!root) return;
  const csrf = document.body.dataset.csrf, say = m => window.pmToast(m);
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const row = id => root.querySelector(`.awq-row[data-paper="${id}"]`);
  const open = () => [...root.querySelectorAll(".awq-row:not(.done):not(.gone)")];
  const get = url => fetch(url).then(r => r.json());

  function count() {
    const left = open().length;
    root.querySelector("[data-awq-left]").textContent = left;
    root.querySelectorAll(".awq-group").forEach(g => { g.querySelector("[data-group-n]").textContent = g.querySelectorAll(".awq-row:not(.done):not(.gone)").length; });
    root.querySelector("[data-awq-empty]").hidden = left > 0;
  }
  function state(li, text, bad) { const s = li.querySelector(".awq-state"); s.textContent = text; s.classList.toggle("err-text", !!bad); }
  function point(li) {
    root.querySelectorAll(".awq-row.next").forEach(x => x.classList.remove("next"));
    if (li) li.classList.add("next");
  }
  function done(id) {
    const li = row(id); if (!li || li.classList.contains("done")) return;
    li.classList.add("done"); li.classList.remove("waiting");
    state(li, t("✓ 已补上，正在生成卡片"));
    const was = li.classList.contains("next"), all = [...root.querySelectorAll(".awq-row")];
    count();
    if (was) {
      const next = all.slice(all.indexOf(li) + 1).find(x => !x.matches(".done,.gone")) || open()[0];
      point(next);
      if (next) next.scrollIntoView({ block: "center", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
    }
  }

  // PDFs caught from the Downloads folder
  let watching = false;
  async function watch() {
    if (watching) return; watching = true;
    const until = Date.now() + 31 * 60e3;
    while (Date.now() < until && root.querySelector(".awq-row.waiting")) {
      await sleep(document.hidden ? 5000 : 2500);
      try { (await get("/api/awaiting/status")).caught.forEach(c => done(c.paper_id)); } catch (_) { /* next round */ }
    }
    root.querySelectorAll(".awq-row.waiting").forEach(li => { li.classList.remove("waiting"); state(li, ""); });
    watching = false;
  }
  function denied(s) {
    return t("Taionis Papers 没有读取「下载」文件夹的权限。请在 系统设置 → 隐私与安全性 → 文件与文件夹 → Taionis Papers 里允许「下载」文件夹，然后再试。") + (s.folder ? " (" + s.folder + ")" : "");
  }

  // look for free copies again
  const rc = root.querySelector("[data-rc]"), rcState = root.querySelector("[data-rc-state]");
  async function followRecheck() {
    rc.dataset.running = "1"; rc.textContent = t("停止");
    for (;;) {
      let s; try { s = await get("/api/awaiting/recheck"); } catch (_) { await sleep(3000); continue; }
      (s.found || []).forEach(f => done(f.paper_id));
      const n = (s.found || []).length;
      rcState.textContent = s.phase === "cards" && s.running ? t("找到 {b} 篇，正在生成卡片…").replace("{b}", n)
        : (s.running ? t("正在找：{a} / {c}，已找到 {b} 篇") : t("查了 {a} 篇，找到 {b} 篇")).replace("{a}", s.checked || 0).replace("{c}", s.total || 0).replace("{b}", n);
      if (!s.running) break;
      rc.disabled = s.phase === "cards";
      await sleep(2000);
    }
    rc.disabled = false; rc.dataset.running = "0"; rc.textContent = t("再找一遍");
  }
  rc?.addEventListener("click", async () => {
    if (rc.dataset.running === "1") { rc.disabled = true; await window.pmApi("/api/awaiting/recheck", { stop: true }); return; }
    rc.disabled = true;
    const j = await window.pmApi("/api/awaiting/recheck", {}).catch(() => null);
    rc.disabled = false;
    if (!j || !j.ok) { say(t("操作失败")); return; }
    followRecheck();
  });
  if (rc?.dataset.running === "1") followRecheck();

  const file = root.querySelector("[data-awq-file]");
  let picking = null;
  file.addEventListener("change", async () => {
    const f = file.files[0], li = picking; file.value = ""; if (!f || !li) return;
    const id = li.dataset.paper, fd = new FormData(); fd.append("csrf", csrf); fd.append("file", f, f.name);
    const send = async () => (await fetch(`/paper/${id}/attach-pdf`, { method: "POST", body: fd })).json();
    state(li, t("正在核对这个 PDF…"));
    try {
      let j = await send();
      if (!j.ok && j.confirm) {
        if (!await window.pmDialog(j.message + "\n\n" + t("确定就用这个 PDF 吗？"), { okText: t("仍然使用") })) { state(li, ""); return; }
        fd.append("force", "1"); j = await send();
      }
      if (j.ok) { point(li); done(id); } else state(li, j.message || t("操作失败"), true);
    } catch (_) { state(li, t("操作失败"), true); }
  });

  root.addEventListener("click", async e => {
    const li = e.target.closest(".awq-row");
    if (e.target.closest("[data-awq-open]")) {  // the link itself opens the browser
      point(li);
      let s; try { s = await window.pmApi(`/api/awaiting/${li.dataset.paper}/watch`, {}); } catch (_) { return; }
      if (s.denied) { state(li, denied(s), true); return; }
      if (!s.watching) return;
      li.classList.add("waiting"); state(li, t("正在等「下载」文件夹里出现这篇的 PDF…")); watch();
    } else if (e.target.closest("[data-awq-pick]")) { picking = li; file.click(); }
    else if (e.target.closest("[data-awq-drop]")) {
      const b = e.target.closest("button"); b.disabled = true;
      const j = await window.pmApi(`/api/awaiting/${li.dataset.paper}/drop`, {}).catch(() => null);
      if (!j || !j.ok) { b.disabled = false; state(li, (j && j.message) || t("操作失败"), true); return; }
      say(t("已丢掉，可以在「已删除」里恢复"));
      li.classList.add("gone"); count();
      if (window.pmMotion) window.pmMotion.leave(li); else li.remove();
    } else if (e.target.closest("[data-awq-scan]")) {
      const b = e.target.closest("button"), label = b.textContent; b.disabled = true; b.textContent = t("正在找…");
      try {
        let s = await window.pmApi("/api/awaiting/scan", {});
        while (s.scan && s.scan.running) { await sleep(1200); s = await get("/api/awaiting/status"); }
        const sc = s.scan || {};
        if (sc.error === "denied" || s.denied) window.pmAlert(denied(s));
        else if (sc.error === "missing") say(t("找不到「下载」文件夹") + " " + (s.folder || ""));
        else {
          (sc.found || []).forEach(f => done(f.paper_id));
          say((sc.found || []).length ? t("补上了 {n} 篇的 PDF，正在生成卡片").replace("{n}", sc.found.length) : t("看了 {n} 个 PDF，没有缺 PDF 论文要的").replace("{n}", sc.checked || 0));
        }
      } catch (_) { say(t("操作失败")); } finally { b.disabled = false; b.textContent = label; }
    }
  });
})();
