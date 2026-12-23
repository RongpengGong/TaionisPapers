// Keep one position per paper, across different reader sizes and reading sessions.
window.pmReadingProgress = function (root, pagesEl, pageEls, csrf) {
  const pid = root.dataset.paper, embedded = window.self !== window.top;
  const url = "/api/reader/" + pid + "/progress", cacheKey = "papermap.reading." + pid + (root.dataset.supplement ? ".s" + root.dataset.supplement : "");
  let ready = false, engaged = false, timer = 0, pending = null, latest = null, inFlight = null;
  let placedTop = null, restoredAt = 0;

  function position(y = 12) {
    const top = pagesEl.scrollTop + y;
    // Page bottoms are ordered, even with mixed page heights and gaps.
    let page = 0, end = pageEls.length - 1;
    while (page < end) {
      const mid = (page + end) >> 1;
      const el = pageEls[mid];
      if (top <= el.offsetTop + el.offsetHeight) end = mid;
      else page = mid + 1;
    }
    const el = pageEls[page];
    return {page, offset: Math.min(1, Math.max(0, (top - el.offsetTop) / Math.max(1, el.offsetHeight)))};
  }
  function place(pos) {
    const el = pageEls[Math.max(0, Math.min(pageEls.length - 1, pos.page))];
    if (!el) return;
    pagesEl.scrollTop = pos.page === 0 && pos.offset === 0 ? 0 : el.offsetTop + el.offsetHeight * pos.offset - 12;
    placedTop = pagesEl.scrollTop;
  }
  function restore(previous = null) {
    // An iframe can be replaced before its last keepalive request reaches SQLite.
    let saved = {page:Number(root.dataset.resumePage), offset:Number(root.dataset.resumeOffset), at:Number(root.dataset.resumeAt)};
    try {
      const cached = JSON.parse(sessionStorage.getItem(cacheKey));
      if (cached && cached.at > saved.at && Number.isInteger(cached.page) && cached.offset >= 0 && cached.offset <= 1) saved = cached;
    } catch (_) { /* Local storage can be unavailable in a private window. */ }
    // Returning to a parked tab must not undo newer progress in the full
    // reader. The snapshot time belongs to the last interaction, not the swap.
    if (previous && (previous.at || 0) >= (saved.at || 0)) saved = previous;
    restoredAt = saved.at || 0;
    if (restoredAt || saved === previous) place(saved);
  }
  async function send(leaving = false) {
    clearTimeout(timer); timer = 0;
    const pos = pending || (leaving && inFlight);
    if (!pos) return;
    pending = null; inFlight = pos;
    try {
      const response = await fetch(url, {
        method:"POST", headers:{"Content-Type":"application/json"},
        body:JSON.stringify({csrf, ...pos}), keepalive:true
      });
      if (response.ok && embedded && !leaving && latest?.at === pos.at) {
        const data = await response.json();
        if (data.saved) window.parent.postMessage({type:"papermap:reading-progress", recent:data.recent}, location.origin);
      }
    } catch (_) { if (latest?.at === pos.at) pending = pos; }
    finally { if (inFlight === pos) inFlight = null; }
  }
  function record(visibleScroll = false) {
    if (!ready || !engaged || (document.hidden && !visibleScroll) || !pagesEl.clientHeight) return;
    const pos = position();
    if (latest && latest.page === pos.page && Math.abs(latest.offset - pos.offset) < 0.0001) return;
    pos.at = Math.max((latest?.at || 0) + 1, Math.round((performance.timeOrigin + performance.now()) * 1000));
    latest = pending = pos;
    try { sessionStorage.setItem(cacheKey, JSON.stringify(pos)); } catch (_) { /* SQLite still saves the position. */ }
    if (!timer) timer = setTimeout(send, 300);
  }
  function engage(event) {
    if (!event.isTrusted || document.hidden) return;
    engaged = true; record();
  }
  document.addEventListener("pointerdown", engage, {passive:true});
  document.addEventListener("keydown", engage);
  pagesEl.addEventListener("wheel", engage, {passive:true});
  let queued = false;
  pagesEl.addEventListener("scroll", () => {
    if (document.hidden || pagesEl.scrollTop === placedTop) return;  // Restoration and reflow are passive.
    placedTop = null;
    if (queued) return;  // once per frame is plenty
    queued = true;
    (window.requestAnimationFrame || setTimeout)(flushQueued);
  }, {passive:true});
  // A scroll observed while visible can still be queued when the tab is hidden.
  function flushQueued() { if (queued) { queued = false; record(true); } }
  window.addEventListener("pagehide", () => { flushQueued(); send(true); });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) { flushQueued(); send(true); }
    else if (!embedded) { engaged = true; record(); }
  });
  function start() {
    ready = true;
    if (!embedded && !document.hidden) engaged = true;
    record();
  }
  return {position, place, restore, start, get at() { return latest?.at || restoredAt; },
    flush() { flushQueued(); return send(true); }};
};

// Keep the scrollbar and page positions independent of which pages have a DOM
// node. All displayed pages share a width. Gaps stay fixed when zoom changes.
window.pmPageWindow = function (view, sizes) {
  const stack = document.createElement("div");
  stack.style.cssText = "position:relative;margin:0 auto";
  view.style.overflowAnchor = "none";
  view.append(stack);
  const gap = 22, prefix = [0];
  let width = 0, inset = 0;
  const top = i => prefix[i] * width + i * gap;
  const boxes = sizes.map(({w, h}, i) => {
    const ratio = h / w;
    prefix.push(prefix[i] + ratio);
    return {
      get offsetTop() { return inset + top(i); },
      get offsetHeight() { return width * ratio; }
    };
  });
  function resize(w) {
    width = w;
    stack.style.width = w + "px";
    stack.style.height = top(sizes.length) + "px";
    inset = stack.offsetTop;
  }
  function position(el, i) {
    el.style.cssText = "position:absolute;margin:0;left:0;width:100%;top:" + top(i)
      + "px;height:" + boxes[i].offsetHeight + "px";
  }
  function mount(el, i) {
    position(el, i);
    // Inserting before later pages preserves the order of native text ranges.
    let next = stack.firstElementChild;
    while (next && +next.dataset.page < i) next = next.nextElementSibling;
    if (el !== next) stack.insertBefore(el, next);
  }
  return {boxes, mount, resize, position};
};
