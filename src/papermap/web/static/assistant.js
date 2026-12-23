// The AI that operates PaperMap (CLAUDE.md §21): instructions in 问 AI become reads, a navigation and/or an
// operation sheet. The sheet only changes something when the researcher clicks 执行, and can be undone.
(() => {
  const t = s => (window.t ? window.t(s) : s);
  const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const csrf = () => document.body.dataset.csrf || "";
  const post = (url, body) => fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ csrf: csrf(), ...body }) })
    .then(r => r.json()).catch(() => ({ ok: false, message: t("网络错误") }));
  const toast = m => (window.pmToast ? window.pmToast(m) : alert(m));
  const ask = async (msg, okText, danger) => (window.pmDialog ? (await window.pmDialog(msg, { okText, danger })) !== null : confirm(msg));

  // Imperative wording: try the operator first (it hands questions back to the normal chat).
  const CMD = /(^|[，,。.\s])(把|将|给我|帮我|请把|标成|标为|设为|加星|星标|取消星|去掉|加入|加到|加进|放进|移到|移出|挪到|移回|打开|跳到|切换|列出|统计|找出|筛选|筛出|只看|整理|清理|收录|丢掉|删除|删掉|恢复|导出|新建|创建|建一个|改成|改为|改名|重命名|合并|翻译|重新生成|重新分类|关注|订阅|运行|启动|停止|撤销|记一条|存成|存进|高亮|收藏|多少篇|几篇)|^\s*(open|show|list|find|count|mark|star|unstar|add|move|remove|delete|restore|export|create|rename|merge|translate|regenerate|follow|run|stop|undo|tag|highlight|save|tidy|clean up)\b/i;
  const QUESTION = /(为什么|怎么理解|什么意思|解释一下|意味着|这篇.*(说|讲|发现|结论)|why |what does|explain|meaning of)/i;
  const looksLikeCommand = text => !!text && text.length < 1500 && CMD.test(text)
    && !(QUESTION.test(text) && !/(打开|跳到|标|加入|列出|找出|open|list|mark)/i.test(text));

  const refreshPage = () => { if (!document.querySelector("#meeting.mr, #wb")) window.pmSoftReload?.(); };  // a meeting keeps itself up to date

  const STATUS = { pending: "待执行", running: "执行中", done: "已执行", partial: "部分完成", failed: "没有完成", cancelled: "已取消", undone: "已撤销", undoing: "正在撤销" };
  const LEVEL = { change: "", costly: "花费 / 影响较大", propose: "知识改动，由你确认" };

  function resultLine(r) {
    if (!r) return "";
    if (r.skipped_step) return `<span class="muted">${esc(t("没有执行这一步"))}</span>`;
    if (!r.ok) return `<span class="err-text">${esc(t("出错："))}${esc(r.message || "")}</span>`;
    const bits = [];
    if (r.done != null) bits.push(t("完成") + " " + r.done);
    if (r.skipped) bits.push(t("跳过（本来就是）") + " " + r.skipped);
    if (r.failed) bits.push(t("失败") + " " + (Array.isArray(r.failed) ? r.failed.length : r.failed));
    if (r.undone) bits.push(t("已撤销"));
    return esc(bits.join(" · ")) + (r.url ? ` · <a href="${esc(r.url)}">${esc(t("打开"))}</a>` : "");
  }

  function draw(el, s) {
    const pending = s.status === "pending" && !s.preview_only;
    const many = s.steps.length > 1;
    const canUndo = (s.status === "done" || s.status === "partial") && s.steps.some((st, i) => st.undoable && s.results?.[i]?.ok && !s.results[i].undone);
    el.dataset.status = s.status;
    el.innerHTML = `<div class="ai-sheet-head"><b>${esc(t("操作单"))}</b>${s.summary ? " · " + esc(s.summary) : ""}<span class="grow"></span>`
      + `<span class="ai-sheet-status">${esc(s.preview_only ? t("只预览") : t(STATUS[s.status] || s.status))}</span></div>`
      + `<ol class="ai-sheet-steps">${s.steps.map((st, i) => {
        const papers = (st.papers || []);
        return `<li data-i="${i}">${pending && many ? `<input type="checkbox" checked data-step="${i}" title="${esc(t("去掉勾选就不执行这一步"))}">` : ""}`
          + `<div class="ai-step"><div class="ai-step-title">${esc(st.title || st.cmd)}${st.count ? ` <span class="ai-count">${st.count}</span>` : ""}`
          + (LEVEL[st.level] ? ` <span class="ai-level ai-${st.level}">${esc(t(LEVEL[st.level]))}</span>` : "") + `</div>`
          + (st.detail ? `<div class="ai-step-detail small">${esc(st.detail)}</div>` : "")
          + (st.warn ? `<div class="ai-step-warn small">⚠ ${esc(st.warn)}</div>` : "")
          + (st.cost ? `<div class="ai-step-cost small muted">${esc(st.cost)}</div>` : "")
          + (papers.length ? `<details class="small"><summary>${esc(t("涉及的论文"))}（${papers.length}）</summary><ul>`
            + papers.slice(0, 200).map(p => `<li>${p.id ? `<a href="/?id=${p.id}">${esc(p.label)}</a>` : esc(p.label)}</li>`).join("") + "</ul></details>" : "")
          + (s.results?.[i] ? `<div class="ai-step-result small">${resultLine(s.results[i])}</div>` : "")
          + `</div></li>`;
      }).join("")}</ol>`
      + `<div class="ai-sheet-foot">`
      + (pending ? `<button type="button" class="ghost" data-ai-cancel>${esc(t("取消"))}</button><button type="button" data-ai-run>${esc(t("执行"))}</button>` : "")
      + (canUndo ? `<button type="button" class="ghost" data-ai-undo>${esc(t("撤销这一批"))}</button>` : "")
      + `</div>`;
    el._sheet = s;
  }

  async function act(el, what) {
    const s = el._sheet;
    if (what === "run") {
      const skip = [...el.querySelectorAll("input[data-step]")].filter(c => !c.checked).map(c => +c.dataset.step);
      if (skip.length === s.steps.length) { toast(t("没有勾选任何一步")); return; }
      if (s.confirm) {
        const costs = s.steps.filter((st, i) => !skip.includes(i)).map(st => [st.title, st.cost, st.warn].filter(Boolean).join(" · "));
        if (!(await ask(t("这张操作单会花费模型额度、下载文件或影响较多论文，确定执行吗？") + "\n\n" + costs.join("\n"), t("执行"), false))) return;
      }
      el.classList.add("busy");
      const j = await post(`/api/assistant/sheet/${s.id}/run`, { skip });
      el.classList.remove("busy");
      if (!j.ok) { toast(j.message || t("执行失败")); return; }
      draw(el, j.sheet);
      const client = (j.sheet.results || []).find(r => r.client)?.client;
      if (client === "reload") { location.reload(); return; }
      refreshPage();
      document.dispatchEvent(new CustomEvent("pm:assistant-done", { detail: j.sheet }));
    } else if (what === "cancel") {
      const j = await post(`/api/assistant/sheet/${s.id}/cancel`, {});
      if (j.ok) draw(el, j.sheet);
    } else if (what === "undo") {
      if (!(await ask(t("撤销这一批改动？之后你手动做过的改动不受影响。"), t("撤销"), true))) return;
      el.classList.add("busy");
      const j = await post(`/api/assistant/sheet/${s.id}/undo`, {});
      el.classList.remove("busy");
      if (!j.ok) { toast(j.message || t("撤销失败")); return; }
      draw(el, j.sheet);
      if (j.not_undone?.length) toast(t("这些步骤无法自动撤销：") + j.not_undone.join("；"));
      refreshPage();
    }
  }
  document.addEventListener("click", e => {
    const b = e.target.closest("[data-ai-run], [data-ai-cancel], [data-ai-undo]");
    if (!b) return;
    const el = b.closest(".ai-sheet");
    if (!el || el.classList.contains("busy")) return;
    act(el, b.hasAttribute("data-ai-run") ? "run" : b.hasAttribute("data-ai-cancel") ? "cancel" : "undo");
  });

  function sheet(s) {
    const el = document.createElement("div");
    el.className = "ai-sheet";
    draw(el, s);
    return el;
  }

  function openLink(o) {
    if (!o) return null;
    const a = document.createElement(o.client ? "button" : "a");
    a.className = "ai-open-link small";
    if (o.client) { a.type = "button"; a.dataset.client = o.client; } else { a.href = o.url; if (o.download) a.setAttribute("download", ""); }
    a.textContent = "→ " + (o.label || o.url);
    return a;
  }
  function client(action) {
    if (action === "reload") location.reload();
    else if ((action === "sidebar_collapse") === !document.documentElement.hasAttribute("data-sidebar-collapsed")) window.pmDesktopSidebar?.toggle();
  }
  document.addEventListener("click", e => { const b = e.target.closest(".ai-open-link[data-client]"); if (b) client(b.dataset.client); });

  // Follow a navigation: keep the page drawer open on the next page.
  function go(o, fromDrawer) {
    if (!o) return;
    if (o.client) { client(o.client); return; }
    if (o.download) { location.href = o.url; return; }
    if (fromDrawer) { try { sessionStorage.setItem("pm_ai_open", "1"); } catch (e) { /* */ } }
    setTimeout(() => { location.href = o.url; }, 350);
  }

  const selected = () => window.pmSelectedPaperIds?.() ?? [...document.querySelectorAll(".paper-row.multi")].map(r => r.dataset.id);
  const currentPaper = () => new URLSearchParams(location.search).get("id")
    || (location.pathname.match(/^\/(?:reader|paper)\/(\d+)/) || [])[1]
    || document.querySelector(".paper-row.active, .paper-row.on")?.dataset.id || "";

  window.pmAssistant = { looksLikeCommand, sheet, openLink, go, selected, currentPaper, post };
})();
