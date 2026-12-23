// The conversation list of the meeting room: right click to open or delete, and "recently deleted".
(() => {
  const t = window.t || (s => s), home = "/meetings";
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined) n.textContent = text; return n; };
  async function post(url, body) {
    const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ csrf: document.body.dataset.csrf, ...body }) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || j.ok === false) throw new Error(j.detail || j.message || t("操作失败"));
  }
  const remove = (row, body) => post(row.squad ? `/api/squads/${row.id}/delete` : `/api/meetings/${row.id}/work/delete`, body);
  const restore = row => post(row.squad ? `/api/squads/${row.id}/delete` : `/api/meetings/${row.id}/work/restore`, { restore: true });

  // "keep" (child meetings stay), "tree" (everything goes) or "" (cancelled)
  window.pmMeetingDeleteChoice = async rid => {
    const r = await fetch("/api/meetings/" + rid + "/children");
    if (!r.ok) { window.pmToast(t("操作失败")); return ""; }
    const dialog = el("dialog", "meeting-delete-dialog"), actions = el("div", "meeting-delete-actions"), title = el("h3", "", t("将会议移入最近删除？"));
    dialog.setAttribute("aria-label", title.textContent); dialog.append(title, actions);
    const options = (await r.json()).children ? [["keep", t("保留子会议为独立会议")], ["tree", t("一起删除子会议")]] : [["tree", t("停止并删除")]];
    for (const [key, label] of [...options, ["cancel", t("取消")]]) {
      const b = el("button", "", label); b.type = "button"; b.onclick = () => dialog.close(key); actions.append(b);
    }
    const choice = new Promise(resolve => dialog.onclose = () => resolve(dialog.returnValue));
    document.body.append(dialog); dialog.showModal();
    const value = await choice; dialog.remove();
    return ["keep", "tree"].includes(value) ? value : "";
  };

  if (document.body.classList.contains("remote-touch")) return;
  async function drop(link) {
    const row = { id: link.dataset.id, squad: "squad" in link.dataset }, here = link.classList.contains("on");
    let keep = false;
    if (row.squad) {
      if (!await window.pmDialog(t("把这次小队运行移入最近删除？还在运行的会先停止。已经写好的报告文件留在知识库里。"), { okText: t("删除"), danger: true })) return;
    } else {
      const choice = await window.pmMeetingDeleteChoice(row.id);
      if (!choice) return;
      keep = choice === "keep";
    }
    try { await remove(row, { keep }); } catch (error) { window.pmToast(error.message); return; }
    if (here) location.assign(home);
    else if (keep) location.reload();  // its child meetings are conversations of their own now
    else { window.pmMotion ? window.pmMotion.leave(link) : link.remove(); window.pmToast(t("已移入「最近删除」，可以恢复")); }
  }
  async function trash() {
    const box = el("dialog", "modal-box mr-dialog mr-trash"), list = el("div"), foot = el("div", "modal-actions"), close = el("button", "ghost-btn", t("关闭"));
    let changed = false;
    close.type = "button"; close.onclick = () => box.close(); foot.append(close);
    box.append(el("h3", "", t("最近删除")), list, foot);
    box.onclose = () => { box.remove(); if (changed) location.reload(); };
    document.body.append(box); box.showModal();
    const rows = await fetch("/api/meetings/trash").then(r => r.ok ? r.json() : null).then(j => j?.rows).catch(() => null);
    if (!rows) { list.append(el("p", "small", t("读取失败，请重试。"))); return; }
    if (!rows.length) list.append(el("p", "muted small", t("没有删除过的会议")));
    for (const row of rows) {
      const line = el("div", "mr-trash-row"), back = el("button", "ghost-btn", t("恢复"));
      back.type = "button";
      back.onclick = async () => {
        back.disabled = true;
        try { await restore(row); changed = true; line.remove(); } catch (error) { window.pmToast(error.message); back.disabled = false; }
      };
      line.append(el("span", "", (row.squad ? t("小队") + " · " : "") + row.title), back); list.append(line);
    }
  }
  // capture: the page's own right-click menus (selected text, members) must not open on top
  document.addEventListener("contextmenu", e => {
    const link = e.target.closest?.(".mr-chat[data-id]");
    if (!link) return;
    e.preventDefault(); e.stopPropagation();
    window.pmMenu(e.clientX, e.clientY, [{ label: link.querySelector("b").textContent.slice(0, 40) }, { text: t("打开"), run: () => location.assign(link.href) },
      { text: t("最近删除…"), run: trash }, "-", { text: t("删除…"), danger: true, run: () => drop(link) }]);
  }, true);
  document.addEventListener("click", e => { if (e.target.closest("[data-chat-trash]")) trash(); });
})();
