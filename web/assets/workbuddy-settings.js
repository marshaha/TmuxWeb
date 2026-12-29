/* WorkBuddy plugin settings, embedded in the settings panel
 * via TmuxExtensions.registerSettings('workbuddy', …) — the
 * same gear the muse/translate plugins use. One card per
 * account (GET /api/workbuddy/accounts): rename, login state,
 * headless authorization (open auth URL, server polls and
 * stores the token), cookie import fallback, delete.
 * Credential values never come back to the browser. */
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

  async function settings(root) {
    root.innerHTML = '<p class="ts-hint">正在读取 WorkBuddy 账户…</p>';
    let accounts = [];
    // 进行中的 headless 登录按账户记：accountId ->
    // {id, auth_url, timer}。重渲染不丢链接/取消按钮，
    // 多个账户可同时等授权，互不顶掉。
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

    function card(account) {
      const login = pending.get(account.id);
      const mode = account.auth_mode === 'token'
        ? 'Headless 授权（token）'
        : account.auth_mode === 'cookie' ? 'Cookie 导入' : '—';
      return `
      <div class="ts-plugin" data-wb-account="${esc(account.id)}"
           style="flex-direction:column;align-items:stretch">
        <div class="ts-btns" style="align-items:center">
          <input class="ts-input" data-wb-name value="${esc(account.name)}"
            maxlength="60" aria-label="账户名"
            style="flex:1;min-width:120px">
          <button type="button" class="ts-btn" data-wb-rename>改名</button>
          <button type="button" class="ts-btn" data-wb-delete>删除账户</button>
        </div>
        <p class="ts-hint">状态：<strong>${account.logged_in
            ? '已登录' : '未登录'}</strong>
          ${account.is_default ? '· 默认账户' : ''}
          · 登录方式：${esc(mode)}
          ${account.model ? `· 默认模型：${esc(account.model)}` : ''}
          · 任务 ${account.task_count || 0}</p>
        ${account.has_token && account.token_expires_at
          ? `<p class="ts-hint">Token 过期：${esc(when(account.token_expires_at))}（到期自动刷新）</p>` : ''}
        ${account.has_session && account.session_expires_at
          ? `<p class="ts-hint">Cookie 过期：${esc(when(account.session_expires_at))}</p>` : ''}
        <div class="ts-btns">
          <button type="button" class="ts-btn" data-wb-login
            ${login ? 'disabled' : ''}>Headless 登录</button>
          <button type="button" class="ts-btn" data-wb-cancel
            ${login ? '' : 'hidden'}>取消登录</button>
        </div>
        <p class="ts-hint" data-wb-link ${login ? '' : 'hidden'}>${login
          ? '请在浏览器完成授权：'
            + `<a href="${esc(login.auth_url)}" target="_blank"`
            + ' rel="noopener">打开授权链接</a>'
            + '，完成后这里自动生效。' : ''}</p>
        <details>
          <summary>Cookie 导入（兜底）</summary>
          <label>粘贴 Cookie-Editor 导出的 workbuddy.ai JSON 数组
            <textarea class="ts-input" data-wb-cookies rows="4"
              placeholder='[{"name":"...","value":"...","domain":".workbuddy.ai",...}]'></textarea>
          </label>
          <p><button type="button" class="ts-btn" data-wb-import>导入 Cookie</button></p>
        </details>
      </div>`;
    }

    function render(message = '', ok = false) {
      if (!root.isConnected) return;
      root.innerHTML = `
        <fieldset class="tr-options">
          <legend>WorkBuddy</legend>
          <div class="ts-btns" style="align-items:center">
            <input class="ts-input" data-wb-new-name maxlength="60"
              placeholder="新账户名（可选）" aria-label="新账户名"
              style="flex:1;min-width:120px">
            <button type="button" class="ts-btn" data-wb-add>添加账户</button>
            <button type="button" class="ts-btn" data-wb-refresh>刷新状态</button>
          </div>
          ${accounts.length ? accounts.map(card).join('')
            : '<p class="ts-hint">暂无账户，点「添加账户」新建。</p>'}
          <p class="ts-state" data-wb-note></p>
        </fieldset>`;
      note(message, ok);
      wire();
    }

    async function reload(message = '', ok = false) {
      const data = await api('/api/workbuddy/accounts');
      accounts = data.accounts || [];
      // 账户被删/列表变化后，清掉已不存在账户的轮询。
      for (const id of [...pending.keys()])
        if (!accounts.some(account => account.id === id))
          stopPolling(id);
      render(message, ok);
    }

    function wire() {
      // 名称框回车 = 点对应的按钮，别误提交外层设置表单。
      const enter = (input, button) => {
        input.onkeydown = event => {
          if (event.key !== 'Enter') return;
          event.preventDefault();
          button?.click();
        };
      };
      enter(root.querySelector('[data-wb-new-name]'),
            root.querySelector('[data-wb-add]'));
      root.querySelector('[data-wb-refresh]').onclick = () =>
        reload().catch(error => note(error.message));
      root.querySelector('[data-wb-add]').onclick = async event => {
        const button = event.currentTarget;
        const name = root.querySelector('[data-wb-new-name]')
          .value.trim();
        button.disabled = true;
        try {
          const made = await api('/api/workbuddy/accounts', {
            method: 'POST',
            body: JSON.stringify({name}),
          });
          await reload(`账户已添加：${made.name || name}`
            + '，在它的卡片里登录', true);
        } catch (error) {
          note(error.message);
          button.disabled = false;
        }
      };
      root.querySelectorAll('[data-wb-account]').forEach(row => {
        const id = row.dataset.wbAccount;
        const account = accounts.find(item => item.id === id);
        enter(row.querySelector('[data-wb-name]'),
              row.querySelector('[data-wb-rename]'));
        row.querySelector('[data-wb-rename]').onclick = async event => {
          const name = row.querySelector('[data-wb-name]').value.trim();
          if (!name || name === account?.name) return;
          event.currentTarget.disabled = true;
          try {
            await api(accountPath(id), {
              method: 'PATCH',
              body: JSON.stringify({name}),
            });
            await reload(`账户已改名为 ${name}`, true);
          } catch (error) {
            note(error.message);
            event.currentTarget.disabled = false;
          }
        };
        row.querySelector('[data-wb-delete]').onclick = async event => {
          if (!confirm(`删除账户「${account?.name || id}」？`
            + '其登录凭据与任务列表记录会被删除，'
            + 'WorkBuddy 上的记录保留。')) return;
          event.currentTarget.disabled = true;
          stopPolling(id);
          try {
            await api(accountPath(id), {method: 'DELETE'});
            await reload(`账户已删除：${account?.name || id}`, true);
          } catch (error) {
            note(error.message);
            event.currentTarget.disabled = false;
          }
        };
        row.querySelector('[data-wb-login]').onclick = async event => {
          const button = event.currentTarget;
          button.disabled = true;
          note('');
          try {
            const session = await api(
              accountPath(id) + '/login/headless/start',
              {method: 'POST'});
            stopPolling(id);
            const login = {id: session.id,
                           auth_url: session.auth_url, timer: null};
            pending.set(id, login);
            window.open(session.auth_url, '_blank', 'noopener');
            // 就地更新这一张卡，不重渲染整页（别清掉其它卡
            // 里没提交的改名/cookie 文本）。
            const link = row.querySelector('[data-wb-link]');
            link.hidden = false;
            link.innerHTML = '请在浏览器完成授权：'
              + `<a href="${esc(session.auth_url)}" target="_blank"`
              + ' rel="noopener">打开授权链接</a>'
              + '，完成后这里自动生效。';
            row.querySelector('[data-wb-cancel]').hidden = false;
            login.timer = setInterval(async () => {
              if (!root.isConnected) { stopPolling(id); return; }
              try {
                const fresh = await api(accountPath(id)
                  + '/login/headless/status?id='
                  + encodeURIComponent(session.id));
                if (fresh.state === 'waiting') return;
                stopPolling(id);
                await reload(fresh.detail || fresh.state,
                             fresh.state === 'done');
              } catch { /* transient; keep polling */ }
            }, 3000);
          } catch (error) {
            note(error.message);
            button.disabled = false;
          }
        };
        row.querySelector('[data-wb-cancel]').onclick = async () => {
          const login = pending.get(id);
          stopPolling(id);
          await api(accountPath(id) + '/login/headless/cancel', {
            method: 'POST',
            body: JSON.stringify({id: login?.id || ''}),
          }).catch(() => {});
          row.querySelector('[data-wb-link]').hidden = true;
          row.querySelector('[data-wb-cancel]').hidden = true;
          row.querySelector('[data-wb-login]').disabled = false;
          note('已取消登录');
        };
        row.querySelector('[data-wb-import]').onclick = async () => {
          const text = row.querySelector('[data-wb-cookies]')
            .value.trim();
          let cookies;
          try {
            cookies = JSON.parse(text);
            if (!Array.isArray(cookies)) throw new Error();
          } catch {
            note('不是 Cookie-Editor 导出的 JSON 数组');
            return;
          }
          try {
            const result = await api(
              accountPath(id) + '/login/cookies', {
                method: 'POST',
                body: JSON.stringify({cookies}),
              });
            await reload(result.logged_in
              ? `导入成功，${account?.name || id} 已登录`
              : `已导入 ${result.imported || 0} 个 cookie`
                + (result.note ? `：${result.note}` : ''),
              result.logged_in);
          } catch (error) {
            note(error.message);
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
