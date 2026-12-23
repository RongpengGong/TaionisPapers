(() => {
  const box = document.getElementById("signals");
  const form = box.querySelector("form");
  form.elements.project.onchange = () => { form.elements.watch.value = "0"; };
  box.onclick = async e => {
    const b = e.target.closest("[data-mark]"); if (!b || b.disabled) return;
    b.disabled = true;
    try {
      const r = await fetch("/api/tracking/brief", {method:"POST",headers:{"Content-Type":"application/json"},
        body: JSON.stringify({csrf:document.body.dataset.csrf,project:+box.dataset.project,token:b.dataset.mark,seen:b.dataset.on === "1"})});
      if (!(await r.json()).ok) throw Error();
      location.reload();
    } catch { b.disabled = false; window.pmAlert(t("操作失败")); }
  };
})();
