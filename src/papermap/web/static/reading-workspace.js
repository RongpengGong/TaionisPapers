// Window-local reading tabs. Keep lightweight positions for eight papers and
// at most one spare live reader. Editors always finish their normal save path.
window.pmReadingWorkspace = function (detail, library, openPaper) {
  const key = "papermap.workspace." + detail.dataset.workspace;
  const tabs = new Map(), cap = 8;
  const bar = document.createElement("div");
  bar.className = "reading-tabs";
  bar.setAttribute("role", "tablist");
  bar.setAttribute("aria-label", t("打开的论文"));
  const study = document.createElement("button");
  study.type = "button";
  study.className = "ghost-btn study-tabs-open";
  study.textContent = t("并排阅读");
  study.title = t("一起阅读所有已打开的论文");
  study.addEventListener("click", () => window.pmOpenStudy([current, ...[...tabs.keys()].filter(id => id !== current)]));
  study.addEventListener("keydown", event => event.stopPropagation());
  bar.append(study);
  const items = new Map();
  let current = null, parked = null, revealFrame;
  try {
    const resumed = JSON.parse(document.getElementById("reading-resume")?.textContent || "null");
    const saved = resumed?.tabs || JSON.parse(sessionStorage.getItem(key));
    if (resumed) {
      const currentUrl = new URL(location.href);
      currentUrl.searchParams.delete("resume");
      history.replaceState(history.state, "", currentUrl);
    }
    if (Array.isArray(saved)) for (const tab of saved.slice(-cap)) {
      if (tab && /^\d+$/.test(tab.id) && typeof tab.title === "string") tabs.set(tab.id, tab);
    }
  } catch { /* Per-window storage may be disabled. */ }

  function store() {
    try { sessionStorage.setItem(key, JSON.stringify([...tabs.values()])); } catch {}
  }
  function forget(id) {
    if (parked?.id === id) { parked.panel.remove(); parked = null; }
    tabs.delete(id);
    items.get(id)?.remove(); items.delete(id);
  }
  function capture(panel) {
    if (!panel) return;
    const id = panel.dataset.paper, tab = tabs.get(id);
    if (!tab) return;
    tab.side = panel.querySelector(".side-scroll")?.scrollTop || 0;
    tab.stack = panel.querySelector(".panel-split")?.scrollTop || 0;
    tab.tab = panel.querySelector(".tab.active")?.dataset.tab || "card";
    tab.hidden = panel.classList.contains("pdf-hidden");
    tab.expanded = panel.classList.contains("show-paper-details");
    tab.file = panel.dataset.readerKey;
    const frame = panel.querySelector(".pdf-col iframe[src]");
    try {
      const reading = frame?.contentWindow?.pmReaderSnapshot?.();
      if (reading) tab.reading = reading;
    } catch { /* A frame may still be navigating. */ }
  }

  // Moving a live iframe (even to another node in this document) reloads
  // its browsing context in WebKit. Keep its chain of parents connected,
  // remove every sibling and clear attributes so inactive paper controls
  // and IDs cannot receive events, focus, form submissions or live updates.
  function readerPath(panel) {
    const frame = panel.querySelector(".pdf-col iframe");
    if (!frame) return null;
    const path = [frame];
    while (path[0] !== panel) path.unshift(path[0].parentElement);
    return path;
  }

  function park(panel) {
    const id = panel.dataset.paper, file = panel.dataset.readerKey;
    if (!file || !tabs.get(id)?.reading) return null;
    const path = readerPath(panel), frame = path?.at(-1);
    if (!frame?.hasAttribute("src")) return null;
    const rect = frame.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    try {
      if (!frame.contentWindow?.pmReaderPause) return null;
      frame.contentWindow.pmReaderPause(true);
    } catch { return null; }
    panel._pmCard = panel._pmNotes = null;
    for (let i=0; i<path.length-1; i++) {
      const node = path[i];
      for (const child of [...node.childNodes]) if (child !== path[i+1]) child.remove();
      for (const attr of node.getAttributeNames()) node.removeAttribute(attr);
    }
    panel.className = "reader-parking";
    panel.inert = true;
    panel.setAttribute("aria-hidden", "true");
    panel.style.width = rect.width + "px";
    panel.style.height = rect.height + "px";
    return {id, file, panel, path};
  }

  function resume(saved, next) {
    const fresh = readerPath(next), {path} = saved;
    if (!fresh || fresh.length !== path.length ||
        fresh.some((node, i) => node.tagName !== path[i].tagName)) return false;
    const frame = path.at(-1);
    try { if (!frame.contentWindow?.pmReaderPause) return false; } catch { return false; }
    // Merge the fresh markup around the still-connected PDF from inside out.
    for (let i=path.length-2; i>=0; i--) {
      const target = path[i], source = fresh[i], pivot = fresh[i+1];
      for (const attr of target.getAttributeNames()) target.removeAttribute(attr);
      for (const attr of source.attributes) target.setAttribute(attr.name, attr.value);
      while (source.firstChild !== pivot) target.insertBefore(source.firstChild, path[i+1]);
      while (pivot.nextSibling) target.append(pivot.nextSibling);
    }
    frame.title = fresh.at(-1).title;
    frame.contentWindow.pmReaderPause(false);
    return true;
  }

  function swap(previous, next) {
    const id = next.dataset.paper, saved = parked;
    const spare = previous && previous.dataset.paper !== id ? park(previous) : null;
    if (previous && !spare) previous.remove();
    detail.querySelector(".empty-state")?.remove();
    const reused = saved && saved.id === id && saved.file === next.dataset.readerKey && resume(saved, next);
    if (!reused) detail.append(next);
    if (saved && !reused && (spare || saved.id === id)) saved.panel.remove();
    parked = spare || (saved?.id !== id ? saved : null);
  }

  function makeItem(id) {
    const item = document.createElement("div");
    item.className = "paper-tab";
    const button = document.createElement("button"), close = document.createElement("button");
    button.type = close.type = "button";
    button.dataset.openPaper = id;
    button.setAttribute("role", "tab");
    button.setAttribute("aria-controls", "reading-panel");
    close.tabIndex = -1;
    close.dataset.closePaper = id;
    close.title = t("关闭标签页");
    close.textContent = "×";
    item.append(button, close);
    bar.insertBefore(item, study);
    items.set(id, item);
    return item;
  }

  function render(focus = false) {
    if (!bar.isConnected) detail.prepend(bar);
    bar.hidden = tabs.size < 2;
    for (const [id, tab] of tabs) {
      const item = items.get(id) || makeItem(id), active = id === current;
      const button = item.firstElementChild, close = item.lastElementChild;
      if (button.title !== tab.title) {
        button.title = button.textContent = tab.title;
        close.setAttribute("aria-label", close.title + " " + tab.title);
      }
      if (button.getAttribute("aria-selected") !== String(active)) {
        item.classList.toggle("is-active", active);
        button.tabIndex = active ? 0 : -1;
        button.setAttribute("aria-selected", String(active));
      }
    }
    cancelAnimationFrame(revealFrame);
    const item = items.get(current);
    if (!bar.hidden && item) {
      if (focus) item.firstElementChild.focus({preventScroll:true});
      // Let the rest of the panel finish mounting before measuring the strip.
      revealFrame = requestAnimationFrame(() => {
        if (item.offsetLeft < bar.scrollLeft) bar.scrollLeft = item.offsetLeft;
        else if (item.offsetLeft + item.offsetWidth > bar.scrollLeft + bar.clientWidth) {
          bar.scrollLeft = item.offsetLeft + item.offsetWidth - bar.clientWidth + 4;
        }
      });
    }
  }

  async function activate(id, byKey = false) {
    if (!tabs.has(id)) return false;
    library.clearSelection?.();
    await openPaper(id);
    if (detail.querySelector(".panel")?.dataset.paper !== id) return false;
    library.reveal?.(id);
    if (byKey) render(true);
    return true;
  }
  async function close(id) {
    if (!tabs.has(id)) return;
    if (id === current) {
      if (tabs.size === 1) {
        if (window.pmDesktop?.api?.close_window) window.pmDesktop.api.close_window();
        return;
      }
      const ids = [...tabs.keys()], index = ids.indexOf(id);
      if (!await activate(ids[index + 1] || ids[index - 1])) return;
    }
    // A failed note save leaves the old panel active and its tab intact.
    if (id === current) return;
    forget(id);
    store();
    render(true);
  }
  function cycle(step) {
    if (tabs.size < 2) return;
    const ids = [...tabs.keys()];
    activate(ids[(ids.indexOf(current) + step + ids.length) % ids.length], true);
  }
  bar.addEventListener("click", event => {
    const button = event.target.closest("button");
    if (button?.dataset.closePaper) close(button.dataset.closePaper);
    else if (button?.dataset.openPaper) activate(button.dataset.openPaper);
  });
  bar.addEventListener("auxclick", event => {
    const button = event.target.closest("[data-open-paper]");
    if (button && event.button === 1) { event.preventDefault(); close(button.dataset.openPaper); }
  });
  bar.addEventListener("keydown", event => {
    if (event.key === "ArrowRight" || event.key === "ArrowLeft") {
      event.preventDefault(); cycle(event.key === "ArrowRight" ? 1 : -1);
    } else if (event.key === "Delete" || event.key === "Backspace") {
      event.preventDefault(); close(current);
    } else if (event.key === "Home" || event.key === "End") {
      event.preventDefault(); activate([...tabs.keys()].at(event.key === "Home" ? 0 : -1), true);
    }
  });
  window.addEventListener("keydown", e => {
    if (e.isComposing || e.defaultPrevented || tabs.size < 2) return;
    if (e.ctrlKey && e.key === "Tab") { e.preventDefault(); cycle(e.shiftKey ? -1 : 1); }
    if (e.metaKey && e.shiftKey && ["BracketLeft", "BracketRight"].includes(e.code)) {
      e.preventDefault(); cycle(e.code === "BracketLeft" ? -1 : 1);
    }
  });
  window.addEventListener("pagehide", () => { capture(detail.querySelector(".panel")); store(); });
  window.pmCloseActivePaper = () => current ? close(current) : window.pmDesktop?.api?.close_window?.();
  window.pmCyclePaper = cycle;
  function mount(panel) {
    const id = current = panel.dataset.paper;
    panel.id = "reading-panel";
    const tab = tabs.get(id) || {id};
    tab.title = panel.querySelector("h1")?.textContent.trim().slice(0, 280) || t("无标题论文");
    tab.at = Date.now();
    tabs.set(id, tab);
    while (tabs.size > cap) {
      const older = [...tabs.values()].filter(item => item.id !== id).sort((a,b) => (a.at || 0) - (b.at || 0));
      forget(older[0].id);
    }
    const frame = panel.querySelector(".pdf-col iframe");
    if (tab.file !== panel.dataset.readerKey) delete tab.reading;
    if (frame && tab.reading && tab.file) {
      frame._pmPosition = tab.reading;
    }
    const details = panel.querySelector("[data-paper-details]");
    const expand = open => {
      panel.classList.toggle("show-paper-details", open);
      details?.setAttribute("aria-expanded", String(open));
    };
    expand(Boolean(tab.expanded));
    details?.addEventListener("click", () => expand(!panel.classList.contains("show-paper-details")));
    render();
    store();
    return tab;
  }
  function snapshot(panel) {
    capture(panel); store();
    return {mode:"library", tabs:[...tabs.values()], current};
  }
  window.addEventListener("pagehide", () => snapshot(detail.querySelector(".panel")));
  return {mount, capture, swap, snapshot};
};
