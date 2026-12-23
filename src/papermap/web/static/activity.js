// Read-only overview. No background action, retry or model call originates here.
(() => {
  const button = document.getElementById("activity_fab");
  if (!button || window.top !== window || (window.pmDesktop?.label || "main") !== "main") return;
  const panel = document.getElementById("activity_panel"), body = document.getElementById("activity_body");
  const count = document.getElementById("activity_count"), live = document.getElementById("activity_live");
  const hint = document.getElementById("activity_hint"), error = document.getElementById("activity_error");
  const close = document.getElementById("activity_close"), retry = document.getElementById("activity_retry");
  const controls = panel.querySelectorAll("[data-activity-view]");
  const labels = {
    translate:t("全文翻译"), skill:t("技能解读"), recard:t("重新生成卡片"), recard_meta:t("重新生成卡片"),
    zotero:t("Zotero 导入"), update:t("证据变化"), mobile_import:t("导入 PDF"), mobile_card:t("生成卡片"),
    "translate-candidates":t("翻译题目和摘要"), tracking:t("新文献追踪"), take:t("收录新文献"),
    import:t("导入 PDF"), screen:t("AI 筛选"), "dual-review":t("双人复核"), card:t("生成卡片"),
    "library-inspect":t("文献库体检"), "library-create":t("完整备份"), "library-restore":t("恢复为新库"),
    "library-verify":t("校验备份"), squad:t("AI 小队"), workbench:t("工作台"),
    cards:t("更新卡片"), "notes-index":t("更新笔记索引"), annotations:t("保存批注"),
    "study-qa":t("多文献问答"), reindex:t("更新全文索引"), extensions:t("扩展"),
    fields:t("学科分类"), doi:t("核对 DOI"), review:t("核对 DOI"), questions:t("研究问题"),
    citations:t("更新引文"), consolidate:t("更新学科页"), attach:t("添加 PDF"),
    meeting:t("会议室"), handbook:t("学科手册"), establish:t("建立学科"), "id-import":t("按编号导入"),
    references:t("匹配参考文献"), citecheck:t("引用核对"), writing:t("综合写作")
  };
  const phases = {running:t("进行中"), queued:t("排队中"), done:t("已完成"),
    needs_review:t("待核对"), error:t("失败"), stopped:t("已停止")};
  const stages = {critic:t("反例核查"),writer:t("论证核查"),europepmc:t("Europe PMC 补查"),
    collect:t("收集文件"),encrypt:t("加密"),restore:t("恢复"),verify:t("校验"),pdf:t("PDF 文件"),inspect:t("文献库体检")};
  let view = "current", last = null, total = 0, timer, controller, rectFrame, autoView = false;
  const ai = document.getElementById("ai_fab");
  const aiDrawer = document.getElementById("ai_drawer");
  const jot = document.getElementById("jot_drawer");
  const study = document.querySelector("#study .study-drawer");
  const detail = document.getElementById("detail");
  let paperDrawer;
  const clamp = (x, low, high) => Math.max(low, Math.min(high, x));
  function place() {
    cancelAnimationFrame(rectFrame);
    rectFrame = requestAnimationFrame(layout);
  }
  function layout() {
    const w = button.offsetWidth;
    const paper = detail?.querySelector("[data-paper-chat-drawer]:not([hidden])");
    if (paperDrawer !== paper) {
      if (paperDrawer) position.unobserve(paperDrawer);
      paperDrawer = paper;
      if (paper) position.observe(paper);
    }
    let right = 18, bottom = 18;
    for (const drawer of [aiDrawer, paperDrawer, study, jot]) {
      if (!drawer || drawer.hidden) continue;
      const r = drawer.getBoundingClientRect();
      if (r.width && r.bottom > innerHeight - 71) right = Math.max(right, Math.round(innerWidth - r.left + 9));
    }
    // A nearly full-screen drawer gets exclusive space for its input and Send button.
    if (right + w + 8 > innerWidth) {
      if (!panel.hidden) toggle(false,false);
      button.style.visibility = "hidden";
      return;
    }
    button.style.visibility = "";
    panel.style.right = right > 18 && right + 410 <= innerWidth ? right + "px" : "";
    if (ai && !ai.hidden) {
      const r = ai.getBoundingClientRect();
      if (r.width && r.left < innerWidth - right + 9 && r.right > innerWidth - right - w - 9 && r.bottom > innerHeight - 71) {
        if (r.left > w + 16) right = Math.round(innerWidth - r.left + 9);
        else bottom = Math.round(innerHeight - r.top + 9);
      }
    }
    button.style.right = clamp(right, 8, innerWidth - w - 8) + "px";
    button.style.bottom = clamp(bottom, 8, innerHeight - 52) + "px";
    panel.style.bottom = clamp(bottom + 54, 60, innerHeight/2) + "px";

  }
  const position = new ResizeObserver(place);
  position.observe(button);
  if (detail) {
    detail.addEventListener("pm:chat-layout",place,true);
    new MutationObserver(place).observe(detail,{childList:true});
  }
  for (const node of [ai, aiDrawer, jot, study]) if (node) {
    position.observe(node);
    new MutationObserver(place).observe(node,{attributes:true,attributeFilter:["hidden","style"]});
  }
  window.addEventListener("resize",place);
  button.hidden = false;
  layout();

  function state(n) {
    total = n;
    count.hidden = !n;
    count.textContent = n > 99 ? "99+" : String(n);
    live.textContent = n ? String(n) : "";
    const name = t("后台任务") + (n ? " · " + n : "");
    button.title = name;
    button.setAttribute("aria-label",name);
  }
  function textNode(tag, text) {
    const node = document.createElement(tag);
    node.textContent = text;
    return node;
  }
  function row(item) {
    const a = document.createElement("a");
    a.className = "activity-item";
    a.dataset.state = item.status;
    a.dataset.key = item.key;
    // The local service supplies only relative, fixed PaperMap destinations.
    const dest = new URL(item.href, location.origin);
    if (dest.origin === location.origin) a.href = dest.pathname + dest.search + dest.hash;
    const label = Object.hasOwn(labels,item.kind) ? labels[item.kind] : t("后台任务");
    const line = document.createElement("div");
    line.className = "activity-line";
    line.append(textNode("b",label),textNode("span",phases[item.status] || ""));
    a.append(line);
    if (item.title) {
      const title = textNode("p",item.title);
      title.title = item.title;
      a.append(title);
    }
    const meta = [];
    if (item.status === "running") {
      if (Object.hasOwn(stages,item.stage)) meta.push(stages[item.stage]);
      if (item.total > 0 && item.done >= 0 && item.done <= item.total) {
        const unit = item.kind === "translate" ? t("段落") : "";
        meta.push((unit ? unit+" " : "") + item.done + " / " + item.total);
        const bar = document.createElement("progress");
        bar.max = item.total;
        bar.value = item.done;
        bar.setAttribute("aria-label",label);
        a.append(bar);
      }
    } else if (item.at && item.status !== "queued") {
      const dt = new Date(item.at);
      if (Number.isFinite(+dt)) meta.push(dt.toLocaleString(document.documentElement.lang, {month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit"}));
    }
    if (meta.length) a.append(textNode("small",meta.join(" · ")));
    return a;
  }
  function render() {
    for (const b of controls) b.setAttribute("aria-pressed",String(view === b.dataset.activityView));
    if (!last) return;
    const items = last[view];
    const focused = document.activeElement?.closest(".activity-item")?.dataset.key;
    const scroll = body.scrollTop;
    const rows = items.map(row);
    if (!rows.length) {
      const p = textNode("p",view === "recent" ? t("最近 24 小时没有任务记录。") : t("当前没有后台任务。"));
      p.className = "muted";
      rows.push(p);
    }
    body.replaceChildren(...rows);
    body.scrollTop = scroll;
    if (focused) (rows.find(n => n.dataset.key === focused) || close).focus({preventScroll:true});
    hint.textContent = view === "recent" ? t("最多显示最近 20 条记录。")
      : [t("进行中")+" "+last.running,t("排队中")+" "+last.queued,
        total > items.length ? t("仅列出前 40 项") : ""].filter(Boolean).join(" · ");
  }
  function suspend() {
    clearTimeout(timer);
    controller?.abort();
    controller = null;
  }
  function soon(ms=0) {
    clearTimeout(timer);
    if (!document.hidden) timer = setTimeout(refresh,ms);
  }
  async function refresh(requested=false) {
    suspend();
    // WebKit can deliver a click before the window visibility event. Let
    // an explicit request through once, but only poll while visible.
    if (document.hidden && !requested) return;
    const token = controller = new AbortController();
    const timeout = setTimeout(() => token.abort(), 8000);
    const details = !panel.hidden;
    try {
      const r = await fetch(details ? "/api/activity?details=true" : "/api/activity",
        {cache:"no-store",signal:token.signal});
      if (!r.ok) throw Error();
      const data = await r.json();
      if (token !== controller) return;
      error.hidden = true;
      button.removeAttribute("data-stale");
      state(data.running + data.queued);
      if (details && !panel.hidden) {
        if (autoView) {
          autoView = false;
          view = !total && data.recent.length ? "recent" : "current";
        }
        if (!last || JSON.stringify(data) !== JSON.stringify(last)) {
          last = data;
          render();
        }
      }
    } catch {
      if (token !== controller) return;
      error.hidden = false;
      button.dataset.stale = "";
      state(0);
      button.title = t("暂时无法刷新任务。");
      button.setAttribute("aria-label",t("后台任务") + " · " + button.title);
      if (!last) body.replaceChildren();
    } finally {
      clearTimeout(timeout);
      if (token === controller) {
        controller = null;
        soon(!panel.hidden ? 2200 : total ? 4500 : 14000);
      }
    }
  }
  function toggle(open, restore=true) {
    panel.hidden = !open;
    button.setAttribute("aria-expanded",String(open));
    if (open) {
      autoView = true;
      view = "current";
      last = null;
      error.hidden = true;
      hint.textContent = "";
      body.replaceChildren(textNode("p",t("正在读取…")));
      render();
      layout();
      if (panel.hidden) return;
      close.focus({preventScroll:true});
      refresh(true);
    } else {
      suspend();
      last = null;
      body.replaceChildren();
      if (restore) button.focus({preventScroll:true});
      soon(total ? 4500 : 14000);
    }
  }
  button.addEventListener("click",() => toggle(panel.hidden));
  close.addEventListener("click",() => toggle(false));
  retry.addEventListener("click",() => refresh(true));
  for (const b of controls) b.addEventListener("click",() => {
    autoView = false;
    view = b.dataset.activityView;
    body.scrollTop = 0;
    render();
  });
  document.addEventListener("pointerdown",e => {
    if (!panel.hidden && !panel.contains(e.target) && !button.contains(e.target)) toggle(false,false);
  },true);
  window.addEventListener("keydown",e => {
    if (!panel.hidden && e.key === "Escape") {
      e.preventDefault();
      e.stopImmediatePropagation();
      toggle(false);
    }
  },true);
  panel.addEventListener("click",async e => {
    const link = e.target.closest("a[href]");
    if (!link || e.defaultPrevented || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
    e.preventDefault();
    const dest = link.href;
    if (new URL(dest).origin !== location.origin) return;
    try {
      const url = new URL(dest);
      if (url.pathname === "/workbench" && window.pywebview?.api?.open_workbench) {
        url.searchParams.set("win","1");
        await window.pywebview.api.open_workbench(url.pathname + url.search);
        toggle(false);
        return;
      }
      if (await window.pmSaveBeforeQuit?.() === false) throw Error();
      if (!panel.hidden) location.assign(dest);
    } catch { window.pmToast?.(t("有内容尚未保存，请稍后重试。")); }
  });
  document.addEventListener("visibilitychange",() => document.hidden ? suspend() : soon());
  window.addEventListener("pagehide",suspend);
  window.addEventListener("pageshow",() => soon(200));
  // Existing assignment and import handlers signal that a job was requested.
  window.addEventListener("pm-activity",() => soon(350));
  soon(200);
})();
