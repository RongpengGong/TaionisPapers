(() => {
  document.addEventListener('change', event => {
    if (!event.target.matches('.desktop-file-picker input[type=file]')) return;
    const name = document.getElementById(event.target.getAttribute('aria-describedby'));
    name.textContent = event.target.files[0]?.name || name.dataset.empty;
    name.title = event.target.files[0]?.name || '';
  });
  const desktop = matchMedia('(min-width:651px)');
  const navigation = document.querySelector('body.app > .sidebar');
  if (navigation && !document.body.classList.contains('remote-touch')) {
    const root = document.documentElement;
    const study = root.classList.contains('study-workspace');
    const key = study ? 'pm.study.sidebar.collapsed' : 'pm.desktop.sidebar.collapsed';
    const opener = document.createElement('button');
    opener.type = 'button';
    opener.className = 'sidebar-restore';
    opener.dataset.sidebarSwitch = '';
    opener.textContent = '›';
    document.body.append(opener);
    const switches = document.querySelectorAll('[data-sidebar-switch]');
    try {
      root.toggleAttribute('data-sidebar-collapsed', study ? localStorage.getItem(key) !== 'false' : localStorage.getItem(key) === 'true');
    } catch {}
    const label = () => window.t(root.hasAttribute('data-sidebar-collapsed') ? '展开左侧栏' : '收起左侧栏');
    function sync() {
      for (const button of switches) {
        button.title = label();
        button.setAttribute('aria-label', button.title);
        button.setAttribute('aria-expanded', String(!root.hasAttribute('data-sidebar-collapsed')));
      }
    }
    window.pmDesktopSidebar = {
      label,
      toggle() {
        const hadFocus = navigation.contains(document.activeElement);
        const collapsed = root.toggleAttribute('data-sidebar-collapsed');
        sync();
        if (collapsed && hadFocus) document.getElementById('main_content')?.focus({preventScroll:true});
        try { localStorage.setItem(key, String(collapsed)); } catch {}
        return label();
      }
    };
    for (const button of switches) button.addEventListener('click', () => window.pmDesktopSidebar.toggle());
    sync();
  }
  // The AI panels (page "问 AI" and a paper's chat) can be widened from their left edge. The paper
  // chat is rebuilt with each paper, so the grip is added when a drawer appears and dragging is delegated.
  const t = s => (window.t ? window.t(s) : s);
  const drawerKinds = {page: ['--ai-drawer-w', 300], paper: ['--paper-chat-w', 280]};
  const drawerKind = d => d.classList.contains('paper-chat-drawer') ? 'paper' : 'page';
  for (const kind in drawerKinds) {
    try {
      const n = Number(localStorage.getItem('pm.desktop.width.ai-' + kind));
      if (Number.isFinite(n) && n > 0) document.documentElement.style.setProperty(drawerKinds[kind][0], n + 'px');
    } catch {}
  }
  function addGrips() {
    for (const d of document.querySelectorAll('.ai-drawer:not(.jot-drawer)')) {
      if (d.querySelector(':scope > .drawer-grip')) continue;
      const g = document.createElement('div');
      g.className = 'drawer-grip'; g.tabIndex = 0; g.setAttribute('role', 'separator');
      g.setAttribute('aria-orientation', 'vertical'); g.setAttribute('aria-label', t("调整 AI 对话宽度"));
      g.title = t("拖动调整宽度，双击恢复默认");
      d.prepend(g);
    }
  }
  function setDrawer(d, width, keep) {
    const kind = drawerKind(d), [prop, min] = drawerKinds[kind];
    const room = (d.parentElement?.getBoundingClientRect().width || innerWidth) - (kind === 'paper' ? 260 : 420);
    const w = Math.round(Math.max(min, Math.min(Math.max(min, room), width)));
    document.documentElement.style.setProperty(prop, w + 'px');
    if (keep) try { localStorage.setItem('pm.desktop.width.ai-' + kind, w); } catch {}
  }
  function resetDrawer(d) {
    const kind = drawerKind(d);
    document.documentElement.style.removeProperty(drawerKinds[kind][0]);
    try { localStorage.removeItem('pm.desktop.width.ai-' + kind); } catch {}
  }
  addGrips();
  new MutationObserver(addGrips).observe(document.body, {childList: true, subtree: true});
  let grip = null;
  document.addEventListener('pointerdown', e => {
    const g = e.target.closest?.('.drawer-grip');
    if (!g || !e.isPrimary || e.button !== 0) return;
    e.preventDefault();
    g.setPointerCapture(e.pointerId);
    const d = g.parentElement;
    grip = {g, d, id: e.pointerId, x: e.clientX, width: d.getBoundingClientRect().width};
    document.body.classList.add('pane-resizing');
  });
  document.addEventListener('pointermove', e => {
    if (grip && grip.id === e.pointerId) setDrawer(grip.d, grip.width - (e.clientX - grip.x), false);
  });
  document.addEventListener('lostpointercapture', e => {
    if (!grip || e.target !== grip.g) return;
    setDrawer(grip.d, grip.d.getBoundingClientRect().width, true);
    grip = null;
    document.body.classList.remove('pane-resizing');
  }, true);
  document.addEventListener('dblclick', e => { const g = e.target.closest?.('.drawer-grip'); if (g) resetDrawer(g.parentElement); });
  document.addEventListener('keydown', e => {
    const g = e.target.closest?.('.drawer-grip');
    if (!g || !['ArrowLeft', 'ArrowRight', 'Home'].includes(e.key)) return;
    e.preventDefault();
    if (e.key === 'Home') { resetDrawer(g.parentElement); return; }
    setDrawer(g.parentElement, g.parentElement.getBoundingClientRect().width + (e.key === 'ArrowLeft' ? 16 : -16), true);
  });
  for (const handle of document.querySelectorAll('[data-resize-pane]')) {
    const sidebar = handle.dataset.resizePane === 'sidebar';
    const pane = handle.previousElementSibling, next = handle.nextElementSibling;
    const key = 'pm.desktop.width.' + handle.dataset.resizePane;
    let preferred = null, drag = null;
    try {
      const n = Number(localStorage.getItem(key));
      if (Number.isFinite(n) && n > 0) preferred = n;
    } catch {}
    function bounds() {
      const available = pane.getBoundingClientRect().width + next.getBoundingClientRect().width;
      const min = sidebar ? 155 : 170;
      return {min, max: Math.max(min, Math.floor(available - (sidebar ? 330 : 240)))};
    }
    function layout() {
      if (!desktop.matches || !handle.offsetWidth) {
        pane.style.removeProperty('--user-pane-width');
        return;
      }
      const {min, max} = bounds();
      if (preferred !== null) {
        pane.style.setProperty('--user-pane-width', Math.max(min, Math.min(max, preferred)) + 'px');
      } else pane.style.removeProperty('--user-pane-width');
      handle.setAttribute('aria-valuemin', min);
      handle.setAttribute('aria-valuemax', max);
      handle.setAttribute('aria-valuenow', Math.round(pane.getBoundingClientRect().width));
    }
    function resize(width) {
      const {min, max} = bounds();
      preferred = Math.round(Math.max(min, Math.min(max, width)));
      layout();
    }
    function save() {
      const root = document.documentElement, name = handle.dataset.resizePane;
      root.toggleAttribute('data-sized-' + name, preferred !== null);
      if (preferred === null) root.style.removeProperty('--saved-' + name + '-width');
      else root.style.setProperty('--saved-' + name + '-width', preferred + 'px');
      try {
        if (preferred === null) localStorage.removeItem(key);
        else localStorage.setItem(key, preferred);
      } catch {}
    }
    function reset() { preferred = null;save();layout(); }
    handle.addEventListener('pointerdown', e => {
      if (!e.isPrimary || e.button !== 0) return;
      e.preventDefault();
      handle.focus({preventScroll:true});
      handle.setPointerCapture(e.pointerId);
      drag = {id:e.pointerId, x:e.clientX, width:pane.getBoundingClientRect().width};
      document.body.classList.add('pane-resizing');
    });
    handle.addEventListener('pointermove', e => {
      if (drag && drag.id === e.pointerId) resize(drag.width + e.clientX - drag.x);
    });
    handle.addEventListener('lostpointercapture', () => {
      drag = null;
      document.body.classList.remove('pane-resizing');
      save();
    });
    handle.addEventListener('dblclick', reset);
    handle.addEventListener('keydown', e => {
      if (e.key === 'Home') { e.preventDefault(); reset(); return; }
      if (!['ArrowLeft','ArrowRight'].includes(e.key)) return;
      e.preventDefault();
      resize(pane.getBoundingClientRect().width + (e.key === 'ArrowLeft' ? -16 : 16));
      save();
    });
    layout();
    const observer = new ResizeObserver(layout);
    observer.observe(handle.parentElement);
    if (sidebar) observer.observe(next);
    desktop.addEventListener('change', layout);
  }
})();
