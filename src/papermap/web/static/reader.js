// PaperMap PDF reader: pages rendered by the local server (PyMuPDF), an invisible
// word layer for selection, highlights/notes, select-to-translate, outline & search.
(function () {
  const root = document.getElementById("reader"); if (!root) return;
  const pid = root.dataset.paper;
  const studyFrame = window.frameElement?.hasAttribute("data-study-reader") ? window.frameElement : null;
  if (studyFrame) {
    root.classList.add("study-reader");
    const notify = name => studyFrame.dispatchEvent(new CustomEvent(name, {detail:pid}));
    const focusPane = () => {
      if (!studyFrame.closest(".study-sheet")?.classList.contains("active")) notify("pm-study-focus");
    };
    document.addEventListener("pointerdown", focusPane, {passive:true});
    document.addEventListener("focusin", focusPane);
    document.addEventListener("wheel", focusPane, {passive:true});
    document.addEventListener("keydown", event => {
      focusPane();
      if ((event.metaKey || event.ctrlKey) && event.shiftKey && event.key.toLowerCase() === "f") {
        event.preventDefault(); event.stopImmediatePropagation(); notify("pm-study-search");
      } else if (event.key === "Escape" && !document.querySelector("dialog[open]")) notify("pm-study-escape");
    }, true);
  }
  const csrf = document.body.dataset.csrf;
  const pagesEl = document.getElementById("pages");
  const toast = (m, t) => window.pmToast && window.pmToast(m, t);
  const COLORS = {};
  document.querySelectorAll(".dot-btn").forEach(b => COLORS[b.dataset.color] = getComputedStyle(b).getPropertyValue("--c").trim());

  let info = null, zoom = 1, fitWidth = 800, maxWidth = 0;
  const annotations = new Map(), marksByPage = new Map();
  let sheets = null, progress;
  const loaded = new Set();
  if (document.body.classList.contains("bare")) root.classList.add("side-hidden");
  const pageEls = [];
  // Keep a small number of evicted pages' words for scrolling back.
  const recentWords = new Set();
  const ocrButton = document.getElementById("reader_ocr");
  let activeEvidence = null;
  const measure = document.createElement("canvas").getContext("2d");
  measure.font = "100px sans-serif";  // widths scale with the size, so one font serves every word
  const cropId = Number(new URLSearchParams(location.search).get('crop'));
  let crop = null, cropMark = null, saveCrop;
  function showCrop(page, rect) {
    crop = {page, rect};
    cropMark?.remove(); cropMark=document.createElement('div');
    const size=info.pages[page], [l,top,r,b]=rect;
    cropMark.className='region-drag';
    Object.assign(cropMark.style,{position:'absolute',left:l/size.w*100+'%',top:top/size.h*100+'%',width:(r-l)/size.w*100+'%',height:(b-top)/size.h*100+'%',pointerEvents:'none',zIndex:4});
    for(const [x,y] of [[0,0],[1,0],[0,1],[1,1]]){
      const handle=document.createElement('span');
      Object.assign(handle.style,{position:'absolute',left:(x*100)+'%',top:(y*100)+'%',width:'14px',height:'14px',background:'var(--accent,#2563eb)',border:'2px solid white',borderRadius:'50%',transform:'translate(-50%,-50%)',pointerEvents:'auto',cursor:x===y?'nwse-resize':'nesw-resize',touchAction:'none'});
      handle.onpointerdown=event=>{
        event.preventDefault();event.stopPropagation();handle.setPointerCapture(event.pointerId);
        const box=pageEls[page].getBoundingClientRect(),original=[...crop.rect];
        handle.onpointermove=e=>{
          const px=Math.max(0,Math.min(size.w,(e.clientX-box.left)*size.w/box.width));
          const py=Math.max(0,Math.min(size.h,(e.clientY-box.top)*size.h/box.height));
          const next=[...original];
          next[x?2:0]=x?Math.max(original[0]+2,px):Math.min(original[2]-2,px);
          next[y?3:1]=y?Math.max(original[1]+2,py):Math.min(original[3]-2,py);
          crop.rect=next;
          Object.assign(cropMark.style,{left:next[0]/size.w*100+'%',top:next[1]/size.h*100+'%',width:(next[2]-next[0])/size.w*100+'%',height:(next[3]-next[1])/size.h*100+'%'});
        };
        handle.onlostpointercapture=()=>{handle.onpointermove=null};
      };
      cropMark.append(handle);
    }
    pageEls[page].append(cropMark);
    const btn=document.querySelector('#capture-region');
    if(btn.getAttribute('aria-pressed')!=='true') btn.click();
  }
  window.pmRegionTool(pagesEl, (page, rect, preview) => {
    if(cropId) { showCrop(page,rect); return; }
    window.pmEvidence.capture({paper: pid, revision: info.revision, page, rects: [rect], preview, source: "region", quote: ""});
  });

  let parked = false;
  const writes = new Set();
  window.pmReaderFlush = async () => {
    const pending = [...writes];
    await progress?.flush();
    if (pending.length && (await Promise.all(pending)).some(result => !result.ok)) return false;
  };
  if (studyFrame) window.pmStudySaving = () => writes.size > 0 || !!document.querySelector("#evidence-dialog[open]");
  window.pmReaderSnapshot = () => {
    if (!progress || !pageEls.length || !pagesEl.clientHeight) return null;
    progress.flush();
    return {...progress.position(), at:progress.at, zoom, revision:info.revision};
  };
  window.pmReaderPause = paused => {
    parked = paused;
    if (!paused) { requestAnimationFrame(() => relayout(computeFit)); prepareSearch(); }
    else clearTimeout(warmTimer);
  };

  function post(url, body) {
    const saving = !!studyFrame && /\/(annotations|clips)(\/|$)/.test(url);
    const task = send(url, body, saving);
    if (saving) {
      writes.add(task);
      task.finally(() => writes.delete(task));
    }
    return task;
  }
  async function send(url, body, saving) {
    try {
      const data = JSON.stringify({csrf, ...body});
      const r = await fetch(url, {method:"POST", headers:{"Content-Type":"application/json"}, body:data,
        keepalive:saving && data.length < 15000});
      return r.json().catch(() => ({ ok: false, message: "HTTP " + r.status }));
    } catch { return { ok: false, message: t("网络错误") }; }
  }

  // ------------------------------------------------------------ layout
  const ps = i => (fitWidth * zoom) / info.pages[i].w;   // CSS px per PDF point
  function computeFit() {
    const avail = pagesEl.clientWidth - (document.body.classList.contains("bare") ? 28 : 48);
    lastWidth = pagesEl.clientWidth;
    fitWidth = Math.max(300, Math.min(avail, 1100)) * (info.pages[0].w / maxWidth);
  }
  function sizePage(i) {
    const p = info.pages[i], el = pageEls[i], s = ps(i);
    if (sheets) sheets.position(el, i);
    else { el.style.width = p.w * s + "px"; el.style.height = p.h * s + "px"; }
    el.dataset.scale = s;
    if (el.dataset.loaded) {
      const words = el.querySelector(".text-layer").firstElementChild;
      if (words) words.style.transform = `scale(${s})`;
    }
  }
  let sharpenTimer = 0;
  function layout() {
    // Stretch the image already on screen during a gesture. Generate only the
    // final PNG scale once the user pauses, keeping words and marks live.
    clearTimeout(sharpenTimer);
    if (loaded.size) sharpenTimer = setTimeout(() => {
      if (!parked) loaded.forEach(loadImage);
    }, 100);
    if (sheets) {
      sheets.resize(fitWidth * zoom);
      loaded.forEach(sizePage);
      requestWindow();
    } else pageEls.forEach((_, i) => sizePage(i));
    document.getElementById("zoom_label").textContent = Math.round(zoom * 100) + "%";
  }
  function loadImage(i) {
    const el = pageEls[i];
    const want = Math.min(3, Math.max(1, ps(i) * (window.devicePixelRatio || 1)));
    const scale = [1, 1.5, 2, 2.5, 3].reduce((a, b) => Math.abs(b - want) < Math.abs(a - want) ? b : a);
    if (el.dataset.imgScale == scale) return;
    el.dataset.imgScale = scale;
    const pv = new URLSearchParams(location.search).get("pv");
    el.querySelector("img").src = `/api/reader/${pid}/page/${i}.png?scale=${scale}&revision=${encodeURIComponent(info.revision)}${pv ? "&pv=" + encodeURIComponent(pv) : ""}`;
  }
  function cacheOffscreen(el) {
    if (!el._words && !sheets) return;
    recentWords.add(el);
    if (recentWords.size > 16) {
      const oldest = recentWords.values().next().value;
      recentWords.delete(oldest);
      delete oldest._words;
      if (sheets) {
        oldest.remove();
        delete pageEls[+oldest.dataset.page];
      }
    }
  }
  function unloadPage(i) {
    const el = pageEls[i];
    if (!loaded.has(i) || el._recognizing || el.querySelector(".region-drag")) return;
    loaded.delete(i);
    delete el.dataset.loaded; delete el.dataset.imgScale;
    el.querySelector("img").removeAttribute("src");
    el.querySelector(".text-layer").textContent = "";
    el.querySelector(".hl-layer").textContent = "";
    el.querySelector(".flash-layer").textContent = "";
    if (sheets) el.hidden = true;
    cacheOffscreen(el);
  }
  let windowQueued = false;
  function requestWindow() {
    if (!sheets || windowQueued) return;
    windowQueued = true;
    requestAnimationFrame(() => { windowQueued = false; updateWindow(); });
  }
  function updateWindow() {
    if (!sheets || parked || !pagesEl.clientHeight) return;
    const h = pagesEl.clientHeight;
    const keepFirst = progress.position(-4000).page, keepLast = progress.position(h + 4000).page;
    for (const i of loaded) if (i < keepFirst || i > keepLast) unloadPage(i);
    const first = progress.position(-800).page, last = progress.position(h + 800).page;
    for (let i = first; i <= last; i++) if (!loaded.has(i)) loadPage(i);
  }
  function setPageWords(i, result) {
    const el = pageEls[i];
    el._words = result.words;
    el.dataset.source = result.source === "ocr" ? "ocr" : "native";
    // A slow text or OCR result may arrive after the page was evicted.
    if (el.dataset.loaded) {
      buildText(i);
    } else cacheOffscreen(el);
    syncOcrButton();
  }
  async function loadPage(i) {
    const el = pageEls[i] || createPage(i);
    if (!el.dataset.loaded) {
      if (sheets) {
        sheets.mount(el, i);
        el.dataset.scale = ps(i);
        el.hidden = false;
      }
      el.dataset.loaded = "1";
      loaded.add(i);
      recentWords.delete(el);
      loadImage(i);
      if (el._words) buildText(i);
      drawHighlights(i);
    }
    if (el._words || el._loading) return el._loading;
    el._loading = (async () => {
      try {
        const response = await fetch(`/api/reader/${pid}/page/${i}/words?details=1`);
        if (!response.ok) throw Error(t("无法读取本页文字。"));
        const result = await response.json();
        if (!Array.isArray(result.words)) throw Error(t("本页文字暂不可用。"));
        if (pageEls[i] !== el) return;
        setPageWords(i, result);
        if (result.message && !result.words.length && +pageNo.value === i + 1) toast(result.message);
      } catch (error) {
        if (+pageNo.value === i + 1) toast(error.message);
      } finally {
        el._loading = null;
      }
    })();
    return el._loading;
  }
  function syncOcrButton() {
    const page = pageEls[(+pageNo.value || 1) - 1];
    const recognized = page?.dataset.source === "ocr";
    ocrButton.disabled = !page || !!page._recognizing || recognized;
    ocrButton.textContent = page?._recognizing ? t("识别中…") : recognized ? t("本页已识别") : t("识别本页");
  }
  ocrButton.addEventListener("click", async () => {
    const i = Math.min(pageEls.length - 1, Math.max(0, (+pageNo.value || 1) - 1));
    const el = pageEls[i];
    if (!el || el._recognizing) return;
    el._recognizing = true;
    syncOcrButton();
    try {
      await loadPage(i);
      const result = await post(`/api/reader/${pid}/page/${i}/ocr`, {});
      if (!result.ok || !Array.isArray(result.words)) throw Error(result.message || t("识别失败，请重试。"));
      setPageWords(i, result);
      toast(result.message || (result.words.length ? t("本页文字已就绪，可以选中原文摘录。") : t("本页未识别到文字。")));
    } catch (error) {
      toast(error.message);
    } finally {
      el._recognizing = false;
      syncOcrButton(); requestWindow();
    }
  });
  function wordSeparator(current, next) {
    if (!next || current[5] !== next[5]) return "";
    const left = String(current[4]), right = String(next[4]);
    const cjk = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}]/u;
    if ((cjk.test(left.slice(-1)) || /[，。；：？！、）】》”’]$/.test(left)) && cjk.test(right.slice(0, 1))) return "";
    if (/^[，。；：？！、）】》”’.,;:!?%)\]]/.test(right) || /[（【《“‘(\[]$/.test(left)) return "";
    return " ";
  }
  function buildText(i) {
    const el = pageEls[i], layer = el.querySelector(".text-layer");
    layer.innerHTML = "";
    if (!el._words) return;
    // Lay out words once in PDF points. Zoom the whole layer, retaining the selection.
    const frag = document.createElement("div");
    frag.style.cssText = `position:absolute;inset:0;transform-origin:0 0;transform:scale(${ps(i)})`;
    let line = null;
    for (const [index, word] of el._words.entries()) {
      const [x0, y0, x1, y1, text, lk] = word;
      if (line !== null && lk !== line) frag.appendChild(document.createTextNode("\n"));
      line = lk;
      const span = document.createElement("span");
      const h = y1 - y0, w = x1 - x0, fs = h * 0.88;
      span.textContent = text + wordSeparator(word, el._words[index + 1]);
      const natural = (measure.measureText(span.textContent).width * fs / 100) || w;
      span.style.cssText = `left:${x0}px;top:${y0}px;height:${h}px;font-size:${fs}px;transform:scaleX(${w / natural})`;
      frag.appendChild(span);
    }
    layer.appendChild(frag);
  }
  function bounds(i, rect, underline = false, flash = false) {
    // Relative coordinates keep marks attached through resize without touching
    // hundreds of highlight nodes or replacing the user's selected text.
    const {w, h} = info.pages[i], [x, y, right, bottom] = rect;
    const left = x / w * 100, top = y / h * 100;
    const width = (right - x) / w * 100, height = (bottom - y) / h * 100;
    if (underline) return `left:${left}%;top:calc(${bottom / h * 100}% - 2px);width:${width}%;height:2px`;
    if (flash) return `left:calc(${left}% - 3px);top:calc(${top}% - 2px);width:calc(${width}% + 6px);height:calc(${height}% + 4px)`;
    return `left:${left}%;top:${top}%;width:${width}%;height:${height}%`;
  }
  function drawHighlights(i) {
    if (!loaded.has(i)) return;
    const layer = pageEls[i].querySelector(".hl-layer"), fragment = document.createDocumentFragment();
    if (activeEvidence?.page === i) {
      for (const rect of activeEvidence.rects) {
        const mark = document.createElement("div");
        mark.className = "evidence-source-mark" + (activeEvidence.source === "region" ? " region-mark" : "");
        mark.style.cssText = bounds(i, rect);
        fragment.appendChild(mark);
      }
    }
    marksByPage.get(i)?.forEach(a => {
      a.rects.forEach((r, k) => {
        const d = document.createElement("div"), underline = a.style === "underline";
        d.className = "hl"; d.dataset.ann = a.id;
        d.style.cssText = bounds(i, r, underline) + (underline ? ";background:#e0464b;opacity:1"
          : `;background:${COLORS[a.color] || COLORS.yellow}`);
        if (a.note && k === a.rects.length - 1) { d.classList.add("has-note"); d.title = a.note; }
        fragment.appendChild(d);
      });
    });
    layer.replaceChildren(fragment);
  }

  // ------------------------------------------------------------- loading
  function createPage(i) {
    const el = document.createElement("div");
    el.className = "page"; el.dataset.page = i;
    el.innerHTML = `<img decoding="async" draggable="false"><div class="hl-layer"></div><div class="text-layer"></div><div class="flash-layer"></div><span class="page-num">${i + 1}</span>`;
    const img = el.querySelector("img");
    img.alt = `${t("第")} ${i + 1} ${t("页")}`;
    img.onerror = () => { delete el.dataset.imgScale; };
    pageEls[i] = el;
    return el;
  }
  async function init() {
    info = await (await fetch(`/api/reader/${pid}/info?compact=1`)).json();
    info.annotations.forEach(indexMark);
    delete info.annotations;
    ocrButton.hidden = !info.ocr_available;
    document.getElementById("page_total").textContent = info.pages.length;
    pageNo.max = info.pages.length;
    maxWidth = info.pages.reduce((w, p) => Math.max(w, p.w), 0);
    pageEls.length = info.pages.length;
    if (info.pages.length > 48) {
      sheets = window.pmPageWindow(pagesEl, info.pages);
    } else {
      const fragment = document.createDocumentFragment();
      info.pages.forEach((_, i) => fragment.appendChild(createPage(i)));
      pagesEl.appendChild(fragment);
    }
    progress = window.pmReadingProgress(root, pagesEl, sheets?.boxes || pageEls, csrf);
    syncOcrButton();
    const previous = window.frameElement?._pmPosition;
    const valid = previous && previous.revision === info.revision && Number.isInteger(previous.page)
      && previous.page >= 0 && previous.page < info.pages.length && Number.isFinite(previous.offset)
      && previous.offset >= 0 && previous.offset <= 1;
    if (valid && Number.isFinite(previous.zoom)) zoom = Math.max(0.5, Math.min(3, previous.zoom));
    computeFit(); layout();
    if (!sheets) {
      const io = new IntersectionObserver(entries => entries.forEach(e => {
        if (e.isIntersecting) loadPage(+e.target.dataset.page);
      }), {root:pagesEl, rootMargin:"800px 0px"});
      const far = new IntersectionObserver(entries => entries.forEach(e => {
        if (!e.isIntersecting) unloadPage(+e.target.dataset.page);
      }), {root:pagesEl, rootMargin:"4000px 0px"});
      pageEls.forEach(el => { io.observe(el); far.observe(el); });
    }
    renderToc(); renderAnnList();
    const start = Math.max(1, Math.min(info.pages.length, +root.dataset.start || 1));
    const find = (root.dataset.find || "").replace(/"/g, "").trim();
    const params = new URLSearchParams(location.search);
    const evidenceId = params.get("evidence"), updateId = params.get("update");
    if (cropId) {
      const btn=document.querySelector('#capture-region');
      const figures=await (await fetch('/api/figures/'+pid)).json();
      const f=figures.find(item=>item.id===cropId && item.revision===info.revision && item.revision===params.get('revision'));
      if (!f) { toast(t('图表已更新，请刷新页面后重新打开。')); return; }
      btn.textContent=f.label+' · '+t('重新框选');
      saveCrop=document.createElement('button');saveCrop.id='use-figure-crop';saveCrop.textContent=t('使用此选区');btn.after(saveCrop);
      goto(f.page);showCrop(f.page,f.rect);
      saveCrop.onclick=async()=>{
        saveCrop.disabled=true;
        try {
          const result=await post('/api/figure/'+cropId+'/crop',{...crop,revision:f.revision});
          if(!result.ok) throw Error(result.message || t('保存失败'));
          parent.postMessage({crop:cropId},location.origin);
        } catch(error){toast(error.message)} finally {saveCrop.disabled=false}
      };
    } else if (updateId) {
      await openEvidence(`u${updateId}`, start - 1, `/api/reader/${pid}/update/${encodeURIComponent(updateId)}/${encodeURIComponent(params.get("anchor") || "0")}`);
    } else if (evidenceId) {
      await openEvidence(evidenceId, start - 1);
    } else if (find) {  // opened from full-text search: show the hits on that page
      const q = params.get("phrase") === "1" ? find : find.split(/\s+/).sort((a, b) => b.length - a.length)[0];
      searchInput.value = q;
      goto(start - 1);
      search(q, start - 1);
    } else if (root.dataset.start !== "") {
      goto(start - 1);
    } else {
      progress.restore(valid ? previous : null);
    }
    updateWindow();
    progress.start();
    if (!find) prepareSearch();
    if (studyFrame) {
      window.pmStudyLocate = (target, keep) => {
        if (target.revision !== info.revision || !info.pages[target.page]) return false;
        const {page, rects, quote, source} = target;
        relayout(computeFit);
        goto(page, rects[0]);
        for (const rect of rects.slice(1)) flash(page, rect);
        if (rects.length) {
          const left = pageEls[page].getBoundingClientRect().left - pagesEl.getBoundingClientRect().left;
          const scale = ps(page);
          if (left + rects[0][0] * scale < 0 || left + rects[0][2] * scale > pagesEl.clientWidth) {
            pagesEl.scrollLeft += left + rects[0][0] * scale - 24;
          }
          if (keep && quote) window.pmEvidence.capture({
            paper:pid, revision:info.revision, page, rects, quote, source:source === "ocr" ? "ocr" : "native"
          });
        }
        return true;
      };
      studyFrame.dispatchEvent(new CustomEvent("pm-study-ready", {detail:pid}));
    }
  }

  window.pmGotoPage = i => goto(i);
  const versionSel = document.getElementById("pdf_version");
  versionSel && versionSel.addEventListener("change", () => {
    const u = new URL(location.href); u.searchParams.set("pv", versionSel.value);
    ["evidence", "update", "anchor", "page"].forEach(k => u.searchParams.delete(k)); location.href = u.href;
  });
  try {  // "Ask AI" only when the reader sits in the paper panel next to the chat
    const ask = document.querySelector('#sel_toolbar [data-act="ask"]');
    if (ask && window.parent !== window && window.parent.pmChatAsk) ask.hidden = false;
  } catch (err) { /* cross-origin parent */ }
  function goto(i, rect) {
    const el = (sheets?.boxes || pageEls)[i]; if (!el) return;
    const s = ps(i);
    pagesEl.scrollTop = el.offsetTop - 12 + (rect ? Math.max(0, rect[1] * s - 120) : 0);
    if (sheets) { loadPage(i); requestWindow(); }
    if (rect) flash(i, rect);
  }
  async function openEvidence(id, fallbackPage, url) {
    const notice = document.getElementById("evidence_location");
    const status = document.getElementById("evidence_location_text");
    notice.hidden = false;
    try {
      const response = await fetch(url || `/api/reader/${pid}/evidence/${encodeURIComponent(id)}`);
      const entry = await response.json();
      if (!response.ok || !entry.ok) throw Error(typeof entry.detail === "string" ? entry.detail : t("原文位置已不可用。"));
      const shownPv = new URLSearchParams(location.search).get("pv");
      if (entry.pv && String(entry.pv) !== shownPv) {  // taken from another version of this paper: open that one
        const u = new URL(location.href); u.searchParams.set("pv", entry.pv); location.replace(u.href); return;
      }
      activeEvidence = entry;
      const rect = entry.rects[0];
      if (entry.back) document.getElementById("evidence_location_back").textContent = t("返回论文");
      document.getElementById("evidence_location_back").href = entry.back || `/evidence?question=${entry.question_id}#evidence-${encodeURIComponent(id)}`;
      status.textContent = `${url ? "已定位更新卡原句" : "已定位证据"} ${t("· 第")} ${entry.page + 1} ${t("页")}`;
      drawHighlights(entry.page);
      goto(entry.page, rect);
      const left = pageEls[entry.page].getBoundingClientRect().left - pagesEl.getBoundingClientRect().left;
      const s = ps(entry.page);
      if (left + rect[0] * s < 0 || left + rect[2] * s > pagesEl.clientWidth) {
        pagesEl.scrollLeft += left + rect[0] * s - 24;
      }
    } catch (error) {
      activeEvidence = null;
      goto(fallbackPage);
      status.textContent = error.message;
    }
  }
  document.getElementById("evidence_location_close").addEventListener("click", () => {
    const page = activeEvidence?.page;
    activeEvidence = null;
    if (page !== undefined) drawHighlights(page);
    document.getElementById("evidence_location").hidden = true;
  });
  function flash(i, r) {
    const layer = pageEls[i].querySelector(".flash-layer");
    const d = document.createElement("div"); d.className = "flash";
    d.style.cssText = bounds(i, r, false, true);
    layer.appendChild(d); setTimeout(() => d.remove(), 2200);
  }

  // ----------------------------------------------------------- page / zoom
  const pageNo = document.getElementById("page_no");
  let scrollQueued = false, shownPage = -1;
  pagesEl.addEventListener("scroll", () => {
    if (!bar.hidden) hideToolbar();
    if (scrollQueued) return;
    scrollQueued = true;
    requestAnimationFrame(() => {
      scrollQueued = false;
      updateWindow();
      const boxes = sheets?.boxes || pageEls;
      const mid = pagesEl.scrollTop + pagesEl.clientHeight / 3;
      let lo = 0, hi = pageEls.length - 1;
      while (lo < hi) { const m = (lo + hi + 1) >> 1; if (boxes[m].offsetTop <= mid) lo = m; else hi = m - 1; }
      if (lo === shownPage) return;
      shownPage = lo;
      if (document.activeElement !== pageNo) pageNo.value = lo + 1;
      syncOcrButton();
    });
  }, { passive: true });
  pageNo.addEventListener("change", () => {
    if (!pageEls.length) return;
    const entered = Number.isFinite(pageNo.valueAsNumber) ? Math.round(pageNo.valueAsNumber) : shownPage + 1;
    const page = Math.max(1, Math.min(pageEls.length, entered));
    pageNo.value = page;
    goto(page - 1);
    syncOcrButton();
  });
  function relayout(update) {
    if (!info || !pageEls.length) return;
    const position = progress.position();
    update(); layout(); progress.place(position);
  }
  function setZoom(z) {
    relayout(() => { zoom = Math.max(0.5, Math.min(3, z)); });
  }
  // Ctrl/⌘ + mouse wheel, trackpad pinch (Chromium/Edge send it as ctrl+wheel,
  // WebKit as gesture events): zoom around the pointer, batched per frame.
  let pendingZoom = null, anchor = null;
  function zoomAt(z, clientX, clientY) {
    z = Math.max(0.5, Math.min(3, z));
    if (!anchor) anchor = { clientX, clientY };
    if (pendingZoom === null) requestAnimationFrame(() => {
      const a = anchor, target = pendingZoom;
      pendingZoom = null; anchor = null;
      if (!info || !pageEls.length || Math.abs(target - zoom) < 0.001) return;
      // Page gaps, margins and centering don't scale. Anchor to a point on the
      // actual paper, not the top of the document (drift grows on later pages).
      const view = pagesEl.getBoundingClientRect();
      const i = progress.position(a.clientY - view.top).page;
      if (sheets && !loaded.has(i)) loadPage(i);
      const page = pageEls[i];
      const before = page.getBoundingClientRect();
      const x = (a.clientX - before.left) / before.width;
      const y = (a.clientY - before.top) / before.height;
      zoom = target; layout();
      const after = page.getBoundingClientRect();
      pagesEl.scrollLeft += after.left + x * after.width - a.clientX;
      pagesEl.scrollTop += after.top + y * after.height - a.clientY;
    });
    pendingZoom = z;
  }
  pagesEl.addEventListener("wheel", e => {
    if (!(e.ctrlKey || e.metaKey)) return;
    e.preventDefault();
    const dy = e.deltaMode === 1 ? e.deltaY * 16 : e.deltaY;
    const base = pendingZoom === null ? zoom : pendingZoom;
    zoomAt(base * Math.exp(-Math.max(-60, Math.min(60, dy)) * 0.004), e.clientX, e.clientY);
  }, { passive: false });
  let gestureStart = 1;
  pagesEl.addEventListener("gesturestart", e => { e.preventDefault(); gestureStart = zoom; });
  pagesEl.addEventListener("gesturechange", e => { e.preventDefault(); zoomAt(gestureStart * e.scale, e.clientX, e.clientY); });
  pagesEl.addEventListener("gestureend", e => e.preventDefault());
  document.getElementById("zoom_in").onclick = () => setZoom(zoom + 0.15);
  document.getElementById("zoom_out").onclick = () => setZoom(zoom - 0.15);
  document.getElementById("zoom_fit").onclick = () => relayout(() => { computeFit(); zoom = 1; });
  document.getElementById("toggle_side").onclick = () => {
    root.classList.toggle("side-hidden"); requestAnimationFrame(() => relayout(computeFit));
  };
  let resizeT, lastWidth = 0;
  function onResize() {
    if (parked || !info || !pagesEl.clientWidth) return;
    requestWindow();
    if (lastWidth === pagesEl.clientWidth) return;
    lastWidth = pagesEl.clientWidth;
    clearTimeout(resizeT);
    resizeT = setTimeout(() => { if (!parked) relayout(computeFit); }, 100);
  }
  window.addEventListener("resize", onResize);
  if (window.ResizeObserver) new ResizeObserver(onResize).observe(pagesEl);
  document.addEventListener("keydown", e => {
    if (!(e.metaKey || e.ctrlKey)) return;
    if (e.key === "=" || e.key === "+") { e.preventDefault(); setZoom(zoom + 0.15); }
    if (e.key === "-") { e.preventDefault(); setZoom(zoom - 0.15); }
    if (e.key === "f") { e.preventDefault(); showSide("search"); document.getElementById("search_q").focus(); }
  });

  // ---------------------------------------------------------------- sidebar
  function showSide(name) {
    root.classList.remove("side-hidden");
    document.querySelectorAll("[data-rs]").forEach(b => b.classList.toggle("active", b.dataset.rs === name));
    document.querySelectorAll("[data-rs-body]").forEach(b => b.hidden = b.dataset.rsBody !== name);
  }
  document.querySelectorAll("[data-rs]").forEach(b => b.addEventListener("click", () => showSide(b.dataset.rs)));
  function esc(s) { const d = document.createElement("div"); d.textContent = s; return d.innerHTML; }
  function renderToc() {
    const toc = document.getElementById("toc");
    if (!info.toc.length) { toc.innerHTML = `<p class="muted small pad">${t("这个 PDF 没有目录。")}</p>`; return; }
    toc.innerHTML = info.toc.map(t => `<a href="#" class="toc-item" style="--lvl:${t.level - 1}" data-page="${t.page - 1}">${esc(t.title)}<i>${t.page}</i></a>`).join("");
  }
  document.getElementById("toc").addEventListener("click", e => {
    const a = e.target.closest(".toc-item"); if (!a) return; e.preventDefault(); goto(+a.dataset.page);
  });
  const searchInput = document.getElementById("search_q"), results = document.getElementById("search_results");
  const searchNav = document.getElementById("search_nav"), searchRange = document.getElementById("search_range");
  const previousHit = document.getElementById("search_prev"), nextHit = document.getElementById("search_next");
  const backHits = document.getElementById("search_back"), moreHits = document.getElementById("search_more");
  const pageSize = 60;
  let searchRequest = null, hits = [], phrase = "", currentHit = -1, firstRow = 0, progressText = "";
  let warmTimer, lastWarm = 0;
  function prepareSearch(delay = 600) {
    clearTimeout(warmTimer);
    warmTimer = setTimeout(() => {
      if (!info || parked || document.hidden || !pagesEl.clientHeight || searchRequest || Date.now()-lastWarm < 90000) return;
      lastWarm = Date.now();
      fetch(`/api/reader/${pid}/prepare-search`, {headers:{"X-PaperMap-Revision":info.revision}}).catch(() => {});
    }, delay);
  }
  function searchable(q) {
    return [...q].length >= 2 || /^[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u{20000}-\u{323af}]$/u.test(q);
  }
  function clearSearch() {
    searchRequest?.abort();
    searchRequest = null;
    hits = []; phrase = ""; currentHit = -1; firstRow = 0; progressText = "";
    results.textContent = "";
    if (searchNav) searchNav.hidden = searchRange.hidden = true;
  }
  function drawHits(reveal = false) {
    const n = hits.length, end = Math.min(firstRow + pageSize, n);
    if (searchNav) {
      searchNav.hidden = !n && !progressText;
      const label = currentHit < 0 ? "" : `${currentHit + 1} / `;
      document.getElementById("search_count").textContent =
        (n ? `${label}${n} ${t("处")}` : "") + (progressText ? (n ? " · " : "") + progressText : "");
      previousHit.disabled = !n || (!!progressText && currentHit <= 0);
      nextHit.disabled = !n || (!!progressText && currentHit === n - 1);
      searchRange.hidden = n <= pageSize;
      backHits.disabled = firstRow === 0;
      moreHits.disabled = end >= n;
      document.getElementById("search_window").textContent = `${firstRow + 1}–${end} / ${n}`;
    }
    if (!n) {
      results.textContent = "";
      if (!progressText) results.innerHTML = `<p class="muted small pad">${t("没有找到。")}</p>`;
      return;
    }
    // Append only the visible slice. Do not steal focus or reset scroll as later pages arrive.
    if (+results.firstElementChild?.dataset.k !== firstRow) {
      results.textContent = "";
      results.scrollTop = 0;
    }
    const start = firstRow + results.childElementCount;
    if (start < end) results.insertAdjacentHTML("beforeend", hits.slice(start, end).map((h, k) =>
      `<a href="#" class="hit" data-k="${start + k}"><b>p.${h.page + 1}</b> ${esc(h.context)}</a>`).join(""));
    const active = results.children[currentHit - firstRow];
    const old = results.querySelector("[aria-current]");
    if (old !== active) {
      old?.removeAttribute("aria-current");
      active?.setAttribute("aria-current", "true");
    }
    if (active && reveal) active.scrollIntoView({block:"nearest"});
  }
  function jumpHit(k) {
    if (!hits[k]) return;
    currentHit = k;
    firstRow = Math.floor(k / pageSize) * pageSize;
    drawHits(true);
    goto(hits[k].page, hits[k].rect);
  }
  function stepHit(delta) {
    const n = hits.length;
    if (!n) return;
    const k = currentHit < 0 ? (delta > 0 ? 0 : -1) : currentHit + delta;
    if (progressText && (k < 0 || k >= n)) return; // wrap only once the real end is known
    jumpHit((k + n) % n);
  }
  async function search(q, targetPage) {
    clearTimeout(warmTimer);
    clearSearch();
    if (!searchable(q)) return;
    phrase = q;
    const request = searchRequest = new AbortController();
    const top = pagesEl.scrollTop;
    let complete = false, changed = false;
    progressText = t("搜索中…");
    drawHits();
    function receive(batch) {
      if (request.signal.aborted) return;
      if (batch?.error === "revision") changed = true;
      if (complete || !Array.isArray(batch?.hits) || typeof batch.done !== "boolean") throw Error();
      const start = hits.length;
      for (const hit of batch.hits) hits.push(hit);
      complete = batch.done;
      progressText = complete ? "" : `${t("搜索中…")} ${batch.scanned}/${batch.pages}`;
      if (currentHit < 0 && pagesEl.scrollTop === top) {
        const pos = batch.hits.findIndex(h => targetPage === undefined || h.page === targetPage);
        if (pos >= 0) {
          jumpHit(start + pos);
          if (targetPage !== undefined) {
            for (const hit of batch.hits.slice(pos + 1)) if (hit.page === targetPage) flash(hit.page, hit.rect);
          }
          return;
        }
      }
      drawHits();
    }
    try {
      const accept = typeof ReadableStream === "function" && typeof TextDecoder === "function"
        ? "application/x-ndjson" : "application/json";
      const response = await fetch(`/api/reader/${pid}/search?q=${encodeURIComponent(q)}`,
        {signal:request.signal, headers:{"X-PaperMap-Revision":info.revision, Accept:accept}});
      if (request.signal.aborted) return;
      changed = response.status === 409;
      if (!response.ok) throw Error();
      if (response.headers?.get("content-type")?.includes("application/x-ndjson")) {
        const stream = response.body.getReader(), decoder = new TextDecoder();
        let pending = "";
        try {
          while (!request.signal.aborted) {
            const {done, value} = await stream.read();
            if (done) break;
            const lines = (pending + decoder.decode(value, {stream:true})).split("\n");
            pending = lines.pop();
            for (const line of lines) if (line) receive(JSON.parse(line));
          }
          if (!complete || pending) throw Error();
        } finally {
          if (!complete) stream.cancel().catch(() => {});
          stream.releaseLock();
        }
      } else {
        receive({hits:await response.json(), done:true});
      }
    } catch {
      if (!request.signal.aborted) {
        clearSearch();
        results.textContent = changed ? t("PDF 版本已更换，请重新打开论文并选取原文。") : t("资料加载失败");
      }
    } finally {
      if (searchRequest === request) searchRequest = null;
    }
  }
  searchInput.addEventListener("input", clearSearch);
  searchInput.addEventListener("focus", () => prepareSearch(0));
  searchInput.addEventListener("keydown", e => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === "Escape") {
      e.preventDefault(); searchInput.value = ""; clearSearch(); return;
    }
    const q = searchInput.value.trim();
    if (e.key !== "Enter" || !searchable(q)) return;
    e.preventDefault();
    if (q === phrase && (searchRequest || hits.length)) stepHit(e.shiftKey ? -1 : 1);
    else search(q);
  });
  document.addEventListener("keydown", e => {
    if (!hits.length || e.isComposing || !(e.metaKey || e.ctrlKey) || e.key.toLowerCase() !== "g") return;
    e.preventDefault(); showSide("search"); stepHit(e.shiftKey ? -1 : 1);
  });
  previousHit?.addEventListener("click", () => stepHit(-1));
  nextHit?.addEventListener("click", () => stepHit(1));
  backHits?.addEventListener("click", () => { firstRow -= pageSize; drawHits(); });
  moreHits?.addEventListener("click", () => { firstRow += pageSize; drawHits(); });
  results.addEventListener("click", e => {
    const a = e.target.closest(".hit"); if (!a) return;
    e.preventDefault(); jumpHit(+a.dataset.k);
  });
  window.addEventListener("pagehide", () => { clearTimeout(warmTimer); if (searchRequest) clearSearch(); });
  function indexMark(mark) {
    annotations.set(mark.id, mark);
    if (!marksByPage.has(mark.page)) marksByPage.set(mark.page, new Map());
    marksByPage.get(mark.page).set(mark.id, mark);
  }
  const annList = document.getElementById("ann_list"), annRows = new Map();
  let nextMark = null;
  const moreMarks = new IntersectionObserver(entries => {
    if (entries.some(e => e.isIntersecting)) appendMarks();
  }, {root:annList.parentElement, rootMargin:"400px 0px"});
  function annRow(a) {
    const row = document.createElement("a");
    row.href = "#"; row.className = "ann-item"; row.dataset.id = a.id;
    row.innerHTML = `<span class="ann-dot" style="background:${COLORS[a.color]}"></span><b>p.${a.page + 1}</b> ${esc((a.text || "").slice(0, 140))}${a.note ? `<span class="ann-note">${esc(a.note)}</span>` : ""}`;
    annRows.set(a.id, row);
    return row;
  }
  function appendMarks() {
    moreMarks.disconnect();
    const rows = document.createDocumentFragment();
    for (let n = 0; nextMark && n < 80; n++) {
      const item = nextMark.next();
      if (item.done) { nextMark = null; break; }
      rows.append(annRow(item.value));
    }
    annList.append(rows);
    if (nextMark && annList.lastElementChild) moreMarks.observe(annList.lastElementChild);
  }
  function renderAnnList() {
    document.getElementById("ann_count").textContent = annotations.size || "";
    annRows.clear();
    annList.innerHTML = annotations.size ? ""
      : `<p class="muted small pad">${t("还没有标注。选中文字后点颜色即可高亮。")}</p>`;
    nextMark = annotations.values();
    appendMarks();
  }
  function updateMark(mark) {
    drawHighlights(mark.page);
    const row = annRows.get(mark.id);
    if (row) {
      const last = nextMark && row === annList.lastElementChild;
      row.replaceWith(annRow(mark));
      if (last) { moreMarks.disconnect(); moreMarks.observe(annList.lastElementChild); }
    }
  }
  function removeMark(mark) {
    annotations.delete(mark.id);
    const group = marksByPage.get(mark.page);
    group.delete(mark.id);
    if (!group.size) marksByPage.delete(mark.page);
    const row = annRows.get(mark.id), last = row === annList.lastElementChild;
    row?.remove(); annRows.delete(mark.id);
    if (!annotations.size) renderAnnList();
    else {
      document.getElementById("ann_count").textContent = annotations.size;
      if (last && nextMark) appendMarks();
    }
    drawHighlights(mark.page);
  }
  document.getElementById("ann_list").addEventListener("click", e => {
    const a = e.target.closest(".ann-item"); if (!a) return; e.preventDefault();
    const ann = annotations.get(+a.dataset.id);
    if (ann) goto(ann.page, ann.rects[0]);
  });

  // --------------------------------------------------------------- selection
  const bar = document.getElementById("sel_toolbar");
  let selInfo = null;
  function hideToolbar() { bar.hidden = true; }
  function currentSelection() {
    const sel = window.getSelection();
    if (!sel || sel.isCollapsed || !sel.rangeCount) return null;
    const range = sel.getRangeAt(0);
    const node = range.startContainer.nodeType === 1 ? range.startContainer : range.startContainer.parentElement;
    const pageEl = node && node.closest(".page");
    if (!pageEl || !pagesEl.contains(pageEl)) return null;
    const i = +pageEl.dataset.page, s = ps(i), box = pageEl.getBoundingClientRect();
    const rects = [];
    for (const r of range.getClientRects()) {
      if (r.width < 1 || r.height < 1) continue;
      if (r.bottom < box.top || r.top > box.bottom) continue;  // only the first page of a cross-page selection
      const x0 = (r.left - box.left) / s, y0 = (r.top - box.top) / s, x1 = (r.right - box.left) / s, y1 = (r.bottom - box.top) / s;
      // Merge adjacent glyph and element boxes without bridging separate PDF columns.
      const cy = (y0 + y1) / 2, h = y1 - y0;
      const line = rects.find(l => Math.abs((l[1] + l[3]) / 2 - cy) < Math.min(h, l[3] - l[1]) * 0.5
        && x0 <= l[2] + h * 0.6 && x1 >= l[0] - h * 0.6);
      if (line) { line[0] = Math.min(line[0], x0); line[1] = Math.min(line[1], y0); line[2] = Math.max(line[2], x1); line[3] = Math.max(line[3], y1); }
      else rects.push([x0, y0, x1, y1]);
    }
    const endNode = range.endContainer.nodeType === 1 ? range.endContainer : range.endContainer.parentElement;
    const crossPage = !pageEl.contains(endNode);
    // Selection.toString() can drop separators between absolutely positioned PDF lines.
    // The DOM range retains the text layer's explicit line breaks, including between columns.
    const quote = range.toString().trim();
    const text = quote.replace(/\s+/g, " ");
    return rects.length && quote ? {page: i, rects, text, quote, crossPage, end: range.getBoundingClientRect()} : null;
  }
  pagesEl.addEventListener("mouseup", () => setTimeout(() => {
    selInfo = currentSelection();
    if (!selInfo) { hideToolbar(); return; }
    bar.hidden = false;
    const r = selInfo.end;
    bar.style.left = Math.max(8, Math.min(innerWidth - bar.offsetWidth - 8, r.left + r.width / 2 - bar.offsetWidth / 2)) + "px";
    bar.style.top = (r.top > 60 ? r.top - bar.offsetHeight - 8 : r.bottom + 8) + "px";
  }, 10));
  document.addEventListener("mousedown", e => { if (!bar.contains(e.target) && !e.target.closest(".page")) hideToolbar(); });

  const saving = new WeakSet();
  async function addAnnotation(color, note = "", selection = selInfo) {
    if (!selection || saving.has(selection)) return;
    const {page, rects, text} = selection;
    saving.add(selection);
    const j = await post(`/api/reader/${pid}/annotations`, { page, rects, text, color, note, revision:info.revision });
    saving.delete(selection);
    if (!j.ok) { toast(j.message || t("保存失败")); return; }
    const mark = j.mark || {id:j.id, page, rects, text, color, note};
    indexMark(mark);
    drawHighlights(page);
    document.getElementById("ann_count").textContent = annotations.size;
    if (annotations.size === 1) renderAnnList();
    else if (!nextMark) annList.append(annRow(mark));
    if (selInfo === selection) { window.getSelection().removeAllRanges(); hideToolbar(); }
  }
  bar.addEventListener("mousedown", e => e.preventDefault());  // keep the selection
  bar.addEventListener("click", async e => {
    const b = e.target.closest("button"); if (!b || !selInfo) return;
    if (b.dataset.act === "evidence") {
      if (selInfo.crossPage) { toast(t("请按页摘录，以便准确定位每段原文。")); return; }
      const selection = selInfo;
      hideToolbar();
      window.pmEvidence.capture({
        paper: pid, revision: info.revision, page: selection.page, rects: selection.rects,
        quote: selection.quote, source: pageEls[selection.page]?.dataset.source || "native",
      });
      return;
    }
    if (b.dataset.color) return addAnnotation(b.dataset.color);
    if (b.dataset.act === "copy") { navigator.clipboard && navigator.clipboard.writeText(selInfo.text); toast(t("已复制")); hideToolbar(); }
    if (b.dataset.act === "note") {
      const keep = selInfo;
      const note = await window.pmDialog(t("批注："), { input: true, okText: t("保存") });
      if (note) addAnnotation("yellow", note, keep);
    }
    if (b.dataset.act === "translate") translateSelection();
    if (b.dataset.act === "clip") {
      const keep = selInfo; hideToolbar(); window.getSelection().removeAllRanges();
      const r = await post("/api/clips", { text: keep.text, paper_id: +pid, page: keep.page, source: "pdf",
                                           url: `/reader/${pid}?page=${keep.page + 1}` });
      toast(r.ok ? t("已收藏到收藏簿") : (r.message || t("操作失败")));
    }
    if (b.dataset.act === "ask") {
      const keep = selInfo; hideToolbar(); window.getSelection().removeAllRanges();
      try { window.parent.pmChatAsk(pid, keep.text, keep.page + 1); } catch (err) { /* not embedded */ }
    }
  });

  // ------------------------------------------------------- select-to-translate
  const pop = document.getElementById("tr_popup");
  const copyTr = document.getElementById("tr_copy"), saveTr = document.getElementById("tr_save");
  let lastTr = null, translationRequest = 0;
  function closeTranslation() {
    translationRequest++;
    lastTr = null;
    pop.hidden = true;
  }
  async function translateSelection() {
    const request = ++translationRequest;
    lastTr = null;
    copyTr.disabled = saveTr.disabled = true;
    const keep = selInfo; hideToolbar();
    const r = keep.end;
    pop.hidden = false;
    pop.style.left = Math.max(8, Math.min(innerWidth - 440, r.left)) + "px";
    pop.style.top = Math.min(innerHeight - 220, r.bottom + 10) + "px";
    document.getElementById("tr_text").textContent = t("翻译中…"); document.getElementById("tr_model").textContent = "";
    let j = await post("/api/translate-text", { text: keep.text, paper_id: +pid });
    if (request !== translationRequest) return;
    if (j.need_ack) {
      const accepted = await window.pmDialog(t("使用 bilibili 免费翻译时，选中的文字会发送到 B 站的服务器（index-translate.bilibili.com）。确定继续？以后不再询问。"), { okText: t("继续") });
      if (request !== translationRequest) return;
      if (!accepted) { closeTranslation(); return; }
      j = await post("/api/translate-text", { text: keep.text, paper_id: +pid, ack: true });
      if (request !== translationRequest) return;
    }
    document.getElementById("tr_text").textContent = j.ok ? j.translation : (j.message || t("翻译失败"));
    document.getElementById("tr_model").textContent = j.ok ? j.model : "";
    lastTr = j.ok ? { sel: keep, text: j.translation } : null;
    copyTr.disabled = saveTr.disabled = !lastTr;
  }
  document.getElementById("tr_close").onclick = closeTranslation;
  copyTr.onclick = () => { if (lastTr) { navigator.clipboard && navigator.clipboard.writeText(lastTr.text); toast(t("已复制译文")); } };
  saveTr.onclick = () => { if (lastTr) { addAnnotation("blue", lastTr.text, lastTr.sel); closeTranslation(); } };

  // ------------------------------------------------- click a highlight to edit
  pagesEl.addEventListener("click", e => {
    if (!window.getSelection().isCollapsed) return;
    const page = e.target.closest(".page"); if (!page) return;
    const i = +page.dataset.page, s = ps(i), box = page.getBoundingClientRect();
    const x = (e.clientX - box.left) / s, y = (e.clientY - box.top) / s;
    const a = Array.from(marksByPage.get(i)?.values() || []).find(an => an.rects.some(r => x >= r[0] && x <= r[2] && y >= r[1] && y <= r[3]));
    if (!a) return;
    const recolor = c => async () => { if ((await post(`/api/annotations/${a.id}/update`, { color: c })).ok) { a.color = c; updateMark(a); } };
    window.pmMenu(e.clientX, e.clientY, [
      { label: (a.note ? t("批注：") + a.note : a.text || "").slice(0, 60) },
      { text: a.note ? t("编辑批注…") : t("添加批注…"), run: async () => {
        const n = await window.pmDialog(t("批注："), { input: true, value: a.note || "", okText: t("保存") });
        if (n !== null && (await post(`/api/annotations/${a.id}/update`, { note: n })).ok) { a.note = n; updateMark(a); }
      } },
      { text: t("改成黄色"), run: recolor("yellow") }, { text: t("改成绿色"), run: recolor("green") },
      { text: t("改成蓝色"), run: recolor("blue") }, { text: t("改成粉色"), run: recolor("pink") },
      "-",
      { text: t("删除标注"), danger: true, run: async () => {
        if ((await post(`/api/annotations/${a.id}/delete`, {})).ok) { removeMark(a); }
      } },
    ]);
  });

  // Right-click where nothing is selected: swap in the user's own PDF, or show this PDF in Finder.
  root.addEventListener("contextmenu", e => {
    if (!window.getSelection().isCollapsed || e.target.closest("input, textarea, select, #sel_toolbar")) return;
    e.preventDefault();
    const pv = new URLSearchParams(location.search).get("pv");
    const mac = /Mac/i.test(navigator.platform || navigator.userAgent);
    const items = [{ text: mac ? t("在访达中显示这个 PDF") : t("在资源管理器中显示这个 PDF"), run: () =>
      post(`/paper/${pid}/reveal`, { pv: pv ? +pv : null }) }];
    if (!root.dataset.supplement) items.unshift({ text: t("用另一个 PDF 替换…"), run: pickReplacement });
    window.pmMenu(e.clientX, e.clientY, items);
  });
  function pickReplacement() {
    const input = document.createElement("input");
    input.type = "file"; input.accept = "application/pdf,.pdf"; input.hidden = true;
    document.body.appendChild(input);
    input.addEventListener("change", async () => {
      const file = input.files && input.files[0]; input.remove();
      if (!file) return;
      const form = new FormData();
      form.append("csrf", csrf); form.append("file", file, file.name);
      toast(t("正在换成新的 PDF…"));
      const send = async () => {
        try { return await (await fetch(`/paper/${pid}/replace-pdf`, { method: "POST", body: form })).json(); }
        catch (_) { return { ok: false, message: t("网络错误") }; }
      };
      let j = await send();
      if (!j.ok && j.confirm) {  // a check failed: the user's choice wins if they confirm
        if (!(await window.pmDialog(j.message + "\n\n" + t("确定用这个 PDF 替换吗？原来的 PDF 会保留为另一个版本。"), { okText: t("仍然替换") }))) return;
        form.append("force", "1");
        toast(t("正在换成新的 PDF…"));
        j = await send();
      }
      if (!j.ok) { toast(j.message || t("操作失败")); return; }
      toast(j.message);
      const url = new URL(location.href); url.searchParams.delete("pv"); url.searchParams.delete("page");
      setTimeout(() => location.replace(url.href), 900);
    }, { once: true });
    input.click();
  }

  if (studyFrame) init().catch(() => {
    studyFrame.dispatchEvent(new CustomEvent("pm-study-error", {detail:pid}));
  });
  else init();
})();
