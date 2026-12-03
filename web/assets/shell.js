/* The session sidebar, shared by the board (/home) and the multi-window page (/grid).
 *
 *   TmuxShell.mount({ onPane, onHosts })
 *
 * Renders the host → session → window → pane tree into #tree, keeps the busy/idle dots
 * fresh, lets a row be starred (favourites feed the board), and owns the collapse /
 * resize behaviour. Selection of panes is the page's business: it gets onPane(paneId).
 */
(() => {
  const state = {
    hosts: [], states: new Map(), needs: new Map(), favorites: new Set(), open: new Set(), collapsed: false, hooks: {},
  };

  const $ = id => document.getElementById(id);
  const esc = value => String(value ?? '').replace(/[&<>"']/g, ch =>
    ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[ch]));

  async function api(url, options = {}) {
    const response = await fetch(url, { credentials: 'same-origin', headers: {'Accept': 'application/json'}, ...options });
    if (response.status === 401) { location = '/login'; throw new Error('登录失效'); }
    if (!response.ok) {
      let detail = {};
      try { detail = await response.json(); } catch {}
      throw new Error((detail && detail.detail) || `HTTP ${response.status}`);
    }
    return response.json();
  }

  function treeDetails(key, label, children, count, pad, tail) {
    const open = query || state.open.has(key) ? ' open' : '';
    return `<details data-tree="${esc(key)}"${open}><summary><span class="caret">▶</span>`
      + `<span class="tree-label" style="padding-left:${pad}px">${esc(label)}</span>`
      + `<span class="tree-count">${count}</span>${tail || ''}</summary>`
      + `<div class="tree-children">${children}</div></details>`;
  }

  function paneRow(pane, projectHost = null) {
    const status = state.states.get(pane.id) || 'unknown';
    const starred = state.favorites.has(pane.id);
    const title = pane.custom_name || pane.title || `pane ${pane.index ?? ''} · ${pane.command || ''}`;
    const name = !projectHost && pane.number ? '#'+pane.number+' · '+title : title;
    const ref = projectHost ? window.TmuxSidebar.projectPaneRef(pane, projectHost) : '';
    const need = state.needs.get(pane.id);
    const badge = need
      ? `<span class="tneed" title="等你回答：${esc((need.title || '').trim() || '菜单') }">等你</span>` : '';
    return `<button class="tpane${need ? ' needs-you' : ''}" data-pane="${esc(pane.id)}" title="${esc(ref ? title+' · '+ref : pane.path || '')}">`
      + `<span class="trow"><span class="tstate ${esc(status)}"></span><span class="tname">${esc(name)}</span>${ref ? `<small class="project-ref">${esc(ref)}</small>` : ''}${badge}`
      + `<span class="tstar ${starred ? 'on' : ''}" data-star="${esc(pane.id)}" role="button" tabindex="-1"`
      + ` title="${starred ? '取消收藏' : '收藏到主页'}">`
      + `<svg class="ico"><use href="#i-${starred ? 'star-fill' : 'star'}"/></svg></span></span>`
      + (ref ? '' : `<span class="tmeta">${esc([pane.command, pane.session].filter(Boolean).join(' · '))}</span>`) + '</button>';
  }

  let projects = null, projectError = '', loadingProjects = false;
  let projectView = false, query = '';
  function selectView(on) {
    projectView = on;
    try { localStorage.setItem('tw-project-view', on ? '1' : '0'); } catch {}
    $('host-view').setAttribute('aria-pressed', String(!on && $('bot-panel').hidden));
    $('project-view').setAttribute('aria-pressed', String(on && $('bot-panel').hidden));
    $('project-management').hidden = !on;
    if (on && !projects) loadProjects();
    renderTree();
  }
  async function loadProjects() {
    if (loadingProjects) return;
    loadingProjects = true;
    try {
      const result = await api('/api/pane-projects');
      projects = {names: result.names || [], memberships: new Map(Object.entries(result.memberships || {}))};
      projectError = '';
    } catch (error) { projectError = error.message; }
    finally { loadingProjects = false; if (projectView) renderTree(); }
  }
  function renderTree() {
    const tree = $('tree');
    if (!tree) return;
    const hosts = query ? state.hosts.map(host => ({...host, panes: (host.panes || []).filter(pane =>
      [host.id, host.name, pane.id, pane.session, pane.title, pane.custom_name, pane.path, pane.command,
       pane.number && '#'+pane.number].filter(Boolean).join(' ').toLowerCase().includes(query))})).filter(h => h.panes.length) : state.hosts;
    if (projectView) {
      if (!projects) { tree.textContent = projectError || '正在读取项目…'; return; }
      const groups = window.TmuxSidebar.projectGroups(hosts, query ? [] : projects.names, projects.memberships);
      tree.innerHTML = groups.map(([name, members]) => treeDetails('project:'+name, name || '未归入项目',
        members.map(({pane,host}) => paneRow(pane,host)).join(''), members.length, 0)).join('');
      if (!groups.length) tree.textContent = query ? '没有匹配的会话' : '还没有项目';
      return;
    }
    if (query && !hosts.length) { tree.textContent = '没有匹配的会话'; return; }
    if (!hosts.length) {
      tree.innerHTML = '<div class="empty" style="margin:10px;padding:14px;font-size:12px">还没有会话</div>';
      return;
    }
    tree.innerHTML = hosts.map(host => {
      const sessions = new Map();
      for (const pane of host.panes || []) {
        const skey = pane.session || 'default';
        if (!sessions.has(skey)) sessions.set(skey, new Map());
        const windows = sessions.get(skey), wkey = `${pane.window}:${pane.window_name || ''}`;
        if (!windows.has(wkey)) windows.set(wkey, []);
        windows.get(wkey).push(pane);
      }
      const sessionHtml = [...sessions].map(([session, windows]) => {
        const windowHtml = [...windows].map(([wkey, panes]) => {
          const first = panes[0];
          const label = `${first.window ?? ''}${first.window_name ? ': ' + first.window_name : ''}`;
          // 等你的 pane 置顶：同窗口内 needs_input 在前，其余保持原顺序。
          const ordered = [...panes].sort((a, b) =>
            (state.needs.has(b.id) ? 1 : 0) - (state.needs.has(a.id) ? 1 : 0));
          return treeDetails(`${host.id}/${session}/${wkey}`, label, ordered.map(pane => paneRow(pane)).join(''), panes.length, 8);
        }).join('');
        return treeDetails(`${host.id}/${session}`, session, windowHtml, `${windows.size}`, 4);
      }).join('');
      const tail = `<button class="trefresh" type="button" data-refresh-host="${esc(host.id)}"`
        + ` title="刷新这台主机" aria-label="刷新主机"><svg class="ico"><use href="#i-refresh"/></svg></button>`;
      return treeDetails(host.id, host.name || host.id, sessionHtml, (host.panes || []).length, 0, tail);
    }).join('');

  }

  function saveOpen() {
    try { localStorage.setItem('tmux-tree-open', JSON.stringify([...state.open])); } catch {}
  }

  function loadOpen() {
    try {
      const saved = JSON.parse(localStorage.getItem('tmux-tree-open') || '[]');
      if (Array.isArray(saved)) state.open = new Set(saved);
    } catch {}
  }

  function treeKeys() {
    if (projectView && projects) return window.TmuxSidebar.projectGroups(state.hosts, projects.names, projects.memberships).map(([name]) => 'project:'+name);
    const keys = [];
    for (const host of state.hosts) {
      keys.push(host.id);
      for (const pane of host.panes || []) {
        keys.push(`${host.id}/${pane.session}`);
        keys.push(`${host.id}/${pane.session}/${pane.window}:${pane.window_name || ''}`);
      }
    }
    return keys;
  }

  async function loadHosts() {
    try {
      if (projectView) loadProjects();
      const data = await api('/api/hosts');
      state.hosts = data.hosts || [];
      window.TmuxSidebar.setHosts(state.hosts);
      renderTree();
      if (window.TmuxRecents) TmuxRecents.setHosts(state.hosts);
      if (state.hooks.onHosts) state.hooks.onHosts(state.hosts);
      refreshStates().catch(() => {});
      loadFavorites().catch(() => {});
    } catch (error) {
      const tree = $('tree');
      if (tree) tree.innerHTML = `<div class="empty" style="margin:10px;padding:14px;font-size:12px">${esc(error.message)}</div>`;
    }
  }

  async function refreshStates() {
    try {
      const data = await api('/api/panes/status');
      state.states = new Map((data.panes || []).map(item => [item.id, item.status]));
      const needs = new Map((data.panes || [])
        .filter(item => item.needs_input && item.prompt)
        .map(item => [item.id, item.prompt]));
      const changed = needs.size !== state.needs.size
        || [...needs.keys()].some(id => !state.needs.has(id));
      state.needs = needs;
      if (changed) renderTree();
      if (window.TmuxRecents) TmuxRecents.setStates(state.states);
      for (const button of document.querySelectorAll('#tree [data-pane]')) {
        const dot = button.querySelector('.tstate');
        if (dot) dot.className = 'tstate ' + (state.states.get(button.dataset.pane) || 'unknown');
      }
    } catch {}
  }

  // /api/home/favorites returns plain pane ids, not {pane} objects (the board's
  // /api/home does return objects) — accept both, or every star reads as unstarred.
  function setFavorites(list) {
    state.favorites = new Set((list || []).map(item => typeof item === 'string' ? item : item.pane).filter(Boolean));
    if (window.TmuxRecents) TmuxRecents.setFavorites([...state.favorites]);
    for (const star of document.querySelectorAll('#tree [data-star]')) {
      const on = state.favorites.has(star.dataset.star);
      star.classList.toggle('on', on);
      star.title = on ? '取消收藏' : '收藏到主页';
      const use = star.querySelector('use');
      if (use) use.setAttribute('href', on ? '#i-star-fill' : '#i-star');
    }
  }

  async function loadFavorites() {
    try {
      const data = await api('/api/home/favorites');
      setFavorites(data.favorites || []);
    } catch {}
  }

  async function toggleStar(paneId) {
    const on = state.favorites.has(paneId);
    try {
      if (on) {
        await api(`/api/home/favorites/${encodeURIComponent(paneId)}`, {method: 'DELETE'});
        state.favorites.delete(paneId);
      } else {
        await api('/api/home/favorites', {
          method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({pane: paneId}),
        });
        state.favorites.add(paneId);
      }
      await loadFavorites();
      if (state.hooks.onStar) state.hooks.onStar(paneId, !on);
    } catch (error) {
      toast(error.message);
    }
  }

  function toast(text) {
    const el = document.querySelector('.shell-toast');
    if (!el) { alert(text); return; }
    el.textContent = text;
    el.classList.add('show');
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => el.classList.remove('show'), 1800);
  }

  const narrow = () => matchMedia('(max-width:860px)').matches;

  // wide screens hide the column, narrow ones slide the drawer in
  function syncCollapsed(collapsed) {
    state.collapsed = collapsed;
    const shell = document.getElementById('shell');
    if (shell) {
      if (narrow()) {
        shell.classList.toggle('mobile-open', !collapsed);
        shell.classList.remove('collapsed');
      } else {
        shell.classList.toggle('collapsed', collapsed);
        shell.classList.remove('mobile-open');
      }
    }
    const open = document.getElementById('side-open');
    if (open) open.hidden = !(collapsed || narrow());
    try { localStorage.setItem('tmux-sidebar-collapsed', collapsed ? '1' : '0'); } catch {}
  }

  function bind() {
    const tree = $('tree');
    $('host-view').onclick = () => selectView(false);
    $('project-view').onclick = () => selectView(true);
    $('pane-search').oninput = event => { query = event.target.value.trim().toLowerCase(); renderTree(); };
    let savedView = false;
    try { savedView = localStorage.getItem('tw-project-view') === '1'; } catch {}
    selectView(savedView);
    tree?.addEventListener('toggle', event => {
      if (query || !tree.contains(event.target)) return;
      const details = event.target.closest('details[data-tree]');
      if (!details) return;
      if (details.open) state.open.add(details.dataset.tree);
      else state.open.delete(details.dataset.tree);
      saveOpen();
    }, true);

    tree?.addEventListener('click', event => {
      const star = event.target.closest('[data-star]');
      if (star) { event.preventDefault(); event.stopPropagation(); toggleStar(star.dataset.star); return; }
      const refresh = event.target.closest('[data-refresh-host]');
      if (refresh) { event.preventDefault(); event.stopPropagation(); refreshHost(refresh.dataset.refreshHost, refresh); return; }
      const row = event.target.closest('[data-pane]');
      if (row && state.hooks.onPane) state.hooks.onPane(row.dataset.pane, row);
    });

    $('tree-expand')?.addEventListener('click', () => { state.open = new Set(treeKeys()); saveOpen(); renderTree(); });
    $('tree-collapse')?.addEventListener('click', () => { state.open = new Set(); saveOpen(); renderTree(); });
    $('reload')?.addEventListener('click', () => { loadHosts(); toast('已刷新'); });
    $('side-collapse')?.addEventListener('click', () => syncCollapsed(true));
    $('side-open')?.addEventListener('click', () => syncCollapsed(false));
    // 灰底被点到 = "关闭抽屉"。在手机上没有 collapse 这回事，只 syncCollapsed 会把
    // 遮罩留在原地（抽屉其实已经滑走了），要显式收掉。
    $('drawer-backdrop')?.addEventListener('click', () => {
      const sidebar = $('sidebar');
      if (sidebar && sidebar.classList.contains('open')) {
        sidebar.classList.remove('open');
        $('drawer-backdrop').classList.remove('show');
        return;
      }
      $('drawer-backdrop').classList.remove('show');
      syncCollapsed(true);
    });

    // drag the edge to resize, double-click to reset — same as the console
    const handle = $('side-resizer'), sidebar = $('sidebar');
    if (handle && sidebar) {
      const MIN = 200, DEFAULT = 268;
      const clamp = width => Math.max(MIN, Math.min(Math.min(640, Math.round(window.innerWidth * 0.6)), Math.round(width)));
      const apply = (width, save) => {
        const value = clamp(width);
        document.documentElement.style.setProperty('--side-w', value + 'px');
        if (save) { try { localStorage.setItem('tmux-side-w', String(value)); } catch {} }
      };
      let saved = 0;
      try { saved = parseInt(localStorage.getItem('tmux-side-w') || '', 10); } catch {}
      if (saved) apply(saved, false);
      let drag = null;
      handle.addEventListener('pointerdown', event => {
        if (event.button !== 0) return;
        event.preventDefault();
        drag = {x: event.clientX, width: sidebar.getBoundingClientRect().width};
        handle.setPointerCapture(event.pointerId);
        document.body.classList.add('resizing');
      });
      handle.addEventListener('pointermove', event => {
        if (drag) apply(drag.width + (event.clientX - drag.x), false);
      });
      const finish = () => {
        if (!drag) return;
        drag = null;
        document.body.classList.remove('resizing');
        apply(sidebar.getBoundingClientRect().width, true);
      };
      handle.addEventListener('pointerup', finish);
      handle.addEventListener('pointercancel', finish);
      handle.addEventListener('dblclick', () => apply(DEFAULT, true));
    }

    // narrow screens start with the drawer shut; wide screens honour the last choice
    if (narrow()) syncCollapsed(true);
    else {
      let collapsed = false;
      try { collapsed = localStorage.getItem('tmux-sidebar-collapsed') === '1'; } catch {}
      syncCollapsed(collapsed);
    }
    window.addEventListener('resize', () => syncCollapsed(state.collapsed));
  }

  async function refreshHost(hostId, button) {
    if (!hostId) return;
    button?.classList.add('busy');
    try {
      const data = await api(`/api/hosts?refresh=1&host=${encodeURIComponent(hostId)}`);
      state.hosts = data.hosts || [];
      window.TmuxSidebar.setHosts(state.hosts);
      renderTree();
      if (window.TmuxRecents) TmuxRecents.setHosts(state.hosts);
      if (state.hooks.onHosts) state.hooks.onHosts(state.hosts);
      toast('已刷新');
    } catch (error) {
      toast(error.message);
    } finally {
      button?.classList.remove('busy');
    }
  }

  // First paint from a page's own snapshot (the board caches hosts): render it now,
  // the live /api/hosts answer replaces it a moment later.
  function setHosts(hosts) {
    state.hosts = hosts || [];
    window.TmuxSidebar.setHosts(state.hosts);
    renderTree();
    if (window.TmuxRecents) TmuxRecents.setHosts(state.hosts);
  }

  // A page may own some of these panes (the multi-window page does); mark those rows so the tree
  // says what is already on screen.
  function markActive(paneIds) {
    const wanted = new Set(paneIds || []);
    for (const row of document.querySelectorAll('#tree [data-pane]')) {
      row.classList.toggle('in-grid', wanted.has(row.dataset.pane));
    }
    if (window.TmuxRecents) TmuxRecents.markActive([...wanted]);
  }

  window.TmuxShell = {
    markActive,
    // pages used to juggle the collapse themselves with their own storage key, which fought this one
    collapse(on) { syncCollapsed(!!on); },
    mount(hooks = {}) {
      state.hooks = hooks;
      loadOpen();
      bind();
      // 「最近」块：三个页面同一份实现（assets/recents.js），点一行交给页面自己处理
      if (window.TmuxRecents) {
        TmuxRecents.mount({
          onPick: pane => {
            TmuxRecents.touch(pane);
            if (state.hooks.onPane) state.hooks.onPane(pane);
          },
        });
        TmuxRecents.setHosts(state.hosts);
      }
      // 侧栏自己的星和"最近"里的星是同一份收藏，谁点了都要同步
      window.addEventListener('tmuxweb:favorites', () => loadFavorites().catch(() => {}));
      loadHosts();
      setInterval(() => { if (!document.hidden) loadHosts(); }, 20000);
      setInterval(() => { if (!document.hidden) refreshStates(); }, 10000);
      return {hosts: () => state.hosts, reload: loadHosts, toast, setHosts, setFavorites};
    },
  };
})();
