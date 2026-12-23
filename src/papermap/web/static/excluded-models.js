// The "never use" list of models: the settings block, and the same action from a member's menu.
(() => {
  const t = window.t || (s => s), URL_ = "/api/models/excluded";
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined) n.textContent = text; return n; };
  async function send(action, model) {
    const r = await fetch(URL_, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ csrf: document.body.dataset.csrf, action, model }) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || j.ok === false) throw new Error(j.message || j.detail || t("请求失败"));
    return j;
  }
  const nameOf = key => key.split("|").pop();
  // a menu entry for a member that uses this model; done() redraws the page that asked
  window.pmExcludeModel = (key, done) => !key || key === "main" ? [] : [{ text: t("以后都不用 {model}…").replace("{model}", nameOf(key)), danger: true, run: async () => {
    if (!await window.pmConfirm(t("以后哪里都不用 {model}？正在用它的成员会换成备选模型。可以在「设置 → 模型与账号 → 不用的模型」里恢复。").replace("{model}", nameOf(key)))) return;
    try { await send("add", key); window.pmToast(t("已排除 {model}").replace("{model}", nameOf(key))); done(); }
    catch (error) { window.pmToast(error.message); }
  } }];

  const box = document.querySelector("[data-excluded-models]");
  if (!box) return;
  const list = box.querySelector("[data-xm-list]"), pick = box.querySelector("[data-xm-pick]"), add = box.querySelector("[data-xm-add]"), state = box.querySelector("[data-xm-state]");
  async function act(action, model) {
    add.disabled = true; state.textContent = "";
    try {
      await send(action, model); await load();
      document.dispatchEvent(new CustomEvent("pm:models-changed"));
    } catch (error) { state.textContent = error.message; add.disabled = !pick.value; }
  }
  async function load() {
    const j = await fetch(URL_).then(r => r.json()).catch(() => null);
    if (!j || !j.ok) { state.textContent = t("模型列表加载失败。"); return; }
    list.replaceChildren(...j.excluded.map(name => {
      const chip = el("span", "chip xm-chip", name), back = el("button", "link small", t("恢复使用"));
      back.type = "button"; back.onclick = () => act("remove", name); chip.append(" ", back); return chip;
    }));
    if (!j.excluded.length) list.append(el("span", "muted small", t("还没有排除任何模型")));
    const makers = {};
    for (const o of j.options) (makers[o.vendor] ||= []).push(o);
    pick.replaceChildren(new Option(t("选择一个模型…"), ""), ...Object.entries(makers).map(([maker, rows]) => {
      const g = el("optgroup"); g.label = maker; g.append(...rows.map(o => new Option(o.name, o.name))); return g;
    }));
    add.disabled = true;
    if (j.probing) setTimeout(() => { if (!pick.value) load(); }, 4000);
  }
  pick.oninput = e => e.stopPropagation();  // choosing here is not an edit of the page's own form
  pick.onchange = e => { e.stopPropagation(); add.disabled = !pick.value; };
  add.onclick = () => act("add", pick.value);
  load();
})();
