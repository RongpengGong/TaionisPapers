// A reader iframe stays in its original DOM parent when the panes swap.
// At most two readers exist. Other papers retain only a small position snapshot.
(() => {
  const root = document.getElementById("study");
  const {papers, key, resume} = JSON.parse(document.getElementById("study-data").textContent);
  if (!papers.length) return;
  const $ = selector => root.querySelector(selector);
  const localKey = "papermap.study." + key;
  const tabKey = "papermap.workspace." + key;
  const ids = papers.map(p => String(p.id)), byId = new Map(papers.map(p => [String(p.id), p]));
  const title = p => p.title || t("无标题论文");
  const number = id => ids.indexOf(String(id)) + 1;
  const stateMatches = state => Array.isArray(state?.group) && state.group.length === ids.length &&
    state.group.every((item, i) => String(item?.id) === ids[i]);
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem(localKey)); } catch {}
  if (stateMatches(resume)) {
    saved = resume;
    try { sessionStorage.setItem(tabKey, JSON.stringify(resume.tabs)); } catch {}
    history.replaceState(null, "", "/study?ids=" + ids.join(","));
  }
  if (!stateMatches(saved)) saved = {};
  const positions = new Map((saved.group || []).map(item => [String(item.id), item.reading]));
  let tabs = [];
  try {
    tabs = JSON.parse(sessionStorage.getItem(tabKey)) || [];
    for (const tab of tabs) {
      const id = String(tab.id);
      if (tab.reading && tab.file === byId.get(id)?.key && (tab.reading.at || 0) > (positions.get(id)?.at ?? -1)) {
        positions.set(id, tab.reading);
      }
    }
  } catch { tabs = []; }
  const panes = [...root.querySelectorAll(".study-sheet")].map(el => ({
    el, select:el.querySelector("select"), slot:el.querySelector(".study-reader-slot"),
    badge:el.querySelector(".study-number"), frame:null, ready:false, id:null, paused:false, pending:null
  }));
  const main = $("#study-body"), pages = $("#study-pages"), drawer = $(".study-drawer");
  const divider = $("#study-split"), resize = $("#study-resize"), mode = $("#study-mode");
  const clamp = (n, min, max) => Math.min(max, Math.max(min, n));
  let focused = panes[saved.focus === "right" && ids.length > 1 ? 1 : 0];
  let single = Boolean(saved.single), ratio = clamp(Number(saved.ratio) || 50, 25, 75);
  let desiredWidth = clamp(Number(saved.drawerWidth) || 366, 290, 760);
  let tool = "", persistTimer, jump = 0, compact = false;
  const toast = msg => window.pmToast(msg, 4500);

  function capture(pane) {
    if (!pane.id || !pane.ready || pane.paused) return;
    try {
      const pos = pane.frame.contentWindow.pmReaderSnapshot();
      if (pos) positions.set(pane.id, pos);
    } catch { /* The PDF can still be navigating. */ }
  }
  function snapshot() {
    for (const pane of panes) capture(pane);
    return {mode:"study", group:ids.map(id => ({id, reading:positions.get(id)})), left:panes[0].id,
      right:panes[1].id, focus:focused === panes[0] ? "left" : "right", single, ratio,
      drawer:tool, drawerWidth:desiredWidth};
  }
  function store() {
    clearTimeout(persistTimer);
    const state = snapshot();
    try { localStorage.setItem(localKey, JSON.stringify(state)); } catch {}
    return state;
  }
  function later() { clearTimeout(persistTimer); persistTimer = setTimeout(store, 480); }
  window.pmStudyFlush = async () => {
    const state = store();
    const saved = await Promise.all(panes.map(p => p.frame?.contentWindow?.pmReaderFlush?.()));
    if (saved.includes(false)) { toast(t("有内容尚未保存，请稍后重试。")); return false; }
    for (const tab of tabs) {
      if (positions.get(String(tab.id))) tab.reading = positions.get(String(tab.id));
    }
    try { sessionStorage.setItem(tabKey, JSON.stringify(tabs)); } catch {}
    return {...state, tabs, current:focused.id};
  };
  window.addEventListener("pagehide", store);
  document.addEventListener("visibilitychange", () => { if (document.hidden) store(); });
  $("#study-back").addEventListener("click", async event => {
    if (event.metaKey || event.ctrlKey || event.shiftKey) return;
    event.preventDefault();
    if (await window.pmStudyFlush()) location.href = $("#study-back").href;
  });

  function showMessage(pane, text, retry) {
    const msg = document.createElement("div");
    msg.className = "study-message"; msg.textContent = text;
    if (retry) {
      const button = document.createElement("button");
      button.textContent = t("重试"); button.onclick = () => mount(pane);
      msg.append(button);
    }
    pane.slot.replaceChildren(msg);
  }
  function select(pane, id) {
    if (!id || id === pane.id) return;
    capture(pane);
    pane.ready = false; pane.frame = null; pane.pending = null; pane.paused = false;
    pane.slot.replaceChildren();
    pane.id = id;
    pane.select.value = id;
    pane.select.title = title(byId.get(id));
    pane.badge.textContent = number(id);
  }
  function mount(pane) {
    const id = pane.id, paper = byId.get(id);
    if (!paper.pdf) {
      showMessage(pane, t("这篇论文没有可用的 PDF，仍可查看证据对照。"));
      return;
    }
    const frame = pane.frame = document.createElement("iframe");
    frame.setAttribute("data-study-reader", id);
    frame.title = title(paper);
    frame._pmPosition = positions.get(id);
    frame.src = "/reader/" + id + "?embed=1&study=1";
    const on = (name, action) => frame.addEventListener("pm-study-" + name, event => {
      if (frame === pane.frame && event.detail === id) action();
    });
    on("ready", () => {
      pane.ready = true;
      if (pane.paused) frame.contentWindow.pmReaderPause(true);
      applyJump(pane);
    });
    on("error", () => {
      pane.ready = false; pane.frame = null;
      showMessage(pane, t("无法打开这份 PDF。"), true);
    });
    on("focus", () => focus(pane));
    on("search", () => open("search", true));
    on("escape", () => open(""));
    frame.addEventListener("load", () => {
      if (frame !== pane.frame || frame.contentWindow.location.href === "about:blank") return;
      if (!frame.contentDocument?.getElementById("reader")) {
        pane.frame = null; showMessage(pane, t("无法打开这份 PDF。"), true);
      }
    });
    pane.slot.replaceChildren(frame);
  }
  function focus(pane) {
    if (pane !== focused && pane.id) {
      focused = pane;
      layout(); later();
    }
  }
  function widthLimit() { return clamp(main.clientWidth - 360, 290, 760); }
  function layout() {
    const overlay = main.clientWidth < 680;
    const width = Math.min(desiredWidth, overlay ? 760 : widthLimit());
    root.classList.toggle("overlay", overlay);
    root.style.setProperty("--drawer-width", width + "px");
    resize.setAttribute("aria-valuemin", "290");
    resize.setAttribute("aria-valuemax", widthLimit());
    resize.setAttribute("aria-valuenow", Math.round(width));
    const area = main.clientWidth - (tool && !overlay ? width + 11 : 0);
    compact = area < 748 || ids.length < 2;
    const solo = single || compact;
    const min = clamp(100 * 345 / Math.max(1, area - 11), 25, 50);
    const split = clamp(ratio, min, 100 - min);
    root.style.setProperty("--ratio", split / 100);
    divider.setAttribute("aria-valuenow", Math.round(split));
    mode.setAttribute("aria-pressed", String(solo));
    mode.querySelector("span").textContent = solo ? t("并排") : t("单篇");
    mode.title = solo ? t("并排阅读") : t("只看当前论文");
    mode.disabled = compact && !tool;
    if (mode.disabled) mode.title = t("拉宽窗口后可并排阅读。");
    $(".study-tools").hidden = ids.length < 2;
    $("#study-swap").hidden = solo;
    $("#study-back").href = "/?id=" + focused.id;
    for (const [index,pane] of panes.entries()) {
      const hidden = solo && pane !== focused;
      if (hidden && !pane.paused) {
        capture(pane); pane.paused = true;
        pane.frame?.contentWindow?.pmReaderPause?.(true);
      }
      pane.el.style.order = index * 2;
      pane.el.classList.toggle("leading", !index);
      pane.el.classList.toggle("active", pane === focused);
      pane.el.dataset.side = index ? "right" : "left";
      const label = index ? t("右侧论文") : t("左侧论文");
      pane.select.setAttribute("aria-label", label);
      pane.el.setAttribute("aria-label", label);
      pane.el.querySelector(".study-choose").hidden = ids.length < 2;
    }
    root.classList.toggle("single", solo);
    for (const pane of panes) {
      if (!pane.id || (solo && pane !== focused)) continue;
      if (!pane.frame && !pane.slot.firstChild) mount(pane);
      if (pane.paused) {
        pane.paused = false; pane.frame?.contentWindow?.pmReaderPause?.(false);
      }
    }
  }
  function swap() {
    if (ids.length < 2) return;
    panes.reverse();
    layout(); later();
  }
  function canReplace(pane, id) {
    if (pane.id === id || !pane.frame?.contentWindow?.pmStudySaving?.()) return true;
    pane.select.value = pane.id;
    toast(t("有内容尚未保存，请稍后重试。"));
    return false;
  }
  function choose(pane, id) {
    if (!byId.has(id)) return;
    jump++;
    const other = panes.find(p => p !== pane);
    if (other.id === id) {
      pane.select.value = pane.id;
      if (!root.classList.contains("single")) swap();
      focused = other;
    } else {
      if (!canReplace(pane,id)) return;
      select(pane, id); focused = pane;
    }
    layout(); later();
  }
  for (const pane of panes) {
    for (const paper of papers) pane.select.add(new Option(title(paper) + (paper.pdf ? "" : " · " + t("无 PDF")), paper.id));
    pane.select.onchange = () => choose(pane, pane.select.value);
    pane.el.querySelector(".study-choose").onclick = () => focus(panes.find(p => p !== pane));
    pane.el.querySelector(".study-doc").addEventListener("pointerdown", () => focus(pane));
  }
  const initial = [...papers].sort((a,b) => Number(b.pdf)-Number(a.pdf)).map(p => String(p.id));
  select(panes[0], byId.has(saved.left) ? saved.left : initial[0]);
  select(panes[1], byId.has(saved.right) && saved.right !== panes[0].id ? saved.right : initial.find(id => id !== panes[0].id));
  divider.style.order = "1";
  $("#study-swap").onclick = swap;
  mode.onclick = () => {
    if (compact && tool) { single = false; open(""); }
    else single = !single;
    layout(); later();
  };
  new ResizeObserver(layout).observe(main);

  function handle(element, isSplit) {
    function apply(value) {
      if (isSplit) ratio = clamp(value, 25, 75);
      else desiredWidth = clamp(value, 290, widthLimit());
      layout(); later();
    }
    element.ondblclick = () => apply(isSplit ? 50 : 366);
    element.onkeydown = event => {
      if (event.key === "Enter" || event.key === "Home") { event.preventDefault(); element.ondblclick(); }
      else if (["ArrowLeft","ArrowRight"].includes(event.key)) {
        event.preventDefault();
        const step = event.key === "ArrowRight" ? 1 : -1;
        apply(isSplit ? ratio + 3 * step : desiredWidth - 24 * step);
      }
    };
    element.onpointerdown = event => {
      if (event.button !== 0) return;
      element.setPointerCapture(event.pointerId);
      element.classList.add("moving"); root.classList.add("dragging");
      const box = (isSplit ? pages : main).getBoundingClientRect();
      element.onpointermove = move => apply(isSplit ? 100 * (move.clientX - box.left) / box.width : box.right - move.clientX);
      element.onlostpointercapture = () => {
        element.classList.remove("moving"); root.classList.remove("dragging"); element.onpointermove = null;
      };
    };
  }
  handle(divider, true); handle(resize, false);

  function open(name, keyboard = false) {
    const buttons = [...root.querySelectorAll("[data-tool]")];
    const current = buttons.find(button => button.dataset.tool === name);
    tool = current ? name : "";
    for (const button of buttons) {
      const active = button === current;
      button.setAttribute("aria-expanded", String(active));
      document.getElementById(button.getAttribute("aria-controls")).hidden = !active;
    }
    drawer.hidden = resize.hidden = !tool;
    $(".study-drawer-title h2").textContent = current?.textContent.trim() || "";
    layout(); later();
    root.dispatchEvent(new CustomEvent("study-tool", {detail:{name:tool, keyboard}}));
  }
  root.querySelectorAll("[data-tool]").forEach(button => button.onclick = () => {
    const name = button.dataset.tool;
    open(tool === name ? "" : name, true);
  });
  $("#study-close").onclick = () => open("");
  window.addEventListener("keydown", event => {
    if ((event.metaKey || event.ctrlKey) && event.shiftKey && event.key.toLowerCase() === "f") {
      event.preventDefault(); open("search", true);
    } else if (event.key === "Escape" && tool && !document.querySelector("dialog[open]")) open("");
  });

  async function post(name, body, selected = ids, signal) {
    const keys = Object.fromEntries(selected.map(id => [id,byId.get(id).key]));
    const response = await fetch("/api/study/" + name, {method:"POST", signal, headers:{"Content-Type":"application/json"},
      body:JSON.stringify({csrf:document.body.dataset.csrf, ids:selected, keys, ...body})});
    if (response.ok) return response;
    const message = {
      400:t("请检查输入，查找时最多使用 16 个关键词。"),
      402:t("模型额度或本月预算不足。"),
      403:t("请刷新页面后重试。"),
      409:t("论文或 PDF 已更换，请刷新后重新核对。"),
      412:t("先连接模型以使用多篇问答"),
      422:t("回答缺少可核对的原文引用，已停止展示。"),
      429:t("已有多篇问答正在生成。"),
      502:t("模型连接失败，请稍后重试。")
    }[response.status];
    throw Error(message || t("操作失败"));
  }

  function applyJump(pane) {
    const pending = pane.pending;
    if (!pending || !pane.ready) return;
    pane.pending = null;
    // A background WKWebView suspends animation frames. The reader has already
    // created its page boxes before signalling ready, even when it is hidden.
    queueMicrotask(() => {
      if (pending.token !== jump || pane.paused || !pane.ready) return;
      const ok = pane.frame.contentWindow.pmStudyLocate(pending.target, pending.keep);
      if (!ok) toast(t("论文或 PDF 已更换，请刷新后重新核对。"));
      else if (!pending.target.rects.length) toast(t("已打开原页，未能精确框选原句。"));
      later();
    });
  }
  async function locate(ref, side, keep = false) {
    const token = ++jump, id = String(ref.id);
    try {
      let target;
      if (ref.evidence) {
        const response = await fetch("/api/reader/" + id + "/evidence/" + ref.evidence);
        if (!response.ok) throw Error(t("原文位置已不可用。"));
        const data = await response.json();
        if (data.pv) throw Error(t("这条证据来自其他版本，请在证据笔记中打开。"));
        target = {...data,revision:ref.revision};
      } else {
        const response = await post("locate", {page:ref.page, revision:ref.revision, quote:ref.quote, q:ref.q}, [id]);
        target = {...await response.json(), quote:ref.quote};
      }
      if (token !== jump) return;
      const visible = panes.find(p => p.id === id);
      const requested = side === "left" ? panes[0] : side === "right" ? panes[1] : null;
      if (visible && requested && visible !== requested) swap();
      const destination = visible || requested || focused;
      if (!canReplace(destination,id)) return;
      focused = destination;
      select(focused, id);
      focused.pending = {token, target, keep};
      if (root.classList.contains("overlay")) open("");
      layout(); applyJump(focused);
    } catch (error) {
      if (token === jump) toast(error.message || t("原文位置已不可用。"));
    }
  }
  window.pmStudy = {papers, byId, title, number, post, locate, open, current:() => tool};
  open(saved.drawer);
})();
