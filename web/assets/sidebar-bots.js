// Shared by Chat, Home and Grid. Only the selected server is queried.
(() => {
  const el = id => document.getElementById(id);
  const panel = el('bot-panel');
  if (!panel) return;
  const picker = el('bot-host'), list = el('bot-list'), dialog = el('bot-dialog');
  let catalog = null, generation = 0, draft = null, paneSignature = '';

  async function api(path, body) {
    const response = await fetch(path, body === undefined ? {cache:'no-store'} : {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(typeof data.detail === 'string' ? data.detail : '请求失败 (' + response.status + ')');
    }
    return response.json();
  }
  function button(text, action) {
    const item = document.createElement('button');
    item.type = 'button';
    item.textContent = text;
    item.onclick = action;
    return item;
  }
  function renderChats() {
    if (panel.hidden || !catalog) return;
    const host = (window.TmuxSidebar.hosts || []).find(h => h.id === picker.value);
    const panes = (host?.panes || []).filter(p => p.bot_chat);
    const signature = JSON.stringify(panes.map(p => [p.id,p.bot_chat,p.custom_name,p.window_name,p.title]));
    if (signature === paneSignature) return;
    paneSignature = signature;
    for (const group of list.children) {
      const links = group.querySelector('nav');
      links.replaceChildren();
      for (const p of panes.filter(p => p.bot_chat.split('/')[0] === group.dataset.id)) {
        const a = document.createElement('a');
        a.href = '/?pane=' + encodeURIComponent(p.id);
        a.textContent = p.custom_name || p.window_name || p.title || p.id;
        links.append(a);
      }
    }
  }
  async function loadCatalog() {
    const ticket = ++generation;
    catalog = null;
    list.replaceChildren();
    el('bot-new').disabled = true;
    el('bot-status').textContent = '正在读取 Bot…';
    try {
      const data = await api('/api/hosts/' + encodeURIComponent(picker.value) + '/agents');
      if (generation !== ticket) return;
      catalog = data;
      const agents = (data.agents || []).filter(a => data.bot_agents?.includes(a.name));
      el('bot-agent').replaceChildren(...agents.map(a => new Option(a.label || a.name,a.name)));
      el('bot-new').disabled = !agents.length || data.allow_bot_create === false;
      el('bot-status').textContent = data.allow_bot_create === false ? '此节点已关闭新建 Bot' :
        !agents.length ? '此服务器没有可用的 Bot harness' : data.bots?.length ? '' : '还没有 Bot';
      for (const bot of data.bots || []) {
        const group = document.createElement('details'), title = document.createElement('summary');
        title.textContent = bot.name + ' · ' + bot.agent;
        group.dataset.id = bot.id;
        const controls = document.createElement('div');
        controls.className = 'bot-actions';
        controls.append(button('新 Chat',() => edit(bot,'chat')),button('Soul',() => edit(bot,'soul')),
          button('Memory',() => edit(bot,'memory')));
        group.append(title,controls,document.createElement('nav'));
        list.append(group);
      }
      paneSignature = '';
      renderChats();
    } catch (error) {
      if (ticket === generation) el('bot-status').textContent = error.message;
    }
  }
  async function show() {
    if (!panel.hidden) return;
    panel.hidden = false;
    panel.closest('aside').classList.add('browsing-bots');
    el('bot-view').setAttribute('aria-pressed','true');
    for (const id of ['project-view','host-view']) el(id).setAttribute('aria-pressed','false');
    const ticket = ++generation;
    const previous = picker.value;
    picker.replaceChildren(new Option('本机','localhost'));
    const local = loadCatalog();
    try {
      const {nodes} = await api('/api/fed/nodes');
      if (panel.hidden || generation !== ticket + 1) return;
      for (const n of nodes || []) if (n.enabled) picker.add(new Option(n.label || n.prefix,n.id));
      if ([...picker.options].some(o => o.value === previous) && previous !== 'localhost') {
        picker.value = previous;
        await loadCatalog();
      }
    } catch (error) {
      await local;
      if (!panel.hidden && generation === ticket + 1) el('bot-status').textContent = '子节点列表读取失败 · ' + error.message;
    }
  }
  function hide() {
    ++generation;
    panel.hidden = true;
    panel.closest('aside').classList.remove('browsing-bots');
    el('bot-view').setAttribute('aria-pressed','false');
  }
  async function edit(bot,kind) {
    const doc = kind === 'soul' || kind === 'memory';
    const current = {host:picker.value,bot,kind,doc,chatId:Array.from(crypto.getRandomValues(new Uint8Array(12)),b => b.toString(16).padStart(2,'0')).join('')};
    draft = current;
    const label = kind === 'soul' ? 'Soul' : 'Memory';
    el('bot-title').textContent = (bot ? bot.name : picker.selectedOptions[0].textContent) + ' · ' +
      (doc ? label : kind === 'chat' ? '新 Chat' : '新建 Bot');
    el('bot-name-field').hidden = doc;
    el('bot-agent-field').hidden = kind !== 'new';
    el('bot-doc-field').hidden = !doc;
    el('bot-name').required = !doc;
    el('bot-name').value = kind === 'chat' ? 'chat' : '';
    el('bot-doc-label').textContent = label;
    el('bot-text').value = '';
    el('bot-text').disabled = doc;
    el('bot-error').textContent = doc ? '读取中…' : '';
    el('bot-submit').textContent = doc ? '保存' : '创建';
    el('bot-submit').disabled = doc;
    dialog.showModal();
    if (doc) {
      current.path = '/api/hosts/' + encodeURIComponent(current.host) + '/bots/' + encodeURIComponent(bot.id) + '/' + kind;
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
    el('bot-error').textContent = current.doc ? '保存中…' : '创建中…';
    try {
      if (current.doc) {
        await api(current.path,{content:el('bot-text').value,revision:current.revision});
      } else {
        const name = el('bot-name').value.trim();
        const body = current.bot ? {name,bot_id:current.bot.id} : {name:'chat',bot_name:name,agent:el('bot-agent').value};
        const result = await api('/api/sessions',{...body,host:current.host,chat_id:current.chatId});
        if (result.panes?.[0]) {
          location.assign('/?pane=' + encodeURIComponent(result.panes[0].id));
        } else await loadCatalog();
      }
      dialog.close();
    } catch (error) {
      el('bot-error').textContent = error.message;
    } finally {
      current.busy = false;
      el('bot-submit').disabled = el('bot-cancel').disabled = false;
    }
  };
  dialog.addEventListener('cancel',e => { if (draft?.busy) e.preventDefault(); });
  dialog.addEventListener('close',() => {draft = null;});
  el('bot-cancel').onclick = () => dialog.close();
  el('bot-new').onclick = () => edit(null,'new');
  picker.onchange = loadCatalog;
  el('bot-view').onclick = show;
  for (const id of ['project-view','host-view']) el(id).addEventListener('click',hide,true);
  window.addEventListener('tmuxweb:sidebar-hosts',renderChats);
})();
