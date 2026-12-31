// Loaded only from the owner's external bot settings. No mailbox consumption here.
const labels = {
  queued:'排队中', running:'执行中', succeeded:'已成功', failed:'失败', cancelled:'已取消',
  archived:'已归档', pending:'待领取', claimed:'已领取', replied:'已回复', delivered:'已取走',
  submitted:'已提交', dispatching:'投递中', waiting:'等待答复', uncertain:'投递未确认',
  ready:'已回复', revoked:'授权已撤销', target_changed:'目标已变更', invalid_reply:'答复无效',
};
const reasons = {
  'grant revoked':'授权已撤销', 'busy or binding unavailable':'目标忙碌或会话绑定不可用',
  'verification unavailable':'暂时无法核验投递', busy:'目标忙碌', earlier_task:'前序任务未结束', earlier_task_stale:'前序任务回执超时',
  awaiting_dispatch:'等待投递', awaiting_receipt:'等待接单', stale_heartbeat:'心跳超时',
  stale_receipt:'接单超时', uncertain:'投递未确认', dispatching:'投递中', revoked:'授权已撤销',
};
const stamp = value => new Date(value*1000).toLocaleString('zh-CN', {hour12:false});

function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}

function summary(item, name) {
  const head = el('summary');
  const line = el('span', undefined, 'ba-line');
  const route = item.kind === 'mail' ? item.target+' → '+name : name+' → '+item.target;
  const badge = el('span', labels[item.status] || item.status, 'ba-state');
  badge.dataset.state = item.status;
  line.append(el('strong',route), badge);
  if (item.notice) line.append(el('span','回执'+labels[item.notice.status], 'ba-state'));
  if (item.queue_position && item.status === 'queued') line.append(el('span','队列第 '+item.queue_position+' 位'));
  if (!item.stale && item.blocking_reason) line.append(el('span',reasons[item.blocking_reason] || item.blocking_reason));
  if (item.stale) line.append(el('span',item.heartbeat_at?'心跳超时':'接单超时','ba-warning'));
  const meta = [stamp(item.created),item.request_id];
  if (item.chat_id) meta.push(item.chat_id);
  head.append(line, el('span',item.text || '历史记录未保存正文','ba-preview'), el('small', meta.join(' · ')));
  return head;
}

function details(item) {
  const body = el('div', undefined, 'ba-body');
  const mail = item.notice || (item.kind === 'mail' ? item : {});
  const timeline = el('ol');
  const events = [[item.created,item.kind==='job'?'建单':item.kind==='send'?'发送':'进入信箱'],
    [item.dispatched,'开始投递'],[item.started,'执行方接单'],[item.heartbeat_at,'最近心跳'],
    [item.kind==='job' && ['succeeded','failed','cancelled'].includes(item.status) && item.updated,labels[item.status]],
    [item.notice?.created,'回执进入信箱'], [mail.notified,'邮件已受理'],[mail.delivered,'信箱已取件'],
    [mail.archived,'通知归档'],[mail.claimed,'机器人领取'],[mail.answered,'机器人回复']];
  for (const [at,title] of events.filter(([at])=>at).sort((a,b)=>a[0]-b[0])) {
    timeline.append(el('li',stamp(at)+' · '+title));
  }
  body.append(timeline);
  const fields = el('dl');
  const add = (key,value) => {
    if (value != null && value !== '') fields.append(el('dt',key),el('dd',value));
  };
  add('请求编号',item.request_id);
  add('会话 ID',item.chat_id);
  add('当前进度',reasons[item.blocking_reason] || item.blocking_reason);
  if (mail.status === 'pending') add('信箱',mail.claimed?'领取已过期，等待重新领取':'等待机器人领取');
  if (mail.status === 'claimed' && mail.claim_until) add('领取有效期至',stamp(mail.claim_until));
  if (mail.handoff) add('回传',mail.handoff);
  if (item.kind === 'job' && !item.notice && ['succeeded','failed','cancelled'].includes(item.status)) {
    add('回执','暂无匹配的信箱记录');
  }
  add(item.kind === 'job'?'任务':'消息',item.text);
  add('答复',item.reply);
  add('错误',item.error);
  add('退出码',item.exit_code);
  add('产物',item.artifact);
  add('SHA-256',item.sha256);
  add('状态文件',item.status_file);
  add('备注',item.notes);
  body.append(fields);
  return body;
}

