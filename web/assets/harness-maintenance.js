/* Poll job state without replacing the host picker, CLI rows or focused controls. */
export function mountHarnessMaintenance(api) {
  const byId = id => document.getElementById(id);
  const panel = byId('harness-panel'), hostSelect = byId('harness-host'), rows = byId('harness-rows');
  const notice = byId('harness-status'), refresh = byId('harness-refresh');
  const jobStatus = byId('harness-job'), log = byId('harness-log'), batchStatus = byId('harness-batch');
  const progress = byId('harness-progress'), results = byId('harness-results');
  const preview = byId('harness-preview'), elapsed = byId('harness-elapsed');
  const dismissed = new Map();
  let previewTicket = '', lastOutputChange = 0;
  const dismissalKey = hostId => 'tmuxweb.harness.dismissed.'+hostId;
  function dismissedTicket(id) {
    try { return sessionStorage.getItem(dismissalKey(id)) || dismissed.get(id); }
    catch { return dismissed.get(id); }
  }
  const resumable = new Set(['codex', 'claude', 'hermes', 'kimi']);
  const controls = new Map(), pending = new Set();
  let hosts = [], visible = '', data = null, generation = 0, timer = 0;
  let detecting = false;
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
    node.className = 'ts-btn';
    node.type = 'button';
    return node;
  }
  async function action(run, subject) {
    const id = visible;
    if (pending.has(id)) return;
    pending.add(id);
    text(notice, '正在提交…');
    render();
    try {
      const response = await run();
      if (id === visible) {
        notice.replaceChildren();
        if (response.ticket && response.running && data) {
          data.job = response;
          render();
        }
        if (response.session_id) {
          notice.append('已接回会话 '+response.session_id+' · ');
          const link = element('a','打开原对话');
          link.href = '/?pane='+encodeURIComponent(response.target);
          notice.append(link);
          if (response.room_warning) notice.append(' · '+response.room_warning);
        }
      }
    } catch (error) {
      if (id === visible) text(notice, subject+' · '+error.message);
    } finally {
      pending.delete(id);
      if (id === visible) await load();
    }
  }
  function restartOptions(control) {
    const mode = control.access.value;
    return {body: mode ? {full_access:mode === 'yolo'} : {},
      warning: mode === 'yolo' ? '将开启 YOLO 完整授权，工具可直接执行命令。' :
        mode === 'normal' ? '启动时不附加 YOLO 参数。' : ''};
  }
  function batch(name, panes, control) {
    const {body, warning} = restartOptions(control);
    const current = host();
    if (!panes.length || !confirm('在 '+(current.name||current.id)+' 重启 '+panes.length+' 个 '+name+
      ' 会话并接回原对话？'+warning+'终端滚动记录会清空。忙碌或无法核对身份的窗格将跳过。')) return;
    const targets = panes.map(p => ({pane:p.id.split('~').pop(),provider:p.provider,pid:String(p.pane_pid||'')}));
    action(() => api(url(current.id)+'/restart-batch',post({panes:targets,...body})), name);
  }
  function makeRow(item) {
    const row = element('div'), version = element('span'), upgrade = button('升级');
    const select = element('select'), restart = button('重启续聊'), restartAll = button('全部重启续聊');
    row.className = 'harness-row';
    version.className = 'harness-versions';
    row.setAttribute('role','group');
    row.setAttribute('aria-label',item.name+' 会话管理');
    select.setAttribute('aria-label',item.name+' 对话');
    const access = element('select');
    access.setAttribute('aria-label', item.name+' 重启权限');
    access.append(new Option('默认续聊',''),new Option('YOLO 完整授权','yolo'),new Option('不加 YOLO 参数','normal'));
    // A choice belongs to this selection, never to another host or CLI.
    select.onchange = () => { access.value = ''; };
    row.append(element('strong',item.name),version,upgrade,select,access,restart,restartAll);
    rows.append(row);
    const control = {row,version,upgrade,select,access,restart,restartAll,panes:[],item};
    restartAll.onclick = () => batch(item.name, control.panes, control);
    upgrade.onclick = () => {
      const current = host(), cli = control.item;
      if (cli.probe_error) return load(true);
      if (confirm('在 '+(current.name||current.id)+' 升级 '+cli.name+' '+cli.version+'？'))
        action(() => api(url(current.id),post({name:cli.name,version:cli.version})), cli.name);
    };
    restart.onclick = () => {
      const pane = control.panes.find(p => p.id === select.value);
      const {body, warning} = restartOptions(control);
      if (!pane || !confirm('重启 '+label(pane)+' 并接回原对话？'+warning+'终端滚动记录会清空。')) return;
      action(async () => ({...await api('/api/panes/'+encodeURIComponent(pane.id)+'/restart-resume',post(body)),target:pane.id}), item.name+' · '+label(pane));
    };
    return control;
  }
  let releaseKey = '', releaseRequest = 0, releases = {};
  async function loadReleases(items, force) {
    const names = [...new Set(items.filter(i => i.installed).map(i => i.release_channel || i.name))].sort().join(',');
    if (!names || (!force && names === releaseKey)) return;
    releaseKey = names;
    const seq = ++releaseRequest;
    try {
      const result = await api('/api/harness-releases?channels='+encodeURIComponent(names));
      if (seq === releaseRequest) releases = Object.fromEntries(names.split(',').map(n =>
        [n, result[n] || {...releases[n],unavailable:true}]));
    } catch {
      if (seq === releaseRequest) releases = Object.fromEntries(names.split(',').map(n => [n,{...releases[n],unavailable:true}]));
    }
    if (seq === releaseRequest && panel.open) render();
  }
  function render() {
    if (!data || !host()) return;
    const job = data.job || {}, task = data.batch || {};
    const locked = pending.has(visible) || data.can_manage === false || job.running || task.running;
    const installed = data.items.filter(item => item.installed);
    const panes = (host().panes || []).filter(p => resumable.has(p.provider) &&
      (visible === 'localhost' ? /^%\d+$/.test(p.id) : p.id.startsWith(visible+'~') && /^%\d+$/.test(p.id.slice(visible.length+1))));
    for (const [name, control] of controls) {
      if (!installed.some(item => item.name === name)) {control.row.remove(); controls.delete(name);}
    }
    for (const item of installed) {
      if (!controls.has(item.name)) controls.set(item.name, makeRow(item));
      const c = controls.get(item.name);
      c.item = item;
      c.panes = panes.filter(p => p.provider === item.name);
      const release = releases[item.release_channel || item.name];
      const latest = release?.version || (release ? '暂不可用' : '查询中…');
      const current = item.version || '未知';
      text(c.version,'当前 '+current+' · 最新 '+latest+(release?.unavailable && release.version ? '（缓存）' : '')+
        (item.probe_error ? ' · '+item.probe_error : ''));
      const upToDate = item.version && item.version === release?.version && !release.unavailable;
      text(c.upgrade,item.probe_error ? '重新检测' : upToDate ? '已是最新' : item.upgrade ? '升级' : '手动升级');
      c.upgrade.disabled = Boolean(item.probe_error ? detecting || job.running : locked || upToDate || !item.upgrade);
      const entries = c.panes.map(p => [p.id,label(p)]);
      text(c.restartAll,'全部重启续聊（'+entries.length+'）');
      const previous = c.select.value;
      options(c.select,entries);
      if (previous !== c.select.value || c.host !== visible) c.access.value = '';
      c.host = visible;
      c.access.hidden = !entries.length;
      c.access.disabled = Boolean(locked);
      c.restartAll.hidden = c.restart.hidden = c.select.hidden = !entries.length;
      c.restartAll.disabled = c.restart.disabled = c.select.disabled = Boolean(locked);
    }
    const hiddenJob = !job.running && job.ticket && job.ticket === dismissedTicket(visible);
    const phase = {queued:'等待执行',check:'检查安装',install:'正在升级',verify:'核对新版本',failed:'升级失败'};
    const message = hiddenJob ? '' : job.running ? job.name+' · '+(phase[job.phase]||'正在升级') :
      job.error ? job.name+' · 升级失败 · '+job.error : job.current ? job.name+' · 升级完成 · '+job.previous+' → '+job.current : '';
    const info = data.can_manage === false ? '此节点授权仅可查看版本' : installed.length ? '' : '未发现已安装的 CLI';
    preview.hidden = !message && !info;
    if (message) preview.dataset.state = job.running ? 'running' : job.error ? 'failed' : 'done';
    else delete preview.dataset.state;
    text(jobStatus, message || info);
    const output = message ? job.output || '' : '';
    const newJob = previewTicket !== job.ticket;
    log.hidden = !output;
    if (newJob || log.textContent !== output) {
      const follow = newJob || log.scrollHeight-log.clientHeight-log.scrollTop <= 3;
      lastOutputChange = Date.now();
      text(log, output);
      if (follow) log.scrollTop = log.scrollHeight;
    }
    previewTicket = job.ticket;
    const seconds = Math.max(0, Math.floor(Date.now()/1000-(job.started || Date.now()/1000)));
    const quiet = Math.floor((Date.now()-lastOutputChange)/1000);
    text(elapsed,job.running ? seconds+' 秒'+(!output ? ' · 等待命令输出' : quiet >= 8 ? ' · '+quiet+' 秒无新输出' : '') : '');
    progress.hidden = !task.total;
    const done = task.done || 0, outcomes = task.results || [];
    if (task.total) {progress.max = task.total; progress.value = done;}
    const counts = status => outcomes.filter(r => r.status === status).length;
    const paneNames = new Map(panes.map(p => [p.id.split('~').pop(),label(p)]));
    text(batchStatus,task.total ? (task.provider ? task.provider+' · ' : '')+'已处理 '+done+'/'+task.total+' · 已续聊 '+counts('resumed')+
      ' · 跳过 '+counts('skipped')+' · 失败 '+counts('failed')+
      (task.active?' · 正在处理 '+(paneNames.get(task.active)||task.active):'') : '');
    text(results,outcomes.filter(r => r.status !== 'resumed' || r.detail).map(r =>
      (paneNames.get(r.pane)||r.pane)+' · '+r.detail).join('\n'));
    results.hidden = !results.textContent;
  }
  async function load(force=false) {
    const seq = ++generation, current = host();
    clearTimeout(timer);
    if (!panel.open || document.hidden || !current) return;
    detecting = force;
    if (visible !== current.id) {
      visible = current.id; data = null; controls.clear(); rows.replaceChildren();
      text(notice,'正在读取版本…'); text(jobStatus,''); text(batchStatus,'');
      preview.hidden = log.hidden = results.hidden = progress.hidden = true;
    }
    if (force) {text(notice,'正在重新检测版本…'); render();}
    try {
      const next = await api(url(current.id)+(force?'?refresh=1':''));
      if (seq !== generation || !panel.open) return;
      detecting = false;
      if (force || !data || notice.dataset.readError) {text(notice,''); delete notice.dataset.readError;}
      data = next;
      render();
      loadReleases(next.items,force);
    } catch (error) {
      if (seq !== generation || !panel.open) return;
      detecting = false;
      notice.dataset.readError = '1'; text(notice,error.message);
      if (data) render();
    }
    if (notice.dataset.readError || data?.job?.running || data?.batch?.running)
      timer = setTimeout(load, notice.dataset.readError ? 3500 : data?.job?.running ? 1000 : 3500);
  }
  hostSelect.onchange = () => load();
  refresh.onclick = () => load(true);
  document.addEventListener('visibilitychange', () => { if (panel.open) load(); });
  function setHosts(list) {
    hosts = list || [];
    if (!hosts.length) {
      pause(false); rows.replaceChildren(); jobStatus.textContent = batchStatus.textContent = '';
      preview.hidden = log.hidden = results.hidden = progress.hidden = true;
      text(notice,'暂无服务器');
    }
    options(hostSelect,hosts.map(h => [h.id,h.name||h.id]));
    if (panel.open) {
      if (visible !== hostSelect.value) load();
      else render();
    }
  }
  function pause(dismissCompleted=true) {
    const job = data?.job;
    if (dismissCompleted && visible && job?.ticket && !job.running && (job.current || job.error)) {
      dismissed.set(visible, job.ticket);
      try { sessionStorage.setItem(dismissalKey(visible),job.ticket); } catch { /* in-memory fallback */ }
    }
    preview.hidden = true;
    previewTicket = '';
    clearTimeout(timer);
    ++generation; ++releaseRequest;
    visible = ''; releaseKey = ''; data = null; controls.clear();
  }
  return {setHosts, pause};
}
