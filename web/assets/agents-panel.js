/* 子 agent 调用图：谁问过谁、问的是什么、答完没有。
 *
 * 数据来自服务端 /api/agents/calls（每次 relay ask 都记一条父→子的边）。
 * 只在面板打开时轮询：关着就不发请求，和 prompt-card 的做法一致。
 *
 *   TmuxAgents.mount({getPane, toast})
 */
(function () {
  const POLL_MS = 4000;
  let getPane = () => '';
  let findPane = () => null;
  let timer = 0;
  let open = false;
  const expanded = new Set();
  const details = new Map();
  let view;
  let loading = false;
  let loaded = false;

  const $ = id => document.getElementById(id);

  function esc(text) {
    return String(text == null ? '' : text).replace(/[&<>"']/g, ch => (
      {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[ch]));
  }

  function seconds(value) {
    const n = Number(value || 0);
    if (!n) return '';
    return n < 10 ? n.toFixed(1) + 's' : Math.round(n) + 's';
  }

  function statusText(call) {
    const stage=({submitted:'已提交',pasted:'仅粘贴',unsubmitted:'回车未确认',retrying:'正在重试回车',
      working:'对方已开始',blocked:'等待人工确认'})[call.progress];
    if (call.status === 'running') return stage || '在等回复';
    if (call.source === 'message' && stage) return stage;
    if (call.status === 'timeout') return '超时';
    if (call.status === 'error') return '失败';
    return '已回复';
  }

  function assignmentBody(call) {
    const result = call.reply || call.reply_preview || (call.error ? '（没有回复：' + call.error + '）' : '（还在等）');
    return `<div class="ag-label">任务</div><pre class="ag-text">${esc(call.question || '')}</pre>`
      + `<div class="ag-label">结果</div><pre class="ag-text">${esc(result)}</pre>`;
  }

  const clock = new Intl.DateTimeFormat('zh-CN', {month:'2-digit',day:'2-digit',
    hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
  function row(call) {
    const item = document.createElement('div');
    item.className = 'ag-call ' + call.status;
    item.dataset.callId = call.id;
    const head = document.createElement('button');
    head.type = 'button';
    head.className = 'ag-head';
    const history = tab === 'history';
    const incoming = call.relation === 'parent' || (!call.relation && history && call.child === getPane());
    const peer = call.peer || (incoming ? call.parent : call.child);
    const target = findPane(peer);
    const who = target?.label || peer || '外部调用';
    const me = findPane(getPane())?.label || '当前会话';
    const route = history ? (incoming ? who+' → '+me : me+' → '+who)
      : (incoming ? '父会话 · ' : '子会话 · ') + who;
    const stamp = new Date(Number(call.created) * 1000);
    const time = history && call.created && Number.isFinite(stamp.getTime())
      ? '<time datetime="'+stamp.toISOString()+'">'+clock.format(stamp)+'</time>' : '';
    head.setAttribute('aria-expanded', String(expanded.has(call.id)));
    head.innerHTML = `<span class="ag-dot ${call.status}" aria-hidden="true"></span>`
      + `<span class="ag-who">${esc(route)}</span>`
      + `<span class="ag-meta">${esc(statusText(call))}${!history && call.duration ? ' · ' + seconds(call.duration) : ''}</span>`
      + time
      + `<span class="ag-q">${esc((call.question || '').split('\n')[0].slice(0, 120))}</span>`;
    head.addEventListener('click', () => toggle(call.id));
    item.appendChild(head);
    const summary = call.reply_preview || call.error;
    if (summary && !expanded.has(call.id)) {
      const result = document.createElement('div');
      result.className = 'ag-result';
      result.textContent = '结果 · ' + summary;
      item.appendChild(result);
    }
    if (target) {
      const link = document.createElement('a');
      link.className = 'ag-peer';
      let href = '/?pane=' + encodeURIComponent(target.id);
      link.textContent = history ? '打开对方 Chat' : incoming ? '打开父会话' : '打开子会话';
      if (history && /^[0-9a-f]{12}$/.test(call.id) && (call.source === 'message' || call.relay_ask)) {
        link.dataset.relayChat = '';
        href += '&relay=' + call.id + '&side=' + (incoming ? 'sent' : 'received');
      }
      link.href = href;
      link.addEventListener('click', () => { if (innerWidth < 1180) setOpen(false); });
      item.appendChild(link);
    }
    if (expanded.has(call.id)) {
      const body = document.createElement('div');
      body.className = 'ag-body';
      const full = details.get(call.id);
      body.innerHTML = assignmentBody(full?.status === call.status ? full : call);
      item.appendChild(body);
    }
    return item;
  }

  async function toggle(callId) {
    if (expanded.has(callId)) {
      expanded.delete(callId);
      renderRows();
      return;
    }
    expanded.add(callId);
    const active = view;
    renderRows();
    try {
      const response = await fetch(`/api/agents/calls/${encodeURIComponent(callId)}`,
        {credentials: 'same-origin', signal: view.signal});
      if (!response.ok) return;
      const full = await response.json();
      if (view !== active || !expanded.has(callId)) return;
      details.set(callId, full);
      const item = document.querySelector(`.ag-call[data-call-id="${CSS.escape(callId)}"]`);
      if (!item) return;
      const body = item.querySelector('.ag-body');
      if (body) body.innerHTML = assignmentBody(full);
    } catch (_error) { /* 展开失败就保持预览 */ }
  }

  // ---- 操作日志
  let tab = 'history';
  let events = [];
  const KIND_LABEL = {
    send: '发消息', key: '按键', exec: '跑命令', 'session.kill': '删会话',
    'session.create': '建会话', rename: '改名',
  };
  const STATUS_LABEL = {running: '在跑', ok: '成功', error: '失败', unknown: '结果不明', retrying: '等回车'};

  function eventRow(event) {
    const item = document.createElement('div');
    item.className = 'ag-call ' + (event.status === 'ok' ? 'ok' : event.status === 'running' ? 'running' : 'error');
    const head = document.createElement('button');
    head.type = 'button';
    head.className = 'ag-head';
    head.innerHTML = `<span class="ag-dot ${event.status === 'ok' ? 'ok' : event.status === 'running' ? 'running' : event.status === 'retrying' ? 'timeout' : 'error'}" aria-hidden="true"></span>`
      + `<span class="ag-who">${esc(event.actor || 'ui')}</span>`
      + `<span class="ag-meta"><span class="ag-kind">${esc(KIND_LABEL[event.kind] || event.kind)}</span> ${esc(STATUS_LABEL[event.status] || event.status)}`
      + `${event.duration ? ' · ' + seconds(event.duration) : ''}</span>`
      + `<span class="ag-q">${esc(event.summary || event.error || '')}</span>`;
    head.addEventListener('click', () => toggleEvent(event.id, item));
    item.appendChild(head);
    item.dataset.eventId = event.id;
    return item;
  }

  async function toggleEvent(eventId, item) {
    const existing = item.querySelector('.ag-body');
    if (existing) { existing.remove(); return; }
    try {
      const response = await fetch(`/api/events/${encodeURIComponent(eventId)}`,
        {credentials: 'same-origin', signal: view.signal});
      if (!response.ok) return;
      const full = await response.json();
      const body = document.createElement('div');
      body.className = 'ag-body';
      body.innerHTML = `<div class="ag-label">请求</div><pre class="ag-text">${esc(JSON.stringify(full.request, null, 2))}</pre>`
        + `<div class="ag-label">结果</div><pre class="ag-text">${esc(full.error || JSON.stringify(full.result, null, 2) || '')}</pre>`;
      item.appendChild(body);
    } catch (_error) { /* 打不开就算了 */ }
  }

  function renderEvents() {
    const list = $('events-list');
    if (!list) return;
    list.innerHTML = '';
    for (const event of events) list.appendChild(eventRow(event));

  }

  function setTab(next) {
    tab = ['events','calls'].includes(next) ? next : 'history';
    if (view) view.abort();
    view = null;
    cache = [];
    events = [];
    expanded.clear();
    details.clear();
    loaded = loading = false;
    const calls = $('agents-list'), evs = $('events-list');
    calls.replaceChildren();
    evs.replaceChildren();
    calls.hidden = tab === 'events';
    calls.classList.toggle('ag-history', tab === 'history');
    evs.hidden = tab !== 'events';
    $('agents-empty').hidden = $('events-empty').hidden = true;
    $('agents-count').textContent = '';
    const title = $('agents-title');
    if (title) title.textContent = tab === 'events' ? '操作日志' : '协作记录';
    for (const [id, value] of [['ag-tab-history', 'history'], ['ag-tab-calls', 'calls'], ['ag-tab-events', 'events']]) {
      const button = $(id);
      if (!button) continue;
      button.classList.toggle('on', value === tab);
      button.setAttribute('aria-selected', value === tab ? 'true' : 'false');
    }
    if (open && getPane()) {
      view = new AbortController();
      view.pane = getPane();
      refresh();
    }
  }

  let cache = [];
  function renderRows() {
    const list = $('agents-list');
    if (!list) return;
    list.innerHTML = '';
    for (const call of cache) list.appendChild(row(call));

  }

  async function refresh() {
    if (!open || !getPane()) return;
    if (!view || view.pane !== getPane()) { setTab(tab); return; }
    if (loading) return;
    const active = view;
    const calls = tab !== 'events';
    const pane = encodeURIComponent(active.pane);
    const empty = $(calls ? 'agents-empty' : 'events-empty');
    const count = $('agents-count');
    const url = tab === 'history' ? `/api/agents/calls?pane=${pane}&limit=60` : calls ? `/api/agents/calls?pane=${pane}&limit=40&relations=true` : `/api/events?pane=${pane}&limit=60`;
    loading = true;
    if (!loaded) {
      empty.textContent = '正在读取…';
      empty.hidden = false;
    }
    try {
      const response = await fetch(url, {credentials:'same-origin', signal:active.signal});
      if (!response.ok) throw new Error(String(response.status));
      const data = await response.json();
      if (view !== active || getPane() !== active.pane) return;
      const items = calls ? data.calls : data.events;
      if (!Array.isArray(items)) throw new Error('invalid list');
      if (tab === 'history') {
        // Running durations change on every poll and are not displayed in history.
        for (const item of items) delete item.duration;
      }
      if (!loaded || JSON.stringify(items) !== JSON.stringify(calls ? cache : events)) {
        if (calls) {
          cache = items;
          renderRows();
        } else {
          events = items;
          renderEvents();
        }
      }
      loaded = true;
      const running = calls && items.filter(call => call.status === 'running').length;
      count.textContent = items.length ? (tab === 'history' ? '最近 ' : '') + items.length + ' 条' + (running ? ' · ' + running + ' 在跑' : '') : '';
      empty.textContent = tab === 'history' ? '暂无协作记录' : calls ? '当前窗格还没有 relay 问答记录' : '当前窗格还没有操作记录';
      empty.hidden = items.length > 0;
    } catch (_error) {
      if (view === active) {
        if (loaded) count.textContent = '刷新失败';
        else empty.textContent = '暂时无法读取，稍后重试';
      }
    } finally {
      if (view === active) loading = false;
    }
  }

  function setOpen(next) {
    if (next && document.body.classList.contains('viewer-open')) $('md-fold')?.click();
    open = next;
    document.body.classList.toggle('agents-open', open);
    const panel = $('agents-panel');
    if (panel) panel.hidden = !open;
    const button = $('agents-button');
    if (button) {
      button.setAttribute('aria-pressed', String(open));
      button.setAttribute('aria-expanded', String(open));
    }
    if (open) {
      setTab('history');
      clearInterval(timer);
      timer = setInterval(() => { if (!document.hidden) refresh(); }, POLL_MS);
    } else {
      clearInterval(timer);
      timer = 0;
      if (view) view.abort();
      view = null;
    }
  }

  function bind() {
    const button = $('agents-button');
    if (button && !button.dataset.bound) {
      button.dataset.bound = '1';
      button.addEventListener('click', () => setOpen(!open));
    }
    const history = $('ag-tab-history');
    if (history && !history.dataset.bound) {
      history.dataset.bound = '1';
      history.addEventListener('click', () => setTab('history'));
    }
    const tabCalls = $('ag-tab-calls');
    if (tabCalls && !tabCalls.dataset.bound) {
      tabCalls.dataset.bound = '1';
      tabCalls.addEventListener('click', () => setTab('calls'));
    }
    const tabEvents = $('ag-tab-events');
    if (tabEvents && !tabEvents.dataset.bound) {
      tabEvents.dataset.bound = '1';
      tabEvents.addEventListener('click', () => setTab('events'));
    }
    const close = $('agents-close');
    if (close && !close.dataset.bound) {
      close.dataset.bound = '1';
      close.addEventListener('click', () => setOpen(false));
    }
  }

  window.TmuxAgents = {
    mount(options) {
      if (options && options.getPane) getPane = options.getPane;
      if (options?.findPane) findPane = options.findPane;
      bind();
    },
    open: () => setOpen(true),
    close: () => setOpen(false),
    refresh,
    tab: value => setTab(value),
    state: () => ({open, tab, count: cache.length, events: events.length}),
  };
})();
