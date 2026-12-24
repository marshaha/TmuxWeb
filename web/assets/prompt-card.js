/* Native waits and manual inspection share this card. The server owns request verification. */
(function () {
  const $ = id => document.getElementById('prompt-card' + (id ? '-' + id : ''));
  let paneNow = () => null;
  let current = null;
  let cursor = 0;
  let retiredCodex = null;
  const cursorMessage = document.getElementById('cursor-chat');
  let screenNotice = null, observedScreen = null, hookChecked = false;
  let epoch = 0;
  let reading = null;
  let sending = false;
  let followTimer = 0;
  let manual = false;
  let automatic = true;
  let suppressed = '';
  let bound = false;
  let currentScreen = [];
  let sharedStatus = () => null;
  let notify;
  let openInlineTerminal, canUseTerminal;
  let onNavigation;
  let lastStatus;
  let timeoutMs = 300000;
  let reshowCooldownMs = 60000;
  let hideTimer = 0;
  let tickTimer = 0;
  let reshowAt = 0;

  function directCard(data) {
    if (!canUseTerminal?.() || !window.TmuxTerminalSelection?.commandKey) return data;
    if (data?.source === 'codex_screen_notice' && data.revision === 'screen-' + observedScreen &&
        [2,3].includes(data.choices?.length)) {
      data = {...data, source:'codex_command_approval', screen_revision:observedScreen,
        options:data.choices.map((label,i)=>({label,description:i===0?data.hint:''}))};
    }
    if (!codexCard(data) || data.position || ![2,3].includes(data.options?.length)) return data;
    if (data.verified && !data.options.some(o=>o.native_only)) return data;
    return {...data, shortcut:true, title:'Codex 命令审批',
      hint:data.verified?'选好后确认。记住前缀将直接发送 P。':'确认后直接发送快捷键到当前窗格。请确认仍是这条命令。'};
  }

  function directKey(data, index, manualKey=false) {
    if (!codexCard(data) || !data.options[index] || ![2,3].includes(data.options.length)) return '';
    if (!manualKey && (!data.shortcut || (data.verified && !data.options[index].native_only))) return '';
    return index === 0 ? 'y' : index === data.options.length-1 ? 'Escape' : 'p';
  }

  function actionable(data) {
    if (codexCard(data) && data.read_only === false && data.position?.confirm_cache === true &&
        data.position.command_revision && data.position.command_revision === data.screen_revision) return true;
    return data?.verified === true && ['hermes_clarify', 'codex_command_approval'].includes(data.source)
      && data.read_only === false && !!data.revision;
  }

  function codexCard(data) {
    return data?.source === 'codex_command_approval' && !!data.revision;
  }

  let suspended = false;

  function pauseApproval(on) {
    suspended = on;
    $('confirm').disabled = on && !directKey(current,cursor);
    $('recheck').hidden = !on;
    $('state').textContent = on ? '核对中断，选择已保留。' : '';
    onNavigation?.();
  }

  function observeCodexScreen(pane, screen, notice = null, checked = false, unavailable = false) {
    if (pane !== paneNow()) return;
    if (unavailable && !notice && codexCard(current) && (!screen || screen === current.screen_revision)) {
      if (!suspended) pauseApproval(true);
      return;
    }
    const recovering = suspended && screen !== null;
    if (recovering) {
      if (actionable(notice) && notice.revision === current.revision && screen === current.screen_revision) {
        pauseApproval(false);
      } else {
        manual = false;
        hide();
      }
    }
    const changed = recovering || checked !== hookChecked || observedScreen === null || screenNotice?.revision !== notice?.revision || screenNotice?.selected !== notice?.selected ||
      screenNotice?.navigation?.snapshot !== notice?.navigation?.snapshot ||
      screenNotice?.position?.snapshot !== notice?.position?.snapshot;
    hookChecked = checked;
    screenNotice = notice;
    observedScreen = screen ?? null;
    if (screen && retiredCodex?.screen === screen) retiredCodex = null;
    if (screen != null && codexCard(current) && current.screen_revision && current.screen_revision !== screen) {
      retiredCodex = {screen: current.screen_revision, revision: current.revision};
      manual = false;
      hide();
    }
    if (changed) showStatus(sharedStatus());
  }

  function acceptPosition(pane, notice) {
    if (pane !== paneNow() || !notice?.navigation) return;
    // State polling can run between a successful POST and the next live tail.
    // Publish the owner's result to both readers so neither redraws the previous choice.
    if (screenNotice?.navigation?.identity === notice.navigation.identity) screenNotice = notice;
    if (current?.navigation?.identity === notice.navigation.identity) current = notice;
  }

  function cancelTimeout() {
    clearTimeout(hideTimer);
    clearInterval(tickTimer);
    if ($('timeout')) $('timeout').textContent = '';
  }

  function hide() {
    cancelTimeout();
    $().hidden = true;
    if (cursorMessage) cursorMessage.hidden = true;
    window.TmuxTerminalSelection?.clear();
    current = null;
    suspended = false;
    onNavigation?.();
  }

  function focusedOption() {
    const row = $('options').children[cursor];
    return row?.querySelector?.('input[type="radio"]') || row;
  }

  function paintCursor() {
    const key = directKey(current,cursor);
    const alternate = $('key');
    if (alternate) {
      const fallback = !key && actionable(current) && canUseTerminal?.() &&
        window.TmuxTerminalSelection?.commandKey && directKey(current,cursor,true);
      alternate.hidden = !fallback;
      alternate.textContent = !fallback ? '' : fallback === 'y' ? '直接按 Y · 仅批准一次' :
        fallback === 'p' ? '直接按 P · 记住前缀' : '直接按 Esc · 拒绝';
    }
    const terminal = !key && codexCard(current) && (!actionable(current) || (current.options[cursor]?.native_only && !current.position));
    const remember = codexCard(current) && current.options.length === 3 && cursor === 1 && !terminal;
    $('confirm').textContent = terminal ? '在 Codex 中确认' : remember ? '批准并记住前缀' : '确认选择';
    $('confirm').setAttribute('aria-label', terminal ? '在 Codex 中确认' : remember ? '批准并记住前缀' : '确认当前选项');
    if (key) {
      const label = key === 'y' ? '直接按 Y · 仅批准一次' : key === 'p' ? '直接按 P · 记住前缀' : '直接按 Esc · 拒绝';
      $('confirm').textContent = label;
      $('confirm').setAttribute('aria-label',label);
    }
    [...$('options').children].forEach((button, index) => {
      const selected = (actionable(current) || codexCard(current)) && index === cursor;
      const radio = button.querySelector?.('input[type="radio"]');
      if (radio) radio.checked = selected;
      else button.tabIndex = selected ? 0 : -1;
      button.classList.toggle('on', selected);
      if (!radio) button.setAttribute('aria-selected', String(selected));
    });
    onNavigation?.();
  }

  function render(data, screen = []) {
    cancelTimeout();
    data = directCard(data);
    // A manual refresh can finish just after the user selects an option.
    if (!data.revision || data.revision !== current?.revision) cursor = data.selected || 0;
    current = data;
    suspended = false;
    $('confirm').disabled = false;
    $('recheck').hidden = true;
    $('recheck').disabled = false;
    currentScreen = screen;
    if (cursorMessage) {
      window.TmuxTerminalSelection?.sync(data, paneNow());
      cursorMessage.hidden = data.source !== 'cursor_menu_notice' || !Array.isArray(data.choices);
      if (!cursorMessage.hidden) {
        $().hidden = true;
        cursorMessage.querySelector('h3').textContent = data.hint;
        const summary = cursorMessage.querySelector('pre');
        summary.textContent = data.summary || '';
        summary.hidden = !data.summary;
        cursorMessage.querySelector('ol').hidden = !!data.navigation;
        const passive = cursorMessage.querySelector('#cursor-chat-passive');
        passive.textContent = data.navigation_note || '仅供查看。可在下方实时终端核对。';
        passive.hidden = !!data.navigation;
        if (data.navigation) {
          onNavigation?.();
          return;
        }
        if (canUseTerminal?.()) {
          // A partial frame cannot authorize keys. Offer manual control instead of inert choices.
          const list = cursorMessage.querySelector('ol');
          list.hidden = true;
          list.replaceChildren();
          passive.textContent = data.navigation_note || '未能核对选项，请在实时终端操作。';
          const open = document.createElement('button');
          open.type = 'button';
          open.textContent = '展开实时终端和按键';
          open.onclick = openInlineTerminal;
          passive.append(open);
          onNavigation?.();
          return;
        }
        const items = data.choices.map((text, i) => {
          const row = document.createElement('li');
          row.textContent = text;
          if (data.checked) {
            const check = document.createElement('input');
            check.type = 'checkbox';
            check.disabled = true;
            check.checked = data.checked[i];
            check.setAttribute('aria-label', text);
            row.prepend(check);
          }
          if (i === data.selected) {
            row.setAttribute('aria-current', 'true');
            row.append(document.createTextNode('（当前）'));
          }
          if (data.descriptions?.[i]) {
            const detail = document.createElement('small');
            detail.textContent = data.descriptions[i];
            row.append(detail);
          }
          return row;
        });
        cursorMessage.querySelector('ol').replaceChildren(...items);
        onNavigation?.();
        return;
      }
    }
    $('title').textContent = data.title || (data.kind === 'confirm' ? '需要确认' : '等待选择');
    const hint = $('hint');
    hint.textContent = data.hint || '';
    hint.hidden = !hint.textContent;

    const followup = data.source === 'codex_followup';
    const screenOnly = data.source === 'codex_screen_notice';
    const fromScreen = data.shortcut && !data.verified;
    if (screenOnly) $('title').textContent = '命令等待终端审批';
    $('terminal').textContent = screenOnly || fromScreen ? '在终端审批' : followup ? '展开终端作答' : '实时作答';
    const list = $('options');
    list.innerHTML = '';
    const approval = codexCard(data) && (actionable(data) || data.shortcut);
    list.setAttribute('role', approval ? 'radiogroup' : 'listbox');
    if (approval) list.removeAttribute('aria-multiselectable');
    else list.setAttribute('aria-multiselectable', String(data.kind === 'multi'));
    data.options.forEach((option, index) => {
      const button = document.createElement(approval ? 'label' : 'button');
      if (approval) {
        const input = document.createElement('input');
        input.type = 'radio';
        input.name = 'codex-command-choice';
        button.appendChild(input);
      } else {
        button.type = 'button';
        button.setAttribute('role', 'option');
      }
      button.className = 'prompt-option';
      button.dataset.index = String(index);
      button.disabled = !actionable(data) && !codexCard(data);
      const label = document.createElement('span');
      label.className = 'prompt-label';
      label.textContent = (option.number ? option.number + '. ' : '') + (option.label || '');
      const text = document.createElement('span');
      text.className = 'prompt-option-text';
      text.appendChild(label);
      if (option.description) {
        const description = document.createElement('span');
        description.className = 'prompt-desc';
        description.textContent = option.description;
        text.appendChild(description);
      }
      button.appendChild(text);
      if (!data.shortcut && codexCard(data) && (!actionable(data) || (option.native_only && !data.position))) {
        const link = document.createElement('span');
        link.className = 'prompt-meta';
        link.textContent = '实时确认 ›';
        button.appendChild(link);
      }
      if (option.meta) {
        const meta = document.createElement('span');
        meta.className = 'prompt-meta';
        meta.textContent = option.meta;
        button.appendChild(meta);
      }
      button.addEventListener(approval ? 'change' : 'click', () => {
        if (data !== current || button.disabled) return;
        cursor = index;
        paintCursor();
      });
      list.appendChild(button);
    });

    const nav = $('nav');
    nav.hidden = !actionable(data) || !data.options.length;
    for (const button of nav.children) {
      button.hidden = ['Tab', 'BTab'].includes(button.dataset.nav) && !(data.question_count > 1);
    }
    $('confirm').hidden = !data.options.length || (!actionable(data) && !codexCard(data));
    $('state').textContent = '';
    $('raw').textContent = screen.join('\n');
    $('raw-wrap').hidden = !screen.length;
    $('raw-wrap').open = data.kind === 'screen';
    $().hidden = false;
    paintCursor();
  }

  function showStatus(found) {
    if (!automatic || !paneNow() || sending || reading || followTimer || document.hidden) return;
    if (suspended) {
      if (document.getElementById('native-form')?.matches('[data-open][data-command]')) hide();
      return;
    }
    if (hookChecked && screenNotice?.source === 'codex_screen_notice' && codexCard(found)) found = screenNotice;
    if (actionable(screenNotice) && codexCard(screenNotice) && screenNotice.screen_revision === observedScreen) found = screenNotice;
    if (codexCard(found) && observedScreen !== null && found.screen_revision && found.screen_revision !== observedScreen) found = null;
    if (found?.source === 'codex_screen_notice' && observedScreen !== null && found.revision !== 'screen-' + observedScreen) found = null;
    if (found?.source === 'cursor_menu_notice' && observedScreen !== null) found = screenNotice;
    if (screenNotice?.navigation && (found?.source === 'codex_screen_notice' ||
        (screenNotice.navigation.confirm_cache && !actionable(found)))) found = screenNotice;
    if (found?.source === 'codex_screen_notice' && found.revision === screenNotice?.revision) found = screenNotice;
    found ||= screenNotice;
    if (document.getElementById('native-form')?.matches('[data-open][data-command]') &&
        (codexCard(found) || found?.source === 'codex_screen_notice')) found = null;
    const previous = lastStatus;
    lastStatus = found?.revision || '';
    if (!found || !lastStatus) {
      if (!manual || (previous && current?.revision === previous)) {
        manual = false;
        hide();
      }
      suppressed = '';
      return;
    }
    if (manual && current?.kind === 'notice' && !actionable(current) && actionable(found)) {
      // The hook remained open after a terminal resize. Restore its verified choices.
      render(found);
      return;
    }
    if (codexCard(current) && current.revision === found.revision && (current.position || found.position)) {
      // Tickets rotate every ten seconds. Preserve the draft only for the same viewport.
      if (current.position?.state === found.position?.state) current.position = found.position;
      else {
        current = null;
        render(found);
      }
      return;
    }
    if (manual && current && (lastStatus === previous || current.revision === lastStatus) &&
        !(current.source === 'cursor_menu_notice' && found.navigation)) return;
    if (codexCard(found) && found.revision === retiredCodex?.revision) return;
    if (current?.revision === lastStatus) {
      if (found.source === 'cursor_menu_notice') {
        if (found.navigation) window.TmuxTerminalSelection?.sync(found, paneNow());
        if (found.selected !== current.selected || !!found.navigation !== !!current.navigation) render(found);
        else current = found;
      }
      return;
    }
    if (suppressed === lastStatus && Date.now() < reshowAt) return;
    manual = false;
    render(found);
    if (actionable(found) || codexCard(found) || ['cursor_menu_notice', 'codex_screen_notice'].includes(found.source)) return;
    const expires = Date.now() + timeoutMs;
    const tick = () => {
      const seconds = Math.max(0, Math.ceil((expires - Date.now()) / 1000));
      $('timeout').textContent = Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0') + ' 后自动收起';
    };
    tick();
    tickTimer = setInterval(tick, 1000);
    hideTimer = setTimeout(() => {
      suppressed = found.revision;
      reshowAt = Date.now() + reshowCooldownMs;
      hide();
    }, timeoutMs);
  }

  async function inspect(getter = paneNow, previousRevision = '', attempt = 0, afterTerminal = false, force = false) {
    paneNow = getter;
    const pane = paneNow();
    if (!pane || sending) return;
    clearTimeout(followTimer);
    followTimer = 0;
    reading?.abort();
    const request = new AbortController();
    reading = request;
    const deadline = setTimeout(() => request.abort(), 25000);
    $('recheck').disabled = true;
    const version = epoch;
    const active = () => version === epoch && paneNow() === pane && reading === request;
    manual = true;
    try {
      const fresh = previousRevision || afterTerminal || force ? '&fresh=true' : '';
      const response = await fetch(`/api/panes/${encodeURIComponent(pane)}/prompt?inspect=true${fresh}`,
        {credentials: 'same-origin', signal: request.signal});
      const data = await response.json();
      if (!active()) return;
      if (!response.ok) throw new Error(data.detail || 'HTTP ' + response.status);
      if (previousRevision && (!data.prompt || data.prompt.revision === previousRevision)) {
        if (attempt < 2) followTimer = setTimeout(() => inspect(getter, previousRevision, attempt + 1), 650);
        else if (current?.kind === 'navigating') {
          render({kind: 'screen', title: '尚未读到下一题', hint: '可在实时终端查看下一题。', options: []}, data.screen);
        } else manual = false;
        return;
      }
      render(data.prompt || {kind: 'screen', title: '暂无已确认的交互',
        hint: '可查看屏幕原文，或点「实时作答」操作终端。', options: []}, data.screen);
      if (afterTerminal && !actionable(current) && attempt < 3) {
        // An embedded terminal may briefly leave the pane at phone width while it detaches.
        // Keep the passive result visible until a fresh hook and screen match.
        followTimer = setTimeout(() => inspect(getter, '', attempt + 1, true), [200, 500, 900][attempt]);
      }
      if (actionable(current)) focusedOption()?.focus();
    } catch (error) {
      if (active()) {
        if (!suspended) render({kind: 'screen', title: '读取交互失败', hint: error.message, options: []});
        $('recheck').hidden = false;
      }
    } finally {
      clearTimeout(deadline);
      if (reading === request) {
        reading = null;
        $('recheck').disabled = false;
      }
    }
  }

  async function submit(action, manualKey=false) {
    const pane = paneNow(), saved = current, screen = currentScreen, version = epoch;
    const selected = cursor;
    const key = Number.isInteger(action.index) && directKey(saved,action.index,manualKey);
    if (manualKey && !key) return;
    const guarded = codexCard(saved) && saved.position && actionable(saved) && Number.isInteger(action.index) &&
      (!saved.verified || saved.options[action.index]?.native_only);
    const viaTerminal = !guarded && codexCard(saved) && Number.isInteger(action.index) &&
      (!actionable(saved) || saved.options[action.index]?.native_only);
    if (key && (!canUseTerminal?.() || document.getElementById('native-form')?.hasAttribute('data-open'))) {
      notify?.('当前窗格不能直接按键，请查看当前请求');
      return;
    }
    if ((suspended && !key) || !pane || (!actionable(saved) && !viaTerminal) || sending) return;
    sending = true;
    reading?.abort();
    reading = null;
    suppressed = saved.revision;
    reshowAt = Infinity;
    if (action.key && saved.question_count > 1) {
      render({kind: 'navigating', title: '正在切换题目…', options: []});
      $().focus({preventScroll: true});
    } else render({kind: 'navigating', title: key ? '正在发送按键…' : viaTerminal ? '正在核对终端…' : '正在提交，请稍候…', options: []});
    const request = new AbortController();
    const deadline = setTimeout(() => request.abort(), 30000);
    try {
      if (key) {
        await window.TmuxTerminalSelection.commandKey(pane,key);
        if (epoch !== version || paneNow() !== pane) return;
        manual = false;
        hide();
        notify?.('已发送快捷键，等待 Codex 更新');
        return;
      }
      if (guarded) {
        await window.TmuxTerminalSelection.confirmCommand(pane, saved.position, action.index);
        if (epoch !== version || paneNow() !== pane) return;
        manual = false;
        hide();
        notify?.('已提交「' + saved.options[action.index].label + '」');
        return;
      }
      if (viaTerminal) {
        const response = await fetch(`/api/panes/${encodeURIComponent(pane)}/prompt?inspect=true&fresh=true`,
          {credentials: 'same-origin', cache: 'no-store', signal: request.signal});
        const data = await response.json();
        if (epoch !== version || paneNow() !== pane) return;
        if (!response.ok) throw new Error(data.detail || 'HTTP ' + response.status);
        if (data.prompt?.revision !== saved.revision) {
          throw new Error('这条命令审批已结束或已更换。');
        }
        hide();
        const label = saved.options[action.index].label;
        document.getElementById('chat-reply-panel')?.dispatchEvent(new CustomEvent('open-reply', {detail: {label}}));
        return;
      }
      const response = await fetch(`/api/panes/${encodeURIComponent(pane)}/prompt/choose`, {
        method: 'POST', signal: request.signal, credentials: 'same-origin', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({...action, revision: saved.revision}),
      });
      const data = await response.json();
      if (epoch !== version || paneNow() !== pane) return;
      if (!response.ok && response.status === 503 && codexCard(saved)) {
        manual = false;
        suppressed = '';
        render({...saved, selected}, screen);
        pauseApproval(true);
        return;
      }
      if (!response.ok) throw new Error(data.detail || 'HTTP ' + response.status);
      manual = false;
      if (!action.key || !(saved.question_count > 1)) hide();
      if (codexCard(saved)) notify?.('已发送「' + saved.options[action.index].label + '」');
      if (saved.options[action.index]?.opens_input) {
        document.getElementById('chat-reply-panel')?.dispatchEvent(new Event('open-reply'));
      } else if (saved.question_count > 1) {
        followTimer = setTimeout(() => inspect(paneNow, saved.revision), 200);
      }
    } catch (error) {
      if (epoch === version && paneNow() === pane) {
        manual = true;
        const hint = key ? '按键结果未知，请查看当前画面，勿重复发送。' : request.signal.aborted ? '请求超时，请先核对当前状态。' : error.message;
        render({kind: 'screen', title: '请重新查看当前交互', hint, options: []}, screen);
        $('recheck').disabled = false;
        $('recheck').hidden = false;
      }
    } finally {
      clearTimeout(deadline);
      if (epoch === version) {
        sending = false;
        onNavigation?.();
      }
    }
  }

  function navigate(key, focus = true) {
    if ((!actionable(current) && !codexCard(current)) || sending || !current.options.length) return;
    if (key === 'BTab' || key === 'Tab') {
      if (current.question_count > 1) submit({key});
    } else if (key === 'ArrowDown' || key === 'ArrowUp') {
      cursor = (cursor + (key === 'ArrowDown' ? 1 : -1) + current.options.length) % current.options.length;
      paintCursor();
      if (focus) {
        focusedOption()?.focus({preventScroll: true});
        $('options').children[cursor]?.scrollIntoView?.({block: 'nearest'});
      }
    }
  }

  function navigation() {
    return actionable(current) && !suspended && !sending ? {prompt: current, cursor} : null;
  }

  function navigateLive(key, revision) {
    if (actionable(current) && current.revision === revision) navigate(key, false);
  }

  function bind() {
    if (bound) return;
    bound = true;
    $('recheck').onclick = () => inspect(paneNow, '', 0, false, true);
    $('confirm').onclick = () => submit({index: cursor});
    if ($('key')) $('key').onclick = () => submit({index: cursor},true);
    $('close').onclick = () => {
      suppressed = current?.revision || lastStatus;
      reshowAt = Infinity;
      refresh(false);
    };
    $('terminal').onclick = () => {
      if (current?.shortcut || ['codex_screen_notice', 'codex_followup'].includes(current?.source)) openInlineTerminal();
      else document.getElementById('chat-reply-panel')?.dispatchEvent(new Event('open-reply'));
    };
    $('nav').addEventListener('click', event => {
      const button = event.target.closest('button[data-nav]');
      if (button && actionable(current)) navigate(button.dataset.nav);
    });
    $().addEventListener('keydown', event => {
      if ((!actionable(current) && !codexCard(current)) || event.target?.closest?.('.prompt-foot,.prompt-head,.prompt-nav,summary')) return;
      let key = event.key;
      if (current.question_count > 1 && ['ArrowLeft', 'ArrowRight'].includes(key)) {
        key = key === 'ArrowLeft' || event.shiftKey ? 'BTab' : 'Tab';
      } else if (!['ArrowDown', 'ArrowUp', 'Escape'].includes(key)) return;
      event.preventDefault();
      if (key === 'Escape') $('close').focus();
      else if (!event.repeat || key.startsWith('Arrow')) navigate(key);
    });
    document.addEventListener('visibilitychange', () => { if (!document.hidden) showStatus(sharedStatus()); });
  }

  function refresh(clear = true) {
    epoch++;
    reading?.abort();
    reading = null;
    clearTimeout(followTimer);
    followTimer = 0;
    manual = sending = false;
    hide();
    if (clear) {
      retiredCodex = null;
      screenNotice = null;
      observedScreen = null;
      hookChecked = false;
      suppressed = '';
      lastStatus = '';
      showStatus(sharedStatus());
    }
  }

  function start(getter, status, onNotice, onNavigationChange, openTerminal, writable) {
    canUseTerminal = writable;
    openInlineTerminal = openTerminal;
    notify = onNotice;
    onNavigation = onNavigationChange;
    paneNow = getter;
    sharedStatus = status;
    bind();
    automatic = document.getElementById('interaction-placement')?.value !== 'manual';
    showStatus(status());
  }

  function closeInspection() {
    if (!manual || sending || followTimer) return;
    refresh(false);
    showStatus(sharedStatus());
  }

  function setAutomatic(on) {
    if (automatic === on) return;
    automatic = on;
    if (on) showStatus(sharedStatus());
    else if (!manual && !sending && !followTimer) hide();
  }

  function configure(options = {}) {
    if (Number.isFinite(options.timeoutMs) && options.timeoutMs > 0) timeoutMs = options.timeoutMs;
    if (Number.isFinite(options.reshowCooldownMs) && options.reshowCooldownMs >= 0) reshowCooldownMs = options.reshowCooldownMs;
    return {timeoutMs, reshowCooldownMs};
  }

  window.TmuxPrompt = {start, navigation, navigateLive, inspect, closeInspection, refresh, showStatus, observeCodexScreen, acceptPosition, configure, setAutomatic};
})();
