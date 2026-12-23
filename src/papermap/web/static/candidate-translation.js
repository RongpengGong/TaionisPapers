// Both feeds use the same local cache. Update in place without closing a user's open abstract.
(() => {
  const note = document.getElementById("tr-tr-note");
  if (!note) return;
  const root = note.closest("#tracking,#signals");
  const progress = note.querySelector("[data-tr-running]");
  const retry = note.querySelector("[data-tr-retry]");
  const button = retry.querySelector("button");
  const missing = () => Array.from(root.querySelectorAll("[data-tr-pending]"), n => n.closest("[data-cand]"));
  function status(running) {
    const pending = missing().length > 0;
    progress.hidden = !running || !pending;
    retry.hidden = running || !pending || note.dataset.retry !== "1";
    note.hidden = note.dataset.compact === "1" && progress.hidden && retry.hidden;
    button.disabled = running;
  }
  function fill(card, value) {
    const title = card.querySelector("[data-tr-title]");
    if (!value || !title || value.sig !== title.dataset.trSig || !value.title) return;
    title.textContent = value.title;
    const jump = root.querySelector('[data-digest-jump="' + card.dataset.cand + '"]');
    if (jump) jump.textContent = value.title;
    title.hidden = false;
    const source = card.querySelector("[data-abs-orig]");
    if (source) {
      if (!value.abstract) return;
      const translation = document.createElement("p");
      translation.className = "tr-abs-tr";
      translation.dataset.trAbs = "";
      translation.textContent = value.abstract;
      translation.lang = title.lang;
      const original = document.createElement("details");
      original.className = "tr-abs-orig";
      const label = document.createElement("summary");
      label.className = "small muted";
      label.textContent = t("原文");
      // Keep the text someone has already started reading visible.
      original.open = source.closest("details").open;
      source.removeAttribute("data-abs-orig");
      source.before(translation, original);
      original.append(label, source);
    }
    title.removeAttribute("data-tr-pending");
  }
  async function poll() {
    try {
      for (let attempt = 0; attempt < 200; ++attempt) {
        const cards = missing();
        if (!cards.length) break;
        const ids = cards.map(c => c.dataset.cand).join(",");
        const r = await fetch("/api/tracking/translations?ids=" + ids, {cache:"no-store"});
        if (!r.ok) break;
        const {items, running} = await r.json();
        for (const card of cards) fill(card, items[card.dataset.cand]);
        if (!running || !missing().length) break;
        status(true);
        await new Promise(resolve => setTimeout(resolve, 1800));
      }
    } catch { /* Offline: keep the original and allow an explicit retry. */ }
    finally { status(false); }
  }
  button.addEventListener("click", async () => {
    const ids = missing().map(c => Number(c.dataset.cand));
    if (button.disabled || !ids.length) return;
    status(true);
    try {
      const r = await window.pmApi("/api/tracking/translate", {ids});
      if (!r.ok) throw Error();
      await poll();
    } catch { status(false); }
  });
  poll();
})();
