// PaperMap desktop UI: import (drag-and-drop / picker), split view, tabs, notes, live refresh.
(function () {
  const csrf = document.body.dataset.csrf;
  const toastEl = document.getElementById("toast");
  // Any page drawn with the settings sidebar (settings, its admin pages, guides) is never a "library" page to return to.
  const settingsPage = !!document.querySelector(".settings-sidebar") ||
    location.pathname === "/settings" || location.pathname === "/zotero" || location.pathname === "/extensions/guide";
  const sidebar = document.querySelector(".sidebar, .settings-sidebar");
  const sidebarScrollKey = settingsPage ? "papermap.settingsSidebarScroll" : "papermap.sidebarScroll";
  const libraryPages = new Set(["/", "/search", "/qa", "/evidence", "/map", "/fields", "/handbooks", "/concepts",
    "/figures", "/resources", "/citations", "/review", "/compare", "/digest", "/notes", "/clips", "/tracking", "/projects",
    "/write", "/citecheck", "/squads", "/memory", "/tracking/brief", "/study"]);
  function libraryLocation(value) {
    if (!value) return null;
    try {
      const url = new URL(value, location.origin);
      if (url.origin !== location.origin || url.username || url.password) return null;
      // Older versions saved the embedded preview as the library return URL.
      const reader = url.pathname.match(/^\/reader\/(\d+)$/);
      if (reader && Number(url.searchParams.get("embed"))) return "/?id=" + reader[1];
      if (!libraryPages.has(url.pathname) && !/^\/(?:field|handbook|concept|project)\/[a-z0-9-]+$/.test(url.pathname)
          && !/^\/(?:paper|reader)\/\d+$/.test(url.pathname)) return null;
      return url.pathname + url.search + url.hash;
    } catch (_) { return null; }
  }
  function rememberLibraryLocation() {
    if (window.self !== window.top || settingsPage || document.body.classList.contains("bare")) return;
    const url = libraryLocation(location.href);
    try { if (url) sessionStorage.setItem("papermap.libraryReturn", url); }
    catch (_) { /* The default return link remains available. */ }
  }
  rememberLibraryLocation();
  window.addEventListener("pagehide", rememberLibraryLocation);
  let libraryReturn = "/";
  try { libraryReturn = libraryLocation(sessionStorage.getItem("papermap.libraryReturn") || "") || libraryLocation(document.referrer) || "/"; }
  catch (_) { libraryReturn = libraryLocation(document.referrer) || "/"; }
  document.querySelectorAll("[data-settings-back]").forEach(link => { link.href = libraryReturn; });
  // Navigate directly to the saved screening lens on the first request.
  function restoreTrackingLink() {
    try {
      const lens = localStorage.getItem("pm_tracking_lens");
      const tracking = sidebar?.querySelector('a[href="/tracking"]');
      if (tracking && /^[1-9]\d*$/.test(lens || "")) tracking.setAttribute("href", "/tracking?lens=" + lens);
    } catch { /* Storage is optional. */ }
  }
  restoreTrackingLink();
  if (sidebar) {
    sidebar.addEventListener("click", event => {
      if (event.defaultPrevented || event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      const link = event.target.closest("a");
      if (link?.pathname === "/tracking" && link.href === location.href) event.preventDefault();
    });
    // Navigating between server-rendered pages replaces the sidebar DOM.
    // Restore this window's scroll position so its lower items stay in reach.
    window.addEventListener("pagehide", () => {
      try { sessionStorage.setItem(sidebarScrollKey, String(sidebar.scrollTop)); }
      catch (_) { /* Storage may be disabled in a private webview. */ }
    });
    window.addEventListener("pageshow", event => {
      if (event.persisted) return;
      try {
        const position = sessionStorage.getItem(sidebarScrollKey);
        if (position !== null) { sidebar.scrollTop = Number(position); return; }
      } catch (_) { /* Keep the active navigation link visible. */ }
      sidebar.querySelector("a.active")?.scrollIntoView({ block: "nearest" });
    });
  }
  let toastTimer;
  function toast(msg, ms = 3500) {
    if (!toastEl) return;
    toastEl.textContent = t(String(msg)); toastEl.classList.add("show");
    clearTimeout(toastTimer); toastTimer = setTimeout(() => toastEl.classList.remove("show"), ms);
  }
  window.pmToast = toast;

  // ---------------------------------------------------------------- import
  // a paper taken in without a free PDF gets the PDF the user picks or drops (checked to be this paper)
  async function attachPdf(id, file) {
    const box = document.querySelector(`[data-awaiting="${id}"]`);
    const msg = box && box.querySelector("[data-aw-msg]");
    const say = (text, bad) => { if (msg) { msg.hidden = false; msg.textContent = text; msg.classList.toggle("err-text", !!bad); } };
    const fd = new FormData(); fd.append("csrf", csrf); fd.append("file", file, file.name);
    say(t("正在核对这个 PDF…"));
    try {
      let j = await (await fetch(`/paper/${id}/attach-pdf`, { method: "POST", body: fd })).json();
      if (!j.ok && j.confirm) {  // a check failed: the user's choice wins if they confirm
        if (!(await dialog(j.message + "\n\n" + t("确定就用这个 PDF 吗？"), { okText: t("仍然使用") }))) { say(""); return; }
        fd.append("force", "1");
        j = await (await fetch(`/paper/${id}/attach-pdf`, { method: "POST", body: fd })).json();
      }
      if (!j.ok) { say(j.message || t("操作失败"), true); return; }
      say(j.message); toast(j.message);
      startPolling();
      setTimeout(() => { if (window.pmOpenPaper) window.pmOpenPaper(String(id), false); refreshList(); }, 1500);
    } catch (e) { say(t("操作失败") + " " + e, true); }
  }
  // Downloads folder: a PDF downloaded for a waiting paper is picked up by its DOI (pdf_catcher.py)
  const sleepMs = ms => new Promise(r => setTimeout(r, ms));
  async function awaitStatus(paper) {
    return (await fetch("/api/awaiting/status" + (paper ? "?paper=" + paper : ""))).json();
  }
  function deniedText(s) {
    return t("Taionis Papers 没有读取「下载」文件夹的权限。请在 系统设置 → 隐私与安全性 → 文件与文件夹 → Taionis Papers 里允许「下载」文件夹，然后再试。")
      + (s && s.folder ? " (" + s.folder + ")" : "");
  }
  let watchingPaper = null;
  async function armPaper(id) {
    const box = document.querySelector(`[data-awaiting="${id}"]`);
    const text = box && box.querySelector("[data-aw-catch-text]");
    let s;
    try {
      s = await (await fetch(`/api/awaiting/${id}/watch`, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ csrf }) })).json();
    } catch (_) { return; }
    if (s.denied) { if (text) text.textContent = deniedText(s); return; }
    if (!s.enabled || !s.watching) return;
    if (text) text.textContent = t("正在等这篇的 PDF：30 分钟内在「下载」文件夹里出现，就会自动补上（原文件不动）。");
    if (watchingPaper === id) return;
    watchingPaper = id;
    const until = Date.now() + 31 * 60 * 1000;
    while (Date.now() < until && watchingPaper === id) {
      await sleepMs(document.hidden ? 8000 : 3000);
      let st;
      try { st = await awaitStatus(id); } catch (_) { continue; }
      if (st.paper_status && st.paper_status !== "awaiting_pdf") {
        toast(t("已从「下载」文件夹补上 PDF，正在生成卡片…"));
        watchingPaper = null;
        startPolling();
        const open = document.querySelector(".panel")?.dataset.paper;
        if (window.pmOpenPaper && open === String(id)) window.pmOpenPaper(String(id), false);
        refreshList();
        return;
      }
      if (!st.armed_until) break;
    }
    if (watchingPaper === id) watchingPaper = null;
  }
  async function scanDownloads(btn) {
    btn.disabled = true;
    const label = btn.textContent;
    btn.textContent = t("正在找…");
    try {
      let s = await (await fetch("/api/awaiting/scan", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ csrf }) })).json();
      while (s.scan && s.scan.running) { await sleepMs(1500); s = await awaitStatus(); }
      const sc = s.scan || {};
      if (sc.error === "denied" || s.denied) { await dialog(deniedText(s), { okText: t("知道了"), notice: true }); return; }
      if (sc.error === "missing") { toast(t("找不到「下载」文件夹") + " " + (s.folder || "")); return; }
      const found = sc.found || [];
      toast(found.length ? t("补上了 {n} 篇的 PDF，正在生成卡片").replace("{n}", found.length)
        : t("看了 {n} 个 PDF，没有缺 PDF 论文要的").replace("{n}", sc.checked || 0));
      if (found.length) { startPolling(); refreshList(); const open = document.querySelector(".panel")?.dataset.paper;
        if (open && found.some(f => String(f.paper_id) === open) && window.pmOpenPaper) window.pmOpenPaper(open, false); }
    } catch (_) { toast(t("操作失败")); } finally { btn.disabled = false; btn.textContent = label; }
  }
  document.addEventListener("click", e => {
    const arm = e.target.closest("[data-aw-arm]");
    if (arm) { const box = arm.closest("[data-awaiting]"); if (box) armPaper(box.dataset.awaiting); return; }
    const scan = e.target.closest("[data-aw-scan]");
    if (scan) { e.preventDefault(); scanDownloads(scan); }
  });

  async function upload(files) {
    const pdfs = [...files].filter(f => /\.pdf$/i.test(f.name));
    if (!pdfs.length) { toast(t("只能导入 PDF 文件")); return; }
    const waiting = document.querySelector("[data-awaiting]");
    if (waiting && pdfs.length === 1) { attachPdf(waiting.dataset.awaiting, pdfs[0]); return; }
    const fd = new FormData(); fd.append("csrf", csrf);
    const lst = document.getElementById("paper_list");
    if (lst && /^\d+$/.test(lst.dataset.c || "")) fd.append("collection", lst.dataset.c);
    // only PDFs dropped while the trial area is open stay in the trial area; everything else joins the library
    const intoTrial = !!(lst && lst.dataset.c === "trial");
    if (intoTrial) fd.append("dest", "trial");
    pdfs.forEach(f => fd.append("files", f, f.name));
    toast(`${t("正在导入")} ${pdfs.length} ${t("个 PDF…")}`, 60000);
    try {
      const r = await fetch("/api/import", { method: "POST", body: fd });
      const j = await r.json();
      if (!j.count) { toast(t("只能导入 PDF 文件")); return; }
      if (j.token) { try { sessionStorage.setItem("pm_import_token", j.token); } catch (_) { /* followed on this page only */ } }
      if (location.pathname !== "/") { location.href = intoTrial ? "/?c=trial" : "/?c=recent"; return; }
      refreshList();
      startPolling();
      if (j.token) followImport(j.token);
    } catch (e) { toast(t("导入失败：") + e); }
  }

  // The import panel: one row per PDF, from "recognising" to "card written", with the fix at hand when a
  // file gets stuck (DOI to confirm, paper in the trash, error).
  const SETTLED = ["done", "doi_unverified", "error", "ignored", "skipped_supplement", "awaiting_pdf", ""];
  function importPanel() {
    let el = document.getElementById("import_panel");
    if (!el) {
      el = document.createElement("aside"); el.id = "import_panel"; el.className = "import-panel"; el.setAttribute("role", "status");
      el.innerHTML = '<header><span class="ip-mark" aria-hidden="true"></span><b></b><button type="button" class="icon-btn" data-min></button><button type="button" class="icon-btn" data-close>×</button></header><ol></ol>';
      const min = el.querySelector("[data-min]"), close = el.querySelector("[data-close]");
      close.title = t("关闭"); close.setAttribute("aria-label", t("关闭"));
      // minimised = one line with the progress, docked under the sidebar's import button where it covers
      // nothing (a small pill in the corner when there is no sidebar); kept while moving between pages
      const fold = on => {
        el.classList.toggle("min", on);
        const row = document.querySelector(".sidebar .import-row");
        const dock = on && row && row.offsetParent && row.getBoundingClientRect().right > 0;
        el.classList.toggle("docked", !!dock);
        if (dock) row.after(el); else document.body.append(el);
        el._label();
        min.textContent = on ? "⌃" : "–";
        min.title = on ? t("展开") : t("最小化"); min.setAttribute("aria-label", min.title);
        min.setAttribute("aria-expanded", String(!on));
        try { sessionStorage.setItem("pm_import_min", on ? "1" : ""); } catch (_) { /* this page only */ }
      };
      // the docked line is narrow: it says only what matters now
      el._label = () => { const b = el.querySelector("header b"), x = el._text || ["", ""]; b.textContent = x[el.classList.contains("min") ? 1 : 0]; b.title = x[0]; };
      let folded = false;
      try { folded = sessionStorage.getItem("pm_import_min") === "1"; } catch (_) { /* no storage */ }
      fold(folded);
      min.addEventListener("click", e => { e.stopPropagation(); fold(!el.classList.contains("min")); });
      el.querySelector("header").addEventListener("click", e => { if (el.classList.contains("min") && !e.target.closest("button")) fold(false); });
      close.addEventListener("click", () => { el.hidden = true; el.dataset.closed = "1"; });
    }
    return el;
  }
  function importRow(it, j) {
    const li = document.createElement("li");
    const head = document.createElement("div"); head.className = "ip-title";
    head.textContent = (it.status === "doi_unverified" ? it.name : (it.title || it.name || "")).slice(0, 120);
    const stage = document.createElement("div"); stage.className = "ip-stage small";
    const acts = document.createElement("div"); acts.className = "ip-acts";
    const btn = (label, run, cls = "ghost-btn") => {
      const b = document.createElement("button"); b.type = "button"; b.className = cls; b.textContent = label;
      b.addEventListener("click", async () => { b.disabled = true; try { await run(); } finally { b.disabled = false; } });
      acts.append(b);
    };
    const open = () => btn(t("打开"), () => { location.href = `/?id=${it.paper_id}${it.trial ? "&c=trial" : ""}`; });
    const place = it.trial ? t("试读区") : t("文献库");
    li.append(head, stage, acts);
    if (!it.outcome) { stage.textContent = it.running ? t("正在识别 DOI…") : t("排队中"); li.className = "busy"; return li; }
    if (it.in_trash) {
      li.className = "warn"; stage.textContent = t("这篇在回收站里（之前删除过）。");
      btn(t("恢复这篇"), async () => {
        const r = await api(`/paper/${it.paper_id}/restore`, { to_library: true });
        if (r.ok) { toast(t("已恢复到文献库")); refreshList(); refreshSidebarCounts(); }
      }, "");
      return li;
    }
    switch (it.status) {
      case "done":
        li.className = "ok";
        stage.textContent = ["known", "duplicate_file", "duplicate_doi", "duplicate_title", "same_work"].includes(it.outcome)
          ? `${t("已在库里")} · ${place}` : `${t("完成")} → ${place}`;
        open(); break;
      case "new": case "extracting":
        li.className = "busy";
        stage.textContent = j.model_ready ? `${t("正在生成卡片…")} → ${place}` : `${t("已登记，连接模型后生成卡片")} → ${place}`;
        open(); break;
      case "doi_unverified": {
        li.className = "warn";
        stage.textContent = t("DOI 没核实上：PDF 上的题目和这个 DOI 查到的题目对不上。");
        const cmp = document.createElement("dl"); cmp.className = "ip-compare small";
        const row = (k, v) => { const dt = document.createElement("dt"); dt.textContent = k; const dd = document.createElement("dd"); dd.textContent = v || "—"; cmp.append(dt, dd); };
        row(t("PDF 首页"), it.title);
        row(it.doi_candidate || "DOI", it.candidate_title || t("（查不到这个 DOI 的题目）"));
        li.insertBefore(cmp, acts);
        if (it.doi_candidate) btn(t("是这篇，确认 DOI"), async () => {
          const r = await api(`/api/paper/${it.paper_id}/resolve-doi`, {});
          if (r.ok) toast(t("已确认，正在处理…"));
        }, "");
        btn(t("填正确的 DOI…"), () => window.pmEditMeta(it.paper_id));
        btn(t("按无 DOI 处理"), async () => {
          const r = await api(`/api/paper/${it.paper_id}/resolve-doi`, { nodoi: true });
          if (r.ok) toast(t("正在按无 DOI 处理…"));
        });
        break;
      }
      case "error":
        li.className = "bad"; stage.textContent = `${t("出错")}：${(it.detail || "").slice(0, 160)}`; open(); break;
      case "skipped_supplement":
        li.className = "ok"; stage.textContent = t("看起来是补充材料，已跳过（可以在论文的「文件与日志」里加给正文）。"); break;
      case "awaiting_pdf":
        li.className = "warn"; stage.textContent = t("还缺 PDF"); open(); break;
      case "ignored":
        li.className = "ok"; stage.textContent = t("已忽略"); break;
      default:
        li.className = "ok"; stage.textContent = it.outcome === "excluded" ? t("已跳过（不是要处理的 PDF）") : t("已处理");
        if (it.paper_id) open();
    }
    return li;
  }
  function drawImport(j) {
    const el = importPanel();
    if (el.dataset.closed) return;
    el.hidden = false;
    document.getElementById("toast")?.classList.remove("show");  // the panel says it from here on
    const items = j.items.slice();
    (j.names || []).slice(items.length).forEach((name, k) => items.push({ name, running: k === 0 && !j.finished }));
    const busy = items.filter(it => !it.outcome || (j.model_ready && ["new", "extracting"].includes(it.status))).length;
    const stuck = items.filter(it => it.in_trash || ["doi_unverified", "error"].includes(it.status)).length;
    const full = busy
      ? `${t("正在导入")} ${items.length - busy} / ${items.length}`
      : `${t("导入完成")} · ${items.length} ${t("篇")}${stuck ? ` · ${stuck} ${t("篇需要你看一下")}` : ""}`;
    el._text = [full, busy ? full : stuck ? `${stuck} ${t("篇需要你看一下")}` : `${t("导入完成")} · ${items.length} ${t("篇")}`];
    el._label();
    el.dataset.state = busy ? "busy" : stuck ? "warn" : "ok";
    const ol = el.querySelector("ol"); ol.textContent = "";
    items.forEach(it => ol.append(importRow(it, j)));
    if (!busy && !stuck) { clearTimeout(el._hide); el._hide = setTimeout(() => { el.hidden = true; }, 15000); }
  }
  async function followImport(token) {
    let j = null, last = "";
    const panel = importPanel(); delete panel.dataset.closed; clearTimeout(panel._hide);
    for (let i = 0; i < 1800; i++) {  // up to 30 minutes: large PDFs, slow metadata services, card writing
      try { j = await (await fetch("/api/import/" + encodeURIComponent(token))).json(); } catch (_) { j = null; }
      if (!j || !j.ok) break;
      const sig = JSON.stringify(j.items.map(it => [it.status, it.in_trash, it.trial])) + j.finished;
      if (sig !== last) { last = sig; drawImport(j); refreshList(); refreshSidebarCounts(); }
      const moving = !j.finished || j.items.some(it => ["new", "extracting"].includes(it.status) && j.model_ready)
        || j.items.some(it => it.status === "doi_unverified" || it.in_trash);  // waiting for the user's answer
      if (!moving || panel.dataset.closed) break;
      await new Promise(res => setTimeout(res, i < 60 ? 1000 : 3000));
    }
    try { sessionStorage.removeItem("pm_import_token"); } catch (_) { /* nothing stored */ }
  }
  try {
    const pending = sessionStorage.getItem("pm_import_token");
    if (pending && window.top === window) followImport(pending);  // not again inside the reader's frame
  } catch (_) { /* no storage */ }
  document.addEventListener("click", e => { if (e.target.closest("#import_btn")) document.getElementById("import_input")?.click(); });
  document.addEventListener("change", e => {
    if (e.target.id !== "import_input") return;
    const input = e.target; if (input.files.length) upload(input.files); input.value = "";
  });

  // ------------------------------------------------ add papers by DOI / PMID / PMCID / arXiv, or a reference list
  const idsDialog = document.getElementById("ids_dialog");
  const idsText = document.getElementById("ids_text");
  const idsResults = document.getElementById("ids_results");
  const idsPreview = document.getElementById("ids_preview");
  const idsSubmit = document.getElementById("ids_submit");
  const idsFile = document.getElementById("ids_file");
  let idsMode = "ids", refItems = null;
  const looksLikeIds = s => /10\.\d{4,9}\/\S|\bPMC\s?\d{4,}|pubmed|arxiv|PMID|^\s*\d{5,9}(\s*[,;\n]\s*\d{5,9})*\s*$/i.test(s || "");
  const idStatus = () => ({
    downloading: [t("下载中"), "ok", t("找到开放获取全文，正在导入")],
    wanted: [t("缺 PDF"), "warn", t("没有找到公开免费的全文；已放进文献库，标为「缺 PDF」，点开这篇可以手动添加")],
    already: [t("已在库里"), "", ""], deleted: [t("已删除"), "warn", t("在回收站里，可在论文列表「已删除」中恢复")],
    not_found: [t("没找到"), "warn", t("OpenAlex 和 Crossref 都没有这个编号")], error: [t("出错"), "warn", ""],
  });
  const refStatus = () => ({
    found_oa: [t("有免费全文"), "ok"], found: [t("无免费全文"), "warn"], already: [t("已在库里"), ""],
    not_found: [t("没找到"), "warn"], error: [t("出错"), "warn"],
  });
  function setSubmit() { idsSubmit.textContent = idsMode === "refs" ? t("逐条查找") : (idsMode === "pick" ? t("导入选中的") : t("添加")); }
  function openIds(prefill) {
    if (!idsDialog) return;
    if (prefill !== undefined) idsText.value = prefill;
    idsResults.hidden = true; idsResults.innerHTML = ""; idsPreview.textContent = ""; refItems = null;
    idsMode = "ids"; setSubmit();
    if (!idsDialog.open) idsDialog.showModal();
    idsText.focus(); previewIds();
  }
  let previewTimer;
  function previewIds() {
    clearTimeout(previewTimer);
    refItems = null;
    previewTimer = setTimeout(async () => {
      if (!idsText.value.trim()) { idsPreview.textContent = ""; idsMode = "ids"; setSubmit(); return; }
      const j = await api("/api/import-ids", { text: idsText.value, preview: true });
      idsMode = j.mode === "refs" ? "refs" : "ids"; setSubmit();
      if (j.mode === "refs") { idsPreview.textContent = `${t("看起来是参考文献表：")}${j.refs} ${t("条。点「逐条查找」，先看哪些已在库里、哪些有免费全文，再勾选导入。")}`; return; }
      const n = (j.ids || []).length;
      idsPreview.textContent = n ? `${t("识别到")} ${n} ${t("个编号：")}` + j.ids.slice(0, 8).map(x => x.id).join(", ") + (n > 8 ? " …" : "")
        : t("没有找到 DOI、PMID、PMCID 或 arXiv 编号");
    }, 250);
  }
  function row(label, cls, text, title) {
    const li = document.createElement("li");
    const st = document.createElement("span"); st.className = "ids-st " + cls; st.textContent = label;
    const tx = document.createElement("span"); tx.className = "ids-t"; tx.textContent = text; tx.title = title || text;
    li.append(st, tx);
    return li;
  }
  function renderIdItem(it) {
    const [label, cls, hint] = idStatus()[it.status] || [it.status, "", ""];
    const li = row(label, cls, it.title ? `${it.author || ""} ${it.year || ""} · ${it.title}` : it.id,
      [it.title || it.id, hint, it.message || ""].filter(Boolean).join("\n"));
    if (it.paper_id) { const a = document.createElement("a"); a.href = "/?id=" + it.paper_id; a.textContent = t("打开"); li.append(a); }
    else if (it.status === "wanted" && it.landing) {
      const a = document.createElement("a"); a.href = it.landing; a.target = "_blank"; a.rel = "noopener"; a.textContent = t("出版商页面"); li.append(a);
    }
    return li;
  }
  function renderRefItem(it, i) {
    const key = it.status === "found" && it.oa ? "found_oa" : it.status;
    const [label, cls] = refStatus()[key] || [it.status, ""];
    const li = row(label, cls, it.title ? `${it.author || ""} ${it.year || ""} · ${it.title}` : it.raw,
      [it.raw, it.message || ""].filter(Boolean).join("\n"));
    if (it.status === "found") {
      const cb = document.createElement("input"); cb.type = "checkbox"; cb.checked = true; cb.dataset.ref = i;
      cb.setAttribute("aria-label", t("导入这篇")); cb.addEventListener("change", countPicked);
      li.prepend(cb);
    } else if (it.paper_id) { const a = document.createElement("a"); a.href = "/?id=" + it.paper_id; a.textContent = t("打开"); li.append(a); }
    return li;
  }
  function countPicked() {
    const n = idsResults.querySelectorAll("input[data-ref]:checked").length;
    idsSubmit.textContent = `${t("导入选中的")} ${n} ${t("篇")}`; idsSubmit.disabled = !n;
  }
  async function pollJob(url, j, render, list) {
    let shown = 0;
    while (true) {
      for (; shown < j.items.length; shown++) list.append(render(j.items[shown], shown));
      idsPreview.textContent = `${j.done} / ${j.total}`;
      if (j.finished) return j;
      await new Promise(res => setTimeout(res, 800));
      j = await (await fetch(url + encodeURIComponent(j.token))).json();
    }
  }
  async function importIds(text) {
    const j = await api("/api/import-ids", { text });
    if (!j.ok) { idsPreview.textContent = t(j.message || "添加失败"); return; }
    idsResults.hidden = false; idsResults.innerHTML = "";
    const done = await pollJob("/api/import-ids/", j, renderIdItem, idsResults);
    idsPreview.textContent = t("完成。");
    if (done.items.some(i => i.status === "downloading")) { refreshList(); startPolling(); }
  }
  function resetResults() {  // new text: forget the previous lookup
    idsResults.hidden = true; idsResults.innerHTML = ""; idsSubmit.disabled = false;
  }
  idsText?.addEventListener("input", () => { resetResults(); previewIds(); });
  idsFile?.addEventListener("change", async () => {
    const f = idsFile.files[0]; if (!f) return;
    idsText.value = await f.text(); idsFile.value = ""; resetResults(); previewIds();
  });
  idsDialog?.querySelector("[data-close]")?.addEventListener("click", () => idsDialog.close());
  idsDialog?.querySelector("form")?.addEventListener("submit", async e => {
    e.preventDefault();
    idsSubmit.disabled = true;
    try {
      if (idsMode === "pick" && refItems) {
        const picked = [...idsResults.querySelectorAll("input[data-ref]:checked")].map(cb => refItems[+cb.dataset.ref]);
        const text = picked.map(it => it.kind === "pmid" ? "PMID: " + it.id : it.kind === "arxiv" ? "arXiv:" + it.id : (it.doi || it.id)).join("\n");
        idsMode = "ids"; setSubmit();
        await importIds(text);
        return;
      }
      if (idsMode === "refs") {
        const j = await api("/api/reflist", { text: idsText.value });
        if (!j.ok) { idsPreview.textContent = t(j.message || "添加失败"); return; }
        idsResults.hidden = false; idsResults.innerHTML = "";
        const done = await pollJob("/api/reflist/", j, renderRefItem, idsResults);
        refItems = done.items;
        const c = k => done.items.filter(i => (k === "oa" ? i.status === "found" && i.oa : i.status === k)).length;
        idsPreview.textContent = `${t("已在库里")} ${c("already")} · ${t("有免费全文")} ${c("oa")} · ${t("无免费全文")} ${c("found") - c("oa")} · ${t("没找到")} ${c("not_found") + c("error")}`;
        idsMode = "pick"; countPicked();
        return;
      }
      await importIds(idsText.value);
    } catch (err) { idsPreview.textContent = t("添加失败：") + err; }
    finally { if (idsMode !== "pick") idsSubmit.disabled = false; }
  });
  document.addEventListener("click", e => { if (e.target.closest("#add_ids_btn")) openIds(""); });
  document.addEventListener("paste", e => {
    const el = e.target;
    if (!idsDialog || idsDialog.open || (el && (el.closest?.("input, textarea, select, [contenteditable=''], [contenteditable='true']")))) return;
    const text = e.clipboardData && e.clipboardData.getData("text/plain");
    if (!looksLikeIds(text)) return;
    e.preventDefault(); openIds(text.trim());
  });

  const overlay = document.getElementById("drop_overlay");
  let depth = 0;
  // a note editor takes its own drops (pictures); everywhere else a dropped file is a PDF to import
  const hasFiles = e => e.dataTransfer && [...e.dataTransfer.types].includes("Files")
    && !(e.target && e.target.closest && e.target.closest(".kb-user.editing"));
  window.addEventListener("dragenter", e => { if (!hasFiles(e)) return; e.preventDefault(); depth++; if (overlay) overlay.hidden = false; });
  window.addEventListener("dragover", e => { if (hasFiles(e)) e.preventDefault(); });
  window.addEventListener("dragleave", e => { if (!hasFiles(e)) return; if (--depth <= 0) { depth = 0; if (overlay) overlay.hidden = true; } });
  window.addEventListener("drop", e => {
    if (!hasFiles(e)) return; e.preventDefault(); depth = 0; if (overlay) overlay.hidden = true;
    upload(e.dataTransfer.files);
  });

  // ------------------------------------------------------------ split view
  const list = document.getElementById("paper_list");
  const detail = document.getElementById("detail");
  const library = list && (window.pmVirtualLibrary || window.pmLibraryList)(list, openPaper, toast);
  const workspace = detail && library && window.pmReadingWorkspace?.(detail, library, openPaper);
  // The host waits for a successful save before ending the local HTTP service.
  // Collect the paper card, paper notes and any open jot/knowledge editors.
  window.pmSaveBeforeQuit = async () => {
    const panel = detail?.querySelector(".panel");
    const streams = [...document.querySelectorAll("[data-note-stream]")].map(el => el._pmStream).filter(Boolean);
    const knowledge = [...document.querySelectorAll("[data-kb-notes]")].map(el => el._pmSave).filter(Boolean);
    const reader = panel?.querySelector(".pdf-col iframe")?.contentWindow || window;
    const results = await Promise.all([panel?._pmCard?.save(), reader.pmReaderFlush?.(), window.pmDraftFlush?.(), window.pmResearchFlush?.(),
      ...streams.map(stream => stream.leave()), ...knowledge.map(save => save())]);
    if (results.includes(false) || panel?._pmCard?.pending || streams.some(stream => stream.pending)) return false;
    const studyState = await window.pmStudyFlush?.();
    if (studyState === false) return false;
    const state = studyState || workspace?.snapshot?.(panel);
    if (state && window.pmDesktop?.engine === "tauri") {
      // The reading snapshot is disposable. A full disk must not trap a user
      // in the application after the actual editors have saved successfully.
      try {
        const response = await fetch("/api/study/workspace", {method:"POST", headers:{"Content-Type":"application/json"},
          body:JSON.stringify({csrf, state}), signal:AbortSignal.timeout(2500)});
        if (!response.ok) throw Error();
      } catch { toast(t("未能保存阅读布局。")); }
    }
    return true;
  };
  const multiIds = () => library?.selection?.() ?? (list ? [...list.querySelectorAll(".paper-row.multi")].map(r => r.dataset.id) : []);
  window.pmSelectedPaperIds = multiIds;
  window.pmOpenStudy = async values => {
    const ids = [...new Set(values.map(String))];
    if (ids.length < 2 || ids.length > 32 || !ids.every(id => /^[1-9]\d{0,16}$/.test(id))) {
      toast(t("请选择 2 至 32 篇论文。")); return;
    }
    if (await window.pmSaveBeforeQuit() === false) {
      toast(t("有内容尚未保存，请稍后重试。")); return;
    }
    location.href = "/study?ids=" + ids.join(",");
  };
  document.querySelector("[data-study-open]")?.addEventListener("click", () => window.pmOpenStudy(multiIds()));
  const refreshList = () => library?.refresh();
  const selectRow = id => library.select(id);

  let panelRequest = 0, pending = null, hover = null, hoverTimer;
  function fetchPanel(id, compact = true) {
    const controller = new AbortController();
    const html = fetch(`/paper/${id}/panel?compact=${compact}`, { signal: controller.signal })
      .then(r => r.ok ? r.text() : null).catch(() => null);
    return { id, controller, html, at: Date.now() };
  }
  list?.addEventListener("pointerover", e => {
    const row = e.target.closest(".paper-row");
    clearTimeout(hoverTimer);
    if (!row || row.classList.contains("selected") || pending) return;
    hoverTimer = setTimeout(() => {
      if (hover?.id === row.dataset.id && Date.now() - hover.at < 8000) return;
      hover?.controller.abort();
      hover = fetchPanel(row.dataset.id);
    }, 90);
  });
  list?.addEventListener("pointerleave", () => clearTimeout(hoverTimer));
  async function openPaper(id, push = true, link = null) {
    if (!detail) { location.href = "/?id=" + id; return; }
    id = String(id);
    if (!push && (list.dataset.selected !== id || detail.querySelector(".panel")?.dataset.paper !== id || pending)) return;
    if (push && !link && detail.querySelector(".panel")?.dataset.paper === id) {
      // Returning to the current paper cancels a pending switch, without remounting its editors.
      ++panelRequest;
      pending?.controller.abort(); pending = null;
      list.dataset.selected = id;
      selectRow(id);
      return;
    }
    clearTimeout(hoverTimer);
    const request = ++panelRequest;
    list.dataset.selected = id;
    selectRow(id);
    if (pending?.id !== id) {
      pending?.controller.abort();
      if (hover && (!push || hover.id !== id || Date.now() - hover.at >= 8000)) {
        hover.controller.abort(); hover = null;
      }
      pending = hover || fetchPanel(id, push || !["translation", "notes"].includes(shownTab.tab));
      hover = null;
    }
    const html = await pending.html;
    if (request !== panelRequest) return;
    const old = detail.querySelector(".panel");
    const stay = message => {
      pending = null;
      list.dataset.selected = old?.dataset.paper || "";
      selectRow(list.dataset.selected);
      if (message) toast(message);
    };
    const next = html && new DOMParser().parseFromString(html, "text/html").querySelector(".panel");
    if (!next || next.dataset.paper !== id) return stay(t("资料加载失败"));
    const samePaper = old?.dataset.paper === id;
    if (samePaper && old.querySelector(".note-compose.writing, .note-card.editing, .card-editing")) {
      // The response predates the edit. Keep the live side column, even without a loaded PDF.
      for (const selector of [".star-btn", "[data-read]"]) {
        const updated = next.querySelector(selector);
        if (updated) old.querySelector(selector)?.replaceWith(updated);
      }
      if (link?.get("tab")) old.querySelector('.tab[data-tab="' + CSS.escape(link.get("tab")) + '"]')?.click();
      if (link?.get("read") === "1" && old.classList.contains("pdf-hidden")) old.querySelector('[data-action="toggle-pdf"]')?.click();
      return stay();
    }
    if (old) {
      do {
        const saved = await Promise.all([old._pmCard?.save(), old._pmNotes?.leave()]);
        if (request !== panelRequest) return;
        if (saved.includes(false)) return stay(t("保存失败"));
      } while (old._pmCard?.pending || old._pmNotes?.pending);
      workspace?.capture(old);
      old._pmCard?.dispose();
      old._pmNotes?.dispose();
    }
    pending = null;
    window.pmTranslationPosition?.capture();
    const drawer = samePaper && old.querySelector("[data-paper-chat-drawer]");
    const freshDrawer = next.querySelector("[data-paper-chat-drawer]");
    const preserveUpload = () => {
      const picked = samePaper && old.querySelector("[data-supplement-upload] input[type=file]");
      if (picked?.files?.length) next.querySelector("[data-supplement-upload]")?.replaceWith(picked.form);
    };
    if (samePaper && old.dataset.readerKey === next.dataset.readerKey && old.querySelector(".pdf-col iframe[src]") && next.querySelector(".pdf-col")) {
      // Keep the live PDF and conversation while updating the paper's metadata.
      old.dataset.panelVersion = next.dataset.panelVersion;
      old.querySelector(".panel-head").replaceWith(next.querySelector(".panel-head"));
      preserveUpload();
      old.querySelector(".side-col").replaceWith(next.querySelector(".side-col"));
      if (!drawer && freshDrawer) old.querySelector(".paper-workbench").append(freshDrawer);
      if (drawer && !freshDrawer) drawer.remove();
    } else {
      preserveUpload();
      // moving the drawer to the new panel would put its conversation back at the top
      const talk = drawer && freshDrawer ? drawer.querySelector("[data-chat]") : null, at = talk?.scrollTop;
      if (drawer && freshDrawer) freshDrawer.replaceWith(drawer);
      if (workspace) workspace.swap(old, next);
      else detail.replaceChildren(next);
      if (at) talk.scrollTop = at;
    }
    if (push) {
      const params = library.params();
      params.set("id", id);
      for (const [k,v] of link || []) params.set(k, v);
      history.replaceState(null, "", "/?" + params);
    }
    initPanel();
  }
  if (list) {
    document.querySelector(".library-list-scroll")?.addEventListener("click", e => {
      const a = e.target.closest("#recent-reading a, .today a");
      if (!a || e.defaultPrevented || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || a.target) return;
      const url = new URL(a.href);
      if (url.origin !== location.origin || url.pathname !== "/" || !/^\d+$/.test(url.searchParams.get("id"))
          || [...url.searchParams.keys()].some(k => !["id", "read", "tab"].includes(k))) return;
      e.preventDefault();
      openPaper(url.searchParams.get("id"), true, url.searchParams);
    });
  }

  // ----------------------------------------------------------------- panel
  const pref = (k, v) => { try { if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); } catch (e) { return null; } };
  if (document.querySelector(".panel") && pref("pm_list_collapsed") === "1") {
    document.body.classList.add("list-collapsed");
  }
  document.querySelector("[data-show-library-list]")?.addEventListener("click", () => pref("pm_list_collapsed", "0"));

  let shownTab = { paper: null, tab: null };
  function initPanel() {
    const panel = document.querySelector(".panel"); if (!panel) return;
    const id = panel.dataset.paper;
    const savedView = workspace?.mount(panel);
    if (window.pmPanelEditors) window.pmPanelEditors(panel);
    let translationPosition = window.pmTranslationPosition?.attach(panel);
    async function loadReadingFragment(name) {
      const slot = panel.querySelector(`[data-reading-fragment="${name}"]`);
      if (!slot || slot.dataset.loading) return;
      slot.dataset.loading = "1";
      try {
        const response = await fetch(`/paper/${id}/reading-tab/${name}`);
        if (!response.ok) throw Error();
        const html = await response.text();
        if (!slot.isConnected) return;
        const body = slot.closest(".tab-body");
        slot.outerHTML = html;
        if (name === "translation") {
          body.dataset.translationVersion = response.headers.get("X-Translation-Version") || "";
          bindCoverage();
          translationPosition = window.pmTranslationPosition?.attach(panel);
          if (!body.hidden) translationPosition?.show();
        }
      } catch {
        if (slot.isConnected) {
          delete slot.dataset.loading;
          slot.textContent = t("资料加载失败");
          const retry = document.createElement("button");
          retry.type = "button"; retry.textContent = t("重试"); retry.onclick = () => loadReadingFragment(name);
          slot.append(" ", retry);
        }
      }
    }
    function bindCoverage() {
      const coverageButton = panel.querySelector("[data-check-translation]");
      coverageButton?.addEventListener("click", async () => {
        const message = panel.querySelector("[data-coverage-message]");
        coverageButton.disabled = true;
        message.textContent = t("正在核对 PDF…");
        try {
          const version = coverageButton.closest("[data-translation-version]").dataset.translationVersion;
          const reply = await api(`/paper/${id}/translation-coverage`, { version });
          message.textContent = reply.message || t("操作失败");
          if (reply.ok && reply.pages && reply.pages.length) {
            const patch = document.createElement("button");
            patch.type = "button"; patch.className = "ghost-btn"; patch.dataset.patchTranslation = id;
            patch.textContent = t("只补译漏掉的部分");
            message.append(" ", patch);
          }
        } catch (_) {
          message.textContent = t("操作失败");
        } finally {
          coverageButton.disabled = false;
        }
      });
    }
    bindCoverage();
    // right-hand tabs: a refresh of the same paper keeps the tab; another paper opens on its card
    const showTab = name => {
      const tab = panel.querySelector(`.tab[data-tab="${name}"]`) || panel.querySelector(".tab");
      if (!tab) return;
      if (tab.dataset.tab !== "translation") translationPosition?.leave();
      panel.querySelectorAll(".tab").forEach(t => t.classList.toggle("active", t === tab));
      panel.querySelectorAll(".tab-body").forEach(b => b.hidden = b.dataset.body !== tab.dataset.tab);
      if (tab.dataset.tab === "translation") {
        translationPosition?.show();
        loadReadingFragment("translation");
      } else if (tab.dataset.tab === "notes") loadReadingFragment("backlinks");
      shownTab = { paper: id, tab: tab.dataset.tab };
      if (tab.dataset.tab === "figures") { const box = panel.querySelector("[data-figures]"); box && !box.dataset.loaded && loadFigures(box); }
    };
    panel.querySelectorAll(".tab").forEach(tab => tab.addEventListener("click", () => {
      const was = shownTab.tab;
      showTab(tab.dataset.tab);
      const body = was !== tab.dataset.tab && panel.querySelector(`.tab-body[data-body="${tab.dataset.tab}"]`);
      if (body) { body.classList.remove("pm-swap"); void body.offsetWidth; body.classList.add("pm-swap"); setTimeout(() => body.classList.remove("pm-swap"), 260); }
    }));
    // "My notes": a stream of small cards, written one at a time
    const stream = window.pmNoteStream && window.pmNoteStream(panel.querySelector("[data-note-stream]"), { onChange: () => showNotes() });
    panel._pmNotes = stream;
    // the card shows the start of the newest note card; the notes tab is where they are written
    const notesTile = panel.querySelector("[data-card-notes-text]");
    const showNotes = () => {
      if (!notesTile || !stream) return;
      const n = panel.querySelector("[data-card-notes-n]"); if (n) n.textContent = stream.count() + " " + t("张");
      // skip headings and the file's own "(this file is yours…)" line; keep what the user wrote
      const plain = stream.latest().split("\n")
        .filter(l => !/^\s*#/.test(l) && !/^\s*[（(][^）)]*(PaperMap|程序)[^）)]*[）)]\s*$/.test(l))
        .map(l => l.replace(/^\s*(?:[-*+]|\d+\.)\s+(\[[ xX]\]\s*)?/, "")).join(" ")
        .replace(/!\[[^\]]*\]\([^)]*\)/g, "").replace(/\[\[([^\]|]*\|)?([^\]]*)\]\]/g, "$2")
        .replace(/\[([^\]]+)\]\([^)\s]+\)/g, "$1")
        .replace(/<[^>]+>|[*_`>]/g, "").replace(/&#(\d{1,3});/g, (_, code) => String.fromCharCode(Number(code)))
        .replace(/\s+/g, " ").trim();
      notesTile.textContent = plain ? (plain.length > 280 ? plain.slice(0, 280) + "…" : plain) : notesTile.dataset.empty;
      notesTile.classList.toggle("muted", !plain);
    };
    showNotes();
    panel.querySelector('.tab[data-tab="card"]')?.addEventListener("click", showNotes);
    panel.querySelector("[data-card-notes-open]")?.addEventListener("click", () => {
      showTab("notes");
      stream && stream.begin();
    });
    // a link such as /?id=3&tab=notes (from the review page) opens that paper on the named tab
    const urlArgs = new URLSearchParams(location.search);
    const asked = urlArgs.get("id") === String(id) ? urlArgs.get("tab") : null;
    const again = shownTab.paper === id ? shownTab.tab : null;
    const want = [asked, again, savedView?.tab].find(n => n && panel.querySelector(`.tab[data-tab="${CSS.escape(n)}"]`));
    showTab(want || "card");
    if (!asked && savedView?.side && want !== "translation") {
      const column = panel.querySelector(".side-scroll");
      if (column) column.scrollTop = savedView.side;
    }
    if (asked) {
      const u = new URL(location.href);
      if (asked === "translation" && urlArgs.has("passage")) {
        if (!translationPosition?.jump(urlArgs.get("passage"), urlArgs.get("revision"))) {
          toast(t("对照版本已变化，无法定位原段落。"));
        }
        u.searchParams.delete("passage");
        u.searchParams.delete("revision");
      }
      u.searchParams.delete("tab");
      history.replaceState(history.state, "", u);
    }
    if (window.pmChatInit) window.pmChatInit(panel);
    // PDF column
    const split = panel.querySelector(".panel-split");
    const w = pref("pm_split"); if (split && w) split.style.setProperty("--pdf-w", w);
    const frame = panel.querySelector(".pdf-col iframe");
    const pdfBtn = panel.querySelector('[data-action="toggle-pdf"]');
    if (new URLSearchParams(location.search).get("read") === "1") {  // "continue reading": show the PDF next to the card
      pref("pm_pdf_hidden", "0");
      if (savedView) savedView.hidden = false;
      const u = new URL(location.href); u.searchParams.delete("read"); history.replaceState(history.state, "", u);
    }
    const applyPdf = () => {
      const hidden = savedView?.hidden ?? (pref("pm_pdf_hidden") === "1");
      panel.classList.toggle("pdf-hidden", hidden);
      if (pdfBtn) pdfBtn.textContent = hidden ? t("对照显示 PDF") : t("隐藏 PDF");
      // Start the PDF reader once the new panel has painted. Flicking through the list with ↑/↓
      // never loads the readers of the papers passed over.
      if (frame && !hidden && !frame.src) {
        clearTimeout(window._pmFrameTimer);
        window._pmFrameTimer = setTimeout(() => { if (frame.isConnected && !frame.src) frame.src = frame.dataset.src; }, 160);
      }
    };
    applyPdf();
    if (!asked && split && savedView?.stack) {
      requestAnimationFrame(() => { if (split.isConnected) split.scrollTop = savedView.stack; });
    }
    pdfBtn?.addEventListener("click", () => {
      const hide = !panel.classList.contains("pdf-hidden");
      if (savedView) savedView.hidden = hide;
      pref("pm_pdf_hidden", hide ? "1" : "0");
      applyPdf();
    });
    const listBtn = panel.querySelector('[data-action="toggle-list"]');
    if (listBtn) {
      const updateListButton = () => {
        const expanded = !document.body.classList.contains("list-collapsed");
        listBtn.setAttribute("aria-expanded", String(expanded));
        listBtn.title = expanded ? t("收起论文列表") : t("展开论文列表");
        listBtn.setAttribute("aria-label", listBtn.title);
      };
      updateListButton();
      listBtn.addEventListener("click", () => {
        const collapsed = document.body.classList.toggle("list-collapsed");
        pref("pm_list_collapsed", collapsed ? "1" : "0");
        updateListButton();
      });
    }
    const handle = panel.querySelector(".split-handle");
    if (handle && !handle.dataset.bound) {
      handle.dataset.bound = "1";
      handle.addEventListener("pointerdown", e => {
        e.preventDefault(); handle.classList.add("dragging"); document.body.classList.add("splitting");
        const box = split.getBoundingClientRect();
        const move = ev => {
          const pct = Math.max(30, Math.min(78, ((ev.clientX - box.left) / box.width) * 100));
          split.style.setProperty("--pdf-w", pct.toFixed(1) + "%");
        };
        const up = () => {
          document.removeEventListener("pointermove", move); document.removeEventListener("pointerup", up);
          handle.classList.remove("dragging"); document.body.classList.remove("splitting");
          pref("pm_split", split.style.getPropertyValue("--pdf-w"));
        };
        document.addEventListener("pointermove", move); document.addEventListener("pointerup", up);
      });
    }
    const view = panel.querySelector("[data-paper-view]");
    view?.addEventListener("change", async () => {
      view.disabled = true;
      try {
        const result = await api(`/api/papers/${id}/screen-lens`, {lens: Number(view.value)});
        if (!result.ok) throw Error(result.message || t("保存失败"));
        view.dataset.selected = String(result.selected);
        panel.querySelector("[data-view-score]").textContent = result.rating ?
          t("AI 评分") + " " + result.rating.score.toFixed(1) + " / 10" : result.selected ? t("待评分") : "";
        panel.querySelector("[data-view-reason]").textContent = result.rating?.reason || "";
      } catch (error) {
        view.value = view.dataset.selected; window.pmToast(error.message || t("保存失败"));
      } finally {view.disabled = false;}
    });
    const purposeBox = panel.querySelector("[data-purposes]");
    purposeBox && purposeBox.addEventListener("click", async e => {
      const chip = e.target.closest("[data-purpose]"), add = e.target.closest("[data-purpose-add]");
      if (chip) {
        const on = !chip.classList.contains("on");
        if ((await api("/api/purposes", { paper_ids: [id], tag: chip.dataset.purpose, on })).ok) { chip.classList.toggle("on", on); chip.setAttribute("aria-pressed", String(on)); refreshSidebarCounts(); }
      } else if (add) {
        const tag = await dialog(t("自定义用途（例如：基金申请、综述第 3 节）："), { input: true, okText: t("添加") });
        if (tag && (await api("/api/purposes", { paper_ids: [id], tag, on: true })).ok) openPaper(id, false), refreshSidebarCounts();
      }
    });
    const del = panel.querySelector('[data-action="delete-paper"]');
    del && del.addEventListener("click", () => window.pmDeletePapers([id]));
    const keepTrial = panel.querySelector('[data-action="trial-keep"]');
    keepTrial && keepTrial.addEventListener("click", async () => {
      keepTrial.disabled = true;
      const j = await api(`/api/trial/${id}/keep`);
      keepTrial.disabled = false;
      if (!j.ok) return;
      toast(j.classifying ? t("已收录到文献库，正在分类、加入学科页…") : t("已收录到文献库"));
      const bar = panel.querySelector("[data-trial-bar]"); if (bar) bar.remove();
      refreshSidebar();
    });
    const dropTrial = panel.querySelector('[data-action="trial-drop"]');
    dropTrial && dropTrial.addEventListener("click", async () => {
      if (!(await dialog(t("丢掉这篇试读论文？") + "\n\n" + t("它会移到回收站（可以在「已删除 / 已忽略」里恢复），新文献里也不会再推荐它。"), { okText: t("丢掉"), danger: true }))) return;
      let j = await api(`/api/trial/${id}/drop`);
      if (j.confirm) {
        if (!(await dialog(t("这篇论文已经有 {n} 条证据摘录。丢掉后这些摘录也会从证据笔记里隐藏（恢复论文后回来）。仍然丢掉？").replace("{n}", j.evidence), { okText: t("丢掉"), danger: true }))) return;
        j = await api(`/api/trial/${id}/drop`, { confirm: true });
      }
      if (!j.ok) return;
      toast(t("已丢掉"));
      const u = new URL(location.href); u.searchParams.delete("id"); location.href = u.href;
    });
    const aw = panel.querySelector("[data-awaiting]");
    if (aw) {
      const input = aw.querySelector("[data-aw-file]");
      aw.querySelector("[data-aw-pick]").addEventListener("click", () => input.click());
      input.addEventListener("change", () => { if (input.files.length) attachPdf(id, input.files[0]); input.value = ""; });
    }
    const restore = panel.querySelector('[data-action="restore-paper"]');
    restore && restore.addEventListener("click", async () => {
      const j = await api(`/paper/${id}/restore`);
      if (j.ok) { toast(t("已恢复")); location.href = "/?id=" + id; } else toast(j.message || t("恢复失败"));
    });
    const reveal = panel.querySelector('[data-action="reveal"]');
    reveal && reveal.addEventListener("click", () =>
      fetch(`/paper/${id}/reveal`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ csrf }) }));
    const jotBtn = panel.querySelector('[data-action="jot"]');
    jotBtn && jotBtn.addEventListener("click", () => window.pmJot && window.pmJot({ paper: id }));
  }
  initPanel();

  // ---------------------------------------------------------- live refresh
  let polling = null, lastListVersion = null, checkingState = false;
  async function poll() {
    if (document.hidden || checkingState) return;
    checkingState = true;
    try {
      const open = document.querySelector(".panel")?.dataset.paper || "";
      const s = await (await fetch("/api/state" + (open ? "?paper=" + open : ""))).json();
      // Other papers' translation jobs used to rebuild the list and this panel every 2.5 s.
      const listVersion = s.list_version + "|" + s.last_event;
      if (lastListVersion === null || (listVersion !== lastListVersion && await refreshList())) lastListVersion = listVersion;
      const panel = document.querySelector(".panel");
      if (panel && panel.dataset.paper === open && panel.dataset.panelVersion !== s.paper_version) {
        const typing = document.activeElement?.closest(".notes, .ProseMirror, .chat-body, .side-col textarea")
          || panel.querySelector(".card-editing, .chat-busy, .chat-summary:not([hidden]), .note-compose.writing, .note-card.editing");
        if (!typing) openPaper(open, false);
      }
      const reviewLink = document.querySelector('.nav a[href="/review"]');
      const badge = reviewLink?.querySelector(".badge");
      if (s.review && !badge && reviewLink) reviewLink.insertAdjacentHTML("beforeend", `<b class="badge">${s.review}</b>`);
      else if (badge) { if (s.review) badge.textContent = s.review; else badge.remove(); }
      if (!s.pending && !s.busy && polling) { clearInterval(polling); polling = null; setTimeout(startPolling, 15000); }
    } catch (e) { /* server restarting */ } finally { checkingState = false; }
  }
  function startPolling() {
    window.dispatchEvent(new Event("pm-activity"));
    if (!polling) { poll(); polling = setInterval(poll, 2500); }
  }
  document.addEventListener("visibilitychange", () => { if (!document.hidden && polling) poll(); });
  if (list) startPolling();
  window.pmStartPolling = startPolling;
  window.pmOpenPaper = openPaper;

  // ------------------------------------------- native folder picker (app only)
  function enableNativeWindow() {
    document.body.classList.add("native");
    const root = document.documentElement;
    if (root.hasAttribute("data-native-glass")) root.classList.add("native-glass");
  }
  if (window.pywebview?.api) enableNativeWindow();
  else window.addEventListener("pywebviewready", enableNativeWindow, { once: true });
  document.querySelectorAll("[data-pick-folder]").forEach(btn => btn.addEventListener("click", async () => {
    if (!window.pywebview) { toast(t("在 Taionis Papers 应用里可以直接选择文件夹；浏览器里请手动填写路径")); return; }
    const path = await window.pywebview.api.pick_folder();
    if (path) {
      const ta = document.getElementById(btn.dataset.pickFolder);
      if (!ta) return;
      ta.value = btn.hasAttribute("data-pick-replace") ? path : (ta.value.trim() ? ta.value.trim() + "\n" : "") + path;
      if (btn.dataset.pickFolder === "pt-folder") ta.dispatchEvent(new Event("change"));
    }
  }));

  // ------------------------------------------------------- groups (collections)
  const modal = document.getElementById("modal");
  const desktopDialog = modal?.tagName === "DIALOG";
  let dialogQueue = Promise.resolve();
  function dialog(msg, { input = false, value = "", okText = t("确定"), danger = false, notice = false, allowEmpty = false } = {}) {
    if (!modal) return Promise.resolve(null);
    const show = () => new Promise(resolve => {
      const inp = document.getElementById("modal_input"), ok = document.getElementById("modal_ok");
      const cancel = document.getElementById("modal_cancel");
      document.getElementById("modal_msg").textContent = msg;
      inp.hidden = !input;
      inp.value = value;
      cancel.hidden = notice;
      ok.textContent = okText;
      ok.className = danger ? "ghost" : "";
      const finish = accepted => {
        ok.onclick = cancel.onclick = inp.onkeydown = modal.onclose = null;
        if (!desktopDialog) modal.hidden = true;
        if (!input) resolve(accepted);
        else if (!accepted) resolve(null);
        else resolve(allowEmpty ? inp.value : inp.value.trim() || null);
      };
      const close = accepted => {
        if (desktopDialog) modal.close(accepted ? "ok" : "");
        else finish(accepted);
      };
      ok.onclick = () => close(true);
      cancel.onclick = () => close(false);
      inp.onkeydown = e => {
        if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); ok.click(); }
        if (!desktopDialog && e.key === "Escape") cancel.click();
      };
      if (desktopDialog) {
        modal.returnValue = "";
        modal.onclose = () => finish(modal.returnValue === "ok");
        modal.showModal();
      } else modal.hidden = false;
      (input ? inp : ok).focus();
      if (input) inp.select();
    });
    const answer = dialogQueue.then(show);
    dialogQueue = answer.catch(() => {});
    return answer;
  }
  window.pmConfirm = msg => desktopDialog ? dialog(msg) : window.confirm(msg);
  window.pmPrompt = (msg, value) => desktopDialog ? dialog(msg, { input: true, value, allowEmpty: true }) : window.prompt(msg, value);
  window.pmAlert = msg => desktopDialog ? dialog(msg, { notice: true }) : window.alert(msg);

  // Replay only the approved submission, with its original submitter and action.
  const pendingForms = new WeakSet(), approvedForms = new WeakSet();
  document.addEventListener("submit", async event => {
    const form = event.target, button = event.submitter;
    const message = button?.dataset.confirmMessage || form.dataset.confirmMessage;
    if (!message || approvedForms.has(form)) return;
    if (!desktopDialog && window.confirm(message)) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (!desktopDialog || pendingForms.has(form)) return;
    pendingForms.add(form);
    try {
      if (await dialog(message) && form.isConnected && (!button || button.form === form)) {
        approvedForms.add(form);
        form.requestSubmit(button || undefined);
      }
    } finally {
      pendingForms.delete(form);
      approvedForms.delete(form);
    }
  }, true);
  window.pmDeletePapers = async ids => {
    const msg = ids.length > 1 ? `${t("删除所选的")} ${ids.length} ${t("篇论文？")}` : t("删除这篇论文？");
    const ok = await dialog(msg + "\n\n" + t("它的 PDF 副本、卡片、笔记和译文会移到 Taionis Papers 的回收站文件夹，并从列表、学科页和知识地图里去掉。入口文件夹里的原文件不动，以后也不会被重新导入。在论文列表的筛选里选「已删除 / 已忽略」可以恢复。"), { okText: t("删除"), danger: true });
    if (!ok) return;
    const j = await api("/api/papers/delete", { paper_ids: ids });
    if (j.deleted) { toast(`${t("已删除")} ${j.deleted} ${t("篇")}`); const u = new URL(location.href); u.searchParams.delete("id"); location.href = u.pathname === "/" ? u.href : "/"; }
  };
  async function api(url, body = {}) {
    const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ csrf, ...body }) });
    const j = await r.json().catch(() => ({ ok: false, message: "HTTP " + r.status }));
    if (!j.ok && !j.need_ack && !j.confirm) toast(j.message || t("操作失败"));
    if (j.ok && (j.started || j.token || url === "/api/tracking/translate")) window.dispatchEvent(new Event("pm-activity"));
    return j;
  }
  // Keep the search, import controls and navigation groups mounted during library changes.
  let navRequest = 0;
  async function refreshSidebarCounts() {
    if (settingsPage || !sidebar) return;
    const seq = ++navRequest;
    const params = new URLSearchParams({ c: list?.dataset.c || "", library: String(!!list) });
    try {
      const response = await fetch("/papers/navigation?" + params);
      if (!response.ok) throw Error();
      const doc = new DOMParser().parseFromString(await response.text(), "text/html");
      if (seq !== navRequest) return;
      for (const selector of [".coll-root", "#collections"]) {
        const updated = doc.querySelector(selector);
        if (updated) sidebar.querySelector(selector)?.replaceWith(updated);
      }
      applyCollapsed();
    } catch { if (seq === navRequest) toast(t("资料加载失败")); }
  }
  function refreshSidebar() {
    refreshSidebarCounts();
    if (list) refreshList();
    const panel = document.querySelector(".panel"); if (panel) openPaper(panel.dataset.paper, false);
  }
  const closedKey = "pm_closed_groups";
  const closed = () => { try { return new Set(JSON.parse(localStorage.getItem(closedKey) || "[]")); } catch (e) { return new Set(); } };
  // Sidebar sections: open = the user's choice (remembered), or the section holding the current page.
  const NAV_KEY = "pm_nav_open";
  const navOpen = () => { try { return new Set(JSON.parse(localStorage.getItem(NAV_KEY) || "[]")); } catch (e) { return new Set(); } };
  // Reveal the new entry once, then let the existing group preference handle subsequent visits.
  if (document.querySelector('[data-nav-group="ai"] a[href="/workbench"]')) {
    try {
      if (!localStorage.getItem("pm_nav_workbench_seen")) {
        const groups = navOpen();
        groups.add("ai");
        localStorage.setItem(NAV_KEY, JSON.stringify([...groups]));
        localStorage.setItem("pm_nav_workbench_seen", "1");
      }
    } catch { /* private browsing */ }
  }
  document.addEventListener("toggle", e => {
    const d = e.target; if (!d.matches || !d.matches("details[data-nav-group]") || d._pmSetting) return;
    const o = navOpen(); if (d.open) o.add(d.dataset.navGroup); else o.delete(d.dataset.navGroup);
    try { localStorage.setItem(NAV_KEY, JSON.stringify([...o])); } catch (err) { /* private mode */ }
  }, true);
  function applyNavGroups() {
    const o = navOpen();
    document.querySelectorAll("details[data-nav-group]").forEach(d => {
      const want = d.hasAttribute("data-here") || o.has(d.dataset.navGroup);
      if (d.open !== want) { d._pmSetting = true; d.open = want; setTimeout(() => { d._pmSetting = false; }, 0); }
    });
  }
  function applyCollapsed() {
    applyNavGroups();
    const c = closed();
    // Keys starting with "~" are folded until the user opens them (用途); the list under 全部论文 ("root") starts open.
    const shut = k => k.startsWith("~") ? !c.has(k) : c.has(k);
    const here = k => !!document.querySelector(`[data-children-of="${k}"][data-here]`);
    // A list opened because you are in it stays open afterwards, so the sidebar does not change height
    // when you go back to 全部论文; only the arrow folds it (2026-12-14).
    let remembered = false;
    document.querySelectorAll("[data-children-of][data-here]").forEach(el => {
      const k = el.dataset.childrenOf;
      if (shut(k)) { k.startsWith("~") ? c.add(k) : c.delete(k); remembered = true; }
    });
    if (remembered) { try { localStorage.setItem(closedKey, JSON.stringify([...c])); } catch (err) { /* private mode */ } }
    document.querySelectorAll("[data-children-of]").forEach(el => el.hidden = shut(el.dataset.childrenOf) && !el.hasAttribute("data-here"));
    document.querySelectorAll(".caret.has").forEach(el => el.classList.toggle("closed", shut(el.dataset.toggle) && !here(el.dataset.toggle)));
  }
  applyCollapsed();

  const menu = document.getElementById("ctx_menu");
  function showMenu(x, y, items) {
    if (!menu) return;
    menu.innerHTML = "";
    items.forEach(it => {
      if (it === "-") { menu.appendChild(document.createElement("hr")); return; }
      if (it.label && !it.run) { const d = document.createElement("div"); d.className = "label-row"; d.textContent = it.label; menu.appendChild(d); return; }
      const b = document.createElement("button"); b.type = "button"; b.textContent = it.text;
      if (it.danger) b.className = "danger";
      b.onclick = () => { menu.hidden = true; it.run(); };
      menu.appendChild(b);
    });
    menu.hidden = false;
    const r = menu.getBoundingClientRect();
    menu.style.left = Math.min(x, innerWidth - r.width - 8) + "px";
    menu.style.top = Math.min(y, innerHeight - r.height - 8) + "px";
  }
  document.addEventListener("click", e => { if (menu && !menu.contains(e.target)) menu.hidden = true; });
  document.addEventListener("keydown", e => { if (menu && e.key === "Escape") menu.hidden = true; });

  window.pmDialog = dialog; window.pmApi = api; window.pmMenu = showMenu;

  // ------------------------------------------------ edit a paper's metadata (the user's edit wins)
  const metaDlg = document.getElementById("meta_dialog");
  const META_FIELDS = ["title", "authors", "year", "journal", "doi", "pmid", "abstract", "type"];
  const META_LABELS = () => ({ title: t("题目"), authors: t("作者"), year: t("年份"), journal: t("期刊"), doi: "DOI",
    pmid: "PMID", abstract: t("摘要"), type: t("文献类型") });
  let metaPaper = null, metaLoaded = {};
  const metaInput = name => metaDlg.querySelector(`[name="${name}"]`);
  const metaMsg = (text, bad) => { const m = document.getElementById("meta_msg"); m.textContent = text || ""; m.classList.toggle("err-text", !!bad); };
  function showLocks(locked) {
    metaDlg.querySelectorAll("[data-unlock]").forEach(el => {
      const on = locked.includes(el.dataset.unlock);
      el.hidden = !on; el.closest(".meta-f").classList.toggle("locked", on);
    });
  }
  window.pmEditMeta = async id => {
    if (!metaDlg) return;
    const j = await (await fetch(`/paper/${id}/meta-edit`)).json().catch(() => ({ ok: false }));
    if (!j.ok) { toast(t("操作失败")); return; }
    metaPaper = id; metaLoaded = j.values;
    META_FIELDS.forEach(f => { metaInput(f).value = j.values[f] || ""; });
    showLocks(j.locked || []);
    const found = document.getElementById("meta_found"); found.hidden = true; found.textContent = "";
    metaMsg(j.status === "doi_unverified" ? t("这篇的 DOI 还没核实。填上正确的 DOI 并保存，就会按正常流程处理。") : "");
    metaDlg.showModal();
  };
  metaDlg?.querySelector("[data-close]")?.addEventListener("click", () => metaDlg.close());
  metaDlg?.addEventListener("click", async e => {
    const lock = e.target.closest("[data-unlock]");
    if (lock) {
      e.preventDefault();
      const j = await api(`/paper/${metaPaper}/meta-unlock`, { field: lock.dataset.unlock });
      if (j.ok) { showLocks(j.locked); toast(t("已解锁：以后自动更新可以改这一项")); }
      return;
    }
    if (!e.target.closest("[data-meta-lookup]")) return;
    const doi = metaInput("doi").value.trim();
    if (!doi) { metaMsg(t("先填上 DOI"), true); return; }
    metaMsg(t("正在查询 Crossref / OpenAlex…"));
    const j = await api(`/paper/${metaPaper}/meta-lookup`, { doi });
    if (!j.ok) { metaMsg(j.message, true); return; }
    const labels = META_LABELS(), found = document.getElementById("meta_found");
    const diff = META_FIELDS.filter(f => (j.values[f] || "") && (j.values[f] || "") !== (metaInput(f).value || ""));
    found.textContent = "";
    if (!diff.length) { metaMsg(t("查到的信息和现在一样。")); return; }
    metaMsg("");
    const table = document.createElement("table");
    for (const f of diff) {
      const tr = table.insertRow();
      const c0 = tr.insertCell(), cb = document.createElement("input");
      cb.type = "checkbox"; cb.checked = true; cb.dataset.field = f; c0.append(cb, " " + labels[f]);
      const shorten = v => (v || "").length > 160 ? v.slice(0, 160) + "…" : (v || "—");
      tr.insertCell().textContent = shorten(metaInput(f).value); tr.cells[1].className = "old";
      tr.insertCell().textContent = shorten(j.values[f]);
    }
    const head = document.createElement("p"); head.className = "small muted"; head.textContent = t("查到的信息和现在不同的项：勾选要采用的");
    const actions = document.createElement("div"); actions.className = "row-actions";
    const use = document.createElement("button"); use.type = "button"; use.textContent = t("采用勾选的");
    use.addEventListener("click", () => {
      table.querySelectorAll("input[data-field]:checked").forEach(cb => { metaInput(cb.dataset.field).value = j.values[cb.dataset.field]; });
      found.hidden = true; metaMsg(t("已填入，确认无误后点「保存」。"));
    });
    actions.append(use);
    found.append(head, table, actions); found.hidden = false;
  });
  metaDlg?.querySelector("form")?.addEventListener("submit", async e => {
    e.preventDefault();
    const values = {};
    META_FIELDS.forEach(f => { const v = metaInput(f).value; if (v !== (metaLoaded[f] || "")) values[f] = v; });
    if (!Object.keys(values).length) { metaDlg.close(); return; }
    const j = await api(`/paper/${metaPaper}/meta-edit`, { values });
    if (!j.ok) {
      metaMsg(j.message, true);
      if (j.conflict) {
        const a = document.createElement("a"); a.href = `/?id=${j.conflict.id}`; a.textContent = " " + t("打开那篇");
        document.getElementById("meta_msg").append(a);
      }
      return;
    }
    metaDlg.close();
    const id = metaPaper;
    toast(t("已保存。你改过的项不会再被自动覆盖。"));
    if (j.suggest_recard && await dialog(t("题目改动比较大，现在的卡片是按原来的信息写的。要按新信息重新生成卡片吗？（调用一次模型；失败时保留原卡片）"), { okText: t("重新生成") })) {
      const r = await api(`/paper/${id}/recard`);
      if (r.ok) { toast(r.message); startPolling(); }
    }
    if (window.pmOpenPaper && document.querySelector(`.panel[data-paper="${id}"]`)) window.pmOpenPaper(String(id), false);
    else if (!list) location.reload();
    refreshList();
  });
  document.addEventListener("click", e => {
    const b = e.target.closest('[data-action="edit-meta"]');
    if (!b) return;
    const id = b.dataset.paper || b.closest("[data-paper]")?.dataset.paper;
    if (id) window.pmEditMeta(id);
  });

  // ------------------------------------------------------------ figures + lightbox
  const lb = document.getElementById("lightbox");
  const lbAsk = document.getElementById("lb_ask"), lbChat = document.getElementById("lb_chat");
  const lbExplain = document.getElementById("lb_explain"), lbClose = document.getElementById("lb_close");
  let lbFig = null, lbOpener = null, detailsRequest = null, verifiedFigure = null;
  const hasRevision = f => typeof f.revision === "string" && /^[a-f0-9]{64}$/i.test(f.revision);
  const figureImage = (f, scale) => `/api/figure/${f.id}.png?scale=${scale}&crop=1`
    + (hasRevision(f) ? "&revision=" + encodeURIComponent(f.revision) : "");
  function paintFigure(f) {
    document.getElementById("lb_title").textContent = f.label + (f.paper ? " · " + f.paper : "");
    const image = document.getElementById("lb_img");
    image.alt = f.label;
    image.src = figureImage(f, 2);
    document.getElementById("lb_legend").textContent = f.legend || "";
    document.getElementById("lb_expl").innerHTML = f.explanation_html || "";
    document.getElementById("lb_notes").hidden = !f.explanation_html;
    document.getElementById("lb_page").href = `/reader/${f.paper_id}?page=${f.page + 1}`;
    paintRef(f);
  }
  // drawing references: keep a figure, note why, correct its plot types
  const lbRefBtn = document.getElementById("lb_ref_btn"), lbRefNote = document.getElementById("lb_ref_note");
  const lbTypes = document.getElementById("lb_types");
  function paintRef(f) {
    if (!lbRefBtn) return;
    const on = !!f.is_ref;
    lbRefBtn.setAttribute("aria-pressed", String(on));
    lbRefBtn.querySelector("[data-on]").hidden = !on; lbRefBtn.querySelector("[data-off]").hidden = on;
    lbRefNote.hidden = !on;
    if (document.activeElement !== lbRefNote) lbRefNote.value = f.ref_note || "";
    const types = new Set(f.types || []);
    lbTypes.hidden = !Array.isArray(f.types);
    lbTypes.previousElementSibling.hidden = lbTypes.hidden;
    lbTypes.querySelectorAll("[data-type]").forEach(b => {
      const pressed = types.has(b.dataset.type);
      b.classList.toggle("on", pressed); b.setAttribute("aria-pressed", String(pressed));
    });
  }
  function syncCard(f) {  // keep the gallery card in step with the lightbox
    document.querySelectorAll(".fig-card[data-fig]").forEach(card => {
      let d; try { d = JSON.parse(card.dataset.fig); } catch (_) { return; }
      if (d.id !== f.id) return;
      Object.assign(d, { is_ref: f.is_ref, ref_note: f.ref_note, types: f.types });
      card.dataset.fig = JSON.stringify(d);
      card.classList.toggle("is-ref", !!f.is_ref);
      let mark = card.querySelector(".fig-ref-mark");
      if (f.is_ref && !mark) { mark = document.createElement("b"); mark.className = "fig-ref-mark"; mark.textContent = "★"; card.prepend(mark); }
      if (!f.is_ref) mark?.remove();
    });
  }
  async function saveRef(f, on, note) {
    const j = await api(`/api/figure/${f.id}/ref`, note === undefined ? { on } : { on, note });
    if (!j.ok) { toast(j.message || t("网络错误")); return; }
    f.is_ref = on; if (note !== undefined) f.ref_note = note; if (!on) f.ref_note = "";
    if (f === lbFig) paintRef(f);
    syncCard(f);
  }
  lbRefBtn?.addEventListener("click", async () => {
    const f = lbFig; if (!f) return;
    await saveRef(f, !f.is_ref);
    if (f.is_ref) { toast(t("已收藏为参考图")); lbRefNote.focus(); }
  });
  lbRefNote?.addEventListener("change", () => { const f = lbFig; if (f) saveRef(f, true, lbRefNote.value); });
  lbTypes?.addEventListener("click", async e => {
    const b = e.target.closest("[data-type]"); const f = lbFig; if (!b || !f) return;
    const j = await api(`/api/figure/${f.id}/type`, { kind: b.dataset.type, on: !b.classList.contains("on") });
    if (!j.ok) { toast(j.message || t("网络错误")); return; }
    f.types = j.types; if (f === lbFig) paintRef(f); syncCard(f);
  });
  // The gallery carries lightweight thumbnail records. Resolve the PDF revision
  // and any existing explanation from the owning paper before attaching the image.
  function fullFigure(f) {
    if (f === verifiedFigure) return Promise.resolve(f);
    if (detailsRequest) return detailsRequest;
    const request = fetch(`/api/figures/${f.paper_id}`).then(async response => {
      if (!response.ok) throw new Error(t("网络错误"));
      const figures = await response.json();
      const found = figures.find(item => item.id === f.id && item.label === f.label);
      if (!found || !hasRevision(found) || (hasRevision(f) && f.revision !== found.revision))
        throw new Error(t("图表已更新，请刷新页面后重新打开。"));
      if (f === lbFig) { Object.assign(f, found); verifiedFigure = f; paintFigure(f); }
      return f;
    }).finally(() => { if (detailsRequest === request) detailsRequest = null; });
    detailsRequest = request;
    return request;
  }
  function figureChat(show) {
    lbAsk.setAttribute("aria-expanded", String(show));
    lbChat.hidden = !show;
    document.getElementById("lb_detail").hidden = show;
    lbChat.parentElement.classList.toggle("has-chat", show);
    window.pmFigureChat?.(show ? lbFig : null);
  }
  async function askFigure() {
    const f = lbFig;
    if (!f) return;
    lbAsk.disabled = true;
    try {
      await fullFigure(f);
      if (f === lbFig) figureChat(true);
    } catch (err) { if (f === lbFig) toast(err.message || t("网络错误")); }
    finally { if (f === lbFig) lbAsk.disabled = false; }
  }
  function openFigure(f) {
    if (!lb) return;
    const continueChat = !lb.hidden && !lbChat.hidden;
    if (lb.hidden) lbOpener = document.activeElement;
    figureChat(false);
    lbFig = { ...f }; detailsRequest = verifiedFigure = null;
    lbAsk.disabled = lbExplain.disabled = false;
    paintFigure(lbFig); lb.hidden = false;
    if (continueChat) askFigure();
    else { lbAsk.focus({ preventScroll: true }); fullFigure(lbFig).catch(() => {}); }
  }
  window.pmOpenFigure = openFigure;
  function refreshCrop(row) {
    if(lbFig?.id===row.id && (!lbFig.revision || lbFig.revision===row.revision)){
      Object.assign(lbFig,row);
      verifiedFigure=lbFig;
      paintFigure(lbFig);
    }
    for (const box of document.querySelectorAll('[data-figures]')) {
      const match=box._figures?.find(f=>f.id===row.id);
      if(match) Object.assign(match,row);
    }
    for(const img of document.querySelectorAll('img[src*="/api/figure/'+row.id+'.png"]')) {
      const u=new URL(img.src); u.searchParams.set('refresh',Date.now()); img.src=u;
      const card=img.closest('[data-fig]');
      if(card) card.dataset.fig=JSON.stringify({...JSON.parse(card.dataset.fig), ...row});
    }
  }
  window.addEventListener('storage',async event=>{
    if(event.key!=='pm-figure-replaced' || !event.newValue)return;
    try {
      const {paper,id}=JSON.parse(event.newValue);
      const rows=await (await fetch('/api/figures/'+paper)).json();
      const row=rows.find(f=>f.id===id);
      if(row) refreshCrop(row);
    } catch { /* Reopening the figure also resolves the current revision. */ }
  });
  const recrop = document.querySelector('#lb_recrop');
  if (recrop) recrop.onclick = async () => {
    try {
      const f = await fullFigure(lbFig);
      const dialog = document.createElement('dialog'), frame = document.createElement('iframe');
      dialog.className='figure-crop-dialog';
      dialog.setAttribute('aria-label',t('重新框选'));
      const close = document.createElement('button'); close.textContent=t('关闭');
      frame.title=t('重新框选');
      frame.src='/reader/'+f.paper_id+'?embed=1&page='+(f.page+1)+'&crop='+f.id+'&revision='+f.revision;
      dialog.append(close,frame); document.body.append(dialog); dialog.showModal();
      close.onclick=()=>dialog.close();
      async function receive(event) {
        if(event.origin!==location.origin || event.source!==frame.contentWindow || event.data?.crop!==f.id) return;
        dialog.close();
        const latest=await (await fetch('/api/figures/'+f.paper_id)).json();
        const row=latest.find(item=>item.id===f.id);
        if (!row) return location.reload();
        refreshCrop(row);
        localStorage.setItem('pm-figure-replaced',JSON.stringify({id:f.id,paper:f.paper_id,at:Date.now()}));
        window.pmToast(t('图片已更正，可重新解读。'));
      }
      window.addEventListener('message',receive);
      dialog.onclose=()=>{window.removeEventListener('message',receive);dialog.remove()};
    } catch (error) { window.pmToast(error.message); }
  };
  function closeFigure() {
    if (!lb || lb.hidden) return;
    figureChat(false);
    lbFig = detailsRequest = verifiedFigure = null; lb.hidden = true;
    if (lbOpener?.isConnected) lbOpener.focus({ preventScroll: true });
    lbOpener = null;
  }
  if (lbAsk) lbAsk.onclick = () => { if (lbChat.hidden) askFigure(); else figureChat(false); };
  if (lbClose) lbClose.onclick = closeFigure;
  lb?.addEventListener("click", e => { if (e.target === lb) closeFigure(); });
  document.addEventListener("keydown", e => { if (e.key === "Escape" && !document.querySelector("dialog[open]")) closeFigure(); });
  if (lbExplain) lbExplain.onclick = async () => {
    const f = lbFig;
    if (!f) return;
    figureChat(false); lbExplain.disabled = true;
    try {
      await fullFigure(f);
      if (f !== lbFig) return;
      document.getElementById("lb_expl").innerHTML = `<p class="job-line"><span class="spinner"></span>${t("模型正在看图…")}</p>`;
      const j = await api(`/api/figure/${f.id}/explain`, { revision: f.revision });
      if (f !== lbFig) return;
      if (j.ok) f.explanation_html = j.html;
    } catch (err) { if (f === lbFig) toast(err.message || t("网络错误")); }
    finally {
      if (f === lbFig) { lbExplain.disabled = false; paintFigure(f); }
    }
  };
  const lbNotes = document.getElementById("lb_notes");
  if (lbNotes) lbNotes.onclick = async () => {
    const f = lbFig;
    if (!f) return;
    try {
      await fullFigure(f);
      if (f === lbFig && (await api(`/api/figure/${f.id}/to-notes`, { revision: f.revision })).ok)
        toast(t("已加到这篇论文的「我的笔记」"));
    } catch (err) { if (f === lbFig) toast(err.message || t("网络错误")); }
  };
  async function loadFigures(box) {
    if (box.dataset.loaded) return; box.dataset.loaded = "1";
    const pid = box.dataset.figures;
    const figs = await (await fetch(`/api/figures/${pid}`)).json();
    box._figures = figs;
    box.innerHTML = figs.length ? figs.map((f, i) => `<a href="#" class="fig-card" data-i="${i}"><img loading="lazy" src="${figureImage(f, 1)}" alt=""><span>${f.label}${f.explanation_html ? " · 已讲解" : ""}</span></a>`).join("")
      : `<p class="muted small">${t("没有找到带图注的图（扫描版或排版特殊的 PDF 可能识别不到）。")}</p>`;
    box.addEventListener("click", e => { const a = e.target.closest(".fig-card"); if (!a) return; e.preventDefault(); openFigure({ ...figs[+a.dataset.i], paper_id: +pid }); });
  }
  document.addEventListener("click", e => {
    const t = e.target.closest('.tab[data-tab="figures"]');
    if (t) { const box = t.closest(".panel").querySelector("[data-figures]"); box && loadFigures(box); }
  });

  // star straight from the paper list (capture phase so the row link doesn't open)
  document.addEventListener("click", async e => {
    const st = e.target.closest("[data-row-star]"); if (!st) return;
    e.preventDefault(); e.stopPropagation();
    const pid = st.closest(".paper-row").dataset.id;
    if ((await api(`/paper/${pid}/meta`, { starred: st.dataset.rowStar !== "1" })).ok) {
      refreshList(); refreshSidebarCounts();
      const panel = document.querySelector(`.panel[data-paper="${pid}"]`);
      if (panel) openPaper(pid, false);
    }
  }, true);

  // reading status + star (panel header)
  document.addEventListener("click", async e => {
    const star = e.target.closest(".star-btn"), seg = e.target.closest("[data-rs-val]");
    if (!star && !seg) return;
    const pid = e.target.closest(".panel").dataset.paper;
    const body = star ? { starred: star.dataset.star !== "1" } : { read_status: seg.dataset.rsVal };
    if ((await api(`/paper/${pid}/meta`, body)).ok) {
      openPaper(pid, false); refreshList();
      if (star) refreshSidebarCounts();
      if (seg) document.dispatchEvent(new Event("papermap:read-status"));
    }
  });

  // export references
  async function exportRefs(fmt, query, extension = fmt) {
    const bulk = Array.isArray(query);
    const url = "/export." + fmt + (bulk ? "" : "?" + query);
    const save = window.pywebview?.api?.save_text;
    if (!save && !bulk) { location.href = url; return; }
    try {
      const response = await fetch(url, bulk ? {
        method:"POST", headers:{"Content-Type":"application/json"},
        body:JSON.stringify({csrf, ids:query.map(Number)})
      } : {});
      if (!response.ok) throw Error();
      const name = "papermap." + extension;
      if (save) {
        const path = await window.pywebview.api.save_text(name, await response.text());
        if (path) toast(t("已保存到 ") + path);
      } else {
        const link = document.createElement("a");
        link.href = URL.createObjectURL(await response.blob());
        link.download = name;
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 30000);
      }
    } catch { toast(t("导出失败，请检查模板是否仍已启用")); }
  }
  function exportMenu(x, y, ids) {
    const cur = list ? list.dataset.c || "" : "";
    const scopeQ = ids.length > 200 && library?.selection ? ids :
      ids.length ? `ids=${ids.join(",")}` : (cur ? "c=" + encodeURIComponent(cur) : "");
    const what = ids.length ? `${t("所选")} ${ids.length} ${t("篇")}` : (cur ? t("当前分组") : t("全部论文"));
    const templates = JSON.parse(document.getElementById("plugin_exports")?.textContent || "[]");
    showMenu(x, y, [{ label: `${t("导出")}${what}` },
      { text: "BibTeX（.bib）", run: () => exportRefs("bib", scopeQ) },
      { text: "RIS（EndNote / Zotero）", run: () => exportRefs("ris", scopeQ) },
      ...templates.map(t => ({ text: t.name, run: () => exportRefs(t.id, scopeQ, t.extension) }))]);
  }
  window.pmExportMenu = exportMenu;
  document.addEventListener("click", e => {
    const b = e.target.closest("#export_btn"); if (!b) return;
    const r = b.getBoundingClientRect();
    exportMenu(r.left, r.bottom + 4, multiIds());
  });

  async function newGroup(parentId = null, paperIds = []) {
    const name = await dialog(parentId ? t("新建子分组：") : t("新建分组："), { input: true, okText: t("创建") });
    if (!name) return;
    const j = await api("/api/collections", { name, parent_id: parentId, paper_ids: paperIds });
    if (j.ok) { toast(`${t("已创建「")}${name}」`); refreshSidebar(); }
  }
  const groupList = () => [...document.querySelectorAll(".coll[data-cid]")].filter(a => /^\d+$/.test(a.dataset.cid))
    .map(a => ({ id: a.dataset.cid, name: a.querySelector(".name").textContent, depth: +getComputedStyle(a).getPropertyValue("--d") || 0 }));
  function selectedPaperIds(row) {
    const multi = multiIds();
    return row && multi.includes(row.dataset.id) ? multi : row ? [row.dataset.id] : multi;
  }

  document.addEventListener("click", e => {
    // A parent group opens its sub-groups when its name is clicked, not only from the small arrow;
    // clicking the group you are already on folds it again.
    // 全部论文 folds like the sidebar sections (文献与研究…): on its own list a click on the row folds or
    // unfolds what is under it; from anywhere else the click opens the list with those items shown (2026-12-15).
    const rootRow = !e.metaKey && !e.ctrlKey && !e.shiftKey && !e.target.closest(".caret") && e.target.closest(".coll-root");
    if (rootRow) {
      const c = closed(), box = document.querySelector('[data-children-of="root"]');
      if (rootRow.classList.contains("active")) {
        e.preventDefault(); e.stopPropagation();
        if (box) box.removeAttribute("data-here");
        c.has("root") ? c.delete("root") : c.add("root");
      } else c.delete("root");
      try { localStorage.setItem(closedKey, JSON.stringify([...c])); } catch (err) { /* private mode */ }
      applyCollapsed();
      return;
    }
    const parentRow = !e.target.closest(".caret") && !e.metaKey && !e.ctrlKey && !e.shiftKey &&
      e.target.closest(".coll[data-cid]");
    const rowCaret = parentRow && parentRow.querySelector(".caret.has");
    if (rowCaret) {
      const key = rowCaret.dataset.toggle, c = closed();
      const shut = key.startsWith("~") ? !c.has(key) : c.has(key);
      const box = document.querySelector(`[data-children-of="${key}"]`);
      const here = parentRow.classList.contains("active");
      if (shut || !here) {
        if (shut) { key.startsWith("~") ? c.add(key) : c.delete(key); }
      } else if (box && !box.hasAttribute("data-here")) {
        key.startsWith("~") ? c.delete(key) : c.add(key);
      } else if (box) {
        box.removeAttribute("data-here"); key.startsWith("~") ? c.delete(key) : c.add(key);
      }
      try { localStorage.setItem(closedKey, JSON.stringify([...c])); } catch (err) { /* private mode */ }
      applyCollapsed();
      if (here) { e.preventDefault(); e.stopPropagation(); return; }  // already showing it: only fold/unfold
      return;  // the link still opens that list
    }
    const head = e.target.closest("[data-purpose-head]");
    const caret = e.target.closest(".caret.has") || (head && head.querySelector(".caret.has"));
    if (caret) {
      e.preventDefault(); e.stopPropagation();
      const key = caret.dataset.toggle, c = closed();
      const box = document.querySelector(`[data-children-of="${key}"]`);
      if (box && box.hasAttribute("data-here")) box.removeAttribute("data-here");  // the user folds it by hand
      c.has(key) ? c.delete(key) : c.add(key);
      try { localStorage.setItem(closedKey, JSON.stringify([...c])); } catch (err) { /* private mode */ }
      applyCollapsed(); return;
    }
    if (e.target.closest("#coll_new")) newGroup();
    const rm = e.target.closest("[data-remove-group]");
    if (rm) {
      const pid = rm.closest(".panel").dataset.paper;
      api(`/api/collections/${rm.dataset.removeGroup}/remove`, { paper_ids: [pid] }).then(j => j.ok && refreshSidebar());
    }
  }, true);
  document.addEventListener("change", async e => {
    const tsel = e.target.closest("[data-translate]"), ssel = e.target.closest("[data-skill]");
    if (tsel || ssel) {
      const el = tsel || ssel, value = el.value; el.value = ""; if (!value) return;
      const pid = el.closest(".panel").dataset.paper;
      let j;
      if (tsel) {
        j = await api(`/paper/${pid}/translate`, { service: value });
        if (j.need_ack) {
          if (!(await dialog(t("使用 bilibili 免费翻译时，论文正文会发送到 B 站的服务器（index-translate.bilibili.com）。确定继续？以后不再询问。"), { okText: t("继续翻译") }))) return;
          j = await api(`/paper/${pid}/translate`, { service: value, ack: true });
        }
      } else {
        j = await api(`/paper/${pid}/skill`, { skill: value });
      }
      if (j.ok) { toast(tsel ? t("已开始翻译，完成后会出现「译文对照」标签") : t("已开始解读，完成后会出现新标签")); openPaper(pid, false); startPolling(); }
      return;
    }
    const proj = e.target.closest("[data-add-project]");
    if (proj && proj.value) {
      const ppid = proj.closest(".panel").dataset.paper;
      api(`/api/projects/${proj.value}/link`, { kind: "paper", ref: ppid }).then(j => {
        if (j.ok) { toast(t("已加入项目")); openPaper(ppid, false); } else toast(j.message || t("没有成功，请再试一次"));
      });
      return;
    }
    const sel = e.target.closest("[data-add-group]"); if (!sel || !sel.value) return;
    const pid = sel.closest(".panel").dataset.paper;
    api(`/api/collections/${sel.value}/add`, { paper_ids: [pid] }).then(j => { if (j.ok) { toast(t("已加入分组")); refreshSidebar(); } });
  });

  // 补译: translate only the paragraphs missing from (or split differently in) the saved translation
  document.addEventListener("click", async e => {
    const btn = e.target.closest("[data-patch-translation]"); if (!btn) return;
    const pid = btn.dataset.patchTranslation;
    btn.disabled = true;
    let j = await api(`/paper/${pid}/translate`, { service: "", reuse: true });
    if (j.need_ack) {
      if (!(await dialog(t("使用 bilibili 免费翻译时，论文正文会发送到 B 站的服务器（index-translate.bilibili.com）。确定继续？以后不再询问。"), { okText: t("继续翻译") }))) { btn.disabled = false; return; }
      j = await api(`/paper/${pid}/translate`, { service: "", reuse: true, ack: true });
    }
    if (!j.ok) { btn.disabled = false; toast(j.message || t("操作失败")); return; }
    btn.textContent = t("补译中");
    toast(t("已开始补译：只翻译漏掉的段落，完成后译文自动更新"));
  });

  document.addEventListener("contextmenu", e => {
    const g = e.target.closest(".coll[data-cid]");
    if (g && /^\d+$/.test(g.dataset.cid)) {
      e.preventDefault();
      const id = g.dataset.cid, name = g.querySelector(".name").textContent;
      showMenu(e.clientX, e.clientY, [
        { text: t("新建子分组…"), run: () => newGroup(id) },
        { text: t("重命名…"), run: async () => {
          const n = await dialog(t("重命名分组："), { input: true, value: name, okText: t("保存") });
          if (n && n !== name && (await api(`/api/collections/${id}/rename`, { name: n })).ok) refreshSidebar();
        } },
        { text: t("移到最上层"), run: async () => { if ((await api(`/api/collections/${id}/move`, { parent_id: null })).ok) refreshSidebar(); } },
        "-",
        { text: t("删除分组…"), danger: true, run: async () => {
          if (await dialog(`${t("删除分组「")}${name}${t("」及其子分组？里面的论文不会被删除，仍在「全部论文」里。")}`, { okText: t("删除"), danger: true })) {
            if ((await api(`/api/collections/${id}/delete`)).ok) {
              if (new URLSearchParams(location.search).get("c") === id) location.href = "/"; else refreshSidebar();
            }
          }
        } },
      ]);
      return;
    }
    if (g && (g.dataset.cid === "star" || g.dataset.cid.startsWith("u:"))) {  // export a starred / purpose list
      e.preventDefault();
      const scopeQ = "c=" + encodeURIComponent(g.dataset.cid), name = g.querySelector(".name").textContent;
      showMenu(e.clientX, e.clientY, [{ label: `${t("导出")}「${name}」` },
        { text: "BibTeX（.bib）", run: () => exportRefs("bib", scopeQ) },
        { text: "RIS（EndNote / Zotero）", run: () => exportRefs("ris", scopeQ) }]);
      return;
    }
    const row = e.target.closest(".paper-row");
    if (row && list) {
      e.preventDefault();
      if (!row.classList.contains("multi")) {
        if (library?.clearSelection) library.clearSelection();
        else list.querySelectorAll(".multi").forEach(r => r.classList.remove("multi"));
      }
      const ids = selectedPaperIds(row), cur = list.dataset.c;
      const groups = groupList();
      const items = [{ label: ids.length > 1 ? `${t("已选")} ${ids.length} ${t("篇 · 加入分组")}` : t("加入分组") }];
      groups.forEach(gr => items.push({ text: "　".repeat(gr.depth) + gr.name, run: async () => {
        const j = await api(`/api/collections/${gr.id}/add`, { paper_ids: ids });
        if (j.ok) { toast(`${t("已加入「")}${gr.name}」`); refreshSidebar(); }
      } }));
      items.push({ text: t("＋ 新建分组并加入…"), run: () => newGroup(null, ids) });
      items.push("-", { text: t("导出参考文献…"), run: () => exportMenu(e.clientX, e.clientY, ids) });
      items.push({ text: t("用这些论文写一段…"), run: () => { location.href = "/write?ids=" + ids.join(","); } });
      if (ids.length === 1) items.push({ text: t("编辑信息…"), run: () => window.pmEditMeta(ids[0]) });
      items.push({ text: ids.length > 1 ? `${t("删除所选")} ${ids.length} ${t("篇…")}` : t("删除这篇论文…"), danger: true, run: () => window.pmDeletePapers(ids) });
      if (ids.length > 1 && workspace) items.push({ text:t("多篇阅读"), run:() => window.pmOpenStudy(ids) });
      if (ids.length > 1) items.push({ text: `${t("对比所选")} ${ids.length} ${t("篇论文")}`, run: () => { location.href = "/compare?ids=" + ids.join(","); } });
      const tags = JSON.parse(document.getElementById("purpose_tags")?.textContent || "[]");
      if (tags.length) {
        items.push("-", { label: t("标记用途") });
        tags.forEach(u => items.push({ text: "#" + u.label, run: async () => {
          if ((await api("/api/purposes", { paper_ids: ids, tag: u.tag, on: true })).ok) { toast(`${t("已标记")}「${u.label}」`); refreshSidebar(); }
        } }));
      }
      if (/^\d+$/.test(cur || "")) {
        items.push("-", { text: t("从当前分组移除"), run: async () => { if ((await api(`/api/collections/${cur}/remove`, { paper_ids: ids })).ok) refreshSidebar(); } });
      }
      showMenu(e.clientX, e.clientY, items);
    }
  });

  // drag papers onto groups; drag groups onto groups (nest) or onto 全部论文 (top level)
  const PAPERS = "text/x-papermap-papers", GROUP = "text/x-papermap-group";
  document.addEventListener("dragstart", e => {
    const row = e.target.closest && e.target.closest(".paper-row");
    if (row) {
      const ids = selectedPaperIds(row);
      e.dataTransfer.setData(PAPERS, JSON.stringify(ids));
      e.dataTransfer.effectAllowed = "copy";
      const ghost = document.createElement("div"); ghost.className = "drag-ghost";
      ghost.textContent = ids.length > 1 ? `${ids.length} ${t("篇论文")}` : row.querySelector(".t").textContent.slice(0, 40);
      document.body.appendChild(ghost); e.dataTransfer.setDragImage(ghost, 10, 10); setTimeout(() => ghost.remove(), 0);
      return;
    }
    const g = e.target.closest && e.target.closest(".coll[data-cid]");
    if (g && /^\d+$/.test(g.dataset.cid)) { e.dataTransfer.setData(GROUP, g.dataset.cid); e.dataTransfer.effectAllowed = "move"; }
  });
  const targetOf = e => e.target.closest && e.target.closest(".coll[data-cid], .coll-root");
  document.addEventListener("dragover", e => {
    const t = targetOf(e); if (!t) return;
    const types = [...e.dataTransfer.types];
    const okPapers = types.includes(PAPERS) && /^(\d+|star|u:.+)$/.test(t.dataset.cid || "");
    const okGroup = types.includes(GROUP) && (/^\d+$/.test(t.dataset.cid || "") || t.dataset.cid === "root");
    if (okPapers || okGroup) { e.preventDefault(); t.classList.add("drop-target"); }
  });
  document.addEventListener("dragleave", e => { const t = targetOf(e); t && t.classList.remove("drop-target"); });
  document.addEventListener("drop", async e => {
    const target = targetOf(e); if (!target) return;
    target.classList.remove("drop-target");
    const papers = e.dataTransfer.getData(PAPERS), group = e.dataTransfer.getData(GROUP);
    if (papers && (target.dataset.cid === "star" || (target.dataset.cid || "").startsWith("u:"))) {
      e.preventDefault();
      const ids = JSON.parse(papers), name = target.querySelector(".name").textContent;
      const j = target.dataset.cid === "star"
        ? await Promise.all(ids.map(id => api(`/paper/${id}/meta`, { starred: true }))).then(rs => ({ ok: rs.every(r => r.ok) }))
        : await api("/api/purposes", { paper_ids: ids, tag: target.dataset.cid.slice(2), on: true });
      if (j.ok) { toast(`${t("已加入「")}${name}」`); refreshSidebar(); }
    } else if (papers && /^\d+$/.test(target.dataset.cid)) {
      e.preventDefault();
      const ids = JSON.parse(papers), name = target.querySelector(".name").textContent;
      const j = await api(`/api/collections/${target.dataset.cid}/add`, { paper_ids: ids });
      if (j.ok) { toast(j.added ? `${t("已加入「")}${name}」${ids.length > 1 ? `（${j.added} 篇）` : ""}` : `${t("已经在「")}${name}${t("」里了")}`); refreshSidebar(); }
    } else if (group) {
      e.preventDefault();
      const parent = target.dataset.cid === "root" ? null : target.dataset.cid;
      if (parent === group) return;
      if ((await api(`/api/collections/${group}/move`, { parent_id: parent })).ok) refreshSidebar();
    }
  });
})();

// Review page: "establish as new field" opens its form inline.
document.addEventListener("click", e => {
  const open = e.target.closest("[data-pf-open]"), cancel = e.target.closest("[data-pf-cancel]");
  if (!open && !cancel) return;
  const item = (open || cancel).closest(".review-item"), form = item && item.querySelector("[data-pf-form]");
  if (!form) return;
  form.hidden = !!cancel || !form.hidden;
  item.querySelector("[data-pf-open]").classList.toggle("open", !form.hidden);
  if (!form.hidden) form.querySelector("input[name=name_zh]").focus();
});

// "Checked" on a passage that changed between a preprint and its published version.
document.addEventListener("click", async e => {
  const b = e.target.closest("[data-vcheck]"); if (!b) return;
  b.disabled = true;
  const r = await fetch(`/api/version-checks/${b.dataset.vcheck}`, { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ csrf: document.body.dataset.csrf }) }).then(x => x.json()).catch(() => ({}));
  if (r.ok) { const item = b.closest("[data-vcheck-item]"); item.classList.add("done"); b.replaceWith(Object.assign(document.createElement("span"), { className: "muted small", textContent: (window.t ? t("已核对") : "已核对") })); }
  else b.disabled = false;
});

document.addEventListener("submit", async event => {
  const form = event.target.closest("[data-supplement-upload]");
  if (!form) return;
  event.preventDefault();
  const submit = form.querySelector("button");
  if (submit.disabled) return;
  const status = form.querySelector("[data-upload-status]");
  submit.disabled = true;
  status.textContent = t("正在添加补充材料…");
  try {
    const response = await fetch(form.action, {method: "POST", body: new FormData(form)});
    const data = await response.json();
    if (!response.ok || !data.ok) throw new Error(data.detail || t("添加失败，请重试。"));
    location.assign(data.url);
  } catch (error) {
    status.textContent = error.message || t("添加失败，请重试。");
  } finally {
    submit.disabled = false;
  }
});

// Sample library: six open-access papers imported the normal way into their own group.
document.addEventListener("click", async e => {
  const b = e.target.closest("[data-demo-import]"); if (!b) return;
  e.preventDefault(); e.stopPropagation();
  b.disabled = true;
  const t = s => (window.t ? window.t(s) : s);
  const r = await fetch("/api/demo/import", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ csrf: document.body.dataset.csrf }) }).then(x => x.json()).catch(() => ({}));
  if (!r.ok && !r.running) { b.disabled = false; window.pmToast && window.pmToast(t("导入失败")); return; }
  const tick = async () => {
    const s = await fetch("/api/demo/status").then(x => x.json()).catch(() => null);
    if (!s) return setTimeout(tick, 3000);
    b.textContent = `${t("正在导入示例论文…")} ${s.done}/${s.papers}`;
    if (s.running) return setTimeout(tick, 2500);
    window.pmToast && window.pmToast(`${t("示例论文已导入")}：${s.added}${s.failed ? ` · ${t("失败")} ${s.failed}` : ""}`);
    setTimeout(() => { location.href = "/"; }, 800);
  };
  tick();
}, true);
