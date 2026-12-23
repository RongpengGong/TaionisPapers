(() => {
  const picker = document.querySelector('#meeting-materials');
  if (!picker) return;
  const form = picker.closest('form');
  const details = picker.querySelector('details'), browser = picker.querySelector('.material-browser');
  const search = browser.querySelector('input'), group = browser.querySelector('select');
  const results = browser.querySelector('.material-results'), status = browser.querySelector('[role=status]');
  const more = browser.querySelector('.material-more'), retry = browser.querySelector('.material-retry');
  const selection = picker.querySelector('.material-selection');
  const summary = picker.querySelector('.material-summary'), collections = picker.querySelector('.material-collections');
  const bulk = browser.querySelector('.material-bulk'), tabs = picker.querySelectorAll('.material-kinds button');
  const chosen = new Map(), topic = form.elements.title;
  let suggestedTitle = '';
  let kind = '', rows = [], request = 0, timer, selecting = false;
  const categories = new Map([...tabs].map(btn => [btn.dataset.kind, btn.textContent]));
  const keyOf = ref => ref.kind + ':' + ref.id;
  const initial = JSON.parse(picker.dataset.initial);
  if (initial) chosen.set(keyOf(initial), initial);

  try{
    const draft=JSON.parse(localStorage.getItem('pm-meeting-draft:'+location.pathname+location.search)||'{}');
    if(Array.isArray(draft.materials)){chosen.clear();for(const ref of draft.materials)chosen.set(keyOf(ref),ref)}
  }catch{}
  function updateBulk() {
    bulk.hidden = kind !== 'paper' || !group.value || group.value === 'ungrouped' || !!search.value.trim() || !rows.length;
    if (!bulk.hidden) bulk.textContent = allChecked() ? window.t('取消本组全选') : window.t('全选本组');
  }
  function allChecked() {
    return rows.length > 0 && more.hidden && retry.hidden && rows.every(ref => chosen.has(keyOf(ref)));
  }
  function showSummary() {
    summary.hidden = chosen.size <= 3;
    selection.hidden = !summary.hidden && summary.getAttribute('aria-expanded') !== 'true';
    const papers = picker.selectedRefs.every(ref => ref.kind === 'paper');
    summary.textContent = (papers ? window.t('已选') + ' ' + chosen.size + ' ' + window.t('篇')
      : window.t('已选资料') + ' · ' + chosen.size) + '  ' + (selection.hidden ? '▸' : '▾');
  }
  summary.onclick = () => {
    summary.setAttribute('aria-expanded', String(selection.hidden));
    showSummary();
  };
  function showSelection() {
    picker.selectedRefs=[...chosen.values()];
    showSummary();
    updateBulk();
    if (!topic.value.trim() || topic.value === suggestedTitle) {
      const titles = new Set(picker.selectedRefs.map(ref => ref.collectionTitle || ref.title));
      suggestedTitle = [...titles].join(' · ').slice(0, topic.maxLength);
      topic.value = suggestedTitle;
    }
    selection.replaceChildren(...Array.from(chosen.values(), ref => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.dataset.selectedMaterial = '';
      btn.dataset.kind = ref.kind;
      btn.dataset.id = ref.id;
      btn.textContent = categories.get(ref.kind) + ' · ' + ref.title + ' ×';
      btn.setAttribute('aria-label', window.t('移除') + ' ' + ref.title);
      btn.onclick = () => toggle(ref);
      return btn;
    }));
    for (const input of results.querySelectorAll('input')) input.checked = chosen.has(input.value);
  }
  function toggle(ref) {
    const key = keyOf(ref);
    if (chosen.has(key)) chosen.delete(key); else chosen.set(key, ref);
    changed();
  }
  function changed() {
    showSelection();
    form.dispatchEvent(new Event('input', {bubbles:true}));
  }
  function resultRow(ref) {
    const label = document.createElement('label'), cb = document.createElement('input'), title = document.createElement('span');
    cb.type = 'checkbox'; cb.value = keyOf(ref); cb.checked = chosen.has(cb.value);
    cb.onchange = () => toggle(ref);
    title.textContent = ref.title;
    label.append(cb, title);
    if (ref.hint && ref.hint !== ref.title) {
      const small = document.createElement('small'); small.textContent = ref.hint; title.append(small);
    }
    return label;
  }
  async function load(selectAll = false) {
    const ticket = ++request;
    selecting = selectAll;
    more.hidden = retry.hidden = bulk.hidden = true;
    status.textContent = window.t('加载中…');
    const query = new URLSearchParams({kind, q:search.value, group:kind === 'paper' ? group.value : ''});
    try {
      // Accumulate all pages before changing the draft. A failed or superseded request adds nothing.
      const items = [];
      let hasMore;
      do {
        query.set('offset', rows.length + items.length);
        const res = await fetch('/api/meetings/materials?' + query);
        if (!res.ok) throw new Error();
        const data = await res.json();
        if (ticket !== request) return;
        items.push(...data.items);
        hasMore = data.more;
      } while (selectAll && hasMore);
      rows = rows.concat(items);
      results.append(...items.map(resultRow));
      status.textContent = rows.length ? '' : window.t('没有匹配的资料');
      more.hidden = !hasMore;
      if (selectAll && rows.length) {
        const collectionTitle = group.selectedOptions[0].textContent.trim();
        for (const ref of rows) chosen.set(keyOf(ref), {...ref, collectionTitle});
        changed();
      } else updateBulk();
    } catch {
      if (ticket !== request) return;
      status.textContent = window.t('资料加载失败');
      retry.hidden = false;
      retry.onclick = () => load(selectAll);
    } finally {
      if (ticket === request) selecting = false;
    }
  }
  function refresh(delay = 0, selectAll = false) {
    clearTimeout(timer); request++; rows = []; selecting = false;
    results.replaceChildren(); more.hidden = retry.hidden = bulk.hidden = true;
    status.textContent = '';
    if (kind === 'collections') return;
    if (delay) timer = setTimeout(load, delay);
    else load(selectAll);
  }
  function openTab(next, selectAll = false) {
    kind = next;
    browser.hidden = kind === 'collections';
    if (collections) collections.hidden = kind !== 'collections';
    group.hidden = kind !== 'paper';
    tabs.forEach(b => b.setAttribute('aria-pressed', String(b.dataset.kind === kind)));
    search.value = ''; refresh(0, selectAll);
    if (!browser.hidden && !selectAll) search.focus();
  }
  for (const btn of tabs) btn.onclick = () => openTab(btn.dataset.kind);
  for (const btn of picker.querySelectorAll('[data-collection]')) btn.onclick = () => {
    group.value = btn.dataset.collection;
    openTab('paper', true);
    group.focus({preventScroll:true});
  };
  bulk.onclick = () => {
    if (!allChecked()) return refresh(0, true);
    for (const ref of rows) chosen.delete(keyOf(ref));
    changed();
  };
  form.addEventListener('submit', event => {
    if (selecting) {
      event.preventDefault();
      event.stopImmediatePropagation();
      details.open = true;
      status.scrollIntoView({block:'nearest'});
    }
  }, true);
  search.oninput = e => { e.stopPropagation(); refresh(140); };
  search.onkeydown = e => { if (e.key === 'Enter') e.preventDefault(); };
  group.oninput = e => e.stopPropagation();
  group.onchange = () => refresh();
  more.onclick = () => load();
  for (const event of ['click','focus']) topic.addEventListener(event, () => { details.open = true; });
  if (collections && form.elements.space.value === 'seminar') openTab('collections');
  showSelection();
})();
