// Chat rooms, shared by Chat, Home and Grid: the room list lives in the
// sidebar (Host|Project|Bot|聊天室|Recent|Inbox) and a room opens as an
// overlay chat surface, so all three pages behave the same. Phase 1
// members are live harness panes only (Bot chats included; external bots
// and muse/dsh chats are deferred server-side). Waking is explicit by
// default: a message without @mentions is a silent note, @member wakes
// that member and @all (owner/coordinator) wakes everyone. Polling is
// scoped to what is on screen: the list refreshes only while its view is
// open, and messages are pulled incrementally (after_seq) only while a
// room is open. Renders are signature-guarded and rows are reused, like
// the Bot/Recent panels.
(() => {
  const el = id => document.getElementById(id);
  const panel = el('room-panel');
  if (!panel || window.TmuxShare) return;
  const list = el('room-list'), status = el('room-status');
  const VIEW_KEY = 'tmuxweb.roomSidebar';
  const LIST_POLL_MS = 15000, MSG_POLL_MS = 3000, DETAIL_POLL_MS = 15000;

  async function api(path, body, method = body === undefined ? 'GET' : 'POST') {
    const options = {method, cache: 'no-store'};
    if (body !== undefined) {
      options.headers = {'Content-Type': 'application/json'};
      options.body = JSON.stringify(body);
    }
    const response = await fetch(path, options);
    if (response.status === 401) { location = '/login'; throw new Error('登录失效'); }
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      const detail = data.detail;
      throw new Error(typeof detail === 'string' ? detail
        : Array.isArray(detail) ? detail.map(d => d?.msg || JSON.stringify(d)).join('；')
        : '请求失败 (' + response.status + ')');
    }
    return response.json().catch(() => ({}));
  }
  function element(tag, text, className) {
    const item = document.createElement(tag);
    if (text) item.textContent = text;
    if (className) item.className = className;
    return item;
  }
  function button(text, action, label, className) {
    const item = element('button', text, className);
    item.type = 'button';
    if (label) item.title = item.ariaLabel = label;
    if (action) item.onclick = action;
    return item;
  }
  const newId = () => Array.from(crypto.getRandomValues(new Uint8Array(12)),
    b => b.toString(16).padStart(2, '0')).join('');

  // Timestamps arrive as epoch seconds/milliseconds or ISO strings.
  function stamp(value) {
    if (value == null || value === '') return 0;
    if (typeof value === 'number') return value > 1e12 ? value : value * 1000;
    const parsed = Date.parse(value);
    return Number.isNaN(parsed) ? 0 : parsed;
  }
  function timeLabel(value) {
    const at = stamp(value);
    if (!at) return '';
    const date = new Date(at), now = new Date();
    const clock = date.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit', hour12: false});
    if (date.toDateString() === now.toDateString()) return clock;
    const day = (date.getMonth() + 1) + '月' + date.getDate() + '日';
    return date.getFullYear() === now.getFullYear() ? day + ' ' + clock
      : date.getFullYear() + '年' + day;
  }

  // ---- room list (sidebar) ----
  let rooms = [], listSignature = '', listTimer = 0, listLoading = false, listLoaded = false;
  function renderList() {
    const signature = JSON.stringify(rooms.map(r =>
      [r.id, r.name, r.topic, r.member_count, r.last_seq, r.last_message_at, roomPaused(r), open?.id === r.id]));
    if (signature === listSignature) return;
    listSignature = signature;
    const old = new Map([...list.children].map(row => [row.dataset.room, row]));
    let next = list.firstElementChild;
    for (const room of rooms) {
      let row = old.get(String(room.id));
      old.delete(String(room.id));
      if (!row) {
        row = button('', () => openRoom(row._room), null, 'room-row');
        row.dataset.room = String(room.id);
        const main = element('span', null, 'room-row-main');
        main.append(element('strong'), element('small', null, 'room-row-topic'));
        const meta = element('span', null, 'room-row-meta');
        meta.append(element('span', null, 'room-row-count'), element('time', null, 'room-row-when'));
        row.append(main, meta);
      }
      row._room = room;
      row.querySelector('strong').textContent = room.name || '未命名聊天室';
      const topic = row.querySelector('.room-row-topic');
      topic.textContent = room.topic || '';
      topic.hidden = !room.topic;
      row.querySelector('.room-row-count').textContent =
        (room.member_count ?? 0) + ' 位成员' + (roomPaused(room) ? ' · 已暂停' : '');
      const when = row.querySelector('.room-row-when');
      when.textContent = room.last_message_at ? timeLabel(room.last_message_at) : '暂无消息';
      if (room.last_message_at) when.title = new Date(stamp(room.last_message_at)).toLocaleString();
      row.classList.toggle('active', open?.id === room.id);
      row.setAttribute('aria-label', (room.name || '聊天室') + '，' +
        (room.member_count ?? 0) + ' 位成员' +
        (room.last_message_at ? '，最后消息 ' + timeLabel(room.last_message_at) : ''));
      if (row !== next) list.insertBefore(row, next);
      next = row.nextElementSibling;
    }
    for (const row of old.values()) row.remove();
    if (!rooms.length) status.textContent = listLoaded ? '还没有聊天室，点上面新建一个。' : status.textContent;
    else if (status.dataset.error !== '1') status.textContent = '';
  }
  async function loadRooms() {
    if (listLoading) return;
    listLoading = true;
    try {
      const data = await api('/api/rooms');
      rooms = data.rooms || [];
      listLoaded = true;
      delete status.dataset.error;
      if (!rooms.length) status.textContent = '还没有聊天室，点上面新建一个。';
      renderList();
    } catch (error) {
      status.dataset.error = '1';
      status.textContent = '聊天室列表读取失败：' + error.message;
    } finally { listLoading = false; }
  }
  function show() {
    if (!panel.hidden) return;
    try {
      sessionStorage.setItem(VIEW_KEY, '1');
      sessionStorage.removeItem('tmuxweb.botSidebar');
      sessionStorage.removeItem('tmuxweb.recentSidebar');
    } catch {}
    panel.hidden = false;
    panel.closest('aside').classList.add('browsing-rooms');
    el('room-view').setAttribute('aria-pressed', 'true');
    for (const id of ['host-view', 'project-view', 'bot-view', 'recent-view'])
      el(id)?.setAttribute('aria-pressed', 'false');
    if (!listLoaded) status.textContent = '正在读取聊天室…';
    loadRooms();
    clearInterval(listTimer);
    listTimer = setInterval(() => { if (!panel.hidden && !document.hidden) loadRooms(); }, LIST_POLL_MS);
  }
  function hide() {
    if (panel.hidden) return;
    try { sessionStorage.removeItem(VIEW_KEY); } catch {}
    panel.hidden = true;
    panel.closest('aside').classList.remove('browsing-rooms');
    el('room-view').setAttribute('aria-pressed', 'false');
    clearInterval(listTimer);
    listTimer = 0;
  }
  el('room-view').onclick = show;
  for (const id of ['host-view', 'project-view', 'bot-view', 'recent-view'])
    el(id)?.addEventListener('click', hide, true);
  el('room-refresh').onclick = loadRooms;
  const createForm = el('room-create');
  el('room-new').onclick = () => {
    createForm.hidden = !createForm.hidden;
    if (!createForm.hidden) el('room-create-name').focus();
  };
  el('room-create-cancel').onclick = () => { createForm.hidden = true; };
  createForm.onsubmit = async event => {
    event.preventDefault();
    const name = el('room-create-name').value.trim();
    if (!name) return;
    const submit = el('room-create-submit');
    submit.disabled = true;
    el('room-create-status').textContent = '创建中…';
    try {
      const topic = el('room-create-topic').value.trim();
      const data = await api('/api/rooms', {name, ...(topic ? {topic} : {})});
      createForm.hidden = true;
      el('room-create-name').value = el('room-create-topic').value = '';
      el('room-create-status').textContent = '';
      await loadRooms();
      if (data.room?.id != null) openRoom(data.room);
    } catch (error) {
      el('room-create-status').textContent = error.message;
    } finally { submit.disabled = false; }
  };

  // ---- room chat surface (overlay, identical on all three pages) ----
  const overlay = element('div', null, 'room-overlay');
  overlay.id = 'room-overlay';
  overlay.hidden = true;
  overlay.innerHTML = `
    <section class="room-chat" role="dialog" aria-modal="true" aria-labelledby="room-chat-title">
      <header class="room-chat-head">
        <button type="button" id="room-chat-close" aria-label="关闭聊天室">←</button>
        <div class="room-chat-heading"><h2 id="room-chat-title"></h2><small id="room-chat-topic"></small></div>
        <button type="button" id="room-members-toggle" aria-expanded="false" aria-controls="room-side">成员</button>
        <button type="button" id="room-settings-toggle" aria-expanded="false" aria-controls="room-side">设置</button>
      </header>
      <div id="room-paused-banner" role="alert" hidden>
        <span>成员唤醒已暂停：消息仍会记录，但不会唤醒成员。</span>
        <button type="button" id="room-resume">恢复</button>
      </div>
      <div class="room-chat-body">
        <div class="room-main">
          <div id="room-messages" aria-live="polite"></div>
          <p id="room-chat-status" role="status"></p>
          <div id="room-reply-chip" hidden><span id="room-reply-text"></span>
            <button type="button" id="room-reply-cancel" aria-label="取消回复">×</button></div>
          <div id="room-mention-candidates" hidden></div>
          <form id="room-composer">
            <textarea id="room-input" rows="2" placeholder="@成员唤醒，无 @ 为静默记录（Enter 发送，Shift+Enter 换行）"
              aria-label="聊天室消息"></textarea>
            <button type="submit" id="room-send">发送</button>
          </form>
          <p id="room-composer-hint" role="status"></p>
        </div>
        <aside id="room-side" hidden>
          <section id="room-members-section" aria-label="成员">
            <h3>成员 <span id="room-member-count"></span></h3>
            <div id="room-members"></div>
            <h4>成员 Grant</h4>
            <p class="room-grant-note">为成员签发 grant 后，把 token 配置到该成员 harness 的 MCP
              环境变量 TMUXWEB_ROOM_GRANT 并重连 MCP；不要把 token 粘进聊天。token 只显示一次。</p>
            <div id="room-grant-token" hidden>
              <code id="room-grant-token-value"></code>
              <button type="button" id="room-grant-copy">复制 token</button>
              <button type="button" id="room-grant-close">关闭（清除）</button>
            </div>
            <div id="room-grants"></div>
            <h4>添加成员</h4>
            <input type="search" id="room-candidate-search" placeholder="搜索窗格 / Bot Chat"
              aria-label="搜索可添加的成员" autocomplete="off">
            <div id="room-candidates"></div>
            <h4>新建 harness 并加入</h4>
            <form id="room-harness-form">
              <label>主机<select id="room-harness-host"></select></label>
              <label>Harness<select id="room-harness-agent"></select></label>
              <label>名称（可选）<input id="room-harness-name" maxlength="80" autocomplete="off"></label>
              <label>工作目录（可选）<input id="room-harness-path" autocomplete="off" spellcheck="false"></label>
              <label>绑定 Bot（可选）<select id="room-harness-bot"><option value="">不绑定</option></select></label>
              <button type="submit" id="room-harness-submit">新建并加入</button>
            </form>
            <p id="room-members-status" role="status"></p>
          </section>
          <section id="room-settings-section" aria-label="房间设置" hidden>
            <h3>房间设置</h3>
            <form id="room-settings-form">
              <label>名称<input id="room-settings-name" maxlength="80" autocomplete="off"></label>
              <label>主题<input id="room-settings-topic" maxlength="200" autocomplete="off"></label>
              <label class="room-check"><input type="checkbox" id="room-settings-mention-only">
                仅 @ 时唤醒成员（默认；无 @ 为静默记录）</label>
              <button type="submit" id="room-settings-submit">保存设置</button>
            </form>
            <div class="room-pause-setting">
              <span id="room-pause-state"></span>
              <button type="button" id="room-pause-toggle">暂停唤醒</button>
            </div>
            <div class="room-danger">
              <button type="button" id="room-delete">删除聊天室</button>
              <span id="room-delete-confirm" hidden>
                <span>删除后消息与成员关系一并移除，确定？</span>
                <button type="button" id="room-delete-yes">确认删除</button>
                <button type="button" id="room-delete-no">取消</button>
              </span>
            </div>
            <p id="room-settings-status" role="status"></p>
          </section>
        </aside>
      </div>
    </section>`;
  document.body.append(overlay);
  const messagesEl = el('room-messages'), chatStatus = el('room-chat-status');
  const side = el('room-side'), input = el('room-input');

  let open = null; // {id, room, members, messages, lastSeq, pending:Map, timer, detailAt, opener}
  let msgSignature = '', memberSignature = '', candidateSignature = '';

  function roomPath(suffix = '') {
    return '/api/rooms/' + encodeURIComponent(open.id) + suffix;
  }
  function memberNames() {
    return (open?.members || []).map(m => m.display_name || m.member_ref).filter(Boolean);
  }
  function roomPaused(room) {
    return !!(room?.agent_paused ?? room?.settings?.agent_paused);
  }
  // The human using this client is the owner unless the room
  // clearly belongs to someone else; owner-only actions
  // (pause/resume, delivery resolve, grants, @all) gate on it
  // and the server still has the final say.
  function humanIsOwner() {
    if (!open) return false;
    const ownerRef = open.room?.owner_ref;
    if (ownerRef && !['user', 'human', 'me', 'owner'].includes(String(ownerRef).toLowerCase()))
      return open.members.some(m => m.role === 'owner' &&
        ['user', 'human'].includes(String(m.kind || '').toLowerCase()));
    return true;
  }
  function memberLabel(ref) {
    const member = (open?.members || []).find(m => m.member_ref === ref);
    return member?.display_name || ref;
  }
  const DELIVERY_KIND = state => {
    const value = String(state || '').toLowerCase();
    if (['delivered', 'done', 'sent', 'acked', 'ok', 'success'].includes(value)) return 'delivered';
    if (['failed', 'error'].includes(value)) return 'failed';
    if (['uncertain', 'unknown'].includes(value)) return 'uncertain';
    if (['skipped', 'skip'].includes(value)) return 'skipped';
    return 'waiting';
  };
  function deliverySummary(message) {
    const rows = Array.isArray(message.deliveries) ? message.deliveries : [];
    if (!rows.length) return null;
    const counts = {delivered: 0, waiting: 0, failed: 0, uncertain: 0, skipped: 0};
    for (const row of rows) counts[DELIVERY_KIND(row?.state)] += 1;
    const parts = ['已投递 ' + counts.delivered + '/' + rows.length];
    if (counts.waiting) parts.push('等待 ' + counts.waiting);
    if (counts.uncertain) parts.push('不确定 ' + counts.uncertain);
    if (counts.failed) parts.push('失败 ' + counts.failed);
    if (counts.skipped) parts.push('已跳过 ' + counts.skipped);
    return {counts, label: parts.join(' · ')};
  }
  // Highlight @mentions of current members (and any names the server lists).
  function renderBody(body, mentions) {
    const names = [...new Set(['all', ...memberNames(),
      ...(mentions || []).map(m => typeof m === 'string' ? m : m?.display_name || m?.member_ref).filter(Boolean)])]
      .sort((a, b) => b.length - a.length);
    const fragment = document.createDocumentFragment();
    let rest = String(body ?? '');
    while (rest) {
      let hit = null, at = -1;
      for (const name of names) {
        const index = rest.indexOf('@' + name);
        if (index >= 0 && (at < 0 || index < at)) { hit = name; at = index; }
      }
      if (!hit) { fragment.append(document.createTextNode(rest)); break; }
      if (at) fragment.append(document.createTextNode(rest.slice(0, at)));
      fragment.append(element('mark', '@' + hit, 'room-mention'));
      rest = rest.slice(at + hit.length + 1);
    }
    return fragment;
  }
  function renderMessages(force = false) {
    if (!open) return;
    const signature = JSON.stringify(open.messages.map(m =>
      [m.seq, m.client_msg_id, m.sender_ref, m.body, m._state, m.mentions, m.reply_to, m.deliveries, humanIsOwner()]));
    if (!force && signature === msgSignature) return;
    msgSignature = signature;
    const nearBottom = messagesEl.scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight < 80;
    const old = new Map([...messagesEl.children].map(row => [row.dataset.key, row]));
    let next = messagesEl.firstElementChild;
    for (const message of open.messages) {
      const key = message.seq != null ? 'seq:' + message.seq : 'tmp:' + message.client_msg_id;
      let row = old.get(key);
      old.delete(key);
      if (!row) {
        row = element('article', null, 'room-message');
        row.dataset.key = key;
        const head = element('header');
        head.append(element('strong', null, 'room-sender'), element('time', null, 'room-when'));
        row.append(head, element('div', null, 'room-body'), element('div', null, 'room-message-note'));
      }
      const system = message.kind === 'system' || message.sender_ref === 'system';
      row.classList.toggle('system', system);
      row.classList.toggle('pending', message._state === 'pending');
      row.classList.toggle('failed', message._state === 'failed');
      row.querySelector('.room-sender').textContent =
        system ? '系统' : (message.sender_name || message.sender_ref || '成员');
      const when = row.querySelector('.room-when');
      when.textContent = message._state === 'pending' ? '发送中…'
        : message._state === 'failed' ? '发送失败' : timeLabel(message.created_at);
      if (message.created_at) when.title = new Date(stamp(message.created_at)).toLocaleString();
      const bodyEl = row.querySelector('.room-body');
      const bodyKey = JSON.stringify([message.body, message.mentions, memberNames()]);
      if (bodyEl.dataset.key !== bodyKey) {
        bodyEl.dataset.key = bodyKey;
        bodyEl.replaceChildren(renderBody(message.body, message.mentions));
      }
      const note = row.querySelector('.room-message-note');
      note.replaceChildren();
      if (message.reply_to != null)
        note.append(element('small', '回复 #' + message.reply_to));
      const delivery = deliverySummary(message);
      if (delivery)
        note.append(element('small', delivery.label, 'room-delivery-status'));
      if (humanIsOwner() && message.seq != null)
        for (const row2 of (Array.isArray(message.deliveries) ? message.deliveries : [])) {
          const kind = DELIVERY_KIND(row2?.state);
          if (kind !== 'uncertain' && kind !== 'failed') continue;
          const ref = row2.member_ref;
          note.append(element('small',
            memberLabel(ref) + (kind === 'uncertain' ? ' 投递不确定' : ' 投递失败')));
          note.append(button('重试投递', () => resolveDelivery(message, ref, 'retry'),
            '重试投递给 ' + memberLabel(ref), 'room-retry'));
          note.append(button('跳过', () => resolveDelivery(message, ref, 'skip'),
            '跳过投递给 ' + memberLabel(ref), 'room-retry'));
        }
      if (!system && message.seq != null)
        note.append(button('回复', () => setReply(message), null, 'room-retry'));
      if (message._state === 'failed') {
        note.append(button('重试发送', () => sendMessage(message), null, 'room-retry'));
      }
      if (row !== next) messagesEl.insertBefore(row, next);
      next = row.nextElementSibling;
    }
    for (const row of old.values()) row.remove();
    if (!open.messages.length)
      messagesEl.replaceChildren(element('p', '还没有消息，发第一条吧。', 'room-empty'));
    if (nearBottom || force) messagesEl.scrollTop = messagesEl.scrollHeight;
  }
  function mergeMessages(incoming) {
    let changed = false;
    for (const message of incoming || []) {
      if (message.seq != null && message.seq > open.lastSeq) open.lastSeq = message.seq;
      const tmpAt = message.client_msg_id
        ? open.messages.findIndex(m => m.seq == null && m.client_msg_id === message.client_msg_id) : -1;
      if (tmpAt >= 0) { open.messages[tmpAt] = message; changed = true; continue; }
      const knownAt = message.seq != null
        ? open.messages.findIndex(m => m.seq === message.seq) : -1;
      if (knownAt >= 0) {
        // Delivery states move after the message lands; a
        // re-fetched row replaces the rendered copy.
        if (JSON.stringify(open.messages[knownAt]) !== JSON.stringify(message)) {
          open.messages[knownAt] = message;
          changed = true;
        }
        continue;
      }
      open.messages.push(message);
      changed = true;
    }
    if (changed) open.messages.sort((a, b) => (a.seq ?? Infinity) - (b.seq ?? Infinity));
    return changed;
  }
  async function pullMessages(initial = false, refreshFrom = null) {
    if (!open || open.pulling) return;
    open.pulling = true;
    const room = open;
    try {
      const after = refreshFrom != null ? refreshFrom : room.lastSeq;
      const query = initial ? '?limit=100'
        : '?after_seq=' + encodeURIComponent(after) + '&limit=100';
      const data = await api(roomPath('/messages') + query);
      if (open !== room) return;
      if (typeof data.last_seq === 'number' && data.last_seq > room.lastSeq && !data.messages?.length)
        room.lastSeq = data.last_seq;
      if (mergeMessages(data.messages)) {
        renderMessages(initial && refreshFrom == null);
        if (!panel.hidden) loadRooms();
      } else if (initial) renderMessages(true);
      chatStatus.textContent = '';
    } catch (error) {
      if (open === room) chatStatus.textContent = '消息读取失败：' + error.message + '（将自动重试）';
    } finally { room.pulling = false; }
  }
  async function resolveDelivery(message, memberRef, action) {
    try {
      await api(roomPath('/deliveries/' + encodeURIComponent(message.seq) + '/' +
        encodeURIComponent(memberRef) + '/resolve'), {action});
      chatStatus.textContent = action === 'retry' ? '已请求重试投递' : '已跳过该投递';
      await pullMessages(false, Math.max(0, message.seq - 1));
    } catch (error) {
      chatStatus.textContent = '投递处理失败：' + error.message;
    }
  }
  let replyTarget = null;
  function setReply(message) {
    replyTarget = message;
    el('room-reply-text').textContent =
      '回复 ' + (message.sender_name || message.sender_ref || '成员') + '：' + message.body;
    el('room-reply-chip').hidden = false;
    input.focus({preventScroll: true});
  }
  el('room-reply-cancel').onclick = () => {
    replyTarget = null;
    el('room-reply-chip').hidden = true;
  };
  function renderMembers() {
    if (!open) return;
    el('room-member-count').textContent = '（' + open.members.length + '）';
    const signature = JSON.stringify([humanIsOwner(), open.members.map(m =>
      [m.member_ref, m.display_name, m.kind, m.role, m.state])]);
    if (signature !== memberSignature) {
      memberSignature = signature;
      const box = el('room-members');
      const old = new Map([...box.children].map(row => [row.dataset.ref, row]));
      let next = box.firstElementChild;
      for (const member of open.members) {
        let row = old.get(member.member_ref);
        old.delete(member.member_ref);
        if (!row) {
          row = element('div', null, 'room-member');
          row.dataset.ref = member.member_ref;
          const labels = element('span', null, 'room-member-labels');
          labels.append(element('strong'), element('small'));
          row.append(labels,
            button('签发 grant', () => issueGrant(row._member), null, 'room-member-grant'),
            button('移除', () => removeMember(row._member), null, 'room-member-remove'));
        }
        row._member = member;
        row.querySelector('strong').textContent = member.display_name || member.member_ref;
        row.querySelector('small').textContent =
          [member.kind, member.role, member.state, member.member_ref].filter(Boolean).join(' · ');
        const remove = row.querySelector('.room-member-remove');
        remove.setAttribute('aria-label', '移除成员 ' + (member.display_name || member.member_ref));
        remove.hidden = member.role === 'owner';
        const grant = row.querySelector('.room-member-grant');
        grant.setAttribute('aria-label', '为 ' + (member.display_name || member.member_ref) + ' 签发 grant');
        grant.hidden = !humanIsOwner() || member.role === 'owner' ||
          ['user', 'human'].includes(String(member.kind || '').toLowerCase());
        if (row !== next) box.insertBefore(row, next);
        next = row.nextElementSibling;
      }
      for (const row of old.values()) row.remove();
      if (!open.members.length) box.replaceChildren(element('p', '暂无成员', 'room-empty'));
      renderMessages(); // mention names may have changed
    }
    renderCandidates();
  }
  async function loadDetail() {
    if (!open) return;
    const room = open;
    const data = await api(roomPath());
    if (open !== room) return;
    if (data.room) {
      room.room = {...room.room, ...data.room};
      paintHead();
      paintSettings();
    }
    room.members = data.members || room.members;
    room.detailAt = Date.now();
    renderMembers();
    paintComposerHint();
  }
  function paintHead() {
    el('room-chat-title').textContent = open.room.name || '聊天室';
    el('room-paused-banner').hidden = !roomPaused(open.room);
    el('room-resume').hidden = !humanIsOwner();
    paintPauseSetting();
    const topic = el('room-chat-topic');
    topic.textContent = [open.room.topic, open.room.project_name].filter(Boolean).join(' · ');
    topic.hidden = !topic.textContent;
  }
  function paintSettings() {
    if (document.activeElement?.closest('#room-settings-form')) return;
    el('room-settings-name').value = open.room.name || '';
    el('room-settings-topic').value = open.room.topic || '';
    el('room-settings-mention-only').checked = open.room.settings?.mention_only ?? true;
  }
  function paintPauseSetting() {
    if (!open) return;
    const paused = roomPaused(open.room);
    el('room-pause-state').textContent = paused
      ? '成员唤醒已暂停' : '成员唤醒正常（默认仅 @ 唤醒）';
    el('room-pause-toggle').textContent = paused ? '恢复唤醒' : '暂停唤醒';
    el('room-pause-toggle').hidden = !humanIsOwner();
  }
  async function setPaused(paused) {
    if (!open) return;
    const room = open;
    try {
      const data = await api(roomPath('/pause'), {paused});
      if (open !== room) return;
      if (data.room) open.room = {...open.room, ...data.room};
      else open.room = {...open.room, agent_paused: paused};
      paintHead();
      chatStatus.textContent = paused ? '已暂停成员唤醒' : '已恢复成员唤醒';
      if (!panel.hidden) loadRooms();
    } catch (error) {
      chatStatus.textContent = (paused ? '暂停' : '恢复') + '失败：' + error.message;
    }
  }
  el('room-resume').onclick = () => setPaused(false);
  el('room-pause-toggle').onclick = () => setPaused(!roomPaused(open?.room));
  async function openRoom(room) {
    closeRoom(false);
    open = {id: room.id, room, members: [], messages: [], lastSeq: 0,
      timer: 0, detailAt: 0, pulling: false, opener: document.activeElement};
    msgSignature = memberSignature = candidateSignature = grantSignature = '';
    clearGrantToken();
    replyTarget = null;
    el('room-reply-chip').hidden = true;
    messagesEl.replaceChildren(element('p', '正在读取消息…', 'room-empty'));
    chatStatus.textContent = '';
    el('room-members').replaceChildren();
    el('room-candidates').replaceChildren();
    el('room-candidate-search').value = '';
    setSide(null);
    paintHead();
    paintSettings();
    overlay.hidden = false;
    document.body.classList.add('room-open');
    renderList();
    try { await loadDetail(); } catch (error) { chatStatus.textContent = error.message; }
    await pullMessages(true);
    paintComposerHint();
    input.focus({preventScroll: true});
    open.timer = setInterval(() => {
      if (!open || document.hidden) return;
      // Delivery states settle after the message lands, so
      // while any row is non-terminal re-read from just
      // before the oldest such row instead of the tail.
      const unsettled = open.messages
        .filter(m => m.seq != null && (m.deliveries || []).some(d =>
          ['waiting', 'uncertain', 'failed'].includes(DELIVERY_KIND(d?.state))))
        .map(m => m.seq);
      pullMessages(false, unsettled.length ? Math.max(0, Math.min(...unsettled) - 1) : null);
      if (Date.now() - open.detailAt > DETAIL_POLL_MS)
        loadDetail().catch(() => {});
    }, MSG_POLL_MS);
  }
  function closeRoom(restoreFocus = true) {
    if (!open) return;
    clearInterval(open.timer);
    clearGrantToken();
    const opener = open.opener;
    open = null;
    overlay.hidden = true;
    document.body.classList.remove('room-open');
    listSignature = '';
    renderList();
    if (restoreFocus && opener?.isConnected) opener.focus({preventScroll: true});
  }
  el('room-chat-close').onclick = () => closeRoom();
  overlay.addEventListener('keydown', event => {
    if (event.key === 'Escape') { event.stopPropagation(); closeRoom(); }
    if (event.key === 'Tab') {
      const focusable = [...overlay.querySelectorAll(
        'button:not([disabled]),input,select,textarea,[tabindex]')]
        .filter(item => item.offsetParent !== null);
      if (!focusable.length) return;
      const first = focusable[0], last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault(); last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault(); first.focus();
      }
    }
  });
  overlay.addEventListener('pointerdown', event => {
    if (event.target === overlay) closeRoom();
  });

  // Composer: Enter sends (IME-safe), Shift+Enter breaks the line. The
  // client_msg_id is minted once per draft so a retry stays idempotent.
  function mentionsIn(text) {
    const found = [];
    if (/(^|\s)@all(?=$|[\s，。！？、；：,.!?;:])/.test(text)) found.push('all');
    for (const member of open.members) {
      const name = member.display_name;
      if (name && text.includes('@' + name)) found.push(member.member_ref);
      else if (member.member_ref && text.includes('@' + member.member_ref))
        found.push(member.member_ref);
    }
    return found;
  }
  async function sendMessage(retry) {
    if (!open) return;
    const text = retry ? retry.body : input.value.trim();
    if (!text) return;
    const message = retry || {seq: null, room_id: open.id, sender_ref: 'me',
      sender_name: '我', kind: 'user', body: text, mentions: mentionsIn(text),
      reply_to: replyTarget?.seq ?? null, created_at: Date.now(), client_msg_id: newId()};
    message._state = 'pending';
    if (!retry) { open.messages.push(message); input.value = ''; }
    renderMessages(true);
    paintComposerHint();
    const room = open;
    try {
      const data = await api(roomPath('/messages'), {text: message.body,
        ...(message.mentions?.length ? {mentions: message.mentions} : {}),
        ...(message.reply_to != null ? {reply_to: message.reply_to} : {}),
        client_msg_id: message.client_msg_id});
      if (!retry) { replyTarget = null; el('room-reply-chip').hidden = true; }
      if (open !== room) return;
      if (data.message) mergeMessages([data.message]);
      else message._state = undefined;
      renderMessages(true);
      pullMessages();
      if (!panel.hidden) loadRooms();
    } catch (error) {
      if (open !== room) return;
      message._state = 'failed';
      chatStatus.textContent = '发送失败：' + error.message;
      renderMessages();
    }
  }
  el('room-composer').onsubmit = event => { event.preventDefault(); sendMessage(); };
  input.addEventListener('keydown', event => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
      event.preventDefault();
      sendMessage();
    }
  });

  function paintComposerHint() {
    const hint = el('room-composer-hint');
    if (!open) { hint.textContent = ''; return; }
    const mentions = mentionsIn(input.value);
    if (open.room.settings?.mention_only === false && !mentions.length)
      hint.textContent = '本房间已关闭「仅 @ 唤醒」：每条消息都会唤醒全体成员。';
    else if (!mentions.length)
      hint.textContent = '@成员唤醒，无 @ 为静默记录（note，不唤醒任何成员）。';
    else
      hint.textContent = '将唤醒：' + mentions.map(ref =>
        ref === 'all' ? '@all 全体成员' : '@' + memberLabel(ref)).join('、');
    renderMentionCandidates();
  }
  function renderMentionCandidates() {
    const box = el('room-mention-candidates');
    const match = /(^|\s)@([^\s@]*)$/.exec(input.value.slice(0, input.selectionStart ?? input.value.length));
    if (!open || !match) { box.hidden = true; box.replaceChildren(); return; }
    const query = match[2].toLowerCase();
    const rows = [
      ...(humanIsOwner() ? [{label: '@all', insert: '@all', sub: '唤醒全体成员'}] : []),
      ...open.members
        .filter(m => !['user', 'human'].includes(String(m.kind || '').toLowerCase()))
        .map(m => ({label: '@' + (m.display_name || m.member_ref),
                    insert: '@' + (m.display_name || m.member_ref),
                    sub: m.member_ref})),
    ].filter(row => row.label.toLowerCase().includes(query)).slice(0, 8);
    box.replaceChildren(...rows.map(row => {
      const item = button('', () => {
        const at = input.selectionStart ?? input.value.length;
        const before = input.value.slice(0, at).replace(/@[^\s@]*$/, row.insert + ' ');
        input.value = before + input.value.slice(at);
        input.focus({preventScroll: true});
        paintComposerHint();
      }, '提及 ' + row.label, 'room-mention-candidate');
      item.append(element('strong', row.label), element('small', row.sub));
      return item;
    }));
    box.hidden = !rows.length;
  }
  input.addEventListener('input', paintComposerHint);
  input.addEventListener('focus', paintComposerHint);

  // Side column: members / settings, one at a time.
  function setSide(which) {
    const showMembers = which === 'members', showSettings = which === 'settings';
    side.hidden = !(showMembers || showSettings);
    el('room-members-section').hidden = !showMembers;
    el('room-settings-section').hidden = !showSettings;
    el('room-members-toggle').setAttribute('aria-expanded', String(showMembers));
    el('room-settings-toggle').setAttribute('aria-expanded', String(showSettings));
    side.dataset.view = which || '';
    if (showMembers) { renderCandidates(); loadGrants(); syncHarnessHosts(); }
    if (showSettings) { paintSettings(); paintPauseSetting(); }
  }
  el('room-members-toggle').onclick = () =>
    setSide(side.dataset.view === 'members' ? null : 'members');
  el('room-settings-toggle').onclick = () =>
    setSide(side.dataset.view === 'settings' ? null : 'settings');

  // Member candidates (Phase 1): live harness panes only,
  // Bot chats included — they are panes, so their target is
  // the pane id. External bots and muse/dsh chats
  // (chat_sessions) are deferred server-side and never listed.
  function candidates() {
    const rows = [], seen = new Set();
    for (const host of window.TmuxSidebar?.hosts || []) {
      if (host.kind === 'chat' || String(host.id).startsWith('muse') ||
          String(host.id).startsWith('workbuddy-account:') || host.id === 'dsh-gateway')
        continue;
      for (const pane of host.panes || []) {
        // The console merges muse/dsh/workbuddy chats into
        // panes; their ids are not live harness pane ids.
        if (!pane.id || seen.has(pane.id) ||
            /^(muse|dsh|workbuddy):/.test(String(pane.id))) continue;
        seen.add(pane.id);
        const name = pane.custom_name || pane.title || pane.window_name || pane.id;
        const sub = [host.name || host.id,
          pane.number ? '#' + pane.number : '',
          pane.bot_chat ? 'Bot Chat' : pane.provider || pane.command || '']
          .filter(Boolean).join(' · ');
        rows.push({target: pane.id, name, sub,
          hay: [name, sub, pane.id, pane.session, pane.target, pane.bot_chat]
            .filter(Boolean).join(' ').toLowerCase()});
      }
    }
    return rows;
  }
  function renderCandidates() {
    if (!open || side.hidden || side.dataset.view !== 'members') return;
    const memberRefs = new Set(open.members.map(m => m.member_ref));
    const query = el('room-candidate-search').value.trim();
    const terms = window.TmuxSearch?.tokens(query) || (query ? [query.toLowerCase()] : []);
    const rows = candidates()
      .filter(row => !memberRefs.has(row.target))
      .filter(row => terms.every(term =>
        window.TmuxSearch ? window.TmuxSearch.matches(row.hay, term) : row.hay.includes(term)))
      .slice(0, 40);
    const signature = JSON.stringify([query, rows.map(r => r.target), [...memberRefs]]);
    if (signature === candidateSignature) return;
    candidateSignature = signature;
    const box = el('room-candidates');
    box.replaceChildren(...rows.map(row => {
      const item = button('', () => addMember(row), '添加 ' + row.name + ' 到聊天室', 'room-candidate');
      const labels = element('span', null, 'room-member-labels');
      labels.append(element('strong', row.name), element('small', row.sub));
      item.append(labels, element('span', '添加', 'room-candidate-add'));
      return item;
    }));
    if (!rows.length)
      box.append(element('p', query ? '没有匹配的窗格或 Bot Chat' : '暂无可添加的窗格或 Bot Chat', 'room-empty'));
  }
  el('room-candidate-search').addEventListener('input', renderCandidates);
  window.addEventListener('tmuxweb:sidebar-hosts', () => {
    candidateSignature = '';
    renderCandidates();
    if (!side.hidden && side.dataset.view === 'members') syncHarnessHosts();
  });
  async function addMember(row) {
    const note = el('room-members-status');
    note.textContent = '正在添加 ' + row.name + '…';
    try {
      await api(roomPath('/members'), {target: row.target});
      await loadDetail();
      note.textContent = '已添加 ' + row.name;
      pullMessages();
    } catch (error) { note.textContent = '添加失败：' + error.message; }
  }
  async function removeMember(member) {
    if (!member) return;
    const note = el('room-members-status');
    note.textContent = '正在移除 ' + (member.display_name || member.member_ref) + '…';
    try {
      await api(roomPath('/members/remove'), {target: member.member_ref});
      await loadDetail();
      note.textContent = '已移除 ' + (member.display_name || member.member_ref);
      pullMessages();
    } catch (error) { note.textContent = '移除失败：' + error.message; }
  }

  // Grants (owner only): issue per member, list, revoke.
  // The token is shown once in the members column and
  // cleared on close — never stored, never sent to chat.
  let grants = [], grantSignature = '', grantsError = '';
  function clearGrantToken() {
    el('room-grant-token-value').textContent = '';
    el('room-grant-token').hidden = true;
  }
  function renderGrants() {
    const box = el('room-grants');
    const signature = JSON.stringify([grants, grantsError, humanIsOwner()]);
    if (signature === grantSignature) return;
    grantSignature = signature;
    box.replaceChildren();
    if (!humanIsOwner()) {
      box.append(element('p', '只有房间 owner 可以管理 grant。', 'room-empty'));
      return;
    }
    if (grantsError)
      box.append(element('p', 'Grant 列表读取失败：' + grantsError, 'room-empty'));
    for (const grant of grants) {
      const row = element('div', null, 'room-grant');
      const labels = element('span', null, 'room-member-labels');
      labels.append(element('strong', memberLabel(grant.member_ref || '') || '成员'),
        element('small', [grant.id || grant.grant_id, grant.state,
          grant.created_at ? timeLabel(grant.created_at) : '']
          .filter(Boolean).join(' · ')));
      row.append(labels, button('吊销', () => revokeGrant(grant),
        '吊销 grant ' + (grant.id || grant.grant_id || ''), 'room-member-remove'));
      box.append(row);
    }
    if (!grants.length && !grantsError)
      box.append(element('p', '暂无 grant，在成员行点「签发 grant」。', 'room-empty'));
  }
  async function loadGrants() {
    if (!open || !humanIsOwner()) { renderGrants(); return; }
    const room = open;
    try {
      const data = await api(roomPath('/grants'));
      if (open !== room) return;
      grants = data.grants || (Array.isArray(data) ? data : []);
      grantsError = '';
    } catch (error) {
      if (open !== room) return;
      grants = [];
      grantsError = error.message;
    }
    renderGrants();
  }
  async function issueGrant(member) {
    if (!member) return;
    const note = el('room-members-status');
    note.textContent = '正在为 ' + (member.display_name || member.member_ref) + ' 签发 grant…';
    try {
      const data = await api(roomPath('/grants'), {member_ref: member.member_ref});
      const token = data.token || data.grant?.token || '';
      if (token) {
        el('room-grant-token-value').textContent = token;
        el('room-grant-token').hidden = false;
        note.textContent = 'grant 已签发：复制 token 配置到该成员 harness 的 ' +
          'TMUXWEB_ROOM_GRANT 并重连 MCP，不要粘进聊天；关闭后不再显示。';
      } else {
        note.textContent = 'grant 已签发，但响应里没有 token，请看 grant 列表。';
      }
      await loadGrants();
    } catch (error) { note.textContent = '签发 grant 失败：' + error.message; }
  }
  async function revokeGrant(grant) {
    const id = grant.id || grant.grant_id;
    if (!id) return;
    const note = el('room-members-status');
    try {
      await api(roomPath('/grants/' + encodeURIComponent(id)), undefined, 'DELETE');
      note.textContent = 'grant 已吊销';
      await loadGrants();
    } catch (error) { note.textContent = '吊销 grant 失败：' + error.message; }
  }
  el('room-grant-close').onclick = clearGrantToken;
  el('room-grant-copy').onclick = async () => {
    const token = el('room-grant-token-value').textContent;
    const note = el('room-members-status');
    try {
      await navigator.clipboard.writeText(token);
      note.textContent = 'token 已复制，配置到 TMUXWEB_ROOM_GRANT 后重连 MCP。';
    } catch {
      const range = document.createRange();
      range.selectNodeContents(el('room-grant-token-value'));
      const selection = getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      note.textContent = '复制失败，已选中 token，请手动复制。';
    }
  };

  // New harness: agent choices come from the host catalog (the same
  // /api/hosts/<host>/agents the session dialog uses), never typed by hand.
  const agentCache = new Map();
  function syncHarnessHosts() {
    const picker = el('room-harness-host');
    const hosts = (window.TmuxSidebar?.hosts || [])
      .filter(host => !String(host.id).includes(':'));
    const rows = hosts.length ? hosts : [{id: 'localhost', name: '本机'}];
    const signature = rows.map(h => h.id).join(',');
    if (picker.dataset.signature !== signature) {
      const selected = picker.value;
      picker.replaceChildren(...rows.map(h => new Option(h.name || h.id, h.id)));
      picker.dataset.signature = signature;
      if (rows.some(h => h.id === selected)) picker.value = selected;
      loadAgents();
    }
  }
  async function loadAgents() {
    const host = el('room-harness-host').value || 'localhost';
    const agentPicker = el('room-harness-agent'), botPicker = el('room-harness-bot');
    if (!agentCache.has(host)) {
      agentPicker.replaceChildren(new Option('正在读取 harness…', ''));
      agentPicker.disabled = true;
      try { agentCache.set(host, await api('/api/hosts/' + encodeURIComponent(host) + '/agents')); }
      catch (error) {
        agentCache.set(host, {agents: [], bots: [], error: error.message});
      }
    }
    if ((el('room-harness-host').value || 'localhost') !== host) return;
    const data = agentCache.get(host);
    const agents = data.agents || [];
    agentPicker.replaceChildren(...(agents.length
      ? agents.map(a => new Option(a.label || a.name, a.name))
      : [new Option(data.error || '这台主机没检测到 harness', '')]));
    agentPicker.disabled = !agents.length;
    el('room-harness-submit').disabled = !agents.length;
    botPicker.replaceChildren(new Option('不绑定', ''),
      ...(data.bots || []).map(bot => new Option(bot.name + ' · ' + bot.agent, bot.name)));
  }
  el('room-harness-host').onchange = loadAgents;
  el('room-harness-form').onsubmit = async event => {
    event.preventDefault();
    const agent = el('room-harness-agent').value;
    if (!agent) return;
    const submit = el('room-harness-submit'), note = el('room-members-status');
    submit.disabled = true;
    note.textContent = '正在新建 harness…';
    try {
      const name = el('room-harness-name').value.trim();
      const path = el('room-harness-path').value.trim();
      const botName = el('room-harness-bot').value;
      await api(roomPath('/create-harness'), {agent,
        host: el('room-harness-host').value || 'localhost',
        ...(name ? {name} : {}), ...(path ? {path} : {}),
        ...(botName ? {bot_name: botName} : {})});
      el('room-harness-name').value = el('room-harness-path').value = '';
      await loadDetail();
      note.textContent = 'harness 已新建并加入聊天室';
      pullMessages();
    } catch (error) { note.textContent = '新建失败：' + error.message; }
    finally { submit.disabled = !el('room-harness-agent').value; }
  };

  // Settings: rename / topic / mention_only, delete behind a confirm step.
  el('room-settings-form').onsubmit = async event => {
    event.preventDefault();
    const submit = el('room-settings-submit'), note = el('room-settings-status');
    submit.disabled = true;
    try {
      const settings = {...(open.room.settings || {}),
        mention_only: el('room-settings-mention-only').checked};
      const data = await api(roomPath(), {
        name: el('room-settings-name').value.trim(),
        topic: el('room-settings-topic').value.trim(),
        settings}, 'PATCH');
      if (data.room) open.room = {...open.room, ...data.room};
      else open.room = {...open.room, name: el('room-settings-name').value.trim(),
        topic: el('room-settings-topic').value.trim(), settings};
      paintHead();
      note.textContent = '设置已保存';
      if (!panel.hidden) loadRooms();
    } catch (error) { note.textContent = '保存失败：' + error.message; }
    finally { submit.disabled = false; }
  };
  el('room-delete').onclick = () => {
    el('room-delete').hidden = true;
    el('room-delete-confirm').hidden = false;
    el('room-delete-yes').focus();
  };
  el('room-delete-no').onclick = () => {
    el('room-delete-confirm').hidden = true;
    el('room-delete').hidden = false;
  };
  el('room-delete-yes').onclick = async () => {
    const note = el('room-settings-status');
    el('room-delete-yes').disabled = true;
    try {
      await api(roomPath(), undefined, 'DELETE');
      closeRoom(false);
      if (!panel.hidden) loadRooms();
      status.textContent = '聊天室已删除';
    } catch (error) {
      note.textContent = '删除失败：' + error.message;
      el('room-delete-yes').disabled = false;
    }
  };

  document.addEventListener('visibilitychange', () => {
    if (document.hidden) return;
    if (open) pullMessages();
    else if (!panel.hidden) loadRooms();
  });
  window.TmuxRooms = {show, hide, open: openRoom, refresh: loadRooms};
  try {
    if (sessionStorage.getItem(VIEW_KEY) === '1' && el('bot-panel').hidden) show();
  } catch {}
})();
