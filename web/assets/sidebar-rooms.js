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
        <button type="button" id="room-chat-close" aria-label="关闭聊天室"><svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M6 18 18 6"/></svg></button>
        <div class="room-chat-heading"><h2 id="room-chat-title"></h2><small id="room-chat-topic"></small></div>
        <div class="room-segments">
          <button type="button" id="room-thread" aria-pressed="true">对话</button>
          <button type="button" id="room-members-toggle" aria-expanded="false" aria-controls="room-side">成员</button>
        <button type="button" id="room-settings-toggle" aria-expanded="false" aria-controls="room-side">设置</button>
        </div>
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
          <div id="room-recipients" role="group" aria-label="提及成员"></div>
          <div id="room-uploads" class="cf-strip" hidden></div>
          <form id="room-composer">
            <input id="room-picker" type="file" multiple hidden>
            <button id="room-attach" type="button" aria-label="上传附件" disabled>
              <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><path d="m20 11-8.7 8.7a5.7 5.7 0 0 1-8-8L13 2a4 4 0 0 1 5.7 5.7l-9.6 9.6a2 2 0 0 1-2.8-2.8L15 5.8"/></svg>
            </button>
            <button id="room-translate" type="button" aria-label="翻译成英文后编辑" title="翻译成英文后编辑">译</button>
            <textarea id="room-input" rows="1" placeholder="输入消息，@ 提及成员"
              aria-label="聊天室消息"></textarea>
            <button type="submit" id="room-send" aria-label="发送"><svg viewBox="0 0 24 24" width="22" height="22" stroke="currentColor" fill="none" stroke-width="2.25" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 20V4m-7 7 7-7 7 7"/></svg></button>
          </form>
          <p id="room-composer-hint" role="status"></p>
        </div>
        <aside id="room-side" hidden>
          <section id="room-members-section" aria-label="成员">
            <h3>成员 <span id="room-member-count"></span></h3>
            <div id="room-members"></div>
            <div id="room-grant-ops" hidden>
              <p id="room-grant-ops-title"></p>
              <div id="room-grant-ops-list"></div>
              <div id="room-grants"></div>
              <div class="room-access-actions">
                <button type="button" id="room-grant-cancel">取消</button>
                <button type="button" id="room-grant-issue">保存授权</button>
              </div>
            </div>
            <p id="room-access-status" role="status"></p>
            <h4>加入时分配角色</h4>
            <div class="room-brief" id="room-join-brief">
              <label class="room-check"><input id="room-auto-brief" type="checkbox" checked>加入时发送提示词和名册</label>
              <div id="room-default-editor"></div>
              <small>首次加入自动授权读取和发言，观察员只读。保留已有授权。</small>
            </div>
            <label class="room-check" for="room-full-access"><input id="room-full-access" type="checkbox" checked>新会话默认完整授权（YOLO）</label>
            <small>工具可直接执行命令。仅影响新建的会话，已有对话权限不变。</small>
            <h4><label for="room-candidate-search">添加成员</label></h4>
            <small id="room-bot-note">Bot 使用本房间专属 Chat，共用配置和记忆。普通窗格沿用当前对话。</small>
            <input type="search" id="room-candidate-search" placeholder="搜索窗格或 Bot"
              aria-describedby="room-bot-note" autocomplete="off">
            <div id="room-candidates"></div>
            <h4 id="room-harness-heading">新建角色</h4>
            <form id="room-harness-form" aria-labelledby="room-harness-heading">
              <label for="room-harness-host">主机<select id="room-harness-host"></select></label>
              <label for="room-harness-agent">Harness<select id="room-harness-agent"></select></label>
              <label for="room-harness-name">名称（可选）<input id="room-harness-name" maxlength="80" autocomplete="off"></label>
              <label for="room-harness-path">工作目录（可选）<input id="room-harness-path" autocomplete="off" spellcheck="false"></label>
              <label for="room-harness-bot">Bot 专属 Chat（可选）<select id="room-harness-bot"><option value="">不绑定</option></select></label>
              <label for="room-harness-role">房间权限<select id="room-harness-role">
                <option value="member">成员</option>
                <option value="coordinator">协调员</option>
                <option value="observer">观察员</option></select></label>
              <button type="submit" id="room-harness-submit">创建角色并加入</button>
            </form>
            <p id="room-members-status" role="status"></p>
          </section>
          <section id="room-settings-section" aria-label="房间设置" hidden>
            <h3>房间设置</h3>
            <label id="room-directory-row" hidden>聊天室附件目录<code id="room-directory"></code></label>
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
  const wide = matchMedia('(min-width: 1024px) and (min-height: 481px)');
  function syncDock() {
    const dock = wide.matches && document.documentElement.dataset.screen === 'index';
    overlay.classList.toggle('docked', dock);
    document.body.classList.toggle('room-docked', dock && !overlay.hidden && !document.body.matches('.viewer-open'));
    const surface = overlay.querySelector('.room-chat');
    surface.setAttribute('role', dock ? 'region' : 'dialog');
    if (dock) surface.removeAttribute('aria-modal');
    else surface.setAttribute('aria-modal', 'true');
  }
  wide.addEventListener('change', syncDock);

  // iOS pans the visual viewport when the keyboard covers an input. Home
  // and Terminal also mount rooms but do not run the Chat viewport handler.
  const search = el('room-candidate-search');
  let viewportFrame = 0, alignSearch = false;
  function sizeRoom(event) {
    alignSearch ||= event?.type === 'focus' || event?.type === 'resize';
    if (viewportFrame) return;
    viewportFrame = requestAnimationFrame(() => {
      viewportFrame = 0;
      const vp = window.visualViewport;
      const editing = overlay.contains(document.activeElement) &&
        document.activeElement.matches('input,textarea');
      if (!wide.matches && editing && vp?.height > 0 && vp.scale === 1) {
        overlay.style.setProperty('--room-height', Math.round(vp.height) + 'px');
        overlay.style.setProperty('--room-top', Math.max(0, Math.round(vp.offsetTop)) + 'px');
      } else {
        overlay.style.removeProperty('--room-height');
        overlay.style.removeProperty('--room-top');
      }
      if (alignSearch && document.activeElement === search && side.clientHeight < 520) {
        // Scroll just the roster. Scrolling the document pans Safari again.
        side.scrollTop += search.getBoundingClientRect().top - side.getBoundingClientRect().top - 12;
      }
      alignSearch = false;
    });
  }
  overlay.addEventListener('focusin', sizeRoom);
  overlay.addEventListener('focusout', sizeRoom);
  search.addEventListener('focus', sizeRoom);
  // The preview and collaboration views share the same dock slot.
  new MutationObserver(() => {
    if (open && document.body.matches('.agents-open')) closeRoom(false);
    else if (open) syncDock();
  }).observe(document.body, {attributes:true, attributeFilter:['class']});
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
  let files, helpers;
  function mountFiles() {
    if (!window.TmuxFiles || !window.TmuxUploads || !window.TmuxTranslation) {
      if (helpers) return;
      for (const name of ['composer-files','upload-cards']) {
        const link = document.createElement('link');
        link.rel = 'stylesheet';
        link.href = '/assets/' + name + '.css';
        document.head.append(link);
      }
      helpers = document.createElement('script');
      helpers.src = '/assets/room-tools.js';
      helpers.onload = () => { mountFiles(); renderMessages(true); };
      helpers.onerror = () => { helpers = null; chatStatus.textContent = '加载附件失败，请重新打开聊天室'; };
      document.head.append(helpers);
      return;
    }
    files ||= TmuxFiles.mount({
      strip:el('room-uploads'), picker:el('room-picker'), button:el('room-attach'),
      drop:el('room-composer'), pane:() => open?.id, maxBytes:32*1024*1024, maxFiles:8,
      nativeUpload:id => item => {
        item.token ||= newId();
        const url = roomPath('/uploads/' + item.token, {id});
        return {chunkUrl:(offset,total) => url + '?' + new URLSearchParams({name:item.name,offset,total})};
      },
      onError:error => { chatStatus.textContent = error; }
    });
    files.syncButton();
  }

  function appendFiles(body, list) {
    for (const file of list || []) {
      const url = roomPath('/files/' + encodeURIComponent(file.id));
      const grid = element('div', null, 'upload-grid');
      if (window.TmuxUploads?.roomCard) {
        grid.innerHTML = TmuxUploads.roomCard(file, url);
        if (window.TmuxRoomPreview) grid.firstElementChild.onclick = e => {
          e.preventDefault();
          e.stopPropagation();
          TmuxRoomPreview(url, file.name);
        };
      }
      const download = element('a', '下载', 'room-download');
      download.download = file.name;
      download.href = url + '?download=1';
      download.setAttribute('aria-label', '下载 ' + file.name);
      download.onclick = e => {
        if (window.TmuxDownload?.maybe(download.href,{name:file.name})) e.preventDefault();
      };
      grid.append(download);
      body.append(grid);
    }
  }

  function avatar(member, fallback) {
    return TmuxAvatars.icon(member?.avatar, member?.display_name || fallback);
  }
  function editAvatar(member) {
    const room = open, member_ref = member.member_ref;
    TmuxAvatars.choose(member.display_name || member_ref, member.avatar, async avatar => {
      if (open !== room) return;
      await api(roomPath('/avatar',room), {member_ref, avatar});
      if (open === room) await loadDetail();
    });
  }

  el('room-translate').onclick = async event => {
    const room = open, text = input.value, control = event.currentTarget;
    if (!room?.detailAt || !text.trim()) { input.focus(); return; }
    const before = mentionsIn(text);
    control.disabled = true;
    chatStatus.textContent = '正在翻译…';
    try {
      const result = await TmuxTranslation.roomText(text,'en',room.id);
      if (open !== room || input.value !== text) return;
      if (JSON.stringify(before) !== JSON.stringify(mentionsIn(result)))
        throw Error('译文改变了提及对象，已保留原文');
      input.value = result;
      input.dispatchEvent(new Event('input'));
      input.focus();
    } catch (e) { if (open === room) chatStatus.textContent = e.message; }
    finally {
      if (open === room) {
        control.disabled = false;
        if (chatStatus.textContent.startsWith('正在翻译')) chatStatus.textContent = '';
      }
    }
  };
  async function translateRow(body, message) {
    const room = open;
    const previous = body.querySelector('.room-translation');
    if (previous) { previous.hidden = !previous.hidden; return; }
    const result = element('div','翻译中…','room-translation');
    body.append(result);
    try {
      const text = await TmuxTranslation.roomText(message.body,'zh',room.id);
      if (open === room && result.isConnected) {
        const formattedText = formatted(text) && TmuxRoomMarkdown(text);
        if (formattedText && messagesEl.getElementsByTagName('*').length < 11950) result.replaceChildren(formattedText);
        else result.textContent = text;
      }
    } catch (e) {
      result.remove();
      if (open === room) chatStatus.textContent = e.message;
    }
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
  function harnessName(provider) {
    const raw = String(provider || '').trim();
    return ({codex:'Codex', kimi:'Kimi', 'kimi-code':'Kimi', claude:'Claude Code',
      hermes:'Hermes', agy:'Antigravity'})[raw.toLowerCase()] || raw || '未知工具';
  }
  function memberChat(ref) {
    const event = new CustomEvent('tmuxweb:room-chat', {detail:ref, cancelable:true});
    if (window.dispatchEvent(event)) location.assign('/?pane=' + encodeURIComponent(ref));
    else if (!overlay.classList.contains('docked')) closeRoom(false);
  }
  function explain(row) {
    const reason = row.error || '';
    if (reason.includes('empty harness input')) return '等待成员输入框清空';
    if (reason.includes('busy retry exhausted')) return '等待超时，请检查后重试';
    if (reason.includes('waiting for room read grant')) return '等待聊天室读取授权';
    if (reason.includes('waiting for native conversation id')) return '正在连接成员会话，自动重试中';
    if (reason.includes('cannot verify bound')) return '无法核对会话，请检查成员 Chat';
    if (reason.includes('busy')) return '成员忙碌';
    if (/permission|decision/.test(reason)) return '成员等待确认';
    if (reason.includes('ambiguous')) return '无法确认成员是否空闲';
    if (reason.includes('changed')) return '会话已变更，请核对成员';
    return reason ? '暂未送达，请检查成员 Chat' : '';
  }
  function blockedDelivery(row, prior) {
    const ref = row.member_ref, seq = row.blocked_by_seq, room = open;
    const key = JSON.stringify([ref, seq]);
    const retained = prior.get(key);
    if (retained) return retained;
    const details = element('details', null, 'room-queue-head');
    details.dataset.head = key;
    details.append(element('summary', memberLabel(ref) + ' · 等待核对第 ' + seq + ' 条投递'));
    const content = element('div', null, 'room-blocker');
    details.append(content);
    details.ontoggle = async () => {
      if (!details.open || content.childElementCount || open !== room) return;
      content.textContent = '正在读取…';
      try {
        const cached = room.messages.find(m => m.seq === seq);
        const old = cached || (await api(roomPath('/messages', room) + '?seqs=' + seq))
          .messages.find(m => m.seq === seq);
        if (open !== room || !details.isConnected) return;
        if (!old?.deliveries?.some(d => d.member_ref === ref && d.state === 'uncertain')) {
          content.textContent = '投递状态已变化，正在刷新';
          await pullMessages();
          return;
        }
        const preview = Array.from(old.body || '').slice(0, 160).join('');
        content.replaceChildren(element('span', timeLabel(old.created_at) + ' · ' + preview +
          (preview.length < (old.body || '').length ? '…' : '')));
        content.append(element('span', '未收到才重试。已收到或不再需要时可跳过。'));
        for (const [label, action] of [['重试此条','retry'], ['跳过此条','skip']]) {
          content.append(button(label, async () => {
            if (open !== room || !details.isConnected) return;
            const actions = content.querySelectorAll('button');
            actions.forEach(item => item.disabled = true);
            try { await resolveDelivery(old, ref, action); }
            finally { actions.forEach(item => item.disabled = false); }
          }));
        }
      } catch {
        if (open === room) content.textContent = '读取失败，请重新展开';
      }
    };
    return details;
  }
  function deliveryDetails(message, note, prior) {
    if (!humanIsOwner() || (message.kind === 'system' && !message.setup)) return;
    const rows = message.deliveries || [];
    if (!rows.length && message.wake === false) note.append(element('small','仅记录 · 未唤醒'));
    for (const row of rows) {
      const ref = row.member_ref;
      const member = open.members.find(m => m.member_ref === ref);
      const reason = explain(row);
      const waiting = row.state === 'pending';
      if (waiting && Number.isSafeInteger(row.blocked_by_seq) && row.blocked_by_seq > 0) {
        note.append(blockedDelivery(row, prior));
        continue;
      }
      if (!reason || !(waiting || row.state === 'failed')) continue;
      const line = element('div', null, 'room-blocker');
      const firstKimi = member?.provider === 'kimi' &&
        row.error?.includes('waiting for native conversation id');
      const detail = [memberLabel(ref), firstKimi
        ? '等待 Kimi 首次对话，可直接分配角色启动。' : reason];
      if (member?.has_read_grant === false && !row.error?.includes('room read grant')) detail.push('需授权读取');
      line.append(element('span',detail.join(' · ')));
      if (member?.kind === 'pane') {
        if (!message.setup && row.error?.includes('waiting for native conversation id') && capabilities().human_owner)
          line.append(button('分配角色', () => { setSide('members'); editBrief(member); }));
        line.append(button('打开 Chat', () => memberChat(ref)));
        if (member.has_read_grant === false)
          line.append(button('去授权', () => { setSide('members');
            [...el('room-members').children].find(row => row.dataset.ref===ref)
              ?.querySelector('.room-member-grant')?.focus(); }));
      }
      if (waiting) line.append(button('重新检查', () => resolveDelivery(message,ref,'recheck')));
      note.append(line);
    }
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
    if (counts.delivered)
      parts.push('已投递 ' + counts.delivered + '/' + rows.length);
    if (counts.waiting) parts.push('等待 ' + counts.waiting);
    if (counts.uncertain) parts.push('不确定 ' + counts.uncertain);
    if (counts.failed) parts.push('失败 ' + counts.failed);
    if (counts.skipped) parts.push('已跳过 ' + counts.skipped);
    const started = rows.filter(d => d.started_at > 0).length;
    if (started) parts.push('已接单 ' + started);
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
  function uniqueToken(member) {
    const name = member.display_name;
    return name && name !== 'all' && !open.members.some(m => m !== member &&
      (m.display_name === name || m.member_ref === name)) ? name : member.member_ref;
  }
  function mentionCandidates(room = open) {
    const candidates = [{token: 'all', ref: 'all'}];
    for (const member of room?.members || []) {
      if (member.display_name && uniqueToken(member) === member.display_name)
        candidates.push({token: member.display_name, ref: member.member_ref});
      if (member.member_ref)
        candidates.push({token: member.member_ref, ref: member.member_ref});
    }
    return candidates;
  }
  // Highlight exact @mentions of current members (and names the server lists).
  function formatted(text) {
    return window.TmuxRoomMarkdown && text?.length <= 16000 && !text.includes('@')
      && /[*][*]|^#{1,6} |^[>-] |[`]|^\|.+\|/m.test(text);
  }
  function renderBody(body, mentions) {
    if (formatted(body)) {
      const rich = TmuxRoomMarkdown(body);
      if (rich) return rich;
    }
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
    const signature = memberSignature + JSON.stringify(open.messages.map(m =>
      [m.seq, m.client_msg_id, m.sender_ref, m.body, m._state, m.mentions, m.reply_to, m.attachments, m.deliveries, humanIsOwner()]));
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
      const extra = (message.deliveries || []).filter(d => d.blocked_by_seq).length * 6;
      const estimate = 16 + extra + (formatted(message.body) ? 41 : 0) + (message.attachments || []).length * 9 + marks + actions + (message.deliveries || []).length * 5;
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
        head.append(element('span', null, 'room-face'), element('strong', null, 'room-sender'), element('time', null, 'room-when'));
        row.append(head, element('div', null, 'room-body'), element('div', null, 'room-message-note'));
      }
      const system = message.kind === 'system' || message.sender_ref === 'system';
      row.classList.toggle('system', system);
      row.classList.toggle('mine', ['human:owner','me'].includes(message.sender_ref) || message.kind === 'human');
      row.classList.toggle('pending', message._state === 'pending');
      row.classList.toggle('failed', message._state === 'failed');
      row.querySelector('.room-sender').textContent =
        system ? '系统' : row.classList.contains('mine') ? '我' : (message.sender_name || message.sender_ref || '成员');
      if (!system) {
        const ref = message.sender_ref === 'me' ? 'human:owner' : message.sender_ref;
        const index = open.members.findIndex(m => m.member_ref === ref);
        row.style.setProperty('--room-hue', String((212 + Math.max(index,0) * 137) % 360));
        row.querySelector('.room-face').textContent = avatar(open.members[index],message.sender_name || ref);
      }
      const when = row.querySelector('.room-when');
      when.textContent = message._state === 'pending' ? '发送中…'
        : message._state === 'failed' ? '发送失败' : timeLabel(message.created_at);
      if (message.created_at) when.title = new Date(stamp(message.created_at)).toLocaleString();
      const bodyEl = row.querySelector('.room-body');
      const bodyKey = JSON.stringify([message.body, message.mentions, memberNames(),message.attachments,!!window.TmuxUploads]);
      if (bodyEl.dataset.key !== bodyKey) {
        bodyEl.dataset.key = bodyKey;
        bodyEl.replaceChildren(renderBody(message.body, message.mentions));
        appendFiles(bodyEl, message.attachments);
      }
      const note = row.querySelector('.room-message-note');
      const prior = new Map([...note.querySelectorAll('details[data-head]')].map(d => [d.dataset.head,d]));
      note.replaceChildren();
      if (message.reply_to != null)
        note.append(element('small', '回复 #' + message.reply_to));
      const delivery = deliverySummary(message);
      deliveryDetails(message, note, prior);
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
      if (!system && message.seq != null && !row.classList.contains('mine'))
        note.append(button('回复', () => setReply(message), null, 'room-retry'));
      if (!system && message.seq != null && message.body)
        note.append(button('翻译', () => translateRow(bodyEl, message), '翻译成中文', 'room-retry'));
      if (message._state === 'failed') {
        note.append(button('重试发送', () => sendMessage(message), null, 'room-retry'));
      }
      if (row !== next) messagesEl.insertBefore(row, next);
      next = row.nextElementSibling;
    }
    for (const row of old.values()) row.remove();
    // Expanded translations and delivery actions can outgrow the estimate.
    const nodes = messagesEl.getElementsByTagName('*');
    while (nodes.length > 12000 && messagesEl.childElementCount > 1)
      messagesEl.firstElementChild.remove();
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
      chatStatus.textContent = action === 'recheck' ? '已请求检查队列' : action === 'retry' ? '已请求重试投递' : '已跳过该投递';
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
      [m.member_ref, m.display_name, m.kind, m.role, m.state, m.provider, m.avatar, m.has_read_grant, m.bot_host, m.bot_id, m.dedicated_chat])]);
    if (signature !== memberSignature) {
      memberSignature = signature;
      const choices = open.members.filter(m => m.kind === 'pane' && !m.observer && m.role !== 'observer' && m.state === 'joined');
      const chips = [];
      const chip = (title, token, ref) => {
        const item = button(title, () => {
          if (!mentionsIn(input.value).includes(ref)) {
            input.value = (input.value.trimEnd().replace(/(^|\s)@$/, '$1') + ' @' + token + ' ').trimStart();
            saveDraft();
            paintComposerHint();
          }
          input.focus({preventScroll:true});
        }, '提及 ' + title, 'room-recipient');
        item.dataset.ref = ref;
        chips.push(item);
      };
      if (choices.length && humanIsOwner()) chip('@全体','all','all');
      for (const member of choices) {
        const label = member.display_name || member.member_ref;
        const agent = member.provider && harnessName(member.provider);
        const title = agent && !label.toLowerCase().includes(agent.toLowerCase())
          ? label + ' · ' + agent : label;
        chip(title, uniqueToken(member), member.member_ref);
      }
      el('room-recipients').replaceChildren(...chips);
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
          labels.append(button('', () => editAvatar(row._member), null, 'room-face'),
            element('strong'), element('small'));
          const role = element('select', null, 'room-member-role');
          for (const value of ['coordinator', 'member', 'observer'])
            role.append(new Option({member:'成员', coordinator:'协调员', observer:'观察员'}[value], value));
          role.onchange = () => setMemberRole(row._member, role.value);
          row.append(labels, button('打开 Chat', () => memberChat(row._member.member_ref), null, 'room-open-chat'), role,
            button('分配角色', () => editBrief(row._member), null, 'room-member-brief'),
            button('授权', () => grantAccess(row._member), null, 'room-member-grant'),
            button('权限', () => selectGrantTarget(row._member), null, 'room-member-access'),
            button('移除', () => removeMember(row._member), null, 'room-member-remove'));
        }
        row._member = member;
        const face = row.querySelector('.room-face');
        face.textContent = avatar(member,member.member_ref);
        face.setAttribute('aria-label','更换头像 ' + (member.display_name || member.member_ref));
        row.querySelector('strong').textContent = member.display_name || member.member_ref;
        row.querySelector('small').textContent =
          [member.provider && harnessName(member.provider), member.kind === 'human' ? '房主' : member.role, member.kind !== 'human' && member.member_ref,
           member.dedicated_chat ? '房间专属' : member.bot_id ? '旧会话' : '',
           member.has_read_grant === false ? '未授权读取' : ''].filter(Boolean).join(' · ');
        const caps = capabilities();
        const isHuman = ['user', 'human'].includes(
          String(member.kind || '').toLowerCase()) ||
          member.member_ref === 'human:owner';
        row.querySelector('.room-open-chat').hidden = isHuman;
        row.querySelector('.room-member-brief').hidden = isHuman || !caps.human_owner ||
          member.state !== 'joined';
        const remove = row.querySelector('.room-member-remove');
        remove.setAttribute('aria-label', '移除成员 ' + (member.display_name || member.member_ref));
        remove.hidden = member.role === 'owner' || isHuman || !caps.can_invite;
        const grant = row.querySelector('.room-member-grant');
        row.querySelector('.room-member-access').hidden = !caps.can_issue_grants || isHuman;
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
      for (const row of old.values()) {
        if (row.contains(el('room-grant-ops'))) closeAccess();
        row.remove();
      }
      if (!open.members.length) box.replaceChildren(element('p', '暂无成员', 'room-empty'));
      renderAccess();
      renderMessages(); // mention names may have changed
    }
    renderCandidates();
  }
  async function loadDetail() {
    if (!open) return;
    const room = open;
    const revision = room.detailRevision = (room.detailRevision || 0) + 1;
    const data = await api(roomPath());
    if (open !== room || revision !== room.detailRevision) return;
    if (data.room) {
      room.room = {...room.room, ...data.room};
      paintHead();
      paintSettings();
    }
    if (data.members) room.members = data.members.filter(m => !['left','removed'].includes(m.state));
    room.detailAt = Date.now();
    el('room-send').disabled = false;
    renderMembers();
    renderMessages();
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
    el('room-directory-row').hidden = !open.room.directory;
    el('room-directory').textContent = open.room.directory || '';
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
    el('room-default-editor').replaceChildren(briefEditor('join'));
    el('room-auto-brief').checked = true;
    el('room-default-editor').hidden = false;
    el('room-translate').disabled = false;
    mountFiles();
    msgSignature = memberSignature = candidateSignature = '';
    el('room-access-status').textContent = '';
    closeAccess();
    el('room-grants').replaceChildren();
    input.value = drafts.get(instance.id) || '';
    el('room-send').disabled = true;
    el('room-composer-hint').textContent = '正在读取成员…';
    paintReply();
    messagesEl.replaceChildren(element('p', '正在读取消息…', 'room-empty'));
    chatStatus.textContent = '';
    el('room-members').replaceChildren();
    el('room-recipients').replaceChildren();
    el('room-mention-candidates').hidden = true;
    el('room-candidates').replaceChildren();
    el('room-candidate-search').value = '';
    el('room-full-access').checked = true;
    el('room-members-status').textContent = '';
    el('room-settings-status').textContent = '';
    setSide(null);
    paintHead();
    paintSettings();
    window.TmuxAgents?.close();
    if (document.body.classList.contains('viewer-open')) el('md-fold')?.click();
    overlay.hidden = false;
    window.visualViewport?.addEventListener('resize', sizeRoom);
    window.visualViewport?.addEventListener('scroll', sizeRoom);
    syncDock();
    el('room-chat-close').focus({preventScroll:true});
    document.body.classList.add('room-open');
    renderList();
    try { await loadDetail(); } catch (error) {
      if (open === instance) chatStatus.textContent = error.message;
    }
    if (open !== instance) return;
    await pullMessages(true);
    if (open !== instance) return;
    paintComposerHint();

    instance.timer = setInterval(() => {
      if (open !== instance || document.hidden || document.body.matches('.viewer-open')) return;
      pullMessages();
      if (Date.now() - instance.detailAt > DETAIL_POLL_MS)
        loadDetail().catch(() => {});
    }, MSG_POLL_MS);
  }
  function closeRoom(restoreFocus = true) {
    if (!open) return;
    saveDraft();
    clearInterval(open.timer);
    files?.clear();
    el('room-access-status').textContent = '';
    closeAccess();
    const opener = open.opener;
    open = null;
    overlay.hidden = true;
    window.visualViewport?.removeEventListener('resize', sizeRoom);
    window.visualViewport?.removeEventListener('scroll', sizeRoom);
    sizeRoom();
    syncDock();
    document.body.classList.remove('room-open');
    listSignature = '';
    renderList();
    if (restoreFocus && opener?.isConnected) opener.focus({preventScroll: true});
  }
  el('room-chat-close').onclick = () => closeRoom();
  overlay.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !event.isComposing) {
      event.stopPropagation();
      if (!side.hidden) { setSide(null); el('room-thread').focus(); }
      else closeRoom();
    }
    if (event.key === 'Tab' && !overlay.classList.contains('docked')) {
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
    if (!retry && el('room-translate').disabled) return;
    if (!retry && files?.blocked()) { chatStatus.textContent = '请等待上传完成，或重试失败的附件'; return; }
    const items = retry ? [] : files?.snapshot() || [];
    if (items.some(item => item.pane !== room.id || !item.receipt?.id)) {
      chatStatus.textContent = '附件未确认，请重新添加';
      return;
    }
    const attachments = items.map(item => item.receipt);
    const text = retry ? retry.body : input.value.trim() || (items.length ? '附件' : '');
    if (!text) return;
    const message = retry || {seq: null, room_id: room.id, sender_ref: 'me',
      sender_name: '我', kind: 'user', body: text, attachments, mentions: mentionsIn(text),
      reply_to: room.reply?.seq ?? null, created_at: Date.now(),
      client_msg_id: newId()};
    message._state = 'pending';
    if (!retry) {
      chatStatus.textContent = '';
      room.messages.push(message);
      files?.consume(items);
      input.value = '';
      drafts.delete(room.id);
    }
    if (open === room) { renderMessages(true); paintComposerHint(); }
    try {
      const data = await api(roomPath('/messages', room), {text: message.body,
        ...(message.mentions?.length ? {mentions: message.mentions} : {}),
        ...(message.reply_to != null ? {reply_to: message.reply_to} : {}),
        ...(message.attachments?.length ? {file_ids:message.attachments.map(file => file.id)} : {}),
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
    for (const chip of el('room-recipients').children)
      chip.setAttribute('aria-pressed', String(mentions.includes(chip.dataset.ref)));
    if (!mentions.length)
      hint.textContent = '无 @ 为静默记录 · 选择上方成员唤醒';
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
                    insert: '@' + uniqueToken(m),
                    sub: [m.provider && harnessName(m.provider), m.member_ref].filter(Boolean).join(' · ')})),
    ].filter(row => (row.label + ' ' + row.sub).toLowerCase().includes(query)).slice(0, 8);
    box.replaceChildren(...rows.map(row => {
      const item = button('', () => {
        const at = input.selectionStart ?? input.value.length;
        const before = input.value.slice(0, at).replace(/@[^\s@]*$/, row.insert + ' ');
        input.value = before + input.value.slice(at);
        saveDraft();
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
    el('room-thread').setAttribute('aria-pressed', String(side.hidden));
    overlay.querySelector('.room-main').hidden = !side.hidden;
    side.scrollTop = 0;
    el('room-members-section').hidden = !showMembers;
    el('room-settings-section').hidden = !showSettings;
    el('room-members-toggle').setAttribute('aria-expanded', String(showMembers));
    el('room-settings-toggle').setAttribute('aria-expanded', String(showSettings));
    side.dataset.view = which || '';
    if (showMembers) { renderCandidates(); loadGrants(); syncHarnessHosts(true); }
    if (showSettings) { paintSettings(); paintPauseSetting(); }
  }
  el('room-thread').onclick = () => setSide(null);
  el('room-members-toggle').onclick = () =>
    setSide(side.dataset.view === 'members' ? null : 'members');
  el('room-settings-toggle').onclick = () =>
    setSide(side.dataset.view === 'settings' ? null : 'settings');

  // A Bot pane identifies the profile, never the chat to wake.
  function candidates() {
    const rows = [], seen = new Set(), profiles = new Map();
    const joined = new Set(open.members.filter(m => m.bot_id).map(m => m.bot_host + '/' + m.bot_id));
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
        const harness = harnessName(pane.provider || pane.agent || pane.command);
        const botId = String(pane.bot_chat || '').split('/')[0];
        const key = (host.id || 'localhost') + '/' + botId;
        if (botId && joined.has(key)) continue;
        const sub = [host.name || host.id, pane.number ? '#' + pane.number : '',
          botId ? 'Bot · 房间专属' : ''].filter(Boolean).join(' · ');
        const botName = pane.bot_name || (botId && window.TmuxBotSidebar?.cachedName?.(host.id, pane.bot_chat));
        const hay = [name, sub, harness, pane.id, pane.session, pane.target, pane.bot_chat, botName]
          .filter(Boolean).join(' ').toLowerCase();
        if (botId && profiles.has(key)) {
          profiles.get(key).hay += ' ' + hay;
          continue;
        }
        const row = {target: pane.id, botId, host: host.id || 'localhost', agent: pane.provider || pane.agent || pane.command, name: botName || name, sub, harness, hay};
        if (botId) profiles.set(key, row);
        rows.push(row);
      }
    }
    return rows;
  }
  function renderCandidates() {
    if (!open || side.hidden || side.dataset.view !== 'members') return;
    const memberRefs = new Set(open.members.map(m => m.member_ref));
    const query = search.value.trim();
    const terms = window.TmuxSearch?.tokens(query) || (query ? [query.toLowerCase()] : []);
    const rows = candidates()
      .filter(row => !memberRefs.has(row.target))
      .filter(row => terms.every(term =>
        window.TmuxSearch ? window.TmuxSearch.matches(row.hay, term) : row.hay.includes(term)))
      .slice(0, 40);
    const signature = JSON.stringify([query, rows.map(r => [r.target,r.botId,r.harness,r.name,r.sub]), [...memberRefs]]);
    if (signature === candidateSignature) return;
    candidateSignature = signature;
    const box = el('room-candidates');
    box.replaceChildren(...rows.map(row => {
      const item = button('', () => addMember(row), '添加 ' + row.name + ' 到聊天室', 'room-candidate');
      const labels = element('span', null, 'room-member-labels');
      labels.append(element('strong', row.name), element('small', row.sub));
      item.append(element('span', row.harness, 'room-harness-badge'), labels,
        element('span', '添加', 'room-candidate-add'));
      return item;
    }));
    if (!rows.length)
      box.append(element('p', query ? '没有匹配的窗格或 Bot Chat' : '暂无可添加的窗格或 Bot Chat', 'room-empty'));
  }
  search.addEventListener('input', () => {
    renderCandidates();
    el('room-candidates').scrollTop = 0;
  });
  window.addEventListener('tmuxweb:sidebar-hosts', () => {
    candidateSignature = '';
    renderCandidates();
    if (!side.hidden && side.dataset.view === 'members') syncHarnessHosts();
  });
  const briefs = {
    '协作成员': '先在群里简要说明自己的能力和可以承担的工作，等待明确分工。',
    '项目统筹': '阅读成员名册，梳理团队能力和当前目标，提出分工建议并发到群里。',
    '开发工程师': '负责技术方案、实现和验证。在群里同步进展、结果与阻塞。',
    '评审员': '检查方案和交付物，在群里给出风险、复现步骤和优先级。'
  };
  function briefEditor(scope, role) {
    const box = element('div', null, 'room-brief-editor');
    const preset = element('select'), prompt = element('textarea');
    preset.id = 'room-' + scope + '-preset';
    prompt.id = 'room-' + scope + '-prompt';
    const label = element('label', '角色模板'), title = element('label', '角色提示词');
    label.htmlFor = preset.id;
    title.htmlFor = prompt.id;
    for (const key of Object.keys(briefs)) preset.append(new Option(key, key));
    if (role === 'coordinator') preset.value = '项目统筹';
    prompt.rows = 3;
    prompt.maxLength = 800;
    prompt.required = true;
    preset.onchange = () => { prompt.value = briefs[preset.value]; };
    preset.onchange();
    if (role === 'observer') prompt.value = '仅阅读群内进展，在本会话整理摘要，不在群里发言。';
    box.append(label, preset, title, prompt);
    return box;
  }
  el('room-auto-brief').onchange = event => {
    el('room-default-editor').hidden = !event.target.checked;
  };
  function joinPrompt(role) {
    if (!el('room-auto-brief').checked) return {};
    const value = el('room-join-prompt').value.trim();
    if (!value) throw new Error('请填写角色提示词或取消自动发送');
    return {role_prompt: role === 'observer' ? '仅观察，不在群里发言。' + value.slice(0,780) : value};
  }
  function joinedStatus(data) {
    if (data.setup_error) return '，角色未发送，请在成员行重试：' + data.setup_error;
    return data.setup ? '，角色已排队' : '';
  }
  function editBrief(member) {
    const room = open;
    const row = [...el('room-members').children].find(r => r.dataset.ref === member.member_ref);
    if (!room || !row) return;
    el('room-role-editor')?.remove();
    const form = element('form', null, 'room-brief');
    form.id = 'room-role-editor';
    const note = element('small', '附带当前名册。首次授权读取和发言，观察员只读。');
    note.setAttribute('role', 'status');
    const editor = briefEditor('member', member.role);
    const submit = element('button', '发送角色和名册');
    submit.type = 'submit';
    const actions = element('div', null, 'room-form-actions');
    actions.append(button('取消', () => form.remove()), submit);
    form.append(editor, note, actions);
    row.append(form);
    const input = editor.querySelector('textarea');
    let intent;
    form.onsubmit = async event => {
      event.preventDefault();
      const prompt = input.value.trim();
      if (!prompt || open !== room || !form.isConnected || submit.disabled) return;
      if (intent?.prompt !== prompt) intent = {prompt, client_msg_id: newId()};
      submit.disabled = true;
      note.textContent = '正在分配…';
      try {
        await api(roomPath('/members/brief', room), {...intent, member_ref: member.member_ref, authorize:true});
        if (open !== room || !form.isConnected) return;
        note.textContent = '已排队，可在消息中查看投递状态。';
        submit.textContent = '已排队';
        loadDetail().catch(() => {});
        loadGrants();
        pullMessages();
      } catch (error) {
        note.textContent = error.message;
        submit.disabled = false;
      }
    };
    input.focus();
    form.scrollIntoView({block:'nearest'});
  }
  // Only the human owner can approve a child for this one launch.
  // Never expand the room's persistent coordinator permissions.
  function launchOptions(room, host, agent) {
    const node = window.TmuxSidebar?.hosts?.find(h => h.id === host);
    const limits = room.room.settings?.harness_limits?.hosts || ['localhost'];
    const once = node?.kind === 'fed' && !limits.includes(host) && !limits.includes(node.name);
    const full = el('room-full-access').checked && ['claude','codex','hermes','kimi'].includes(agent);
    if (once && !confirm('仅本次允许在子节点 ' + (node.name || host) +
        ' 创建会话' + (full ? '（YOLO 完整授权）' : '') + '？聊天室的主机授权列表保持不变。')) return null;
    return {full_access: full, ...(once ? {child_once:true} : {})};
  }
  async function addMember(row) {
    const room = open;
    if (!room || room.adding) return;
    const options = row.botId ? launchOptions(room, row.host, row.agent) : {};
    if (!options) return;
    room.adding = true;
    const note = el('room-members-status');
    note.textContent = '正在添加 ' + row.name + '…';
    try {
      const data = await api(roomPath('/members', room), {target: row.target, expected_bot_id: row.botId, ...options, ...joinPrompt()});
      if (open !== room) return;
      await loadDetail();
      if (open !== room) return;
      if (data.setup) loadGrants();
      note.textContent = (data.dedicated_chat ? '已加入房间专属 Chat ' : '已添加 ') + (data.member?.display_name || row.name) + joinedStatus(data);
      pullMessages();
    } catch (error) {
      if (open === room) note.textContent = '添加失败：' + error.message;
    } finally { room.adding = false; }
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

  // Managed access never receives a bearer token. Old manual credentials
  // stay active until the owner explicitly replaces or revokes them.
  const GRANT_OP_LABELS = {read:'读取', send:'发言', join:'加入', leave:'退出',
    invite:'邀请', remove:'移出', resolve:'处理投递', create_room:'创建聊天室', create_harness:'新建会话'};
  const privilegedOps = ['invite','remove','resolve','create_harness'];
  const grantId = g => g.grant_id || g.id;
  function activeAccess(ref) {
    return open.grants.filter(g => g.member_ref === ref && g.active !== false && g.state !== 'revoked');
  }
  function renderAccess() {
    if (!open) return;
    for (const row of el('room-members').children) {
      const member = row._member;
      if (!member) continue;
      const active = activeAccess(member.member_ref);
      const managed = active.some(g => g.managed);
      const grant = row.querySelector('.room-member-grant');
      grant.textContent = open.accessBusy === member.member_ref ? '处理中…'
        : managed ? '已授权' : active.length ? '替换授权' : '授权';
      grant.dataset.active = String(managed);
      grant.disabled = !!open.accessBusy || !open.accessReady;
      grant.ariaLabel = grant.textContent + ' ' + (member.display_name || member.member_ref);
      const edit = row.querySelector('.room-member-access');
      edit.disabled = grant.disabled;
      edit.ariaLabel = '权限设置 ' + (member.display_name || member.member_ref);
      edit.hidden = grant.hidden || managed;
    }
  }
  async function loadGrants() {
    const room = open;
    if (!room || !capabilities(room).can_issue_grants) return;
    const generation = room.accessGeneration = (room.accessGeneration || 0) + 1;
    try {
      const data = await api(roomPath('/grants?active_only=true',room));
      if (open !== room || room.accessGeneration !== generation) return;
      room.grants = data.grants || [];
      room.accessReady = true;
    } catch (error) {
      if (open !== room || room.accessGeneration !== generation) return;
      room.accessReady = false;
      el('room-access-status').textContent = '授权状态读取失败：' + error.message;
    }
    renderAccess();
  }
  function basicOps(member) {
    return ['read','join','leave',...(member.role === 'observer' ? [] : ['send'])];
  }
  function selectGrantTarget(member) {
    if (!open?.accessReady || open.accessBusy) return;
    const active = activeAccess(member.member_ref);
    open.grantTarget = member;
    open.replacing = active.map(grantId);
    const box = el('room-grant-ops');
    const row = [...el('room-members').children].find(row => row._member === member);
    if (row) row.append(box);
    box.hidden = false;
    el('room-grant-ops-title').textContent = (member.display_name || member.member_ref) + ' · 本房间权限';
    const privileged = ['owner','coordinator'].includes(member.role);
    const defaults = new Set(active.length ? active.flatMap(g => g.ops) : basicOps(member));
    const choices = (capabilities().grant_ops || []).filter(op =>
      (!privilegedOps.includes(op) || privileged) && (op !== 'send' || member.role !== 'observer') &&
      (op !== 'create_room' || member.state !== 'invited'));
    el('room-grant-ops-list').replaceChildren(...choices.map(op => {
      const label = element('label', null, 'room-check');
      const check = element('input');
      check.type = 'checkbox';
      check.disabled = op === 'read' || (op === 'join' && member.state === 'invited');
      check.checked = check.disabled || defaults.has(op);
      check.dataset.op = op;
      label.append(check,document.createTextNode(GRANT_OP_LABELS[op] || op));
      return label;
    }));
    el('room-grants').replaceChildren(...active.map(g => {
      const item = element('div', null, 'room-grant');
      item.append(element('small',g.managed ? '自动管理' : '手动授权 · 替换后旧凭证失效'));
      if (capabilities().can_revoke_grants)
        item.append(button('撤销',() => updateAccess(member,null,g),'撤销此授权','room-member-remove'));
      return item;
    }));
    el('room-grant-issue').textContent = active.length ? '应用并替换' : '保存授权';
    box.scrollIntoView({block:'nearest'});
  }
  function closeAccess() {
    if (open) open.grantTarget = null;
    const box = el('room-grant-ops');
    box.hidden = true;
    el('room-grants').replaceChildren();
    el('room-access-status').before(box);
  }
  el('room-grant-cancel').onclick = closeAccess;
  el('room-grant-issue').onclick = () => {
    if (!open?.grantTarget) return;
    const ops = [...el('room-grant-ops-list').querySelectorAll('input:checked')].map(c => c.dataset.op);
    updateAccess(open.grantTarget, ops);
  };
  function grantAccess(member) {
    if (activeAccess(member.member_ref).length) return selectGrantTarget(member);
    closeAccess();
    updateAccess(member,basicOps(member));
  }
  async function updateAccess(member, ops, revoke) {
    const room = open;
    if (!room?.accessReady || room.accessBusy) return;
    room.accessBusy = member.member_ref;
    const status = el('room-access-status');
    status.textContent = '';
    renderAccess();
    try {
      if (revoke) await api(roomPath('/grants/' + encodeURIComponent(grantId(revoke)),room),undefined,'DELETE');
      else await api(roomPath('/access',room),{member_ref:member.member_ref,ops,
        replace:room.grantTarget ? room.replacing : []});
      if (open !== room) return;
      closeAccess();
      status.textContent = (member.display_name || member.member_ref) + (revoke ? ' · 已撤销' : ' · 已授权');
    } catch (error) {
      if (open !== room) return;
      status.textContent = '操作失败：' + error.message;
      status.scrollIntoView({block:'nearest'});
    } finally {
      if (open === room) {
        await Promise.all([loadGrants(),loadDetail().catch(() => {})]);
        if (open === room) { room.accessBusy = ''; renderAccess(); }
      }
    }
  }

  // New harness: agent choices come from the host catalog (the same
  // /api/hosts/<host>/agents the session dialog uses), never typed by hand.
  let catalogRequest = 0;
  window.addEventListener('tmuxweb:bot-deleted', ({detail}) => {
    if (!open || side.dataset.view !== 'members') return;
    if (el('room-harness-host').value === detail.host) loadAgents();
    loadDetail().catch(() => {});
  });
  function syncHarnessHosts(refresh = false) {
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
    } else if (refresh) loadAgents();
  }
  async function loadAgents() {
    const host = el('room-harness-host').value || 'localhost';
    const agentPicker = el('room-harness-agent'), botPicker = el('room-harness-bot');
    const revision = ++catalogRequest;
    const sameHost = agentPicker.dataset.host === host;
    const selected = sameHost ? agentPicker.value : '';
    const bot = sameHost ? botPicker.value : '';
    agentPicker.dataset.host = host;
    agentPicker.replaceChildren(new Option('正在读取 harness…', ''));
    botPicker.replaceChildren(new Option('不绑定', ''));
    agentPicker.disabled = botPicker.disabled = el('room-harness-submit').disabled = true;
    let data;
    try { data = await api('/api/hosts/' + encodeURIComponent(host) + '/agents'); }
    catch (error) { data = {error:error.message}; }
    if (revision !== catalogRequest || (el('room-harness-host').value || 'localhost') !== host) return;
    const agents = data.agents || [];
    botPicker.replaceChildren(new Option('不绑定', ''),
      ...(data.bots || []).map(bot => new Option(
        (bot.name || bot.id) + ' · ' + bot.agent, bot.id || bot.name)));
    if ([...botPicker.options].some(option => option.value === bot)) botPicker.value = bot;
    botPicker.disabled = false;
    function syncProfile() {
      const profile = (data.bots || []).find(b => (b.id || b.name) === botPicker.value);
      const chosen = profile?.agent || selected || agents[0]?.name;
      if (profile) {
        agentPicker.replaceChildren(new Option(harnessName(chosen), chosen));
      } else if (agents.length) {
        agentPicker.replaceChildren(...agents.map(a => new Option(a.label || a.name, a.name)));
        if (agents.some(a => a.name === chosen)) agentPicker.value = chosen;
      } else {
        agentPicker.replaceChildren(new Option(data.error || '这台主机没检测到 harness', ''));
      }
      agentPicker.disabled = !!profile || !agents.length;
      el('room-harness-path').disabled = !!profile;
      el('room-harness-submit').disabled = !agentPicker.value;
    }
    botPicker.onchange = syncProfile;
    syncProfile();
  }
  el('room-harness-host').onchange = loadAgents;
  el('room-harness-form').onsubmit = async event => {
    event.preventDefault();
    const room = open;
    const agent = el('room-harness-agent').value;
    if (!room || !agent) return;
    const host = el('room-harness-host').value || 'localhost';
    const options = launchOptions(room, host, agent);
    if (!options) return;
    const submit = el('room-harness-submit'), note = el('room-members-status');
    submit.disabled = true;
    note.textContent = '正在新建 harness…';
    try {
      const fields = {agent, host, ...options, ...joinPrompt(el('room-harness-role').value),
        role: el('room-harness-role').value || 'member'};
      const name = el('room-harness-name').value.trim();
      const path = el('room-harness-path').value.trim();
      const botId = el('room-harness-bot').value;
      if (name) fields.name = name;
      if (path && !botId) fields.path = path;
      if (botId) fields.bot_id = botId;
      // One idempotency key per intent: a retry with the same fields
      // reuses it; changing fields mints a new intent.
      const fingerprint = JSON.stringify(fields);
      if (room.harnessIntent?.fingerprint !== fingerprint)
        room.harnessIntent = {fingerprint, key: 'web-' + newId()};
      const data = await api(roomPath('/create-harness', room),
        {...fields, idempotency_key: room.harnessIntent.key});
      room.harnessIntent = null;
      if (open !== room) return;
      el('room-harness-name').value = el('room-harness-path').value = '';
      await loadDetail();
      if (open !== room) return;
      if (data.setup) loadGrants();
      note.textContent = (data.dedicated_chat ? '已加入房间专属 Chat' : 'harness 已新建并加入聊天室') + joinedStatus(data);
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
