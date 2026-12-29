/* WorkBuddy plugin settings, embedded in the settings panel
 * via TmuxExtensions.registerSettings('workbuddy', …) — the
 * same gear the muse/translate plugins use. Login state,
 * headless authorization (open auth URL, server polls and
 * stores the token), cookie import fallback. Credential
 * values never come back to the browser. */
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

  async function settings(root) {
    root.innerHTML = '<p class="ts-hint">正在读取 WorkBuddy 状态…</p>';
    let timer = null;
    const stopPolling = () => {
      if (timer) { clearInterval(timer); timer = null; }
    };
    const note = (text, ok) => {
      const box = root.querySelector('[data-wb-note]');
      if (box) {
        box.textContent = text || '';
        box.className = 'ts-state' + (ok ? ' ok' : text ? ' bad' : '');
      }
    };

    async function render() {
      let status;
      try {
        status = await api('/api/workbuddy/status');
      } catch (error) {
        if (root.isConnected) root.textContent = error.message;
        return;
      }
      if (!root.isConnected) return;
      const mode = status.auth_mode === 'token'
        ? 'Headless 授权（token）'
        : status.auth_mode === 'cookie' ? 'Cookie 导入' : '—';
      root.innerHTML = `
        <fieldset class="tr-options">
          <legend>WorkBuddy</legend>
          <p class="ts-hint">状态：<strong>${status.logged_in
            ? '已登录' : '未登录'}</strong>
            · 登录方式：${esc(mode)}
            ${status.model ? `· 默认模型：${esc(status.model)}` : ''}</p>
          ${status.has_token && status.token_expires_at
            ? `<p class="ts-hint">Token 过期：${esc(when(status.token_expires_at))}（到期自动刷新）</p>` : ''}
          ${status.has_session && status.session_expires_at
            ? `<p class="ts-hint">Cookie 过期：${esc(when(status.session_expires_at))}</p>` : ''}
          ${status.note ? `<p class="ts-hint">${esc(status.note)}</p>` : ''}
          <p>
            <button type="button" class="ts-btn" data-wb-login>Headless 登录</button>
            <button type="button" class="ts-btn" data-wb-cancel hidden>取消登录</button>
            <button type="button" class="ts-btn" data-wb-refresh>刷新状态</button>
          </p>
          <p class="ts-hint" data-wb-link hidden></p>
          <label>Cookie 导入（兜底）
            <textarea class="ts-input" data-wb-cookies rows="4"
              placeholder='粘贴 Cookie-Editor 导出的 workbuddy.ai JSON 数组'></textarea>
          </label>
          <p><button type="button" class="ts-btn" data-wb-import>导入 Cookie</button></p>
          <p class="ts-state" data-wb-note></p>
        </fieldset>`;

      root.querySelector('[data-wb-refresh]').onclick = () => {
        stopPolling(); render();
      };
      root.querySelector('[data-wb-login]').onclick = async event => {
        const button = event.currentTarget;
        button.disabled = true;
        note('');
        try {
          const session = await api(
            '/api/workbuddy/login/headless/start', {method: 'POST'});
          const link = root.querySelector('[data-wb-link]');
          const cancel = root.querySelector('[data-wb-cancel]');
          link.hidden = false;
          link.innerHTML = '请在浏览器完成授权：'
            + `<a href="${esc(session.auth_url)}" target="_blank"`
            + ` rel="noopener">打开授权链接</a>`
            + '，完成后这里自动生效。';
          window.open(session.auth_url, '_blank', 'noopener');
          cancel.hidden = false;
          cancel.onclick = async () => {
            stopPolling();
            await api('/api/workbuddy/login/headless/cancel', {
              method: 'POST',
              body: JSON.stringify({id: session.id}),
            }).catch(() => {});
            render();
          };
          stopPolling();
          timer = setInterval(async () => {
            if (!root.isConnected) { stopPolling(); return; }
            try {
              const fresh = await api(
                '/api/workbuddy/login/headless/status?id='
                + encodeURIComponent(session.id));
              if (fresh.state === 'waiting') return;
              stopPolling();
              await render();
              note(fresh.detail || fresh.state,
                   fresh.state === 'done');
            } catch { /* transient; keep polling */ }
          }, 3000);
        } catch (error) {
          note(error.message);
          button.disabled = false;
        }
      };
      root.querySelector('[data-wb-import]').onclick = async () => {
        const text = root.querySelector('[data-wb-cookies]')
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
          const result = await api('/api/workbuddy/login/cookies', {
            method: 'POST',
            body: JSON.stringify({cookies}),
          });
          await render();
          note(result.logged_in ? '导入成功，已登录'
            : `已导入 ${result.imported || 0} 个 cookie`
              + (result.note ? `：${result.note}` : ''),
            result.logged_in);
        } catch (error) {
          note(error.message);
        }
      };
    }
    await render();
  }

  window.TmuxExtensions?.registerSettings?.('workbuddy', settings);
  window.TmuxWorkBuddySettings = {settings};
})();
