// A meeting as a group chat: bubbles, who is writing, the composer. The researcher only writes; which
// members answer is decided by the AI host on the computer (meeting_talk.py).
(() => {
  const root = document.querySelector("#meeting.mr");
  if (!root) return;
  const t = window.t || (s => s);
  const $ = s => root.querySelector(s);
  const { post, localTime } = window.pmMeeting;
  const api = "/api/meetings/" + root.dataset.id;
  const log = $("#meeting-log"), live = $("#mr-live"), status = $("#meeting-status");
  const input = $("#host-note"), form = $("#mr-form"), send = $("#mr-send"), compose = $(".mr-compose");
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined) n.textContent = text; return n; };
  let after = Number(root.dataset.after) || 0, members = [], active = false, timer = 0, busy = false;

  const pill = el("button", "follow-pill", "↓ " + t("最新")); pill.type = "button"; pill.hidden = true;
  compose.prepend(pill);
  const follow = window.pmFollow($("#mr-scroll"), pill);

  /* ---------------------------------------------------------------- bubbles */
  const sources = [...root.querySelectorAll("#meeting-sources a[data-source-index]")];
  // 〔资料N〕 in an answer opens that source
  function linkSources(box) {
    if (!sources.length || !box) return;
    const walk = document.createTreeWalker(box, NodeFilter.SHOW_TEXT), nodes = [];
    while (walk.nextNode()) if (/〔资料\d+〕/.test(walk.currentNode.data) && !walk.currentNode.parentElement.closest("a")) nodes.push(walk.currentNode);
    for (const node of nodes) node.replaceWith(...node.data.split(/(〔资料\d+〕)/).map((text, i) => {
      const ref = i % 2 && sources[Number(text.slice(3, -1)) - 1];
      if (!ref) return text;
      const a = el("a", "", text); a.href = ref.href; a.title = ref.textContent;
      return a;
    }));
  }
  function avatar(n) {
    const face = el("span", "mr-ava"), img = el("img");
    face.setAttribute("aria-hidden", "true"); img.alt = "";
    img.src = "/static/avatars/" + String(n).padStart(2, "0") + ".svg"; face.append(img);
    return face;
  }
  // what the host did or prepared in PaperMap: a link to open, a sheet the researcher runs
  function operation(body, turn) {
    const based = window.pmMeetingSources(turn, cardRoom); if (based) body.append(based);
    if (turn.open) body.append(window.pmAssistant.openLink(turn.open));
    if (turn.sheet) body.append(window.pmAssistant.sheet(turn.sheet));
    if (turn.roster || turn.failed) body.append(window.pmMeetingCard(turn.id, turn, cardRoom));
  }
  async function freshSheets() {  // an older sheet may have been withdrawn by a newer one
    for (const old of log.querySelectorAll('.ai-sheet[data-status="pending"]')) {
      const r = await fetch("/api/assistant/sheet/" + old._sheet.id).then(x => x.json()).catch(() => null);
      if (r?.sheet && r.sheet.status !== "pending") old.replaceWith(window.pmAssistant.sheet(r.sheet));
    }
  }
  function message(turn) {
    const row = el("article", "mr-msg " + turn.look);
    row.style.setProperty("--hue", turn.hue || 0);
    row.dataset.id = turn.id || ""; row.dataset.who = turn.speaker; row.dataset.at = turn.created;
    const body = el("div", "mr-body"), text = el("div", "mr-text" + (turn.html ? " md" : ""));
    if (turn.look === "them" || turn.look === "host") {
      const face = turn.look === "host" ? el("span", "mr-ava", "✦") : avatar(turn.face);
      face.setAttribute("aria-hidden", "true");
      const who = el("div", "mr-who"), name = el("b", "", turn.speaker);
      who.append(name);
      who.append(el("small", "", turn.model || ""));
      row.append(face); body.append(who);
    }
    if (turn.quote) body.append(el("blockquote", "mr-quoted", turn.quote));
    if (turn.html) text.innerHTML = turn.html; else text.textContent = turn.text;
    body.append(text); row.append(body);
    if (turn.images?.length) { const box = el("div", "mr-pics"); box.append(...turn.images.map(window.pmMeetingFigure)); body.append(box); }
    if (turn.id) window.pmKeep.dress(text);
    operation(body, turn);
    return row;
  }
  // consecutive messages of one speaker form a block; a pause of five minutes shows the time
  function arrange(row) {
    let prev = row.previousElementSibling;
    if (prev?.classList.contains("mr-time")) prev = prev.previousElementSibling;
    const at = Date.parse(row.dataset.at), gap = prev ? at - Date.parse(prev.dataset.at) : Infinity;
    if (at && !(gap < 300000)) { row.before(el("div", "mr-time", localTime(row.dataset.at))); prev = null; }
    row.classList.toggle("cont", !!prev && !row.matches(".sys") && prev.className.split(" ")[1] === row.className.split(" ")[1] && prev.dataset.who === row.dataset.who);
    row.title = localTime(row.dataset.at);
  }
  for (const row of [...log.querySelectorAll(".mr-msg")]) { arrange(row); linkSources(row.querySelector(".mr-text")); }
  linkSources($("#summary-text"));

  /* ---------------------------------------------------------------- minutes */
  const saved = new Map();
  function minutes(turn, fresh) {
    saved.set(turn.id, turn);
    const versions = $("#summary-history");
    if (saved.size > 1) {
      versions.hidden = false;
      versions.querySelector("div").replaceChildren(...[...saved.values()].map(v => {
        const b = el("button", "ghost-btn", localTime(v.created) + " · " + v.text.slice(0, 60)); b.type = "button";
        b.onclick = () => { $("#manual-summary").value = v.text; $("#summary-editor").open = true; };
        return b;
      }));
    }
    if (!fresh) return;
    $("#summary-text").innerHTML = turn.html; linkSources($("#summary-text"));
    $("#mr-pin-state").textContent = t("已更新");
    for (const b of root.querySelectorAll("[data-talk=carry],[data-wb-minutes]")) b.hidden = false;
    if (!$("#summary-editor").open) $("#manual-summary").value = turn.text;
    $("#mr-pin").open = true;
  }
  $("#save-summary").onclick = async e => {
    e.target.disabled = true;
    try {
      const r = await post(api + "/turn", { action: "summary", text: $("#manual-summary").value, after });
      $("#summary-editor").open = false; say(""); if (r.turns) await refresh();
    } catch (error) { say(error.message); }
    finally { e.target.disabled = false; }
  };

  /* ---------------------------------------------------------------- live state */
  function say(text) { status.textContent = text; }
  function drawNow(now) {
    if (!now) { live.replaceChildren(); return; }
    let row = live.querySelector(".mr-msg");
    if (!row || row.dataset.who !== now.who || row.dataset.since !== now.since) {
      const look = now.key ? "them" : "host";
      row = message({ look, speaker: now.who, hue: now.hue, face: now.face, model: "", created: now.since, html: " ", text: "" });
      row.dataset.since = now.since; row.classList.add("writing");
      row.querySelector(".mr-text").replaceChildren();
      row.querySelector(".mr-body").append(el("span", "mr-typing"));
      row.querySelector(".mr-typing").append(el("i"), el("i"), el("i"));
      live.replaceChildren(row);
    }
    row.querySelector(".mr-who small").textContent = now.operating ? t("正在查文献库、准备操作单…") : now.looking ? window.pmMeetingLooking(now.looking) : now.drawing ? t("正在画图…") : now.html ? "" : now.key || now.answering ? t("正在思考…") : t("正在判断接下来谁来回应…");
    window.pmPatchHtml(row.querySelector(".mr-text"), now.html || "");
  }
  // the member list: who is speaking now, and a click asks that member
  function markSpeaking(now) {
    for (const li of root.querySelectorAll("#room-assignments li")) {
      const on = !!now && li.dataset.who === now.who;
      li.classList.toggle("speaking", on);
      li.querySelector(".mr-state").textContent = on ? (now.looking ? t("正在查文献…") : now.html ? t("正在发言") : t("正在思考…")) : "";
    }
  }
  function askable() {
    if (!input) return;
    for (const li of root.querySelectorAll("#room-assignments li")) { li.tabIndex = 0; li.classList.add("askable"); li.title = li.dataset.key ? t("点一下，直接问这位成员") : t("点一下，直接问 AI 主持"); }
  }
  function ask(li) {
    const name = "@" + li.dataset.who + " ";
    if (!input.value.includes(name.trim())) input.setRangeText(name, 0, 0, "end");
    input.focus(); input.setSelectionRange(input.value.length, input.value.length); input.dispatchEvent(new Event("input"));
  }
  if (input) {
    const list = $("#room-assignments");
    list.addEventListener("click", e => { const li = e.target.closest("li"); if (li && !e.target.closest("button") && !String(getSelection())) ask(li); });
    list.addEventListener("keydown", e => { if ((e.key === "Enter" || e.key === " ") && e.target.matches("li")) { e.preventDefault(); ask(e.target); } });
    askable();
  }
  /* which model each member uses, and the right-click menu that changes it */
  const EFFORTS = { none: t("不思考"), minimal: t("最低"), low: t("低"), medium: t("中"), high: t("高"), xhigh: t("很高"), max: t("最高"), ultra: t("极高") };
  let people = [], host = null, options = null, loading = null;
  const dialog = document.querySelector("#mr-dialog");
  let peers = [];
  // what a card in the chat needs from this page
  const cardRoom = {
    editable: !!dialog && dialog.dataset.edit === "all" && root.dataset.closed === "0",
    options: () => options, people: () => peers, modelName: m => modelName(m), effortName: x => EFFORTS[x] || x, avatar,
    openModel: key => openModel?.(key),
    canCollect: !!dialog && dialog.dataset.edit === "all",
    collect: work => post(api + "/collect", { work }).then(r => { say(""); return r; }).catch(error => { say(error.message); return null; }),
    change: (turn, op, data) => post(api + "/roster", { turn, op, ...data }).then(() => { say(""); active = true; return refresh(); }).catch(error => say(error.message)),
  };
  let openModel = null, latestCards = [];
  function drawCards(cards) {
    latestCards = cards || latestCards;
    for (const c of latestCards) {
      const old = log.querySelector('[data-card="' + c.id + '"]');
      const sig = JSON.stringify([c.roster, c.failed]), ready = String(!!options) + peers.length;
      if (!old || old.dataset.sig === sig && old.dataset.ready === ready) continue;
      const fresh = window.pmMeetingCard(c.id, c, cardRoom); fresh.dataset.ready = ready; old.replaceWith(fresh);
    }
  }
  if (cardRoom.editable) fetch("/api/meetings/people").then(r => r.json()).then(rows => {
    peers = rows; drawCards();
  }).catch(() => {});
  const loadModels = () => loading ||= fetch("/api/meetings/models").then(r => { if (!r.ok) throw new Error(t("模型列表加载失败。")); return r.json(); })
    .then(rows => { options = rows; showModels(); drawCards(); return rows; }).catch(error => { loading = null; throw error; });
  const modelName = m => (options?.find(o => o.key === m.model)?.label || (m.model === "main" ? t("主模型") : m.model.split("|").pop()))
    + (m.effort ? " · " + (EFFORTS[m.effort] || m.effort) : "");
  function showModels() {
    const rows = root.querySelectorAll("#room-assignments li");
    if (host && rows[0]) rows[0].querySelector(".mr-model").textContent = modelName(host);
    for (const li of rows) { const m = people.find(p => p.key === li.dataset.key); if (m) li.querySelector(".mr-model").textContent = modelName(m); }
  }
  if (dialog) {
    loadModels().catch(() => {});
    const part = name => dialog.querySelector("[data-part=" + name + "]"), model = dialog.querySelector("[name=model]"), effort = dialog.querySelector("[name=effort]");
    const state = dialog.querySelector(".mr-dialog-state"), save = dialog.querySelector("[data-save]");
    let who = null, what = "", face = 0;
    const efforts = chosen => {
      const list = options?.find(o => o.key === model.value)?.efforts || [];
      effort.replaceChildren(new Option(t("默认强度"), ""), ...list.map(x => new Option(EFFORTS[x] || x, x)));
      effort.value = list.includes(chosen) ? chosen : ""; effort.disabled = !list.length;
    };
    model.onchange = () => efforts("");
    const change = body => post(api + "/member", body).then(refresh);
    dialog.querySelector("[data-cancel]").onclick = () => dialog.close();
    dialog.querySelector("form").onsubmit = async e => {
      e.preventDefault();
      save.disabled = true;
      try { await change({ action: what, key: who.key, ...(what === "model" ? { model: model.value, effort: effort.value } : { face }) }); dialog.close(); }
      catch (error) { state.textContent = error.message; } finally { save.disabled = false; }
    };
    async function open(person, kind) {
      who = person; what = kind; state.textContent = "";
      dialog.querySelector("h3").textContent = person.name + " · " + (kind === "model" ? t("更换模型") : t("换个头像"));
      part("model").hidden = kind !== "model"; part("face").hidden = kind !== "face";
      if (kind === "face") {
        face = person.face;
        part("face").replaceChildren(...Array.from({ length: Number(dialog.dataset.faces) }, (_, i) => {
          const b = el("button"); b.type = "button"; b.setAttribute("role", "radio"); b.setAttribute("aria-label", t("头像") + " " + (i + 1));
          b.setAttribute("aria-checked", String(i + 1 === face)); b.append(avatar(i + 1));
          b.onclick = () => { face = i + 1; for (const x of part("face").children) x.setAttribute("aria-checked", String(x === b)); };
          return b;
        }));
      }
      save.disabled = kind === "model"; dialog.showModal();
      if (kind !== "model") return;
      if (!options) state.textContent = t("正在加载可用模型…");
      try {
        await loadModels(); state.textContent = "";
        model.replaceChildren(...options.map(o => new Option(o.label, o.key))); model.value = person.model;
        if (model.selectedIndex < 0) model.selectedIndex = 0;
        efforts(person.effort); save.disabled = !options.length;
      } catch (error) { state.textContent = error.message; }
    }
    const all = dialog.dataset.edit === "all";
    openModel = key => { const person = key ? people.find(p => p.key === key) : host && { key: "", name: t("AI 主持"), ...host }; if (person) open(person, "model"); };
    $("#room-assignments").addEventListener("click", e => { const b = e.target.closest(".mr-model"); if (b && all) openModel(b.closest("li").dataset.key || ""); });
    function offer(x, y, person) {
      const items = [{ label: person.name + (person.model ? " · " + modelName(person) : "") }], li = [...root.querySelectorAll("#room-assignments li")].find(l => l.dataset.who === person.name);
      if (input && li) items.push({ text: person.key ? t("直接问这位成员") : t("直接问 AI 主持"), run: () => ask(li) });
      if (person.task) items.push({ text: t("查看分工…"), run: duties });
      if (all) items.push({ text: t("更换模型…"), run: () => open(person, "model") }, ...window.pmExcludeModel(person.model, () => { loading = null; loadModels().catch(() => {}); refresh(); }));
      if (person.key) items.push({ text: t("换个头像…"), run: () => open(person, "face") });
      if (all && person.key && people.length > 1) items.push("-", { text: t("移出会议"), danger: true, run: async () => {
        if (!await window.pmConfirm(t("把这位成员移出会议？已有的发言会保留。"))) return;
        change({ action: "remove", key: person.key }).catch(error => say(error.message));
      } });
      window.pmMenu(x, y, items);
    }
    root.addEventListener("contextmenu", e => {
      const li = e.target.closest("#room-assignments li"), row = e.target.closest(".mr-ava")?.closest(".mr-msg");
      const name = li ? li.dataset.who : row?.dataset.who;
      const person = people.find(p => p.name === name) || (host && (li ? !li.dataset.key : row?.classList.contains("host")) ? { key: "", name: t("AI 主持"), ...host } : null);
      if (!person) return;
      e.preventDefault(); e.stopPropagation(); offer(e.clientX, e.clientY, person);
    });
  }
  // everybody's full task: too long for the list beside the chat
  function duties() {
    const box = el("dialog", "modal-box mr-dialog mr-duties"), close = el("button", "ghost-btn", t("关闭")), foot = el("div", "modal-actions");
    close.type = "button"; close.onclick = () => box.close(); foot.append(close);
    box.append(el("h3", "", t("每位成员的分工")), ...people.map(m => { const d = el("section"); d.append(el("strong", "", m.name), el("p", "", m.task)); return d; }), foot);
    box.onclose = () => box.remove(); document.body.append(box); box.showModal();
  }
  if ($("#mr-duties")) $("#mr-duties").onclick = duties;
  for (const text of log.querySelectorAll(".mr-msg .mr-text.md")) window.pmKeep.dress(text);
  for (const tag of log.querySelectorAll("script.mr-op")) operation(tag.parentElement, JSON.parse(tag.textContent));
  function setActive(on) {
    active = on;
    const go = $("[data-talk=nudge]"), stop = $("[data-talk=pause]");
    if (go) go.classList.toggle("off", on || !members.length);
    $("[data-talk=apart]")?.classList.toggle("off", on || members.length < 2);
    for (const b of root.querySelectorAll("[data-talk=carry]")) b.disabled = on;
    if (stop) stop.hidden = !on;
  }
  function modelButton() {
    const b = el(cardRoom.editable ? "button" : "em", "mr-model");
    if (cardRoom.editable) { b.type = "button"; b.title = t("点一下更换模型"); }
    return b;
  }
  function showMembers(rows, pairs) {
    members = pairs.map(([key, name]) => ({ key, name }));
    $("#attendees").textContent = members.map(m => m.name).join("、");
    $("#mr-count").textContent = members.length ? t("{n} 位成员").replace("{n}", members.length) : t("还没有确认成员");
    const list = $("#room-assignments"), sig = JSON.stringify(rows || []);
    if (!rows || list.dataset.sig === sig) return;
    list.dataset.sig = sig; people = rows;
    // a new face also changes what this member said before
    for (const m of rows) for (const row of log.querySelectorAll(".mr-msg.them")) if (row.dataset.who === m.name) { const img = row.querySelector(".mr-ava img"), next = avatar(m.face).firstChild; if (img.src !== next.src) img.src = next.src; }
    $("#mr-roll").textContent = rows.length;
    list.replaceChildren(list.firstElementChild, ...rows.map(m => {
      const li = el("li"), face = avatar(m.face), text = el("div");
      li.dataset.key = m.key; li.dataset.who = m.name;
      text.append(el("strong", "", m.name), el("small", "mr-state"), el("p", "", m.about), modelButton());
      li.append(face, text); return li;
    }));
    askable(); showModels();
    const pick = $("#speaker");
    if (pick) { const was = pick.value; pick.replaceChildren(...members.map(m => new Option(m.name, m.key))); if (members.some(m => m.key === was)) pick.value = was; }
  }
  function showBranches(rows) {
    const tree = $("#meeting-branches"), sig = JSON.stringify(rows || []);
    if (!tree || !rows || tree.dataset.version === sig) return;
    tree.dataset.version = sig;
    tree.replaceChildren(...rows.map(child => {
      const p = el("p"), a = el("a", "", child.title);
      a.href = "/meetings/" + child.id; p.style.paddingLeft = (child.depth - 1) * 12 + "px";
      p.append(a, " · " + t(child.closed ? "已结束" : "进行中")); return p;
    }));
  }

  let cursor = 0;  // from 0 once, to collect the earlier versions of the minutes
  async function refresh() {
    if (busy) return;
    busy = true;
    try {
      const response = await fetch(api + "/updates?after=" + cursor);
      if (!response.ok) return;
      const data = await response.json();
      if (data.closed && root.dataset.closed === "0" && !$("#summary-editor").open && !input?.value.trim()) { location.reload(); return; }
      for (const turn of data.turns) {
        cursor = turn.id;
        const fresh = turn.id > after;
        if (fresh) after = turn.id;
        if (turn.kind === "summary") { minutes(turn, fresh); continue; }
        if (!fresh) continue;
        const row = message(turn);
        // the finished message takes the place of the one being written, without a second entrance
        const writing = live.querySelector(".mr-msg");
        if (writing && writing.dataset.who === turn.speaker) live.replaceChildren(); else if (turn.look !== "me") row.classList.add("pm-enter");
        log.append(row); arrange(row); if (turn.sheet) freshSheets(); linkSources(row.querySelector(".mr-text"));
        const listed = root.querySelector(".mr-chat.on small");
        if (listed && turn.look !== "sys") listed.textContent = (turn.look === "me" ? "" : turn.speaker + "：") + row.querySelector(".mr-text").textContent.replace(/\s+/g, " ").trim().slice(0, 60);
      }
      drawCards(data.cards);
      if (data.host) host = data.host;
      showMembers(data.assignments, data.members); showModels(); showBranches(data.branches);
      setActive(data.active); drawNow(data.now); markSpeaking(data.now);
      if (data.processing || status.dataset.phone) { say(t(data.processing || "")); status.dataset.phone = data.processing ? "1" : ""; }
      follow.grew();
    } finally { busy = false; }
  }
  function loop() {
    clearTimeout(timer);
    timer = setTimeout(async () => { if (!document.hidden) await refresh().catch(() => {}); loop(); }, active ? 700 : 3000);
  }
  follow.bottom();
  refresh().catch(() => {}).finally(() => { follow.grew(); loop(); });
  document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh().catch(() => {}); });

  /* ---------------------------------------------------------------- writing */
  async function act(action, body = {}) {
    await post(api + "/turn", { action, after, ...body });
    say(""); active = action !== "pause";
    await refresh(); loop();
  }
  const grow = () => { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight + 2, 180) + "px"; };
  const draftKey = "pm-meeting-say:" + root.dataset.id;
  const pics = $("#mr-attach") ? window.pmMeetingPictures($("#mr-tray"), input, root, $("#mr-attach")) : null;
  if (form) {
    try { input.value = sessionStorage.getItem(draftKey) || ""; } catch (e) { /* private mode */ }
    grow();
    form.addEventListener("submit", async e => {
      e.preventDefault();
      const typed = input.value.trim(), text = (quote ? "> " + quote + "\n\n" : "") + typed;
      if (!typed && !pics?.list.length || send.disabled) return;
      send.disabled = true; menu.hidden = true;
      const images = pics?.take() || [];
      try {
        await post(api + "/turn", { action: "say", text, after, images });
        if (input.value.trim() === typed) { input.value = ""; grow(); }
        setQuote("");
        try { sessionStorage.removeItem(draftKey); } catch (_) { /* private mode */ }
        say(""); follow.bottom(); active = true;
        await refresh(); follow.bottom(); loop();
      } catch (error) { say(error.message); if (images.length) pics.put(images); }
      finally { send.disabled = false; input.focus(); }
    });
    input.addEventListener("input", () => { grow(); suggest(); try { sessionStorage.setItem(draftKey, input.value); } catch (e) { /* private mode */ } });
    input.addEventListener("keydown", e => {
      if (e.isComposing || e.keyCode === 229) return;
      if (!menu.hidden) {
        const rows = [...menu.children], i = rows.findIndex(r => r.classList.contains("on"));
        if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); rows[i].classList.remove("on"); rows[(i + (e.key === "ArrowDown" ? 1 : rows.length - 1)) % rows.length].classList.add("on"); return; }
        if (e.key === "Enter" || e.key === "Tab") { e.preventDefault(); rows[i].click(); return; }
        if (e.key === "Escape") { e.preventDefault(); menu.hidden = true; return; }
      }
      if (e.key !== "Enter") return;
      let mode = "enter"; try { mode = localStorage.getItem("pm_chat_enter") || "enter"; } catch (_) { /* default */ }
      const cmd = e.metaKey || e.ctrlKey;
      if (cmd || mode !== "cmd" && !e.shiftKey && !e.altKey) { e.preventDefault(); form.requestSubmit(); }
    });
  }
  /* a passage of an answer: ask about it, or have somebody else argue against it */
  let quote = "";
  function setQuote(text) {
    quote = text; const box = $("#mr-quote");
    box.hidden = !text; box.querySelector("span").textContent = text;
  }
  if (input) {
    $("#mr-quote button").onclick = () => setQuote("");
    const bar = el("div", "mr-ask-bar"); bar.hidden = true; bar.setAttribute("role", "toolbar"); root.append(bar);
    let picked = null;
    const use = (lead, kept) => {
      setQuote(picked.who + "：" + picked.text); if (!input.value.trim() || !kept) input.value = lead + input.value;
      bar.hidden = true; getSelection().removeAllRanges(); grow(); input.focus(); input.setSelectionRange(input.value.length, input.value.length);
    };
    for (const [label, run] of [[t("追问"), () => use("@" + picked.who + " ")], [t("请别人反驳"), () => use(t("请换一位成员反驳这句话，并说明依据。"))]]) {
      const b = el("button", "", label); b.type = "button"; b.onmousedown = e => e.preventDefault(); b.onclick = run; bar.append(b);
    }
    const show = () => {
      const sel = getSelection(), row = sel.rangeCount && !sel.isCollapsed && (sel.anchorNode.parentElement)?.closest(".mr-msg:is(.them,.host)");
      const inside = row && log.contains(row) && row.contains(sel.focusNode) && sel.anchorNode.parentElement.closest(".mr-text");
      const text = inside ? String(sel).replace(/\s+/g, " ").trim() : "";
      if (text.length < 2) { bar.hidden = true; return; }
      picked = { who: row.dataset.who, text: text.length > 500 ? text.slice(0, 500) + "…" : text };
      bar.hidden = false;
      const at = sel.getRangeAt(0).getBoundingClientRect();
      bar.style.left = Math.max(8, Math.min(innerWidth - bar.offsetWidth - 8, at.left + at.width / 2 - bar.offsetWidth / 2)) + "px";
      bar.style.top = Math.max(8, at.top - bar.offsetHeight - 8) + "px";
    };
    log.addEventListener("mouseup", () => setTimeout(show));
    log.addEventListener("keyup", show);
    document.addEventListener("mousedown", e => { if (!bar.contains(e.target)) bar.hidden = true; });
    $("#mr-scroll").addEventListener("scroll", () => { bar.hidden = true; });
  }
  // "@" offers the host and the members
  const menu = $("#mr-at");
  function suggest() {
    const upto = input.value.slice(0, input.selectionStart), hit = /@([^\s@]*)$/.exec(upto);
    const rows = hit ? [{ name: "AI 主持", hint: t("亲自回答") }, ...members, { name: t("所有人") }].filter(m => m.name.toLowerCase().includes(hit[1].toLowerCase())) : [];
    menu.hidden = !rows.length;
    menu.replaceChildren(...rows.map((m, i) => {
      const b = el("button", i ? "" : "on", m.name); b.type = "button"; b.setAttribute("role", "option"); if (m.hint) b.append(el("small", "", " · " + m.hint));
      b.onmousedown = e => e.preventDefault();
      b.onclick = () => {
        const start = upto.length - hit[0].length, name = "@" + m.name + " ";
        input.setRangeText(name, start, input.selectionStart, "end"); menu.hidden = true; input.focus(); grow();
      };
      return b;
    }));
  }
  input?.addEventListener("blur", () => setTimeout(() => { if (menu) menu.hidden = true; }, 150));

  for (const btn of root.querySelectorAll("[data-talk]")) btn.addEventListener("click", async () => {
    const action = btn.dataset.talk;
    if (action === "conclude" && !await window.pmConfirm(t("让主持写好会议纪要并结束会议？全部发言会保留。"))) return;
    btn.disabled = true;
    try { await act(action); if (action === "carry") follow.bottom(); } catch (error) { say(error.message); } finally { btn.disabled = action === "carry" && active; }
  });

  /* ---------------------------------------------------------------- a meeting run by a phone */
  for (const btn of root.querySelectorAll("[data-op]")) btn.addEventListener("click", async () => {
    const action = btn.dataset.op;
    if (action === "close" && !await window.pmConfirm(t("结束本次会议并保留全部发言？"))) return;
    btn.disabled = true;
    try {
      const r = await post(api + "/turn", { action, key: $("#speaker").value, after });
      if (r.closed) { location.reload(); return; }
      if (r.queued) say(t("等待承办手机打开会议室处理"));
      await refresh();
    } catch (error) { say(error.message); } finally { btn.disabled = false; }
  });

  /* ---------------------------------------------------------------- info panel */
  const info = $("#mr-info"), infoBtn = $("#mr-info-btn");
  window.pmMeetingInfo = on => {
    info.hidden = !on; infoBtn.setAttribute("aria-expanded", String(on));
    try { localStorage.setItem("pm_meeting_info", on ? "1" : "0"); } catch (e) { /* private mode */ }
  };
  infoBtn.onclick = () => window.pmMeetingInfo(info.hidden);
  $("#mr-info-close").onclick = () => window.pmMeetingInfo(false);
  try { if (localStorage.getItem("pm_meeting_info") !== "0" && innerWidth > (document.body.classList.contains("mr-standalone") ? 900 : 1080)) window.pmMeetingInfo(true); } catch (e) { /* closed */ }
})();