export function mount(root, name, api) {
  root.className = 'ts-card ts-activity';
  root.innerHTML = `
    <search>
      <input type="search" placeholder="会话 ID、任务编号、目标或关键词" aria-label="搜索交互记录" maxlength="200" autocomplete="off">
      <select class="ts-select" aria-label="筛选状态">
        <option value="">全部状态</option><option value="queued">排队中</option>
        <option value="running">执行中</option><option value="stale">心跳或接单超时</option>
        <option value="succeeded">已成功</option><option value="failed">失败</option>
        <option value="cancelled">已取消</option><option value="pending">待领取</option>
        <option value="claimed">已领取</option><option value="replied">已回复</option>
        <option value="message">往来消息</option><option value="archived">已归档通知</option>
      </select>
      <button type="button" class="ts-btn" data-refresh>刷新</button>
    </search>
    <p class="ts-hint" role="status"></p>
    <section aria-label="交互记录与任务"></section>
    <button type="button" class="ts-btn" data-more hidden>更早的记录</button>`;
  const $ = selector => root.querySelector(selector);
  const search = $('input'), state = $('select'), list = $('section'), more = $('[data-more]');
  const status = $('[role=status]');
  const url = '/api/ext-bots/'+encodeURIComponent(name)+'/activity';
  let controller, debounce, cursor, busy = false, page = 0;
  const read = (payload,signal) => api(url,{method:'POST',signal,headers:{'Content-Type':'application/json'},
    body:JSON.stringify(payload)});
  function card(item, signal) {
    const row = el('details');
    row.append(summary(item,name));
    row.addEventListener('toggle',async () => {
      if (!row.open || row.dataset.loaded) return;
      row.dataset.loaded = '1';
      const note = el('p','读取中…','ts-hint');
      row.append(note);
      try {
        const data = await read({item:item.key},signal);
        if (signal.aborted) return;
        const fresh = summary(data.item,name);
        row.firstElementChild.replaceChildren(...fresh.childNodes);
        note.replaceWith(details(data.item));
      } catch (error) {
        note.textContent = '读取失败，收起后重试 · '+error.message;
        delete row.dataset.loaded;
        row.addEventListener('toggle',()=>note.remove(),{once:true});
      }
    });
    return row;
  }
  async function load(append=false, quiet=false) {
    clearTimeout(debounce);
    if (!append) {
      controller?.abort();
      controller = new AbortController();
    }
    const {signal} = controller;
    busy = true;
    more.disabled = true;
    if (!quiet) status.textContent = '读取中…';
    try {
      const data = await read({search:search.value.trim(),state:state.value,...(append?cursor:{})},signal);
      if (signal.aborted || (quiet && list.querySelector('details[open], :focus'))) return;
      if (!append) {list.replaceChildren();page=0;}
      page++;
      const last = data.items.at(-1);
      if (last) cursor = {before:last.created,tie:last.key};
      list.append(...data.items.map(item=>card(item,signal)));
      more.hidden = !data.more;
      status.textContent = list.childElementCount ? '近 7 天及未结束任务 · 按创建时间倒序' : '近 7 天及未结束任务中没有匹配记录';
    } catch (error) {
      if (!signal.aborted) status.textContent = '读取失败，请刷新 · '+error.message;
    } finally {
      if (!signal.aborted) {busy=false;more.disabled=false;}
    }
  }
  function filter() {
    controller?.abort();
    page = 0;
    list.replaceChildren();
    more.hidden = true;
    status.textContent = '搜索中…';
    clearTimeout(debounce);
    debounce = setTimeout(()=>load(),300);
  }
  search.addEventListener('input',filter);
  search.addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.isComposing){e.preventDefault();load();}});
  state.onchange = filter;
  $('[data-refresh]').onclick = ()=>load();
  more.onclick = ()=>load(true);
  const timer = setInterval(()=>{
    if (!document.hidden && !busy && !search.value && page===1 && !list.querySelector('details[open], :focus')
        && root.parentElement?.scrollTop===0 && root.getClientRects().length) load(false,true);
  },20000);
  root.addEventListener('settings-close',()=>{
    controller?.abort();
    clearTimeout(debounce);
    clearInterval(timer);
  },{once:true});
  load();
}
