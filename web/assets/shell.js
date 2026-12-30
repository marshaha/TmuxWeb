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
    hosts: [], states: new Map(), needs: new Map(), favorites: new Set(), activePanes: new Set(), open: new Set(), museClosed: new Set(), collapsed: false, hooks: {},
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
      const raw = detail && detail.detail;
      const text = Array.isArray(raw)
        ? raw.map(item => item?.msg || JSON.stringify(item)).join('；')
        : raw;
      throw Object.assign(new Error(text || `HTTP ${response.status}`),
                          {status: response.status});
    }
    return response.json();
  }

  // A Muse host row is id "muse" (legacy single) or "muse:<muse_id>"
  // (multi-Muse); each such row is its own sidebar group. An account
  // row is id "muse-account:<account_id>" with icon "muse" and an
  // account_id; its sessions carry mode "account" and open in the
  // same Muse chat as virtual ones.
  function isMuseAccountHost(host) {
    return String(host?.id || '').startsWith('muse-account:')
      || (host?.icon === 'muse' && !!host?.account_id);
  }
  function museAccountIdOf(host) {
    return host?.account_id
      || (String(host?.id || '').startsWith('muse-account:')
        ? String(host.id).slice('muse-account:'.length) : '');
  }
  const isMuseHost = host => host?.id === 'muse'
    || String(host?.id || '').startsWith('muse:') || isMuseAccountHost(host);
  const museIdOf = host => host?.muse_id
    || (String(host?.id || '').startsWith('muse:') ? String(host.id).slice(5) : '');
  // Official Muse squiggle-M mark (#0082FB), inlined so every page that renders
  // the sidebar gets it without a sprite entry (same artwork as
  // the iOS MuseLogo asset).
  const MUSE_ICON_SVG = '<svg class="ico muse-icon" viewBox="0 0 100 100" aria-hidden="true">'
    + '<path fill="none" stroke="#0082FB" stroke-width="11" stroke-linecap="round" stroke-linejoin="round" d="M20 82 C14 50 22 20 33 24 C42 27 45 48 50 62 C56 46 60 22 70 24 C82 26 84 56 80 82"/></svg>';
  // POST /api/muse/sessions body per mode: account-native chats are
  // created under a Muse account, virtual ones under a Muse.
  function museSessionBody(mode, museId, accountId) {
    if (mode === 'account') return {mode: 'account', account_id: accountId};
    return museId ? {muse_id: museId, mode:'virtual'} : {mode:'virtual'};
  }
  // Normalise GET /api/muse/accounts items for the picker; the
  // account whose group button was clicked stays selectable even if
  // the list read failed or lags the directory.
  function museAccountOptions(items, presetId, presetName) {
    const seen = new Set(), out = [];
    for (const item of items || []) {
      const id = typeof item === 'string' ? item : item?.id;
      if (!id || seen.has(id)) continue;
      seen.add(id);
      out.push({id, name: (typeof item === 'object' && item?.name) || id});
    }
    if (presetId && !seen.has(presetId))
      out.unshift({id: presetId, name: presetName || presetId});
    return out;
  }
  // Muse sessions sit under one collapsible header per server
  // group_kind/group_label （主聊 / Side Chat / 直连模式）,
  // main first, then side, then direct; rows without the fields
  // (older server) form one headerless group and stay flat.
  // Headers default open, so only the closed ones are persisted
  // (state.museClosed), unlike the open-set tree groups.
  function museGroups(chats) {
    const order = {main: 0, side: 1, direct: 2};
    const groups = new Map();
    for (const chat of chats || []) {
      const kind = chat?.group_kind || '', label = chat?.group_label || '';
      const key = kind + '\n' + label;
      if (!groups.has(key)) groups.set(key, {kind, label, chats: []});
      groups.get(key).chats.push(chat);
    }
    // Within a group: the official client's list position
    // (remote_order) is the truth, exactly as the web client
    // shows it; the last-used stamp only breaks ties and
    // orders rows without an upstream position yet.
    for (const group of groups.values())
      group.chats = group.chats.map((chat, i) => [chat, i])
        .sort((a, b) => {
          const ao = Number.isInteger(a[0].remote_order)
            ? a[0].remote_order : null;
          const bo = Number.isInteger(b[0].remote_order)
            ? b[0].remote_order : null;
          if (ao !== null && bo !== null && ao !== bo) return ao - bo;
          if ((ao === null) !== (bo === null)) return ao === null ? 1 : -1;
          return ((b[0].remote_updated_at || 0)
            - (a[0].remote_updated_at || 0)) || a[1] - b[1];
        })
        .map(pair => pair[0]);
    return [...groups.values()].sort((a, b) =>
      (order[a.kind] ?? 3) - (order[b.kind] ?? 3));
  }
  function museGroupKey(hostId, group) {
    return 'muse-group:' + hostId + ':' + group.kind + ':' + group.label;
  }
  function museGroupKeys(hostId, chats) {
    return museGroups(chats).filter(group => group.kind || group.label)
      .map(group => museGroupKey(hostId, group));
  }
  const treePages = new Map();
  let lastTreeMarkup;
  function pageRows(key, rows, render, budget=120, level='panes', expanded=null) {
    return window.TmuxSidebar.pageRows?.(key, rows, render, treePages, budget, level, expanded) ?? rows.map(row => render(row,budget)).join('');
  }
  function treeDetails(key, label, children, count, pad, tail, dshRoot=false, icon='', forceOpen=false) {
    const open = query || forceOpen || state.open.has(key) ? ' open' : '';
    return `<details data-tree="${esc(key)}"${open}${dshRoot?' data-dsh-root':''}><summary${dshRoot?` title="${esc(label)}"`:''}><span class="caret">▶</span>`
      + icon
      + `<span class="tree-label" style="padding-left:${pad}px">${esc(label)}</span>`
      + `<span class="tree-count">${count}</span>${tail || ''}</summary>`
      + `<div class="tree-children">${open ? children() : ''}</div></details>`;
  }

  function paneRow(pane, projectHost = null) {
    const status = state.states.get(pane.id) || 'unknown';
    const starred = state.favorites.has(pane.id);
    const title = window.TmuxRecents?.displayName?.(pane, false) || pane.custom_name || pane.title || `pane ${pane.index ?? ''} · ${pane.command || ''}`;
    const name = !projectHost && pane.number ? '#'+pane.number+' · '+title : title;
    const ref = projectHost ? window.TmuxSidebar.projectPaneRef(pane, projectHost) : '';
    const need = state.needs.get(pane.id);
    const badge = need
      ? `<span class="tneed" title="等你回答：${esc((need.title || '').trim() || '菜单') }">等你</span>` : '';
    return `<button class="tpane${need ? ' needs-you' : ''}${state.activePanes.has(pane.id) ? ' in-grid' : ''}" data-pane="${esc(pane.id)}" title="${esc(ref ? title+' · '+ref : pane.path || '')}">`
      + `<span class="trow"><span class="tstate ${esc(status)}"></span><span class="tname">${esc(name)}</span>${ref ? `<small class="project-ref">${esc(ref)}</small>` : ''}${badge}`
      + `<span class="tstar ${starred ? 'on' : ''}" data-star="${esc(pane.id)}" role="button" tabindex="-1"`
      + ` title="${starred ? '取消收藏' : '收藏到主页'}">`
      + `<svg class="ico"><use href="#i-${starred ? 'star-fill' : 'star'}"/></svg></span></span>`
      + (ref ? '' : `<span class="tmeta">${esc([pane.command, pane.session].filter(Boolean).join(' · '))}</span>`) + '</button>';
  }

  let projects = null, projectError = '', loadingProjects = false;
  let projectView = false, query = '', expandNewProjects = false;
  function selectView(on) {
    if (projectView !== on) expandNewProjects = false;
    projectView = on;
    try { localStorage.setItem('tw-project-view', on ? '1' : '0'); } catch {}
    const browsingOther = !$('bot-panel').hidden || $('room-panel')?.hidden === false;
    $('host-view').setAttribute('aria-pressed', String(!on && !browsingOther));
    $('project-view').setAttribute('aria-pressed', String(on && !browsingOther));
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
      window.TmuxRecents?.setProjects?.(projects.memberships);
      if (projectView && expandNewProjects) {
        for (const name of ['', ...projects.names]) state.open.add('project:'+name);
        saveOpen();
      }
      projectError = '';
    } catch (error) { projectError = error.message; }
    finally { loadingProjects = false; if (projectView) renderTree(); }
  }
  function renderTree() {
    const tree = $('tree');
    if (!tree) return;
    const update = html => {
      if (lastTreeMarkup === html) return;
      const focused = document.activeElement;
      const key = focused?.closest('details[data-tree]')?.dataset.tree;
      const pane = focused?.closest('[data-pane]')?.dataset.pane;
      const scrollTop = tree.scrollTop;
      tree.innerHTML = html;
      lastTreeMarkup = html;
      if (key !== undefined) {
        const group = tree.querySelector(`details[data-tree="${CSS.escape(key)}"]`);
        const row = pane && group?.querySelector(`button[data-pane="${CSS.escape(pane)}"]`);
        (row || group?.firstElementChild)?.focus({preventScroll:true});
      }
      tree.scrollTop = scrollTop;
    };
    const terms=window.TmuxSearch.tokens(query);
    const matches=(pane,host)=>{
      const text=[...(pane.search_aliases||[]),pane.prefix&&pane.prefix+'#'+pane.number,host.id,host.name,pane.id,pane.session,pane.title,pane.custom_name,pane.provider,pane.target,
        pane.muse_id,pane.muse_name,museIdOf(host),pane.account_id,pane.mode,host.account_id,
        pane.group_kind,pane.group_label,
        pane.window_name,pane.workspace,pane.path,pane.command,pane.number && '#'+pane.number].filter(Boolean).join(' ').toLowerCase();
      return terms.every(term=>/^#\d+$/.test(term)?term==='#'+pane.number||pane.search_aliases?.includes(term):window.TmuxSearch.matches(text,term));
    };
    const hosts=query?state.hosts.map(host=>({...host,panes:(host.panes||[]).filter(p=>matches(p,host)),
      chat_sessions:(host.chat_sessions||[]).filter(p=>matches(p,host))})).filter(h=>h.panes.length||h.chat_sessions.length):state.hosts;
    if (projectView) {
      if (!projects) { update(esc(projectError || '正在读取项目…')); return; }
      const groups = window.TmuxSidebar.projectGroups(hosts, query ? [] : projects.names, projects.memberships);
      update(pageRows('/projects',groups,([name,members],memberBudget) => {
        const key = 'project:' + name;
        return treeDetails(key, name || '未归入项目',
          () => pageRows(key, members, ({pane,host}) => paneRow(pane,host),memberBudget), members.length, 0);
      },120,'projects',([name]) => query || state.open.has('project:'+name)) || (query ? '没有匹配的会话' : '还没有项目'));
      return;
    }
    if (query && !hosts.length) { update('没有匹配的会话'); return; }
    if (!hosts.length) {
      update('<div class="empty" style="margin:10px;padding:14px;font-size:12px">还没有会话</div>');
      return;
    }
    function sessionRows(host,hostBudget) {
      const sessions = new Map();
      for (const pane of host.panes || []) {
        const session = ownerSession(pane);
        if (!sessions.has(session)) sessions.set(session, new Map());
        const windows = sessions.get(session), wkey = `${pane.window}:${pane.window_name || ''}`;
        if (!windows.has(wkey)) windows.set(wkey, []);
        windows.get(wkey).push(pane);
      }
      const chats=window.TmuxSidebar.dshTree?.(host,host.chat_sessions||[],hostBudget,treePages,
        key=>query||state.open.has(key),(key,label,count,children,dshRoot)=>treeDetails(key,label,children,count,4,'',!!dshRoot),
        p=>`<a class="tpane dsh-row" href="/?pane=${encodeURIComponent(p.id)}&amp;mode=chat">${p.number?`<span class="pane-num">#${esc(p.number)}</span>`:''}<span>${esc(p.title)}</span></a>`)||'';
      // Muse sessions group under a collapsible header per server
      // group （主聊 / Side Chat / 直连模式） under their host
      // row, with the host's online dot and their #N, like the
      // console sidebar. Headerless rows (older server) stay flat.
      const museOnline=host.status!=='offline';
      const museRow=p=>{const museName=p.muse_name||host.name||'Muse';
          const accountMode=p.mode==='account'||isMuseAccountHost(host);
          const title=window.TmuxRecents?.displayName?.({...p,muse_name:museName},false)||p.title||'Muse 对话';
          return `<a class="tpane dsh-row muse-row" href="/?pane=${encodeURIComponent(p.id)}&amp;mode=chat" title="${esc(museName)}${accountMode?' · 账号原生':''} ${museOnline?'在线':'离线'}"><span class="tstate ${museOnline?'idle':''}"></span>${p.number?`<span class="pane-num">#${esc(p.number)}</span>`:''}<span>${esc(title)}</span>${accountMode?'<span class="muse-mode-badge">账号</span>':''}</a>`;};
      const museRows=pageRows('muse-groups:'+host.id,
        museGroups((host.chat_sessions||[]).filter(p=>String(p.id).startsWith('muse:'))),
        (group,room)=>{
          if(!group.kind&&!group.label)
            return pageRows('muse:'+host.id,group.chats,museRow,room);
          const key=museGroupKey(host.id,group);
          return treeDetails(key,group.label||group.kind,
            ()=>pageRows(key,group.chats,museRow,room),group.chats.length,4,'',false,'',
            !!query||!state.museClosed.has(key));
        },hostBudget,'windows',
        group=>!!query||(!group.kind&&!group.label)
          ||!state.museClosed.has(museGroupKey(host.id,group)));
      return museRows + chats + pageRows(host.id, [...sessions], ([session, windows],sessionBudget) => {
        const key = host.id + '/' + session;
        return treeDetails(key, session, () => pageRows(key, [...windows], ([wkey, panes],windowBudget) => {
          const first = panes[0], windowKey = key + '/' + wkey;
          const label = `${first.window ?? ''}${first.window_name ? ': ' + first.window_name : ''}`;
          return treeDetails(windowKey, label, () => {
            const ordered = [...panes].sort((a, b) => Number(state.needs.has(b.id)) - Number(state.needs.has(a.id)));
            return pageRows(windowKey, ordered, pane => paneRow(pane),windowBudget);
          }, panes.length, 8);
        },sessionBudget,'windows',([wkey]) => query || state.open.has(key+'/'+wkey)), windows.size, 4);
      },hostBudget,'sessions',([session]) => query || state.open.has(host.id+'/'+session));
    }
    update(pageRows('/hosts',hosts,(host,hostBudget) => {
      const tail = `<button class="trefresh" type="button" data-refresh-host="${esc(host.id)}"`
        + ` title="刷新这台主机" aria-label="刷新主机"><svg class="ico"><use href="#i-refresh"/></svg></button>`;
      const museEdit = isMuseAccountHost(host)
        ? `<button class="trefresh" type="button" data-muse-edit-account="${esc(museAccountIdOf(host))}" title="编辑账号 ${esc(host.name || '')}" aria-label="编辑账号"><svg class="ico" aria-hidden="true"><use href="#i-pencil"/></svg></button>` : '';
      const museRefresh = isMuseAccountHost(host) ? `<button class="trefresh" type="button" data-muse-refresh-account="${esc(museAccountIdOf(host))}" title="刷新 ${esc(host.name || '')} 的 Side Chat 列表" aria-label="刷新 Side Chat 列表"><svg class="ico"><use href="#i-refresh"/></svg></button>` : '';
      const museTail = museRefresh + museEdit + `<button class="trefresh" type="button" data-muse-new="${esc(host.id)}" data-muse-id="${esc(museIdOf(host))}" data-muse-account-id="${esc(museAccountIdOf(host))}" data-muse-name="${esc(host.name || 'Muse')}" title="在 ${esc(host.name || 'Muse')} 新建对话" aria-label="在 ${esc(host.name || 'Muse')} 新建对话"><span aria-hidden="true">+</span></button>`;
      const museIcon = (host.icon === 'muse' || isMuseAccountHost(host))
        ? `<span class="muse-host-icon" role="img" aria-label="Muse 账号" title="Muse 账号">${MUSE_ICON_SVG}</span>` : '';
      return treeDetails(host.id, host.name || host.id, () => sessionRows(host,hostBudget), (host.panes || []).length+(host.chat_sessions||[]).length, 0, isMuseHost(host)?museTail:host.kind==='chat'?'':tail, false, museIcon);
    },120,'hosts',host => query || state.open.has(host.id)));
  }

  function ownerSession(pane) {
    const parts = pane.id.split('~'), session = pane.session || 'default';
    return parts.length === 3 ? parts[1] + '/' + session : session;
  }

  function saveOpen() {
    try { localStorage.setItem('tmux-tree-open', JSON.stringify([...state.open])); } catch {}
    try { localStorage.setItem('tmux-muse-group-closed', JSON.stringify([...state.museClosed])); } catch {}
  }

  function loadOpen() {
    try {
      const saved = JSON.parse(localStorage.getItem('tmux-tree-open') || '[]');
      if (Array.isArray(saved)) state.open = new Set(saved);
    } catch {}
    try {
      const closed = JSON.parse(localStorage.getItem('tmux-muse-group-closed') || '[]');
      if (Array.isArray(closed)) state.museClosed = new Set(closed.filter(key => typeof key === 'string'));
    } catch {}
  }

  function treeKeys() {
    if (projectView) return projects ? window.TmuxSidebar.projectGroups(state.hosts, projects.names, projects.memberships).map(([name]) => 'project:'+name) : [];
    const keys = [];
    for (const host of state.hosts) {
      keys.push(host.id,...(window.TmuxSidebar.dshKeys?.(host)||[]));
      for (const pane of host.panes || []) {
        keys.push(`${host.id}/${ownerSession(pane)}`);
        keys.push(`${host.id}/${ownerSession(pane)}/${pane.window}:${pane.window_name || ''}`);
      }
    }
    return keys;
  }

  let dshRetry;
  async function loadHosts() {
    try {
      if (projectView) loadProjects();
      const data = await api('/api/hosts');
      state.hosts = [...(data.hosts || []), ...(data.chat_hosts || [])];
      clearTimeout(dshRetry);
      if(data.dsh_pending)dshRetry=setTimeout(loadHosts,1500);
      window.TmuxSidebar.setHosts(state.hosts);
      renderTree();
      if (window.TmuxRecents) TmuxRecents.setHosts(state.hosts);
      if (state.hooks.onHosts) state.hooks.onHosts(state.hosts);
      refreshStates().catch(() => {});
      loadFavorites().catch(() => {});
    } catch (error) {
      const tree = $('tree');
      if (tree) lastTreeMarkup = null;
      if (tree) tree.innerHTML = `<div class="empty" style="margin:10px;padding:14px;font-size:12px">${esc(error.message)}</div>`;
    }
  }

  async function refreshStates() {
    try {
      const data = await api('/api/panes/status');
      state.states = new Map((data.panes || []).map(item => [item.id, item.status]));
      window.TmuxBotSidebar?.setStates(data.panes || []);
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

  function toast(text, ms = 1800) {
    const el = document.querySelector('.shell-toast');
    if (!el) { alert(text); return; }
    el.textContent = text;
    el.classList.add('show');
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => el.classList.remove('show'), ms);
  }

  // 新建 Muse 对话先选模式（与 console 同文案）：虚拟会话（默认）与
  // 账号原生都走 POST /api/muse/sessions（账号原生带 account_id），
  // Side Chat 从 daemon 预创建池领取真实对话。从账号分组点 + 时
  // 预选账号原生与该账号。
  // Resolves {mode, accountId} | null (cancelled).
  async function loadMuseAccounts(presetId, presetName) {
    try {
      const data = await api('/api/muse/accounts',
        {headers: {'X-Tmuxweb-Muse': 'chat'}});
      return museAccountOptions(data.items || data.accounts || [],
        presetId, presetName);
    } catch { return museAccountOptions([], presetId, presetName); }
  }
  // muse-accounts.js (settings page + account dialogs) loads
  // lazily on pages that do not include it statically.
  function withMuseAccounts(fn) {
    if (window.TmuxMuseAccounts) { fn(window.TmuxMuseAccounts); return; }
    const script = document.createElement('script');
    script.src = '/assets/muse-accounts.js';
    script.onload = () => fn(window.TmuxMuseAccounts);
    document.head.appendChild(script);
  }
  function chooseMuseMode(museName, accounts, presetAccountId) {
    return new Promise(resolve => {
      let selected = 'virtual';
      if (presetAccountId) selected = 'account';
      const box = document.createElement('div');
      box.style.cssText = 'position:fixed;inset:0;z-index:94;display:flex;'
        + 'align-items:center;justify-content:center;padding:20px;'
        + 'background:rgba(0,0,0,.32)';
      const choice = (value, label, description) =>
        `<button type="button" data-muse-mode="${value}" aria-pressed="${value === selected}"
          style="display:block;width:100%;text-align:left;margin-top:8px;padding:10px 12px;
          border:1px solid var(--line,#ddd);border-radius:10px;background:var(--card,#fff);
          color:var(--ink,#222);cursor:pointer;font:inherit">
          <strong>${label}</strong>
          <span style="display:block;margin-top:2px;color:var(--muted,#777);font-size:11.5px">${description}</span>
        </button>`;
      box.innerHTML = `<div role="dialog" aria-modal="true" aria-label="新建 Muse 对话"
          style="width:100%;max-width:360px;background:var(--card,#fff);color:var(--ink,#222);
          border:1px solid var(--line,#ddd);border-radius:14px;padding:16px">
        <div style="font-size:13px;font-weight:600">新建 Muse 对话</div>
        <div style="margin-top:6px;font-size:11.5px;line-height:1.55;color:var(--muted,#777)">在 ${esc(museName)} 新建对话，选择模式</div>
        ${choice('virtual', '虚拟会话', 'Muse app 不可见，由主聊处理（默认）')}
        ${choice('account', '账号原生', accounts.length
          ? '在所选 Muse 账号下创建原生对话，Muse app 可见'
          : '暂无 Muse 账号，先用下方「添加 Muse 账号」登录')}
        ${accounts.length ? `<label data-muse-account-wrap
            style="display:block;margin:6px 2px 0 12px;font-size:11.5px;color:var(--muted,#777)">选择账号
            <select data-muse-account
              style="display:block;width:100%;margin-top:4px;padding:8px 10px;border:1px solid var(--line,#ddd);border-radius:9px;background:var(--card,#fff);color:var(--ink,#222);font:inherit">
            ${accounts.map(account => `<option value="${esc(account.id)}"${account.id === (presetAccountId || accounts[0].id) ? ' selected' : ''}>${esc(account.name && account.name !== account.id ? `${account.name}（${account.id}）` : account.id)}</option>`).join('')}
            </select></label>` : ''}
        ${choice('add_account', '＋ 添加 Muse 账号',
          '手机号/邮箱验证码登录（推荐），导入与服务器浏览器为备选')}
        <div style="display:flex;gap:10px;margin-top:14px">
          <button type="button" data-muse-mode-cancel
            style="flex:1;height:34px;border-radius:9px;border:1px solid var(--line,#ddd);
            background:var(--card,#fff);color:var(--ink,#222);cursor:pointer;font:inherit">取消</button>
          <button type="button" data-muse-mode-ok
            style="flex:1;height:34px;border-radius:9px;border:1px solid var(--accent,#c96442);
            background:var(--accent,#c96442);color:#fff;cursor:pointer;font:inherit">创建</button>
        </div>
      </div>`;
      const paint = () => {
        for (const node of box.querySelectorAll('[data-muse-mode]')) {
          const on = node.dataset.museMode === selected;
          node.setAttribute('aria-pressed', on ? 'true' : 'false');
          node.style.borderColor = on ? 'var(--accent,#c96442)' : 'var(--line,#ddd)';
          node.style.background = on ? 'var(--card-hover,#f3f2ed)' : 'var(--card,#fff)';
          node.style.boxShadow = on ? 'inset 0 0 0 1px var(--accent,#c96442)' : 'none';
        }
        const wrap = box.querySelector('[data-muse-account-wrap]');
        if (wrap) wrap.style.display = selected === 'account' ? 'block' : 'none';
        box.querySelector('[data-muse-mode-ok]').textContent =
          selected === 'add_account' ? '去登录' : '创建';
      };
      const finish = value => { box.remove(); resolve(value); };
      const done = () => finish({mode: selected,
        accountId: selected === 'account'
          ? (box.querySelector('[data-muse-account]')?.value || presetAccountId || '')
          : ''});
      for (const node of box.querySelectorAll('[data-muse-mode]')) {
        node.onclick = () => { selected = node.dataset.museMode; paint(); };
        node.ondblclick = () => { selected = node.dataset.museMode; done(); };
      }
      const accountSelect = box.querySelector('[data-muse-account]');
      if (accountSelect) accountSelect.onchange = () => {
        selected = 'account'; paint(); };
      box.querySelector('[data-muse-mode-cancel]').onclick = () => finish(null);
      box.querySelector('[data-muse-mode-ok]').onclick = () => done();
      box.onclick = event => { if (event.target === box) finish(null); };
      box.onkeydown = event => {
        if (event.key === 'Escape') { event.preventDefault(); finish(null); }
      };
      paint();
      document.body.appendChild(box);
      // Default action is the preselected mode (virtual, or the
      // account whose group button was clicked).
      box.querySelector('[data-muse-mode-ok]').focus();
    });
  }
  let museNewBusy = false;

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
    $('pane-search').oninput = event => { query = event.target.value.trim().toLowerCase(); treePages.clear(); renderTree(); };
    let savedView = false;
    try { savedView = localStorage.getItem('tw-project-view') === '1'; } catch {}
    selectView(savedView);
    tree?.addEventListener('toggle', event => {
      if (query || !tree.contains(event.target)) return;
      const details = event.target.closest('details[data-tree]');
      if (!details) return;
      const key = details.dataset.tree;
      // Muse group headers default open: persist the closed ones.
      const museGroup = key.startsWith('muse-group:');
      if (details.open === (museGroup ? !state.museClosed.has(key) : state.open.has(key))) return;
      if (projectView) expandNewProjects = false;
      if (museGroup) {
        if (details.open) state.museClosed.delete(key);
        else state.museClosed.add(key);
      } else if (details.open) state.open.add(key);
      else state.open.delete(key);
      saveOpen();
      renderTree();
    }, true);

    tree?.addEventListener('click', event => {
      const range = event.target.closest('[data-session-range]');
      if (range) { window.TmuxSidebar.toggleSessionRange(range,treePages,tree,renderTree); return; }
      const pageButton = event.target.closest('.tree-page button');
      if (pageButton) {
        window.TmuxSidebar.changeTreePage?.(pageButton, treePages, tree, renderTree);
        return;
      }
      const star = event.target.closest('[data-star]');
      if (star) { event.preventDefault(); event.stopPropagation(); toggleStar(star.dataset.star); return; }
      const museEdit = event.target.closest('[data-muse-edit-account]');
      if (museEdit) {
        event.preventDefault(); event.stopPropagation();
        withMuseAccounts(accounts => accounts?.editAccount(
          museEdit.dataset.museEditAccount, () => renderTree()));
        return;
      }
      const museNew = event.target.closest('[data-muse-new]');
      if (museNew) {
        event.preventDefault(); event.stopPropagation();
        if (museNewBusy) {
          toast('正在创建 Side Chat（池空时排队等待补池）…', 4200);
          return;
        }
        museNew.disabled = true;
        const museId = museNew.dataset.museId || '';
        const museName = museNew.dataset.museName || 'Muse';
        const presetAccountId = museNew.dataset.museAccountId || '';
        const post = (url, body) => api(url, {method:'POST',
          headers:{'Content-Type':'application/json','X-Tmuxweb-Muse':'chat'},
          body:JSON.stringify(body)});
        (async () => {
          const accounts = await loadMuseAccounts(presetAccountId, museName);
          const picked = await chooseMuseMode(museName, accounts, presetAccountId);
          if (!picked) { museNew.disabled = false; return; }
          const mode = picked.mode, accountId = picked.accountId;
          if (mode === 'add_account') {
            museNew.disabled = false;
            withMuseAccounts(accounts => accounts?.addAccount(() => {
              toast('账号已添加，再点 + 即可创建账号原生对话', 4200);
              loadHosts();
            }));
            return;
          }
          if (mode === 'account' && !accountId) {
            museNew.disabled = false;
            toast('暂无 Muse 账号，先用「添加 Muse 账号」登录', 4200);
            return;
          }
          museNewBusy = true;
          try {
            let made;
            if (mode === 'side_chat') {
              // The claim long-waits server-side while the pool
              // refills (up to 600s); keep the toast up until it
              // settles, and never leave the click unanswered.
              toast('正在创建 Side Chat（池空时排队等待补池）…', 600000);
              made = await post('/api/muse/channels',
                                museId ? {muse_id:museId, title:''} : {title:''});
              toast('Side Chat 已创建');
            } else if (mode === 'account') {
              made = await post('/api/muse/sessions',
                museSessionBody('account', museId, accountId));
              toast('账号原生对话已创建');
            } else {
              // Attribute the new chat to this Muse; a server that
              // does not know muse_id/mode yet (validation error
              // naming it) gets one plain retry, not a dead button.
              made = await post('/api/muse/sessions',
                museSessionBody('virtual', museId, '')).catch(error => {
                if (/extra|unsupported|unexpected|unrecognized|unknown field|not supported/i.test(error.message))
                  return post('/api/muse/sessions', {});
                throw error;
              });
            }
            const sid = made.pane?.startsWith('muse:') ? made.pane.slice(5)
              : [made.session, made.id, made.item?.id].find(v => typeof v === 'string' && v)?.replace(/^muse:/, '');
            if (sid) location = '/?pane=' + encodeURIComponent('muse:' + sid) + '&mode=chat';
            else { museNew.disabled = false; loadHosts(); }
          } catch (error) {
            museNew.disabled = false;
            if (mode === 'side_chat' && error.status === 503)
              toast('Muse 离线，无法创建 Side Chat', 4200);
            else if (mode === 'side_chat')
              toast('创建 Side Chat 失败：' + error.message, 4200);
            else if (mode === 'account')
              toast('创建账号原生对话失败：' + error.message, 4200);
            else toast('Muse 操作失败：' + error.message, 4200);
          } finally { museNewBusy = false; }
        })();
        return;
      }
      const museRefresh = event.target.closest('[data-muse-refresh-account]');
      if (museRefresh) { event.preventDefault(); event.stopPropagation(); refreshMuseAccount(museRefresh.dataset.museRefreshAccount, museRefresh); return; }
      const refresh = event.target.closest('[data-refresh-host]');
      if (refresh) { event.preventDefault(); event.stopPropagation(); refreshHost(refresh.dataset.refreshHost, refresh); return; }
      const row = event.target.closest('[data-pane]');
      if (row && state.hooks.onPane) state.hooks.onPane(row.dataset.pane, row);
    });

    $('tree-expand')?.addEventListener('click', () => { expandNewProjects = projectView; state.open = new Set(treeKeys()); state.museClosed.clear(); saveOpen(); renderTree(); });
    $('tree-collapse')?.addEventListener('click', () => { expandNewProjects = false; state.open = new Set(); for (const host of state.hosts) for (const key of museGroupKeys(host.id, (host.chat_sessions || []).filter(p => String(p.id).startsWith('muse:')))) state.museClosed.add(key); saveOpen(); renderTree(); });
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

  async function refreshMuseAccount(accountId, button) {
    if (!accountId || button?.classList.contains('busy')) return;
    button?.classList.add('busy');
    try {
      const r = await api(`/api/muse/accounts/${encodeURIComponent(accountId)}/sync?history=0`, {method: 'POST'});
      await loadHosts();
      toast(r.created ? `已刷新，新增 ${r.created} 个对话` : '已刷新');
    } catch (error) { toast('刷新失败：' + error.message, 4200); }
    finally { button?.classList.remove('busy'); }
  }

  async function refreshHost(hostId, button) {
    if (!hostId) return;
    button?.classList.add('busy');
    try {
      const data = await api(`/api/hosts?refresh=1&host=${encodeURIComponent(hostId)}`);
      state.hosts = [...(data.hosts || []), ...(data.chat_hosts || [])];
      clearTimeout(dshRetry);
      if(data.dsh_pending)dshRetry=setTimeout(loadHosts,1500);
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
    state.activePanes = wanted;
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
      window.TmuxWorkspaceJump?.mount?.({
        panes: () => state.hosts.flatMap(host => (host.panes || []).map(pane => ({
          ...pane, host_id:pane.host_id || host.id, host_name:pane.host_name || host.name || host.id,
        }))),
        titleFor: pane => window.TmuxRecents?.displayName?.(pane, false) || pane.custom_name || window.TmuxRecents?.customLabel?.(pane.id) || pane.title,
        labelFor: pane => (pane.prefix || '') + '#' + pane.number,
        recent: () => window.TmuxRecents?.recentIds?.() || [],
        selected: () => null,
        select: id => {
          if (narrow()) syncCollapsed(true);
          state.hooks.onPane?.(id);
        },
      });
      // 「最近」块：三个页面同一份实现（assets/recents.js），点一行交给页面自己处理
      if (window.TmuxRecents) {
        TmuxRecents.mount({
          loadProjects,
          onPick: pane => {
            TmuxRecents.touch(pane);
            if (state.hooks.onPane) state.hooks.onPane(pane);
          },
        });
        TmuxRecents.setHosts(state.hosts);
      }
      // 侧栏自己的星和"最近"里的星是同一份收藏，谁点了都要同步
      window.addEventListener('tmuxweb:favorites', () => loadFavorites().catch(() => {}));
      // Plugin toggled in settings: its chat host rows must
      // appear/vanish at once, not at the 20s sweep.
      document.addEventListener('tmuxweb:plugins-changed', () => loadHosts());
      loadHosts();
      setInterval(() => { if (!document.hidden) loadHosts(); }, 20000);
      setInterval(() => { if (!document.hidden) refreshStates(); }, 10000);
      return {hosts: () => state.hosts, reload: loadHosts, toast, setHosts, setFavorites};
    },
  };
})();
