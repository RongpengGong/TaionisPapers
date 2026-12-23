/* DeepSeek's published token rates, independent of the context meter and account credentials. */
window.pmHarnessPricing = function (button, dialog) {
  // Beijing has a fixed UTC+8 offset. Weekend make-up days are still off-peak.
  // State Council holiday notices for 2026 and 2027, inclusive MMDD ranges.
  const breaks = {
    2026: [[101,103],[215,223],[404,406],[501,505],[619,621],[925,927],[1001,1007]],
    2027: [[101,103],[205,213],[403,405],[501,505],[609,609],[915,915],[1001,1007]]
  };
  const hour = 3600000, offset = 8 * hour;
  function peak(time) {
    const bj = new Date(time + offset), h = bj.getUTCHours(), weekday = bj.getUTCDay();
    const date = (bj.getUTCMonth()+1)*100 + bj.getUTCDate();
    return weekday > 0 && weekday < 6 && ((h >= 9 && h < 12) || (h >= 14 && h < 18))
      && !breaks[bj.getUTCFullYear()]?.some(([first,last]) => date >= first && date <= last);
  }
  function official(model) {
    // Before ACP discovery, offer the official reference without assuming an account or model.
    if (!model) return true;
    try {
      const pair = JSON.parse(model);
      return Array.isArray(pair) && ["deepseek-official","deepseek-account"].includes(pair[0]);
    } catch { return ["deepseek-flash","deepseek-v4-flash","deepseek-v4-flash-vision-exp","deepseek-v4-pro"].includes(model); }
  }
  const clock = time => new Date(time + offset).toISOString().slice(5,16).replace("T"," ");
  let timer;
  function update() {
    clearTimeout(timer);
    if (button.hidden || document.hidden) return;
    const now = Date.now(), busy = peak(now);
    let next = now - now % hour + hour;
    while (peak(next) === busy) next += hour;
    const label = busy ? t("高峰价") : t("低谷价 · 5 折");
    const change = (busy ? t("转低谷价") : t("转高峰价"));
    const when = t("北京时间") + " " + clock(next) + " " + change;
    button.dataset.period = dialog.dataset.period = busy ? "peak" : "off";
    button.textContent = "DeepSeek · " + label;
    button.title = when + " · " + t("查看官方价目表");
    dialog.querySelector("[data-price-now]").textContent = label + " · " + t("北京时间") + " " + clock(now).slice(-5);
    dialog.querySelector("[data-price-next]").textContent = when;
    const local = dialog.querySelector("[data-price-local]");
    local.hidden = new Date(next).getTimezoneOffset() === -480;
    local.textContent = t("本地时间") + " " + new Date(next).toLocaleString(document.documentElement.lang || undefined,
      {month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",hourCycle:"h23"});
    dialog.querySelector("[data-price-estimate]").hidden = !!breaks[new Date(next + offset).getUTCFullYear()];
    timer = setTimeout(update, 60000 - now % 60000);
  }
  button.onclick = () => { update(); dialog.showModal(); };
  document.addEventListener("visibilitychange", update);
  window.addEventListener("pageshow", update);
  return models => {
    const visible = models.some(official);
    if (visible === !button.hidden) return;
    button.hidden = !visible;
    if (!visible && dialog.open) dialog.close();
    update();
  };
};
