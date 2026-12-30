// Chat rooms, shared by Chat, Home and Grid: the room list lives in the
// sidebar (Host|Project|Bot|聊天室|Recent|Inbox) and a room opens as an
// overlay chat surface, so all three pages behave the same. Phase 1
// members are live harness panes only (Bot chats included; external bots
// and muse/dsh chats are deferred server-side). Waking is explicit by
// default: a message without @mentions is a silent note, @member wakes
// that member and @all (owner/coordinator) wakes everyone; mention-only
// wake is server-enforced and has no client switch. Polling is scoped
// to what is on screen: the list refreshes only while its view is open,
// and messages start from a bounded latest page, then advance a
// contiguous cursor (after_seq) with delivery refresh by seqs, only
// while a room is open. Drafts/replies/grants/timers are scoped to the
// room instance and stale async completions are ignored. Renders are
// signature-guarded, rows are reused, and rendering is capped at 500
// messages / 12k DOM nodes, like the Bot/Recent panels.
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
            <div id="room-grant-ops" hidden>
              <p id="room-grant-ops-title"></p>
              <div id="room-grant-ops-list"></div>
              <button type="button" id="room-grant-issue">确认签发</button>
              <button type="button" id="room-grant-cancel">取消</button>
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
              <label>角色<select id="room-harness-role">
                <option value="member">member</option>
                <option value="coordinator">coordinator</option>
                <option value="observer">observer</option></select></label>
              <button type="submit" id="room-harness-submit">新建并加入</button>
            </form>
            <p id="room-members-status" role="status"></p>
          </section>
          <section id="room-settings-section" aria-label="房间设置" hidden>
            <h3>房间设置</h3>
            <form id="room-settings-form">
              <label>名称<input id="room-settings-name" maxlength="80" autocomplete="off"></label>
              <label>主题<input id="room-settings-topic" maxlength="200" autocomplete="off"></label>
              <p class="room-grant-note">唤醒规则：仅 @ 时唤醒成员，无 @ 为静默记录（服务端强制，不可关闭）。</p>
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

  let open = null; // room instance: {id, room, members, messages, cursor,
  // lastSeq, hasMoreBefore, nextBefore, reply, grants, grantsError,
  // grantTarget, harnessIntent, timer, detailAt, opener, pulling}
  let msgSignature = '', memberSignature = '', candidateSignature = '';
  const drafts = new Map(); // room id -> unsent composer text

  function roomPath(suffix = '', room = open) {
    return '/api/rooms/' + encodeURIComponent(room.id) + suffix;
  }
  function saveDraft() {
    if (!open) return;
    if (input.value) drafts.set(open.id, input.value);
    else drafts.delete(open.id);
  }
  function memberNames() {
    return (open?.members || []).map(m => m.display_name || m.member_ref).filter(Boolean);
  }
  function roomPaused(room) {
    return !!(room?.agent_paused ?? room?.settings?.agent_paused);
  }
  // Owner controls come from server capabilities, never from guessing
  // owner_ref: in an agent-created room the human is still the room
  // owner for pause/grants/roles.  The fallback only covers payloads
  // from older servers without capabilities.
  function capabilities(room = open) {
    const caps = room?.room?.capabilities;
    if (caps) return caps;
    return {human_owner: true, can_pause: true, can_issue_grants: true,
      can_revoke_grants: true, can_set_roles: true,
      can_create_harness: true, can_invite: true,
      mention_only_enforced: true,
      grant_ops: ['create_harness', 'create_room', 'invite', 'join',
        'leave', 'read', 'remove', 'resolve', 'send'],
      roles: ['coordinator', 'member', 'observer']};
  }
  function humanIsOwner(room = open) {
    return !!room && capabilities(room).human_owner !== false;
  }
  function memberLabel(ref) {
    const member = (open?.members || []).find(m => m.member_ref === ref);
    return member?.display_name || ref;
  }
  const DELIVERY_KIND = state => {
    const value = String(state || '').toLowerCase();
    // submitted = pasted and submitted to the harness; it is not an
    // acknowledgement and must not render as waiting.
    if (value === 'submitted') return 'submitted';
    if (['delivered', 'done', 'sent', 'acked', 'ok', 'success'].includes(value)) return 'delivered';
    if (['failed', 'error'].includes(value)) return 'failed';
    if (['uncertain', 'unknown'].includes(value)) return 'uncertain';
    if (['skipped', 'skip'].includes(value)) return 'skipped';
    return 'waiting';
  };
  function deliverySummary(message) {
    const rows = Array.isArray(message.deliveries) ? message.deliveries : [];
    if (!rows.length) return null;
    const counts = {submitted: 0, delivered: 0, waiting: 0, failed: 0, uncertain: 0, skipped: 0};
    for (const row of rows) counts[DELIVERY_KIND(row?.state)] += 1;
    const parts = [];
    if (counts.submitted) parts.push('已提交 ' + counts.submitted + '/' + rows.length);
    if (counts.delivered || !counts.submitted)
      parts.push('已投递 ' + counts.delivered + '/' + rows.length);
    if (counts.waiting) parts.push('等待 ' + counts.waiting);
    if (counts.uncertain) parts.push('不确定 ' + counts.uncertain);
    if (counts.failed) parts.push('失败 ' + counts.failed);
    if (counts.skipped) parts.push('已跳过 ' + counts.skipped);
    return {counts, label: parts.join(' · ')};
  }
  // Exact mention tokens: @%40 must not wake %4.  A hit needs a
  // non-token char before '@' (or start) and a non-continuation char
  // after the full token (or end); longest token wins, hits never
  // overlap.  Used for both wake decisions and highlighting.
  const MENTION_CONT = /[A-Za-z0-9_%#-]/;
  function mentionHits(text, candidates) {
    const value = String(text ?? '');
    const sorted = [...candidates].filter(c => c.token)
      .sort((a, b) => b.token.length - a.token.length);
    const hits = [];
    for (let at = 0; at < value.length; at++) {
      if (value[at] !== '@') continue;
      if (at > 0 && /[A-Za-z0-9_@%#-]/.test(value[at - 1])) continue;
      for (const candidate of sorted) {
        if (!value.startsWith(candidate.token, at + 1)) continue;
        const after = value[at + 1 + candidate.token.length];
        if (after !== undefined && MENTION_CONT.test(after)) continue;
        hits.push({at, token: candidate.token, ref: candidate.ref});
        at += candidate.token.length;
        break;
      }
    }
    return hits;
  }
  function mentionCandidates(room = open) {
    const candidates = [{token: 'all', ref: 'all'}];
    for (const member of room?.members || []) {
      if (member.display_name)
        candidates.push({token: member.display_name, ref: member.member_ref});
      if (member.member_ref)
        candidates.push({token: member.member_ref, ref: member.member_ref});
    }
    return candidates;
  }
  // Highlight exact @mentions of current members (and names the server lists).
  function renderBody(body, mentions) {
    const candidates = mentionCandidates();
    for (const mention of mentions || []) {
      const label = typeof mention === 'string' ? null
        : mention?.display_name || mention?.member_ref;
      if (label) candidates.push({token: label, ref: label});
      if (typeof mention === 'string')
        candidates.push({token: mention, ref: mention});
    }
    const value = String(body ?? '');
    const fragment = document.createDocumentFragment();
    let rest = 0;
    for (const hit of mentionHits(value, candidates)) {
      if (hit.at > rest)
        fragment.append(document.createTextNode(value.slice(rest, hit.at)));
      fragment.append(element('mark', '@' + hit.token, 'room-mention'));
      rest = hit.at + hit.token.length + 1;
    }
    if (rest < value.length)
      fragment.append(document.createTextNode(value.slice(rest)));
    if (!value) fragment.append(document.createTextNode(''));
    return fragment;
  }
  function renderMessages(force = false) {
    if (!open) return;
    const signature = JSON.stringify(open.messages.map(m =>
      [m.seq, m.client_msg_id, m.sender_ref, m.body, m._state, m.mentions, m.reply_to, m.deliveries, humanIsOwner()]));
    if (!force && signature === msgSignature) return;
    msgSignature = signature;
    const nearBottom = messagesEl.scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight < 80;
    // Cap rendering at 500 messages and 12k DOM nodes: keep the newest
    // window that fits (pending/failed own rows are newest, so kept).
    const renderable = [];
    let nodeBudget = 11500;
    for (let i = open.messages.length - 1; i >= 0 && renderable.length < 500; i--) {
      const message = open.messages[i];
      const marks = mentionHits(message.body, mentionCandidates()).length;
      const actions = (message.deliveries || []).filter(d =>
        ['uncertain', 'failed'].includes(DELIVERY_KIND(d?.state))).length * 3;
      const estimate = 10 + marks + actions;
      if (renderable.length && estimate > nodeBudget) break;
      nodeBudget -= estimate;
      renderable.unshift(message);
    }
    const old = new Map([...messagesEl.children].map(row => [row.dataset.key, row]));
    let next = messagesEl.firstElementChild;
    for (const message of renderable) {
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
  const MAX_MESSAGES = 500;
  function mergeMessages(room, incoming) {
    let changed = false;
    for (const message of incoming || []) {
      const tmpAt = message.client_msg_id
        ? room.messages.findIndex(m => m.seq == null && m.client_msg_id === message.client_msg_id) : -1;
      if (tmpAt >= 0) { room.messages[tmpAt] = message; changed = true; continue; }
      const knownAt = message.seq != null
        ? room.messages.findIndex(m => m.seq === message.seq) : -1;
      if (knownAt >= 0) {
        // Delivery states move after the message lands; a
        // re-fetched row replaces the rendered copy.
        if (JSON.stringify(room.messages[knownAt]) !== JSON.stringify(message)) {
          room.messages[knownAt] = message;
          changed = true;
        }
        continue;
      }
      room.messages.push(message);
      changed = true;
    }
    if (changed) {
      room.messages.sort((a, b) => (a.seq ?? Infinity) - (b.seq ?? Infinity));
      // Keep the newest 500 server rows plus own pending/failed rows.
      const serverRows = room.messages.filter(m => m.seq != null);
      if (serverRows.length > MAX_MESSAGES) {
        const drop = new Set(serverRows.slice(0, serverRows.length - MAX_MESSAGES)
          .map(m => m.seq));
        room.messages = room.messages.filter(m => m.seq == null || !drop.has(m.seq));
        room.hasMoreBefore = true;
      }
    }
    return changed;
  }
  // The read cursor only advances across contiguous seqs; a POST
  // response or a delivery-refresh row can never jump it over a gap.
  function advanceCursor(room) {
    const known = new Set(room.messages.map(m => m.seq).filter(seq => seq != null));
    while (known.has(room.cursor + 1)) room.cursor += 1;
  }
  function unsettledSeqs(room) {
    return room.messages
      .filter(m => m.seq != null && (m.deliveries || []).some(d =>
        ['waiting', 'uncertain', 'failed'].includes(DELIVERY_KIND(d?.state))))
      .map(m => m.seq);
  }
  async function pullMessages(initial = false) {
    if (!open || open.pulling) return;
    const room = open;
    room.pulling = true;
    try {
      let changed = false;
      if (initial) {
        // Bounded latest page, never a walk from seq 0.
        const data = await api(roomPath('/messages', room) + '?latest=1&limit=100');
        if (open !== room) return;
        changed = mergeMessages(room, data.messages) || changed;
        if (typeof data.last_seq === 'number') room.lastSeq = data.last_seq;
        room.hasMoreBefore = !!data.has_more;
        room.nextBefore = data.next_before ?? null;
        const rows = data.messages || [];
        room.cursor = rows.length && rows[rows.length - 1].seq === room.lastSeq
          ? room.lastSeq : 0;
        advanceCursor(room);
      } else {
        // Tail: advance the contiguous cursor page by page until the
        // server says there is no more (concurrent senders included).
        for (let page = 0; page < 20; page++) {
          const before = room.cursor;
          const data = await api(roomPath('/messages', room) +
            '?after_seq=' + encodeURIComponent(room.cursor) + '&limit=100');
          if (open !== room) return;
          changed = mergeMessages(room, data.messages) || changed;
          if (typeof data.last_seq === 'number')
            room.lastSeq = Math.max(room.lastSeq, data.last_seq);
          advanceCursor(room);
          if (!data.has_more || !(data.messages || []).length) break;
          if (room.cursor === before) break; // gap the server cannot fill
        }
        // Delivery refresh is independent of the cursor: re-read the
        // unsettled rows (old failed/uncertain included) by seq.
        const seqs = unsettledSeqs(room);
        for (let at = 0; at < seqs.length; at += 100) {
          const chunk = seqs.slice(at, at + 100);
          const data = await api(roomPath('/messages', room) +
            '?seqs=' + chunk.join(','));
          if (open !== room) return;
          changed = mergeMessages(room, data.messages) || changed;
        }
      }
      if (changed) {
        renderMessages(initial);
        if (!panel.hidden) loadRooms();
      } else if (initial) renderMessages(true);
      chatStatus.textContent = '';
    } catch (error) {
      if (open === room) chatStatus.textContent = '消息读取失败：' + error.message + '（将自动重试）';
    } finally { room.pulling = false; }
  }
  async function resolveDelivery(message, memberRef, action) {
    const room = open;
    if (!room) return;
    try {
      await api(roomPath('/deliveries/' + encodeURIComponent(message.seq) + '/' +
        encodeURIComponent(memberRef) + '/resolve', room), {action});
      if (open !== room) return;
      chatStatus.textContent = action === 'retry' ? '已请求重试投递' : '已跳过该投递';
      await pullMessages();
    } catch (error) {
      if (open === room) chatStatus.textContent = '投递处理失败：' + error.message;
    }
  }
  function paintReply() {
    const target = open?.reply;
    el('room-reply-chip').hidden = !target;
    if (target) el('room-reply-text').textContent =
      '回复 ' + (target.sender_name || target.sender_ref || '成员') + '：' + target.body;
  }
  function setReply(message) {
    if (!open) return;
    open.reply = message;
    paintReply();
    input.focus({preventScroll: true});
  }
  el('room-reply-cancel').onclick = () => {
    if (open) open.reply = null;
    paintReply();
  };
  function renderMembers() {
    if (!open) return;
    el('room-member-count').textContent = '（' + open.members.length + '）';
    const signature = JSON.stringify([capabilities(), open.members.map(m =>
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
          const role = element('select', null, 'room-member-role');
          for (const value of ['coordinator', 'member', 'observer'])
            role.append(new Option(value, value));
          role.onchange = () => setMemberRole(row._member, role.value);
          row.append(labels, role,
            button('签发 grant', () => selectGrantTarget(row._member), null, 'room-member-grant'),
            button('移除', () => removeMember(row._member), null, 'room-member-remove'));
        }
        row._member = member;
        row.querySelector('strong').textContent = member.display_name || member.member_ref;
        row.querySelector('small').textContent =
          [member.kind, member.role, member.state, member.member_ref].filter(Boolean).join(' · ');
        const caps = capabilities();
        const isHuman = ['user', 'human'].includes(
          String(member.kind || '').toLowerCase()) ||
          member.member_ref === 'human:owner';
        const remove = row.querySelector('.room-member-remove');
        remove.setAttribute('aria-label', '移除成员 ' + (member.display_name || member.member_ref));
        remove.hidden = member.role === 'owner' || isHuman || !caps.can_invite;
        const grant = row.querySelector('.room-member-grant');
        grant.setAttribute('aria-label', '为 ' + (member.display_name || member.member_ref) + ' 签发 grant');
        // The creator/owner pane in an agent-created room must be
        // grantable by the human owner.
        grant.hidden = !caps.can_issue_grants || isHuman;
        const role = row.querySelector('.room-member-role');
        role.setAttribute('aria-label',
          '设置 ' + (member.display_name || member.member_ref) + ' 的角色');
        role.hidden = !caps.can_set_roles || isHuman || member.role === 'owner';
        if (!role.hidden) role.value = member.role || 'member';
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
    el('room-send').disabled = false;
    renderMembers();
    paintComposerHint();
  }
  function paintHead() {
    el('room-chat-title').textContent = open.room.name || '聊天室';
    el('room-paused-banner').hidden = !roomPaused(open.room);
    el('room-resume').hidden = !capabilities().can_pause;
    paintPauseSetting();
    const topic = el('room-chat-topic');
    topic.textContent = [open.room.topic, open.room.project_name].filter(Boolean).join(' · ');
    topic.hidden = !topic.textContent;
  }
  function paintSettings() {
    if (document.activeElement?.closest('#room-settings-form')) return;
    el('room-settings-name').value = open.room.name || '';
    el('room-settings-topic').value = open.room.topic || '';
  }
  function paintPauseSetting() {
    if (!open) return;
    const paused = roomPaused(open.room);
    el('room-pause-state').textContent = paused
      ? '成员唤醒已暂停' : '成员唤醒正常（默认仅 @ 唤醒）';
    el('room-pause-toggle').textContent = paused ? '恢复唤醒' : '暂停唤醒';
    el('room-pause-toggle').hidden = !capabilities().can_pause;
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
      if (open === room)
        chatStatus.textContent = (paused ? '暂停' : '恢复') + '失败：' + error.message;
    }
  }
  el('room-resume').onclick = () => setPaused(false);
  el('room-pause-toggle').onclick = () => setPaused(!roomPaused(open?.room));
  async function openRoom(room) {
    closeRoom(false);
    const instance = {id: room.id, room, members: [], messages: [],
      cursor: 0, lastSeq: 0, hasMoreBefore: false, nextBefore: null,
      reply: null, grants: [], grantsError: '', grantTarget: null,
      harnessIntent: null, timer: 0, detailAt: 0, pulling: false,
      opener: document.activeElement};
    open = instance;
    msgSignature = memberSignature = candidateSignature = '';
    clearGrantToken();
    el('room-grant-ops').hidden = true;
    el('room-grants').replaceChildren();
    input.value = drafts.get(instance.id) || '';
    el('room-send').disabled = true;
    el('room-composer-hint').textContent = '正在读取成员…';
    paintReply();
    messagesEl.replaceChildren(element('p', '正在读取消息…', 'room-empty'));
    chatStatus.textContent = '';
    el('room-members').replaceChildren();
    el('room-candidates').replaceChildren();
    el('room-candidate-search').value = '';
    el('room-members-status').textContent = '';
    el('room-settings-status').textContent = '';
    setSide(null);
    paintHead();
    paintSettings();
    overlay.hidden = false;
    document.body.classList.add('room-open');
    renderList();
    try { await loadDetail(); } catch (error) {
      if (open === instance) chatStatus.textContent = error.message;
    }
    if (open !== instance) return;
    await pullMessages(true);
    if (open !== instance) return;
    paintComposerHint();
    input.focus({preventScroll: true});
    instance.timer = setInterval(() => {
      if (open !== instance || document.hidden) return;
      pullMessages();
      if (Date.now() - instance.detailAt > DETAIL_POLL_MS)
        loadDetail().catch(() => {});
    }, MSG_POLL_MS);
  }
  function closeRoom(restoreFocus = true) {
    if (!open) return;
    saveDraft();
    clearInterval(open.timer);
    clearGrantToken();
    el('room-grant-ops').hidden = true;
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
    for (const hit of mentionHits(text, mentionCandidates()))
      if (!found.includes(hit.ref)) found.push(hit.ref);
    return found;
  }
  async function sendMessage(retry) {
    const room = open;
    if (!room) return;
    // Sending before the roster arrives would turn an explicit
    // mention into a silent note. Keep the draft intact instead.
    if (!room.detailAt) { paintComposerHint(); return; }
    const text = retry ? retry.body : input.value.trim();
    if (!text) return;
    const message = retry || {seq: null, room_id: room.id, sender_ref: 'me',
      sender_name: '我', kind: 'user', body: text, mentions: mentionsIn(text),
      reply_to: room.reply?.seq ?? null, created_at: Date.now(),
      client_msg_id: newId()};
    message._state = 'pending';
    if (!retry) {
      room.messages.push(message);
      input.value = '';
      drafts.delete(room.id);
    }
    if (open === room) { renderMessages(true); paintComposerHint(); }
    try {
      const data = await api(roomPath('/messages', room), {text: message.body,
        ...(message.mentions?.length ? {mentions: message.mentions} : {}),
        ...(message.reply_to != null ? {reply_to: message.reply_to} : {}),
        client_msg_id: message.client_msg_id});
      if (!retry) room.reply = null;
      if (data.message) mergeMessages(room, [data.message]);
      else message._state = undefined;
      if (open !== room) return;
      paintReply();
      renderMessages(true);
      pullMessages();
      if (!panel.hidden) loadRooms();
    } catch (error) {
      message._state = 'failed';
      if (open !== room) return;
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
    if (!open.detailAt) { hint.textContent = '正在读取成员…'; return; }
    const mentions = mentionsIn(input.value);
    if (!mentions.length)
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
  input.addEventListener('input', () => { saveDraft(); paintComposerHint(); });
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
    const room = open;
    if (!room) return;
    const note = el('room-members-status');
    note.textContent = '正在添加 ' + row.name + '…';
    try {
      await api(roomPath('/members', room), {target: row.target});
      if (open !== room) return;
      await loadDetail();
      if (open !== room) return;
      note.textContent = '已添加 ' + row.name;
      pullMessages();
    } catch (error) {
      if (open === room) note.textContent = '添加失败：' + error.message;
    }
  }
  async function removeMember(member) {
    const room = open;
    if (!room || !member) return;
    const note = el('room-members-status');
    note.textContent = '正在移除 ' + (member.display_name || member.member_ref) + '…';
    try {
      await api(roomPath('/members/remove', room), {target: member.member_ref});
      if (open !== room) return;
      await loadDetail();
      if (open !== room) return;
      note.textContent = '已移除 ' + (member.display_name || member.member_ref);
      pullMessages();
    } catch (error) {
      if (open === room) note.textContent = '移除失败：' + error.message;
    }
  }
  async function setMemberRole(member, role) {
    const room = open;
    if (!room || !member) return;
    const note = el('room-members-status');
    try {
      await api(roomPath('/members/role', room),
        {target: member.member_ref, role});
      if (open !== room) return;
      note.textContent = '已把 ' + (member.display_name || member.member_ref) +
        ' 设为 ' + role;
      await loadDetail();
    } catch (error) {
      if (open === room) {
        note.textContent = '设置角色失败：' + error.message;
        memberSignature = '';
        renderMembers();
      }
    }
  }

  // Grants (owner only): explicit ops per issuance, list, revoke.
  // The token is shown once in the members column of its own room and
  // cleared on switch/close — never stored, never sent to chat.
  let grantSignature = '';
  const GRANT_OP_LABELS = {read: 'read 读取', send: 'send 发言',
    join: 'join 加入', leave: 'leave 离开', invite: 'invite 邀请',
    remove: 'remove 移出', resolve: 'resolve 处理投递',
    create_room: 'create_room 建房', create_harness: 'create_harness 建 harness'};
  const PRIVILEGED_OPS = ['invite', 'remove', 'resolve', 'create_harness'];
  function clearGrantToken() {
    el('room-grant-token-value').textContent = '';
    el('room-grant-token').hidden = true;
  }
  function renderGrants() {
    if (!open) return;
    const box = el('room-grants');
    const signature = JSON.stringify(
      [open.id, open.grants, open.grantsError, capabilities()]);
    if (signature === grantSignature) return;
    grantSignature = signature;
    box.replaceChildren();
    if (!capabilities().can_issue_grants) {
      box.append(element('p', '只有房间 owner 可以管理 grant。', 'room-empty'));
      return;
    }
    if (open.grantsError)
      box.append(element('p', 'Grant 列表读取失败：' + open.grantsError, 'room-empty'));
    for (const grant of open.grants) {
      const row = element('div', null, 'room-grant');
      const labels = element('span', null, 'room-member-labels');
      const state = grant.state || (grant.active === false ? 'revoked' : 'active');
      labels.append(element('strong', memberLabel(grant.member_ref || '') || '成员'),
        element('small', [grant.id || grant.grant_id, state,
          (grant.ops || []).join(' '),
          grant.created_at ? timeLabel(grant.created_at) : '']
          .filter(Boolean).join(' · ')));
      row.append(labels);
      if (state !== 'revoked' && grant.active !== false &&
          capabilities().can_revoke_grants)
        row.append(button('吊销', () => revokeGrant(grant),
          '吊销 grant ' + (grant.id || grant.grant_id || ''), 'room-member-remove'));
      box.append(row);
    }
    if (!open.grants.length && !open.grantsError)
      box.append(element('p', '暂无 grant，在成员行点「签发 grant」。', 'room-empty'));
  }
  async function loadGrants() {
    const room = open;
    if (!room) return;
    if (!capabilities(room).can_issue_grants) { renderGrants(); return; }
    try {
      const data = await api(roomPath('/grants', room));
      if (open !== room) return;
      room.grants = data.grants || (Array.isArray(data) ? data : []);
      room.grantsError = '';
    } catch (error) {
      if (open !== room) return;
      room.grants = [];
      room.grantsError = error.message;
    }
    grantSignature = '';
    renderGrants();
  }
  function selectGrantTarget(member) {
    const room = open;
    if (!room || !member) return;
    room.grantTarget = member;
    clearGrantToken();
    const box = el('room-grant-ops');
    box.hidden = false;
    el('room-grant-ops-title').textContent =
      '为 ' + (member.display_name || member.member_ref) + ' 签发 grant，选择 ops：';
    const privileged = ['owner', 'coordinator'].includes(member.role);
    const defaults = new Set(['read', 'join', 'leave',
      ...(member.role === 'observer' ? [] : ['send']),
      ...(privileged ? ['invite', 'remove', 'resolve'] : [])]);
    const list = el('room-grant-ops-list');
    list.replaceChildren(...(capabilities(room).grant_ops || [])
      .map(op => {
        const label = element('label', null, 'room-check');
        const check = element('input');
        check.type = 'checkbox';
        check.value = op;
        check.checked = defaults.has(op);
        check.disabled = PRIVILEGED_OPS.includes(op) && !privileged;
        check.dataset.op = op;
        label.append(check, document.createTextNode(
          ' ' + (GRANT_OP_LABELS[op] || op) +
          (check.disabled ? '（需 coordinator）' : '')));
        return label;
      }));
    el('room-grant-issue').focus();
  }
  el('room-grant-cancel').onclick = () => {
    if (open) open.grantTarget = null;
    el('room-grant-ops').hidden = true;
  };
  el('room-grant-issue').onclick = async () => {
    const room = open, member = room?.grantTarget;
    if (!room || !member) return;
    const ops = [...el('room-grant-ops-list')
      .querySelectorAll('input[data-op]:checked')].map(item => item.value);
    const note = el('room-members-status');
    note.textContent = '正在为 ' + (member.display_name || member.member_ref) + ' 签发 grant…';
    try {
      const data = await api(roomPath('/grants', room),
        {member_ref: member.member_ref, ops});
      if (open !== room) return; // token must never surface in another room
      const token = data.token || data.grant?.token || '';
      el('room-grant-ops').hidden = true;
      room.grantTarget = null;
      if (token) {
        el('room-grant-token-value').textContent = token;
        el('room-grant-token').hidden = false;
        note.textContent = 'grant 已签发：复制 token 配置到该成员 harness 的 ' +
          'TMUXWEB_ROOM_GRANT 并重连 MCP，不要粘进聊天；关闭后不再显示。';
      } else {
        note.textContent = 'grant 已签发，但响应里没有 token，请看 grant 列表。';
      }
      await loadGrants();
    } catch (error) {
      if (open === room) note.textContent = '签发 grant 失败：' + error.message;
    }
  };
  async function revokeGrant(grant) {
    const room = open;
    const id = grant.id || grant.grant_id;
    if (!room || !id) return;
    const note = el('room-members-status');
    try {
      await api(roomPath('/grants/' + encodeURIComponent(id), room),
        undefined, 'DELETE');
      if (open !== room) return;
      note.textContent = 'grant 已吊销';
      await loadGrants();
    } catch (error) {
      if (open === room) note.textContent = '吊销 grant 失败：' + error.message;
    }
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
      ...(data.bots || []).map(bot => new Option(
        (bot.name || bot.id) + ' · ' + bot.agent, bot.id || bot.name)));
  }
  el('room-harness-host').onchange = loadAgents;
  el('room-harness-form').onsubmit = async event => {
    event.preventDefault();
    const room = open;
    const agent = el('room-harness-agent').value;
    if (!room || !agent) return;
    const submit = el('room-harness-submit'), note = el('room-members-status');
    submit.disabled = true;
    note.textContent = '正在新建 harness…';
    try {
      const fields = {agent,
        host: el('room-harness-host').value || 'localhost',
        role: el('room-harness-role').value || 'member'};
      const name = el('room-harness-name').value.trim();
      const path = el('room-harness-path').value.trim();
      const botId = el('room-harness-bot').value;
      if (name) fields.name = name;
      if (path) fields.path = path;
      if (botId) fields.bot_id = botId;
      // One idempotency key per intent: a retry with the same fields
      // reuses it; changing fields mints a new intent.
      const fingerprint = JSON.stringify(fields);
      if (room.harnessIntent?.fingerprint !== fingerprint)
        room.harnessIntent = {fingerprint, key: 'web-' + newId()};
      await api(roomPath('/create-harness', room),
        {...fields, idempotency_key: room.harnessIntent.key});
      room.harnessIntent = null;
      if (open !== room) return;
      el('room-harness-name').value = el('room-harness-path').value = '';
      await loadDetail();
      if (open !== room) return;
      note.textContent = 'harness 已新建并加入聊天室';
      pullMessages();
    } catch (error) {
      if (open === room) note.textContent = '新建失败：' + error.message;
    } finally { submit.disabled = !el('room-harness-agent').value; }
  };

  // Settings: rename / topic, delete behind a confirm step.
  // Mention-only wake is server-enforced; there is no switch to save.
  el('room-settings-form').onsubmit = async event => {
    event.preventDefault();
    const room = open;
    if (!room) return;
    const submit = el('room-settings-submit'), note = el('room-settings-status');
    submit.disabled = true;
    try {
      const data = await api(roomPath('', room), {
        name: el('room-settings-name').value.trim(),
        topic: el('room-settings-topic').value.trim()}, 'PATCH');
      if (open !== room) return;
      if (data.room) room.room = {...room.room, ...data.room};
      paintHead();
      note.textContent = '设置已保存';
      if (!panel.hidden) loadRooms();
    } catch (error) {
      if (open === room) note.textContent = '保存失败：' + error.message;
    } finally { submit.disabled = false; }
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
    const room = open;
    if (!room) return;
    const note = el('room-settings-status');
    el('room-delete-yes').disabled = true;
    try {
      await api(roomPath('', room), undefined, 'DELETE');
      if (open === room) closeRoom(false);
      if (!panel.hidden) loadRooms();
      status.textContent = '聊天室已删除';
    } catch (error) {
      if (open === room) {
        note.textContent = '删除失败：' + error.message;
        el('room-delete-yes').disabled = false;
      }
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
