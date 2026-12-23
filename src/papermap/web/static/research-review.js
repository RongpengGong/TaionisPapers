/* Deliberately separate inputs. No shared prompt or tools between reviewers. */
window.pmEvidenceReview = function({$,esc,modal,review,input,selection,date,initial}) {
  const {plan,recent} = input;
  const names = {critic:t("反例核查"),writer:t("论证核查")};
  const state = {pending:t("等待执行"),working:t("进行中"),uncertain:t("未收到完整回复"),changed:t("来源或模型有变化"),
    invalid:t("引文或格式未通过核对"),done:t("已完成")};
  const stance = {supports:t("支持"),opposes:t("相反"),unclear:t("不确定")};
  const roles = Object.keys(names);
  const options = roles.map((role,i) => `<label>${esc(names[role])}
    <select name="${role}" required>${plan.models.map((m,j) => `<option value="${j}" ${j === i ? "selected" : ""}>${esc(m.label)}</option>`).join("")}</select></label>`).join("");
  const passages = plan.sources.map((s,i) =>
    `<details><summary><label><input name="excerpt" value="${i}" type="checkbox" checked>
      <span>${esc(s.title)} · p.${s.page}</span></label></summary><p class="mem-copy">${esc(s.text)}</p></details>`).join("");
  const notes = plan.memories.map((m,i) =>
    `<details><summary><label><input name="note" value="${i}" type="checkbox" checked>${esc(m.title)}</label></summary>
      <p class="mem-copy">${esc(m.text)}</p></details>`).join("");
  const prior = recent.length ? `<h3>${esc(t("复核记录"))}</h3><div class="mem-actions">${recent.map(row =>
    `<button type="button" class="ghost-btn" data-rid="${row.id}">#${row.id} · ${esc(row.claim.slice(0,40))} · ${esc(date(row.created_at))}</button>`).join("")}</div>` : "";
  let fields = prior + `<label>${esc(t("要核对的论点或问题"))}<textarea name="claim" rows="3" maxlength="2000" required>${esc(plan.question)}</textarea></label>
    <div class="mem-pair">${options}</div>
    <p class="small muted">${esc(t("两个角色各调用一次所选模型，可能产生费用。双方只收到上面的论点和勾选的原文，论证核查另可读取本轮选中的记忆。"))}</p>
    <h3>${esc(t("本轮原文"))}</h3>${passages || esc(t("请先在项目的研究问题中添加可核对的文字摘录。"))}`;
  if (notes) fields += `<h3>${esc(t("仅供论证核查"))}</h3>${notes}`;
  if (!plan.models.length) fields += `<p><a href="/settings">${esc(t("请先配置模型"))} ↗</a></p>`;
  const entry = r => ({key:r.key,token:r.token});
  const ready = plan.models.length && plan.sources.length;
  modal(t("双人复核"), fields,ready ? t("确认并开始复核") : "",async form => {
    const data = new FormData(form);
    const sources = data.getAll("excerpt").map(i => entry(plan.sources[i]));
    if (!sources.length) throw new Error(t("请至少选择一条摘录。"));
    const picked = {};
    for (const role of roles) picked[role] = entry(plan.models[data.get(role)]);
    const result = await review({action:"start",claim:data.get("claim"),nonce:plan.nonce,...picked,confirmed:true,
      sources,selection:data.getAll("note").map(i => selection[i])});
    await show(result.id);
    return false;
  });
  const box = $("dialog"), body = $("fields");
  box.classList.add("mem-review");
  let tick = null, live = true, gen = 0;
  box.addEventListener("close",() => {live = false; clearTimeout(tick); body.removeEventListener("click",action);},{once:true});
  async function action(e) {
    const btn = e.target.closest("button"); if (!btn || btn.disabled || !live) return;
    const rid = Number(btn.dataset.rid); if (!rid) return;
    btn.disabled = true;
    try {
      if (btn.dataset.retry) {
        const r = await review({action:"retry",id:rid,role:btn.dataset.retry,attempt:+btn.dataset.attempt,confirmed:true});
        await show(r.id);
      } else if (btn.dataset.drop) {
        await review({action:"remove",id:rid,confirmed:true});
        box.close();
      } else await show(rid);
    } catch (e) { $("error").textContent = e.message; }
    finally { btn.disabled = false; }
  }
  body.addEventListener("click",action);
  if (initial) show(initial);
  async function show(id) {
    const seq = ++gen;
    if (!tick) box.scrollTop = 0;
    clearTimeout(tick);
    $("submit").hidden = true;
    $("close").textContent = t("关闭");
    $("error").textContent = "";
    try {
      const {review:r,running} = await review({action:"status",id});
      if (!live || seq !== gen) return;
      const n = r.comparison.filter(pair => pair.disagreement).length;
      const complete = r.steps.every(s => s.state === "done");
      let html = `<h3>${esc(r.claim)}</h3><p class="muted small">${esc(t("模型意见仅供复核，不会自动更新判断。"))}</p><div class="mem-pair">`;
      for (const s of r.steps) {
        html += `<div class="mem-meta"><strong>${esc(names[s.role])}</strong> · ${esc(state[s.state])}
          <br>${esc(s.model)} · $${s.cost.toFixed(4)} · ${esc(t("本轮记忆"))} ${s.role === "writer" ? r.selected : 0}`;
        if (!running && ["uncertain","invalid","pending"].includes(s.state)) {
          html += `<p>${esc(t("上次调用可能已计费。只重试该角色，可能再次计费。"))}</p>
            <button type="button" data-rid="${id}" data-retry="${s.role}" data-attempt="${s.attempt}">${esc(t("确认并重试此项"))}</button>`;
        }
        html += "</div>";
      }
      html += `</div><details open><summary>${esc(t("任务时间线"))}</summary>${r.events.map(e =>
        `<div class="muted small">${esc(new Date(e.stamp).toLocaleTimeString())}　${esc(names[e.role])} · ${esc(state[e.state])}</div>`).join("")}</details>`;
      if (complete) html += `<h3>${esc(t("有分歧的摘录"))} · ${n} / ${r.comparison.length}</h3>`;
      for (const pair of r.comparison.slice().sort((a,b) => Number(b.disagreement) - Number(a.disagreement))) {
        const src = pair.source;
        html += `<section class="mem-compare"><b>${pair.disagreement ? "◆ " : ""}${src ?
          `<a href="${esc(src.link)}">${esc(src.title)} · p.${src.page} ↗</a>` : esc(t("原始来源已变化或不可用，请重新核对。"))}</b><div class="mem-pair">`;
        for (const k of roles) {
          const a = pair.answers[k];
          html += a ? `<div class="mem-meta"><strong>${esc(names[k])} · ${esc(stance[a.stance])}</strong><p>${esc(a.reason)}</p><q>${esc(a.quote)}</q></div>` : "<div></div>";
        }
        html += "</div></section>";
      }
      if (!running) html += `<details><summary>${esc(t("删除这次复核"))}</summary><button type="button" class="danger" data-rid="${id}" data-drop="1">${esc(t("确认删除"))}</button></details>`;
      body.innerHTML = html;
      if (running) tick = setTimeout(() => show(id),1800);
    } catch(e) {
      if (!live) return;
      $("error").textContent = e.message;
      body.innerHTML = `<button class="ghost-btn" type="button" data-rid="${id}">${esc(t("刷新进度"))}</button>`;
    }
  }
};
