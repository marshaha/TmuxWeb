/* Poll job state without replacing the host picker, CLI rows or focused controls. */
window.mountHarnessMaintenance = function (api) {
  const byId = id => document.getElementById(id);
  const panel = byId('harness-panel'), hostSelect = byId('harness-host'), rows = byId('harness-rows');
  const notice = byId('harness-status'), refresh = byId('harness-refresh'), all = byId('harness-all');
  const jobStatus = byId('harness-job'), log = byId('harness-log'), batchStatus = byId('harness-batch');
  const progress = byId('harness-progress'), results = byId('harness-results');
  const resumable = new Set(['codex', 'claude', 'hermes', 'kimi']);
  const controls = new Map(), pending = new Set();
  let hosts = [], visible = '', data = null, generation = 0, timer = 0, available = [];
  const post = body => ({method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)});
  const host = () => hosts.find(h => h.id === hostSelect.value);
  const url = id => '/api/hosts/'+encodeURIComponent(id)+'/harnesses';
  const label = pane => (pane.number ? '#'+pane.number+' · ' : '')+(pane.custom_name||pane.name||pane.title||pane.session||pane.id);
  const text = (node, value) => { if (node.textContent !== value) node.textContent = value; };
  function element(tag, title='') {
    const node = document.createElement(tag);
    node.textContent = title;
    return node;
  }
  function options(select, entries) {
    if (entries.length === select.length && entries.every(([v,l],i) =>
      select.options[i].value === v && select.options[i].text === l)) return;
    const old = select.value;
    select.replaceChildren(...entries.map(([v,l]) => new Option(l,v)));
    if (entries.some(([v]) => v === old)) select.value = old;
  }
  function button(title) {
    const node = element('button', title);
    node.className = 'chip-btn';
    return node;
  }
  async function action(run) {
    const id = visible;
    if (pending.has(id)) return;
    pending.add(id);
    text(notice, '正在提交…');
    render();
    try {
      const response = await run();
      if (id === visible) {
        notice.replaceChildren();
        if (response.session_id) {
          notice.append('已接回会话 '+response.session_id+' · ');
          const link = element('a','打开原对话');
          link.href = '/?pane='+encodeURIComponent(response.target);
          notice.append(link);
        }
      }
    } catch (error) {
      if (id === visible) text(notice, error.message);
    } finally {
      pending.delete(id);
      if (id === visible) await load();
    }
  }
  function batch(panes) {
    const current = host();
    if (!panes.length || !confirm('在 '+(current.name||current.id)+' 重启 '+panes.length+
      ' 个会话并接回原对话？忙碌或无法核对身份的窗格将跳过。')) return;
    const targets = panes.map(p => ({pane:p.id.split('~').pop(),provider:p.provider,pid:String(p.pane_pid||'')}));
    action(() => api(url(current.id)+'/restart-batch',post({panes:targets})));
  }
  function makeRow(item) {
    const row = element('div'), version = element('span'), upgrade = button('升级');
    const select = element('select'), restart = button('重启续聊');
    row.className = 'harness-row';
    select.setAttribute('aria-label',item.name+' 对话');
    row.append(element('strong',item.name),version,upgrade,select,restart);
    rows.append(row);
    const control = {row,version,upgrade,select,restart,panes:[],item};
    upgrade.onclick = () => {
      const current = host(), cli = control.item;
      if (confirm('在 '+(current.name||current.id)+' 升级 '+cli.name+' '+cli.version+'？'))
        action(() => api(url(current.id),post({name:cli.name,version:cli.version})));
    };
    restart.onclick = () => {
      if (select.value === '*') return batch(control.panes);
      const pane = control.panes.find(p => p.id === select.value);
      if (!pane || !confirm('重启 '+label(pane)+' 并接回原对话？终端滚动记录会清空。')) return;
      action(async () => ({...await api('/api/panes/'+encodeURIComponent(pane.id)+'/restart-resume',post({})),target:pane.id}));
    };
    return control;
  }
  function render() {
    if (!data || !host()) return;
    const job = data.job || {}, task = data.batch || {};
    const locked = pending.has(visible) || data.can_manage === false || job.running || task.running;
    const installed = data.items.filter(item => item.installed);
    const panes = (host().panes || []).filter(p => resumable.has(p.provider) &&
      (p.id.startsWith(visible+'~') || visible === 'localhost') && /^%\d+$/.test(p.id.split('~').pop()) && p.id.split('~').length <= 2);
    available = panes;
    for (const [name, control] of controls) {
      if (!installed.some(item => item.name === name)) {control.row.remove(); controls.delete(name);}
    }
    for (const item of installed) {
      if (!controls.has(item.name)) controls.set(item.name, makeRow(item));
      const c = controls.get(item.name);
      c.item = item;
      c.panes = panes.filter(p => p.provider === item.name);
      text(c.version,item.version || '版本未知');
      text(c.upgrade,item.upgrade ? '升级' : '手动升级');
      c.upgrade.disabled = Boolean(locked || !item.upgrade);
      const entries = c.panes.map(p => [p.id,label(p)]);
      if (entries.length > 1) entries.push(['*','全部 '+item.name+' 会话（'+entries.length+'）']);
      options(c.select,entries);
      c.restart.hidden = c.select.hidden = !entries.length;
      c.restart.disabled = c.select.disabled = Boolean(locked);
    }
    all.disabled = Boolean(locked || !available.length);
    text(all,'全部重启续聊'+(available.length?'（'+available.length+'）':''));
    const seconds = Math.max(0, Math.floor(Date.now()/1000-(job.started || Date.now()/1000)));
    const phase = {queued:'等待执行',check:'检查安装',install:'运行升级命令',verify:'核对新版本',failed:'升级失败'};
    text(jobStatus,job.running ? job.name+' · '+(phase[job.phase]||'正在升级')+' · '+seconds+' 秒' :
      job.error || (job.current ? job.name+'：'+job.previous+' → '+job.current :
        data.can_manage === false ? '此节点授权仅可查看版本' : installed.length ? '' : '未发现已安装的 CLI'));
    text(log, job.output || '');
    log.hidden = !job.output;
    progress.hidden = !task.total;
    const done = task.done || 0, outcomes = task.results || [];
    if (task.total) {progress.max = task.total; progress.value = done;}
    const counts = status => outcomes.filter(r => r.status === status).length;
    const paneNames = new Map(panes.map(p => [p.id.split('~').pop(),label(p)]));
    text(batchStatus,task.total ? '已处理 '+done+'/'+task.total+' · 已续聊 '+counts('resumed')+
      ' · 跳过 '+counts('skipped')+' · 失败 '+counts('failed')+
      (task.active?' · 正在处理 '+(paneNames.get(task.active)||task.active):'') : '');
    text(results,outcomes.filter(r => r.status !== 'resumed').map(r =>
      (paneNames.get(r.pane)||r.pane)+' · '+r.detail).join('\n'));
    results.hidden = !results.textContent;
  }
  async function load(force=false) {
    const seq = ++generation, current = host();
    clearTimeout(timer);
    if (!panel.open || document.hidden || !current) return;
    if (visible !== current.id) {
      visible = current.id; data = null; available = []; controls.clear(); rows.replaceChildren();
      text(notice,'正在读取版本…'); text(jobStatus,''); text(batchStatus,'');
      log.hidden = results.hidden = progress.hidden = true; all.disabled = true;
    }
    try {
      const next = await api(url(current.id)+(force?'?refresh=1':''));
      if (seq !== generation || !panel.open) return;
      if (!data || notice.dataset.readError) {text(notice,''); delete notice.dataset.readError;}
      data = next;
      render();
    } catch (error) {
      if (seq !== generation || !panel.open) return;
      notice.dataset.readError = '1'; text(notice,error.message);
      if (data) render();
    }
    if (data?.job?.running || data?.batch?.running)
      timer = setTimeout(load,3500);
  }
  all.onclick = () => batch(available);
  hostSelect.onchange = () => load();
  refresh.onclick = () => load(true);
  panel.ontoggle = () => load();
  document.addEventListener('visibilitychange', () => { if (panel.open) load(); });
  return list => {
    hosts = list?.length ? list : [{id:'localhost',name:'本机',panes:[]}];
    options(hostSelect,hosts.map(h => [h.id,h.name||h.id]));
    if (panel.open) {
      if (visible !== hostSelect.value) load();
      else render();
    }
  };
};
