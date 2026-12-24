/* A recognized dialog whose focused row answers it offers confirmation. The terminal owner verifies every step. */
(() => {
  const form = document.getElementById('terminal-position');
  if (!form) return;
  const fields = form.querySelector('fieldset');
  const options = form.querySelector('.position-options');
  const apply = form.querySelector('[type=submit]');
  const status = form.querySelector('[role=status]');
  let view = null;
  let generation = 0;

  function clear() {
    if (view) generation++;
    view = null;
    form.hidden = true;
  }

  function changed(data, previous) {
    return data.selected !== previous.selected ||
      JSON.stringify(data.navigation.checked) !== JSON.stringify(previous.navigation.checked);
  }

  function hasDraft() {
    const checks = view.data.navigation.checked;
    return view.inputs.some((input, i) => input.checked !== (checks ? checks[i] : view.data.selected === i));
  }

  function updateButton() {
    if (!view) return;
    const confirm = view.data.navigation.confirm_cache;
    const answer = view.inputs.some(input => !input.disabled && input.checked);
    apply.disabled = view.busy || view.expired || view.submitted || (confirm ? !answer : !hasDraft());
  }

  function sync(data, pane) {
    if (!data?.navigation || !pane) { clear(); return; }
    const nav = data.navigation;
    const same = view?.pane === pane && view.data.navigation.identity === nav.identity;
    if (same && (view.busy || view.submitted)) return;
    if (!same) {
      clear();
      form.hidden = false;
      fields.disabled = false;
      status.textContent = '';
      view = {data, pane, inputs: [], busy: false, expired: false};
      const rows = data.choices.map((text, i) => {
        const label = document.createElement('label');
        const input = document.createElement('input');
        input.type = nav.checked ? 'checkbox' : 'radio';
        input.name = 'terminal-position-option';
        input.checked = nav.checked ? nav.checked[i] : data.selected === i;
        input.disabled = nav.locked.includes(i);
        const caption = document.createElement('span');
        caption.textContent = input.disabled ? text + '（在终端填写）' : text;
        caption.id = 'position-choice-' + i;
        input.setAttribute('aria-labelledby', caption.id);
        const copy = document.createElement('span');
        const marker = document.createElement('span');
        marker.className = 'position-current';
        marker.textContent = '终端当前';
        marker.setAttribute('aria-hidden', 'true');
        copy.append(caption, marker);
        if (data.descriptions?.[i]) {
          const description = document.createElement('small');
          description.id = 'position-detail-' + i;
          description.textContent = data.descriptions[i];
          input.setAttribute('aria-describedby', description.id);
          copy.append(description);
        }
        label.append(input, copy);
        // The row a multi-select answer is confirmed on is reached by the submit button, not ticked.
        if (nav.submit === i) { label.hidden = true; label.style.display = 'none'; }
        view.inputs.push(input);
        return label;
      });
      options.replaceChildren(...rows);
      fields.querySelector('legend').textContent = !nav.confirm_cache ? '先选好，再同步到终端。最终确认在终端完成。'
        : nav.checked ? '勾选答案，然后提交。Chat 会在终端逐步核对。' : '选择一项，然后确认提交。';
      if (nav.next_question) fields.querySelector('legend').textContent = '确认本题后继续，最后在 Chat 核对答案。';
      apply.textContent = nav.next_question ? '确认并继续' : !nav.confirm_cache ? (nav.checked ? '同步勾选到终端' : '定位到此选项') : nav.checked ? '提交回答' : '确认提交';
    } else if (!view.expired && !changed(data, view.data)) {
      // A refreshed ticket for the same screen should preserve the draft and the DOM.
      view.data = data;
      return;
    } else if (view.expired && !changed(data, view.data) && nav.snapshot === view.data.navigation.snapshot) {
      return;
    } else if (changed(data, view.data) || view.expired) {
      const replaced = !view.expired && hasDraft();
      view.inputs.forEach((input, i) => { input.checked = nav.checked ? nav.checked[i] : data.selected === i; });
      status.textContent = replaced ? '终端选项已被更改，请重新选择。' : '已读取终端当前选项';
    }
    view.data = data;
    view.expired = false;
    for (const [i, input] of view.inputs.entries()) {
      if (i === data.selected) input.parentNode.setAttribute('aria-current', 'true');
      else input.parentNode.removeAttribute('aria-current');
    }
    updateButton();
  }

  form.addEventListener('keydown', event => {
    if (event.key === 'Enter' && event.target.matches('input')) {
      event.preventDefault();
      if (!apply.disabled) apply.focus({preventScroll:true});
    }
  });
  form.addEventListener('change', () => {
    status.textContent = '';
    updateButton();
  });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const saved = view;
    if (!saved || apply.disabled || saved.busy || form.hidden ||
        document.getElementById('native-form')?.hasAttribute('data-open')) return;
    const {pane, data} = saved;
    const requestId = Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('');
    const payload = {snapshot: data.navigation.snapshot, state: data.navigation.state, request_id: requestId};
    if (data.navigation.confirm_cache) payload.confirm_cache = true;
    if (data.navigation.checked) payload.checked = saved.inputs.map(input => input.checked);
    else payload.target = saved.inputs.findIndex(input => input.checked);
    generation++;
    saved.busy = true;
    apply.disabled = fields.disabled = true;
    status.textContent = '正在核对终端选项…';
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 25000);
    try {
      const response = await fetch('/api/panes/' + encodeURIComponent(pane) + '/position', {
        method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(payload), signal: controller.signal,
      });
      const reply = await response.json();
      if (view !== saved) return;
      if (!response.ok) throw new Error(typeof reply.detail === 'string' ? reply.detail : '定位失败，请查看终端');
      if (payload.confirm_cache && reply.pane === pane && reply.confirmed === true) {
        saved.submitted = true;
        status.textContent = '已提交选择';
        return;
      }
      if (reply.pane !== pane || reply.notice?.navigation?.identity !== data.navigation.identity) {
        throw new Error('菜单已变化，请查看当前选项');
      }
      saved.busy = false;
      window.TmuxPrompt?.acceptPosition(pane, reply.notice);
      sync(reply.notice, pane);
      status.textContent = data.navigation.checked ? '勾选已同步。请在终端确认。' : '已定位。请在终端确认。';
    } catch (error) {
      if (view === saved) {
        saved.expired = true;
        status.textContent = controller.signal.aborted || error instanceof TypeError
          ? '未收到确认，请先核对终端，勿重复提交。' : error.message || '请重新读取终端选项';
      }
    } finally {
      clearTimeout(timer);
      if (view === saved) {
        generation++;
        saved.busy = false;
        fields.disabled = !!saved.submitted;
        updateButton();
        form.dispatchEvent(new CustomEvent('position-refresh', {bubbles: true}));
      }
    }
  });
  // Never retry this POST or convert its failure to a native decision.
  async function confirmCommand(pane, position, target) {
    if (!position?.command_revision || !position.confirm_cache) throw Error('请重新核对命令');
    const controller = new AbortController();
    const deadline = setTimeout(() => controller.abort(), 30000);
    const base = '/api/panes/' + encodeURIComponent(pane);
    let submitted = false;
    try {
      // Tickets are deliberately short-lived. After a long pause only renew the identical selection.
      // Unreadable ticket: retry the GET up to twice; a readable
      // state/revision change aborts at once. POST never retries.
      let fresh = null;
      for (let attempt = 0; attempt < 3 && !fresh; attempt++) {
        if (attempt) await new Promise(r => setTimeout(r, 600));
        let read = null;
        try {
          const response = await fetch(base + '/tail?lines=12&color=1', {
            credentials: 'same-origin', cache: 'no-store', signal: controller.signal
          });
          read = response.ok && (await response.json()).codex_position_approval?.position;
        } catch { if (controller.signal.aborted) throw Error('未能核对'); }
        if (!read || read.state == null || !read.command_revision || read.snapshot == null) continue;
        if (read.state !== position.state || read.command_revision !== position.command_revision) {
          throw Error('命令或选项已变化，未提交。请重新核对。');
        }
        fresh = read;
      }
      if (!fresh) throw Error('未能核对原命令和当前选项，未提交。请重新核对。');
      submitted = true;
      const response = await fetch(base + '/position', {
        method: 'POST', credentials: 'same-origin', signal: controller.signal,
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({state: fresh.state, snapshot: fresh.snapshot, target, confirm_cache: true})
      });
      const result = await response.json();
      if (!response.ok || result.pane !== pane || result.confirmed !== true) {
        throw Error(typeof result.detail === 'string' ? result.detail : '未能确认审批结果，请核对终端');
      }
      return {status: 'resolved'};
    } catch (error) {
      if (!submitted) {
        const failure = Error('未能核对原命令和当前选项，未提交。请重新核对。');
        failure.beforeSubmit = true;
        throw failure;
      }
      if (controller.signal.aborted || error instanceof TypeError) throw Error('提交结果未知，请核对终端，勿重复提交。');
      throw error;
    } finally {
      clearTimeout(deadline);
    }
  }
  // A user-initiated Codex shortcut is one terminal key, never a sequence or a retry.
  async function commandKey(pane, key) {
    if (!pane || !['y','p','Escape'].includes(key)) throw Error('没有可用的快捷键');
    const controller = new AbortController();
    const deadline = setTimeout(() => controller.abort(), 12000);
    generation++;
    try {
      const response = await fetch('/api/panes/' + encodeURIComponent(pane) + '/key', {
        method:'POST', credentials:'same-origin', signal:controller.signal,
        headers:{'Content-Type':'application/json'}, body:JSON.stringify({key})
      });
      const result = await response.json();
      if (!response.ok || result.status !== 'sent' || result.key !== key || result.pane !== pane)
        throw Error('按键结果未知，请查看当前画面，勿重复发送。');
    } finally {
      clearTimeout(deadline);
    }
  }
  window.TmuxTerminalSelection = {sync, clear, confirmCommand, commandKey, generation: () => generation};
})();
