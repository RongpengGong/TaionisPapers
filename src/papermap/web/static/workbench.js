/* 工作台: projects of folders, a conversation with an outside ACP agent, changes and undo (CLAUDE.md §20). */
(function () {
  const root = document.getElementById("wb");
  if (!root) return;
  const csrf = document.body.dataset.csrf;
  const $ = (sel, el = document) => el.querySelector(sel);
  const esc = s => String(s == null ? "" : s).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const api = (url, body) => fetch(url, body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ csrf, ...body }),
  }).then(r => r.json()).catch(() => ({ ok: false, message: t("连接 Taionis Papers 失败") }));

  const pick = document.getElementById("wb_project");
  const newForm = document.getElementById("wb_new");
  const panel = document.getElementById("wb_project_panel");
  const log = document.getElementById("wb_log");
  const follower = log && window.pmFollow(log);
  const composer = document.getElementById("wb_composer");
  const box = composer.text, sendBtn = $("[data-send]", composer), stopBtn = $("[data-stop]", composer);
  const turnsEl = $("[data-turns]", root), diffEl = $("[data-diff]", root);
  const state = { project: null, session: null, rev: 0, timer: null, running: false, events: new Map() };

  /* ---------------------------------------------------------------- folders editor */
  function folderEditor(container, initial) {
    const list = $("[data-folders]", container), input = $("[data-folder-input]", container);
    let folders = [...initial];
    const draw = () => {
      list.innerHTML = folders.map((f, i) => `<li><span title="${esc(f)}">${i === 0 ? "★ " : ""}${esc(f)}</span>` +
        `<button type="button" class="ghost-btn small" data-rm="${i}" aria-label="${esc(t("移除"))}">×</button></li>`).join("") ||
        `<li class="muted small">${esc(t("还没有文件夹"))}</li>`;
    };
    const add = v => { v = (v || "").trim(); if (v && !folders.includes(v)) folders.push(v); input.value = ""; draw(); };
    list.addEventListener("click", e => { const b = e.target.closest("[data-rm]"); if (b) { folders.splice(+b.dataset.rm, 1); draw(); } });
    $("[data-add]", container).addEventListener("click", () => add(input.value));
    input.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); add(input.value); } });
    $("[data-pick]", container).addEventListener("click", async () => {
      const p = window.pywebview && window.pywebview.api && window.pywebview.api.pick_folder;
      if (!p) { input.focus(); return; }
      const chosen = await window.pywebview.api.pick_folder();
      if (chosen) add(chosen);
    });
    draw();
    return { get: () => folders, set: v => { folders = [...v]; draw(); } };
  }
  /* ---------------------------------------------------------------- engine model / reasoning */
  function optionSelect(o, value) {
    const opt = x => `<option value="${esc(x.value)}" ${String(x.value) === String(value) ? "selected" : ""}>${esc(x.name)}</option>`;
    const items = (o.options || []).map(x => x.options
      ? `<optgroup label="${esc(x.name || x.group || "")}">${x.options.map(opt).join("")}</optgroup>` : opt(x)).join("");
    return `<select data-option="${esc(o.id)}">${items}</select>`;
  }
  function engineOptions(container, engineSel, foldersOf) {
    const box = $("[data-engine-options]", container);
    let chosen = {}, seq = 0;
    async function load(keep) {
      const mine = ++seq;
      box.innerHTML = `<span class="muted small">${esc(t("正在读取模型列表…"))}</span>`;
      const r = await api(`/api/workbench/engines/${engineSel.value}/options`, { folders: foldersOf() });
      if (mine !== seq) return;
      if (!r.ok) { box.innerHTML = `<span class="err-text small">${esc(t("读不到这个引擎的模型列表："))}${esc(r.message || "")}</span>`; return; }
      const selects = (r.config || []).filter(o => o.type === "select");
      const pick = o => (keep && keep[o.id]) || (r.defaults || {})[o.id] || o.currentValue;
      box.innerHTML = selects.map(o => `<label class="small">${esc(o.name)}${optionSelect(o, pick(o))}</label>`).join("") +
        (Object.keys(r.defaults || {}).length && !(keep && keep.model)
          ? `<p class="small muted">${esc(t("DeepSeek 官方线路需要 API Key，已改选你在 DeepSeek Harness 里登录的账号线路。"))}</p>` : "") ||
        `<span class="muted small">${esc(t("这个引擎没有可选的模型。"))}</span>`;
      chosen = {};
      box.querySelectorAll("[data-option]").forEach(s => { chosen[s.dataset.option] = s.value; });
    }
    box.addEventListener("change", e => { const s = e.target.closest("[data-option]"); if (s) chosen[s.dataset.option] = s.value; });
    engineSel.addEventListener("change", () => load(null));
    return { load, get: () => ({ ...chosen }) };
  }

  const newFolders = folderEditor(newForm, []);
  const editFolders = folderEditor($("[data-settings]", panel), []);
  const newModels = engineOptions(newForm, newForm.engine, () => newFolders.get());
  const editModels = engineOptions($("[data-settings]", panel), $("[data-engine]", panel), () => editFolders.get());

  /* ---------------------------------------------------------------- projects */
  pick.addEventListener("change", () => {
    if (pick.value === "new") { newForm.hidden = false; panel.hidden = true; newModels.load(null); return; }
    openProject(+pick.value);
  });
  $("[data-cancel]", newForm).addEventListener("click", () => {
    newForm.hidden = true;
    if (state.project) { pick.value = state.project.id; panel.hidden = false; }
  });
  newForm.addEventListener("submit", async e => {
    e.preventDefault();
    const r = await api("/api/workbench/projects", { name: newForm.name.value, folders: newFolders.get(),
      engine: newForm.engine.value, auto_approve: newForm.auto_approve.checked, choices: newModels.get() });
    if (!r.ok) { $("[data-err]", newForm).textContent = r.message || t("没有成功，请再试一次"); return; }
    location.href = "/workbench?project=" + r.id + (document.body.classList.contains("wb-standalone") ? "&win=1" : "");
  });

  async function openProject(pid) {
    const r = await api("/api/workbench/projects/" + pid);
    if (!r.project) return;
    state.project = r.project;
    newForm.hidden = true; panel.hidden = false; document.getElementById("wb_empty").hidden = true;
    pick.value = pid;
    $("[data-name]", panel).textContent = r.project.name;
    editFolders.set(r.project.folders);
    $("[data-engine]", panel).value = r.project.engine;
    $("[data-auto]", panel).checked = r.project.auto_approve;
    drawSessions(r.sessions);
    drawFiles();
    const wanted = +root.dataset.session || (r.sessions[0] && r.sessions[0].id);
    root.dataset.session = "";
    if (wanted) openSession(wanted); else clearSession();
  }

  $("[data-edit]", panel).addEventListener("click", () => {
    const s = $("[data-settings]", panel);
    s.hidden = !s.hidden;
    if (!s.hidden) editModels.load(state.project.choices);
  });
  $("[data-save]", panel).addEventListener("click", async () => {
    const err = $("[data-settings] [data-err]", panel);
    const custom = $("[data-custom]", panel).value;
    await api("/api/workbench/settings", { custom_command: custom });
    const r = await api("/api/workbench/projects/" + state.project.id, { folders: editFolders.get(),
      engine: $("[data-engine]", panel).value, auto_approve: $("[data-auto]", panel).checked, choices: editModels.get() });
    if (!r.ok) { err.textContent = r.message || t("没有成功，请再试一次"); return; }
    err.textContent = "";
    $("[data-settings]", panel).hidden = true;
    openProject(state.project.id);
  });
  $("[data-delete]", panel).addEventListener("click", async () => {
    if (!await window.pmConfirm(t("删除这个工作台项目和它的对话、快照？文件夹里的文件不会被删除。"))) return;
    await api("/api/workbench/projects/" + state.project.id + "/delete", {});
    location.href = "/workbench" + (document.body.classList.contains("wb-standalone") ? "?win=1" : "");
  });

  /* ---------------------------------------------------------------- files */
  async function drawFiles() {
    const el = $("[data-files]", panel);
    el.innerHTML = state.project.folders.map((f, i) =>
      `<details data-folder="${i}" ${i === 0 ? "open" : ""}><summary title="${esc(f)}">📁 ${esc(f.split(/[\\/]/).pop() || f)}</summary><div data-dir=""></div></details>`).join("");
    el.querySelectorAll("details[data-folder]").forEach(d => {
      const load = () => fillDir(+d.dataset.folder, "", $("[data-dir]", d));
      if (d.open) load(); else d.addEventListener("toggle", load, { once: true });
    });
  }
  async function fillDir(folder, dir, el) {
    const r = await api(`/api/workbench/projects/${state.project.id}/files?folder=${folder}&dir=${encodeURIComponent(dir)}`);
    if (!r.items) { el.innerHTML = `<span class="muted small">${esc(t("文件夹不存在"))}</span>`; return; }
    el.innerHTML = r.items.map(it => it.dir
      ? `<details><summary data-rel="${esc(it.rel)}">${esc(it.name)}</summary><div data-dir="${esc(it.rel)}"></div></details>`
      : `<div class="wb-file" data-file="${esc(it.rel)}" data-folder="${folder}" title="${esc(t("双击在访达中显示"))}">${esc(it.name)}</div>`).join("")
      || `<span class="muted small">${esc(t("空文件夹"))}</span>`;
    el.querySelectorAll(":scope > details").forEach(d => d.addEventListener("toggle", () => {
      const inner = $("[data-dir]", d);
      if (d.open && !inner.dataset.loaded) { inner.dataset.loaded = "1"; fillDir(folder, inner.dataset.dir, inner); }
    }));
  }
  $("[data-files]", panel).addEventListener("dblclick", e => {
    const f = e.target.closest("[data-file]");
    if (f) api("/api/workbench/reveal", { project: state.project.id, folder: +f.dataset.folder, rel: f.dataset.file });
  });
  $("[data-files]", panel).addEventListener("click", e => {
    const f = e.target.closest("[data-file]");
    if (!f || box.disabled) return;
    // a click puts the file name into the request, like mentioning it
    box.value += (box.value && !/\s$/.test(box.value) ? " " : "") + f.dataset.file + " ";
    box.focus();
  });

  /* ---------------------------------------------------------------- sessions */
  function drawSessions(list) {
    $("[data-sessions]", panel).innerHTML = list.map(s => `<li data-sid="${s.id}" class="${state.session === s.id ? "active" : ""}">` +
      `<span class="wb-sess-title">${esc(s.title || t("新对话"))}</span><span class="muted small">${esc((s.updated_at || "").slice(5, 16).replace("T", " "))}</span>` +
      `<button type="button" class="ghost-btn small" data-del="${s.id}" aria-label="${esc(t("删除对话"))}">×</button></li>`).join("")
      || `<li class="muted small">${esc(t("还没有对话"))}</li>`;
  }
  $("[data-sessions]", panel).addEventListener("click", async e => {
    const del = e.target.closest("[data-del]");
    if (del) {
      e.stopPropagation();
      if (!await window.pmConfirm(t("删除这段对话和它的快照？已经改过的文件保持现状。"))) return;
      await api(`/api/workbench/sessions/${del.dataset.del}/delete`, {});
      if (state.session === +del.dataset.del) clearSession();
      return openProject(state.project.id);
    }
    const li = e.target.closest("[data-sid]");
    if (li) openSession(+li.dataset.sid);
  });
  $("[data-new-session]", panel).addEventListener("click", async () => {
    const r = await api(`/api/workbench/projects/${state.project.id}/sessions`, {});
    if (r.ok) { await openProject(state.project.id); openSession(r.id); }
  });

  function clearSession() {
    state.session = null; state.rev = 0; state.events.clear();
    log.innerHTML = `<p class="muted wb-hint">${esc(t("点「＋ 新对话」开始。"))}</p>`;
    turnsEl.innerHTML = ""; box.disabled = true; sendBtn.disabled = true;
  }

  async function openSession(sid) {
    clearTimeout(state.timer);
    state.session = sid; state.rev = 0; state.events.clear();
    log.innerHTML = "";
    follower.bottom();
    panel.querySelectorAll("[data-sid]").forEach(li => li.classList.toggle("active", +li.dataset.sid === sid));
    box.disabled = false; sendBtn.disabled = false;
    history.replaceState(null, "", `/workbench?project=${state.project.id}&session=${sid}` +
      (document.body.classList.contains("wb-standalone") ? "&win=1" : ""));
    await poll();
    connect();
  }

  async function connect() {
    const sid = state.session, label = $("[data-engine-state]", root);
    label.textContent = t("正在启动引擎…");
    const r = await api(`/api/workbench/sessions/${sid}/connect`, {});
    if (sid !== state.session) return;
    if (!r.ok) { label.textContent = t("引擎没有启动：") + (r.message || ""); return; }
    label.textContent = r.options.agent || "";
    drawOptions(r.options.config || []);
  }

  function drawOptions(config) {
    const el = $("[data-options]", root);
    el.innerHTML = (config || []).filter(o => o.type === "select").map(o => {
      const items = [];
      (o.options || []).forEach(x => {
        if (x.options) items.push(`<optgroup label="${esc(x.name || x.group || "")}">` +
          x.options.map(y => `<option value="${esc(y.value)}" ${y.value === o.currentValue ? "selected" : ""}>${esc(y.name)}</option>`).join("") + "</optgroup>");
        else items.push(`<option value="${esc(x.value)}" ${x.value === o.currentValue ? "selected" : ""}>${esc(x.name)}</option>`);
      });
      return `<label class="small">${esc(o.name)} <select data-option="${esc(o.id)}">${items.join("")}</select></label>`;
    }).join("");
  }
  $("[data-options]", root).addEventListener("change", async e => {
    const s = e.target.closest("[data-option]");
    if (!s) return;
    const r = await api(`/api/workbench/sessions/${state.session}/option`, { config_id: s.dataset.option, value: s.value });
    if (!r.ok) await window.pmAlert(r.message || t("没有成功，请再试一次"));
    else drawOptions(r.options.config);
  });

  /* ---------------------------------------------------------------- conversation */
  function eventHtml(ev) {
    const d = ev.data;
    switch (ev.kind) {
      case "user": return `<div class="wb-msg wb-user">${esc(d.text)}</div>`;
      case "agent": return `<div class="wb-msg wb-agent">${esc(d.text)}</div>`;
      case "thought": return `<details class="wb-thought"><summary class="muted small">${esc(t("思考过程"))}</summary><div>${esc(d.text)}</div></details>`;
      case "tool": {
        const input = d.input == null ? "" : (typeof d.input === "string" ? d.input : JSON.stringify(d.input, null, 1));
        const cls = { completed: "ok", failed: "bad", in_progress: "run", pending: "run" }[d.status] || "";
        return `<details class="wb-tool ${cls}"><summary><span class="wb-dot"></span>${esc(d.title || d.kind || t("工具"))}` +
          `${d.locations && d.locations.length ? ` <span class="muted small">${esc(d.locations.join(", "))}</span>` : ""}</summary>` +
          (input ? `<pre>${esc(input.slice(0, 4000))}</pre>` : "") + (d.output ? `<pre class="wb-out">${esc(d.output)}</pre>` : "") + "</details>";
      }
      case "plan": return `<div class="wb-plan"><strong class="small">${esc(t("计划"))}</strong><ul>` +
        d.entries.map(e => `<li class="${esc(e.status)}">${esc(e.content)}</li>`).join("") + "</ul></div>";
      case "permission": {
        const what = `<strong>${esc(d.title || t("需要你的许可"))}</strong>` + (d.paths && d.paths.length ? `<div class="small">${esc(d.paths.join("\n"))}</div>` : "");
        if (d.pending) return `<div class="wb-perm pending" data-event="${ev.id}">${what}<div class="wb-row">` +
          d.options.map(o => `<button type="button" class="${o.kind.startsWith("allow") ? "" : "secondary"}" data-answer="${esc(o.id)}">${esc(o.name || o.kind)}</button>`).join("") +
          `</div></div>`;
        const chosen = (d.options.find(o => o.id === d.decision) || {}).name;
        return `<div class="wb-perm small">${what}<div class="muted">${esc(d.auto ? t("在项目文件夹内，已自动允许") : d.decision ? t("你选择了：") + (chosen || d.decision) : t("已拒绝或已停止"))}</div></div>`;
      }
      case "notice": return `<div class="wb-notice small">${esc(d.code === "no_snapshot" ? t("这一轮没有拍快照（文件夹太大），改动无法撤销。") : (d.text || ""))}</div>`;
      case "error": return `<div class="wb-notice bad small">${esc(t("出错了："))}${esc(d.message)}${d.detail ? `<pre>${esc(d.detail)}</pre>` : ""}</div>`;
      case "turn_end": return `<div class="wb-turn-end small muted">${esc({ done: t("完成"), cancelled: t("已停止"), error: t("出错") }[d.status] || d.status)}` +
        `${d.changes ? " · " + esc(t("改动了 {n} 个文件").replace("{n}", d.changes)) : ""}</div>`;
      case "undo": return `<div class="wb-notice small">${esc(t("已撤销：")) + esc(d.files.join(", ") || "—")}</div>`;
      default: return "";
    }
  }

  function render(ev) {
    const html = eventHtml(ev);
    let el = state.events.get(ev.id);
    const node = document.createElement("div");
    node.innerHTML = html;
    const fresh = node.firstElementChild || document.createElement("div");
    if (el) {
      if (el.tagName === "DETAILS" && fresh.tagName === "DETAILS") fresh.open = el.open;
      el.replaceWith(fresh);
    } else log.appendChild(fresh);
    state.events.set(ev.id, fresh);
    follower.grew();
  }

  log.addEventListener("click", async e => {
    const b = e.target.closest("[data-answer]");
    if (!b) return;
    const card = b.closest("[data-event]");
    card.querySelectorAll("button").forEach(x => { x.disabled = true; });
    await api(`/api/workbench/sessions/${state.session}/permission`, { event: +card.dataset.event, option: b.dataset.answer });
  });

  async function poll() {
    const sid = state.session;
    if (!sid) return;
    const r = await api(`/api/workbench/sessions/${sid}?after=${state.rev}`);
    if (sid !== state.session || !r.session) return;
    r.events.forEach(render);
    state.rev = r.rev;
    $("[data-title]", root).textContent = r.session.title || t("新对话");
    const li = panel.querySelector(`[data-sid="${sid}"] .wb-sess-title`);
    if (li && r.session.title) li.textContent = r.session.title;
    setRunning(r.status.running);
    drawTurns(r.turns);
    if (!log.children.length) log.innerHTML = `<p class="muted wb-hint">${esc(t("说说要做什么。AI 会在你的文件夹里读文件、跑代码、写结果；需要文献时它会查你的文献库。"))}</p>`;
    state.timer = setTimeout(poll, r.status.running ? 700 : 4000);
  }

  function setRunning(running) {
    state.running = running;
    stopBtn.hidden = !running;
    sendBtn.disabled = running || !state.session;
  }

  composer.addEventListener("submit", async e => {
    e.preventDefault();
    const text = box.value.trim();
    if (!text || state.running) return;
    sendBtn.disabled = true;
    const r = await api(`/api/workbench/sessions/${state.session}/send`, { text });
    if (!r.ok) { await window.pmAlert(r.message || t("没有成功，请再试一次")); sendBtn.disabled = false; return; }
    box.value = "";
    log.querySelector(".wb-hint")?.remove();
    setRunning(true);
    follower.bottom();
    clearTimeout(state.timer);
    poll();
  });
  box.addEventListener("keydown", e => {
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey) && !e.isComposing) { e.preventDefault(); composer.requestSubmit(); }
  });
  stopBtn.addEventListener("click", () => api(`/api/workbench/sessions/${state.session}/stop`, {}));

  /* ---------------------------------------------------------------- changes and undo */
  const CHANGE = { added: "+", modified: "~", deleted: "−" };
  function drawTurns(turns) {
    const sig = JSON.stringify(turns.map(x => [x.id, x.status, x.changes.length]));
    if (turnsEl.dataset.sig === sig) return;
    turnsEl.dataset.sig = sig;
    turnsEl.innerHTML = turns.slice().reverse().map(x => `<div class="wb-turn" data-turn="${x.id}">` +
      `<div class="small"><strong>${esc(x.prompt.slice(0, 80))}</strong></div>` +
      `<div class="muted small">${esc((x.started_at || "").slice(11, 16))} · ${esc({ running: t("进行中"), done: t("完成"), cancelled: t("已停止"), error: t("出错"), interrupted: t("中断") }[x.status] || x.status)}` +
      `${x.snapshot ? "" : " · " + esc(t("无快照"))}</div>` +
      (x.changes.length ? `<ul class="wb-changes">` + x.changes.map(c =>
        `<li><button type="button" class="linklike" data-diff-of="${c.folder}|${esc(c.rel)}" title="${esc(c.path)}">${CHANGE[c.change] || ""} ${esc(c.rel)}</button>` +
        (x.snapshot && x.status !== "running" ? `<button type="button" class="ghost-btn small" data-undo-file="${c.folder}|${esc(c.rel)}">${esc(t("撤销"))}</button>` : "") + "</li>").join("") + "</ul>"
        : `<div class="muted small">${esc(x.status === "running" ? "" : t("没有改动文件"))}</div>`) +
      (x.snapshot && x.status !== "running" ? `<button type="button" class="ghost-btn small" data-undo-turn>${esc(t("回到这一轮之前"))}</button>` : "") +
      "</div>").join("") || `<p class="muted small">${esc(t("还没有改动。"))}</p>`;
  }
  turnsEl.addEventListener("click", async e => {
    const turn = e.target.closest("[data-turn]");
    if (!turn) return;
    const tid = +turn.dataset.turn;
    const of = e.target.closest("[data-diff-of]");
    if (of) {
      const [folder, rel] = of.dataset.diffOf.split(/\|(.*)/s);
      const r = await api(`/api/workbench/turns/${tid}/diff?folder=${folder}&rel=${encodeURIComponent(rel)}`);
      $("[data-diff-name]", diffEl).textContent = rel;
      $("[data-diff-body]", diffEl).innerHTML = r.kind === "text"
        ? (r.diff || t("内容相同")).split("\n").map(l => `<span class="${l.startsWith("+") ? "add" : l.startsWith("-") ? "del" : l.startsWith("@@") ? "hunk" : ""}">${esc(l)}</span>`).join("\n")
        : esc({ binary: t("这是二进制文件（如 Word、Excel、图片），这里不显示差异。双击左侧文件可以在访达中打开。"), large: t("文件太大，不显示差异。"), none: t("没有快照。") }[r.kind] || "");
      diffEl.hidden = false;
      return;
    }
    const uf = e.target.closest("[data-undo-file]");
    if (uf) {
      const [folder, rel] = uf.dataset.undoFile.split(/\|(.*)/s);
      if (!await window.pmConfirm(t("把 {f} 恢复到这一轮之前？").replace("{f}", rel))) return;
      const r = await api(`/api/workbench/turns/${tid}/undo`, { files: [[+folder, rel]] });
      if (!r.ok) await window.pmAlert(r.message); else { turnsEl.dataset.sig = ""; poll(); drawFiles(); }
      return;
    }
    if (e.target.closest("[data-undo-turn]")) {
      if (!await window.pmConfirm(t("把项目文件夹恢复到这一轮开始之前的样子？之后各轮的改动也会一起撤销。新建的文件会移到快照旁边保存。"))) return;
      const r = await api(`/api/workbench/turns/${tid}/undo`, {});
      if (!r.ok) await window.pmAlert(r.message); else { turnsEl.dataset.sig = ""; poll(); drawFiles(); }
    }
  });
  $("[data-diff-close]", diffEl).addEventListener("click", () => { diffEl.hidden = true; });

  /* ---------------------------------------------------------------- start */
  const first = +root.dataset.project || (pick.options[0] && +pick.options[0].value);
  if (first) openProject(first);
  else { pick.value = "new"; newForm.hidden = false; clearSession(); newModels.load(null); }
})();
