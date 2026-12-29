/* A provider-owned request is the only source of fields and choices. */
(() => {
  const box = document.getElementById('native-form');
  if (!box) return;
  const form = box.querySelector('form'), fields = box.querySelector('.native-fields');
  const title = box.querySelector('h3'), note = box.querySelector('[role=status]');
  const send = form.querySelector('button');
  const recheck = document.getElementById('native-recheck');
  let paused = false, missingAt = 0;
  let allowPausedKey = false;
  function canPress() {
    return access === 'owner' && current?.provider === 'Codex' && current.approval_type === 'command'
      && queue.length === 1 && current.questions.length === 1 && current.questions[0].id === 'decision'
      && current.questions[0].choices.length === 2 && !uncertain.has(current.revision)
      && !!window.TmuxTerminalSelection?.commandKey;
  }
  function chosenKey() {
    if (prefixInput?.checked) return 'p';
    return ['y','Escape'][draft.decision?.indices?.[0]];
  }
  // A direct key addresses the foreground request, never a queued request by id.
  function updateSubmit() {
    if (!current) return;
    send.disabled = busy || (paused && !allowPausedKey);
    if (canPress()) {
      const key = chosenKey();
      send.disabled ||= !key;
      send.textContent = !key ? '请选择审批决定' : key === 'y' ? '直接按 Y · 仅批准一次'
        : key === 'p' ? '直接按 P · 记住前缀' : '直接按 Esc · 拒绝';
    } else {
      send.textContent = prefixInput?.checked ? '批准并记住前缀'
        : current.kind === 'approval' ? '提交审批决定' : '提交全部答案';
    }
  }
  const uncertain = new Set();
  function lock(locked) {
    paused = locked;
    allowPausedKey = false;
    chooser.disabled = locked;
    for (const group of fields.children) group.disabled = locked;
    updateSubmit();
  }
  function pause(message, allowShortcut = false) {
    lock(true);
    recheck.hidden = false;
    if (allowShortcut && canPress()) {
      for (const group of fields.children) group.disabled = false;
      allowPausedKey = true;
      updateSubmit();
      note.textContent = '暂时无法读取原生请求。直接按键会发到当前窗格，请确认仍是这条命令。';
    } else note.textContent = message;
  }
  function markUncertain(revision) {
    uncertain.add(revision);
    if (uncertain.size > 64) uncertain.delete(uncertain.values().next().value);
    resume();
  }
  function resume() {
    missingAt = 0;
    if (uncertain.has(current.revision)) {
      pause('提交结果待核对，已暂停重复提交。可重新核对或查看终端。');
      return;
    }
    lock(false);
    recheck.hidden = true;
    note.textContent = '已核对当前请求，选择已保留。请确认后提交。';
  }
  let followup = null, retry = 0, retried = false;
  function recheckNow() {
    if (!pane || busy || reading || !(current ? paused : followup)) return;
    lastRead = 0;
    void sync(pane, followup, true, true, provider, access);
  }
  function retryFollowup() {
    // A manual read may also hit the owner's 3s cache. Keep one timer per
    // notice, even if the cached result described a previous, closed turn.
    if (!followup || retried) return;
    retried = true;
    retry = setTimeout(() => {
      if (!current && !completed && followup) recheckNow();
    }, 3200);
  }
  function unmatched() {
    status('尚未匹配本轮题目。可重新核对，也可在实时终端作答。');
    recheck.hidden = false;
    retryFollowup();
  }
  recheck.onclick = recheckNow;
  let pane = '', current = null, notice = '', epoch = 0, reading = false, busy = false;
  let provider = 'Hermes', access = '';
  let completed = '', draft = {}, lastRead = 0;
  const chooser = document.getElementById('native-request');
  let queue = [], target = null;
  function draftKey() { return 'tw.form.' + pane; }
  function savedDrafts() {
    try {
      const saved = JSON.parse(sessionStorage.getItem(draftKey())) || {};
      return saved.revision ? {[saved.revision]:saved.draft} : saved;
    } catch { return {}; }
  }
  function storeDraft(revision, value) {
    const saved = savedDrafts();
    delete saved[revision];
    if (value) saved[revision] = value;
    try {
      const recent = Object.entries(saved).slice(-16);
      if (recent.length) sessionStorage.setItem(draftKey(), JSON.stringify(Object.fromEntries(recent)));
      else sessionStorage.removeItem(draftKey());
    } catch {}
  }
  function choose(next) {
    target = null;
    if (next && next.revision !== current?.revision) render(next);
  }
  chooser.onchange = () => choose(queue.find(item => item.revision === chooser.value));
  function setQueue(next, selected) {
    const changed = next.length !== queue.length || next.some((entry,i) => entry.revision !== queue[i].revision);
    queue = next;
    if (changed) chooser.replaceChildren(...next.map((entry,i) =>
      new Option((i+1) + '/' + next.length + ' · ' + entry.questions[0].title, entry.revision)));
    chooser.hidden = next.length < 2;
    chooser.value = selected;
  }
  function remember() {
    storeDraft(current.revision, draft);
  }
  function markOpen(revision) {
    if ((box.dataset.open || '') === revision) return;
    if (revision) box.dataset.open = revision;
    else delete box.dataset.open;
    box.dispatchEvent(new Event('native-form-change'));
  }
  function status(message) {
    recheck.hidden = true;
    missingAt = 0;
    chooser.hidden = true;
    form.hidden = true;
    title.textContent = provider + ' 交互';
    note.textContent = message;
    box.hidden = false;
    markOpen('');
  }
  let prefixInput = null;
  function render(next) {
    prefixInput = null;
    completed = '';
    current = next;
    provider = next.provider || 'Hermes';
    draft = savedDrafts()[next.revision] || {};
    fields.replaceChildren();
    title.textContent = next.kind === 'approval' ? provider + ' 请求审批' : provider + ' 等你回答';
    for (const [position, question] of next.questions.entries()) {
      const group = document.createElement('fieldset'), legend = document.createElement('legend');
      legend.textContent = question.title;
      group.append(legend);
      if (question.description) {
        const description = document.createElement('p');
        description.textContent = question.description;
        group.append(description);
      }
      const controls = [];
      const saved = draft[question.id] || {};
      const otherChoice = question.other && question.choices.length > 0;
      let otherInput;
      function read() {
        const indices = [];
        controls.forEach((c,i) => { if (c.checked && i < question.choices.length) indices.push(i); });
        const other = question.other && (!otherChoice || controls.at(-1).checked);
        if (otherInput) {
          otherInput.hidden = !other;
          otherInput.required = !!other;
        }
        draft[question.id] = other ? {indices, other:otherInput.value} : {indices};
      }
      for (const [i, text] of [...question.choices, ...(otherChoice ? ['其他（自己填写）'] : [])].entries()) {
        const label = document.createElement('label'), input = document.createElement('input');
        input.type = question.multi ? 'checkbox' : 'radio';
        input.name = 'native-question-' + position;
        input.id = 'native-choice-' + position + '-' + i;
        label.htmlFor = input.id;
        input.checked = i < question.choices.length ? (saved.indices || []).includes(i) : typeof saved.other === 'string';
        input.addEventListener('change', () => { read(); remember(); });
        label.append(input, document.createTextNode(text));
        group.append(label);
        controls.push(input);
      }
      if (next.approval_type === 'command' && next.prefix_choice && question.id === 'decision') {
        // Ephemeral only. Never persist a permission amendment in a draft or pass its index to the native API.
        const label = document.createElement('label');
        prefixInput = document.createElement('input');
        prefixInput.type = 'radio';
        prefixInput.name = 'native-question-' + position;
        prefixInput.addEventListener('change', () => { read(); remember(); });
        label.append(prefixInput, document.createTextNode('批准并记住命令前缀 · ' + next.prefix_choice.prefix));
        group.append(label);
      }
      if (question.other) {
        otherInput = document.createElement('textarea');
        otherInput.rows = 2;
        otherInput.maxLength = 2000;
        otherInput.setAttribute('aria-label',question.title + '（填写回答）');
        otherInput.placeholder = '输入你的回答';
        otherInput.value = saved.other || '';
        otherInput.addEventListener('input', () => { read(); remember(); });
        group.append(otherInput);
      }
      read();
      fields.append(group);
    }
    lock(false);
    missingAt = 0;
    recheck.hidden = true;
    form.hidden = false;
    box.hidden = false;
    note.textContent = canPress() ? '选好后确认，快捷键将发至当前窗格。' :
      provider === 'Codex' && next.kind !== 'approval' ? '可先改选。提交后，答案会作为聊天消息发回本轮对话。' : '可修改选项，确认后提交';
    box.toggleAttribute('data-command',next.approval_type==='command');
    if (uncertain.has(next.revision)) resume();
    markOpen(next.revision);
  }
  async function call(method, body) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), method === 'POST' ? 35000 : 30000);
    try {
      const res = await fetch('/api/panes/'+encodeURIComponent(pane)+'/native-form', {
        method, credentials:'same-origin', cache:'no-store', signal:controller.signal,
        ...(body ? {headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)} : {})
      });
      if (!res.ok) throw new Error('无法读取原生请求');
      return await res.json();
    } finally { clearTimeout(timer); }
  }
  form.addEventListener('change', updateSubmit);
  form.addEventListener('keydown', event => {
    if (event.key === 'Enter' && event.target.matches('input')) event.preventDefault();
  });
  form.onsubmit = async event => {
    event.preventDefault();
    if (event.submitter !== send || busy || !pane || !current || send.disabled) return;
    const key = canPress() && chosenKey();
    if (paused && !(allowPausedKey && key)) return;
    const missing = current.questions.findIndex(q => !draft[q.id]?.indices.length && !draft[q.id]?.other?.trim());
    const prefix = prefixInput?.checked && current.prefix_choice;
    if (!prefix && missing >= 0) {
      note.textContent = '请回答第 ' + (missing + 1) + ' 题';
      const group = fields.children[missing];
      const control = group.querySelector('textarea:not([hidden])') || group.querySelector('input');
      control?.focus();
      return;
    }
    const version = ++epoch, revision = current.revision, approval = current.kind === 'approval';
    reading = false;
    busy = true;
    recheck.disabled = false;
    chooser.disabled = true;
    lock(true);
    note.textContent = key ? '正在发送按键…' : '正在提交，请稍候…';
    try {
      if (key) {
        await window.TmuxTerminalSelection.commandKey(pane,key);
        if (version !== epoch) return;
        target = null;
        completed = revision;
        current = null;
        storeDraft(revision,null);
        status('已发送快捷键，等待 Codex 更新');
        return;
      }
      const result = prefix ? await window.TmuxTerminalSelection.confirmCommand(pane, prefix.position, 1)
        : await call('POST', {revision, answers:draft});
      if (version !== epoch) return;
      if (result.status === 'resolved' || result.status === 'closed') {
        target = null;
        completed = revision;
        current = null;
        storeDraft(revision, null);
        status(result.status === 'resolved' ? (approval ? '审批已结束' : provider === 'Codex' ? '回答已发送到本轮 Codex 对话' : '已回答') : '本题已结束或已由其他设备处理');
      } else if (result.status === 'invalid') {
        lock(false);
        note.textContent = '请检查各题的选择';
      } else if (result.status === 'unavailable') {
        pause('暂时无法核对请求，选择已保留。请重新核对。', true);
      } else {
        markUncertain(revision);
      }
    } catch (error) {
      if (version === epoch) {
        if (key) markUncertain(revision);
        else if (prefix && error.beforeSubmit) pause(error.message, true);
        else {
          markUncertain(revision);
          if (prefix) note.textContent = error.message;
        }
      }
    }
    finally {
      if (version === epoch) {
        busy = false;
        if (current) updateSubmit();
        chooser.disabled = paused && !!current;
        if (queue.length > 1 && completed === revision) {
          lastRead = 0;
          void sync(pane, null, true, true, provider, access);
        }
      }
    }
  };
  async function sync(id, signal, poll = false, probe = false, name = 'Hermes', mode = 'owner') {
    const first = id !== pane || mode !== access || name !== provider && !current;
    access = mode;
    const key = signal?.revision || '';
    if (first || key !== notice) {
      clearTimeout(retry);
      retried = false;
    }
    followup = signal?.source === 'codex_followup' ? signal : null;
    if (first) {
      ++epoch;
      provider = name;
      queue = []; chooser.hidden = true; chooser.disabled = false;
      pane = id; notice = key; current = null; completed = ''; reading = false; busy = false;
      box.hidden = true;
      missingAt = 0; paused = false;
      recheck.disabled = false;
      recheck.hidden = true;
      markOpen('');
      poll = true;
    }
    if (mode === 'terminal' || mode === 'view') {
      if (signal) status(mode === 'view' ? '此子节点连接只读，请在所属节点作答' : '此连接仅支持终端作答');
      else box.hidden = true;
      return;
    }
    const newNotice = key !== notice;
    if (newNotice) {
      if (key) completed = '';
      if (reading && !busy) { ++epoch; reading = false; poll = true; }
    }
    notice = key;
    if (!id || !poll || busy || document.hidden || reading) return;
    const interval = current || signal || probe ? 3000 : 8000;
    if (!first && !newNotice && Date.now()-lastRead < interval) return;
    lastRead = Date.now();
    const version = epoch;
    reading = true;
    recheck.disabled = true;
    try {
      const result = await call('GET');
      if (version !== epoch || busy) return;
      if (result.status === 'open' && result.form?.revision && result.form?.questions?.length && !result.form.read_only) {
        clearTimeout(retry);
        const forms = result.forms?.length ? result.forms : [result.form];
        const requested = target?.pane === id && target.revision;
        const next = forms.find(item => item.revision === (requested || current?.revision));
        if (requested && !next) {
          current = null;
          target = null;
          status('这条请求已结束');
          return;
        }
        const selected = next || forms[0];
        setQueue(forms, selected.revision);
        if (completed !== selected.revision && current?.revision !== selected.revision) render(selected);
        else if (current) {
          if (current.prefix_choice?.position.state !== selected.prefix_choice?.position.state) {
            render(selected);
          } else {
            current = selected;
            if (paused) resume();
            else updateSubmit();
          }
        }
        if (requested) target = null;
      } else if (provider === 'Codex' && result.status === 'closed' && result.reason === 'stale_question') {
        retryFollowup();
        if (current) storeDraft(current.revision, null);
        current = target = null;
        queue = [];
        fields.replaceChildren();
        chooser.hidden = form.hidden = recheck.hidden = box.hidden = true;
        paused = false;
        missingAt = 0;
        markOpen('');
      } else if (current && result.status !== 'closed') {
        pause('暂时无法核对请求，选择已保留。连接恢复后会自动核对。', !missingAt);
      } else if (current && (!missingAt || Date.now() - missingAt < 3000)) {
        // A single capture during a resize can lose the live footer.
        missingAt ||= Date.now();
        pause('暂未找到原请求，正在核对是否已结束。');
      } else if (!completed) {
        const wasOpen = !!current;
        if (current) uncertain.delete(current.revision);
        current = null;
        if (signal?.source === 'codex_screen_notice') { box.hidden = true; markOpen(''); }
        else if (followup) unmatched();
        else if (wasOpen || signal) status(wasOpen && result.status === 'closed' ? '本题已结束或已由其他设备处理' : '请在实时终端作答');
        else box.hidden = true;
      }
    } catch {
      if (version !== epoch || busy || completed) return;
      if (current) pause('读取中断，选择已保留。连接恢复后会自动核对。', !missingAt);
      else if (followup) unmatched();
      else if (signal && signal.source !== 'codex_screen_notice') status('暂时无法核对题目，请查看实时终端');
    } finally {
      if (version === epoch) {
        reading = false;
        recheck.disabled = false;
      }
    }
  }
  window.TmuxNativeForm = {sync, focusRequest(id, revision) {
    target = revision ? {pane:id, revision} : null;
    if (pane === id && revision && !busy) {
      ++epoch;
      reading = false;
      lastRead = 0;
      void sync(id, null, true, true, provider, access);
    }
  }};
})();
