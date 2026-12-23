/* Plain text only. Never load a document's HTML, scripts or external targets. */
(() => {
  const $ = id => document.getElementById("office-" + id);
  const dialog = document.getElementById("office");
  const page = $("page"), tabs = $("tabs"), status = $("status");
  const current = $("current"), before = $("before");
  let generation = 0, doc, diff, mode, worksheet, row, col;
  function element(tag, value, parent) {
    const node = document.createElement(tag);
    if (value != null) node.textContent = value;
    if (parent) parent.appendChild(node);
    return node;
  }
  function button(label, action, selected) {
    const btn = element("button",label,tabs);
    btn.type = "button";
    btn.className = "secondary small";
    if (selected !== undefined) btn.setAttribute("aria-pressed",selected);
    btn.onclick = action;
    return btn;
  }
  function clear() {
    generation++;
    doc = diff = null;
    current.value = before.value = "";
    $("name").textContent = $("old").textContent = status.textContent = "";
    $("add").disabled = true;
    tabs.replaceChildren();
    page.replaceChildren();
  }
  function open() {
    clear();
    dialog.showModal();
    const tip = element("div",null,page);
    tip.className = "office-tip";
    element("h3",t("检查文稿和数据表"),tip);
    element("p",t("选择一份文件即可预览。再选一个旧版本，逐段查看正文改动，或按工作表和单元格定位差异。"),tip);
    element("span",t("无需连接引擎"),tip);
  }
  $("open").onclick = open;
  $("close").onclick = () => dialog.close();
  dialog.addEventListener("close",clear);
  $("pick").onclick = () => current.click();
  $("add").onclick = () => before.click();
  current.onchange = () => { before.value = ""; load(); };
  before.onchange = load;

  async function load() {
    const file = current.files[0], old = before.files[0];
    if (!file) return;
    const body = new FormData();
    body.append("current",file);
    if (old) body.append("before",old);
    await show(file.name,old?.name,() => fetch("/api/workbench/office",{
      method:"POST",headers:{"X-PaperMap-CSRF":document.body.dataset.csrf},body,
    }));
  }
  async function show(name, old, source) {
    const my = ++generation;
    $("name").textContent = name;
    $("old").textContent = old || "";
    $("add").disabled = !current.files.length;
    tabs.replaceChildren();
    page.replaceChildren();
    status.textContent = t("正在读取…");
    try {
      const result = await (await source()).json();
      if (my !== generation) return;
      if (!result.ok) {
        status.textContent = result.message || t("文件读取失败");
        return;
      }
      display(result);
    } catch {
      if (my === generation) status.textContent = t("文件读取失败");
    }
  }
  function display(result) {
    doc = result.document;
    diff = result.diff;
    mode = diff ? "changes" : "preview";
    worksheet = row = col = 0;
    draw();
  }
  window.pmOffice = {
    fromProject(project, folder, file) {
      open();
      show(file,"",() => fetch(`/api/workbench/projects/${project}/office?` + new URLSearchParams({folder,rel:file})));
    },
    report(result, file) { open(); $("name").textContent = file; display(result); },
  };

  function draw() {
    page.replaceChildren(); tabs.replaceChildren();
    page.scrollTop = page.scrollLeft = 0;
    status.textContent = "";
    if (diff) {
      button(t("修订对比") + " · " + diff.total,() => {mode = "changes";draw();},mode === "changes");
      button(t("预览"),() => {mode = "preview";draw();},mode !== "changes");
    }
    if (mode === "changes") {
      status.textContent = doc.type === "docx" ? t("按接受修订后的正文比较") : t("比较单元格原值及公式");
      if (diff.total > diff.changes.length) status.textContent += " · " + t("只显示前 1,000 处差异");
      if (!diff.total) element("p",t("内容相同"),page);
      else {
        const grid = element("section",null,page);
        grid.className = "office-changes";
        [t("位置"),t("旧版"),t("当前版本")].forEach(label => element("strong",label,grid));
        diff.changes.forEach(item => {
          element("span",item.at,grid);
          const left = Array.from(item.old), right = Array.from(item.new);
          const limit = Math.min(left.length,right.length);
          let from = 0, end = 0;
          while (from < limit && left[from] === right[from]) from++;
          while (end < limit-from && left[left.length-1-end] === right[right.length-1-end]) end++;
          for (const [parts,tag] of [[left,"del"],[right,"ins"]]) {
            const cell = element("div",parts.slice(0,from).join(""),grid);
            element(tag,parts.slice(from,parts.length-end).join(""),cell);
            if (end) cell.append(parts.slice(-end).join(""));
          }
        });
      }
    } else if (doc.type === "docx") drawWord();
    else drawSheet();
  }
  function drawWord() {
    if (doc.edits) {
      button(t("显示修订") + " · " + doc.edits,() => {mode = "preview";draw();},mode === "preview");
      button(t("只看定稿"),() => {mode = "accepted";draw();},mode === "accepted");
    }
    const article = element("article",null,page);
    if (!doc.paragraphs.length) element("p",t("没有可预览的正文"),article);
    doc.paragraphs.forEach(parts => {
      const p = element("p",null,article);
      parts.forEach(([kind,value]) => {
        if (mode === "accepted" && kind === "del") return;
        element(mode === "accepted" ? "span" : kind || "span",value,p);
      });
    });
  }
  function drawSheet() {
    const list = element("select",null,tabs);
    list.setAttribute("aria-label",t("工作表"));
    doc.sheets.forEach(s => element("option",s.name + (s.hidden ? " · " + t("已隐藏") : ""),list));
    list.selectedIndex = worksheet;
    list.onchange = () => { worksheet = list.selectedIndex; row = col = 0; draw(); };
    const sheet = doc.sheets[worksheet], rows = new Map();
    for (const [letter,n,value,formula] of sheet.cells) {
      if (!rows.has(n)) rows.set(n,new Map());
      rows.get(n).set(letter,{value,formula});
    }
    status.textContent = doc.skipped ? t("已跳过非数据工作表") : "";
    if (!rows.size) { element("p",t("空工作表"),page); return; }
    const batch = 50, width = 16, columns = sheet.columns.slice(col,col+width);
    if (rows.size > batch) {
      button("← " + t("上一页"),() => {row -= batch;draw();}).disabled = row < batch;
      element("span",`${row + 1}–${Math.min(row+batch,rows.size)} / ${rows.size}`,tabs);
      button(t("下一页") + " →",() => {row += batch;draw();}).disabled = row+batch >= rows.size;
    }
    if (sheet.columns.length > width) {
      button("← " + t("前一组列"),() => {col -= width;draw();}).disabled = col < width;
      button(t("后一组列") + " →",() => {col += width;draw();}).disabled = col+width >= sheet.columns.length;
    }
    const table = element("table",null,page);
    const head = element("tr",null,element("thead",null,table));
    ["", ...columns].forEach(c => element("th",c,head));
    const body = element("tbody",null,table);
    for (const [n,cells] of Array.from(rows).slice(row,row+batch)) {
      const tr = element("tr",null,body);
      element("th",n,tr);
      for (const letter of columns) {
        const cell = cells.get(letter);
        const td = element("td",cell?.value || "",tr);
        td.title = letter + n;
        if (cell?.formula) element("code","=" + cell.formula,td);
      }
    }
  }
})();
