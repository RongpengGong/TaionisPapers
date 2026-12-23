// Evaluate in either a local macOS WKWebView or the disposable Chromium fixture.
(() => {
  const box = n => n.getBoundingClientRect();
  const shown = n => n && n.getClientRects().length && box(n).width && box(n).height;
  const many = (q, root=document) => Array.from(root.querySelectorAll(q)).filter(shown);
  const node = q => document.querySelector(q);
  const bar = node(".tr-lensbar");
  const controls = many(".tr-filters select, .tr-tools a, #tr-lens-open");
  const fields = many(".tr-filters label > span");
  let worst = null, delta = 0, overlap = 0, heightDiff = 0, pairs = 0;
  function checkRow(nodes) {
    for (let i=0;i<nodes.length;i++) {
      const a=box(nodes[i]);
      for (let j=i+1;j<nodes.length;j++) {
        const b=box(nodes[j]);
        if (Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top) < 3) continue;
        pairs++;
        const diff = Math.abs(a.top+a.height/2-b.top-b.height/2);
        if (diff>delta && diff>1) worst = [nodes[i],nodes[j]].map(n=>[n.id||n.className,box(n).x,box(n).y,box(n).width,box(n).height]);
        delta = Math.max(delta,diff);
        overlap = Math.max(overlap,Math.min(a.right,b.right)-Math.max(a.left,b.left));
      }
    }
  }
  checkRow(controls);
  checkRow(fields);
  checkRow(many(".import-row button"));
  checkRow(many(".tr-head > :is(button,h1,a,#tr-last)"));
  checkRow(many(".tr-tab"));
  checkRow(many(".tr-card:first-child .tr-actions > button"));
  const heights = controls.map(n=>box(n).height);
  if (heights.length) heightDiff=Math.max(...heights)-Math.min(...heights);
  const sidebar=node(".tr-side")?.firstElementChild, first=node(".tr-card");
  let topDiff=0;
  if (shown(first) && shown(sidebar) && box(sidebar).left>=box(first).right) {
    topDiff=Math.abs(box(sidebar).top-box(first).top);
  }
  const clipped = many("#main_content,#tracking,.tr-lensbar,.tr-filters,.tr-tools,.tr-tabs,.tr-list,.tr-card,.tr-body,.tr-actions,.tr-side,dialog[open]").filter(
    n=>n.clientWidth && n.scrollWidth > n.clientWidth+1).map(n=>n.id||n.className);
  const over = clipped.length ? many(".tr-side *").filter(n => n.clientWidth &&
    n.scrollWidth > n.clientWidth+1).slice(-5).map(n=>[n.id||n.className||n.localName,n.scrollWidth-n.clientWidth]) : [];
  return JSON.stringify({width:innerWidth,bar:shown(bar)?Math.round(box(bar).width):0, controls:controls.length,
    fields:fields.length, cards:many(".tr-card").length, delta, overlap, topDiff, heightDiff, pairs, clipped, worst, over});
})()
