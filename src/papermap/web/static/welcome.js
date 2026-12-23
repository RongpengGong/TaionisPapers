// The first-run hint belongs to the main window, never to a PDF frame or companion.
(() => {
  const hint = document.getElementById("welcome_tpl");
  const key = "pm_welcome_v2";
  if (!hint || window.top !== window || (window.pmDesktop?.label || "main") !== "main") return;
  try { if (localStorage.getItem(key)) return; } catch { return; }
  const box = hint.content.firstElementChild.cloneNode(true);
  function close() {
    document.removeEventListener("keydown", dismiss, true);
    delete window.pmCloseWelcome;
    box.remove();
    try { localStorage.setItem(key, "1"); } catch { /* storage disabled */ }
  }
  function dismiss(event) {
    if (event.key === "Escape" && !event.isComposing && !document.querySelector("dialog[open]")) {
      event.preventDefault();
      event.stopImmediatePropagation();
      close();
    }
  }
  box.addEventListener("click", e => {
    if (e.target === box || e.target.closest("[data-welcome-ok],a,[data-demo-import]")) close();
  });
  document.addEventListener("keydown", dismiss, true);
  window.pmCloseWelcome = close;
  document.body.appendChild(box);
})();
