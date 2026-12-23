/* No note content in URLs or local storage. All mutations carry the version we inspected. */
(() => {
  "use strict";
  const $ = id => document.getElementById("mem-" + id);
  const esc = s => String(s ?? "").replace(/[&<>"']/g, x => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[x]));
  const labels = {personal:t("个人偏好"),project:t("项目记忆"),paper:t("论文摘录"),session:t("会话精华"),inbox:t("待整理")};
  const stance = {supports:t("支持"),opposes:t("相反"),pending:t("待核对")};
  const colors = {personal:"#cbb8ff",project:"#f9c983",paper:"#88d9fe",session:"#86c5ff",inbox:"#a4c7ed",
    supports:"#63e1c4",opposes:"#ff9b9b",pending:"#a5c4db"};
  const links = {qa:t("查看原问答"),pdf:t("查看原页"),question:t("证据笔记"),project:t("研究项目")};
  const pageSize = 9;
  const project = () => Number($("project").value);
  const label = it => it.key.startsWith("q:") ? t("当前判断") : it.key.startsWith("g:") ? t("项目目标")
    : stance[it.stance] || labels[it.layer];
  const color = it => colors[it.stance || it.layer];
  const date = stamp => stamp ? new Date(stamp).toLocaleString(document.documentElement.lang, {dateStyle:"medium",timeStyle:"short"}) : "";
  const button = (cmd, name, cls = "ghost-btn") => `<button type="button" class="${cls}" data-cmd="${cmd}">${esc(name)}</button>`;
  const pick = it => ({key:it.key, token:it.token, archived:Boolean(it.archived)});
  const shelf = new Map(), positions = new Map();
  let view = "sky", layer = "", offset = 0, question = 0, archived = false, total = 0, rows = [], active, detail;
  let epoch = 0, focusId = 0, timer, submit;
  async function api(url, data) {
    const opt = data ? {method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify({csrf:document.body.dataset.csrf, project:project(), ...data})} : {};
    const res = await fetch("/api/memory" + url, opt);
    const json = await res.json();
    if (!res.ok || !json.ok) throw new Error(json.message || t("操作失败"));
    if (url === "/review" && ["start","retry"].includes(data?.action)) window.dispatchEvent(new Event("pm-activity"));
    return json;
  }
  function status(msg="") {
    $("status").hidden = !msg;
    $("status").textContent = msg;
  }
  function setShelf() {
    $("count").textContent = shelf.size ? " · " + shelf.size : "";
    $("share").disabled = !project() || archived;
    $("add").disabled = archived;
    $("clip").hidden = !project() || archived;
  }
  function filters(data) {
    const counts = data.counts;
    const all = Object.keys(labels).filter(k => k !== "inbox").reduce((n,k) => n + (counts[k] || 0), 0);
    total = layer ? (counts[layer] || 0) : all;
    const keys = !project() && !archived ? ["personal"] : ["","personal","project","paper","session","inbox"];
    $("layers").innerHTML = keys.filter(k => !archived || !["inbox","paper"].includes(k)).map(k =>
      `<button data-layer="${k}" aria-pressed="${k === layer || keys.length === 1}">${esc(labels[k] || t("全部"))} · ${k ? counts[k] || 0 : all}</button>`).join("");
    $("topic").hidden = archived || !data.questions.length;
    $("topic").innerHTML = `<option value="0">${esc(t("全部研究问题"))}</option>` +
      data.questions.map(q => `<option value="${q.id}">${esc(q.title)}</option>`).join("");
    $("topic").value = String(question);
    $("archive").setAttribute("aria-pressed", String(archived));
    $("heading").textContent = archived ? t("归档") : (layer === "inbox" ? t("待整理的问答") : t("课题脉络"));
    $("total").textContent = total;
    $("prev").disabled = offset === 0;
    $("next").disabled = offset + pageSize >= total;
    $("page").textContent = `${total ? 1 + offset / pageSize : 0} / ${Math.ceil(total / pageSize)}`;
    $("project-link").href = project() ? "/project/" + project() : "/projects";
    setShelf();
  }
  async function reload(want = active) {
    const run = ++epoch;
    focusId++;
    status();
    detail = null;
    const params = new URLSearchParams({project:project(),q:$("query").value,layer,archived,question,offset,limit:pageSize});
    try {
      const data = await api("?" + params);
      if (run !== epoch) return;
      rows = data.items;
      filters(data);
      if (offset > 0 && !rows.length) { offset = 0; return reload(); }
      active = rows.some(item => item.key === want) ? want : rows[0]?.key;
      draw();
      if (active) await inspect(active);
      else $("detail").innerHTML = `<div class="mem-empty"><strong>${esc(t("从一条记忆开始"))}</strong><span class="muted small">${esc(project() ?
        t("在证据笔记中摘录原文，把研究问题加入项目后，摘录会自动出现在这里。") :
        t("先记录个人偏好，或创建项目，把论文、问题和判断放在一起。"))}</span>
        ${!project() && !archived && !layer && !$("query").value ? button("create",t("记录个人偏好")) : ""}
        <a href="${project() ? "/project/" + project() : "/projects"}">${esc(t("研究项目"))} ↗</a></div>`;
    } catch (e) { if (run === epoch) status(e.message); }
  }
  // Existing slots survive filtering and new entries. Only real question links have a solid edge.
  const slots = [[50,41],[18,11],[82,11],[16,49],[84,49],[23,79],[77,79],[50,6],[50,74]];
  function layout() {
    const taken = new Set(), coords = new Map();
    const order = [...rows].sort((a,b) => Number(b.key[0] === "q") - Number(a.key[0] === "q"));
    for (const it of order) {
      const i = positions.get(it.key);
      if (i !== undefined && !taken.has(i)) { taken.add(i); coords.set(it.key,slots[i]); }
    }
    for (const it of order) {
      if (coords.has(it.key)) continue;
      const i = slots.findIndex((_,index) => !taken.has(index));
      positions.set(it.key,i); taken.add(i); coords.set(it.key,slots[i]);
    }
    return coords;
  }
  function draw() {
    const board = $("board");
    board.classList.toggle("mem-rows",view === "list");
    document.querySelectorAll("[data-view]").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.view === view)));
    $("legend").innerHTML = Array.from(new Map(rows.map(it => [label(it), color(it)]))).map(([k,c]) =>
      `<span style="--glow:${c}">${esc(k)}</span>`).join("");
    if (!rows.length) {
      const filtered = question || layer || $("query").value || archived;
      if (!filtered && !project()) {
        board.innerHTML = `<div class="mem-empty mem-intro">
          <div class="mem-orbit" aria-hidden="true"><i></i><i></i><i></i></div>
          <strong>${esc(t("把正在读的论文放进一个课题"))}</strong>
          <span>${esc(t("选几篇论文，写下想弄清的问题。以后可以沿着摘录回到原页，查看自己的判断如何变化。"))}</span>
          ${button("start",t("从论文建项目"),"")}</div>`;
        return;
      }
      board.innerHTML = `<div class="mem-empty"><strong>${esc(filtered ? t("没有匹配项") : t("还没有记忆"))}</strong>
        ${filtered ? button("reset",t("清空筛选"),"") : button("create",t("新记忆"),"")}</div>`;
      return;
    }
    let html = "";
    const coords = layout();
    if (view === "sky") {
      const goal = rows.find(it => it.key[0] === "g");
      html = '<svg aria-hidden="true" viewBox="0 0 100 100" preserveAspectRatio="none"><circle cx="50" cy="43" r="32"/><circle cx="50" cy="43" r="45"/>';
      for (const it of rows) {
        const parent = it.key[0] === "e" ? rows.find(r => r.key === "q:" + it.question_id) : it.key[0] === "q" ? goal : null;
        if (!parent) continue;
        const [x,y] = coords.get(it.key), [a,b] = coords.get(parent.key);
        html += `<line x1="${x}" y1="${y}" x2="${a}" y2="${b}" class="${parent === goal ? "weak" : ""}"/>`;
      }
      html += "</svg>";
    }
    board.innerHTML = html + rows.map(it => {
      const [x,y] = coords.get(it.key), sky = view === "sky";
      const cls = sky ? "mem-node" + (x === 50 && y === 41 ? " core" : "") : "mem-row";
      return `<button class="${cls}" type="button" data-key="${it.key}" aria-pressed="${it.key === active}" title="${esc(it.title)}"
         style="--x:${x}%;--y:${y}%;--glow:${color(it)}">${sky ? "<i></i>" : ""}<span>
        <small>${esc(label(it))}${sky ? "" : " · " + esc(date(it.stamp))}</small>${sky ? esc(it.title) :
          `<b>${esc(it.title)}</b><em>${esc(it.preview)}</em>`}</span></button>`;
    }).join("");
  }
  async function inspect(key) {
    const run = ++focusId;
    active = key;
    detail = null;
    $("detail").textContent = "…";
    $("board").querySelectorAll("[data-key]").forEach(b => b.setAttribute("aria-pressed", String(key === b.dataset.key)));
    const params = new URLSearchParams({project:project(),key,archived});
    try {
      const data = await api("/detail?" + params);
      if (run !== focusId) return;
      detail = data.item;
      renderDetail();
      $("detail").scrollTop = 0;
    } catch(e) { if (run === focusId) $("detail").textContent = e.message; }
  }
  function renderDetail() {
    const it = detail, kind = it.key[0], linksHtml = it.links.map(l =>
      `<a class="ghost-btn" href="${esc(l.url)}">${esc(links[l.kind])} ↗</a>`).join("");
    let html = `<div class="muted small">${esc(label(it))} · ${esc(date(it.stamp))}</div><h2>${esc(it.title)}</h2>`;
    if (kind === "a") {
      html += `<div class="mem-meta">${esc(t("模型回答尚未保存为记忆。请核对出处后，只保留有用的部分。"))}</div>`;
      if (it.usage) html += `<div class="muted small">${esc(it.usage.role === "review" ? t("审稿助手") : t("写作助手"))} · ${esc(t("本轮记忆"))} ${it.usage.selected_count}</div>`;
    }
    if (kind === "e") {
      const src = {ocr:t("本机 OCR"),native:t("PDF 原文"),region:t("图表局部")};
      html += `<div class="mem-meta"><strong>${esc(stance[it.stance])}</strong> · ${esc(it.question)}<br>
        ${esc(src[it.source])} · p.${it.page} · SHA-256 <code title="${esc(it.document)}">${esc(it.document.slice(0,10))}</code></div>`;
    }
    html += `<div class="mem-copy">${esc(it.body || t("尚未填写判断"))}</div>`;
    if (it.note) html += `<div class="mem-meta"><strong>${esc(t("我的笔记"))}</strong><div class="mem-copy">${esc(it.note)}</div></div>`;
    if (it.origin) html += `<div class="muted small">${esc(t("来自问答，已人工确认"))}</div>`;
    if (it.missing) html += `<p class="err-text">${esc(t("原始来源已变化或不可用，请重新核对。"))}</p>`;
    if (it.related?.length) html += `<div class="muted small">${it.related.map(s => esc(stance[s.stance]) + " " + s.n).join("　")}</div>`;
    let actions = linksHtml;
    if (it.transcript) actions += button("original",t("查看原发言"));
    if (!archived && it.question_id) actions += button("focus", t("只看这个问题"));
    if (kind === "m") {
      if (archived) {
        if (!it.detached) actions += button("restore",t("恢复"));
      } else {
        actions += button("edit",t("编辑")) + button("pin",it.pinned ? t("取消置顶") : t("置顶")) + button("archive",t("归档"));
      }
      actions += button("forget",t("忘记"),"ghost-btn danger");
    }
    if (kind === "a") actions += button("extract",t("提炼为记忆"),"");
    if (kind === "q") actions += button("edit",t("修改判断"));
    if (!archived && it.question_id) actions += button("review",t("双人复核"));
    if (project() && !archived && "mqg".includes(kind) && it.body) {
      actions += button("select",shelf.has(it.key) ? t("移出本轮") : t("加入本轮"),"");
    }
    html += `<div class="mem-actions">${actions}</div>`;
    if (it.history.length) {
      html += `<details><summary>${esc(t("修改历史"))} · ${it.history.length}</summary>` + it.history.map((v,i) =>
        `<div class="mem-time"><div class="muted small">${esc(date(v.saved_at))}</div><b>${esc(v.title)}</b>
        <p class="mem-copy">${esc(v.body || t("尚未填写判断"))}</p>${archived ? "" : button("prior-" + i,t("恢复此版本"))}</div>`).join("") + "</details>";
    }
    $("detail").innerHTML = html;
  }
  function modal(title, fields, ok, fn) {
    submit = fn;
    $("submit").disabled = false;
    $("title").textContent = title;
    $("fields").innerHTML = fields;
    $("submit").hidden = !ok;
    $("submit").textContent = ok;
    $("close").textContent = ok ? t("取消") : t("关闭");
    $("error").textContent = "";
    $("dialog").showModal();
    $("fields").querySelector("input,textarea,select")?.focus();
  }
  function editor(create=false, prior=null) {
    const it = create ? null : detail, fromQA = it?.key.startsWith("a:"), judgment = it?.key.startsWith("q:");
    const current = prior || it, max = judgment ? 12000 : 8000;
    let fields = "";
    if (!it) fields += `<label>${esc(t("记忆层级"))}<select name="layer">${(project() ? ["project","session","personal"] : ["personal"]).map(k =>
      `<option value="${k}">${esc(labels[k])}</option>`).join("")}</select></label>
      <p class="muted small">${esc(t("个人偏好跨项目可见。项目记忆和会话精华只在所属项目中显示。"))}</p>`;
    if (!judgment) fields += `<label>${esc(t("标题"))}<input type="text" name="title" maxlength="160" required value="${esc(current?.title?.slice(0,160))}"></label>`;
    if (judgment) fields += `<p>${esc(t("这会同步更新证据笔记和所有关联项目的判断。"))}</p>`;
    fields += `<label>${esc(judgment ? t("当前判断") : t("内容"))}<textarea name="body" rows="9" maxlength="${max}" ${judgment ? "" : "required"}>${esc(current?.body?.slice(0,max))}</textarea></label>`;
    if (fromQA) fields += `<label><input required name="confirmed" type="checkbox">${esc(t("我已核对所选内容，保存为会话精华。"))}</label>`;
    modal(it ? (fromQA ? t("提炼为记忆") : t("编辑")) : t("新记忆"), fields,t("保存"), async form => {
      const data = Object.fromEntries(new FormData(form));
      if (fromQA) Object.assign(data,{origin:it.key,token:it.token,layer:"session",confirmed:true});
      if (it && !fromQA) Object.assign(data,pick(it));
      data.action = judgment ? "judgment" : (!it || fromQA ? "create" : "edit");
      const r = await api("",data);
      if (it) shelf.delete(it.key);
      if (data.action === "create") {
        layer = data.layer; question = 0; offset = 0; $("query").value = "";
      }
      await reload(r.key);
    });
  }
  function ask() {
    const fields = `<label>${esc(t("助手"))}<select id="mem-role" name="role"><option value="review">${esc(t("审稿助手"))}</option>
        <option value="write" ${shelf.size ? "selected" : ""}>${esc(t("写作助手"))}</option></select></label>
      <p class="muted small">${esc(t("提问会把问题和本项目检索命中的 PDF 原文片段发给已配置的模型，可能产生费用。审稿助手不读取记忆。"))}</p>
      <div id="mem-preview"></div><label>${esc(t("问题"))}<textarea name="question" rows="4" required maxlength="4000"></textarea></label>`;
    modal(t("本轮提问"), fields,t("发送问题"),async form => {
      const data = Object.fromEntries(new FormData(form));
      data.selection = data.role === "write" ? Array.from(shelf.values(),pick) : [];
      const r = await api("/ask",data);
      shelf.clear();
      location.assign("/qa?id=" + r.id);
    });
    function preview() {
      const write = $("role").value === "write";
      $("preview").innerHTML = write && shelf.size ? `<p>${esc(t("仅发送以下记忆片段，每条最多 1000 字。"))}</p>
        <div class="mem-shelf">${Array.from(shelf.values(),item =>
          `<section><button class="ghost-btn" type="button" data-remove="${item.key}">${esc(t("移出本轮"))}</button><b>${esc(Array.from(item.title).slice(0,160).join(""))}</b>
          <p>${esc(Array.from(item.body).slice(0,1000).join(""))}</p></section>`).join("")}</div>` :
        `<div class="mem-meta">${esc(t("本轮不发送任何记忆。"))}</div>`;
    }
    $("role").onchange = preview;
    $("preview").onclick = e => {
      const btn = e.target.closest("[data-remove]");
      if (btn) { shelf.delete(btn.dataset.remove); setShelf(); if (detail) renderDetail(); preview(); }
    };
    preview();
  }
  $("dialog").addEventListener("close", () => { $("dialog").classList.remove("mem-review"); });
  $("close").onclick = () => $("dialog").close();
  $("dialog").addEventListener("cancel", e => { if ($("submit").disabled) e.preventDefault(); });
  $("form").onsubmit = async e => {
    e.preventDefault();
    if ($("submit").disabled || $("submit").hidden || !submit) return;
    $("submit").disabled = $("close").disabled = true;
    $("error").textContent = "";
    try { if (await submit(e.currentTarget) !== false) $("dialog").close(); }
    catch (err) { $("error").textContent = err.message; }
    finally { $("submit").disabled = $("close").disabled = false; }
  };
  function reset() {
    question = offset = 0;
    layer = ""; $("query").value = ""; archived = false;
    reload();
  }
  function viewMessage(item) {
    return `<h3>${esc(item.title)}</h3><span class="muted small">${esc(item.role === "assistant" ? t("模型回答") : t("我的问题"))} · ${esc(item.stamp)}</span>
      <p class="mem-copy">${esc(item.body)}</p>`;
  }
  function paperPicker(start) {
    const picked = new Set();
    let gen = 0, pending, list, token, paper;
    let fields = start ? `<label>${esc(t("项目名称"))}<input type="text" name="name" maxlength="120" required></label>
      <label>${esc(t("项目目标"))}<textarea rows="2" name="goal" maxlength="4000" required></textarea></label>
      <label>${esc(t("新建第一个研究问题（可选）"))}<input type="text" name="first_question" maxlength="300"></label>` : "";
    fields += `<label>${esc(t("搜索论文"))}<input id="mem-find" type="search" maxlength="120" autocomplete="off"></label>
      <div id="mem-picker" class="mem-shelf"></div><div id="mem-chosen" class="muted small" role="status"></div>
      <div id="mem-clips"></div><div id="mem-extract"></div>`;
    modal(start ? t("从论文建项目") : t("提炼论文对话"), fields, start ? t("创建项目") : t("保存"), async form => {
      const data = Object.fromEntries(new FormData(form));
      if (start) {
        const result = await api("/project",{...data,papers:[...picked]});
        location.assign("/memory?project=" + result.id);
      } else {
        const r = await api("/transcript",{...data,action:"save",confirmed:Boolean(data.confirmed),paper,token});
        layer = "session"; offset = question = 0; $("query").value = "";
        await reload(r.key);
      }
    });
    const picker = $("picker"), clips = $("clips"), extract = $("extract");
    const error = e => { if (picker.isConnected) $("error").textContent = e.message; };
    const resetClip = () => {
      token = null; paper = 0; clips.innerHTML = extract.innerHTML = "";
      $("submit").hidden = !start;
    };
    async function search() {
      const cur = ++gen;
      resetClip();
      const {papers} = await api("/papers?" + new URLSearchParams({project:start ? 0 : project(), q:$("find").value}));
      if (cur !== gen || !picker.isConnected) return;
      picker.innerHTML = papers.map(p => `<label><input type="${start ? "checkbox" : "radio"}" name="paper" value="${p.id}"
        ${picked.has(p.id) ? "checked" : ""}><span>${esc(p.title)} · ${esc(p.year)}</span></label>`).join("") ||
        esc(start ? t("没有匹配项") : t("没有匹配的项目论文，请先在项目中加入论文。"));
    }
    $("find").oninput = () => {clearTimeout(pending); pending = setTimeout(() => { if (picker.isConnected) search().catch(error); },180);};
    $("find").onkeydown = e => { if (e.key === "Enter") e.preventDefault(); };
    picker.onchange = async e => {
      const id = Number(e.target.value);
      if (start) {
        if (e.target.checked) picked.add(id); else picked.delete(id);
        $("chosen").textContent = t("已选择") + " " + picked.size + " / 100";
        $("submit").disabled = picked.size > 100;
        return;
      }
      const cur = ++gen;
      resetClip(); paper = id;
      try {
        const r = await api("/transcript",{paper});
        if (cur !== gen || !picker.isConnected) return;
        list = r.items;
        clips.innerHTML = list.length ? `<div class="mem-shelf">${list.map((x,i) => `<label><input type="radio" name="message" value="${i}">
          <span>${esc(x.role === "assistant" ? t("模型回答") : t("我的问题"))} · ${esc(x.body)}</span></label>`).join("")}</div>` : esc(t("这篇论文还没有对话。"));
      } catch (e) { error(e); }
    };
    clips.onchange = async e => {
      const cur = ++gen;
      $("submit").hidden = true; extract.innerHTML = "";
      try {
        const r = await api("/transcript",{paper,token:list[Number(e.target.value)].token});
        if (cur !== gen || !picker.isConnected) return;
        const x = r.items;
        token = x.token;
        extract.innerHTML = `<label>${esc(t("标题"))}<input type="text" name="title" value="${esc(x.title.slice(0,160))}" required maxlength="160"></label>
          <label>${esc(t("会话精华"))}<textarea name="body" required maxlength="8000" rows="6">${esc(x.body.slice(0,8000))}</textarea></label>
          <label><input type="checkbox" name="confirmed" required>${esc(t("我已核对所选内容，保存为会话精华。"))}</label>`;
        $("submit").hidden = false;
        extract.scrollIntoView({block:"nearest"});
      } catch (e) { error(e); }
    };
    search().catch(error);
  }
  $("project-add").onclick = () => paperPicker(true);
  $("clip").onclick = () => paperPicker(false);
  $("add").onclick = () => editor(true);
  $("share").onclick = ask;
  $("archive").onclick = () => { archived = !archived; layer = ""; offset = question = 0; reload(); };
  $("project").onchange = () => {
    shelf.clear(); positions.clear(); active = detail = null;
    $("board").replaceChildren(); $("detail").replaceChildren(); $("layers").replaceChildren(); $("topic").replaceChildren();
    history.replaceState(null,"","/memory?project=" + project());
    reset();
  };
  $("query").oninput = () => { clearTimeout(timer); timer = setTimeout(() => { offset = 0; reload(); },170); };
  $("topic").onchange = () => { question = Number($("topic").value); offset = 0; layer = ""; reload(); };
  $("next").onclick = () => { if (offset+pageSize < total) { offset += pageSize; reload(); } };
  $("prev").onclick = () => { offset = Math.max(0,offset-pageSize); reload(); };
  document.getElementById("memory").addEventListener("click", async e => {
    const b = e.target.closest("button"); if (!b || b.disabled) return;
    if (b.dataset.key) return inspect(b.dataset.key);
    if ("view" in b.dataset) { view = b.dataset.view; draw(); return; }
    if ("layer" in b.dataset) { layer = b.dataset.layer; question = offset = 0; reload(); return; }
    const cmd = b.dataset.cmd;
    if (cmd === "start") return paperPicker(true);
    if (cmd === "create") return editor(true);
    if (cmd === "reset") return reset();
    if (!cmd || !detail) return;
    const it = detail;
    if (cmd === "edit" || cmd === "extract") return editor();
    if (cmd === "review") {
      const selection = Array.from(shelf.values(),pick);
      const review = body => api("/review",{question:it.question_id,...body});
      b.disabled = true;
      try {
        const input = await review({action:"preview",selection});
        if (it === detail) window.pmEvidenceReview({$,esc,modal,review,input,selection,date});
      } catch(err) { status(err.message); } finally { b.disabled = false; }
      return;
    }
    if (cmd === "original") {
      try {
        const {item} = await api("/transcript",{action:"original",key:it.key});
        if (it !== detail) return;
        modal(t("查看原发言"), viewMessage(item) +
          '<a href="/?id=' + item.paper + '">' + esc(t("查看论文")) + ' ↗</a>', "", null);
      } catch(err) { status(err.message); }
      return;
    }
    if (cmd.startsWith("prior-")) return editor(false,it.history[Number(cmd.slice(6))]);
    if (cmd === "focus") { question = it.question_id; offset = 0; layer = ""; $("query").value = ""; reload(); return; }
    if (cmd === "select") {
      status();
      if (shelf.has(it.key)) shelf.delete(it.key);
      else if (shelf.size >= 6) return status(t("本轮最多选择 6 条记忆。"));
      else shelf.set(it.key,it);
      setShelf(); renderDetail(); return;
    }
    if (cmd === "forget" && !await window.pmDialog(t("永久删除这条记忆及其修改历史？原文、已发送的问答和已有备份会保留。"), {okText:t("忘记"),danger:true})) return;
    b.disabled = true;
    const pid = project();
    try {
      await api("",{action:cmd, ...pick(it),confirmed:cmd === "forget"});
      if (pid === project()) { shelf.delete(it.key); await reload(); }
    } catch (err) { status(err.message); } finally { b.disabled = false; }
  });
  const link = new URLSearchParams(location.search);
  const targetQuestion = Number(link.get("question")), targetReview = Number(link.get("review"));
  if (Number.isSafeInteger(targetQuestion) && targetQuestion > 0 && project()) {
    question = targetQuestion;
    reload("q:" + question).then(async () => {
      if (detail?.question_id !== targetQuestion || !Number.isSafeInteger(targetReview) || targetReview <= 0) return;
      const it = detail;
      const review = body => api("/review",{question:targetQuestion,...body});
      try {
        const input = await review({action:"preview",selection:[]});
        if (it === detail && !$("dialog").open && input.recent.some(row => row.id === targetReview))
          window.pmEvidenceReview({$,esc,modal,review,input,selection:[],date,initial:targetReview});
      } catch (e) { if (it === detail) status(e.message); }
    });
  } else reload();
})();
