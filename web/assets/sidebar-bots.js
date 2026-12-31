// Presets are stable wire IDs. The picker never accepts external image URLs.
window.TmuxAvatars = (() => {
  const faces = {fox:'🦊',owl:'🦉',panda:'🐼',orca:'🐳',cat:'🐱',dog:'🐶',frog:'🐸',bee:'🐝',
    octopus:'🐙',lion:'🦁',robot:'🤖',alien:'👽',rocket:'🚀',moon:'🌙',sun:'☀️',tree:'🌲'};
  function choose(label, current, save) {
    const dlg = document.createElement('dialog');
    dlg.className = 'avatar-picker';
    const title = document.createElement('strong');
    title.textContent = label + ' · 更换头像';
    dlg.setAttribute('aria-label',title.textContent);
    const grid = document.createElement('div'), status = document.createElement('p');
    status.setAttribute('role','status');
    const cancel = document.createElement('button');
    cancel.textContent = '取消';
    cancel.onclick = () => dlg.close();
    for (const [id,icon] of Object.entries({...faces, '':'默认'})) {
      const pick = document.createElement('button');
      pick.textContent = icon;
      pick.setAttribute('aria-pressed', String(id === (current || '')));
      pick.onclick = async () => {
        if (dlg.dataset.busy) return;
        dlg.dataset.busy = '1';
        try { await save(id); dlg.close(); }
        catch (e) { status.textContent = e.message; delete dlg.dataset.busy; }
      };
      grid.append(pick);
    }
    dlg.append(title,grid,status,cancel);
    dlg.onclose = () => dlg.remove();
    document.body.append(dlg);
    dlg.showModal();
  }
  return {choose, icon:(id, fallback) => faces[id] || Array.from(fallback || '?')[0]};
})();

