// An 80-paper viewport over the entire filtered library. Keep identifiers, focus
// and selection independent of the DOM. Adjacent reads use exclusive cursors.
document.documentElement.classList.add("library-workspace");
window.pmVirtualLibrary = function (list, openPaper, toast) {
  const scroller = list.closest(".library-list-scroll");
  const query = document.getElementById("q"), filter = document.getElementById("status_filter");
  const selectionBar = document.getElementById("library-selection");
  const positionBar = document.querySelector("[data-library-position]");
  const range = positionBar?.querySelector("[data-visible-range]");
  const number = positionBar?.querySelector("input");
  const format = new Intl.NumberFormat(document.documentElement.lang || undefined);
  const count = document.querySelector("[data-list-count]");
  const rows = list.getElementsByClassName("paper-row");
  const size = 80, pitch = 86, maxHeight = 12000000;
  let total = Number(list.dataset.total), start = Number(list.dataset.start);
  let frame = 0, timer, request, anchor, rangeRequest, keySequence = 0;
  let chosen = new Set(), lastHtml, scope = params().toString();
  const status = document.createElement("button");
  status.type = "button";
  status.className = "library-window-status";
  status.hidden = true;
  scroller.before(status);

  function params() {
    const p = new URLSearchParams();
    if (query.value.trim()) p.set("q", query.value.trim());
    if (filter.value) p.set("status", filter.value);
    if (list.dataset.c) p.set("c", list.dataset.c);
    return p;
  }
  const find = id => id ? list.querySelector('.paper-row[data-id="' + CSS.escape(String(id)) + '"]') : null;
  const current = () => find(list.dataset.selected);
  // Some browser engines cap CSS dimensions. Scale the unmounted gaps only.
  const stride = () => Math.min(pitch, maxHeight / Math.max(1, total));
  const top = () => list.getBoundingClientRect().top - scroller.getBoundingClientRect().top + scroller.scrollTop;
  const limit = () => Math.max(0, total - size);
  const clamp = offset => Math.max(0, Math.min(offset, limit()));
  const atBottom = () => scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 1;
  function visibleIndex() {
    // At the end, the final viewport is made of real rows, not compressed gaps.
    if (atBottom()) return Math.max(0, total - Math.ceil(scroller.clientHeight / pitch));
    const y = scroller.scrollTop - top(), first = start * stride(), last = first + rows.length * pitch;
    if (y < first) return Math.floor(y / stride());
    if (y > last) return start + rows.length + Math.floor((y - last) / stride());
    return start + Math.floor((y - first) / pitch);
  }
  function select(id) {
    const old = list.querySelector(".paper-row.selected"), next = find(id);
    if (old && old !== next) { old.classList.remove("selected"); old.removeAttribute("aria-current"); }
    if (next) { next.classList.add("selected"); next.setAttribute("aria-current", "true"); }
  }
  function showSelection() {
    for (const row of rows) row.classList.toggle("multi", chosen.has(row.dataset.id));
    if (!selectionBar) return;
    selectionBar.hidden = !chosen.size;
    const study = selectionBar.querySelector("[data-study-open]");
    if (study) study.hidden = chosen.size < 2;
    selectionBar.querySelector("span").textContent = t("已选择 {n} 篇").replace("{n}", String(chosen.size));
  }
  function clearSelection() {
    rangeRequest?.abort(); rangeRequest = null;
    chosen.clear(); anchor = null;
    showSelection();
  }
  function layout() {
    list.classList.add("virtual-papers");
    list.dataset.start = start;
    list.dataset.total = total;
    list.style.setProperty("--paper-pitch", pitch + "px");
    list.style.paddingTop = Math.round(start * stride()) + "px";
    list.style.paddingBottom = Math.round(Math.max(0, total - start - rows.length) * stride()) + "px";
    if (positionBar) positionBar.hidden = total <= size;
    list.querySelectorAll(".list-more").forEach(button => button.remove());
    for (let i = 0; i < rows.length; i++) {
      const row = rows[i];
      row.dataset.index = start + i;
      row.setAttribute("aria-posinset", start + i + 1);
      row.setAttribute("aria-setsize", total);
      const title = row.querySelector(".t");
      if (title) title.title = title.textContent;
    }
    showSelection();
    select(list.dataset.selected);
  }
  function cancel() {
    request?.controller.abort(); request = null;
    status.hidden = true;
    list.removeAttribute("aria-busy");
  }
  function refresh(focusId = null) {
    clearTimeout(timer);
    const reset = params().toString() !== scope;
    const keep = !reset && start > 0 ? rows[0]?.dataset.id : null;
    return load({focus: focusId || keep, reset, reveal: Boolean(focusId)});
  }
  async function load({offset, focus, reset = false, reveal = false, explicit = false}) {
    const p = params(), key = p.toString(), paging = offset != null;
    if (paging && scope !== key) return false;
    if (paging) {
      // An adjacent window overlaps the current one. Reuse an existing id
      // even if newer papers have just been inserted above this viewport.
      const prior = rows[offset - start - 1], following = rows[offset + size - start];
      if (prior) p.set("before", prior.dataset.id);
      else if (following) p.set("after", following.dataset.id);
      else p.set("start", offset);
    } else if (focus) p.set("focus", focus);
    cancel();
    const r = request = { controller: new AbortController(), offset, explicit };
    const {signal} = r.controller;
    list.setAttribute("aria-busy", "true");
    if (paging && (offset >= start + size || offset + size <= start)) {
      status.textContent = t("正在加载…"); status.disabled = true; status.hidden = false;
    }
    try {
      const response = await fetch("/papers/list?" + p, {signal});
      if (!response.ok) throw Error();
      const html = await response.text();
      if (signal.aborted || key !== params().toString()) return false;
      if (!paging && !reset && !reveal && html === lastHtml) return true;
      const template = document.createElement("template");
      template.innerHTML = html;
      const fragment = template.content;
      const meta = fragment.querySelector("[data-list-total]");
      const oldTop = scroller.scrollTop, oldPad = start * stride(), oldStart = start, oldIndex = visibleIndex();
      const pinBottom = paging && atBottom();
      const focused = document.activeElement?.closest("#paper_list .paper-row")?.dataset.id;
      if (meta) {
        total = Number(meta.dataset.listTotal);
        start = Number(meta.dataset.start || 0);
        if (count) count.textContent = total;
        const options = meta.content.querySelector("select");
        if (options && filter.innerHTML !== options.innerHTML) {
          filter.replaceChildren(...options.childNodes);
          filter.value = p.get("status") || "";
        }
        meta.remove();
      } else {
        const batch = fragment.querySelectorAll(".paper-row").length;
        if (!batch && total) return refresh();
        start = p.has("after") ? Math.max(0, offset + size - batch) : offset;
        if (batch < size && !p.has("after")) total = start + batch;
      }
      if (reset) clearSelection();
      list.replaceChildren(fragment);
      scope = key; lastHtml = paging ? null : html;
      layout();
      if (reset) scroller.scrollTop = 0;
      else if (reveal) find(focus)?.scrollIntoView({block: "nearest"});
      else if (paging) {
        if (pinBottom) scroller.scrollTop = scroller.scrollHeight;
        else if (stride() === pitch) scroller.scrollTop = oldTop;
        else if (oldIndex >= oldStart && oldIndex < oldStart + size) {
          scroller.scrollTop = oldTop + (start - oldStart) * (stride() - pitch);
        } else {
          scroller.scrollTop = top() + start * stride() + (oldIndex - start) * pitch;
        }
      } else {
        const kept = find(focus);
        const delta = kept ? (Number(kept.dataset.index) - start) * pitch : 0;
        scroller.scrollTop = Math.max(0, oldTop + start * stride() - oldPad + delta);
      }
      if (focused && !reset) find(focused)?.focus({preventScroll:true});
      status.hidden = true;
      schedule();
      return true;
    } catch (error) {
      if (!signal.aborted) {
        if (paging) {
          status.hidden = false; status.textContent = t("重试"); status.disabled = false;
          status.onclick = () => load({offset});
        }
        toast(t("资料加载失败"));
      }
      return false;
    } finally {
      if (request === r) { request = null; list.removeAttribute("aria-busy"); }
    }
  }
  function scroll() {
    frame = 0;
    if (!rows.length || !scroller.clientHeight || total <= rows.length || params().toString() !== scope) return;
    if (request && (request.offset == null || request.explicit)) return;
    const at = Math.max(0, visibleIndex()), bottom = at + Math.ceil(scroller.clientHeight / pitch);
    if (range) {
      const first = rows[at - start];
      const room = first && scroller.getBoundingClientRect().bottom - first.getBoundingClientRect().top;
      const end = Math.min(total, first ? at + Math.ceil(room / pitch) : bottom);
      const text = (end > at ? format.format(at+1) + "–" + format.format(end) + " / " : "") + format.format(total);
      if (range.textContent !== text) range.textContent = text;
    }
    const offset = atBottom() ? limit() : clamp(Math.floor((at - 16) / 32) * 32);
    if ((!start || at >= start + 8) && (start + rows.length >= total || bottom < start + rows.length - 8)) {
      if (request && Math.abs(request.offset - start) >= size) cancel();
      return;
    }
    if (request && at >= request.offset && bottom < request.offset + size) return;
    if (offset !== start) load({offset});
  }
  function schedule() {
    if (!frame) frame = requestAnimationFrame(scroll);
  }
  async function jump(index) {
    if (scope !== params().toString() || index < 0 || index >= total) return;
    const sequence = ++keySequence;
    if (index < start || index >= start + rows.length) {
      if (!await load({offset:clamp(index - 24), explicit:true}) || sequence !== keySequence) return;
    } else cancel();
    const row = rows[index - start];
    if (!row) return;
    clearSelection();
    anchor = row.dataset.id;
    row.scrollIntoView({block:"center"});
    row.focus({preventScroll:true});
    number.value = "";
    openPaper(anchor);
  }
  positionBar?.addEventListener("submit", event => {
    event.preventDefault();
    const index = Number(number.value) - 1;
    if (!Number.isSafeInteger(index) || index < 0 || index >= total) {
      toast(t("请输入 1 到 {n} 之间的序号").replace("{n}", String(total)));
      number.select();
      return;
    }
    jump(index);
  });
  async function reveal(id) {
    const row = find(id);
    if (row) row.scrollIntoView({block:"nearest"});
    else if (!request || request.offset != null) await refresh(id);
  }
  function search(event) {
    ++keySequence;
    cancel(); clearTimeout(timer); rangeRequest?.abort();
    if (!event.isComposing) timer = setTimeout(() => refresh(), 180);
  }
  async function chooseRange(first, last) {
    const a = find(first), b = find(last);
    let ids;
    if (a && b) {
      const indexes = [a, b].map(row => Number(row.dataset.index)).sort((x, y) => x - y);
      ids = [...rows].filter(row => row.dataset.index >= indexes[0] && row.dataset.index <= indexes[1]).map(row => row.dataset.id);
    } else {
      const p = params(), key = p.toString();
      if (key !== scope) return;
      p.set("first", first); p.set("last", last);
      rangeRequest?.abort();
      const task = rangeRequest = new AbortController();
      try {
        const response = await fetch("/papers/selection?" + p, {signal: task.signal});
        if (!response.ok) throw Error();
        ids = await response.json();
        if (task.signal.aborted || params().toString() !== key) return;
      } catch {
        if (!task.signal.aborted) toast(t("资料加载失败"));
        return;
      }
    }
    chosen = new Set(ids.length ? ids : [last]);
    showSelection();
  }
  query.addEventListener("input", search);
  query.addEventListener("compositionend", search);
  filter.addEventListener("change", () => refresh());
  selectionBar?.querySelector("[data-clear-selection]")?.addEventListener("click", clearSelection);
  scroller.addEventListener("scroll", schedule, {passive:true});
  if (window.ResizeObserver) new ResizeObserver(schedule).observe(scroller);
  list.addEventListener("click", event => {
    const row = event.target.closest(".paper-row");
    if (!row || event.defaultPrevented) return;
    event.preventDefault();
    ++keySequence;
    const id = row.dataset.id;
    rangeRequest?.abort();
    if (event.metaKey || event.ctrlKey) {
      if (!chosen.size && current()) chosen.add(current().dataset.id);
      if (!chosen.delete(id)) chosen.add(id);
      anchor = id;
      showSelection();
    } else if (event.shiftKey && (anchor || list.dataset.selected)) {
      chooseRange(anchor || list.dataset.selected, id);
    } else {
      clearSelection(); anchor = id;
      openPaper(id);
    }
  });
  document.addEventListener("keydown", async e => {
    if (!["ArrowDown", "ArrowUp"].includes(e.key) || e.defaultPrevented || e.isComposing ||
        e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || e.target.isContentEditable ||
        e.target.closest("textarea, input, select, [role=textbox], [role=separator], dialog, .jump, #jot_drawer, [role=tablist]") ||
        document.querySelector("dialog[open], .jump, .welcome, #jot_drawer:not([hidden])")) return;
    const selected = current();
    if (!total || !rows.length) return;
    const next = selected ? Number(selected.dataset.index) + (e.key === "ArrowDown" ? 1 : -1)
      : Math.max(0, Math.min(total - 1, visibleIndex()));
    if (next < 0 || next >= total) return;
    e.preventDefault();
    const sequence = ++keySequence;
    if (next < start || next >= start + rows.length) {
      if (!await load({offset:clamp(next - 24), explicit:true}) || sequence !== keySequence) return;
    }
    const row = rows[next - start];
    if (!row) return;
    clearSelection(); anchor = row.dataset.id;
    openPaper(anchor);
    row.scrollIntoView({block:"nearest"});
    if (e.target.closest(".paper-row")) row.focus({preventScroll:true});
  });
  layout();
  if (new URLSearchParams(location.search).has("id")) current()?.scrollIntoView({block:"nearest"});
  schedule();
  return {params, select, refresh, reveal, clearSelection, selection: () => [...chosen]};
};
