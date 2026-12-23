// Members invited into a paper's own conversation (paper_talk.py): who is here, the list to confirm,
// who is writing. chat.js owns the conversation box and hands over what belongs to the members.
(() => {
  const t = window.t || (s => s);
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined) n.textContent = text; return n; };
  const button = (text, run, cls) => { const b = el("button", cls || "mr-chip", text); b.type = "button"; b.onclick = run; return b; };
  const EFFORTS = { none: t("不思考"), minimal: t("最低"), low: t("低"), medium: t("中"), high: t("高"), xhigh: t("很高"), max: t("最高"), ultra: t("极高") };
  let options = null, people = [], loading = null;  // the same for every paper
  const loadChoices = () => loading ||= Promise.all(["models", "people"].map(x => fetch("/api/meetings/" + x).then(r => { if (!r.ok) throw new Error(); return r.json(); })))
    .then(([m, p]) => { options = m; people = p; }).catch(() => { loading = null; });
  const avatar = n => { const face = el("span", "mr-ava"), img = el("img"); face.setAttribute("aria-hidden", "true"); img.alt = ""; img.src = "/static/avatars/" + String(n || 1).padStart(2, "0") + ".svg"; face.append(img); return face; };
  const modelName = m => (options?.find(o => o.key === m.model)?.label || (m.model === "main" ? t("主模型") : m.model.split("|").pop())) + (m.effort ? " · " + (EFFORTS[m.effort] || m.effort) : "");

  // ui: { box, url, log, input, post(body), say, choice() -> {model, effort}, quote(), clearQuote(), bubble(m), started(), changed(on), follower, putBack(text, quote) }
  window.pmPaperGroup = ui => {
    const bar = ui.box.querySelector("[data-chat-people]");
    if (!bar || document.body.classList.contains("remote-touch")) return null;
    let state = { active: false, members: [], waiting: false, now: null }, last = 0, timer = 0, reading = false, again = false, epoch = 0;
    const live = el("div", "chat-live");
    bar.hidden = false;

    const room = {
      editable: true, canCollect: true, canDecline: true, goText: t("请他们来"), title: t("请谁一起看"), options: () => options, people: () => people, modelName, effortName: x => EFFORTS[x] || x, avatar,
      hint: t("也可以直接打字调整，例如「再加一位做统计的」。确认前没有人发言。"),
      openModel: key => { const m = state.members.find(x => x.key === key); if (m) pickModel(m); else ui.say(t("在上面选择模型，再点重试")); },
      change: (card, op, data) => act("card", { card, op, ...data }),
      collect: async work => { const r = await ui.post({ action: "collect", work }); if (!r.ok) { ui.say(r.message || t("没有成功，请再试一次")); return null; } return r; },
    };

    async function act(action, body = {}) {
      const r = await ui.post({ action, ...body });
      if (!r.ok) { ui.say(r.message || t("没有成功，请再试一次")); return null; }
      await refresh();
      return r;
    }

    /* ------------------------------------------------ who is here */
    function pickModel(m) {
      const box = el("dialog", "modal-box mr-dialog"), model = el("select"), effort = el("select"), foot = el("div", "modal-actions"), save = el("button", "", t("保存"));
      const levels = chosen => {
        const list = options?.find(o => o.key === model.value)?.efforts || [];
        effort.replaceChildren(new Option(t("默认强度"), ""), ...list.map(x => new Option(EFFORTS[x] || x, x)));
        effort.value = list.includes(chosen) ? chosen : ""; effort.disabled = !list.length;
      };
      const label = (text, node) => { const l = el("label", "", text); l.append(node); return l; };
      loadChoices().then(() => { model.replaceChildren(...(options || []).map(o => new Option(o.label, o.key))); model.value = m.model; levels(m.effort); });
      model.onchange = () => levels("");
      save.type = "button"; save.onclick = async () => { save.disabled = true; if (await act("member", { op: "model", key: m.key, model: model.value, effort: effort.value })) box.close(); else save.disabled = false; };
      foot.append(button(t("取消"), () => box.close(), "ghost-btn"), save);
      box.append(el("h3", "", m.name + " · " + t("更换模型")), label(t("模型"), model), label(t("推理强度"), effort), foot);
      box.onclose = () => box.remove(); document.body.append(box); box.showModal();
    }
    function ask(m) {
      const name = "@" + m.name + " ";
      if (!ui.input.value.includes(name.trim())) ui.input.setRangeText(name, 0, 0, "end");
      ui.input.focus(); ui.input.setSelectionRange(ui.input.value.length, ui.input.value.length); ui.input.dispatchEvent(new Event("input"));
    }
    async function offer(e, m) {
      e.preventDefault(); e.stopPropagation();
      const at = e.currentTarget.getBoundingClientRect();
      await loadChoices();
      window.pmMenu(e.clientX || at.left, e.clientY || at.bottom, [{ label: m.name + " · " + modelName(m) }, { text: t("直接问这位成员"), run: () => ask(m) },
        { text: t("更换模型…"), run: () => pickModel(m) },
        ...window.pmExcludeModel(m.model, () => { loading = null; loadChoices().then(refresh); }), "-", { text: t("请他离开"), danger: true, run: () => act("member", { op: "remove", key: m.key }) }]);
    }
    async function more(e) {
      const at = e.currentTarget.getBoundingClientRect();
      await loadChoices();
      const free = people.filter(p => !state.members.some(m => m.key === p.key));
      window.pmMenu(at.left, at.bottom, [{ label: t("再请一位") }, ...free.map(p => ({ text: p.name, run: () => act("add", { key: p.key }) })),
        "-", { text: t("让 AI 推荐人选"), run: () => begin("invite") }, { text: t("都请离开"), danger: true, run: () => act("member", { op: "remove" }) }]);
    }
    // the two ways to start; what is in the input goes along as the question
    async function begin(action) {
      if (state.active) { ui.say(t("请等这一轮说完，或先点「停止」。")); return; }
      if (!ui.readyToAsk()) return;
      const text = ui.input.value.trim(), q = ui.quote();
      for (const b of bar.querySelectorAll("button")) b.disabled = true;
      loadChoices();
      const r = await act(action, { text: text || (action === "deep" ? t("深读这篇论文") : ""), quote: q?.text || "", page: q?.page || null, ...ui.choice() });
      if (r) { ui.input.value = ""; ui.clearQuote(); ui.follower.bottom(); }
      for (const b of bar.querySelectorAll("button")) b.disabled = false;
    }
    async function toMeeting() {
      if (!ui.log.querySelector(".chat-msg")) { ui.say(t("还没有讨论内容")); return; }
      if (!await window.pmDialog(t("转成会议？\n\n这段对话会复制到会议室，在那里继续讨论、加资料和写纪要。这里的对话原样保留。"), { okText: t("转成会议") })) return;
      const r = await act("meeting");
      if (r) openMeeting(r.url);
    }
    function openMeeting(url) {
      const api = window.pywebview?.api;
      if (api?.open_meetings) api.open_meetings(url + "?win=1"); else location.href = url;
    }
    function drawBar() {
      const sig = JSON.stringify(state.members);
      if (bar.dataset.sig === sig) return;
      bar.dataset.sig = sig; bar.replaceChildren();
      if (state.members.length) {
        for (const m of state.members) {
          const b = button("", e => offer(e, m), "chat-person"); b.append(avatar(m.face), el("span", "", m.name));
          b.oncontextmenu = e => offer(e, m); b.title = m.task ? m.task.slice(0, 200) : m.name; b.dataset.who = m.name; bar.append(b);
        }
        const plus = button("＋", more, "chat-person add"); plus.title = t("再请一位"); plus.setAttribute("aria-label", plus.title); bar.append(plus);
      } else {
        const invite = button(t("请人一起看"), () => begin("invite")); invite.dataset.groupInvite = "";
        invite.title = t("请几位 AI 成员加入这段对话：先列出人选和模型，你同意后才开始。输入框里写了问题就一起带上");
        bar.append(invite);
      }
      const deep = button(t("深读这篇"), () => begin("deep")); deep.dataset.groupDeep = "";
      deep.title = t("几位成员分头读设计、结论和局限，对照你的文献库，最后写成一份带页码的报告，留在这段对话里");
      const meet = button(t("转成会议"), toMeeting, "chat-tomeeting"); meet.title = t("把这段对话带到会议室继续，可以加资料、写纪要");
      bar.append(deep, el("span", "grow"), meet);
    }

    /* ------------------------------------------------ messages */
    function dress(node, m) {
      node.dataset.id = m.id || "";
      const based = window.pmMeetingSources(m, room);
      if (m.role === "event") {
        node.className = "chat-msg event";
        node.innerHTML = m.html ? `<div class="md">${m.html}</div>` : "";
        if (!m.html && m.content) node.append(el("span", "chat-note", m.content));
        if (m.roster || m.failed) node.append(window.pmMeetingCard(m.id, m, room));
        if (m.meeting) node.append(button(t("打开会议"), () => openMeeting("/meetings/" + m.meeting)));
      } else if (m.speaker) {
        node.classList.add("member");
        node.style.setProperty("--hue", m.hue || 0);
        const who = el("div", "chat-who"); who.append(avatar(m.face), el("b", "", m.speaker), el("small", "", m.model || ""));
        node.querySelector(".chat-meta")?.remove(); node.prepend(who);
      }
      if (based) node.append(based);
      last = Math.max(last, m.id || 0);
      return node;
    }
    function drawCards(cards) {
      for (const c of cards || []) {
        const old = ui.log.querySelector(`[data-card="${c.id}"]`);
        const ready = String(!!options) + people.length;
        if (!old || old.dataset.sig === JSON.stringify([c.roster, c.failed]) && old.dataset.ready === ready) continue;
        const fresh = window.pmMeetingCard(c.id, c, room); fresh.dataset.ready = ready; old.replaceWith(fresh);
      }
      if ((cards || []).some(c => c.roster?.status === "pending") && !options) loadChoices().then(() => options && drawCards(cards));
    }
    function drawNow(now) {
      if (!now) { live.remove(); return; }
      if (live.parentNode !== ui.log || live.nextSibling) ui.log.append(live);
      if (live.dataset.since !== now.since + now.who) {
        live.dataset.since = now.since + now.who; live.className = "chat-live chat-msg assistant" + (now.member ? " member" : ""); live.style.setProperty("--hue", now.hue || 0);
        const who = el("div", "chat-who"); if (now.member) who.append(avatar(now.face), el("b", "", now.who)); who.append(el("small"));
        const dots = el("span", "chat-dots"); dots.append(el("i"), el("i"), el("i"));
        live.replaceChildren(who, el("div", "md"), dots);
      }
      const proposing = !state.members.length;
      live.querySelector("small").textContent = now.looking ? window.pmMeetingLooking(now.looking) : now.drawing ? t("正在画图…") : now.html ? "" : now.member || now.answering ? t("正在思考…")
        : proposing ? t("正在想请谁来看…") : t("正在判断接下来谁来回应…");
      window.pmPatchHtml(live.querySelector(".md"), now.html || "");
    }
    function show(next) {
      const was = state.active; state = { active: next.active, members: next.members || [], waiting: next.waiting, now: next.now };
      drawBar();
      for (const b of bar.querySelectorAll(".chat-person")) b.classList.toggle("speaking", state.now?.who === b.dataset.who && !!state.now?.member);
      drawNow(state.active ? state.now : null);
      if (was !== state.active) ui.changed(state.active);
      clearTimeout(timer);
      if (state.active && ui.box.isConnected) timer = setTimeout(refresh, 700);
    }
    async function refresh() {
      if (reading) { again = true; return; }
      reading = true; clearTimeout(timer);
      const mine = epoch;
      try {
        do {
          again = false;
          const j = await fetch(`${ui.url}?after=${last}`, { cache: "no-store" }).then(r => r.json()).catch(() => null);
          if (mine !== epoch) return;  // the conversation was ended or reloaded meanwhile
          if (!j?.ok) { if (state.active) timer = setTimeout(refresh, 2000); return; }
          if (j.messages.length) { live.remove(); ui.started(); }
          for (const m of j.messages) {
            const sent = m.role === "user" && m.turn && ui.log.querySelector(`.chat-msg[data-turn="${CSS.escape(m.turn)}"]`);
            if (sent) { sent.dataset.id = m.id; sent.dataset.at = m.at || ""; last = Math.max(last, m.id); continue; }
            if (ui.log.querySelector(`.chat-msg[data-id="${m.id}"]`)) { last = Math.max(last, m.id); continue; }
            ui.bubble(m);
          }
          drawCards(j.cards);
          show(j);
          ui.follower.grew();
        } while (again);
      } finally { reading = false; }
    }

    return {
      // questions go to the members when somebody is here, or a list still waits for a yes
      on: () => state.members.length > 0 || state.waiting || state.active,
      active: () => state.active,
      dress, refresh, begin,
      load(j) { last = 0; for (const m of j.messages) last = Math.max(last, m.id || 0); show(j.group || { active: false, members: [], waiting: false }); if (ui.log.querySelector(".mr-roster")) refresh(); },
      seen(id) { last = Math.max(last, id || 0); },
      reset() { epoch += 1; show({ active: false, members: [], waiting: false, now: null }); },
      async send(text, q, turn) {
        const r = await ui.post({ action: "say", text, quote: q?.text || "", page: q?.page || null, turn, ...ui.choice() });
        if (r.ok) await refresh();
        return r;
      },
      async stop() {
        const r = await ui.post({ action: "stop" });
        if (r.ok && r.back) {  // nobody had answered: the question returns to the input
          live.remove(); [...ui.log.querySelectorAll(".chat-msg.user")].pop()?.remove();
          ui.putBack(r.back.text, r.back.quote ? { text: r.back.quote, page: r.back.page } : null);
        }
        await refresh();
        return r;
      },
    };
  };
})();
