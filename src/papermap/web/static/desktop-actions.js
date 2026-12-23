/* Main-frame, local-only commands. Secondary readers never take over the library window. */
(() => {
  const shell = window.pmDesktop, api = shell?.api;
  const label = shell?.label || "main", child = /^(memory|workbench|reference-[12])$/.test(label);
  if (shell?.engine === "tauri") {
    const mac = /Mac/.test(navigator.platform);
    for (const [path, number] of [["/workbench", "2"], ["/meetings", "3"]]) {
      const link = document.querySelector('[data-nav-group="ai"] a[href="' + path + '"]');
      if (!link) continue;
      link.setAttribute("aria-keyshortcuts", (mac ? "Meta+" : "Control+") + number);
      link.dataset.shortcut = (mac ? "⌘" : "Ctrl+") + number;
      link.title += "  " + link.dataset.shortcut;
    }
  }
  const local = (url, type) => {
    if (child && api?.open_main) return api.open_main(url);
    if (type === "new") return window.open(url,"_blank","noopener");
    location.href = url;
  };
  const memoryURL = () => {
    const project = document.getElementById("mem-project")?.value || document.getElementById("project")?.dataset.id;
    return project && /^\d+$/.test(project) ? "/memory?project=" + project : "/memory";
  };
  function memory() {
    const path = memoryURL();
    if (label === "memory") return;
    if (api?.open_memory) return api.open_memory(path);
    local(path,"new");
  }
  function paperContext() {
    const panel = document.querySelector(".panel.has-pdf[data-paper]");
    const reader = document.getElementById("reader");
    const id = (panel || reader)?.dataset.paper;
    if (!id || !/^[1-9]\d*$/.test(id)) return null;
    return {id, panel, reader};
  }
  const reference = path => api?.open_reference ? api.open_reference(path) : local(path,"new");
  window.pmDetachReader = () => {
    const target = paperContext();
    if (!target) {window.pmToast?.(t("请先打开一篇有 PDF 的论文。"));return;}
    const params = new URLSearchParams();
    const frame = target.panel?.querySelector(".pdf-col iframe");
    try {
      const current = frame?.contentWindow || window;
      const pv = new URL(current.location.href).searchParams.get("pv");
      if (pv && /^-?\d+$/.test(pv)) params.set("pv",pv);
      const snapshot = current.pmReaderSnapshot?.();
      if (snapshot && Number.isInteger(snapshot.page)) params.set("page",snapshot.page + 1);
    } catch { /* Reader still loading, keep the paper id. */ }
    const query = params.toString();
    return reference("/reader/" + target.id + (query ? "?" + query : ""));
  };
  window.pmQuickActions = () => {
    const items = [];
    function add(label, hint, run, keywords = "") {
      items.push({kind:"action",label,hint,run,keywords});
    }
    const link = (name,path,hint="") => add(name,hint,() => local(path),path);
    if (paperContext() && !label.startsWith("reference-")) add(t("独立阅读"),"⌘⇧N",window.pmDetachReader,"PDF reader");
    if (label !== "memory") add(t("在独立窗口打开科研记忆"),"⌘4",memory,"memory");
    link(t("研究项目"),"/projects");
    link(t("科研情报"),"/tracking/brief");
    link(t("综合写作"),"/write");
    link(t("引用核对"),"/citecheck");
    add(t("工作台 · Agent 协作"),"⌘2",() => api?.open_workbench ? api.open_workbench() : local("/workbench"),"office word excel agent codex claude workbench");
    add(t("会议室"),"⌘3",() => api?.open_meetings ? api.open_meetings() : local("/meetings"),"meetings");
    link(t("完整备份与迁移"),"/backup/portable");
    link(t("设置"),"/settings","⌘,");
    return items;
  };
  window.pmOpenDestination = it => {
    if (it.run) return it.run();
    if (label === "memory" && it.url.startsWith("/reader/")) return reference(it.url);
    return local(it.url);
  };
  document.addEventListener("click",event => {
    if (event.defaultPrevented || event.button) return;
    const target = event.target.closest("[data-pop-memory],[data-pop-reader],a[href^='/']");
    if (!target) return;
    if (target.hasAttribute("data-pop-reader")) {event.preventDefault(); window.pmDetachReader();return;}
    if (target.hasAttribute("data-pop-memory")) {event.preventDefault(); memory();return;}
    const href = target.getAttribute("href");
    if (!href || href.startsWith("//")) return;
    if (/^\/workbench(?:[?#]|$)/.test(href) && api?.open_workbench && !event.metaKey && !event.ctrlKey) {
      const url = new URL(href,location.origin);
      url.searchParams.set("win","1");
      event.preventDefault();
      api.open_workbench(url.pathname + url.search + url.hash);
      return;
    }
    if (/^\/reader\/\d+(?:[?#]|$)/.test(href) && (event.altKey || label === "memory")) {
      event.preventDefault(); reference(href); return;
    }
    if (!child || event.metaKey || event.ctrlKey || target.hasAttribute("download")) return;
    if (label === "memory" && /^\/memory(?:[?#]|$)/.test(href)) return;
    if (label.startsWith("reference-") && /^\/reader\/\d+(?:[?#]|$)/.test(href)) return;
    event.preventDefault();
    api.open_main(href);
  },true);
  document.addEventListener("keydown",event => {
    if (event.defaultPrevented || event.repeat || event.isComposing || event.altKey || !event.shiftKey ||
        !(event.metaKey || event.ctrlKey) || document.querySelector("dialog[open]")) return;
    if (event.code === "KeyP") {event.preventDefault(); window.pmJump?.(true);}
    if (event.code === "KeyN" && !shell) {event.preventDefault(); window.pmDetachReader();}
  });
  const form = document.getElementById("mem-form");
  if (form) {
    let edited = false;
    const modal = document.getElementById("mem-dialog");
    form.addEventListener("input",() => { edited = true; });
    modal.addEventListener("close",() => { edited = false; });
    window.pmResearchFlush = () => {
      if (!modal.open || !edited) return true;
      const message = document.getElementById("mem-error");
      message.textContent = t("请先保存或取消当前编辑。");
      message.scrollIntoView({block:"nearest"});
      return false;
    };
  }
})();
