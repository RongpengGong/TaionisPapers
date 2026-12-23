// Local search and saved evidence do not invoke the configured model.
// All titles, quotations and model text are rendered as text nodes.
(() => {
  if (!window.pmStudy) return;
  const {papers, byId, title, number, post, locate, open} = window.pmStudy;
  const root = document.getElementById("study"), $ = selector => root.querySelector(selector);
  function node(tag, name, text) {
    const item = document.createElement(tag);
    if (name) item.className = name;
    if (text) item.textContent = text;
    return item;
  }
  function button(label, action) {
    const item = node("button", "", label);
    item.type = "button"; item.onclick = action; return item;
  }
  const meta = text => node("p","study-meta", text);
  const warning = text => node("p","study-warn", text);
  const heading = id => number(id) + " · " + title(byId.get(String(id)));
  const pageLabel = page => t("第 {n} 页").replace("{n}", String(page + 1));
  function reference(ref, options = {}) {
    const row = node("div","study-hit"), actions = node("div","study-actions");
    const go = (side, keep) => {
      root.querySelectorAll(".study-hit.selected").forEach(el => el.classList.remove("selected"));
      row.classList.add("selected"); locate(ref, side, keep);
    };
    if (options.label) row.append(node("h3", "", options.label));
    const text = node("p");
    if (options.highlight && ref.quote) {
      const match = options.highlight.exec(ref.quote);
      if (match) text.append(ref.quote.slice(0,match.index), node("mark","",match[0]), ref.quote.slice(match.index+match[0].length));
      else text.textContent = ref.quote;
    } else text.textContent = ref.quote || ref.region || t("图表局部");
    if (ref.before) text.prepend("…");
    if (ref.after) text.append("…");
    actions.append(button(pageLabel(ref.page), () => go()));
    if (papers.length > 1) actions.append(button(t("左侧打开"), () => go("left")), button(t("右侧打开"), () => go("right")));
    if (ref.evidence) {
      const link = node("a","", t("证据笔记"));
      link.href = "/evidence?question=" + ref.question + "#evidence-" + ref.evidence;
      actions.append(link);
    } else if (options.keep) actions.append(button(t("存为证据"), () => go(null, true)));
    row.append(text, actions);
    return row;
  }

  const search = $("#study-query"), input = $("#study-q"), status = $("#study-search-state");
  const results = $("#study-results"), nav = $("#study-nav"), pageSize = 24;
  let controller, hits = [], first = 0, progress = new Map(), paint = 0, highlight;
  const states = {
    missing:t("无 PDF"), empty:t("没有可检索的文字，可在阅读器中识别扫描页。"),
    changed:t("PDF 或识别文字已更换，请重新查找。"), unreadable:t("无法打开这份 PDF。"),
    opening:t("未命中关键词，仅读取了开头片段。"), matched:t("已找到相关片段")
  };
  function reset() {
    controller?.abort(); controller = null;
    cancelAnimationFrame(paint); paint = 0; hits = []; first = 0; progress.clear();
    results.replaceChildren(); nav.hidden = true;
    status.textContent = t("在当前主 PDF 中按页匹配全部关键词，支持英文双引号短语。");
    for (const paper of papers) results.append(meta(heading(paper.id) + (paper.pdf ? "" : " · " + t("无 PDF"))));
  }
  function draw() {
    paint = 0;
    const complete = papers.filter(p => progress.get(p.id)?.status);
    const total = [...progress.values()].reduce((sum, item) => sum + item.scanned, 0);
    const matched = new Set(hits.map(hit => hit.id));
    const n = hits.length, end = Math.min(first + pageSize, n);
    status.textContent = (controller ? t("查找中") + " " + complete.length + "/" + papers.length + " · " : "") +
      t("{papers} 篇命中 · {hits} 页匹配 · 已检索 {total} 个文字页")
        .replace("{papers}", matched.size).replace("{hits}", n).replace("{total}", total);
    nav.hidden = n <= pageSize;
    nav.querySelector("span").textContent = (first+1) + "–" + end + " / " + n;
    $("#study-prev").disabled = !first; $("#study-more").disabled = end >= n;
    const fragment = document.createDocumentFragment();
    for (const paper of complete) {
      const item = progress.get(paper.id);
      if (states[item.status]) fragment.append(warning(heading(paper.id) + " · " + states[item.status]));
    }
    if (!n && !controller) fragment.append(meta(t("没有找到。")));
    let last = null, group;
    for (const hit of hits.slice(first,end)) {
      if (last !== hit.id) {
        group = node("section","study-box"); group.append(node("h3","",heading(hit.id)));
        fragment.append(group); last = hit.id;
      }
      group.append(reference(hit,{highlight}));
    }
    results.replaceChildren(fragment);
  }
  function update(item) {
    if (item.error) throw Error(t("查找中断，请重试。"));
    if (item.done) return true;
    if (item.status) {
      progress.set(item.id,item);
      if (item.status !== "ok") hits = hits.filter(hit => hit.id !== item.id);
    } else {
      progress.set(item.id, {scanned:item.scanned});
      for (const hit of item.hits) hits.push({...hit, id:item.id, revision:item.revision, q:input.value.trim()});
    }
    if (!paint) paint = requestAnimationFrame(draw);
    return false;
  }
  async function run(q) {
    reset(); if (!q) return;
    const task = controller = new AbortController();
    const parts = q.replaceAll('"', " ").trim().split(/\s+/).filter(Boolean).map(s => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
    highlight = parts.length ? new RegExp(parts.join("|"),"iu") : null;
    results.replaceChildren(); results.scrollTop = 0; status.textContent = t("查找中");
    let done = false;
    try {
      const response = await post("search", {q}, undefined, task.signal);
      const receive = line => {
        if (controller === task && line.trim()) done = update(JSON.parse(line)) || done;
      };
      if (response.body?.getReader) {
        const stream = response.body.getReader(), decoder = new TextDecoder();
        let pending = "";
        while (controller === task) {
          const chunk = await stream.read();
          const lines = (pending + decoder.decode(chunk.value, {stream:!chunk.done})).split("\n");
          pending = lines.pop();
          lines.forEach(receive);
          if (chunk.done) { receive(pending); break; }
        }
      } else (await response.text()).split("\n").forEach(receive);
      if (controller !== task) return;
      if (!done) throw Error(t("查找中断，请重试。"));
      controller = null;
      cancelAnimationFrame(paint);
      if (first >= hits.length) first = 0;
      draw();
    } catch (error) {
      if (controller !== task) return;
      reset(); results.replaceChildren(); status.textContent = error.message || t("查找中断，请重试。");
    }
  }
  search.onsubmit = event => { event.preventDefault(); run(input.value.trim()); };
  input.addEventListener("input", reset);
  $("#study-prev").onclick = () => { first = Math.max(0, first - pageSize); results.scrollTop = 0; draw(); };
  $("#study-more").onclick = () => { if (first + pageSize < hits.length) first += pageSize; results.scrollTop = 0; draw(); };
  reset();

  const field = $("#study-field"), comparisons = $("#study-comparisons");
  const stances = {supports:t("支持"),opposes:t("相反"),pending:t("待核对")};
  const dimensions = {methods:t("方法"),sample_source:t("样本来源"),size:t("样本量"),
    analysis_unit:t("比较 / 分析单位"), findings:t("结果"), limitations:t("局限")};
  let comparison, version = 0;
  function compare() {
    if (!comparison) return;
    const {papers:rows, conflicts} = comparison, key = field.value;
    const any = key === "all", conflict = key === "conflict";
    const nodes = document.createDocumentFragment();
    nodes.append(meta(t("卡片内容仅供参考。相反证据只统计同一问题下由不同论文支持和反对的已存摘录。")));
    if (conflicts.length) {
      const box = node("div","study-box");
      box.append(warning(t("{n} 个问题有相反证据").replace("{n}", conflicts.length)));
      if (!conflict) box.append(button(t("查看相反证据"), () => { field.value = "conflict"; compare(); }));
      nodes.append(box);
    } else if (conflict) nodes.append(meta(t("所选论文中没有成对的相反证据。")));
    for (const paper of rows) {
      const entries = paper.entries.filter(e => any || (conflict ?
        conflicts.includes(e.question_id) && e.stance !== "pending" : e.dimension === key));
      if (conflict && !entries.length) continue;
      const article = node("article","study-box"), p = byId.get(String(paper.id));
      article.append(node("h3", "",heading(paper.id)));
      const info = [p.author, p.year, p.pdf ? "" : states.missing].filter(Boolean).join(" · ");
      if (info) article.append(meta(info));
      if (!conflict) {
        const card = node("details"), fields = node("dl");
        card.open = !any || !entries.length;
        card.append(node("summary","",t("论文卡片")));
        for (const [name, label] of Object.entries(dimensions)) {
          if (!any && name !== key) continue;
          const values = name === "size" ? [paper.card[name]].filter(Boolean) : paper.card[name];
          if (any && !values.length) continue;
          fields.append(node("dt","",label));
          for (const value of values.length ? values : [t("未记录")]) fields.append(node("dd","",value));
        }
        card.append(fields.childElementCount ? fields : meta(t("未记录")));
        article.append(card);
      }
      if (entries.length) article.append(node("p","study-kicker",t("原文证据")));
      for (const entry of entries) {
        const labels = [entry.title, stances[entry.stance], dimensions[entry.dimension]].filter(Boolean);
        article.append(reference({id:paper.id,page:entry.page,quote:entry.quote,revision:entry.revision,
          evidence:entry.id,question:entry.question_id,region:entry.region_label},{label:labels.join(" · ")}));
      }
      nodes.append(article);
    }
    comparisons.replaceChildren(nodes); comparisons.scrollTop = 0;
  }
  async function refresh() {
    const current = ++version;
    comparisons.replaceChildren(meta(t("读取中…")));
    try {
      const data = await (await post("compare", {})).json();
      if (current === version) { comparison = data; compare(); }
    } catch (error) { if (current === version) comparisons.replaceChildren(warning(error.message)); }
  }
  field.onchange = compare; $("#study-refresh").onclick = refresh;

  const form = $("#study-question"), question = form.querySelector("textarea"), keywords = form.querySelector("input");
  const send = form.querySelector("button"), answer = $("#study-answer");
  const kinds = {finding:t("发现"),shared:t("共同发现"),conflict:t("结论冲突"),limit:t("局限")};
  function showAnswer(data, asked) {
    const nodes = document.createDocumentFragment();
    const coverage = node("details","study-box");
    coverage.append(node("summary","",t("本次检索范围") + " · " + data.coverage.filter(p => p.count).length + "/" + papers.length));
    for (const paper of data.coverage) coverage.append(meta(heading(paper.id) + " · " + states[paper.status]));
    coverage.open = !data.claims.length || data.coverage.some(p => !p.count);
    nodes.append(node("h3","",asked), coverage);
    if (!data.sent) nodes.append(warning(t("没有可用原文，未向模型发送请求。")));
    else if (!data.claims.length) nodes.append(meta(t("所选片段不足以回答这个问题。")));
    else nodes.append(meta(t("引用已按原文核对，结论仍需你判断。")));
    for (const claim of data.claims) {
      const article = node("article","study-box");
      article.append(node("p",claim.kind === "conflict" ? "study-warn" : "study-kicker",kinds[claim.kind]),
        node("p","",claim.text));
      for (const ref of claim.refs) article.append(reference(ref,{label:heading(ref.id),keep:true}));
      nodes.append(article);
    }
    answer.replaceChildren(nodes); answer.scrollTop = 0;
  }
  answer.append(meta(t("仅使用本组论文的原文片段回答。点击引用可回到 PDF 核对，也可以把原句存入证据笔记。")));
  for (const p of papers) answer.append(meta(heading(p.id) + (p.pdf ? "" : " · " + states.missing)));
  form.onsubmit = async event => {
    event.preventDefault();
    const asked = question.value.trim();
    if (!send || send.disabled || !asked) return;
    send.disabled = true; question.readOnly = keywords.readOnly = true;
    answer.replaceChildren(meta(t("正在查找相关原文并核对引用…")));
    try {
      const data = await (await post("ask", {question:asked, keywords:keywords.value.trim()})).json();
      showAnswer(data, asked);
    } catch (error) { answer.replaceChildren(warning(error.message)); }
    finally { send.disabled = false; question.readOnly = keywords.readOnly = false; }
  };

  function show({name,keyboard}) {
    if (name !== "search" && controller) reset();
    if (name === "compare") refresh();
    if (keyboard && name === "search") { input.focus(); input.select(); }
    if (keyboard && name === "ask") question.focus();
  }
  root.addEventListener("study-tool", event => show(event.detail));
  window.pmChatAsk = (pid, text) => {
    if (!question.readOnly) {
      if (!question.value) question.value = text.slice(0,2000);
      if (!keywords.value) keywords.value = text.trim().split(/\s+/).slice(0,8).join(" ").slice(0,256);
    }
    open("ask", true);
  };
  show({name:window.pmStudy.current()});
})();
