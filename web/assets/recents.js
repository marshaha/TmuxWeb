/* 「最近」块 —— 控制台 / 主页看板 / 多窗口 共用同一份实现。
 *
 *   TmuxRecents.mount({ onPick, hideWhenFiles })
 *   TmuxRecents.setHosts(hosts) / setStates(map) / markActive(paneIds) / refresh()
 *
 * 三处侧栏只有「点了之后干什么」不一样：控制台切到那个会话，多窗口把它加成一格，
 * 主页跳到控制台。其余（清单、钉子、收藏、改名、筛选）全在这里，别再各写一份。
 */
(() => {
  const MAX_ROWS = 20;
  const VIEW_KEY = 'tmuxweb.recentSidebar';

  const $ = id => document.getElementById(id);
  const esc = value => String(value ?? '').replace(/[&<>"']/g, ch =>
    ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[ch]));

  async function api(url, options = {}) {
    const response = await fetch(url, {
      credentials: 'same-origin', headers: {'Accept': 'application/json'}, ...options,
    });
    if (response.status === 401) { location = '/login'; throw new Error('登录失效'); }
    if (!response.ok) {
      let detail = {};
      try { detail = await response.json(); } catch {}
      throw new Error((detail && detail.detail) || `HTTP ${response.status}`);
    }
    return response.json();
  }

  // 三个页面各有自己的 SVG sprite；缺的这几个图标由这里补，页面不用再抄一遍
  const ICONS = {
    'i-chevron': '<path d="m6.5 9.5 5.5 5.5 5.5-5.5"/>',
    'i-pin': '<path d="M9.5 3.5h5M12 3.5v6.2M8.4 9.7h7.2l1.4 3.4H7l1.4-3.4ZM12 13.1v7.4"/>',
    'i-pin-fill': '<path d="M9.5 3.5h5M12 3.5v6.2M8.4 9.7h7.2l1.4 3.4H7l1.4-3.4Z" fill="currentColor" stroke="currentColor"/><path d="M12 13.1v7.4"/>',
    'i-pencil': '<path d="M4.6 19.4h3.2L19 8.2a2.1 2.1 0 0 0-3-3L4.8 16.4Z"/><path d="m14.6 6.6 3 3"/>',
    'i-star': '<path d="m12 4.6 2.4 5 5.5.8-4 3.9.9 5.5-4.8-2.6-4.8 2.6.9-5.5-4-3.9 5.5-.8z"/>',
    'i-star-fill': '<path d="m12 4.6 2.4 5 5.5.8-4 3.9.9 5.5-4.8-2.6-4.8 2.6.9-5.5-4-3.9 5.5-.8z" fill="currentColor"/>',
    'i-close': '<path d="M6.5 6.5l11 11M17.5 6.5l-11 11"/>',
  };
  function ensureIcons() {
    let sprite = document.getElementById('tmux-recents-sprite');
    const missing = Object.keys(ICONS).filter(id => !document.getElementById(id));
    if (!missing.length) return;
    if (!sprite) {
      sprite = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
      sprite.setAttribute('id', 'tmux-recents-sprite');
      sprite.setAttribute('width', '0');
      sprite.setAttribute('height', '0');
      sprite.setAttribute('aria-hidden', 'true');
      sprite.style.position = 'absolute';
      sprite.innerHTML = '<defs></defs>';
      document.body.appendChild(sprite);
    }
    const defs = sprite.querySelector('defs');
    for (const id of missing) {
      defs.insertAdjacentHTML('beforeend',
        `<symbol id="${id}" viewBox="0 0 24 24">${ICONS[id]}</symbol>`);
    }
  }

  const state = {
    entries: [], inventory: new Map(), projects: new Map(), states: new Map(), favorites: new Set(),
    hooks: {}, block: null, list: null, signature: '', visible: false, loaded: false, error: false,
    renaming: null, active: new Set(), suppressClickAt: 0, mounted: false,
  };

  function paneById(id) { return state.inventory.get(id); }

  // Reuse the host-scoped Bot catalog and the project map used by the tree.
  // A regular state sweep never starts a lookup.
  const requested = new Map();
  function loadBotNames(entries) {
    if (!state.visible || !window.TmuxBotSidebar?.chatNames) return;
    const ids = new Set(), now = Date.now();
    for (const entry of entries) {
      const found = paneById(entry.pane);
      if (!found?.pane.bot_chat || now - (requested.get(found.host.id) || 0) < 30000) continue;
      ids.add(found.host.id);
      requested.set(found.host.id, now);
    }
    if (ids.size) window.TmuxBotSidebar.chatNames([...ids]).then(render).catch(() => {
      for (const id of ids) requested.delete(id);
    });
  }

  // 一个 pane 的“人起的名字”：钉子上的 → 收藏处的（没有就空串）
  function nameFor(id) {
    const entry = state.entries.find(item => item.pane === id);
    if (!entry) return '';
    return (entry.label || '').trim() || (entry.title || '').trim();
  }

  // 用户自己起的名字（收藏标签）。自动生成的标题不算：它一旦被当成"人起的名字"，
  // 就会盖住 tmux 窗口名，改窗口名时标题看起来毫无反应。
  function customLabel(id) {
    const entry = entryFor(id);
    return entry && entry.label ? String(entry.label).trim() : '';
  }

  // Kimi can relabel several resumed panes "Greeting". Keep explicit names,
  // then use a distinct tmux window/session without writing to the native title.
  function displayName(pane, recent = true) {
    const saved = pane.custom_name || (recent ? nameFor(pane.id) : customLabel(pane.id));
    let title = saved || '';
    if (!title && pane.provider === 'kimi' && /^greeting$/i.test((pane.title || '').trim())) {
      const win = pane.window_name;
      title = (win && !/^(greeting|kimi(-code)?|zsh|bash|sh|chat)$/i.test(win) && win)
        || pane.session || pane.target || pane.id;
    }
    if (!title && pane.bot_chat && window.TmuxBotSidebar?.automaticTitle?.(pane)) {
      title = window.TmuxBotSidebar.topic(pane.host_id || 'localhost',pane) || '';
    }
    if (!title) title = pane.title || '';
    // Multi-Muse: a session title carries its Muse's name wherever
    // it surfaces outside that Muse's own sidebar group (recents,
    // console header, project view).
    const museName = pane.provider === 'muse' || String(pane.id).startsWith('muse:')
      ? (pane.muse_name || pane.host_name || '') : '';
    if (museName && museName !== 'Muse' && !title.includes(museName))
      return title ? `${title} · ${museName}` : museName;
    return title;
  }

  function labelFor(id) {
    const found = paneById(id);
    if (!found) return null;
    const {pane, host} = found;
    // a harness chat has no window; its own title is what tells it apart
    if (pane.provider === 'dsh' || pane.provider === 'muse'
        || pane.provider === 'workbuddy') {
      const owner = pane.provider === 'muse'
        ? (pane.muse_name || host.name || 'Muse')
        : pane.provider === 'workbuddy' ? 'WorkBuddy' : 'dsh';
      const title = displayName(pane, false) || pane.title || pane.id;
      return title.includes(owner) ? title : `${title} · ${owner}`;
    }
    const win = `${pane.session}${pane.window_name ? ': ' + pane.window_name : ''}`;
    return `${host.name || host.id} · ${win}`;
  }

  function relativeTime(stamp) {
    const seconds = Math.max(0, Math.round(Date.now() / 1000 - Number(stamp || 0)));
    if (!seconds) return '';
    if (seconds < 60) return '刚刚';
    if (seconds < 3600) return `${Math.floor(seconds / 60)} 分钟`;
    if (seconds < 86400) return `${Math.floor(seconds / 3600)} 小时`;
    return `${Math.floor(seconds / 86400)} 天`;
  }

  const filesOpen = () =>
    state.hooks.hideWhenFiles && (() => {
      const panel = $('file-panel');
      if (!panel || panel.hidden) return false;
      return true;
    })();

  // ---------------------------------------------------------------- render
  function recentRow(entry) {
    const found = paneById(entry.pane);
    const {host, pane} = found || {};
    const chat = pane?.bot_chat;
    const bot = chat && (window.TmuxBotSidebar?.cachedName?.(host.id,chat) || chat.split('/')[0]);
    const projects = state.projects.get(entry.pane) || [];
    const custom = (entry.label || '').trim();
    const favorite_name = (entry.title || '').trim();
    const automatic = chat && !custom && !favorite_name && window.TmuxBotSidebar?.automaticTitle?.(pane);
    const topicKey = automatic ? JSON.stringify([host.id,pane.id,chat]) : '';
    const fallback = (automatic && window.TmuxBotSidebar.topic(host.id,pane)) || (pane && displayName(pane, false)) ||
      pane?.window_name || pane?.session || labelFor(entry.pane) || entry.pane;
    const label = custom || favorite_name || fallback;
    const ref = pane?.number ? (pane.prefix || '') + '#' + pane.number : entry.number ? '#' + entry.number : '';
    const context = found ? [host.name || host.id, pane.session !== label && pane.session].filter(Boolean).join(' · ') : '未连接';
    const botKey = chat && host.id + '/' + chat.split('/')[0];
    return {...entry, label, ref, context, bot, botKey, projects, topicKey};
  }

  // First choose projects from real visits. Joining their other members must
  // never manufacture visits or recursively pull in an unrelated project.
  function sections(terms) {
    const visits = new Map(), projects = new Set();
    let count = 0;
    for (const entry of state.entries) {
      if (!entry.pinned && (!paneById(entry.pane) || ++count > MAX_ROWS)) continue;
      visits.set(entry.pane,entry);
      for (const name of state.projects.get(entry.pane) || []) projects.add(name);
    }
    if (projects.size) {
      for (const [pane,names] of state.projects) {
        if (!visits.has(pane) && paneById(pane) && names.some(name=>projects.has(name))) {
          visits.set(pane,{pane,visited_at:0});
        }
      }
    }
    loadBotNames(visits.values());
    const groups = new Map();
    function add(key,title,row) {
      if (!groups.has(key)) groups.set(key,{key,title,rows:[],last:0});
      const group=groups.get(key);
      group.rows.push(row);
      group.last=Math.max(group.last,row.visited_at || 0);
    }
    for (const entry of visits.values()) {
      const row=recentRow(entry);
      if (row.projects.length) {
        for (const name of row.projects) if (projects.has(name)) add('project/'+name,'项目 · '+name,row);
      } else if (row.botKey) add('bot/'+row.botKey,'Bot · '+row.bot,row);
      else add('other','其他会话',row);
    }
    const result=[];
    for (const group of groups.values()) {
      group.rows.sort((a,b)=>b.visited_at-a.visited_at);
      group.latest=group.last ? group.rows[0].pane : '';
      if (terms.length) group.rows=group.rows.filter(row=>{
        const found=paneById(row.pane);
        const text=[group.title,row.label,row.ref,row.context,row.bot,row.pane,found?.pane.window_name,
          found?.pane.provider,found?.pane.bot_chat,...(found?.pane.search_aliases||[])].join(' ').toLowerCase();
        return terms.every(term=>window.TmuxSearch.matches(text,term));
      });
      if (group.rows.length) result.push(group);
    }
    return result.sort((a,b)=>Number(a.key==='other')-Number(b.key==='other') || b.last-a.last);
  }

  const collapsed = new Set(), limits = new Map();
  function sectionHtml(group, single, filtering) {
    const {key,title,rows,latest}=group;
    const limit=limits.get(key)||60;
    const shown=rows.slice(0,limit);
    const renderRow=row=>rowHtml(row, row.pane===latest, key);
    let html;
    if (key==='other') {
      const pinned=shown.filter(row=>row.pinned);
      html=pinned.length ? `<div class="recent-pins" role="group" aria-label="已固定">${pinned.map(renderRow).join('')}</div>` : '';
      html+=shown.filter(row=>!row.pinned).map(renderRow).join('');
      if (single) return html;
    } else html=shown.map(renderRow).join('');
    const more=rows.length>limit ? `<button type="button" class="recent-more" data-more="${esc(key)}">显示更多 · 还有 ${rows.length-limit} 条</button>` : '';
    return `<details class="recent-section" data-section="${esc(key)}"${filtering||!collapsed.has(key)?' open':''}>
      <summary><span>${esc(title)}</span><small>${rows.length}</small></summary>${html}${more}</details>`;
  }

  function render() {
    if (!state.block) return;
    state.block.hidden = !state.visible || filesOpen();
    if (state.block.hidden || state.renaming) return;
    const terms = window.TmuxSearch.tokens($('recent-search').value);
    const groups = sections(terms);
    $('recent-state').textContent = state.error ? '最近记录加载失败' : groups.length ? '' :
      !state.loaded ? '载入中…' : terms.length ? '没有匹配的会话' : '访问过的会话会显示在这里';
    $('recent-retry').hidden = !state.error;
    $('recent-clear').disabled = !state.entries.some(row => !row.pinned);
    const signature = JSON.stringify([!!terms.length,groups]);
    if (signature === state.signature) {
      refreshLiveBits();
      return;
    }
    state.signature = signature;
    const keepScroll = state.list.scrollTop;
    state.list.innerHTML = groups.map(g=>sectionHtml(g,groups.length===1,terms.length)).join('');
    state.list.scrollTop = keepScroll;
    window.TmuxBotSidebar?.observeRecent?.(state.list);
    refreshLiveBits();
  }

  function refreshLiveBits() {
    for (const row of state.list.querySelectorAll('.recent-row')) {
      const found = paneById(row.dataset.row);
      const when = row.querySelector('.when');
      if (when) when.textContent = relativeTime(when.dataset.stamp);
      row.querySelector('.dot').className = 'dot ' +
        (found ? (state.states.get(row.dataset.row) || '') : 'offline');
      const star = row.querySelector('[data-star]');
      if (star) {
        const on = state.favorites.has(row.dataset.row);
        star.classList.toggle('on', on);
        star.setAttribute('aria-pressed', on ? 'true' : 'false');
        star.title = on ? '取消收藏' : '收藏到主页';
        star.setAttribute('aria-label', star.title);
        const use = star.querySelector('use');
        if (use) use.setAttribute('href', on ? '#i-star-fill' : '#i-star');
      }
    }
    const button = $('recent-pin-selected');
    if (button) {
      const active = state.block.dataset.active || '';
      const entry = state.entries.find(item => item.pane === active);
      const on = !!entry && entry.pinned;
      button.disabled = !active;
      button.classList.toggle('on', on);
      button.setAttribute('aria-pressed', on ? 'true' : 'false');
      const title = on ? '取消固定当前会话' : '固定当前会话';
      button.title = title;
      button.setAttribute('aria-label', title);
      const use = button.querySelector('use');
      if (use) use.setAttribute('href', on ? '#i-pin-fill' : '#i-pin');
    }
  }

  function rowHtml(entry, latest, section) {
    const found = paneById(entry.pane);
    const {label, ref, context, bot, projects} = entry;
    const topic = entry.topicKey ? ` data-topic="${esc(entry.topicKey)}" data-pane="${esc(entry.pane)}"` : '';
    const badges = [
      latest ? '<span class="recent-last">最近访问</span>' : '',
      bot && section.startsWith('project/') ? `<span class="recent-bot">Bot · ${esc(bot)}</span>` : '',
    ].join('');
    const status = found ? (state.states.get(entry.pane) || '') : 'offline';
    const active = state.active.has(entry.pane) ? ' active' : '';
    const on = !!entry.pinned;
    const starred = state.favorites.has(entry.pane);
    const hint = [label,ref,context,bot,...projects,on && '双击改名'].filter(Boolean).join(' · ');
    return `<div class="recent-row${on ? ' pinned' : ''}${active}${latest ? ' latest' : ''}" data-row="${esc(entry.pane)}">
      <button class="recent-open" type="button" data-recent="${esc(entry.pane)}" title="${esc(hint)}">
        ${badges ? `<span class="recent-groups">${badges}</span>` : ''}
        <span class="recent-heading"><span class="dot ${esc(status)}"></span><span class="label"${topic}>${esc(label)}</span></span>
        <span class="recent-context"><span class="pane-num">${esc(ref)}</span><span>${esc(context)}</span>
          ${on || !entry.visited_at ? '' : `<span class="when" data-stamp="${entry.visited_at}">${relativeTime(entry.visited_at)}</span>`}</span>
      </button>
      <button class="recent-act${on ? ' on' : ''}" type="button" data-pin="${esc(entry.pane)}" aria-pressed="${on ? 'true' : 'false'}"
        title="${on ? '取消固定' : '固定到上面'}" aria-label="${on ? '取消固定' : '固定到上面'}">
        <svg class="ico"><use href="${on ? '#i-pin-fill' : '#i-pin'}"/></svg>
      </button>
      ${on ? `<button class="recent-act" type="button" data-rename="${esc(entry.pane)}" title="改名" aria-label="改名">
        <svg class="ico"><use href="#i-pencil"/></svg>
      </button>` : ''}
      <button class="recent-act${starred ? ' on' : ''}" type="button" data-star="${esc(entry.pane)}"
        aria-pressed="${starred ? 'true' : 'false'}" title="${starred ? '取消收藏' : '收藏到主页'}"
        aria-label="${starred ? '取消收藏' : '收藏到主页'}">
        <svg class="ico"><use href="${starred ? '#i-star-fill' : '#i-star'}"/></svg>
      </button>
    </div>`;
  }

  // ---------------------------------------------------------------- data
  let lastAt = 0;
  async function load() {
    if (state.renaming) return;
    lastAt = Date.now();
    const started = lastAt;
    try {
      const [recent, favorites] = await Promise.all([
        api('/api/home/recent?limit=' + MAX_ROWS),
        api('/api/home/favorites').catch(() => ({favorites: []})),
      ]);
      state.entries = (recent.recent || []).filter(entry => entry && entry.pane).map(entry => ({
        pane: entry.pane,
        number: Number(entry.number) || 0,
        label: entry.label || '',
        title: entry.title || '',
        pinned: !!entry.pinned,
        favorite: !!entry.favorite,
        visited_at: Number(entry.visited_at) || 0,
      }));
      state.favorites = new Set((favorites.favorites || []).map(item =>
        typeof item === 'string' ? item : item.pane).filter(Boolean));
      // A chat opened while this list was on its way is not in it yet: keep it on top.
      for (const visit of visits) if (visit.at >= started) placeVisit(visit.pane, visit.stamp);
      state.loaded = true;
      state.error = false;
      render();
      state.hooks.onNames?.();
    } catch {
      state.error = true;
      render();
    }
  }

  // 记一次访问：服务端留档，本地把这条顶到普通"最近"的第一位（钉住的只更新时间）
  const visits = [];
  function placeVisit(pane, stamp) {
    const existing = state.entries.find(entry => entry.pane === pane);
    if (existing && existing.pinned) {
      existing.visited_at = stamp;
    } else {
      state.entries = [
        ...state.entries.filter(entry => entry.pinned),
        {...(existing || {pane}), pane, visited_at: stamp},
        ...state.entries.filter(entry => !entry.pinned && entry.pane !== pane),
      ].slice(0, MAX_ROWS + state.entries.filter(entry => entry.pinned).length);
    }
  }
  async function noteVisit(pane) {
    if (!pane) return;
    const stamp = Date.now() / 1000;
    visits.push({pane, stamp, at: Date.now()});
    if (visits.length > 8) visits.shift();
    placeVisit(pane, stamp);
    render();
    try {
      await fetch('/api/home/recent', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({pane}), keepalive: true,
      });
    } catch {}
  }

  function entryFor(pane) { return state.entries.find(item => item.pane === pane); }

  async function togglePin(pane) {
    const entry = entryFor(pane);
    const on = !!entry && entry.pinned;
    try {
      await api('/api/home/recent/pin', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({pane, pinned: !on, label: (entry && entry.label) || ''}),
      });
    } catch (error) { toast(error.message); return; }
    if (!on) {
      state.entries = [
        {...(entry || {pane}), pane, pinned: true, visited_at: entry?.visited_at || 0},
        ...state.entries.filter(item => item.pane !== pane),
      ];
    } else {
      state.entries = [
        ...state.entries.filter(item => item.pinned && item.pane !== pane),
        {...(entry || {pane}), pane, pinned: false, label: '', visited_at: entry?.visited_at || 0},
        ...state.entries.filter(item => !item.pinned && item.pane !== pane),
      ];
    }
    render();
    if (!on && state.list) state.list.scrollTop = 0;   // 刚钉的在最上面
  }

  async function toggleStar(pane) {
    const on = state.favorites.has(pane);
    try {
      if (on) {
        await api(`/api/home/favorites/${encodeURIComponent(pane)}`, {method: 'DELETE'});
        state.favorites.delete(pane);
      } else {
        await api('/api/home/favorites', {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({pane}),
        });
        state.favorites.add(pane);
      }
      render();
      // 会话树自己也有星，别处要跟着变
      window.dispatchEvent(new CustomEvent('tmuxweb:favorites', {detail: {pane, on: !on}}));
    } catch (error) { toast(error.message); }
  }

  // ---- 改名：双击（桌面）/ 长按（触屏）/ 铅笔按钮
  function startRename(pane,origin) {
    if (state.renaming) return;
    const row = origin?.closest('.recent-row') || state.list.querySelector(`.recent-row[data-row="${CSS.escape(pane)}"]`);
    if (!row || !row.classList.contains('pinned')) return;
    const label = row.querySelector('.label');
    if (!label) return;
    const entry = entryFor(pane) || {};
    const input = document.createElement('input');
    input.className = 'recent-rename';
    input.type = 'text';
    input.maxLength = 80;
    input.value = (entry.label || label.textContent || '').trim();
    input.setAttribute('aria-label', '改名');
    input.spellcheck = false;
    const mine = {pane, done: false, commit: null};   // 每次改名一个自己的标记：换了行别互相打架
    state.renaming = mine;
    row.classList.add('renaming');
    label.replaceWith(input);
    input.focus();
    input.select();
    const finish = save => {
      if (mine.done) return;
      mine.done = true;
      const value = input.value;
      if (state.renaming === mine) state.renaming = null;
      state.signature = '';                    // 强制重建，把 input 换回文本
      if (!save) { render(); return; }
      const current = entryFor(pane);
      if (!current) { render(); return; }
      const clean = (value || '').trim().slice(0, 80);
      current.label = clean;
      if (current.favorite) current.title = clean;   // 只有"主动改名"会让两边同名
      render();
      state.hooks.onNames?.();
      api(`/api/home/recent/pin/${encodeURIComponent(pane)}`, {
        method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({label: clean}),
      }).then(() => load()).catch(error => { toast(error.message); load(); });
    };
    mine.commit = finish;
    input.addEventListener('keydown', event => {
      if (event.key === 'Enter') { event.preventDefault(); finish(true); }
      else if (event.key === 'Escape') { event.preventDefault(); finish(false); }
      event.stopPropagation();
    });
    input.addEventListener('blur', () => finish(true));
    input.addEventListener('pointerdown', event => event.stopPropagation());
  }

  function toast(text) {
    const el = document.querySelector('.shell-toast');
    if (el) {
      el.textContent = text;
      el.classList.add('show');
      clearTimeout(toast.timer);
      toast.timer = setTimeout(() => el.classList.remove('show'), 1800);
      return;
    }
    if (state.hooks.toast) state.hooks.toast(text);
    else console.warn(text);
  }

  // ---------------------------------------------------------------- wiring
  function bind() {
    state.list.addEventListener('toggle', event => {
      const group=event.target;
      if (!group.dataset.section || $('recent-search').value.trim()) return;
      if (group.open) collapsed.delete(group.dataset.section);
      else collapsed.add(group.dataset.section);
    },true);
    state.list.addEventListener('click', event => {
      if (Date.now() - state.suppressClickAt < 600) { event.preventDefault(); return; }
      if (state.renaming) return;
      const more=event.target.closest('[data-more]');
      if (more) {
        const key=more.dataset.more;
        limits.set(key,(limits.get(key)||60)+60);
        state.signature='';
        render();
        return;
      }
      const rename = event.target.closest('[data-rename]');
      if (rename) { event.preventDefault(); startRename(rename.dataset.rename,rename); return; }
      const pin = event.target.closest('[data-pin]');
      if (pin) { event.preventDefault(); togglePin(pin.dataset.pin); return; }
      const star = event.target.closest('[data-star]');
      if (star) { event.preventDefault(); toggleStar(star.dataset.star); return; }
      const row = event.target.closest('[data-recent]');
      if (!row) return;
      event.preventDefault();
      const pane = row.dataset.recent;
      // 页面自己决定点击做什么（切会话 / 加窗口 / 跳控制台），顺便用 touch() 记一次访问
      if (state.hooks.onPick) state.hooks.onPick(pane, row);
    });

    state.list.addEventListener('dblclick', event => {
      const open = event.target.closest('.recent-open');
      const row = open && open.closest('.recent-row.pinned');
      if (!row) return;
      event.preventDefault();
      startRename(row.dataset.row,row);
    });

    // 钉子 / 改名 / 收藏：在 pointerdown 上就执行。
    // 原因：改名的输入框一旦失焦会 blur → 保存 → 重绘，重绘会把这次 click 吞掉，
    // 表现就是"第二次点铅笔没反应"。
    let pressTimer = 0;
    state.list.addEventListener('pointerdown', event => {
      const act = event.target.closest('[data-rename],[data-pin],[data-star]');
      if (act) {
        event.preventDefault();                  // 别把焦点交给按钮：刚建出来的输入框会被 blur 掉
        const pending = state.renaming;
        if (pending && !pending.done && pending.commit) pending.commit(true);   // 先把上一个改名存掉
        state.suppressClickAt = Date.now();      // 紧随其后的 click 不要再触发一遍
        if (act.dataset.rename) startRename(act.dataset.rename,act);
        else if (act.dataset.pin) togglePin(act.dataset.pin);
        else if (act.dataset.star) toggleStar(act.dataset.star);
        return;
      }
      const open = event.target.closest('.recent-open');
      if (!open || event.pointerType === 'mouse') return;
      const row = open.closest('.recent-row.pinned');
      if (!row) return;
      const pane = row.dataset.row;
      clearTimeout(pressTimer);
      pressTimer = setTimeout(() => { state.suppressClickAt = Date.now(); startRename(pane,row); }, 480);
    });
    for (const type of ['pointerup', 'pointercancel', 'pointermove']) {
      state.list.addEventListener(type, () => clearTimeout(pressTimer), {passive: true});
    }
    state.list.addEventListener('contextmenu', event => {
      if (event.target.closest('.recent-row.pinned')) event.preventDefault();
    });

    $('recent-search').addEventListener('input', () => {
      state.list.scrollTop = 0;
      render();
    });
    $('recent-retry').onclick = load;
    $('recent-view').onclick = () => {
      if (filesOpen()) $('files-toggle')?.click();
      state.visible = true;
      $('sidebar').classList.add('browsing-recent');
      $('recent-view').setAttribute('aria-pressed','true');
      for (const id of ['host-view','project-view','bot-view','room-view']) $(id)?.setAttribute('aria-pressed','false');
      try { sessionStorage.setItem(VIEW_KEY,'1'); } catch {}
      render();
      state.hooks.loadProjects?.();
    };
    for (const id of ['host-view','project-view','bot-view','room-view']) $(id)?.addEventListener('click', () => {
      if (!state.visible) return;
      state.visible = false;
      $('sidebar').classList.remove('browsing-recent');
      $('recent-view').setAttribute('aria-pressed','false');
      try { sessionStorage.removeItem(VIEW_KEY); } catch {}
      render();
    },true);

    $('recent-pin-selected')?.addEventListener('click', () => {
      const pane = state.block.dataset.active;
      if (pane) togglePin(pane);
    });
    $('recent-clear')?.addEventListener('click', async () => {
      const panes = state.entries.filter(entry => !entry.pinned).map(entry => entry.pane);
      state.entries = state.entries.filter(entry => entry.pinned);
      render();
      for (const pane of panes) {
        try { await fetch(`/api/home/recent/${encodeURIComponent(pane)}`, {method: 'DELETE'}); } catch {}
      }
    });

    // 切回标签页/窗口时补一次，页面常开每 2 分钟对一次
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden && Date.now() - lastAt > 15000) load();
    });
    window.addEventListener('focus', () => {
      if (Date.now() - lastAt > 15000) load();
    });
    setInterval(() => { if (!document.hidden) load(); }, 120000);

    // 文件面板打开时这块让位：控制台就是这么用的
    const panel = $('file-panel');
    if (panel && state.hooks.hideWhenFiles) {
      new MutationObserver(render).observe(panel, {attributes: true, attributeFilter: ['hidden']});
    }
  }

  function markup() {
    const section = document.createElement('section');
    section.className = 'recent';
    section.id = 'recent-block';
    section.hidden = true;
    section.setAttribute('aria-label', '最近的会话');
    section.innerHTML = `
      <div class="recent-head">
        <input type="search" id="recent-search" placeholder="搜索会话、项目或 Bot" aria-label="搜索最近会话、项目或 Bot">
        <span class="recent-tools">
          <button class="recent-clear" id="recent-pin-selected" type="button"
            title="固定当前会话" aria-label="固定当前会话" aria-pressed="false" disabled>
            <svg class="ico"><use href="#i-pin"/></svg></button>
          <button class="recent-clear" id="recent-clear" type="button"
            title="清空最近记录（固定的不动）" aria-label="清空最近记录">
            <svg class="ico"><use href="#i-close"/></svg></button>
        </span>
      </div>
      <div class="recent-notice"><span role="status" id="recent-state"></span>
        <button class="chip-btn" type="button" id="recent-retry" hidden>重试</button></div>
      <div class="recent-list" id="recent-list"></div>`;
    return section;
  }

  function mount(hooks = {}) {
    if (state.mounted) return window.TmuxRecents;
    const sidebar = document.getElementById(hooks.container || 'sidebar');
    if (!sidebar || !$('recent-view') || window.TmuxShare) return window.TmuxRecents;
    ensureIcons();
    state.hooks = hooks;
    const section = markup();
    // 放在树下面、文件面板/页脚（侧栏底）之前
    const before = $('file-panel') || sidebar.querySelector('.side-resizer') ||
      sidebar.querySelector('.side-foot') || null;
    sidebar.insertBefore(section, before && before.parentElement === sidebar ? before : null);
    state.block = section;
    state.list = $('recent-list');
    bind();
    let restore = false;
    try { restore = sessionStorage.getItem(VIEW_KEY) === '1'; } catch {}
    if (restore && $('bot-panel').hidden && $('room-panel')?.hidden !== false) $('recent-view').click();
    load();
    state.mounted = true;
    return window.TmuxRecents;
  }

  window.TmuxRecents = {
    mount,
    nameFor,
    displayName,
    customLabel,
    refresh: load,
    recentIds: () => [...state.entries].sort((a,b) => b.visited_at - a.visited_at).map(entry => entry.pane),
    touch: noteVisit,
    setFavorites(list) {
      state.favorites = new Set((list || []).map(item =>
        typeof item === 'string' ? item : item.pane).filter(Boolean));
      render();
    },
    setProjects(projects) { state.projects = projects; render(); },
    setHosts(hosts) {
      state.inventory.clear();
      for (const host of hosts || []) {
        for (const pane of [...(host.panes || []), ...(host.chat_sessions || [])]) {
          if (!state.inventory.has(pane.id)) state.inventory.set(pane.id, {host, pane});
        }
      }
      render();
    },
    setStates(map) {
      state.states = map instanceof Map ? map : new Map(Object.entries(map || {}));
      if (state.visible && !state.block?.hidden) refreshLiveBits();
    },
    markActive(panes) {
      const list = Array.isArray(panes) ? panes : (panes ? [panes] : []);
      if (!state.block) return;
      state.active = new Set(list);
      state.block.dataset.active = list[0] || '';
      if (state.block.hidden) { state.signature = ''; return; }
      for (const row of document.querySelectorAll('.recent-row')) {
        row.classList.toggle('active', list.includes(row.dataset.row));
      }
      refreshLiveBits();
    },
    toggle(pane) { return togglePin(pane); },
  };
})();
