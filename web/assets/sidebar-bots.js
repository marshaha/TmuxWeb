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
  function renderChats() {
    if (panel.hidden) return;
    const inventory = new Map();
    for (const host of window.TmuxSidebar.hosts || []) {
      for (const pane of host.panes || []) {
        if (!pane.bot_chat) continue;
        const key = host.id + '/' + pane.bot_chat.split('/')[0];
        if (!inventory.has(key)) inventory.set(key,[]);
        inventory.get(key).push(pane);
      }
    }
    for (const group of list.children) {
      const panes = inventory.get(group.dataset.host + '/' + group.dataset.id) || [];
      const links = group.querySelector('nav');
      const signature = JSON.stringify(panes.map(p => [p.id,p.custom_name || p.window_name || p.title || p.id]));
      if (signature === links.dataset.signature) continue;
      links.dataset.signature = signature;
      const active = new URLSearchParams(location.search).get('pane');
      links.replaceChildren(...panes.map(p => {
        const a = element('a',p.custom_name || p.window_name || p.title || p.id);
        a.title = a.textContent;
        a.href = '/?pane=' + encodeURIComponent(p.id);
        if (p.id === active) a.setAttribute('aria-current','page');
        return a;
      }));
    }
  }
  async function newChat(host,bot,control) {
    control.disabled = true;
    // A retry after a lost response must reuse the original Chat ID.
    control.dataset.chatId ||= newId();
    try {
      const result = await api('/api/sessions',{name:'chat',host,bot_id:bot.id,chat_id:control.dataset.chatId});
      if (!result.panes?.[0]) throw new Error('尚未收到窗格信息，请再次点击＋重试');
      location.assign('/?pane=' + encodeURIComponent(result.panes[0].id));
    } catch (error) {
      control.disabled = false;
      el('bot-status').textContent = error.message;
    }
  }
  function renderHost(id) {
    const data = cache.get(id)?.data;
    const old = [...list.children].filter(g => g.dataset.host === id);
    const previous = new Map(old.map(g => [g.dataset.id,g]));
    for (const bot of data?.bots || []) {
      if (previous.delete(bot.id)) continue;
      const group = element('div',null,'bot-group');
      group.dataset.id = bot.id;
      group.dataset.host = id;
      const line = element('div',null,'bot-row');
      const nav = element('nav');
      const title = button('',() => {
        nav.hidden = !nav.hidden;
        title.setAttribute('aria-expanded',String(!nav.hidden));
      });
      title.className = 'bot-heading';
      title.setAttribute('aria-expanded','true');
      const badge = element('span',Array.from(bot.name)[0],'bot-avatar');
      badge.setAttribute('aria-hidden','true');
      const labels = element('span',null,'bot-labels');
      labels.append(element('strong',bot.name),element('small',hosts.get(id) + ' · ' + bot.agent));
      title.title = bot.name + ' · ' + hosts.get(id);
      title.append(badge,labels);
      const plus = button('+',e => newChat(id,bot,e.currentTarget),'为 ' + bot.name + ' 新建 Chat');
      plus.className = 'bot-plus';
      line.append(title,plus);
      group.append(line,nav);
      list.append(group);
    }
    for (const group of previous.values()) group.remove();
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
    el('bot-manager-status').textContent = entry?.error || (!data ? '正在读取…' :
      data.allow_bot_create === false ? '此节点已关闭新建 Bot' : !agents.length ? '此服务器没有可用的 Bot harness' :
      !data.bots?.length ? '还没有 Bot' : '');
    el('bot-manager-list').replaceChildren(...(data?.bots || []).map(bot => {
      const row = element('section',null,'bot-management-row');
      const title = element('div',null,'bot-labels');
      title.append(element('strong',bot.name),element('small',bot.agent));
      const actions = element('div',null,'bot-actions');
      for (const [kind,label] of [['soul','Soul'],['memory','Memory'],['delete','删除']]) {
        actions.append(button(label,() => edit(host,bot,kind)));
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
    for (const id of ['project-view','host-view']) el(id).setAttribute('aria-pressed','false');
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
    const doc = kind === 'soul' || kind === 'memory';
    const current = {host,bot,kind,doc,chatId:newId()};
    draft = current;
    const label = {soul:'Soul',memory:'Memory',new:'新建 Bot',delete:'删除 Bot'}[kind];
    el('bot-title').textContent = (bot?.name || hosts.get(host)) + ' · ' + label;
    el('bot-name-field').hidden = el('bot-agent-field').hidden = kind !== 'new';
    el('bot-delete-note').hidden = kind !== 'delete';
    el('bot-name').required = kind === 'new';
    el('bot-name').value = '';
    el('bot-doc-field').hidden = !doc;
    el('bot-doc-label').textContent = label;
    el('bot-text').value = '';
    el('bot-text').disabled = doc;
    el('bot-error').textContent = doc ? '读取中…' : '';
    el('bot-submit').textContent = doc ? '保存' : kind === 'delete' ? '确认删除' : '创建';
    el('bot-submit').disabled = doc;
    el('bot-cancel').textContent = kind === 'delete' ? '取消' : '关闭';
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
        el('bot-error').textContent = '';
        el('bot-text').focus();
      } catch (error) {
        if (draft === current) el('bot-error').textContent = error.message;
      }
    }
  }
  el('bot-form').onsubmit = async event => {
    event.preventDefault();
    const current = draft;
    if (!current || el('bot-submit').disabled) return;
    el('bot-submit').disabled = el('bot-cancel').disabled = true;
    current.busy = true;
    el('bot-error').textContent = '处理中…';
    try {
      if (current.doc) {
        await api(current.path,{content:el('bot-text').value,revision:current.revision});
      } else if (current.kind === 'delete') {
        await api(pathFor(current.host,current.bot),undefined,'DELETE');
        await load(current.host,true);
      } else {
        const result = await api('/api/sessions',{host:current.host,name:'chat',bot_name:el('bot-name').value.trim(),
          agent:el('bot-agent').value,chat_id:current.chatId});
        if (result.panes?.[0]) location.assign('/?pane=' + encodeURIComponent(result.panes[0].id));
        else await load(current.host,true);
      }
      dialog.close();
    } catch (error) {
      el('bot-error').textContent = error.message;
    } finally {
      current.busy = false;
      el('bot-submit').disabled = el('bot-cancel').disabled = false;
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
  for (const id of ['project-view','host-view']) el(id).addEventListener('click',hide,true);
  window.addEventListener('tmuxweb:sidebar-hosts',renderChats);
  try { if (sessionStorage.getItem('tmuxweb.botSidebar') === '1') show(); } catch {}
})();