// Shared by Chat, Home and Grid. Catalogs load only while browsing Bots.
(() => {
  const el = id => document.getElementById(id);
  const panel = el('bot-panel');
  if (!panel) return;
  const picker = el('bot-host'), list = el('bot-list'), manager = el('bot-manager'), dialog = el('bot-dialog');
  const hosts = new Map(), cache = new Map(), requests = new Map();
  let draft = null, discovery = null, discoveryError = '';
  hosts.set('localhost','本机');

  async function api(path, body, method = body === undefined ? 'GET' : 'POST') {
    const options = {method,cache:'no-store'};
    if (body !== undefined) {
      options.headers = {'Content-Type':'application/json'};
      options.body = JSON.stringify(body);
    }
    const response = await fetch(path,options);
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(typeof data.detail === 'string' ? data.detail : '请求失败 (' + response.status + ')');
    }
    return response.json();
  }
  function element(tag,text,className) {
    const item = document.createElement(tag);
    if (text) item.textContent = text;
    if (className) item.className = className;
    return item;
  }
  function button(text,action,label) {
    const item = element('button',text);
    item.type = 'button';
    if (label) item.title = item.ariaLabel = label;
    item.onclick = action;
    return item;
  }
  // On a share page the console lives at the share's own address and only this Bot is in reach.
  const shared = window.TmuxShare;
  const paneLink = id => shared ? shared.link(id) : '/?pane=' + encodeURIComponent(id);
  const newId = () => Array.from(crypto.getRandomValues(new Uint8Array(12)),b => b.toString(16).padStart(2,'0')).join('');
  const pathFor = (host,bot) => '/api/hosts/' + encodeURIComponent(host) + '/bots/' + encodeURIComponent(bot.id);
  function notice() {
    const rows = [...hosts.keys()].map(id => cache.get(id));
    const parts = [];
    if (!list.childElementCount) parts.push(rows.some(r => !r) ? '正在读取 Bot…' : '还没有 Bot');
    if (discoveryError) parts.push(discoveryError);
    const missing = [...hosts].filter(([id]) => cache.get(id)?.error);
    if (missing.length) parts.push(missing.map(([,label]) => label).join('、') + ' 暂时不可用');
    el('bot-status').textContent = parts.join(' · ');
  }
  const topicCache = new Map(), visibleTopics = new Set(), pendingTopics = new Set();
  let loadingTopics = 0;
  function automaticTitle(pane) {
    const name = (pane.window_name || '').trim().toLowerCase();
    return !pane.custom_name && (/^bot[-_ ]?\d+$/.test(name) ||
      ['', 'chat', pane.provider, 'hermes', 'kimi', 'claude', 'codex'].includes(name));
  }
  function updateTopics() {
    for (const a of visibleTopics) {
      if (!a.isConnected) { visibleTopics.delete(a); continue; }
      const recent = a.closest('#recent-block');
      if (recent ? recent.hidden : panel.hidden || list.hidden || a.closest('nav').hidden) continue;
      const key = a.dataset.topic;
      const cached = topicCache.get(key);
      if (cached?.title && a.textContent !== cached.title) a.textContent = a.title = cached.title;
      if (cached?.until > Date.now() || pendingTopics.has(key) || loadingTopics >= 2) continue;
      pendingTopics.add(key);
      loadingTopics++;
      api('/api/panes/' + encodeURIComponent(a.dataset.pane) + '/bot-topic')
        .then(data => topicCache.set(key,{title:data.title,until:Date.now()+45000}))
        .catch(() => topicCache.set(key,{title:cached?.title,until:Date.now()+45000}))
        .finally(() => {
          loadingTopics--;
          pendingTopics.delete(key);
          if (topicCache.size > 512) topicCache.delete(topicCache.keys().next().value);
          updateTopics();
        });
    }
  }
  const topicObserver = new IntersectionObserver(entries => {
    for (const e of entries) {
      if (e.isIntersecting) visibleTopics.add(e.target);
      else visibleTopics.delete(e.target);
    }
    updateTopics();
  });
  const activity = el('bot-activity'), activityRows = el('bot-activity-rows');
  const sections = {needs:'等你回答', busy:'运行中', idle:'空闲', unknown:'状态未知'};
  const initialChats = 8, moreChats = 24;
  const chatLimits = new WeakMap();
  let readings = new Map(), selectedGroup = null;
  let activePane = shared || location.pathname === '/' ? new URLSearchParams(location.search).get('pane') : null;
  function phase(id) {
    const row = readings.get(id);
    if (row?.needs_input && row.prompt) return 'needs';
    return row?.status === 'busy' || row?.status === 'idle' ? row.status : 'unknown';
  }
  window.TmuxBotSidebar = {
    automaticTitle,
    topic(host,pane) {
      return topicCache.get(JSON.stringify([host,pane.id,pane.bot_chat]))?.title || pane.bot_topic;
    },
    observeRecent(root) {
      for (const old of visibleTopics) {
        if (!old.isConnected) { visibleTopics.delete(old); topicObserver.unobserve(old); }
      }
      for (const name of root.querySelectorAll('[data-topic]')) topicObserver.observe(name);
    },
    cachedName(host,chat) {
      return cache.get(host)?.data?.bots?.find(bot=>bot.id===chat.split('/')[0])?.name;
    },
    async chatNames(hostIds) {
      const names = new Map();
      if (shared) return names;
      await Promise.all([...new Set(hostIds)].map(async host => {
        await load(host);
        for (const bot of cache.get(host)?.data?.bots || []) names.set(host+'/'+bot.id,bot.name);
      }));
      return names;
    },
    setActive(id) {
      if (activePane === id) return;
      activePane = id;
      renderChats();
    },
    setStates(rows) {
      readings = new Map(rows.map(row => [row.id,row]));
      renderChats();
    }
  };
  const activityPageSize = 16;
  const activityPages = new Map();
  function openActivity(group) {
    activityPages.clear();
    selectedGroup = group;
    list.hidden = el('bot-manage').hidden = !!group;
    activity.hidden = !group;
    if (group) {
      el('bot-activity-name').textContent = group.querySelector('strong').textContent;
      el('bot-activity-host').textContent = group.querySelector('.bot-labels small').textContent;
      const badge = group.querySelector('.bot-avatar');
      el('bot-activity-avatar').textContent = badge.textContent;
      el('bot-activity-avatar').style.setProperty('--bot-hue',badge.style.getPropertyValue('--bot-hue'));
    }
    activityRows.replaceChildren();
    delete activityRows.dataset.signature;
    renderChats();
  }
  el('bot-back').onclick = () => {
    const opener = selectedGroup?.querySelector('.bot-activity-count');
    openActivity(null);
    (opener?.isConnected ? opener : el('bot-manage')).focus();
  };
  function renderActivity(group,panes) {
    const byPhase = Object.fromEntries(Object.keys(sections).map(phase => [phase,[]]));
    for (const pane of panes) byPhase[phase(pane.id)].push(pane);
    const visible = [];
    for (const [state,label] of Object.entries(sections)) {
      const items = byPhase[state];
      if (!items.length) continue;
      const last = Math.ceil(items.length / activityPageSize) - 1;
      const at = items.findIndex(p => p.id === activePane);
      const page = Math.min(last,activityPages.get(state) ?? Math.max(0,Math.floor(at / activityPageSize)));
      activityPages.set(state,page);
      const rows = items.slice(page * activityPageSize,(page + 1) * activityPageSize).map(p => {
        const topic = topicCache.get(JSON.stringify([group.dataset.host,p.id,p.bot_chat]))?.title;
        return {id:p.id,name:p.custom_name || topic || p.bot_topic || p.window_name || p.title || p.id,
          question:state === 'needs' ? readings.get(p.id)?.prompt?.title || '' : ''};
      });
      visible.push({state,label,total:items.length,page,last,rows});
    }
    const hostUnavailable = !!cache.get(group.dataset.host)?.error;
    const signature = JSON.stringify([visible,hostUnavailable]);
    if (signature === activityRows.dataset.signature) return;
    activityRows.dataset.signature = signature;
    const focused = activityRows.contains(document.activeElement) ? document.activeElement : null;
    const oldPhases = new Map([...activityRows.querySelectorAll('a')].map(a => [a.dataset.id,a.parentElement.dataset.phase]));
    const fragment = document.createDocumentFragment();
    for (const {state,label,total,page,last,rows} of visible) {
      const section = element('section',null,'bot-phase');
      section.dataset.phase = state;
      const header = element('h3',label);
      header.append(element('span',String(total)));
      section.append(header);
      for (const row of rows) {
        const link = element('a');
        link.dataset.id = link.dataset.botPane = row.id;
        if (oldPhases.has(row.id) && oldPhases.get(row.id) !== state) link.className = 'bot-changed-phase';
        link.href = paneLink(row.id);
        link.title = [row.name,row.question].filter(Boolean).join(' · ');
        link.append(element('strong',row.name));
        if (row.question) link.append(element('small',row.question));
        section.append(link);
      }
      if (last) {
        const nav = element('nav',null,'bot-activity-pages');
        nav.ariaLabel = label + '会话分页';
        const pageButton = (direction,caption) => {
          const b = button(caption,() => { activityPages.set(state,page + direction); renderChats(); },
            label + ' · ' + caption);
          b.dataset.pageButton = state + direction;
          b.disabled = direction < 0 ? !page : page === last;
          return b;
        };
        nav.append(pageButton(-1,'上一页'),element('small',(page + 1) + ' / ' + (last + 1)),pageButton(1,'下一页'));
        section.append(nav);
      }
      fragment.append(section);
    }
    if (!visible.length) {
      const card = element('div',null,'bot-first-chat');
      card.append(element('strong',hostUnavailable ? '暂时无法读取 Chat' : '还没有 Chat'));
      if (!hostUnavailable) {
        // The list and detail share a request ID, including after a lost response.
        const start = button('新建第一个 Chat',() => group.querySelector('.bot-plus').click());
        start.className = 'bot-first-start';
        start.disabled = group.querySelector('.bot-plus').disabled;
        card.append(start);
      }
      fragment.append(card);
    }
    activityRows.replaceChildren(fragment);
    if (focused) {
      let next;
      if (focused.dataset.botPane) next = [...activityRows.querySelectorAll('a')].find(a => a.dataset.botPane === focused.dataset.botPane);
      if (focused.dataset.pageButton) {
        const same = activityRows.querySelector('[data-page-button="' + focused.dataset.pageButton + '"]');
        next = same?.disabled ? same.parentElement.querySelector('button:enabled') : same;
      }
      if (focused.classList.contains('bot-first-start')) next = activityRows.querySelector('.bot-first-start');
      (next || el('bot-back')).focus({preventScroll:true});
    }
  }
  let inventory;
  function indexChats() {
    inventory = new Map();
    for (const host of window.TmuxSidebar.hosts || []) {
      for (const pane of host.panes || []) {
        if (!pane.bot_chat) continue;
        const key = host.id + '/' + pane.bot_chat.split('/')[0];
        if (!inventory.has(key)) inventory.set(key,[]);
        inventory.get(key).push(pane);
      }
    }
  }
  function renderChats() {
    if (panel.hidden) return;
    if (!inventory) indexChats();
    for (const group of list.children) {
      const panes = inventory.get(group.dataset.host + '/' + group.dataset.id) || [];
      const count = group.querySelector('.bot-activity-count');
      const needs = panes.filter(p => phase(p.id) === 'needs').length;
      const busy = panes.filter(p => phase(p.id) === 'busy').length;
      const label = needs ? needs + ' 待答' : busy ? busy + ' 运行' : panes.length + ' Chat';
      if (count.textContent !== label) count.textContent = label;
      const summary = [panes.length + ' 个 Chat',needs ? needs+' 个待答' : '',busy ? busy+' 个运行中' : ''].filter(Boolean).join('，');
      count.setAttribute('aria-label',group.querySelector('.bot-heading strong').textContent + ' · 查看会话状态 · ' + summary);
      count.title = summary;
      const tone = needs ? 'needs' : busy ? 'busy' : 'other';
      if (count.dataset.phase !== tone) count.dataset.phase = tone;
      if (group === selectedGroup) renderActivity(group,panes);
      const links = group.querySelector('nav');
      if (links.hidden || list.hidden) continue;
      renderChatLinks(group, links, panes);
    }
    for (const link of activityRows.querySelectorAll('a[data-bot-pane]')) markActive(link);
    updateTopics();
  }


  function markActive(link) {
    if (link.dataset.botPane === activePane) link.setAttribute('aria-current','page');
    else link.removeAttribute('aria-current');
  }

  function renderChatLinks(group, links, panes) {
    const limit = chatLimits.get(group) || initialChats;
    // Keep the open chat and outstanding questions within reach even in large catalogs.
    const priority = p => p.id === activePane ? 0 : phase(p.id) === 'needs' ? 1 : phase(p.id) === 'busy' ? 2 : 3;
    const shown = panes.length > limit ? [...panes].sort((a,b) => priority(a)-priority(b)).slice(0,limit) : panes;
    const signature = JSON.stringify([limit,panes.length,shown.map(p => [p.id,p.bot_chat,p.custom_name,p.bot_topic,p.window_name,
      p.title && !p.window_name ? p.title : '',p.provider,phase(p.id),p.id === activePane])]);
    if (signature === links.dataset.signature) return;
    links.dataset.signature = signature;
    const previous = document.activeElement;
    const focusRow = links.contains(previous) ? previous.closest('.bot-chat-row') : null;
    const restoreId = focusRow?.querySelector('a').dataset.botPane;
    const hadMoreFocus = previous === links.querySelector('.bot-chat-more');
    const oldRows = new Map([...links.querySelectorAll('.bot-chat-row')].map(row => [row.querySelector('a').dataset.botPane,row]));
    let next = links.firstElementChild;
    for (const pane of shown) {
      let row = oldRows.get(pane.id);
      oldRows.delete(pane.id);
      if (!row) {
        row = element('div',null,'bot-chat-row');
        const link = element('a');
        link.dataset.botPane = pane.id;
        link.href = paneLink(pane.id);
        const rename = button('✎',() => {
          const current = (window.TmuxSidebar.hosts || []).find(h => h.id === group.dataset.host)?.panes?.find(p => p.id === link.dataset.botPane);
          if (current) edit(group.dataset.host,{pane:current,name:link.textContent},'rename');
        },'修改分 Chat 名称');
        row.append(link,rename);
      }
      const link = row.firstElementChild;
      const automatic = automaticTitle(pane);
      const key = automatic ? JSON.stringify([group.dataset.host,pane.id,pane.bot_chat]) : '';
      if ((link.dataset.topic || '') !== key) {
        topicObserver.unobserve(link);
        visibleTopics.delete(link);
        if (key) {
          link.dataset.topic = key;
          link.dataset.pane = pane.id;
          topicObserver.observe(link);
        } else { delete link.dataset.topic; delete link.dataset.pane; }
      }
      const name = pane.custom_name || (key && (topicCache.get(key)?.title || pane.bot_topic)) || pane.window_name || pane.title || pane.id;
      if (link.textContent !== name) link.textContent = link.title = name;
      row.dataset.phase = phase(pane.id);
      link.setAttribute('aria-description',sections[row.dataset.phase]);
      markActive(link);
      if (row !== next) links.insertBefore(row,next);
      next = row.nextElementSibling;
    }
    for (const row of oldRows.values()) {
      const link = row.firstElementChild;
      topicObserver.unobserve(link);
      visibleTopics.delete(link);
      row.remove();
    }
    let more = links.querySelector('.bot-chat-more');
    if (panes.length > initialChats) {
      if (!more) {
        more = button('', () => {
          const current = chatLimits.get(group) || initialChats;
          const expanded = current < Number(more.dataset.total);
          const seen = new Set([...links.querySelectorAll('a')].map(a => a.dataset.botPane));
          chatLimits.set(group,expanded ? current + moreChats : initialChats);
          renderChats();
          if (expanded) [...links.querySelectorAll('a')].find(a => !seen.has(a.dataset.botPane))?.focus({preventScroll:true});
        });
        more.className = 'bot-chat-more';
        links.append(more);
      }
      more.dataset.total = String(panes.length);
      const remaining = panes.length - shown.length;
      more.textContent = remaining ? '再显示 ' + Math.min(remaining,moreChats) + ' 个 Chat' : '收起其他 Chat';
      more.title = remaining ? '还有 ' + remaining + ' 个 Chat' : more.textContent;
    } else more?.remove();
    if (links.contains(previous) && previous === document.activeElement) return;
    if (restoreId) {
      const row = [...links.querySelectorAll('.bot-chat-row')].find(r => r.firstElementChild.dataset.botPane === restoreId);
      (row?.querySelector(previous.tagName === 'BUTTON' ? 'button' : 'a') || more || group.querySelector('.bot-heading')).focus({preventScroll:true});
    } else if (hadMoreFocus) (more || group.querySelector('.bot-heading')).focus({preventScroll:true});
  }
  function supportsFullAccess(host,agent) {
    return cache.get(host)?.data?.launch_permissions?.includes(agent) === true;
  }
  async function newChat(host,bot,control) {
    if (control.disabled || cache.get(host)?.error) return;
    const detail = selectedGroup?.contains(control) && activityRows.querySelector('.bot-first-start');
    control.dataset.creating = '1';
    control.disabled = true;
    if (detail) detail.disabled = true;
    // A retry after a lost response must reuse the original Chat ID.
    control.dataset.chatId ||= newId();
    try {
      const result = await api('/api/sessions',{name:'chat',host,bot_id:bot.id,chat_id:control.dataset.chatId,
        ...(supportsFullAccess(host,bot.agent) ? {full_access:true} : {})});
      if (!result.panes?.[0]) throw new Error('尚未收到窗格信息，请再次点击＋重试');
      location.assign(paneLink(result.panes[0].id));
    } catch (error) {
      delete control.dataset.creating;
      control.disabled = !!cache.get(host)?.error;
      if (detail) detail.disabled = control.disabled;
      el('bot-status').textContent = error.message;
    }
  }
  function renderHost(id) {
    const data = cache.get(id)?.data;
    const old = [...list.children].filter(g => g.dataset.host === id);
    const previous = new Map(old.map(g => [g.dataset.id,g]));
    for (const bot of data?.bots || []) {
      const existing = previous.get(bot.id);
      if (previous.delete(bot.id)) {
        existing.querySelector('.bot-avatar').textContent = TmuxAvatars.icon(bot.avatar,bot.name);
        continue;
      }
      const group = element('div',null,'bot-group');
      group.dataset.id = bot.id;
      group.dataset.host = id;
      const line = element('div',null,'bot-row');
      const nav = element('nav');
      const title = button('',() => {
        nav.hidden = !nav.hidden;
        title.setAttribute('aria-expanded',String(!nav.hidden));
        if (!nav.hidden) renderChats();
      });
      title.className = 'bot-heading';
      title.setAttribute('aria-expanded','true');
      const badge = element('span',TmuxAvatars.icon(bot.avatar,bot.name),'bot-avatar');
      badge.setAttribute('aria-hidden','true');
      const hue = Array.from(id + '/' + bot.id).reduce((value,char) => (value * 31 + char.codePointAt(0)) % 360,0);
      badge.style.setProperty('--bot-hue',String(hue));
      const labels = element('span',null,'bot-labels');
      labels.append(element('strong',bot.name),element('small',hosts.get(id) + ' · ' + bot.agent));
      title.title = bot.name + ' · ' + hosts.get(id);
      title.append(badge,labels);
      const plus = button('+',e => newChat(id,bot,e.currentTarget),'为 ' + bot.name + ' 新建 Chat');
      plus.className = 'bot-plus';
      const count = button('',() => { openActivity(group); el('bot-back').focus(); },bot.name + ' · 查看会话状态');
      count.className = 'bot-activity-count';
      count.setAttribute('aria-controls','bot-activity');
      line.append(title,count,plus);
      group.append(line,nav);
      list.append(group);
    }
    for (const group of list.children) {
      if (group.dataset.host !== id) continue;
      const plus = group.querySelector('.bot-plus');
      if (cache.get(id)?.error) { plus.dataset.unavailable = '1'; plus.disabled = true; }
      else if (plus.dataset.unavailable) { delete plus.dataset.unavailable; plus.disabled = !!plus.dataset.creating; }
    }
    for (const group of previous.values()) {
      for (const a of group.querySelectorAll('nav a')) {
        topicObserver.unobserve(a);
        visibleTopics.delete(a);
      }
      group.remove();
      if (group === selectedGroup) openActivity(null);
    }
    renderChats();
    notice();
  }
  function manageList() {
    const host = picker.value;
    const entry = cache.get(host);
    const data = entry?.data;
    const agents = (data?.agents || []).filter(a => data.bot_agents?.includes(a.name));
    el('bot-agent').replaceChildren(...agents.map(a => new Option(a.label || a.name,a.name)));
    el('bot-new').disabled = !agents.length || data.allow_bot_create === false || !!entry.error;
    el('bot-manager-status').textContent = entry?.error || (!data ? '正在读取…' : shared ? '' :
      data.allow_bot_create === false ? '此节点已关闭新建 Bot' : !agents.length ? '此服务器没有可用的 Bot harness' :
      !data.bots?.length ? '还没有 Bot' : '');
    el('bot-manager-list').replaceChildren(...(data?.bots || []).map(bot => {
      const row = element('section',null,'bot-management-row');
      const title = element('div',null,'bot-labels');
      title.append(element('strong',bot.name),element('small',bot.agent));
      const actions = element('div',null,'bot-actions');
      const owner = shared ? [] : [['share','分享'],...(bot.agent === 'hermes' ? [['tools','导入工具']] : []),['delete','删除']];
      for (const [kind,label] of [['soul','Soul'],['user','User'],['memory','Memory'],...owner]) {
        actions.append(button(label,() => edit(host,bot,kind)));
      }
      if (!shared) {
        const face = button(TmuxAvatars.icon(bot.avatar, bot.name), () =>
          TmuxAvatars.choose(bot.name,bot.avatar,async avatar => {
            await api(pathFor(host,bot)+'/avatar',{avatar},'PUT');
            bot.avatar = avatar;
            face.textContent = TmuxAvatars.icon(avatar,bot.name);
            renderHost(host);
          }),bot.name+' · 更换头像');
        face.className = 'bot-avatar-change';
        actions.prepend(face);
      }
      row.append(title,actions);
      return row;
    }));
  }
  function load(host,force=false) {
    if (requests.has(host)) return requests.get(host);
    if (!force && Date.now() - (cache.get(host)?.time || 0) < 30000) return Promise.resolve();
    const request = api('/api/hosts/' + encodeURIComponent(host) + '/agents')
      .then(data => cache.set(host,{data,time:Date.now()}))
      .catch(error => cache.set(host,{data:cache.get(host)?.data,error:error.message,time:Date.now()}))
      .finally(() => {
        requests.delete(host);
        if (!hosts.has(host)) return;
        renderHost(host);
        if (manager.open && picker.value === host) manageList();
      });
    requests.set(host,request);
    return request;
  }
  function hostOptions() {
    const selected = picker.value;
    picker.replaceChildren(...[...hosts].map(([id,label]) => new Option(label,id)));
    if (hosts.has(selected)) picker.value = selected;
  }
  async function discover() {
    const local = load('localhost');
    try {
      const {nodes} = await api('/api/fed/nodes');
      const remote = (nodes || []).filter(n => n.enabled);
      const retained = new Set(['localhost',...remote.map(n => n.id)]);
      for (const id of hosts.keys()) if (!retained.has(id)) {
        hosts.delete(id);
        cache.delete(id);
        renderHost(id);
      }
      for (const node of remote) hosts.set(node.id,node.label || node.prefix);
      discoveryError = '';
      hostOptions();
      if (manager.open) manageList();
      const queue = remote.map(n => n.id);
      async function worker() {
        while (queue.length && !panel.hidden) await load(queue.shift());
      }
      await Promise.all([worker(),worker()]);
    } catch (error) {
      discoveryError = '子节点列表读取失败';
    }
    await local;
    notice();
  }
  function show() {
    if (!panel.hidden) return;
    try { sessionStorage.setItem('tmuxweb.botSidebar','1'); } catch {}
    panel.hidden = false;
    panel.closest('aside').classList.add('browsing-bots');
    el('bot-view').setAttribute('aria-pressed','true');
    for (const id of ['project-view','host-view','room-view']) el(id)?.setAttribute('aria-pressed','false');
    renderChats();
    notice();
    discovery ||= discover().finally(() => { discovery = null; });
  }
  function hide() {
    try { sessionStorage.removeItem('tmuxweb.botSidebar'); } catch {}
    panel.hidden = true;
    panel.closest('aside').classList.remove('browsing-bots');
    el('bot-view').setAttribute('aria-pressed','false');
  }
  async function edit(host,bot,kind) {
    const doc = ['soul','user','memory'].includes(kind);
    const current = {host,bot,kind,doc,chatId:newId()};
    draft = current;
    const label = {soul:'Soul',user:'User',memory:'Memory',share:'分享 Bot',new:'新建 Bot',tools:'导入主机工具',rename:'修改分 Chat 名称',delete:'删除 Bot'}[kind];
    el('bot-title').textContent = (bot?.name || hosts.get(host)) + ' · ' + label;
    el('bot-share-options').hidden = kind !== 'share';
    for (const id of ['bot-share-password','bot-share-expiry','bot-share-write']) el(id).disabled=false;
    el('bot-share-password').value = '';
    el('bot-share-expiry').value = '86400';
    el('bot-share-write').checked = true;
    el('bot-share-link').value = '';
    el('bot-share-result').hidden = true;
    el('bot-name-field').hidden = kind !== 'new' && kind !== 'rename';
    el('bot-agent-field').hidden = kind !== 'new';
    el('bot-delete-note').hidden = kind !== 'delete';
    el('bot-name').required = kind === 'new';
    el('bot-name').value = kind === 'rename' ? bot.pane.custom_name || '' : '';
    el('bot-name').placeholder = kind === 'rename' ? '留空使用默认标题' : '';
    el('bot-name').maxLength = kind === 'rename' ? 80 : 64;
    el('bot-doc-field').hidden = !doc;
    el('bot-doc-label').textContent = label;
    el('bot-text').value = '';
    el('bot-text').disabled = doc;
    el('bot-error').textContent = doc ? '读取中…' : '';
    el('bot-submit').textContent = doc || kind === 'rename' ? '保存' : kind === 'delete' ? '确认删除' : kind === 'tools' ? '导入' : '创建';
    el('bot-submit').disabled = doc;
    el('bot-cancel').textContent = kind === 'delete' ? '取消' : '关闭';
    el('bot-skills').checked = el('bot-mcp').checked = true;
    el('bot-full-access').checked = true;
    syncToolOptions();
    dialog.showModal();
    if (kind === 'delete') el('bot-cancel').focus();
    if (doc) {
      current.path = pathFor(host,bot) + '/' + kind;
      try {
        const data = await api(current.path);
        if (draft !== current) return;
        current.revision = data.revision;
        el('bot-text').value = data.content;
        el('bot-text').disabled = el('bot-submit').disabled = false;
        el('bot-text').readOnly = !!shared && !shared.can('manage');
        el('bot-error').textContent = '';
        el('bot-text').focus();
      } catch (error) {
        if (draft === current) el('bot-error').textContent = error.message;
      }
    }
  }
  function syncToolOptions() {
    el('bot-permissions').hidden = draft?.kind !== 'new' || !supportsFullAccess(draft.host,el('bot-agent').value);
    el('bot-tools').hidden = draft?.kind !== 'tools' && (draft?.kind !== 'new' || el('bot-agent').value !== 'hermes');
  }
  el('bot-share-copy').onclick = async () => {
    const link = el('bot-share-link');
    try { await navigator.clipboard.writeText(link.value); el('bot-error').textContent='链接已复制'; }
    catch { link.select(); el('bot-error').textContent='已选中链接，请手动复制'; }
  };
  el('bot-agent').onchange = syncToolOptions;
  el('bot-form').onsubmit = async event => {
    event.preventDefault();
    const current = draft;
    if (!current || el('bot-submit').disabled) return;
    el('bot-submit').disabled = el('bot-cancel').disabled = true;
    current.busy = true;
    el('bot-error').textContent = '处理中…';
    try {
      if (current.kind === 'share') {
        const result = await api(pathFor(current.host,current.bot)+'/share-link',{
          expires_in:Number(el('bot-share-expiry').value), password:el('bot-share-password').value,
          writable:el('bot-share-write').checked});
        el('bot-share-link').value = new URL(result.url,location.origin).href;
        el('bot-share-result').hidden = false;
        el('bot-error').textContent = '链接已创建，可在分享管理中停止或续期。';
        for (const id of ['bot-share-password','bot-share-expiry','bot-share-write']) el(id).disabled=true;
        current.shared = true;
        el('bot-share-copy').focus();
        return;
      }
      if (current.doc) {
        await api(current.path,{content:el('bot-text').value,revision:current.revision});
      } else if (current.kind === 'rename') {
        const pane = current.bot.pane;
        const saved = await api('/api/panes/'+encodeURIComponent(pane.id)+'/name',{name:el('bot-name').value.trim()});
        const host = (window.TmuxSidebar.hosts || []).find(h => h.id === current.host);
        const listed = host?.panes?.find(p => p.id === pane.id && p.bot_chat === pane.bot_chat);
        if (listed) listed.custom_name = saved.custom_name;
        renderChats();
      } else if (current.kind === 'tools') {
        await api(pathFor(current.host,current.bot)+'/tools',{
          inherit_skills:el('bot-skills').checked,inherit_mcp:el('bot-mcp').checked});
        el('bot-manager-status').textContent = '已导入。新对话将使用此配置。';
      } else if (current.kind === 'delete') {
        await api(pathFor(current.host,current.bot),undefined,'DELETE');
        // A GET begun before deletion must not repopulate either picker.
        const stale = requests.get(current.host);
        if (stale) await stale;
        const previous = cache.get(current.host)?.data;
        if (previous) previous.bots = (previous.bots || []).filter(b => b.id !== current.bot.id);
        renderHost(current.host);
        manageList();
        window.dispatchEvent(new CustomEvent('tmuxweb:bot-deleted',{detail:{host:current.host}}));
        await load(current.host,true);
      } else {
        const result = await api('/api/sessions',{host:current.host,name:'chat',bot_name:el('bot-name').value.trim(),
          agent:el('bot-agent').value,chat_id:current.chatId,
          ...(el('bot-permissions').hidden ? {} : {full_access:el('bot-full-access').checked}),
          inherit_skills:el('bot-skills').checked,inherit_mcp:el('bot-mcp').checked});
        if (result.panes?.[0]) location.assign('/?pane=' + encodeURIComponent(result.panes[0].id));
        else await load(current.host,true);
      }
      dialog.close();
    } catch (error) {
      el('bot-error').textContent = error.message;
    } finally {
      current.busy = false;
      el('bot-submit').disabled = !!current.shared;
      el('bot-cancel').disabled = false;
    }
  };
  for (const modal of [dialog,manager]) {
    modal.addEventListener('keydown',event => {
      // Let the browser dismiss this dialog, keeping the mobile drawer open.
      if (event.key === 'Escape') event.stopPropagation();
    });
  }
  dialog.addEventListener('cancel',e => { if (draft?.busy) e.preventDefault(); });
  dialog.addEventListener('close',() => {draft = null;});
  el('bot-cancel').onclick = () => dialog.close();
  el('bot-manage').onclick = () => {
    hostOptions();
    manageList();
    manager.showModal();
    load(picker.value);
  };
  el('bot-manager-close').onclick = () => manager.close();
  el('bot-new').onclick = () => edit(picker.value,null,'new');
  picker.onchange = () => { manageList(); load(picker.value); };
  el('bot-view').onclick = show;
  for (const id of ['project-view','host-view','recent-view','room-view']) el(id)?.addEventListener('click',hide,true);
  window.addEventListener('tmuxweb:sidebar-hosts',() => { inventory = null; renderChats(); });
  try { if (sessionStorage.getItem('tmuxweb.botSidebar') === '1') show(); } catch {}
})();
