// Main-frame adapter. Only the authenticated, port-specific PaperMap origin
// receives this small API. The project PTY is scoped to the Mac workbench.
(() => {
  if (window !== window.top || location.origin !== __PM_ORIGIN__) return;
  const label = typeof __PM_WINDOW__ === "string" ? __PM_WINDOW__ : "main";
  const invoke = action => window.__TAURI_INTERNALS__.invoke("native_action", {
    auth: __PM_AUTH__, action
  });
  const call = (action, fallback = false) => invoke(action).catch(() => {
    window.pmToast?.(window.t?.("无法完成桌面操作") || "Desktop action unavailable");
    return fallback;
  });
  // Use the computed ends of the page's actual gradient. This includes
  // system appearance changes as well as manual palette switches.
  function followTitlebar() {
    const root = document.documentElement;
    const reduce = matchMedia("(prefers-reduced-transparency: reduce)");
    function sync() {
      const style = getComputedStyle(root);
      const stops = ["--cap-left","--cap-right"].map(key => {
        const hex = style.getPropertyValue(key).trim();
        if (!/^#([0-9a-f]{3}|[0-9a-f]{6})$/i.test(hex)) return null;
        const value = hex.length === 4 ? hex.slice(1).replace(/./g,"$&$&") : hex.slice(1);
        return value.match(/../g).map(s => parseInt(s,16));
      });
      if (!stops.every(Boolean)) return;
      if (reduce.matches || root.hasAttribute("data-reduce-glass")) stops[1] = stops[0];
      invoke({op:"chrome", stops, sidebar:window.pmDesktopSidebar?.label() || null})
        .catch(() => console.warn("PaperMap title bar unavailable"));
    }
    new MutationObserver(sync).observe(root, {attributes:true, attributeFilter:[
      "data-palette", "data-appearance", "data-reduce-glass", "data-sidebar-collapsed"
    ]});
    for (const media of [reduce,matchMedia("(prefers-color-scheme: dark)")]) {
      media.addEventListener("change", sync);
    }
    window.addEventListener("pageshow", e => { if (e.persisted) sync(); });
    sync();
  }
  const api = Object.freeze({
    ...(typeof __PM_MACOS__ !== "undefined" && __PM_MACOS__ && label === "workbench" ? {
      terminal: request => invoke({op: "terminal", request})
    } : {}),
    save_text: (name, data) => call({ op: "save_text", name, data }, null),
    save_data: (name, data) => call({ op: "save_data", name, data }, null),
    pick_folder: () => call({ op: "pick_folder" }, null),
    // The titlebar follows the page palette via followTitlebar.
    set_theme: (_palette, mode) => call({ op: "theme", mode }),
    open_workbench: (path = "/workbench?win=1") => call({ op: "workbench", path }),
    open_meetings: (path = "/meetings?win=1") => call({ op: "meetings", path }),
    open_memory: (path = "/memory") => call({ op: "memory", path }),
    open_reference: async path => {
      const result = await call({ op: "reference", path }, null);
      if (result === false) window.pmToast?.(window.t?.("两个原文窗口都在使用，请先关闭其中一个。"));
      return result;
    },
    open_main: path => call({ op: "main", path }),
    close_window: () => call({ op: "close" })
  });
  window.pmHasSidebarButton = true;
  async function prepareQuit(token) {
    let ok = false;
    try { ok = (await window.pmSaveBeforeQuit?.()) !== false; } catch {}
    await call({op: "saved", token, ok});
  }
  let closing = false;
  async function finishClose() {
    if (closing || !["memory","workbench","reference-1","reference-2"].includes(label)) return;
    closing = true;
    try {
      if (label === "workbench" && await window.pmConfirmWorkbenchClose?.() === false) return;
      if (await window.pmSaveBeforeQuit?.() === false) {
        window.pmToast?.(window.t?.("保存失败") || "Save failed");
        return;
      }
      await call({op:"close_after_save"});
    } catch { window.pmToast?.(window.t?.("保存失败") || "Save failed"); }
    finally { closing = false; }
  }
  let navigation = 0;
  async function navigate(href) {
    const target = new URL(href);
    if (target.origin !== location.origin) return;
    const ticket = ++navigation;
    // A window switch should leave the current paper and query in place.
    if (target.href === location.href || (target.pathname === location.pathname &&
        !target.search && !target.hash && ["/", "/settings"].includes(target.pathname))) return;
    if (label === "workbench" && target.pathname === "/workbench" && window.pmOpenWorkbench) {
      await window.pmOpenWorkbench(target);
      return;
    }
    let ok = false;
    try { ok = (await window.pmSaveBeforeQuit?.()) !== false; } catch {}
    if (ticket !== navigation) return;
    if (ok) location.assign(target.href);
    else window.pmToast?.(window.t?.("保存失败") || "Save failed");
  }
  Object.defineProperty(window, "pmDesktop", { value: Object.freeze({ engine: "tauri", label, api, prepareQuit, finishClose, navigate }) });
  Object.defineProperty(window, "pywebview", { value: Object.freeze({ api }) });
  const ready = () => {
    document.documentElement.dataset.shell = "tauri";
    document.documentElement.dataset.window = label;
    window.dispatchEvent(new Event("pywebviewready"));
    invoke({ op: "ready" }).then(() => {
      document.documentElement.dataset.nativeReady = "true";
      if (__PM_MACOS__) followTitlebar();
    }).catch(() => console.warn("PaperMap native bridge unavailable"));
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", ready, { once: true });
  else ready();
})();
