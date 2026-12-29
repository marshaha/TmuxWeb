/* WorkBuddy plugin settings, embedded in the settings panel
 * via TmuxExtensions.registerSettings('workbuddy', …) — the
 * same gear the muse/translate plugins use, and the same
 * shape as the Muse account page (muse-accounts.js):
 * 「添加 / 重新登录账号」first (adding *is* logging in),
 * then a compact「账号」list (bold name + enable switch +
 * one hint line + 编辑/检测连接状态/删除), per-account
 * operations folded into
 * an edit dialog, cookie import as the folded alternative
 * at the bottom. Credential values never come back to the
 * browser. */
(() => {
  'use strict';
  const esc = value => String(value ?? '').replace(/[&<>"']/g,
    c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;',
           '"': '&quot;', "'": '&#39;'}[c]));

  async function api(path, options = {}) {
    const response = await fetch(path, {
      credentials: 'same-origin',
      // 写接口要 X-Tmuxweb-Workbuddy 标记头（服务端 CSRF
      // write_guard，与插件页一致），缺了设置里全 403。
      headers: {'Content-Type': 'application/json',
                'X-Tmuxweb-Workbuddy': 'page'},
      ...options,
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(data.detail || data.message
        || `请求失败（${response.status}）`);
    }
    return data;
  }

  const when = epoch => epoch
    ? new Date(epoch * 1000).toLocaleString() : '';
  const accountPath = id =>
    '/api/workbuddy/accounts/' + encodeURIComponent(id);
  // Sidebar host rows follow account changes at once (the
  // iOS page posts .hostsChanged for the same reason).
  const hostsChanged = () => document.dispatchEvent(
    new CustomEvent('tmuxweb:plugins-changed'));

  function ensureStyle() {
    if (document.getElementById('tmux-workbuddy-accounts-style'))
      return;
    const style = document.createElement('style');
    style.id = 'tmux-workbuddy-accounts-style';
    style.textContent = `
      .wb-headless{border:1px solid var(--line,#dddcd5);
        border-radius:14px;padding:14px;margin:0 0 14px;
        background:var(--card,#fff)}
      .wb-headless .ts-field input,.wb-headless .ts-field select{
        min-width:0;max-width:100%}
      .wb-headless .ts-btn.primary{min-height:38px}
      [data-wb-accounts] .ts-plugin[data-wb-account]{
        flex-wrap:wrap;align-items:center;margin-bottom:8px}
      [data-wb-accounts] .ts-plugin-main{flex-basis:100%}
      [data-wb-accounts] .ts-btn{max-width:100%;
        white-space:normal;height:auto;min-height:36px}
      .wb-toggle{display:flex;align-items:center;gap:8px;
        width:auto;margin-inline-end:auto;font-size:13px;
        min-height:44px;color:var(--ink);cursor:pointer}
      .wb-toggle input[role=switch]{appearance:none;
        -webkit-appearance:none;flex:none;box-sizing:border-box;
        position:relative;margin:0;width:42px;height:24px;
        border:1px solid var(--line,#dddcd5);border-radius:99px;
        background:color-mix(in srgb,var(--ink) 28%,var(--card));
        cursor:pointer}
      .wb-toggle input::after{content:"";position:absolute;
        inset:2px auto auto 2px;width:18px;height:18px;
        border-radius:50%;background:var(--switch-thumb,#fff);
        box-shadow:0 1px 3px #0003}
      .wb-toggle input:checked{background:#4f9a65;
        border-color:#4f9a65}
      .wb-toggle input:checked::after{transform:translateX(18px)}
      .wb-toggle input:focus-visible{outline:2px solid
        var(--accent,#c96442);outline-offset:3px}
      @media(forced-colors:active){
        .wb-toggle input[role=switch]{appearance:auto}
        .wb-toggle input::after{display:none}}
      @media(max-width:600px){
        [data-wb-accounts] .ts-btn{flex:auto;min-height:44px}}
      .wb-alt{border:1px solid var(--line,#dddcd5);
        border-radius:12px;padding:10px 12px;margin:14px 0}
      .wb-alt>summary{cursor:pointer;font-weight:650;
        font-size:13px;padding:2px 0}
      dialog.wb-dialog{border:1px solid var(--line,#dddcd5);
        border-radius:14px;padding:18px;
        background:var(--card,#fff);color:var(--ink,#242421);
        width:min(460px,92vw);box-sizing:border-box}
      dialog.wb-dialog::backdrop{background:rgba(0,0,0,.32)}
      .wb-dialog h3{margin:0 0 12px;font-size:15px}
      .wb-dialog h4{margin:14px 0 8px;font-size:12.5px}
      .wb-dialog .ts-field{display:flex;flex-direction:column;
        gap:5px;margin-bottom:10px;font-size:12px;
        color:var(--muted,#73716b)}
      .wb-dialog .ts-field input,.wb-dialog .ts-field textarea{
        box-sizing:border-box;width:100%;padding:8px 10px;
        border:1px solid var(--line,#dddcd5);border-radius:9px;
        background:var(--card,#fff);color:inherit;
        font:13px inherit;outline:none}
      .wb-dialog .ts-field input{height:36px}
      .wb-dialog .ts-hint{margin:0 0 10px;
        color:var(--muted,#73716b);font-size:12px;line-height:1.6}
      .wb-dialog .ts-state{margin:6px 0 0;min-height:16px;
        color:var(--muted,#73716b);font-size:12px}
      .wb-dialog .ts-state.bad{color:var(--danger,#b34b43)}
      .wb-dialog .ts-btns{display:flex;flex-wrap:wrap;gap:8px;
        margin-top:8px}
      .wb-dialog .ts-btn{height:auto;min-height:36px;
        max-width:100%;white-space:normal;overflow-wrap:anywhere;
        padding:6px 12px;border:1px solid var(--line,#dddcd5);
        border-radius:9px;background:var(--card,#fff);
        color:inherit;font:500 13px/1.4 system-ui;cursor:pointer}
      @media(pointer:coarse){.wb-dialog .ts-btn{min-height:44px}}
      .wb-dialog .ts-btn:disabled{opacity:.5;cursor:default}
      .wb-dialog .ts-btn.primary{border-color:var(--accent,#c96442);
        background:var(--accent,#c96442);color:#fff}`;
    document.head.appendChild(style);
  }

  function detailLine(account) {
    const mode = account.auth_mode === 'token'
      ? 'Headless 授权（token）'
      : account.auth_mode === 'cookie' ? 'Cookie 导入' : '未登录';
    const parts = [account.id, mode,
      `任务 ${account.task_count || 0}`,
      '连接状态 ' + (account.last_probe?.state
        || (account.logged_in ? '已登录' : '未登录'))];
    if (account.enabled === false) parts.push('已停用');
    if (account.model) parts.push(account.model);
    if (account.has_token && account.token_expires_at)
      parts.push(`Token 过期 ${when(account.token_expires_at)}`);
    if (account.has_session && account.session_expires_at)
      parts.push(`Cookie 过期 ${when(account.session_expires_at)}`);
    return parts.join(' · ');
  }

  async function settings(root) {
    ensureStyle();
    root.innerHTML = '<p class="ts-hint">正在读取 WorkBuddy 账号…</p>';
    let accounts = [];
    let altOpen = false; // 备选折叠区 across re-renders
    // 进行中的 headless 登录按账号记：accountId ->
    // {id, auth_url, timer}。重渲染不丢链接/取消按钮，
    // 多个账号可同时等授权，互不顶掉。
    const pending = new Map();
    const stopPolling = accountId => {
      const login = pending.get(accountId);
      if (login?.timer) clearInterval(login.timer);
      pending.delete(accountId);
    };
    const note = (text, ok) => {
      const box = root.querySelector('[data-wb-note]');
      if (box) {
        box.textContent = text || '';
        box.className = 'ts-state'
          + (ok ? ' good' : text ? ' bad' : '');
      }
    };

    function render(message = '', ok = false) {
      if (!root.isConnected) return;
      const options = accounts.map(account =>
        `<option value="${esc(account.id)}">`
        + `${esc(account.name)}</option>`).join('');
      root.innerHTML = `
        <h3>添加 / 重新登录账号</h3>
        <div class="wb-headless">
          <label class="ts-field">名字（新建时可选）
            <input data-wb-new-name maxlength="60"
              autocomplete="off"></label>
          <label class="ts-field">重新登录已有账号（可选，登录后替换其凭据）
            <select data-wb-target>
              <option value="">新建账号</option>${options}
            </select></label>
          <div class="ts-btns">
            <button type="button" class="ts-btn primary"
              data-wb-login>Headless 登录（推荐）</button>
            <button type="button" class="ts-btn"
              data-wb-add>只添加账号（稍后登录）</button>
            <button type="button" class="ts-btn"
              data-wb-cancel hidden>取消登录</button>
          </div>
          <p class="ts-hint" data-wb-link hidden></p>
          <p class="ts-hint">生成授权链接，在浏览器用
            Google / GitHub / X 等完成登录，服务器自动拿到
            token 并保鲜，不用导出 cookie，也没有常驻浏览器。
            每个账号独立登录、独立任务列表；凭据只存服务器
            （0600），不落本机。</p>
        </div>
        <h3>账号</h3>
        <div data-wb-accounts>${accounts.length
          ? accounts.map(account => `
          <div class="ts-plugin" data-wb-account="${esc(account.id)}">
            <div class="ts-plugin-main">
              <span class="ts-plugin-name">${esc(account.name)}</span>
              ${account.is_default
                ? '<span class="ts-hint">· 默认</span>' : ''}
              <p class="ts-hint">${esc(detailLine(account))}</p>
            </div>
            <label class="wb-toggle">启用
              <input type="checkbox" role="switch" data-wb-enabled
                aria-label="${esc(account.name)} 启用"
                ${account.enabled === false ? '' : 'checked'}></label>
            <button type="button" class="ts-btn" data-wb-edit>编辑</button>
            <button type="button" class="ts-btn" data-wb-probe
              title="检测该账号当前能否连上 WorkBuddy（凭据是否有效）">检测连接状态</button>
            <button type="button" class="ts-btn" data-wb-delete>删除</button>
          </div>`).join('')
          : '<p class="ts-hint">还没有账号，用上方 Headless 登录添加。</p>'}
        </div>
        <details class="wb-alt" data-wb-alt ${altOpen ? 'open' : ''}>
          <summary>备选登录方式（Cookie 导入）</summary>
          <label class="ts-field">导入到账号
            <select data-wb-cookie-target>${options}</select></label>
          <label class="ts-field">粘贴 Cookie-Editor 导出的 workbuddy.ai JSON 数组
            <textarea class="ts-input" data-wb-cookies rows="4"
              placeholder='[{"name":"...","value":"...","domain":".workbuddy.ai",...}]'></textarea>
          </label>
          <div class="ts-btns">
            <button type="button" class="ts-btn"
              data-wb-import>导入 Cookie</button>
          </div>
        </details>
        <p class="ts-state" data-wb-note role="status"></p>`;
      note(message, ok);
      wire();
    }

    async function reload(message = '', ok = false) {
      const data = await api('/api/workbuddy/accounts');
      accounts = data.accounts || [];
      // 账号被删/列表变化后，清掉已不存在账号的轮询。
      for (const id of [...pending.keys()])
        if (!accounts.some(account => account.id === id))
          stopPolling(id);
      render(message, ok);
    }

    // Start (or restart) one account's headless login and
    // poll it to a terminal state. `ui` optionally mirrors
    // the waiting state into a surface (add card / edit
    // dialog); the pending map is the truth across renders.
    async function startLogin(accountId, ui = {}) {
      const session = await api(
        accountPath(accountId) + '/login/headless/start',
        {method: 'POST'});
      stopPolling(accountId);
      const login = {id: session.id,
                     auth_url: session.auth_url, timer: null};
      pending.set(accountId, login);
      window.open(session.auth_url, '_blank', 'noopener');
      ui.waiting?.(login);
      login.timer = setInterval(async () => {
        try {
          const fresh = await api(accountPath(accountId)
            + '/login/headless/status?id='
            + encodeURIComponent(session.id));
          if (fresh.state === 'waiting') return;
          stopPolling(accountId);
          if (fresh.state === 'done') hostsChanged();
          ui.done?.(fresh);
          await reload(fresh.detail || fresh.state,
                       fresh.state === 'done');
        } catch { /* transient; keep polling */ }
      }, 3000);
      return login;
    }

    async function cancelLogin(accountId) {
      const login = pending.get(accountId);
      stopPolling(accountId);
      await api(accountPath(accountId) + '/login/headless/cancel', {
        method: 'POST',
        body: JSON.stringify({id: login?.id || ''}),
      }).catch(() => {});
    }

    async function importCookies(accountId, text) {
      let cookies;
      try {
        cookies = JSON.parse(text);
        if (!Array.isArray(cookies)) throw new Error();
      } catch {
        throw new Error('不是 Cookie-Editor 导出的 JSON 数组');
      }
      const result = await api(
        accountPath(accountId) + '/login/cookies', {
          method: 'POST',
          body: JSON.stringify({cookies}),
        });
      hostsChanged();
      return result;
    }

    function editAccount(account) {
      const dialog = document.createElement('dialog');
      dialog.className = 'wb-dialog';
      dialog.innerHTML = `
        <form method="dialog">
          <h3>编辑 WorkBuddy 账号</h3>
          <label class="ts-field">别名
            <input data-f="name" maxlength="60"
              value="${esc(account.name)}"></label>
          <p class="ts-hint">${esc(detailLine(account))}</p>
          <h4>${account.logged_in ? '重新登录' : '登录'}（Headless，推荐）</h4>
          <div class="ts-btns">
            <button type="button" class="ts-btn primary"
              data-wb-login>Headless 登录</button>
            <button type="button" class="ts-btn"
              data-wb-cancel hidden>取消登录</button>
          </div>
          <p class="ts-hint" data-wb-link hidden></p>
          <details class="wb-alt">
            <summary>备选：Cookie 导入</summary>
            <label class="ts-field">粘贴 Cookie-Editor 导出的 workbuddy.ai JSON 数组
              <textarea data-f="cookies" rows="4"
                placeholder='[{"name":"...","value":"...","domain":".workbuddy.ai",...}]'></textarea>
            </label>
            <div class="ts-btns">
              <button type="button" class="ts-btn"
                data-wb-import>导入 Cookie</button>
            </div>
          </details>
          <p class="ts-state" data-msg role="status"></p>
          <div class="ts-btns">
            <button type="button" class="ts-btn primary"
              data-save>保存</button>
            <button type="button" class="ts-btn"
              data-delete>删除</button>
            <button type="button" class="ts-btn"
              data-close>关闭</button>
          </div>
        </form>`;
      document.body.appendChild(dialog);
      const msg = (text, bad) => {
        const box = dialog.querySelector('[data-msg]');
        box.textContent = text || '';
        box.className = 'ts-state' + (bad ? ' bad' : '');
      };
      const link = dialog.querySelector('[data-wb-link]');
      const cancelBtn = dialog.querySelector('[data-wb-cancel]');
      const loginBtn = dialog.querySelector('[data-wb-login]');
      const waiting = login => {
        loginBtn.disabled = true;
        cancelBtn.hidden = false;
        link.hidden = false;
        link.innerHTML = '请在浏览器完成授权：'
          + `<a href="${esc(login.auth_url)}" target="_blank"`
          + ' rel="noopener">打开授权链接</a>'
          + '，完成后这里自动生效。';
      };
      // A login started before the dialog opened (add card)
      // is still waiting: mirror it instead of offering a
      // second start that would orphan the first link.
      const live = pending.get(account.id);
      if (live) waiting(live);
      dialog.querySelector('form').onsubmit =
        event => event.preventDefault();
      dialog.addEventListener('close', () => dialog.remove());
      dialog.querySelector('[data-close]').onclick =
        () => dialog.close();
      loginBtn.onclick = async () => {
        loginBtn.disabled = true;
        msg('');
        try {
          await startLogin(account.id, {
            waiting,
            done: fresh => {
              if (!dialog.isConnected) return;
              loginBtn.disabled = false;
              cancelBtn.hidden = true;
              link.hidden = true;
              msg(fresh.detail || fresh.state,
                  fresh.state !== 'done');
            },
          });
        } catch (error) {
          msg(error.message, true);
          loginBtn.disabled = false;
        }
      };
      cancelBtn.onclick = async () => {
        await cancelLogin(account.id);
        loginBtn.disabled = false;
        cancelBtn.hidden = true;
        link.hidden = true;
        msg('已取消登录');
      };
      dialog.querySelector('[data-wb-import]').onclick =
        async () => {
          try {
            const result = await importCookies(
              account.id,
              dialog.querySelector('[data-f="cookies"]')
                .value.trim());
            msg(result.logged_in
              ? '导入成功，已登录'
              : `已导入 ${result.imported || 0} 个 cookie`
                + (result.note ? `：${result.note}` : ''),
              !result.logged_in);
            await reload();
          } catch (error) { msg(error.message, true); }
        };
      dialog.querySelector('[data-save]').onclick = async () => {
        const name = dialog.querySelector('[data-f="name"]')
          .value.trim();
        if (!name) { msg('别名不能为空', true); return; }
        try {
          if (name !== account.name) {
            await api(accountPath(account.id), {
              method: 'PATCH',
              body: JSON.stringify({name}),
            });
            hostsChanged();
          }
          dialog.close();
          await reload(`账号已保存：${name}`, true);
        } catch (error) { msg(error.message, true); }
      };
      dialog.querySelector('[data-delete]').onclick = async () => {
        if (!confirm(`删除账号「${account.name}」？`
          + '其登录凭据与任务列表记录会被删除，'
          + 'WorkBuddy 上的记录保留。')) return;
        stopPolling(account.id);
        try {
          await api(accountPath(account.id), {method: 'DELETE'});
          hostsChanged();
          dialog.close();
          await reload(`账号已删除：${account.name}`, true);
        } catch (error) { msg(error.message, true); }
      };
      dialog.showModal();
    }

    function wire() {
      const alt = root.querySelector('[data-wb-alt]');
      alt.ontoggle = () => { altOpen = alt.open; };
      const nameInput = root.querySelector('[data-wb-new-name]');
      const target = root.querySelector('[data-wb-target]');
      const loginBtn = root.querySelector('[data-wb-login]');
      const addBtn = root.querySelector('[data-wb-add]');
      const cancelBtn = root.querySelector('[data-wb-cancel]');
      const link = root.querySelector('[data-wb-link]');
      // 名字框回车 = 点主登录按钮，别误提交外层设置表单。
      nameInput.onkeydown = event => {
        if (event.key !== 'Enter') return;
        event.preventDefault();
        loginBtn.click();
      };
      // Mirror a still-waiting login from before this render.
      const live = [...pending.entries()][0];
      if (live) {
        loginBtn.disabled = true;
        cancelBtn.hidden = false;
        cancelBtn.dataset.wbAccount = live[0];
        link.hidden = false;
        link.innerHTML = '请在浏览器完成授权：'
          + `<a href="${esc(live[1].auth_url)}" target="_blank"`
          + ' rel="noopener">打开授权链接</a>'
          + '，完成后这里自动生效。';
      }
      loginBtn.onclick = async () => {
        loginBtn.disabled = true;
        addBtn.disabled = true;
        note('');
        try {
          let accountId = target.value;
          if (!accountId) {
            const made = await api('/api/workbuddy/accounts', {
              method: 'POST',
              body: JSON.stringify(
                {name: nameInput.value.trim()}),
            });
            accountId = made.id;
            hostsChanged();
          }
          await startLogin(accountId, {
            waiting: login => {
              cancelBtn.hidden = false;
              cancelBtn.dataset.wbAccount = accountId;
              link.hidden = false;
              link.innerHTML = '请在浏览器完成授权：'
                + `<a href="${esc(login.auth_url)}"`
                + ' target="_blank" rel="noopener">打开授权链接</a>'
                + '，完成后这里自动生效。';
            },
          });
        } catch (error) {
          note(error.message);
          loginBtn.disabled = false;
          addBtn.disabled = false;
        }
      };
      addBtn.onclick = async () => {
        addBtn.disabled = true;
        try {
          const made = await api('/api/workbuddy/accounts', {
            method: 'POST',
            body: JSON.stringify({name: nameInput.value.trim()}),
          });
          hostsChanged();
          await reload(`账号已添加：${made.name}`
            + '，在它的编辑页里登录', true);
        } catch (error) {
          note(error.message);
          addBtn.disabled = false;
        }
      };
      cancelBtn.onclick = async () => {
        const accountId = cancelBtn.dataset.wbAccount;
        if (accountId) await cancelLogin(accountId);
        loginBtn.disabled = false;
        addBtn.disabled = false;
        cancelBtn.hidden = true;
        link.hidden = true;
        note('已取消登录');
      };
      root.querySelector('[data-wb-import]').onclick =
        async () => {
          const accountId =
            root.querySelector('[data-wb-cookie-target]').value;
          if (!accountId) { note('还没有账号，先添加'); return; }
          try {
            const result = await importCookies(
              accountId,
              root.querySelector('[data-wb-cookies]').value.trim());
            const account = accounts.find(
              item => item.id === accountId);
            await reload(result.logged_in
              ? `导入成功，${account?.name || accountId} 已登录`
              : `已导入 ${result.imported || 0} 个 cookie`
                + (result.note ? `：${result.note}` : ''),
              result.logged_in);
          } catch (error) { note(error.message); }
        };
      root.querySelectorAll('[data-wb-account]').forEach(row => {
        const id = row.dataset.wbAccount;
        const account = accounts.find(item => item.id === id);
        row.querySelector('[data-wb-edit]').onclick =
          () => account && editAccount(account);
        row.querySelector('[data-wb-enabled]').onchange =
          async event => {
            const enabled = event.currentTarget.checked;
            event.currentTarget.disabled = true;
            try {
              await api(accountPath(id), {
                method: 'PATCH',
                body: JSON.stringify({enabled}),
              });
              hostsChanged();
              await reload(enabled ? '账号已启用' : '账号已停用',
                           true);
            } catch (error) {
              note(error.message);
              await reload().catch(() => {});
            }
          };
        row.querySelector('[data-wb-probe]').onclick =
          async event => {
            event.currentTarget.disabled = true;
            try {
              const result = await api(
                accountPath(id) + '/probe', {method: 'POST'});
              await reload(`${result.probe?.state || result.state}`
                + ` — ${result.probe?.detail || result.detail || ''}`,
                result.ok);
            } catch (error) {
              note(error.message);
              event.currentTarget.disabled = false;
            }
          };
        row.querySelector('[data-wb-delete]').onclick =
          async event => {
            if (!confirm(`删除账号「${account?.name || id}」？`
              + '其登录凭据与任务列表记录会被删除，'
              + 'WorkBuddy 上的记录保留。')) return;
            event.currentTarget.disabled = true;
            stopPolling(id);
            try {
              await api(accountPath(id), {method: 'DELETE'});
              hostsChanged();
              await reload(`账号已删除：${account?.name || id}`,
                           true);
            } catch (error) {
              note(error.message);
              event.currentTarget.disabled = false;
            }
          };
      });
    }

    try {
      await reload();
    } catch (error) {
      if (root.isConnected) root.textContent = error.message;
    }
  }

  window.TmuxExtensions?.registerSettings?.('workbuddy', settings);
  window.TmuxWorkBuddySettings = {settings};
})();
