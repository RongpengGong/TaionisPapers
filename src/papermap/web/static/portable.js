/* The server retains progress across navigation. Credentials live only in password inputs until submission. */
(() => {
  const $ = id => document.getElementById("pt-" + id);
  const api = "/api/backup/portable";
  const services = { inspect:t("文献库体检"), create:t("创建加密备份"), verify:t("校验迁移包"), restore:t("恢复为新库") };
  const phases = { start:t("准备中…"), collect:t("检查文献库结构"), encrypt:t("加密文件"),
    pdf:t("核对 PDF"), inspect:t("检查文件位置与内容"), verify:t("逐项校验"), restore:t("正在恢复独立副本") };
  let busy = false, timer, loadId = 0, listed = "";
  const folder = () => $("folder").value.trim();
  function node(parent,tag,text) {
    const n = document.createElement(tag);
    if (text !== undefined) n.textContent = text;
    parent.append(n); return n;
  }
  function toggle(running) {
    busy = running;
    document.querySelectorAll("#transfer button,#transfer input,#transfer select").forEach(i => {
      i.disabled = running;
    });
    for (const id of ["verify","restore","show"]) $(id).disabled = running || !$("archive").value || listed !== folder();
  }
  function error(message) {
    $("job").hidden = false; $("job").classList.add("error");
    $("bar").hidden = true; $("result").replaceChildren();
    $("title").textContent = message || t("操作失败"); toggle(false);
  }
  function libraries(list) {
    const area = $("libraries");
    area.replaceChildren();
    for (const l of list) {
      const row = node(area,"article");
      const head = node(row,"div");
      head.className = "pt-line";
      node(head,"strong",l.id === "original" ? t("原文献库") :
        new Date(l.stamp).toLocaleString() + " · " + l.papers + " " + t("篇"));
      if (l.current) node(head,"b",t("正在使用"));
      if (l.next) node(head,"span",t("下次启动"));
      else {
        const btn = node(head,"button",l.current ? t("取消切换") : t("下次打开此库"));
        btn.className = "secondary small"; btn.type = "button";
        btn.onclick = async () => {
          if (!await window.pmConfirm(t("下次启动 Taionis Papers 时使用所选文献库？当前库会完整保留。"))) return;
          try {
            const data = await window.pmApi(api,{action:"select",library:l.id,confirmed:true});
            if (data.ok) {
              libraries(data.libraries);
              window.pmToast(t("已记录选择。完全退出后重新打开 Taionis Papers 即可。"));
            }
          } catch {error(t("连接 Taionis Papers 失败"));}
        };
      }
      node(row,"code",l.path);
    }
  }
  async function list(prefer) {
    const mine = ++loadId, path = folder();
    try {
      const data = await window.pmApi(api,{action:"list",folder:path});
      if (mine !== loadId || path !== folder()) return;
      $("archive").replaceChildren();
      if (!data.ok) {error(data.message);return;}
      listed = path;
      for (const p of data.packages) {
        const opt = node($("archive"),"option",p.name + " · " + (p.size/1048576).toFixed(1) + " MB");
        opt.value = p.name;
      }
      if (!data.packages.length) node($("archive"),"option",t("此处还没有迁移包")).value = "";
      if (prefer) $("archive").value = prefer;
      libraries(data.libraries); toggle(busy);
    } catch { error(t("连接 Taionis Papers 失败")); }
  }
  function health(data) {
    const r = data.library, area = $("result");
    const numbers = [t("文献记录") + " " + data.counts.papers, "PDF " + data.matching + "/" + data.total,
      t("卡片") + " " + r.cards, t("笔记") + " " + r.notes, t("证据摘录") + " " + r.evidence_ok + "/" + r.evidence];
    node(area,"p",numbers.join("　·　"));
    node(area,"p",t("数据库、关联记录与全文索引校验通过。"));
    if (r.evidence_changed || r.evidence_missing)
      node(area,"p",t("证据原文发生变化或缺失") + " · " + (r.evidence_changed+r.evidence_missing));
    function group(title, n, rows) {
      if (!n) return;
      const more = node(area,"details");
      node(more,"summary",title + " · " + n);
      const ul = node(more,"ul");
      for (const row of rows.slice(0,100)) {
        const li = node(ul,"li");
        const label = row.file || row.title || "#" + row.id;
        if (row.id) node(li,"a",label).href = "/?id=" + row.id;
        else node(li,"span",label);
        if (row.changed) node(li,"span"," · " + t("内容已变更"));
        if (row.found) node(li,"span"," · " + t("有相同内容的副本"));
      }
    }
    group(t("文件内容未找回"),data.total-data.matching,data.missing);
    group(t("旧路径失效或内容改变"),data.aliases,data.stale);
    group(t("已处理论文缺少 PDF 或卡片"),r.missing.length,r.missing);
    if (data.aliases) node(area,"p",t("可由相同内容找回的路径") + " · " + data.recovered + "/" + data.aliases);
  }
  async function poll() {
    clearTimeout(timer);
    try {
      const reply = await fetch(api + "/status",{cache:"no-store"});
      const {job} = await reply.json();
      toggle(job.running);
      if (!job.action) return;
      $("job").hidden = false;
      $("job").classList.remove("error");
      $("result").replaceChildren();
      $("bar").hidden = !job.running;
      if (job.running) {
        const count = job.total ? " · " + job.done + "/" + job.total : "";
        $("title").textContent = services[job.action] + " · " + phases[job.stage] + count;
        if (job.total) {$("bar").max = job.total; $("bar").value = job.done;}
        else $("bar").removeAttribute("value");
        timer = setTimeout(poll,550); return;
      }
      if (job.error) {error(job.error); return;}
      $("title").textContent = services[job.action] + " · " + t("已完成");
      const r = job.result;
      if (job.action === "inspect") {health(r);return;}
      node($("result"),"p",t("文献记录") + " " + r.counts.papers + " · PDF " + r.pdfs + " · " + t("已校验文件") + " " + r.files);
      if (r.name) {
        node($("result"),"code",r.name);
        $("folder").value = "";
        await list(r.name);
      }
      if (r.path) {
        node($("result"),"p",t("独立副本已就绪，可在下方切换。原文献库未更改。"));
        node($("result"),"code",r.path);
        await list();
      }
    } catch {error(t("连接 Taionis Papers 失败"));}
  }
  async function run(action) {
    if (busy) return;
    const body = {action};
    if (action === "create") {
      if ($("pass").value !== $("confirm").value) {error(t("两次输入的密码不一致。"));return;}
      body.password = $("pass").value;
    } else if (action !== "inspect") {
      if (listed !== folder() || !$("archive").value) {await list();return;}
      body.folder = listed; body.name = $("archive").value;
      if (action === "show") {await window.pmApi(api,body);return;}
      body.password = $("unlock").value;
      if (action === "restore") {
        if (!await window.pmConfirm(t("确认从这个可信迁移包创建独立文献库？") + "\n" + body.name)) return;
        body.confirmed = true;
      }
    }
    if (action !== "inspect" && Array.from(body.password).length < 12) {error(t("请设置至少 12 个字符的密码，并妥善保管。"));return;}
    $("pass").value = $("confirm").value = $("unlock").value = "";
    toggle(true);
    try {
      const data = await window.pmApi(api,body);
      delete body.password;
      if (!data.ok) {error(data.message);return;}
      window.dispatchEvent(new Event("pm-activity"));
      await poll();
    } catch {error(t("连接 Taionis Papers 失败"));}
  }
  for (const action of [...Object.keys(services),"show"]) $(action).onclick = () => run(action);
  $("folder").onchange = () => list();
  $("folder").oninput = () => toggle(busy);
  $("list").onclick = () => list();
  list().then(poll);
})();
