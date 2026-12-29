/* 等你回答收件箱：亮灯历史 + 未读数（借鉴清单第 7 项，Open WebUI B4）。
 *
 * 借的是 Open WebUI `routers/notifications.py` 的站内 inbox 形状——游标分页
 * （limit=20）、未读数（/inbox/count）、打开即标已读（/inbox/open）——不借
 * 它的实时推送和多用户模型：实时性复用现有轮询节奏（未读数每
 * 30 秒一轮，抽屉打开时当场拉一页），单用户产品也没有 user/群组。
 *
 * 一条记录 = 一次亮灯：pane、标题、亮灯时间、菜单摘要。卡片消失（等到了
 * 回答 / 超时收起）记录还留在历史里，只多一个“已解决”标记。点一条：
 * pane 还在就跳过去（`/?pane=<id>` 的 selectPane），pane 已关闭就在行内
 * 写“该 pane 已关闭”，不导航、不 404 白屏。
 *
 *   TmuxNeedsYouInbox.start({onJump: pane => selectPane(pane)})
 *   TmuxNeedsYouInbox.open()   // 打开抽屉并标已读
 *   TmuxNeedsYouInbox.stop()
 */
(function () {
  const COUNT_MS = 30000;
  const PAGE = 20;
  // 裸 fetch 没有超时：手机网络一抖、请求挂住，抽屉就一直白板。
  // 15 秒还没回来就当失败，让正文区显示原因而不是无限等。
  const API_TIMEOUT_MS = 15000;

  let onJump = null;
  let activity;
  let paneLabel = id => id;
  let visit = 0;
  let pageController = null;
  let timer = null;
  let cursor = null;
  let loading = false;
  let opened = false;
  let readMarked = false;   // 本次打开已标过已读：列表先回来也要把未读点消掉

  function esc(value) {
    return String(value == null ? '' : value)
      .replace(/[&<>"']/g, ch => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[ch]));
  }

  function formatWhen(tsMs) {
    const ms = Number(tsMs);
    if (!ms) return '';
    const date = new Date(ms);
    if (!Number.isFinite(date.getTime())) return '';
    const pad = n => String(n).padStart(2, '0');
    return date.getFullYear() + '-' + pad(date.getMonth() + 1) + '-' + pad(date.getDate())
      + ' ' + pad(date.getHours()) + ':' + pad(date.getMinutes()) + ':' + pad(date.getSeconds());
  }

  // 服务端 summary 为空时的兜底：标题 + 选项 label，和 needs_you_inbox.py
  // 的 menu_summary 同款形状（标题 — 选项1 / 选项2 …）。
  function menuSummary(prompt) {
    if (!prompt) return '';
    const title = String(prompt.title || '').trim();
    const options = (prompt.options || []).slice(0, 12);
    const labels = options.map(option => {
      const label = String(option.label || '').trim();
      if (!label) return '';
      return option.number ? option.number + '. ' + label : label;
    }).filter(Boolean);
    let body = labels.join(' / ');
    if ((prompt.options || []).length > 12) body += ' 等 ' + prompt.options.length + ' 项';
    return [title, body].filter(Boolean).join(' — ') || String(prompt.kind || '等你回答');
  }

  function itemHtml(item, key) {
    const title = item.title || '等你回答';
    const full = item.summary || menuSummary(item);
    const summary = full === title ? '' : full.startsWith(title + ' — ') ? full.slice(title.length + 3) : full;
    const date = new Date(Number(item.created_at) * 1000);
    const when = item.created_at && Number.isFinite(date.getTime()) ?
      (item.observed ? '观测于 ' : '') + '<time datetime="' + date.toISOString() + '" title="' + esc(date.toLocaleString()) + '">' + esc(formatWhen(date.getTime())) + '</time>' : '时间未知';
    const classes = ['inbox-item'];
    if (!item.read_at) classes.push('unread');
    if (!item.pane_alive) classes.push('closed');
    const status = !item.pane_alive ? '<span class="inbox-closed">该 pane 已关闭</span>'
      : (item.resolved_at ? '<span class="inbox-resolved">已解决</span>' : key ? '<span class="inbox-go">前往处理 ›</span>' : '');
    return '<button type="button" class="' + classes.join(' ') + '"'
      + (key ? ' data-inbox-key="' + esc(key) + '"' : '')
      + ' data-id="' + esc(item.id) + '" data-pane="' + esc(item.pane_id) + '"'
      + ' data-revision="' + esc(item.revision || '') + '"'
      + ' data-alive="' + (item.pane_alive ? '1' : '0') + '">'
      + '<span class="inbox-dot" aria-hidden="true"></span>'
      + '<span class="inbox-main"><span class="inbox-title">' + esc(title) + '</span>'
      + (summary ? '<span class="inbox-summary">' + esc(summary) + '</span>' : '')
      + '<span class="inbox-meta">' + [esc(paneLabel(item.pane_id)),when].filter(Boolean).join(' · ') + ' ' + status + '</span>'
      + '<span class="inbox-note" hidden></span></span></button>';
  }

  function drawer() { return document.getElementById('inbox-drawer'); }
  function backdrop() { return document.getElementById('inbox-backdrop'); }
  function list() { return document.getElementById('inbox-list'); }
  function badge() { return document.getElementById('inbox-badge'); }

  function setBadge(count) {
    const node = badge();
    if (!node) return;
    const n = Number(count) || 0;
    const trigger = document.getElementById('inbox-button');
    if (trigger) trigger.title = n ? '待处理 · ' + n + ' 项' : '待办与动态';
    node.hidden = n <= 0;
    node.textContent = n > 99 ? '99+' : String(n);
  }

  function setStatus(text) {
    const node = document.getElementById('inbox-status');
    if (node) node.textContent = text || '';
  }

  // 正文区状态行：载入中 / 没载入必须写在这里，只放底部小字用户看不见，
  // 抽屉看起来就是一张白板（手机截图那次就是这个样子）。
  function setBodyState(text) {
    const node = document.getElementById('inbox-state');
    if (!node) return;
    node.textContent = text || '';
    node.hidden = !text;
  }

  async function api(path, options, requestController) {
    const controller = requestController || (typeof AbortController !== 'undefined' ? new AbortController() : null);
    const timer = controller ? setTimeout(() => controller.abort(), API_TIMEOUT_MS) : 0;
    try {
      const response = await fetch(path, Object.assign(
        {credentials: 'same-origin'},
        controller ? {signal: controller.signal} : {},
        options || {}));
      if (response.status === 401) { location = '/login'; throw new Error('登录失效'); }
      if (!response.ok) {
        let detail = {};
        try { detail = await response.json(); } catch (_error) {}
        throw new Error(detail.detail || ('HTTP ' + response.status));
      }
      return response.json();
    } catch (error) {
      if (error && error.name === 'AbortError') {
        throw new Error('请求超时（15 秒），请检查网络后重试');
      }
      throw error;
    } finally {
      if (timer) clearTimeout(timer);
    }
  }

  let countRequest = 0;
  async function refreshCount() {
    if (document.hidden) return;
    const request = ++countRequest;
    try {
      const data = await api('/api/needs-you/inbox/count');
      if (request === countRequest) setBadge(data.count);
    } catch (_error) {
      // 网络抖动：角标保持旧值，下一轮再说
    }
  }

  // 标已读和拉列表是并行的，列表可能先回来：行按 read_at 渲染时会带上
  // 未读点；标已读一成功就把已渲染行的点消掉，跟角标一致。
  function clearUnreadDots() {
    const box = list();
    if (!box || !box.querySelectorAll) return;
    box.querySelectorAll('.inbox-item.unread').forEach(row => {
      if (row.classList) row.classList.remove('unread');
    });
  }

  let states = [], observedAt = 0, terms = [];
  function matches(...fields) {
    if (!terms.length) return true;
    const text = fields.join(' ').toLowerCase();
    return terms.every(term => window.TmuxSearch.matches(text, term));
  }

  // Search the current category in memory. Filter the fleet before paging,
  // and keep live question buttons mounted across refreshes and filter edits.
  function filterRows() {
    if (!opened || !document.getElementById('inbox-search')) return;
    let visible = 0;
    for (const row of list().querySelectorAll('[data-inbox-key]')) {
      row.hidden = !matches(row.dataset.pane, row.textContent, row.dataset.inboxKey);
      if (!row.hidden) visible++;
    }
    document.getElementById('inbox-pending-title').hidden = !visible;
    activity?.filter();
    const section = drawer().querySelector('.inbox-list > section:not([hidden])');
    const info = document.getElementById('inbox-matches');
    info.hidden = !terms.length;
    if (!terms.length || !section) return;
    const total = section.querySelectorAll('.task-row:not([hidden]),[data-inbox-key]:not([hidden])').length +
      [...section.querySelectorAll('[data-match-count]')].reduce((n,el)=>n+Number(el.dataset.matchCount),0);
    const partial = section.id === 'inbox-pending-section' && cursor;
    info.textContent = (total ? '匹配 ' + total + ' 条' : '没有匹配项') + (partial ? ' · 下方可加载更多' : '');
  }

  function search() {
    const input = document.getElementById('inbox-search');
    terms = window.TmuxSearch.tokens(input.value);
    activityPages.clear();
    drawer().querySelector('.inbox-list').scrollTop = 0;
    renderActivity();
  }

  let pendingPanes = new Set();
  let activityMarkup = '';
  const activityPages = new Map();
  let pendingMarkup = new Map();
  let pressedRequest = null;
  const acknowledged = new Map();
  const marking = new Set();

  function renderActivity() {
    const box = document.getElementById('inbox-activity');
    if (!box || !opened) return;
    const done = [], working = [];
    for (const pane of states) {
      if ((!pane.provider && pane.status_source !== 'script' && !pane.completion_id) || pane.needs_input || pendingPanes.has(pane.id)) continue;
      const completed = pane.completion_id && acknowledged.get(pane.id) !== pane.completion_id;
      const stamp = completed ? pane.finished_at : observedAt;
      if (terms.length && !matches(pane.id,paneLabel(pane.id),pane.title,pane.target,pane.provider,
          completed ? '完成未读' : '工作中', formatWhen(stamp*1000))) continue;
      if (completed) done.push(pane);
      else if (pane.status === 'busy' && ['session', 'script'].includes(pane.status_source)) working.push(pane);
    }
    done.sort((a,b) => b.finished_at - a.finished_at);
    const collapsed = new Set([...box.querySelectorAll('details:not([open])')].map(el=>el.dataset.type));
    const sections = [['done','完成未读',done],['working','工作中',working]];
    const html = sections.filter(([, ,panes]) => panes.length).map(([type,name,panes]) => {
      const last = Math.ceil(panes.length / PAGE) - 1;
      const page = Math.min(last,activityPages.get(type) || 0);
      activityPages.set(type,page);
      const rows = panes.slice(page * PAGE,(page + 1) * PAGE).map(pane => itemHtml({
        pane_id:pane.id, pane_alive:true, title:pane.title || pane.target || pane.id,
        summary:pane.provider, created_at:type === 'done' ? pane.finished_at : observedAt, observed:type === 'working',
        read_at:type === 'working' ? 1 : null
      })).join('');
      const controls = last ? '<nav class="inbox-pages" aria-label="' + name + '分页">' +
        resultPageButton(type,-1,name,'上一页',page === 0) + '<small>' + (page+1) + ' / ' + (last+1) + '</small>' +
        resultPageButton(type,1,name,'下一页',page === last) + '</nav>' : '';
      return '<details class="inbox-group" data-type="'+type+'" data-match-count="'+panes.length+'"'+
        (collapsed.has(type) && !terms.length ? '' : ' open')+'><summary>'+name+' <small>'+panes.length+
        '</small></summary>'+rows+controls+'</details>';
    }).join('');
    if (html !== activityMarkup) {
      const focus = box.contains(document.activeElement) ? document.activeElement : null;
      box.innerHTML = activityMarkup = html;
      if (focus) {
        let next = [...box.querySelectorAll('[data-pane]')].find(n => n.dataset.pane === focus.dataset.pane);
        if (focus.dataset.resultPage) {
          const button = [...box.querySelectorAll('[data-result-page]')].find(n =>
            n.dataset.resultPage === focus.dataset.resultPage && n.dataset.step === focus.dataset.step);
          next = button?.disabled ? button.parentElement.querySelector('button:enabled') : button;
        }
        (next || drawer().querySelector('[data-inbox-tab="results"]')).focus({preventScroll:true});
      }
    }
    filterRows();
    if (!document.getElementById('inbox-state').hidden) return;
    document.getElementById('inbox-empty').hidden = !!pendingPanes.size;
  }

  function resultPageButton(type,step,name,caption,disabled) {
    return '<button type="button" data-result-page="' + type + '" data-step="' + step +
      '" aria-label="' + name + ' · ' + caption + '"' + (disabled ? ' disabled' : '') + '>' + caption + '</button>';
  }

  function setStates(panes, observed = 0) {
    observedAt = observed || Date.now()/1000;
    states = panes;
    const byId = new Map(panes.map(s => [s.id, s.completion_id]));
    for (const [pane, id] of acknowledged) {
      if (byId.get(pane) !== id) acknowledged.delete(pane);
    }
    renderActivity();
  }

  async function viewed(paneId) {
    const id = states.find(s => s.id === paneId)?.completion_id;
    if (!id || opened || document.hidden || marking.has(id) || acknowledged.get(paneId) === id) return;
    marking.add(id);
    try {
      await api('/api/needs-you/completions/' + encodeURIComponent(id) + '/read', {method:'POST'});
      acknowledged.set(paneId, id);
      renderActivity();
    } catch (_error) { /* A later view can retry the same completion. */ }
    finally { marking.delete(id); }
  }

  let reloadPending = false, formRetry = 0;
  function noticeChanged() {
    refreshCount();
    if (!opened) return;
    if (loading) reloadPending = true;
    else loadPage(null);
  }

  function renderPending(box, items, append) {
    const next = new Map();
    for (const item of items) {
      const requests = item.requests?.length ? item.requests.map(r => ({...item,...r,summary:''})) : [item];
      for (const row of requests) {
        // A live request can first arrive without a persisted inbox ID.
        const key = JSON.stringify([row.pane_id, row.request_id || '', row.revision || '', row.request_id ? '' : row.id]);
        if (!next.has(key) && !(append && pendingMarkup.has(key))) next.set(key, itemHtml(row, key));
      }
    }
    if (append) {
      box.insertAdjacentHTML('beforeend', [...next.values()].join(''));
      for (const [key, html] of next) pendingMarkup.set(key, html);
      return;
    }
    if (!box.firstElementChild) {
      box.innerHTML = [...next.values()].join('');
      pendingMarkup = next;
      return;
    }
    // Keep the exact hit target for a pointer or Space held across a sibling refresh.
    const rows = new Map([...box.children].map(row => [row.dataset.inboxKey, row]));
    const focused = box.contains(document.activeElement) ? document.activeElement.closest('[data-inbox-key]') : null;
    for (const [key, row] of rows) if (!next.has(key)) row.remove();
    let anchor = box.firstElementChild;
    for (const [key, html] of next) {
      let row = rows.get(key);
      if (!row || pendingMarkup.get(key) !== html) {
        const template = document.createElement('template');
        template.innerHTML = html;
        const fresh = template.content.firstElementChild;
        if (!row) row = fresh;
        else {
          row.className = fresh.className;
          row.dataset.id = fresh.dataset.id;
          row.dataset.alive = fresh.dataset.alive;
          for (const selector of ['.inbox-title','.inbox-summary','.inbox-meta']) {
            const old = row.querySelector(selector), updated = fresh.querySelector(selector);
            if (!updated) old?.remove();
            else if (!old) row.querySelector('.inbox-meta').before(updated);
            else if (!old.isEqualNode(updated)) old.replaceWith(updated);
          }
        }
      }
      if (row !== anchor) box.insertBefore(row, anchor);
      anchor = row.nextElementSibling;
    }
    pendingMarkup = next;
    if (focused && document.activeElement !== focused) {
      (focused.isConnected ? focused : drawer().querySelector('[data-inbox-tab="pending"]')).focus({preventScroll:true});
    }
  }

  async function loadPage(before) {
    if (loading) return;
    const box = list();
    if (!box) return;
    loading = true;
    const currentVisit = visit;
    pageController = typeof AbortController !== 'undefined' ? new AbortController() : null;
    const retry = document.getElementById('inbox-retry');
    if (retry) retry.hidden = true;
    setStatus('载入中…');
    if (!before && !box.firstElementChild) {
      const empty = document.getElementById('inbox-empty');
      if (empty) empty.hidden = true;
      setBodyState('载入中…');
    }
    try {
      const query = '?limit=' + PAGE + (before ? '&before=' + encodeURIComponent(before) : '');
      const data = await api('/api/needs-you/inbox' + query, {}, pageController);
      if (currentVisit !== visit) return;
      clearTimeout(formRetry);
      if (!before && opened && data.refresh_requests) {
        formRetry = setTimeout(() => { if (opened && !document.hidden) loadPage(null); }, 1500);
      }
      if (!before) pendingPanes.clear();
      for (const item of data.items || []) pendingPanes.add(item.pane_id);
      const empty = document.getElementById('inbox-empty');
      if (empty) empty.hidden = !!(before || data.items?.length);
      renderPending(box, data.items || [], !!before);
      cursor = data.next_cursor || null;
      const more = document.getElementById('inbox-more');
      if (more) more.hidden = !cursor;
      if (readMarked) clearUnreadDots();
      setBodyState('');
      // 这个抽屉只列"现在还开着"的；回答过的留在历史里（/api/needs-you/inbox?history=1），
      // 不在这里占位 —— 以前把历史全列出来，看起来就像铃铛在乱报警。
      setStatus('');
      renderActivity();
    } catch (error) {
      if (currentVisit !== visit) return;
      if (retry && !before) retry.hidden = false;
      setStatus('没载入：' + error.message);
      // 翻页失败列表里已有内容，正文区不用再写一遍；首屏失败必须写在这里。
      if (!before) setBodyState('没载入：' + error.message);
    } finally {
      if (currentVisit === visit) {
        pageController = null;
        loading = false;
        if (reloadPending) {
          reloadPending = false;
          if (opened) loadPage(null);
        }
      }
    }
  }

  // 打开即标已读（Open WebUI /inbox/open 的语义），但只管发、不等：
  // 标已读挂住不能挡着看列表，失败不挡着看列表，角标下一轮轮询再对。
  async function markRead() {
    const currentVisit = visit;
    try {
      const request = ++countRequest;
      const data = await api('/api/needs-you/inbox/open', {method: 'POST'});
      if (request === countRequest) setBadge(data.count);
      if (currentVisit !== visit) return;
      readMarked = true;
      clearUnreadDots();
    } catch (_error) {
      // 标已读失败不挡着看列表：角标下一轮轮询再对
    }
  }

  function placeDrawer() {
    const node = drawer();
    if (!opened || !node?.showModal) return;
    // The CSS hides the backdrop when the drawer fits beside the chat.
    const modal = getComputedStyle(backdrop()).display !== 'none';
    if (node.open && node.matches(':modal') === modal) return;
    const focused = node.contains(document.activeElement) ? document.activeElement : null;
    if (node.open) node.close();
    if (modal) node.showModal();
    else node.show();
    (focused || node.querySelector('[aria-pressed="true"]'))?.focus({preventScroll:true});
  }

  async function open() {
    const node = drawer();
    if (!node || opened) return;
    visit++;
    opened = true;
    document.getElementById('inbox-button')?.setAttribute?.('aria-expanded','true');
    node.hidden = false;
    const shade = backdrop();
    if (shade) shade.hidden = false;
    placeDrawer();
    // 标已读和拉列表并行：以前先 await 标已读再拉列表，手机网络一抖、
    // 标已读请求挂住，列表就永远不拉，抽屉只有静态标题栏。
    const searchField = document.getElementById('inbox-search');
    if (searchField) searchField.value = '';
    terms = [];
    activity?.open();
    cursor = null;
    activityPages.clear();
    pendingMarkup.clear();
    pressedRequest = null;
    if (list()) list().innerHTML = '';
    pendingPanes.clear();
    const more = document.getElementById('inbox-more');
    if (more) more.hidden = true;
    readMarked = false;
    markRead();
    await loadPage(null);
  }

  function close() {
    if (!opened) return;
    visit++;
    opened = false;
    document.getElementById('inbox-button')?.setAttribute?.('aria-expanded','false');
    clearTimeout(formRetry);
    pageController?.abort();
    pageController = null;
    loading = reloadPending = false;
    const node = drawer();
    if (node?.open) node.close();
    if (node) node.hidden = true;
    const shade = backdrop();
    if (shade) shade.hidden = true;
    activity?.close();
  }

  function onListClick(event) {
    const row = event.target.closest ? event.target.closest('[data-pane]') : null;
    if (!row) return;
    const pane = row.getAttribute('data-pane');
    const alive = row.getAttribute('data-alive') === '1';
    if (!alive) {
      // pane 已关闭：行内体面说明，不导航，不 404。
      const note = row.querySelector('.inbox-note');
      if (note) {
        note.textContent = '该 pane 已关闭，无法跳转；记录保留在这里备查。';
        note.hidden = false;
      }
      return;
    }
    close();
    if (onJump) { window.TmuxNativeForm?.focusRequest(pane, row.getAttribute('data-revision')); onJump(pane); viewed(pane); }
  }

  function start(options) {
    onJump = (options && options.onJump) || null;
    paneLabel = options?.label || (id => id);
    if(options?.api && document.getElementById('inbox-result-section')){
      activity=window.TmuxRelayActivity?.mount({...options,close,formatWhen,matches,filterRows,searching:()=>terms.length>0});
    }
    const input = document.getElementById('inbox-search');
    if (input) {
      input.addEventListener('input',search);
      input.addEventListener('keydown',event=>{
        if (event.key !== 'Escape' || !input.value) return;
        event.preventDefault();
        event.stopPropagation();
        input.value = '';
        search();
      });
    }
    const node = drawer();
    node?.addEventListener('cancel', event => { event.preventDefault(); close(); });
    node?.addEventListener('click', event => {
      if (event.target !== node || !node.matches(':modal')) return;
      const r = node.getBoundingClientRect();
      if (event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom) close();
    });
    window.matchMedia?.('(min-width:1180px)').addEventListener('change', placeDrawer);
    document.addEventListener('tmuxweb:theme', placeDrawer);
    const retry = document.getElementById('inbox-retry');
    if (retry) retry.onclick = () => loadPage(null);
    const button = document.getElementById('inbox-button');
    if (button) button.onclick = () => { if (opened) close(); else open(); };
    const closeButton = document.getElementById('inbox-close');
    if (closeButton) closeButton.onclick = close;
    const shade = backdrop();
    if (shade) shade.onclick = close;
    const more = document.getElementById('inbox-more');
    if (more) more.onclick = () => loadPage(cursor);
    const box = list();
    box?.addEventListener('pointerdown', event => {
      if (event.isPrimary) pressedRequest = event.target.closest('[data-inbox-key]')?.dataset.inboxKey;
    });
    box?.addEventListener('click', event => {
      const key = pressedRequest;
      pressedRequest = null;
      const target = event.target.closest('[data-inbox-key]');
      // A touch browser may synthesize click on the replacement under the finger.
      if (event.detail && key && target?.dataset.inboxKey !== key) {
        if (target && document.activeElement === target) {
          drawer().querySelector('[data-inbox-tab="pending"]').focus({preventScroll:true});
        }
        return;
      }
      onListClick(event);
    });
    document.getElementById('inbox-activity')?.addEventListener('click', event => {
      const button = event.target.closest('[data-result-page]');
      if (!button) { onListClick(event); return; }
      const type = button.dataset.resultPage;
      activityPages.set(type,(activityPages.get(type) || 0) + Number(button.dataset.step));
      renderActivity();
    });
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape' && opened && (!node?.open || node.contains(event.target))) close();
    });
    if (timer) clearInterval(timer);
    timer = setInterval(refreshCount, COUNT_MS);
    document.addEventListener('visibilitychange', () => { if (!document.hidden) refreshCount(); });
    refreshCount();
  }

  function stop() {
    if (timer) clearInterval(timer);
    timer = null;
    close();
  }

  window.TmuxNeedsYouInbox = {start, stop, open, close, setStates, viewed, refreshCount, noticeChanged, itemHtml, formatWhen, menuSummary};
})();
