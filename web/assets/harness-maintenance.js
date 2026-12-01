/* Home owns the host list. Discovery starts when the owner opens this section. */
window.mountHarnessMaintenance = function (api) {
  const panel = document.getElementById('harness-panel');
  const hostSelect = document.getElementById('harness-host');
  const rows = document.getElementById('harness-rows');
  const notice = document.getElementById('harness-status');
  const refresh = document.getElementById('harness-refresh');
  const resumable = new Set(['codex', 'claude', 'hermes', 'kimi']);
  let hosts = [], generation = 0, timer = 0;
  const post = body => ({method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)});
  const element = (tag, text) => {
    const node = document.createElement(tag);
    node.textContent = text;
    return node;
  };
  function draw(host, data) {
    rows.replaceChildren();
    const installed = data.items.filter(item => item.installed);
    if (!installed.length) rows.append(element('p', '未发现已安装的 CLI'));
    for (const item of installed) {
      const row = element('div', '');
      row.className = 'harness-row';
      row.append(element('strong', item.name), element('span', item.version || '版本未知'));
      const upgrade = element('button', item.upgrade ? '升级' : '手动升级');
      upgrade.disabled = !item.upgrade || data.can_manage === false || data.job?.running;
      upgrade.className = 'chip-btn';
      upgrade.onclick = async () => {
        if (!confirm('在 '+host.name+' 升级 '+item.name+' '+item.version+'？升级完成后可选择要重启的对话。')) return;
        upgrade.disabled = true;
        try {
          await api('/api/hosts/'+encodeURIComponent(host.id)+'/harnesses', post({name:item.name, version:item.version}));
          if (hostSelect.value === host.id) await load();
        } catch (error) {
          if (hostSelect.value === host.id) notice.textContent = error.message;
          upgrade.disabled = false;
        }
      };
      row.append(upgrade);
      const panes = (host.panes || []).filter(p => resumable.has(item.name) && p.provider === item.name && p.id.split("~").length <= 2);
      if (panes.length) {
        const select = element('select', '');
        select.setAttribute('aria-label', item.name+' 对话');
        for (const pane of panes) select.add(new Option((pane.number?'#'+pane.number+' · ':'')+(pane.name||pane.title||pane.session||pane.id),pane.id));
        const restart = element('button', '重启续聊');
        restart.className = 'chip-btn';
        restart.disabled = Boolean(data.job?.running || data.can_manage === false);
        restart.onclick = async () => {
          const pane = select.value, label = select.selectedOptions[0].text;
          if (!confirm('在 '+host.name+' 重启 '+label+'，并接回原对话？终端滚动记录会清空。')) return;
          restart.disabled = select.disabled = true;
          notice.textContent = '正在核对并恢复对话…';
          try {
            const result = await api('/api/panes/'+encodeURIComponent(pane)+'/restart-resume', post({}));
            if (hostSelect.value === host.id) {
              notice.textContent = label+' 已接回会话 '+result.session_id+' · ';
              const link = element('a', '打开原对话');
              link.href = '/?pane='+encodeURIComponent(pane);
              notice.append(link);
            }
          } catch (error) {
            if (hostSelect.value === host.id) notice.textContent = error.message;
          } finally { restart.disabled = select.disabled = false; }
        };
        row.append(select, restart);
      }
      rows.append(row);
    }
  }
  async function load(force=false) {
    const seq = ++generation;
    clearTimeout(timer);
    const host = hosts.find(h => h.id === hostSelect.value);
    if (!panel.open || !host) return;
    rows.replaceChildren();
    notice.textContent = '正在读取版本…';
    try {
      const data = await api('/api/hosts/'+encodeURIComponent(host.id)+'/harnesses'+(force?'?refresh=1':''));
      if (seq !== generation || !panel.open) return;
      draw(host, data);
      const job = data.job || {};
      notice.textContent = job.running ? '正在升级 '+job.name+'…' : job.error ||
        (job.current ? job.name+'：'+job.previous+' → '+job.current : data.can_manage === false ? '此节点授权仅可查看版本' : '');
      if (job.running) timer = setTimeout(load, 3500);
    } catch (error) { if (seq === generation) notice.textContent = error.message; }
  }
  hostSelect.onchange = () => load();
  refresh.onclick = () => load(true);
  panel.ontoggle = () => load();
  return list => {
    const key = hostSelect.value;
    hosts = list?.length ? list : [{id:'localhost',name:'本机',panes:[]}];
    hostSelect.replaceChildren(...hosts.map(h => new Option(h.name || h.id, h.id)));
    if (hosts.some(h => h.id === key)) hostSelect.value = key;
    if (panel.open && hostSelect.value !== key) load();
  };
};
