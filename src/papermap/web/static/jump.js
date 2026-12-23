// ⌘K / Ctrl+K: jump to any page, paper, field, research question, tool or handbook.
(() => {
  const t = s => (window.t ? window.t(s) : s);
  const esc = s => String(s || "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const KIND = { page: "页面", paper: "论文", field: "学科", question: "问题", tool: "工具", handbook: "手册", action: "操作", ai: "AI" };
  // The last row always offers the instruction to the AI that operates PaperMap (CLAUDE.md §21).
  const aiItem = q => (q && window.pmOperate ? [{ kind: "ai", label: t("让 AI 做：") + q, hint: t("先列操作单，你点执行才改"), text: q }] : []);
  function pages() {
    const links = new Map();
    for (const a of document.querySelectorAll(".sidebar .nav a[href], .sidebar .settings-nav a[href]")) {
      const url = a.getAttribute("href");
      const label = (a.querySelector(".name") || a.querySelector("span") || a).textContent.trim();
      if (label && url.startsWith("/") && !links.has(url)) links.set(url, { kind: "page", label, hint: "", url });
    }
    return [...links.values()];
  }

  let closeDialog = null;
  function open(commands = false) {
    if (closeDialog || document.querySelector?.("dialog[open]")) return;
    window.pmCloseWelcome?.();
    const commandsOnly = commands === true && !!window.pmQuickActions;
    const actions = window.pmQuickActions?.() || [];
    const previous = document.activeElement;
    const root = document.createElement("div");
    root.className = "jump";
    root.innerHTML = `<div class="jump-box" role="dialog" aria-label="${esc(commandsOnly ? t("快捷操作") : t("快速跳转"))}"><input type="search" placeholder="${esc(commandsOnly ? t("搜索快捷操作…") : t("跳转到页面、论文、学科、研究问题…"))}" autocomplete="off">`
      + `<ul class="jump-list"></ul><div class="jump-foot">${esc(t("↑↓ 选择 · ↩ 打开 · Esc 关闭"))}</div></div>`;
    document.body.appendChild(root);
    const input = root.querySelector("input"), list = root.querySelector(".jump-list"), navigation = pages();
    let items = [], sel = 0, timer = null, request = null, enterPending = false;

    function cancel() {
      clearTimeout(timer); timer = null;
      request?.abort(); request = null;
      enterPending = false;
    }
    function close() { cancel(); root.remove(); closeDialog = null; previous?.focus?.({preventScroll:true}); }
    closeDialog = close;
    function go(i) {
      const it = items[i]; if (!it) return;
      close();
      if (it.kind === "ai") window.pmOperate(it.text);
      else if (window.pmOpenDestination) window.pmOpenDestination(it);
      else location.href = it.url;
    }
    function draw(waiting = false) {
      list.innerHTML = items.length ? items.map((it, i) => `<li class="${i === sel ? "on" : ""}" data-i="${i}"><span class="jump-kind">${esc(t(KIND[it.kind] || it.kind))}</span>`
        + `<span class="jump-label">${esc(it.label)}</span><span class="jump-hint">${esc(it.hint)}</span></li>`).join("")
        : waiting ? "" : `<li class="jump-empty">${esc(t("没有找到"))}</li>`;
      list.querySelector("li.on")?.scrollIntoView({ block: "nearest" });
    }
    async function search() {
      timer = null;
      const controller = new AbortController();
      request = controller;
      const q = input.value.trim();
      let remote = [];
      try {
        const response = await fetch("/api/jump?q=" + encodeURIComponent(q), { signal: controller.signal });
        const data = await response.json();
        if (Array.isArray(data?.items)) remote = data.items;
      } catch { /* local pages still work offline */ }
      if (controller.signal.aborted) return;
      request = null;
      items = q ? [...items.filter(i => i.kind !== "ai"), ...remote, ...aiItem(q)] : [...remote, ...navigation];
      draw();
      if (enterPending) go(sel);
    }
    function update(e) {
      // Retire the previous results on input, not when the next debounce expires.
      cancel();
      const low = input.value.trim().toLowerCase();
      const matching = actions.filter(p => (p.label + " " + p.keywords).toLowerCase().includes(low));
      if (commandsOnly) { items = matching; sel = 0; draw(); return; }
      items = low && !e.isComposing ? [...navigation.filter(p => p.label.toLowerCase().includes(low) || p.url.includes(low)),
        ...matching.filter(m => !navigation.some(p => p.label === m.label)), ...aiItem(input.value.trim())] : [];
      sel = 0; draw(true);
      if (!e.isComposing) timer = setTimeout(search, 120);
    }
    input.addEventListener("input", update);
    input.addEventListener("compositionstart", cancel);
    input.addEventListener("compositionend", update);
    input.addEventListener("keydown", e => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        if (!items.length) return;
        list.children[sel].classList.remove("on");
        sel = Math.max(0, Math.min(items.length - 1, sel + (e.key === "ArrowDown" ? 1 : -1)));
        list.children[sel].classList.add("on");
        list.children[sel].scrollIntoView({ block: "nearest" });
      } else if (e.key === "Enter") {
        e.preventDefault();
        if (items.length) go(sel);
        else if (timer !== null || request) {
          enterPending = true;
          if (timer !== null) { clearTimeout(timer); search(); }
        }
      } else if (e.key === "Escape") close();
    });
    root.addEventListener("mousedown", e => { if (e.target === root) close(); });
    list.addEventListener("click", e => { const li = e.target.closest("li[data-i]"); if (li) go(+li.dataset.i); });
    input.focus();
    if (commandsOnly) update({}); else search();
  }
  document.addEventListener("keydown", e => {
    if ((e.metaKey || e.ctrlKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === "k") { e.preventDefault(); closeDialog ? closeDialog() : open(); }
  });
  window.pmJump = open;
  document.addEventListener("click", e => { if (e.target.closest("[data-jump]")) { e.preventDefault(); open(); } });
})();
