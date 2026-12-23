// The paper and page drawers share a composer and retain their own conversation histories.
// "ChatGPT 订阅 · gpt-6.2-sol 约 20 次 · DeepSeek … 约 6 次（$0.01）": subscriptions use quota, paid models money
window.pmSquadCost = j => {
  const t = s => (window.t ? window.t(s) : s);
  const rows = (j.by_model || []).map(r => r.billing === "subscription"
    ? t("{m} 约 {n} 次").replace("{m}", r.label).replace("{n}", r.calls)
    : t("{m} 约 {n} 次（${usd}）").replace("{m}", r.label).replace("{n}", r.calls).replace("{usd}", r.usd.toFixed(3)));
  return t("预计") + "：" + rows.join(" · ") + (j.usd > 0 ? " · " + t("合计约 ${usd}").replace("{usd}", j.usd.toFixed(3)) : "");
};
// Live squad progress, shared by the run page and the chat drawer's progress card. The server sends
// its clock ("now") so the timers count from the server's start times whatever the local clock says.
window.pmSquadLive = (() => {
  const t = s => (window.t ? window.t(s) : s);
  const esc = s => String(s == null ? "" : s).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const BUSY = { plan: "正在拆分任务…", review: "正在检查大家的结果…", think: "正在思考下一步…", write: "正在写报告…", wait: "被限流，稍后自动重试…" };
  const clock = sec => { sec = Math.max(0, Math.floor(sec)); const m = Math.floor(sec / 60), s = sec % 60;
    return m >= 60 ? `${Math.floor(m / 60)}:${String(m % 60).padStart(2, "0")}:${String(s).padStart(2, "0")}` : `${m}:${String(s).padStart(2, "0")}`; };
  let skew = 0;  // server clock minus local clock, ms
  const sync = now => { if (now) skew = Date.parse(now) - Date.now(); };
  const since = iso => (Date.now() + skew - Date.parse(iso)) / 1000;
  // <span data-sq-since="iso"> shows the time since then, ticking every second. The markup itself does
  // not change as time passes, so callers can skip redrawing when nothing else changed; call tick() after drawing.
  const timer = iso => iso ? `<span class="sq-timer" data-sq-since="${esc(iso)}"></span>` : "";
  const tick = () => document.querySelectorAll("[data-sq-since]").forEach(el => { el.textContent = clock(since(el.dataset.sqSince)); });
  setInterval(tick, 1000);
  // what a task is doing right now: waiting on its model (with a timer) or running its tools
  const state = tk => {
    if (tk.status !== "running") return "";
    const step = tk.max_steps ? " · " + t("第 {n}/{m} 步").replace("{n}", Math.min(tk.steps + 1, tk.max_steps)).replace("{m}", tk.max_steps) : "";
    return tk.busy_since
      ? `<span class="sq-busy"><i class="sq-dots"></i>${esc(t(BUSY[tk.busy] || BUSY.think))} ${timer(tk.busy_since)}${tk.model ? ` · <span class="muted">${esc(tk.model)}</span>` : ""}${step}</span>`
      : `<span class="sq-busy sq-tools">${esc(t("正在查资料…"))}${step}</span>`;
  };
  const lead = (run, label) => run.lead_since
    ? `<span class="sq-busy"><i class="sq-dots"></i><b>${esc(label)}</b> · ${esc(t(BUSY[run.lead_busy] || BUSY.plan))} ${timer(run.lead_since)}${run.lead_model ? ` · <span class="muted">${esc(run.lead_model)}</span>` : ""}</span>` : "";
  // 0–100: finished tasks count fully, running ones by the steps they have taken
  const percent = (run, tasks) => {
    if (run.status === "done") return 100;
    const live = tasks.filter(x => x.status !== "cancelled");
    if (!live.length) return run.lead_since ? 4 : 0;
    const part = live.reduce((a, x) => a + (["done", "error"].includes(x.status) ? 1
      : x.status === "running" ? 0.9 * Math.min(1, (x.steps + (x.busy_since ? 0.5 : 0)) / Math.max(1, x.max_steps || 6)) : 0), 0);
    return Math.max(4, Math.min(97, Math.round(100 * part / live.length)));
  };
  const summary = (run, tasks) => {
    const live = tasks.filter(x => x.status !== "cancelled"), done = live.filter(x => ["done", "error"].includes(x.status)).length;
    const active = ["queued", "running", "stopping"].includes(run.status);
    const parts = [];
    if (live.length) parts.push(t("已完成 {n}/{m} 个任务").replace("{n}", done).replace("{m}", live.length));
    if (active && run.started_at) parts.push(t("已用") + " " + timer(run.started_at));
    return parts.join(" · ");
  };
  const bar = (run, tasks) => `<div class="sq-progress${["queued", "running", "stopping"].includes(run.status) ? " sq-active" : ""}"><i style="width:${percent(run, tasks)}%"></i></div>`;
  return { sync, timer, tick, state, lead, bar, summary, clock };
})();
(() => {
  const csrf = document.body.dataset.csrf;
  const t = s => (window.t ? window.t(s) : s);
  const say = m => (window.pmToast ? window.pmToast(m) : alert(m));
  const post = (url, body) => fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ csrf, ...body }) })
    .then(r => r.json()).catch(() => ({ ok: false, message: t("网络错误") }));
  const esc = s => String(s || "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const MODEL_PREF = "pm_chat_model";
  const figureLabel = f => t("附图：{figure}").replace("{figure}", f.label) + ` · p.${f.page}`;
  const figureTag = f => f ? `<div class="chat-figure">${esc(figureLabel(f))}</div>` : "";

  function init(panel) {
    const box = panel.querySelector("[data-chat]");
    if (!box || box.dataset.ready) return;
    box.dataset.ready = "1";
    const pid = box.dataset.chat, isPage = "chatPage" in box.dataset;
    const key = location.pathname;
    const notesEl = document.querySelector("[data-kb-notes]"), rel = notesEl ? notesEl.dataset.kbNotes : "";
    const base = isPage ? "/api/page-chat" : `/api/paper/${pid}/chat`;
    const pageText = () => {
      const main = document.getElementById("main_content"); if (!main) return "";
      const c = main.cloneNode(true);
      c.querySelectorAll("script, style, .notice, textarea, select, .pm-toolbar").forEach(n => n.remove());
      return (c.innerText || c.textContent || "").replace(/\n{3,}/g, "\n\n").slice(0, 40000);
    };
    const extra = () => (isPage ? { key, title: document.title.replace(/ - Taionis Papers$/, ""), page_text: pageText(), rel } : {});
    const log = box.querySelector("[data-chat-log]"), sel = box.querySelector("[data-chat-model]");
    const effSel = box.querySelector("[data-chat-effort]");
    let models = [];
    const EFFORT_NAMES = { none: t("不思考"), minimal: t("最低"), low: t("低"), medium: t("中"), high: t("高"), xhigh: t("很高"), max: t("最高"), ultra: t("极高") };
    function fillEfforts(want) {
      const m = models.find(x => x.key === sel.value) || {};
      const list = m.efforts || [];
      // a model without adjustable effort says so, instead of the control silently disappearing
      effSel.disabled = !list.length;
      effSel.hidden = false;
      if (!list.length) { effSel.innerHTML = `<option value="">${esc(t("推理强度不可调"))}</option>`; return; }
      effSel.innerHTML = `<option value="">${esc(t("默认强度"))}${m.effort ? " (" + esc(EFFORT_NAMES[m.effort] || m.effort) + ")" : ""}</option>`
        + list.map(e => `<option value="${esc(e)}">${esc(EFFORT_NAMES[e] ? `${EFFORT_NAMES[e]} · ${e}` : e)}</option>`).join("");
      effSel.value = list.includes(want) ? want : "";
    }
    const effort = () => (effSel.disabled ? "" : effSel.value);
    const input = box.querySelector("[data-chat-text]"), sendBtn = box.querySelector("[data-chat-send]");
    const quoteBox = box.querySelector("[data-chat-quote]"), quoteText = box.querySelector("[data-chat-quote-text]");
    const sumBox = box.querySelector("[data-chat-summary]"), sumText = box.querySelector("[data-chat-summary-text]");
    const figureNote = box.querySelector("[data-chat-figure]");
    const privacy = box.querySelector(".chat-privacy"), paperPrivacy = privacy.title;
    const drafts = new Map();
    const draftKey = f => f ? `${f.id}:${f.revision}` : "";
    let quote = null, figure = null, loaded = false, loading, count = 0;
    if (isPage) {
      const pv = box.querySelector(".chat-privacy");
      if (pv) pv.title = t("当前页面的文字（必要时加上文献库概况）会发给所选模型的服务商；费用计入费用页。");
    }

    const busy = on => { box.classList.toggle("chat-busy", on); sendBtn.disabled = on; };
    // A question waiting for its answer: the send button stops it, the input stays free to type in.
    let pending = null;
    const sendLabel = sendBtn.querySelector("span");
    const setPending = p => {
      pending = p;
      box.classList.toggle("chat-pending", !!p);
      sendBtn.classList.toggle("stop", !!p);
      if (sendLabel) sendLabel.textContent = p ? t("停止") : t("发送");
      sendBtn.title = p ? t("停止这次回答，问题回到输入框里，可以改了再发") : t("发送");
    };
    const keyOnly = () => (isPage ? { key } : {});
    function chatUrl(part) {
      const query = new URLSearchParams(keyOnly());
      if (part) query.set("part", part);
      return isPage || part ? base + "?" + query : base;
    }
    const newTurn = () => (window.crypto && crypto.randomUUID ? crypto.randomUUID() : Date.now().toString(36) + Math.random().toString(36).slice(2, 10));
    const putBack = (text, q) => {
      if (!input.value.trim()) { input.value = text; setQuote(q && q.text ? q : null); }
      input.focus(); input.setSelectionRange(input.value.length, input.value.length);
    };
    const refreshCount = () => {
      count = log.querySelectorAll(".chat-msg.assistant").length;
      if (!log.querySelector(".chat-msg")) empty();
    };
    function stopPending() {
      const p = pending; if (!p) return;
      if (p.group) { group.stop().then(refreshCount); return; }
      setPending(null);
      p.ctl.abort();
      post(`${base}/stop`, { turn: p.turn, ...keyOnly() });  // drops the answer when it arrives (or takes it out again)
      p.wait.remove(); p.u.remove();
      refreshCount();
      putBack(p.text, p.quote);
    }
    // follows the answer until the reader scrolls up; the button above the input goes back to the end
    const latest = document.createElement("button");
    latest.type = "button"; latest.className = "follow-pill"; latest.hidden = true; latest.textContent = "↓ " + t("最新");
    box.querySelector(".chat-compose").append(latest);
    const follower = window.pmFollow(box, latest);
    const scroll = follower.bottom;

    // The answer arrives as JSON lines: {html} = the text so far, {done} = the saved exchange.
    async function readAnswer(res, onPart) {
      if (!res.body || !(res.headers.get("content-type") || "").includes("ndjson")) return res.json();
      const reader = res.body.getReader(), decoder = new TextDecoder();
      let rest = "";
      for (;;) {
        const { value, done } = await reader.read();
        rest += done ? decoder.decode() : decoder.decode(value, { stream: true });
        const lines = rest.split("\n"); rest = done ? "" : lines.pop();
        const parts = lines.filter(Boolean).map(l => JSON.parse(l));
        const end = parts.find(p => p.done);
        if (end) return end.done;
        if (parts.length) onPart(parts[parts.length - 1]);  // only the newest text matters
        if (done) throw new Error("incomplete answer");
      }
    }
    // Before the first words: how long the model has been reading and thinking
    function thinking(wait) {
      const began = Date.now();
      wait.innerHTML = `<span class="chat-dots"><i></i><i></i><i></i></span> <span class="muted small" data-chat-wait></span>`;
      const show = () => { const el = wait.querySelector("[data-chat-wait]"); if (el) el.textContent = t("正在阅读和思考… {n} 秒").replace("{n}", Math.round((Date.now() - began) / 1000)); };
      const timer = setInterval(() => { if (wait.isConnected && wait.querySelector("[data-chat-wait]")) show(); else clearInterval(timer); }, 1000);
    }
    function drawPart(wait, part) {
      if (!part.html && !part.drawing) return;
      let md = wait.querySelector(".md");
      if (!md) { wait.innerHTML = `<div class="md"></div><div class="chat-writing muted small"><span class="chat-dots"><i></i><i></i><i></i></span> <span></span></div>`; md = wait.querySelector(".md"); }
      window.pmPatchHtml(md, part.html);
      wait.querySelector(".chat-writing > span:last-child").textContent = part.drawing ? t("正在画图…") : "";
      follower.grew();
    }

    function bubble(m) {
      const el = document.createElement("div");
      el.className = "chat-msg " + m.role;
      if (m.id) el.dataset.id = m.id;
      if (m.role === "event" && group) { log.appendChild(group.dress(el, m)); return el; }
      if (m.role === "squad") {
        el.className = "chat-msg assistant chat-squad-card";
        el.dataset.run = m.run_id;
        el.innerHTML = `<div class="muted small">${esc(t("智能体小队"))} · …</div>`;
        log.appendChild(el); count += 1; watchSquad(el);
        return el;
      }
      if (m.role === "user") {
        if (m.at) el.dataset.at = m.at;
        if (m.turn) el.dataset.turn = m.turn;
        el.innerHTML = (m.squad_to ? "" : `<button type="button" class="chat-edit" data-chat-edit title="${esc(t("修改这条问题再发：它和之后的对话会撤回"))}">${esc(t("编辑"))}</button>`)
          + figureTag(m.figure) + (m.squad_to ? `<div class="chat-squad-tag small">${esc(t("交给小队"))}</div>` : "") + (m.quote ?`<blockquote class="chat-q">${m.page ? `<a href="#" class="chat-page" data-page="${+m.page}">p.${+m.page}</a> ` : ""}${esc(m.quote)}</blockquote>` : "")
          + `<div>${esc(m.content).replace(/\n/g, "<br>")}</div>`;
      } else if (m.role === "assistant") {
        el.innerHTML = `<div class="md">${m.html}</div><div class="chat-meta muted small">${esc(m.model || "")}</div>`;
        if (m.assistant && window.pmAssistant) {
          el.classList.add("chat-operator");
          const meta = el.querySelector(".chat-meta");
          if (m.open) meta.before(window.pmAssistant.openLink(m.open));
          if (m.sheet) meta.before(window.pmAssistant.sheet(m.sheet));
        }
        if (group) group.dress(el, m);
        window.pmKeep.dress(el, isPage ? 0 : pid);
      } else {
        el.innerHTML = `<div class="err-text small">${esc(m.content)}</div>`;
      }
      log.appendChild(el); count += m.role === "assistant" ? 1 : 0;
      return el;
    }
    function empty() {
      if (isPage) {
        log.innerHTML = `<div class="chat-empty muted small"><p>${t("问问这个页面：比如这个学科的主要分歧在哪、这些证据能不能支持某个结论、下一步该读什么……")}</p>`
          + `<p>${t("模型会读当前页面的内容（页面文字少时再加上文献库的学科和论文概况）。讨论完可以总结写进这个页面的「我的笔记」；没有笔记区的页面会存成一条随笔。")}</p></div>`;
        return;
      }
      log.innerHTML = `<div class="chat-empty muted small"><p>${t("一边读一边问：这篇的设计为什么这样、某个结果怎么理解、和你库里别的论文有什么不同……")}</p>`
        + `<p>${t("回答会尽量标出页码，点页码会跳到 PDF 对应位置。讨论完点「结束讨论，总结到笔记」，你看过、改过之后才会写进笔记。")}</p></div>`;
    }

    let modelsLoading = null, modelsLoadedAt = 0, savedChoice = null;
    function fillModels(rows, model, wantEffort) {
      const keys = rows.filter(m => m.ready).map(m => m.key);
      const pref = localStorage.getItem(MODEL_PREF);
      sel.innerHTML = rows.map(m => `<option value="${esc(m.key)}" ${m.ready ? "" : "disabled"}>${esc(m.label)}${m.ready ? "" : " — " + esc(t("未配置"))}</option>`).join("");
      sel.value = keys.includes(model) ? model : keys.includes(pref) ? pref : (keys[0] || "main");
      models = rows;
      fillEfforts(wantEffort);
      modelsLoadedAt = Date.now();
    }
    function refreshModels() {
      if (modelsLoading) return modelsLoading;
      // Reopening a drawer must recover from an earlier unavailable catalog,
      // without replacing messages, drafts, attachments or an in-flight reply.
      const selected = models.find(m => m.key === sel.value);
      const retryAfter = selected?.efforts?.length ? 30000 : 3000;
      if (Date.now() - modelsLoadedAt < retryAfter) return Promise.resolve(true);
      if (!modelsLoadedAt) {
        sel.replaceChildren(new Option(t("正在读取模型列表…"), ""));
        sel.disabled = true;
      }
      modelsLoading = fetch(chatUrl("models"), { cache: "no-store" })
        .then(r => r.json()).then(j => {
          if (!j?.ok || !Array.isArray(j.models) || !j.models.length) return false;
          // Use the transcript's selection only on the first successful load.
          // Later refreshes must preserve changes made during the request.
          fillModels(j.models, savedChoice?.model ?? sel.value, savedChoice?.effort ?? effSel.value);
          savedChoice = null;
          return true;
        }).catch(() => false).finally(() => {
          modelsLoading = null;
          sel.disabled = false;
          if (!modelsLoadedAt) sel.replaceChildren(new Option(t("重新加载模型"), ""));
        });
      return modelsLoading;
    }
    function readyToAsk() {
      if (modelsLoadedAt) return true;
      // Keep the draft and require an explicit send. An empty selection would
      // otherwise silently send the question to the default provider.
      if (loaded) refreshModels();
      say(t("正在读取模型列表…"));
      return false;
    }
    function load() {
      if (loaded) return refreshModels();
      if (!loading) loading = readChat().finally(() => { loading = null; });
      return loading;
    }
    async function readChat() {
      const j = await fetch(chatUrl("history")).then(r => r.json()).catch(() => null);
      if (!j || !j.ok) { log.textContent = t("读取对话失败"); return false; }
      savedChoice = { model: j.model, effort: j.effort || localStorage.getItem(MODEL_PREF + "_effort") || "" };
      log.innerHTML = ""; count = 0;
      if (!j.messages.length) empty(); else j.messages.filter(m => group || m.role !== "event").forEach(bubble);
      group?.load(j);
      showArchive(j.archive || []);
      scroll();
      loaded = true;
      refreshModels();
      return true;
    }
    sel.addEventListener("change", () => { try { localStorage.setItem(MODEL_PREF, sel.value); } catch (e) { /* private mode */ } fillEfforts(effSel.value); });
    sel.addEventListener("focus", () => { if (loaded) refreshModels(); });
    effSel.addEventListener("change", () => { try { localStorage.setItem(MODEL_PREF + "_effort", effSel.value); } catch (e) { /* private mode */ } });

    async function send(forced = false) {
      const attachment = figure, text = input.value.trim(), selectedQuote = quote;
      if (!text && !quote && !attachment) return;
      if (!loaded && !(await load())) return;
      // The command palette opens the drawer and submits in the same event.
      // Preserve that explicit action only while the original input is visible.
      if (forced && !modelsLoadedAt && !(await refreshModels())) { say(t("模型列表加载失败。")); return; }
      if (forced && (!box.isConnected || box.closest("[hidden]"))) return;
      if (attachment !== figure || selectedQuote !== quote || text !== input.value.trim() || box.classList.contains("chat-busy")) return;
      if (!readyToAsk()) return;
      if (group?.active() && !attachment) { if (text || quote) askGroup(text); return; }  // cut in while the members talk
      if (pending) return;
      if (squadOn()) { squadAsk(text); return; }
      if (!attachment && !quote && window.pmAssistant && (forced || window.pmAssistant.looksLikeCommand(text) && !text.includes("@"))) {
        if (await operate(text, forced)) return;
      }
      if (group?.on() && !attachment) { askGroup(text); return; }
      if (!count && log.querySelector(".chat-empty")) log.innerHTML = "";
      const question = text || (attachment ? t("请解释这张图。") : t("请解释这段。"));
      const u = bubble({ role: "user", content: question, figure: attachment, quote: quote && quote.text, page: quote && quote.page });
      const wait = document.createElement("div"); wait.className = "chat-msg assistant pending"; thinking(wait);
      log.appendChild(wait); scroll();
      const turn = newTurn();
      const body = { text: attachment ? question : text, model: sel.value, quote: quote ? quote.text : "", page: quote ? quote.page : null, effort: effort(), turn, stream: true, ...extra() };
      if (attachment) { body.figure_id = attachment.id; body.figure_revision = attachment.revision; }
      const me = { turn, ctl: new AbortController(), u, wait, text, quote: body.quote ? { text: body.quote, page: body.page } : null };
      input.value = ""; setQuote(null); setPending(me);
      const j = await fetch(base, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ csrf, ...body }),
                                    signal: me.ctl.signal })
        .then(r => readAnswer(r, part => { if (pending === me) drawPart(wait, part); })).catch(e => (e && e.name === "AbortError" ? { ok: false, stopped: true } : { ok: false, message: t("网络错误") }));
      if (pending !== me) return;  // stopped by the reader: the text is already back in the input
      setPending(null); wait.remove();
      if (j.stopped) return;
      if (!j.ok) {
        u.remove();
        const savedQuote = body.quote ? { text: body.quote, page: body.page } : null;
        if (draftKey(attachment) === draftKey(figure) && !input.value) { input.value = text; setQuote(savedQuote); }
        else if (!drafts.get(draftKey(attachment))?.text) drafts.set(draftKey(attachment), { text, quote: savedQuote });
        bubble({ role: "error", content: j.message || t("发送失败") }); follower.grew(); return;
      }
      if (j.user) { if (j.user.at) u.dataset.at = j.user.at; if (j.user.turn) u.dataset.turn = j.user.turn; if (j.user.id) u.dataset.id = j.user.id; }
      const r = bubble(j.reply);
      if (group && DEEP.test(text)) {
        const tip = document.createElement("div");
        tip.className = "chat-squad-hint small";
        tip.innerHTML = esc(t("这个问题适合多几双眼睛：")) + ` <button type="button" class="link">${esc(t("请人一起看"))}</button>`;
        tip.querySelector("button").addEventListener("click", () => { group.begin("invite"); tip.remove(); });
        r.appendChild(tip);
      }
      if (squadBtn && !squadBtn.hidden && BIG.test(text)) {
        const tip = document.createElement("div");
        tip.className = "chat-squad-hint small";
        tip.innerHTML = esc(t("这个问题适合交给智能体小队：几名成员分头查库、精读、挑错，再写成带出处的报告。"))
          + ` <button type="button" class="link">${esc(t("交给小队试试"))}</button>`;
        tip.querySelector("button").addEventListener("click", () => { setSquad(true); input.value = text; squadAsk(text); tip.remove(); });
        r.appendChild(tip);
      }
      follower.grew();
    }

    // ---- members who were invited into a paper's conversation (paper-group.js)
    async function askGroup(text) {
      const q = quote, turn = newTurn(), shown = text || t("请解释这段。");
      ui_started();
      const u = bubble({ role: "user", content: shown, quote: q && q.text, page: q && q.page, turn });
      input.value = ""; setQuote(null); scroll();
      const r = await group.send(shown, q, turn);
      if (!r.ok) { u.remove(); putBack(text, q); bubble({ role: "error", content: r.message || t("发送失败") }); follower.grew(); }
    }
    function ui_started() { log.querySelector(".chat-empty")?.remove(); }
    const group = isPage || !window.pmPaperGroup ? null : window.pmPaperGroup({
      box, log, input, say, follower, bubble, putBack, url: `${base}/group`, started: ui_started,
      post: body => post(`${base}/group`, body), choice: () => ({ model: sel.value, effort: effort() }), readyToAsk,
      quote: () => quote, clearQuote: () => setQuote(null),
      changed: on => { if (on) setPending({ group: true }); else if (pending?.group) setPending(null); sendFace(); },
    });
    // while members talk the button stops them, and sends as soon as something is written
    const sendFace = () => {
      if (!pending?.group) return;
      const typed = !!input.value.trim();
      sendBtn.classList.toggle("stop", !typed); sendLabel.textContent = typed ? t("发送") : t("停止");
      sendBtn.title = typed ? t("发送") : t("停止这一轮发言");
    };
    input.addEventListener("input", sendFace);

    // ---- the AI that operates PaperMap: an instruction becomes look-ups, a navigation and/or an operation sheet
    async function operate(text, forced) {
      if (!count && log.querySelector(".chat-empty")) log.innerHTML = "";
      const u = bubble({ role: "user", content: text });
      const wait = document.createElement("div"); wait.className = "chat-msg assistant pending";
      wait.innerHTML = `<span class="chat-dots"><i></i><i></i><i></i></span> <span class="muted small">${esc(t("正在查找并拟操作单…"))}</span>`;
      log.appendChild(wait); scroll();
      input.value = ""; busy(true);
      const A = window.pmAssistant;
      const j = await A.post("/api/assistant", {
        text, force: forced, store: isPage ? "page" : "paper", key, paper_id: isPage ? A.currentPaper() : pid,
        path: location.pathname + location.search, title: document.title.replace(/ - Taionis Papers$/, ""),
        selected: A.selected(), list_c: new URLSearchParams(location.search).get("c") || "",
        model: sel.value, effort: effort(), turn: newTurn() });
      busy(false); wait.remove();
      if (j.ok && j.question) { u.remove(); input.value = text; return false; }  // a question: the normal chat answers it
      if (!j.ok) { u.remove(); input.value = text; bubble({ role: "error", content: j.message || t("发送失败") }); scroll(); return true; }
      if (j.user?.at) u.dataset.at = j.user.at;
      if (j.user?.id) u.dataset.id = j.user.id;
      bubble(j.reply); follower.grew();
      if (j.navigate && j.reply.open) A.go(j.reply.open, isPage);
      return true;
    }
    box._pmOperate = text => { input.value = text; send(true); };
    const savedBox = box.querySelector("[data-chat-saved]");
    async function loadSaved() {
      if (!savedBox) return;
      const j = await fetch("/api/assistant/saved").then(r => r.json()).catch(() => null);
      const rows = j?.saved || [];
      savedBox.hidden = !rows.length;
      savedBox.innerHTML = rows.map(r => `<button type="button" class="chip small" data-saved-text="${esc(r.text)}" title="${esc(r.text)}">⚡ ${esc(r.label)}</button>`).join("");
    }
    savedBox?.addEventListener("click", e => { const b = e.target.closest("[data-saved-text]"); if (b) box._pmOperate(b.dataset.savedText); });
    document.addEventListener("pm:assistant-done", loadSaved);
    loadSaved();

    // ---- agent squad from the page drawer: preview with cost, confirm, then a live card in the log
    const squadUrl = "/api/page-chat/squad";
    const DEEP = /精读|站得住|可信|局限|方法.*(对|靠谱)|设计.*(合理|问题)|和我.*库|robust|limitation|critique/i;
    const BIG = /比较|对比|综述|梳理|核对|汇总|系统地|所有|哪些研究|哪些论文|compare|review|systematic|which (studies|papers)|all (studies|papers)/i;
    const squadBtn = box.querySelector("[data-chat-squad]"), sqBar = box.querySelector("[data-chat-squad-confirm]");
    const sqPlan = box.querySelector("[data-chat-squad-plan]"), sqCap = box.querySelector("[data-chat-squad-cap]");
    const sqPick = box.querySelector("[data-chat-squad-pick]"), sqTeam = box.querySelector("[data-chat-squad-team]");
    // which squad the researcher picked last time ("" = let PaperMap pick a built-in one for this page)
    const teamChoice = () => { try { return localStorage.getItem("pm_chat_squad_team") || ""; } catch (e) { return ""; } };
    let sqPending = "";
    const squadOn = () => !!squadBtn && !squadBtn.hidden && squadBtn.getAttribute("aria-pressed") === "true";
    function setSquad(on) {
      if (!squadBtn) return;
      squadBtn.setAttribute("aria-pressed", String(on));
      box.classList.toggle("squad-mode", on);
      try { localStorage.setItem("pm_chat_squad", on ? "1" : "0"); } catch (e) { /* private mode */ }
      if (!on) { sqBar.hidden = true; sqPending = ""; }
      hint();
    }
    const squadBody = (text, more) => ({ text, search: location.search, team_id: teamChoice(), ...extra(), ...more });
    async function squadAsk(text) {
      busy(true);
      const j = await post(squadUrl, squadBody(text, { confirm: false }));
      busy(false);
      if (!j.ok) { say(j.message || t("发送失败")); return; }
      if (j.followed) {  // a squad is working here: this goes to its lead
        input.value = "";
        if (!count && log.querySelector(".chat-empty")) log.innerHTML = "";
        bubble({ role: "user", content: text, squad_to: j.followed }); scroll();
        say(t("已转给队长，它会在下一轮处理"));
        return;
      }
      sqPending = text;
      if (sqPick) {
        sqPick.hidden = !(j.teams || []).length;
        sqTeam.innerHTML = `<option value="">${esc(t("自动：{name}").replace("{name}", j.auto_label || j.label))}</option>`
          + (j.teams || []).map(x => `<option value="${+x.id}">${esc(x.name)} · ${esc(t("{n} 位成员").replace("{n}", x.n))}</option>`).join("");
        sqTeam.value = j.team_id ? String(j.team_id) : "";
      }
      const scope = j.questions.length ? `${esc(t("研究问题"))}：${j.questions.map(esc).join("；")}`
        : j.field ? `${esc(t("学科"))}：${esc(j.field)}` : j.scope ? `${esc(t("范围"))}：${esc(j.scope)}` : "";
      const cost = window.pmSquadCost(j);
      const simple = text.length < 24 && !BIG.test(text);
      sqPlan.innerHTML = (simple ? `<div class="chat-squad-simple">${esc(t("这个问题可能普通回答就够了，不一定需要小队。"))}</div>` : "")
        + `<b>${esc(j.label)}</b> · ${j.members.map(esc).join(" · ")}<br>${esc(j.description)}`
        + (scope ? `<br>${scope}` : "") + `<br><span class="muted">${esc(cost)}</span>`;
      if (j.cap_usd !== undefined) sqCap.value = j.cap_usd;
      sqBar.hidden = false; scroll();
    }
    const MARK = { queued: "○", running: "◔", done: "●", error: "✕", cancelled: "–" };
    async function watchSquad(el) {
      const j = await fetch(`/api/squads/${el.dataset.run}/brief`).then(r => r.json()).catch(() => null);
      if (!el.isConnected) return;
      if (!j || !j.ok) { el.innerHTML = `<div class="muted small">${esc(t("小队记录已不存在"))}</div>`; return; }
      const active = ["queued", "running", "stopping"].includes(j.status);
      const live = window.pmSquadLive;
      live.sync(j.now);
      const tasks = j.tasks.map(x => `<li class="sq-t-${esc(x.status)}"><span>${MARK[x.status] || "·"}</span> <b>${esc(x.member)}</b> ${esc(x.title)}`
        + (x.status === "running" ? `<div class="chat-squad-live">${live.state(x)}${x.thought ? `<div class="sq-thought">${esc(x.thought)}</div>` : ""}</div>` : "")
        + `</li>`).join("");
      const money = `$${j.spent_usd.toFixed(3)}` + (j.cap_usd > 0 ? ` / $${j.cap_usd.toFixed(2)}` : "");
      let html = `<div class="chat-squad-head small"><b>✦ ${esc(t("智能体小队"))}</b> · ${esc(j.template_label)}`
        + ` <span class="chip sq-${esc(j.status)}">${esc(j.status_label)}</span> <span class="muted">${money}</span></div>`;
      if (j.message) html += `<div class="muted small">${esc(j.message)}</div>`;
      // the report replaces the progress view: fade it in the first time it shows up while watching
      if (j.result_html) html += `<div class="md${el.dataset.watched && !el.dataset.done ? " pm-swap" : ""}">${j.result_html}</div>`;
      else {
        if (active) html += live.bar(j, j.tasks) + `<div class="muted small">${live.summary(j, j.tasks)}</div>`;
        const leadLine = live.lead(j, j.lead_label);
        if (leadLine) html += `<div class="small chat-squad-live">${leadLine}</div>`;
        html += tasks ? `<ul class="chat-squad-tasks small">${tasks}</ul>` : leadLine ? "" : `<div class="muted small">${esc(t("队长正在拆分任务…"))}</div>`;
      }
      html += `<div class="chat-squad-foot small"><a href="/squad/${+j.id}">${esc(t("打开任务板"))}</a>`;
      if (j.pending) html += ` · <a href="/squad/${+j.id}#proposals"><b>${esc(t("有 {n} 条提议等你确认。").replace("{n}", j.pending))}</b></a>`;
      if (active) html += ` · <span class="muted">${esc(t("在这里继续输入，会转给队长"))}</span>`;
      el.innerHTML = html + "</div>";
      el.dataset.watched = "1";
      if (j.result_html) el.dataset.done = "1";
      live.tick();
      if (active) setTimeout(() => watchSquad(el), 2500);
    }
    sendBtn.addEventListener("click", () => (pending && !(pending.group && input.value.trim()) ? stopPending() : send()));
    // edit a question already sent: it (and what follows) is taken back, its text returns to the input
    log.addEventListener("click", async e => {
      const b = e.target.closest("[data-chat-edit]"); if (!b) return;
      const el = b.closest(".chat-msg.user"); if (!el || box.classList.contains("chat-busy")) return;
      if (pending && pending.u === el) { stopPending(); return; }
      if (pending?.group) await group.stop();
      else if (pending) return;
      if (!el.isConnected) return;  // it was the one being answered: its text is back in the input
      const after = []; for (let n = el.nextElementSibling; n; n = n.nextElementSibling) if (n.classList.contains("chat-msg")) after.push(n);
      if (after.length > 1) {
        const msg = t("修改这条问题？") + "\n\n" + t("它之后的 {n} 条消息也会撤回。").replace("{n}", after.length);
        if (!(window.pmDialog ? await window.pmDialog(msg, { okText: t("撤回并编辑") }) : confirm(msg))) return;
      }
      const j = await post(`${base}/retract`, { at: el.dataset.at || "", turn: el.dataset.turn || "", ...keyOnly() });
      if (!j.ok) { say(j.message || t("没有成功，请再试一次")); return; }
      after.forEach(n => n.remove()); el.remove();
      // anything else in the log after it (hints, errors) goes too
      refreshCount();
      input.value = "";
      putBack(j.text, j.quote ? { text: j.quote, page: j.page } : null);
    });
    // Enter to send (Shift+Enter = new line) or ⌘/Ctrl+Enter to send; never while an input method is composing
    const enterSel = box.querySelector("[data-chat-enter]");
    const enterMode = () => { try { return localStorage.getItem("pm_chat_enter") || "enter"; } catch (e) { return "enter"; } };
    const hint = () => {
      const cmd = enterMode() === "cmd";
      if (figure) { input.placeholder = t("想问这张图的哪个部分？"); return; }
      if (box.classList.contains("squad-mode")) {
        input.placeholder = t("把一个大问题交给小队，例如：比较这些研究对成纤维细胞作用的结论");
        return;
      }
      input.placeholder = isPage ? t(cmd ? "问问这个页面的内容…… ⌘↩ 发送" : "问问这个页面的内容…… ↩ 发送，⇧↩ 换行")
                                 : t("输入问题，或选中卡片、原文、译文后点「问 AI」。") + " " + t(cmd ? "⌘↩ 发送" : "↩ 发送，⇧↩ 换行");
    };
    if (enterSel) {
      enterSel.value = enterMode();
      enterSel.addEventListener("change", () => {
        try { localStorage.setItem("pm_chat_enter", enterSel.value); } catch (e) { /* private mode */ }
        document.querySelectorAll("[data-chat-enter]").forEach(s => { s.value = enterSel.value; }); hint();
      });
    }
    hint();
    if (squadBtn && !document.body.classList.contains("remote-touch")) {
      squadBtn.hidden = false;
      squadBtn.addEventListener("click", () => setSquad(!squadOn()));
      let saved = false;
      try { saved = localStorage.getItem("pm_chat_squad") === "1"; } catch (e) { /* private mode */ }
      if (saved) setSquad(true);
      box.querySelector("[data-chat-squad-cancel]").addEventListener("click", () => { sqBar.hidden = true; sqPending = ""; });
      if (sqTeam) sqTeam.addEventListener("change", () => {
        try { localStorage.setItem("pm_chat_squad_team", sqTeam.value); } catch (e) { /* private mode */ }
        if (sqPending) squadAsk(sqPending);
      });
      box.querySelector("[data-chat-squad-go]").addEventListener("click", async () => {
        const text = sqPending || input.value.trim();
        if (!text || box.classList.contains("chat-busy")) return;
        busy(true);
        const j = await post(squadUrl, squadBody(text, { confirm: true, cap_usd: sqCap.value }));
        busy(false);
        if (!j.ok) { say(j.message || t("发送失败")); return; }
        sqBar.hidden = true; sqPending = ""; input.value = "";
        if (!count && log.querySelector(".chat-empty")) log.innerHTML = "";
        bubble({ role: "user", content: text, squad_to: j.id });
        bubble({ role: "squad", run_id: j.id }); scroll();
      });
    }
    input.addEventListener("keydown", e => {
      if (e.key !== "Enter" || e.isComposing || e.keyCode === 229) return;
      const cmd = e.metaKey || e.ctrlKey;
      if (enterMode() === "cmd" ? cmd : (!e.shiftKey && !e.altKey && !cmd) || cmd) {
        e.preventDefault();
        if (pending && !pending.group) { say(t("上一个问题还在回答；可以先点「停止」再发，也可以接着写，等它答完再发")); return; }
        send();
      }
    });

    function setQuote(q) {
      quote = q && q.text ? { text: q.text.slice(0, 4000), page: q.page || null } : null;
      quoteBox.hidden = !quote;
      if (quote) quoteText.textContent = (quote.page ? `p.${quote.page} · ` : "") + quote.text;
    }
    box.querySelector("[data-chat-quote-x]").addEventListener("click", () => setQuote(null));

    box.querySelector("[data-chat-new]").addEventListener("click", async () => {
      if (!count) return;
      const j = await post(`${base}/clear`, extra());
      if (j.ok) { group?.reset(); log.innerHTML = ""; count = 0; empty(); sumBox.hidden = true; reloadArchive(); say(t("已开始新对话，原对话在「以前的讨论」里")); }
    });

    // earlier (ended) discussions, kept as they were
    const histBtn = box.querySelector("[data-chat-history]"), arch = box.querySelector("[data-chat-archive]");
    function showArchive(list) {
      histBtn.hidden = !list.length;
      box.querySelector("[data-chat-history-n]").textContent = list.length || "";
      arch.innerHTML = list.map(a => `<details class="chat-old"><summary><b>${esc(a.ended_at.slice(0, 16).replace("T", " "))}</b> · ${esc(a.first)} <span class="muted">（${a.n} ${esc(t("个问题"))}）</span></summary>`
        + (a.summary_html ? `<div class="chat-old-sum md">${a.summary_html}</div>` : "")
        + a.messages.filter(m => m.role !== "event").map(m => m.role === "user" ? `<div class="chat-msg user">${figureTag(m.figure)}<div>${esc(m.content).replace(/\n/g, "<br>")}</div></div>`
                                                : `<div class="chat-msg assistant">${m.speaker ? `<div class="chat-who"><b>${esc(m.speaker)}</b></div>` : ""}<div class="md">${m.html}</div></div>`).join("") + "</details>").join("");
    }
    async function reloadArchive() {
      const j = await fetch(chatUrl("archive")).then(r => r.json()).catch(() => null);
      if (j && j.ok) showArchive(j.archive || []);
    }
    histBtn.addEventListener("click", () => { arch.hidden = !arch.hidden; });

    box.querySelector("[data-chat-end]").addEventListener("click", async () => {
      if (!count) { say(t("还没有讨论内容")); return; }
      if (!readyToAsk()) return;
      const btn = box.querySelector("[data-chat-end]"); btn.disabled = true; btn.textContent = t("正在总结并结束…");
      const j = await post(`${base}/summary`, { model: sel.value, effort: effort(), ...extra() });
      btn.disabled = false; btn.textContent = t("结束讨论");
      if (!j.ok) { say(j.message || t("总结失败")); return; }
      // the discussion has ended: start empty, show the summary to confirm
      group?.reset();
      log.innerHTML = ""; count = 0; empty(); reloadArchive();
      sumText.value = j.text; sumBox.hidden = false; sumText.focus(); sumBox.scrollIntoView({ block: "start" });
    });
    box.querySelector("[data-chat-summary-cancel]").addEventListener("click", () => { sumBox.hidden = true; });
    box.querySelector("[data-chat-write]").addEventListener("click", async () => {
      const j = await post(`${base}/notes`, { ...extra(), text: sumText.value });
      if (!j.ok) { say(j.message || t("写入失败")); return; }
      sumBox.hidden = true;
      // keep the notes tab in step with the file we just appended to
      const owner = box.closest(".panel") || panel;
      // the summary is a new card in "My notes": reload the panel's notes (a note being written stays)
      if (owner && owner._pmNotes && window.pmOpenPaper) window.pmOpenPaper(owner.dataset.paper, false);
      if (isPage && j.where === "jot") { say(t("已存成一条随笔（侧边栏「随笔」里可以看到）")); return; }
      if (isPage && j.where && !rel) { say(t("已保存到") + " knowledge/" + j.where); return; }
      say(t("已写入「我的笔记」"));
      if (isPage && rel) { try { sessionStorage.setItem("pm_ai_open", "1"); } catch (e) { /* */ } location.reload(); }
    });

    // [p.N] citations jump the PDF next to the panel
    box.addEventListener("click", e => {
      const a = e.target.closest(".chat-page"); if (!a) return;
      e.preventDefault();
      if (figure) { location.href = `/reader/${pid}?page=${+a.dataset.page}`; return; }
      goto(box.closest(".panel") || panel, +a.dataset.page);
    });

    box._pmFigure = f => {
      const next = f ? { id: Number(f.id), revision: f.revision, label: f.label, page: Number(f.page) + 1 } : null;
      if (draftKey(next) === draftKey(figure)) return;
      const key = draftKey(figure);
      if (input.value || quote) drafts.set(key, { text: input.value, quote });
      else drafts.delete(key);
      figure = next;
      const draft = drafts.get(draftKey(figure));
      input.value = draft?.text || ""; setQuote(draft?.quote);
      figureNote.hidden = !figure;
      figureNote.textContent = figure ? figureLabel(figure) : "";
      privacy.title = figure ? t("提问时会把当前图片、图注和已有讲解，连同论文正文、卡片和笔记发给所选模型。") : paperPrivacy;
      hint();
    };
    box._pmAsk = q => { setQuote(q); input.focus({ preventScroll: true }); };
    box._pmLoad = load;
    if (!box.closest("[hidden]")) load();
  }

  function goto(panel, page) {
    const frame = panel.querySelector(".pdf-col iframe");
    if (!frame || !page) return;
    if (panel.classList.contains("pdf-hidden")) { const b = panel.querySelector('[data-action="toggle-pdf"]'); if (b) b.click(); }
    const w = frame.contentWindow;
    if (w && w.pmGotoPage) w.pmGotoPage(page - 1);
    else frame.src = `${(frame.dataset.src || "").split("&page=")[0]}&page=${page}`;
  }

  function showPaperChat(panel, on, focus = true) {
    const drawer = panel.querySelector("[data-paper-chat-drawer]");
    const toggle = panel.querySelector('[data-action="toggle-chat"]');
    if (!drawer || !toggle) return false;
    if (drawer.hidden === on) panel.dispatchEvent(new Event("pm:chat-layout"));
    drawer.hidden = !on;
    toggle.setAttribute("aria-expanded", String(on));
    if (on) {
      init(panel);
      drawer.querySelector("[data-chat]")?._pmLoad();
      if (focus) drawer.querySelector("[data-chat-text]")?.focus({ preventScroll: true });
    } else if (focus) toggle.focus({ preventScroll: true });
    return true;
  }

  document.addEventListener("click", e => {
    const button = e.target.closest('[data-action="toggle-chat"], [data-action="close-chat"]');
    if (!button) return;
    const panel = button.closest(".panel");
    const drawer = panel.querySelector("[data-paper-chat-drawer]");
    showPaperChat(panel, button.dataset.action === "toggle-chat" && drawer.hidden);
  });

  // Both the comparison view and its embedded PDF quote into this paper's conversation.
  window.pmChatAsk = (paperId, text, page) => {
    const panel = document.querySelector(".panel[data-paper]");
    if (!panel || panel.dataset.paper !== String(paperId) || !showPaperChat(panel, true)) return false;
    panel.querySelector("[data-chat]")._pmAsk({ text, page });
    return true;
  };

  // Use the actual paper chat when available so questions, drafts and in-flight
  // replies stay in one place. The gallery mounts the same composer for its paper.
  const figureHost = document.getElementById("lb_chat");
  const galleryBoxes = new Map();
  let mounted = null;
  window.pmFigureChat = f => {
    if (!figureHost) return;
    if (mounted && (!f || mounted.box.dataset.chat !== String(f.paper_id))) {
      mounted.box._pmFigure(null);
      if (mounted.home) mounted.home.append(mounted.box);
      else mounted.box.remove();
      mounted = null;
    }
    if (!f) return;
    if (!mounted) {
      const panel = document.querySelector(`.panel[data-paper="${Number(f.paper_id)}"]`);
      let box = panel?.querySelector("[data-paper-chat-drawer] [data-chat]");
      const home = box?.parentNode;
      if (box) init(panel);
      else {
        const pid = String(f.paper_id);
        box = galleryBoxes.get(pid);
        if (!box) {
          box = document.getElementById("lb_chat_template").content.firstElementChild.cloneNode(true);
          box.dataset.chat = pid;
          galleryBoxes.set(pid, box);
        }
      }
      figureHost.append(box);
      if (!home) init(figureHost);
      mounted = { box, home };
    }
    mounted.box._pmFigure(f);
    mounted.box._pmLoad();
    mounted.box.querySelector("[data-chat-text]").focus({ preventScroll: true });
  };

  // The right-hand drawer on every other page (evidence notes, Q&A, map, fields, handbooks…)
  const drawer = document.getElementById("ai_drawer"), fab = document.getElementById("ai_fab");
  if (drawer && fab) {
    const box = drawer.querySelector("[data-chat]");
    const open = on => {
      drawer.hidden = !on; fab.hidden = on; document.body.classList.toggle("ai-open", on);
      try { localStorage.setItem("pm_ai_drawer", on ? "1" : "0"); } catch (e) { /* private mode */ }
      if (on) { init(drawer); box._pmLoad(); setTimeout(() => drawer.querySelector("[data-chat-text]").focus(), 50); }
    };
    if (!document.body.classList.contains("remote-touch")) {
      let position, drag, suppressClick = false;
      const clamp = value => Math.max(0, Math.min(1, value));
      try {
        const saved = JSON.parse(localStorage.getItem("pm_ai_position"));
        if (Number.isFinite(saved?.x) && Number.isFinite(saved?.y)) position = saved;
      } catch { /* Storage is optional. */ }
      function place(x, y) {
        const width = Math.max(1, innerWidth - fab.offsetWidth - 16);
        const height = Math.max(1, innerHeight - fab.offsetHeight - 16);
        if (x !== undefined) position = {x: clamp((x - 8) / width), y: clamp((y - 8) / height)};
        if (position && !fab.hidden) Object.assign(fab.style, {
          left: (8 + width * clamp(position.x)) + "px", top: (8 + height * clamp(position.y)) + "px",
          right: "auto", bottom: "auto"
        });
      }
      place();
      window.addEventListener("resize", () => place());
      // Moving the floating button can uncover a draggable link or image at the
      // original pointer location. Keep native drag and drop out of this gesture.
      fab.addEventListener("mousedown", event => {
        if (event.button === 0) event.preventDefault();
      });
      fab.addEventListener("pointerdown", event => {
        if (event.button !== 0 || !event.isPrimary) return;
        const rect = fab.getBoundingClientRect();
        drag = {id:event.pointerId, x:event.clientX, y:event.clientY, left:rect.left, top:rect.top};
        suppressClick = false;
        fab.setPointerCapture(event.pointerId);
      });
      fab.addEventListener("pointermove", event => {
        if (drag?.id !== event.pointerId) return;
        const dx = event.clientX - drag.x, dy = event.clientY - drag.y;
        if (!suppressClick && Math.hypot(dx, dy) < 6) return;
        suppressClick = true;
        place(drag.left + dx, drag.top + dy);
      });
      fab.addEventListener("lostpointercapture", () => {
        if (drag && suppressClick) {
          try { localStorage.setItem("pm_ai_position", JSON.stringify(position)); } catch {}
        }
        drag = null;
      });
      fab.addEventListener("click", event => {
        if (suppressClick && event.detail) event.stopImmediatePropagation();
        suppressClick = false;
      });
      new ResizeObserver(() => place()).observe(fab);
    }
    fab.addEventListener("click", () => open(true));
    window.pmOperate = text => { open(true); box._pmOperate?.(text); };
    document.getElementById("ai_drawer_close").addEventListener("click", () => open(false));
    let again = false;
    try { again = sessionStorage.getItem("pm_ai_open") === "1" || localStorage.getItem("pm_ai_drawer") === "1"; sessionStorage.removeItem("pm_ai_open"); } catch (e) { /* */ }
    if (again) open(true);
  }

  window.pmChatInit = panel => {
    const drawer = panel.querySelector("[data-paper-chat-drawer]");
    if (!drawer) return;
    // Migrate the old discussion tab to an open drawer, with a reading tab underneath it.
    let legacy = false;
    try {
      legacy = localStorage.getItem("pm_side_tab") === "chat";
      if (legacy) localStorage.setItem("pm_side_tab", "card");
    } catch (_) { /* Storage can be disabled. */ }
    const asked = new URLSearchParams(location.search).get("chat") === "1" && new URLSearchParams(location.search).get("id") === panel.dataset.paper;
    if (asked) history.replaceState(history.state, "", location.pathname + "?id=" + panel.dataset.paper);
    showPaperChat(panel, legacy || asked || !drawer.hidden, false);
  };
  const first = document.querySelector(".panel");
  if (first) window.pmChatInit(first);
})();
