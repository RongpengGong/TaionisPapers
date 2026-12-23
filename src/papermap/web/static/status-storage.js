(() => {
  const button = document.getElementById("space-toggle");
  const box = document.getElementById("space-info");
  if (!button || !box) return;
  const loading = box.querySelector("[data-space-loading]");
  const failed = box.querySelector("[data-space-error]");
  let pending = false;
  function size(bytes) {
    if (!bytes) return "0 MB";
    return bytes < 104858 ? (bytes / 1024).toFixed(1) + " KB" : (bytes / 1048576).toFixed(1) + " MB";
  }
  button.addEventListener("click", async () => {
    box.hidden = !box.hidden;
    button.setAttribute("aria-expanded", String(!box.hidden));
    if (box.hidden || pending || box.dataset.ready) return;
    pending = true;
    loading.hidden = false;
    failed.hidden = true;
    try {
      const r = await fetch("/api/status/storage", {cache:"no-store"});
      if (!r.ok) throw Error();
      const items = await r.json();
      for (const cell of box.querySelectorAll("[data-bytes]")) {
        const value = items[cell.dataset.bytes];
        if (!Number.isFinite(value)) continue;
        cell.textContent = size(value);
        cell.hidden = cell.previousElementSibling.hidden = cell.closest(".space-more").hidden = false;
      }
      if (!box.querySelector(".space-more:not([hidden])")) throw Error();
      box.dataset.ready = "1";
    } catch { failed.hidden = false; }
    finally { loading.hidden = true; pending = false; }
  });
})();
