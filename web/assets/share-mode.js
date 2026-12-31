// Loaded ahead of the console on a share page. It sends the console's API and socket
// calls to the share's own scope and marks what this visitor may use.
(() => {
  const share = window.TmuxShare;
  if (!share) return;
  const held = new Set(share.grants);
  share.can = name => held.has(name);
  share.link = pane => share.page + (pane ? '?pane=' + encodeURIComponent(pane) : '');
  const root = document.documentElement;
  root.dataset.share = share.kind;
  root.dataset.screen = 'share';
  for (const name of ['input','terminal','models','manage']) root.classList.toggle('share-no-' + name,!held.has(name));
  if (share.kind === 'bot') {
    try { sessionStorage.setItem('tmuxweb.botSidebar','1'); } catch {}
  } else {
    // The console opens the pane named in the address. A one-pane share names it only while
    // the console starts, so the address bar keeps the link the owner handed out.
    if (!new URLSearchParams(location.search).has('pane')) {
      history.replaceState(history.state,'',share.link(share.pane) + location.hash);
    }
    for (const name of ['replaceState','pushState']) {
      const write = history[name].bind(history);
      history[name] = (state,title,address) => {
        if (address == null) return write(state,title);
        const url = new URL(address,location.href);
        url.searchParams.delete('pane');
        if (url.searchParams.get('mode') === 'chat') url.searchParams.delete('mode');
        return write(state,title,url);
      };
    }
  }

  function scoped(value) {
    let url;
    try { url = new URL(value,location.href); } catch { return null; }
    if (url.host !== location.host || !/^\/(api|ws)\//.test(url.pathname)) return null;
    url.pathname = share.base + url.pathname;
    return url;
  }
  const send = window.fetch.bind(window);
  const json = body => new Response(JSON.stringify(body),{status:200,headers:{'Content-Type':'application/json'}});
  // Asked for while the console script is still downloading, and handed over when it asks.
  const early = new Map();
  function ahead(path) {
    const request = send(share.base + path,{cache:'no-store'});
    request.catch(() => {});
    early.set(path,request);
    setTimeout(() => early.delete(path),15000);
  }
  if (share.hosts) early.set('/api/hosts',Promise.resolve(json(share.hosts)));
  else ahead('/api/hosts');
  const opening = new URLSearchParams(location.search).get('pane') || share.pane;
  const mode = new URLSearchParams(location.search).get('mode');
  if (opening && held.has('chat') && (mode === 'chat' || !held.has('terminal'))) {
    let saved = false;
    try { saved = !!localStorage.getItem('tmuxweb.cache.tx.' + share.slug + '~' + opening); } catch {}
    // With a saved copy the console asks only whether it changed; without one it needs the page of messages.
    if (!saved) ahead('/api/panes/' + encodeURIComponent(opening) + '/transcript?limit=40&windowed=1');
  }
  window.fetch = async (input,init) => {
    const target = typeof input === 'string' || input instanceof URL ? scoped(String(input)) : null;
    if (!target) return send(input,init);
    const method = (init?.method || 'GET').toUpperCase(), path = target.pathname.slice(share.base.length);
    // The owner's preferences, tabs, inbox and the like do not exist for a visitor: no request is made.
    const still = share.quiet?.[method + ' ' + path];
    if (still) return json(still);
    const waiting = method === 'GET' && early.get(path + target.search);
    if (waiting) early.delete(path + target.search);
    let response = null;
    if (waiting) { try { response = await waiting; } catch { response = null; } }
    if (!response) {
      try { response = await send(target.pathname + target.search,init); }
      catch (error) { if (!init?.signal?.aborted) linkResult(false); throw error; }
    }
    linkResult(response.status < 502);
    const allowed = response.headers.get('X-Share-Grants');
    if (response.status === 401 || allowed !== null && allowed !== share.grants.join(',')) {
      // The password or the permissions changed: load the page again under the current grant.
      location.reload();
      return new Promise(() => {});
    }
    return response;
  };
  // Usage traces belong to the owner's console; a visitor has nowhere to send them.
  const beacon = navigator.sendBeacon.bind(navigator);
  navigator.sendBeacon = (address,data) => scoped(address) ? true : beacon(address,data);
  window.WebSocket = new Proxy(window.WebSocket,{
    construct(Socket,args) {
      const target = scoped(args[0]);
      return new Socket(target ? target.href : args[0],...args.slice(1));
    }
  });

  function note(text) {
    const status = document.getElementById('share-note');
    if (status) status.textContent = text;
  }
  async function copyRelayLink() {
    try {
      const response = await send(share.page + '/api/relay-key',{method:'POST',cache:'no-store'});
      if (!response.ok) throw new Error('无法取得 Relay 凭证（' + response.status + '）');
      const url = location.origin + share.page + '#relay=' + (await response.json()).key;
      try { await navigator.clipboard.writeText(url); note('已复制，可在自己的服务器管理页导入'); }
      catch { prompt('复制导入链接（含此分享的访问凭证）',url); }
    } catch (error) { note(error.message); }
  }
  // For a cloud bot (a GPT Action, any agent that can call HTTP): where to call and with what.
  async function copyBotAccess() {
    try {
      const response = await send(share.page + '/api/relay-key',{method:'POST',cache:'no-store'});
      if (!response.ok) throw new Error('无法取得 Relay 凭证（' + response.status + '）');
      const key = (await response.json()).key, base = location.origin + share.page + '/api/relay';
      const text = ['TmuxWeb 会话接口（给云端机器人用，凭证只对这一个会话有效）',
        '接口说明 (OpenAPI): ' + base + '/openapi.json',
        '认证: Authorization: Bearer ' + key,
        key.startsWith('w.') ? '提问并等回答: POST ' + base + '/ask   {"text":"…","wait":45}' : '此凭证只读，不能发消息',
        '读取最近消息: GET ' + base,
        '回答 status=pending 表示还在处理：稍后用读取接口取结果，不要重复提问。'].join('\n');
      try { await navigator.clipboard.writeText(text); note('已复制，交给机器人即可；凭证请勿公开'); }
      catch { prompt('复制机器人接入说明（含此分享的访问凭证）',text); }
    } catch (error) { note(error.message); }
  }
  // The empty states, said for someone who was handed a link and has no tmux of their own.
  share.landing = (title,detail) => {
    const bot = share.kind === 'bot';
    if (title.startsWith('等待窗口')) return ['正在打开共享的会话','内容马上出现。长时间没有反应时，这个会话可能已被关闭。'];
    if (title === '选择一个 tmux 会话') return bot ? ['选择一个 Chat',held.has('manage') ? '在左侧选择 Chat，或点 ＋ 新建一个。' : '在左侧选择要查看的 Chat。'] : [title,detail];
    if (title === '正在读取会话') return ['正在打开…','正在连接，请稍候。'];
    if (title === '暂时无法取得完整目录') return ['暂时连不上','网络恢复后会自动重试，也可以点下面的按钮再试一次。'];
    if (title === '还没有会话') return bot ? ['还没有 Chat',held.has('manage') ? '点左侧的 ＋ 新建一个 Chat，开始和这个 Bot 对话。' : '这个 Bot 还没有可以查看的 Chat。']
      : ['这个会话暂时不可用','它可能已被关闭。可以稍后再试，或联系分享者。'];
    return [title,detail];
  };

  const ICONS = {
    people:'<circle cx="9" cy="8" r="3.2"/><path d="M3 19c.6-3.4 3-5 6-5s5.4 1.6 6 5"/><circle cx="17.5" cy="9" r="2.4"/><path d="M16.5 14.2c2.4.3 4 1.8 4.5 4.3"/>',
    bot:'<rect x="5" y="8" width="14" height="10" rx="3"/><path d="M12 8V5m-3 8h.01M15 13h.01M9.5 16h5"/>',
    pen:'<path d="M4 20l4-1 10-10-3-3L5 16l-1 4z"/>',
    eye:'<path d="M2.5 12S6 6 12 6s9.5 6 9.5 6-3.5 6-9.5 6S2.5 12 2.5 12z"/><circle cx="12" cy="12" r="2.6"/>',
    model:'<circle cx="12" cy="12" r="3"/><path d="M12 3v3m0 12v3M3 12h3m12 0h3M5.6 5.6l2.1 2.1m8.6 8.6 2.1 2.1M5.6 18.4l2.1-2.1m8.6-8.6 2.1-2.1"/>',
    terminal:'<rect x="3" y="5" width="18" height="14" rx="2.5"/><path d="M7 10l3 2.5L7 15m6 0h4"/>',
  };
  function chip(icon,text,title) {
    const item = document.createElement('span');
    item.className = 'share-chip';
    if (title) item.title = title;
    item.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true">' + ICONS[icon] + '</svg>';
    item.append(text);
    return item;
  }
  // How the connection is doing, in words. A page that keeps its saved copy on screen says so.
  const link = {failed:0, node:null};
  function paintLink() {
    if (!link.node) return;
    const off = navigator.onLine === false, shaky = link.failed >= 2;
    link.node.hidden = !off && !shaky;
    link.node.dataset.state = off ? 'off' : 'shaky';
    link.node.textContent = off ? '已离线 · 显示的是保存的内容，恢复后自动更新' : '网络不稳定，正在重试…';
  }
  function linkResult(ok) {
    const before = link.failed;
    link.failed = ok ? 0 : link.failed + 1;
    if ((before >= 2) !== (link.failed >= 2)) paintLink();
  }
  addEventListener('online',paintLink);
  addEventListener('offline',paintLink);

  document.addEventListener('DOMContentLoaded',() => {
    document.title = share.title + ' · 共享';
    const box = document.getElementById('input');
    if (box) box.placeholder = '输入消息…';
    const bar = document.createElement('div');
    bar.id = 'share-bar';
    const badge = chip(share.kind === 'bot' ? 'bot' : 'people',share.kind === 'bot' ? '共享 Bot' : '共享会话');
    badge.classList.add('share-badge');
    const can = document.createElement('span');
    can.className = 'share-chips';
    can.append(held.has('input') ? chip('pen','可输入','可以在这里发送消息')
      : chip('eye','只读','可以查看，不能发送消息'));
    if (held.has('model') && !held.has('input')) can.append(chip('model','可切换模型'));
    if (held.has('terminal')) can.append(chip('terminal','终端','右上角可切换到终端视图'));
    link.node = document.createElement('span');
    link.node.id = 'share-link-state';
    link.node.setAttribute('role','status');
    link.node.hidden = true;
    const status = document.createElement('span');
    status.id = 'share-note';
    status.setAttribute('role','status');
    bar.append(badge,can,link.node,status);
    paintLink();
    const hash = new URLSearchParams(location.hash.slice(1));
    const importer = hash.get('importTo'), nonce = hash.get('state') || '';
    if (importer && /^[a-f0-9]{32}$/.test(nonce)) {
      try {
        const destination = new URL(importer);
        if (['http:','https:'].includes(destination.protocol) && destination.origin === importer) {
          const finish = document.createElement('button');
          finish.type = 'button';
          finish.textContent = '完成导入到 ' + destination.host;
          finish.onclick = () => location.replace(destination.origin + '/hosts#verifiedShare=' + nonce);
          bar.append(finish);
        }
      } catch { /* Not an import request; the share still opens. */ }
    }
    if (share.relay && location.protocol === 'https:') {
      const copy = document.createElement('button');
      copy.type = 'button';
      copy.id = 'copy-relay';
      copy.textContent = '复制 Relay 导入链接';
      copy.onclick = copyRelayLink;
      bar.append(copy);
      const bot = document.createElement('button');
      bot.type = 'button';
      bot.id = 'copy-bot-access';
      bot.textContent = '机器人接入';
      bot.title = '复制接口地址和凭证，让云端机器人通过 HTTP 和这个会话对话';
      bot.onclick = copyBotAccess;
      bar.append(bot);
    }
    // The bar heads the conversation; Chat and terminal start below it, however tall it wraps.
    document.querySelector('#main > .conversation')?.prepend(bar);
    new ResizeObserver(() => root.style.setProperty('--share-bar-height',bar.offsetHeight + 'px')).observe(bar);
    if (!held.has('input') && !held.has('model')) {
      // Where the message box would be: say why there is none.
      const quiet = document.createElement('div');
      quiet.id = 'share-readonly';
      quiet.textContent = '只读分享 · 你可以阅读这段对话，内容更新会自动出现。';
      document.getElementById('main')?.append(quiet);
    }
  });
})();
