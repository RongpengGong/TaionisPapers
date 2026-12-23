/* Local project tools. Only the macOS workbench exposes the PTY bridge.
   No model output, URL parameter, saved task or project can run a command here. */
"use strict";
window.pmWorkbenchStudio = ({$, $$, root, state, inbox, api, esc, alias, projects, projectOf,
  openRoom, roomName, statusText, byTime, display, collapse, insert}) => {
  const native = window.pmDesktop?.api?.terminal;
  const panel = $("#wb_project_panel"), viewButtons = $$(".wb-views button", panel);
  const tabs = new Map(), cwd = $("#wb-cwd"), command = $("#wb-check"), shell = $("#wb-shell");
  const checkForm = $("#wb-check-form"), opener = $("#wb-open-terminal"), host = $("#wb-pty-host");
  const file = $("#wb-source"), frame = $("#wb-render"), fileTip = $("#wb-file-tip");
  const fileName = $("#wb-file-name"), toggle = $("#wb-render-file");
  let view = "project", active = null, preview = null, version = 0, fileKey = "";
  let opening = false, number = 0, choosing = false, fitFrame;

  function switchTo(next) {
    if (next === "terminal" && !native) return;
    view = next;
    root.classList.toggle("wb-wide", view !== "project");
    for (const b of viewButtons) b.setAttribute("aria-pressed", String(b.dataset.view === next));
    for (const body of $$("[data-view-body]", panel)) body.hidden = body.dataset.viewBody !== next;
    display();
    panel.scrollTop = 0;
    if (next === "tasks") tasks();
    if (next === "terminal") {
      controls();
      fit();
      if (active && !active.done) active.term.focus();
    }
  }
  for (const b of viewButtons) b.onclick = () => switchTo(b.dataset.view);
  opener.hidden = $(".wb-views [data-view=terminal]").hidden = !native;
  opener.onclick = () => switchTo("terminal");
  const filters = $("#wb-task-filter"), items = $("#wb-task-items");
  function tasks() {
    if (view !== "tasks") return;
    const rows = inbox.sessions.filter(r => ({
      active:r.status === "running", pending:!!r.pending, project:r.project_id === state.project?.id, all:true
    })[filters.value]);
    items.innerHTML = rows.map(r => {
      const current = r.pending ? t("等待确认") : statusText(r.status === "running" ? r.status : r.last);
      const note = [projectOf(r.project_id)?.name, r.members.map(alias).join(" · "), byTime(r.updated_at)].filter(Boolean);
      return `<button type="button" class="wb-contact" data-task="${r.id}" aria-pressed="${state.session === r.id}">
        <span class="wb-stack"><strong>${esc(roomName(r))}</strong><small>${esc(note.join(" / "))}</small></span>
        <span class="small ${r.status==="running"?"wb-live":"muted"}">${esc(current)}</span></button>`;
    }).join("") || `<p class="muted small">${esc(t("没有匹配项"))}</p>`;
  }
  filters.onchange = tasks;
  items.onclick = e => {
    const id = Number(e.target.closest("[data-task]")?.dataset.task);
    const r = inbox.sessions.find(s => s.id === id);
    if (r && !state.busy) { switchTo("project"); openRoom(r); }
  };

  function clearFile() {
    preview = null;
    version++;
    file.textContent = fileName.textContent = fileName.title = "";
    fileTip.textContent = t("从项目文件列表选择文件预览。");
    frame.removeAttribute("srcdoc");
    file.hidden = frame.hidden = toggle.hidden = $("#wb-reload-file").hidden = $("#wb-file-add").hidden = true;
  }
  function renderFile(render) {
    frame.hidden = !render;
    file.hidden = render;
    toggle.textContent = render ? t("源代码") : t("文档预览");
  }
  async function openFile(folder, rel) {
    const project = state.project;
    if (!project) return;
    clearFile();
    switchTo("file");
    const seq = version;
    const path = project.folders[folder] + "/" + rel;
    preview = {folder, rel};
    fileName.textContent = rel;
    fileName.title = path;
    $("#wb-reload-file").hidden = $("#wb-file-add").hidden = false;
    fileTip.textContent = t("加载中…");
    const result = await api(`/api/workbench/projects/${project.id}/preview?folder=${folder}&rel=${encodeURIComponent(rel)}`);
    if (seq !== version) return;
    if (!result.ok) { fileTip.textContent = result.message || t("文件无法预览"); return; }
    fileTip.textContent = `${project.name} · ${(result.bytes/1024).toFixed(1)} KB`;
    file.textContent = result.text;
    file.scrollTop = file.scrollLeft = 0;
    if (result.html) {
      // Only pre-sanitized formatting elements. No script, links, network or parent access.
      frame.srcdoc = `<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
        <style>:root{color-scheme:light dark}body{font:15px/1.7 system-ui;overflow-wrap:anywhere;padding:10px 20px}
        pre,code{font:13px/1.6 Menlo,monospace;white-space:pre-wrap}pre,th,td,blockquote{background:#66819f14;padding:8px}table{border-collapse:collapse}
        table,th,td{border:1px solid #879ab34a}h1{font-size:1.55em}h2{font-size:1.28em}</style>${result.html}`;
      toggle.hidden = false;
    }
    renderFile(!!result.html);
  }
  toggle.onclick = () => renderFile(frame.hidden);
  $("#wb-reload-file").onclick = () => preview && openFile(preview.folder, preview.rel);
  $("#wb-file-add").onclick = () => {
    if (!preview || state.busy) return;
    const path = state.project.folders.length > 1 ? state.project.folders[preview.folder]+"/"+preview.rel : preview.rel;
    collapse();
    insert(" " + path + " ");
  };
  $("#wb-browse").onclick = () => {
    if (!state.project) { projects(); return; }
    switchTo("project");
    $("[data-files]", panel).scrollIntoView({block:"nearest"});
  };

  function warning(text="") {
    const el = $("#wb-pty-error");
    el.textContent = text;
    el.hidden = !text;
  }
  function fit() {
    cancelAnimationFrame(fitFrame);
    fitFrame = requestAnimationFrame(() => {
      if (active?.node.clientWidth > 40 && active.node.clientHeight > 40) active.fit.fit();
    });
  }
  new ResizeObserver(fit).observe(host);
  const currentDir = () => state.project?.folders[Number(cwd.value)];
  const short = dir => dir?.split("/").pop() || "";
  const commands = new Map();
  async function suggest() {
    const folder = Number(cwd.value), folderPath = currentDir();
    cwd.title = folderPath || "";
    command.value = commands.get(folderPath) || "";
    if (!folderPath || commands.has(folderPath)) return;
    const r = await api(`/api/workbench/projects/${state.project.id}/files?folder=${folder}`);
    if (!r.items || folderPath !== currentDir() || commands.has(folderPath)) return;
    const names = new Set(r.items.filter(i=>!i.dir).map(i=>i.name));
    const suggestion = [["Cargo.toml","cargo test"],["pyproject.toml","python3 -m pytest"],["pytest.ini","python3 -m pytest"],
      ["package.json","npm test"],["go.mod","go test ./..."]].find(([name])=>names.has(name));
    command.value = suggestion?.[1] || "";
    controls();
  }
  function context() {
    const paths = state.project?.folders || [];
    const key = JSON.stringify([state.project?.id,paths]);
    if (fileKey === key) return;
    fileKey = key;
    clearFile();
    if (view === "file") switchTo("project");
    if (!native) return;
    cwd.replaceChildren(...paths.map((dir,i)=>new Option(short(dir),String(i))));
    if (!paths.length) cwd.add(new Option(t("未关联文件夹"),""));
    const match = [...tabs.values()].find(s=>paths.includes(s.cwd));
    if (match) cwd.value = String(paths.indexOf(match.cwd));
    select(match || null);
    suggest();
  }
  $("#wb-terminal-project").onclick = () => {
    if (state.running || state.viewing || state.busy) return warning(t("请等待当前任务结束。"));
    choosing = true;
    projects();
  };
  $("#wb-project-dialog").addEventListener("close",()=>{choosing = false;});
  function attached() {
    if (choosing) switchTo("terminal");
    else switchTo("project");
    choosing = false;
  }
  cwd.onchange = () => {
    select([...tabs.values()].find(s=>s.cwd===currentDir()) || null);
    suggest();
  };
  command.oninput = () => { if (currentDir()) commands.set(currentDir(),command.value); controls(); };
  function controls() {
    const path = currentDir();
    const count = [...tabs.values()].filter(s=>!s.done).length;
    $("i",opener).hidden = count === 0;
    $("#wb-terminal-project").hidden = !!path;
    $(".wb-terminal-bar",panel).hidden = checkForm.hidden = !path;
    cwd.disabled = command.disabled = opening;
    shell.disabled = opening || count >= 6;
    $("button",checkForm).disabled = opening || !command.value.trim() || count >= 6;
    $("#wb-term-tabs").hidden = !tabs.size;
    $("#wb-term-tabs").innerHTML = [...tabs.values()].map(s=>{
      const name = s.check || `zsh ${s.num}`;
      const title = s.cwd + (s.check ? " · "+s.check : "");
      const status = !s.done ? "running" : s.exit===0 ? "done" : "failed";
      return `<button type="button" data-pty="${esc(s.id)}" class="wb-link" aria-pressed="${s === active}" title="${esc(title)}"><i class="${status}"></i><span>${esc(short(s.cwd)+" · "+name)}</span></button>`;
    }).join("");
    $("#wb-pty-empty").hidden = !!active;
    $("#wb-term-actions").hidden = !active;
    if (!active) return;
    const badge = $("#wb-exit");
    const elapsed = active.done ? " · "+((active.end-active.start)/1000).toFixed(1)+" s" : "";
    const status = !active.done ? t("进行中") : active.exit == null ? t("中断") :
      t("退出码 {n}").replace("{n}",active.exit);
    badge.textContent = status + elapsed;
    badge.className = "small " + (active.done ? active.exit===0 ? "wb-passed" : "wb-failed" : "muted");
    $("#wb-interrupt").hidden = active.done;
    $("#wb-recheck").hidden = !active.done || !active.check || active.cwd!==path;
    $("#wb-recheck").disabled = opening || count>=6;
    $("#wb-clear-terminal").hidden = active.done;
  }
  function select(next) {
    warning();
    for (const s of tabs.values()) s.node.hidden = s !== next;
    active = next;
    if (next) {
      const idx = state.project?.folders.indexOf(next.cwd) ?? -1;
      if (idx >= 0 && +cwd.value !== idx) { cwd.value = String(idx); suggest(); }
      fit();
      if (!next.done && view==="terminal") next.term.focus();
    }
    controls();
  }
  $("#wb-term-tabs").onclick = e => {
    const tab = tabs.get(e.target.closest("[data-pty]")?.dataset.pty);
    if (tab) select(tab);
  };

  function finish(s, exit) {
    if (s.done) return;
    s.done = true;
    clearTimeout(s.timer);
    s.exit = exit;
    s.end = Date.now();
    s.term.options.disableStdin = true;
    s.term.options.cursorBlink = false;
    controls();
  }
  async function read(s) {
    if (s.done) return;
    try {
      const r = await native({op:"read",id:s.id});
      if (s.done) return;
      if (r.data) await new Promise(resolve=>s.term.write(Uint8Array.from(atob(r.data), c=>c.charCodeAt(0)),resolve));
      if (s.done) return;
      if (r.exit != null) { finish(s,r.exit); return; }
      const visible = s===active && host.offsetHeight && !document.hidden;
      s.timer = setTimeout(()=>read(s), r.data ? 8 : visible ? 65 : 475);
    } catch (e) {
      if (!s.done) {
        finish(s,null);
        warning(String(e));
        native({op:"close",id:s.id}).catch(()=>{});
      }
    }
  }
  const encoder = new TextEncoder();
  function write(s, bytes) {
    if (!s || s.done) return;
    if (s.queued+bytes.length>1024*1024) return warning(t("终端输入过长，请分段粘贴。"));
    s.queued += bytes.length;
    s.writes = s.writes.then(async()=>{
      let pos = 0;
      while (!s.done && pos < bytes.length) {
        const part = bytes.subarray(pos,pos+16384);
        const data = btoa(String.fromCharCode(...part));
        const count = await native({op:"write",id:s.id,data});
        if (!Number.isInteger(count) || count<0 || count>part.length) throw Error(t("写入终端失败"));
        if (!count) await new Promise(resolve=>setTimeout(resolve,35));
        pos += count;
      }
    }).catch(e=>{ if (!s.done) warning(String(e)); }).finally(()=>{s.queued -= bytes.length;});
  }
  async function launch(check=null) {
    if (!native || opening || !currentDir()) return;
    warning();
    const dir = currentDir();
    const span = document.createElement("div");
    span.className = "wb-pty";
    host.append(span);
    let term, id;
    opening = true;
    controls();
    try {
      term = new window.Terminal({
        cursorBlink:true, fontSize:12, lineHeight:1.24, fontFamily:"Menlo, Monaco, monospace",
        scrollback:4000, allowProposedApi:false, allowTransparency:false, linkHandler:null,
        theme:{background:"#101d2d",foreground:"#e0edf7",cursor:"#82e7d2",selectionBackground:"#4b7093",
          green:"#7bdcbe",brightGreen:"#9fe7c8",red:"#ff9289",blue:"#8cbcff"}
      });
      const fitAddon = new window.FitAddon.FitAddon();
      term.loadAddon(fitAddon);
      term.open(span);
      fitAddon.fit();
      const session = await native({op:"open",cwd:dir,rows:term.rows,cols:term.cols,check});
      if (!session?.id) return;
      id = session.id;
      const s = {id, term, node:span, fit:fitAddon, cwd:dir, check, num:++number, start:Date.now(), done:false,
        writes:Promise.resolve(),queued:0};
      term.onData(data=>write(s,encoder.encode(data)));
      term.onBinary(data=>write(s,Uint8Array.from(data,c=>c.charCodeAt(0))));
      term.onResize(({rows,cols})=>{
        if (!s.done) native({op:"resize",id,rows,cols}).catch(e=>{if (!s.done) warning(String(e));});
      });
      tabs.set(id,s);
      select(s);
      read(s);
      // Bound the number of retained terminal buffers, including completed runs.
      const old = [...tabs.values()].filter(x=>x.done);
      while (old.length>5) dispose(old.shift());
    } catch (e) {
      if (id) {
        tabs.delete(id);
        await native({op:"close",id}).catch(()=>{});
      }
      warning(String(e));
    } finally {
      if (!tabs.has(id)) { term?.dispose(); span.remove(); }
      opening = false;
      controls();
    }
  }
  function dispose(s) {
    if (!s.done) native({op:"close",id:s.id}).catch(e=>warning(String(e)));
    s.done = true;
    clearTimeout(s.timer);
    tabs.delete(s.id);
    s.term.dispose();
    s.node.remove();
    if (active===s) select([...tabs.values()].reverse().find(x=>x.cwd===currentDir()) || null);
    else controls();
  }
  shell.onclick = () => launch();
  checkForm.onsubmit = e => {
    e.preventDefault();
    if (!$("#wb-check-form button").disabled) launch(command.value.trim());
  };
  $("#wb-interrupt").onclick = () => write(active,new Uint8Array([3]));
  $("#wb-recheck").onclick = () => {if (active?.check && active.cwd===currentDir()) launch(active.check);};
  $("#wb-clear-terminal").onclick = () => {active?.term.clear(); active?.term.focus();};
  $("#wb-close-terminal").onclick = async () => {
    const s = active;
    if (s && (s.done || await window.pmConfirm(t("关闭终端会中断正在执行的命令，继续吗？"))) && tabs.has(s.id)) dispose(s);
  };
  $("#wb-copy-output").onclick = async () => {
    if (!active) return;
    const buffer = active.term.buffer.active;
    let text = "";
    for (let i=0;i<buffer.length;i++) {
      const line = buffer.getLine(i);
      if (line) text += (i && !line.isWrapped ? "\n" : "") + line.translateToString(true);
    }
    try { await navigator.clipboard.writeText(text.trimEnd()); window.pmToast?.(t("已复制")); }
    catch { warning(t("复制失败，请手动选择文字。")); }
  };
  window.pmConfirmWorkbenchClose = () => {
    if (opening) return false;
    if ([...tabs.values()].some(s=>!s.done)) return window.pmConfirm(t("关闭工作台会结束本窗口的所有终端，继续吗？"));
    return true;
  };
  window.addEventListener("pagehide",()=>{
    for (const s of [...tabs.values()]) dispose(s);
  });
  function zcode() {
    if (!native) return;
    switchTo("terminal");
    $("#wb-pty-empty span").textContent=t("打开新终端后，输入 zcode 启动 ZCode。");
  }
  return {switchTo, context, tasks, openFile, attached, zcode};
};
