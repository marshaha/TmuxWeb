/* Muse plugin settings: headless accounts + optional server browser login.
 * Credentials are write-only here: the API never returns them, the
 * import box is cleared after submit, and nothing is kept in
 * localStorage. */
(() => {
  const esc = value => String(value ?? '').replace(/[&<>"']/g,
    c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  async function api(path, options = {}) {
    const response = await fetch(path, {
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json',
                 'X-Tmuxweb-Muse': 'chat', ...(options.headers || {}) },
      ...options,
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || `请求失败 ${response.status}`);
    return data;
  }

  async function settings(root) {
    root.innerHTML = '<p class="ts-hint">正在读取 Muse 账号…</p>';
    let state;
    try {
      const [accounts, headless] = await Promise.all([
        api('/api/muse/accounts'), api('/api/muse/headless/settings')]);
      state = { accounts: accounts.items || [],
                settings: headless.settings || {},
                browser: headless.browser_login || {} };
    } catch (error) {
      root.textContent = error.message;
      return;
    }
    if (!root.isConnected) return;
    let browserSession = null;

    function render(message = '', bad = false) {
      const s = state.settings;
      const browser = state.browser;
      root.innerHTML = `
        <p class="ts-hint">Headless 后端：daemon 用 Noise 直连 side chat，
          发送前失败回退 hook，发送后不回退（防重复发送）。默认关闭，
          全局开关与每账号开关都打开才生效。凭据加密存服务器（0600），
          界面永不回显。ingress 白名单 hatch.metaaivm.com。</p>
        <label class="ts-field"><span>启用 headless 后端</span>
          <input type="checkbox" data-setting="headless_enabled"
            ${s.headless_enabled ? 'checked' : ''}></label>
        <label class="ts-field"><span>启用服务器浏览器登录（headful Chrome + noVNC，
          仅 tailnet，一次性容器，导出后销毁）</span>
          <input type="checkbox" data-setting="browser_login_enabled"
            ${s.browser_login_enabled ? 'checked' : ''}></label>
        ${browser.available === false
          ? `<p class="ts-hint">服务器缺少组件：${esc((browser.missing || []).join('、'))}</p>` : ''}
        <h3>账号</h3>
        <div data-accounts>${state.accounts.length ? state.accounts.map(row => `
          <div class="ts-plugin" data-account="${esc(row.id)}">
            <div class="ts-plugin-main">
              <span class="ts-plugin-name">${esc(row.name)}</span>
              <p class="ts-hint">${esc(row.id)} · Muse ${esc(row.muse_id || '未绑定')}
                · cookie ${row.cookie_count} · ${esc(row.source)}
                · 指纹 ${esc(row.fingerprint)}
                ${row.last_probe ? `· probe ${esc(row.last_probe.state)}` : ''}
                ${row.proxy ? `· 代理 ${esc(row.proxy)}` : ''}</p>
            </div>
            <label class="ts-hint">headless
              <input type="checkbox" data-headless ${row.headless_enabled ? 'checked' : ''}></label>
            <button type="button" class="ts-btn" data-edit>编辑</button>
            <button type="button" class="ts-btn" data-probe>Probe</button>
            <button type="button" class="ts-btn" data-delete>删除</button>
          </div>`).join('') : '<p class="ts-hint">还没有账号，导入会话导出 JSON 或用服务器浏览器登录。</p>'}
        </div>
        <h3>导入账号</h3>
        <label class="ts-field">名字<input data-name autocomplete="off"></label>
        <label class="ts-field">绑定 muse_id（可选）<input data-muse autocomplete="off"></label>
        <label class="ts-field">会话导出 JSON（cookies/token，提交后即清空）
          <textarea data-credential rows="5" autocomplete="off" spellcheck="false"></textarea></label>
        <label class="ts-field">或选导出文件
          <input type="file" data-file accept=".json,application/json"></label>
        <div class="ts-btns"><button type="button" class="ts-btn primary" data-import>导入</button></div>
        <h3>服务器浏览器登录</h3>
        <p class="ts-hint">在一次性登录容器（经宿主机 7890 代理）里亲自登录 Muse，完成后点导出，
          会话进加密账号库，容器与 profile 随即销毁，下个账号新容器。密码只进 Muse 登录页，服务器不存密码。
          仅 tailnet 可用，会话 15 分钟过期。</p>
        <label class="ts-field">重新登录已有账号（可选，导出替换其凭据）
          <select data-relogin-target>
            <option value="">新建账号</option>
            ${state.accounts.map(row =>
              `<option value="${esc(row.id)}">${esc(row.name)}</option>`).join('')}
          </select></label>
        <div class="ts-btns">
          <button type="button" class="ts-btn" data-browser-start
            ${s.browser_login_enabled && browser.available ? '' : 'disabled'}>开始登录</button>
          <button type="button" class="ts-btn" data-browser-export disabled>完成登录，导出会话</button>
          <button type="button" class="ts-btn" data-browser-stop disabled>停止</button>
        </div>
        <div data-vnc></div>
        <p class="ts-state ${bad ? 'bad' : ''}" role="status">${esc(message)}</p>`;
      wire();
    }

    async function reload(message) {
      const [accounts, headless] = await Promise.all([
        api('/api/muse/accounts'), api('/api/muse/headless/settings')]);
      state = { accounts: accounts.items || [],
                settings: headless.settings || {},
                browser: headless.browser_login || {} };
      render(message);
    }

    function wire() {
      root.querySelectorAll('[data-setting]').forEach(box => {
        box.onchange = async () => {
          try {
            await api('/api/muse/headless/settings', {
              method: 'PATCH',
              body: JSON.stringify({ [box.dataset.setting]: box.checked }) });
            await reload('设置已保存');
          } catch (error) { render(error.message, true); }
        };
      });
      root.querySelectorAll('[data-account]').forEach(row => {
        const id = row.dataset.account;
        row.querySelector('[data-headless]').onchange = async event => {
          try {
            await api(`/api/muse/accounts/${encodeURIComponent(id)}`, {
              method: 'PATCH',
              body: JSON.stringify({ headless_enabled: event.target.checked }) });
            await reload('账号已更新');
          } catch (error) { render(error.message, true); }
        };
        row.querySelector('[data-edit]').onclick = () =>
          editAccount(id, () => reload('账号已更新'));
        row.querySelector('[data-probe]').onclick = async () => {
          try {
            const result = await api(
              `/api/muse/accounts/${encodeURIComponent(id)}/probe`,
              { method: 'POST', body: '{}' });
            await reload(`probe: ${result.probe.state} — ${result.probe.detail || ''}`);
          } catch (error) { render(error.message, true); }
        };
        row.querySelector('[data-delete]').onclick = async () => {
          if (!confirm('删除这个 Muse 账号及其加密凭据？')) return;
          try {
            await api(`/api/muse/accounts/${encodeURIComponent(id)}`,
                      { method: 'DELETE' });
            await reload('账号已删除');
          } catch (error) { render(error.message, true); }
        };
      });
      const file = root.querySelector('[data-file]');
      file.onchange = async () => {
        if (file.files[0]) {
          root.querySelector('[data-credential]').value =
            await file.files[0].text();
        }
      };
      root.querySelector('[data-import]').onclick = async () => {
        const box = root.querySelector('[data-credential]');
        try {
          const credential = JSON.parse(box.value);
          await api('/api/muse/accounts', {
            method: 'POST',
            body: JSON.stringify({
              credential,
              name: root.querySelector('[data-name]').value,
              muse_id: root.querySelector('[data-muse]').value || null,
              source: 'web_import' }) });
          box.value = '';
          await reload('账号已导入（凭据加密存储，不回显）');
        } catch (error) {
          box.value = '';
          render(error.message, true);
        }
      };
      root.querySelector('[data-browser-start]').onclick = async () => {
        try {
          browserSession = await api('/api/muse/browser-login/start', {
            method: 'POST',
            body: JSON.stringify({
              name: root.querySelector('[data-name]').value,
              muse_id: root.querySelector('[data-muse]').value || null }) });
          const frame = document.createElement('iframe');
          frame.src = browserSession.vnc_path
            + `&token=${encodeURIComponent(browserSession.token)}`;
          frame.style.cssText = 'width:100%;height:520px;border:0';
          frame.title = '服务器浏览器（noVNC）';
          root.querySelector('[data-vnc]').replaceChildren(frame);
          root.querySelector('[data-browser-export]').disabled = false;
          root.querySelector('[data-browser-stop]').disabled = false;
        } catch (error) { render(error.message, true); }
      };
      root.querySelector('[data-browser-export]').onclick = async () => {
        if (!browserSession) return;
        try {
          await api(`/api/muse/browser-login/${browserSession.id}/export`, {
            method: 'POST',
            body: JSON.stringify({
              token: browserSession.token,
              name: root.querySelector('[data-name]').value,
              muse_id: root.querySelector('[data-muse]').value || null,
              account_id: root.querySelector('[data-relogin-target]').value || null }) });
          browserSession = null;
          await reload('会话已导出到加密账号库');
        } catch (error) { render(error.message, true); }
      };
      root.querySelector('[data-browser-stop]').onclick = async () => {
        if (!browserSession) return;
        try {
          await api(`/api/muse/browser-login/${browserSession.id}/stop`, {
            method: 'POST',
            body: JSON.stringify({ token: browserSession.token }) });
          browserSession = null;
          await reload('浏览器登录会话已停止');
        } catch (error) { render(error.message, true); }
      };
    }

    root.addEventListener('settings-close', () => {
      // Leaving settings stops the server browser: a logged-in
      // container (and its profile) must not sit unattended.
      if (browserSession) {
        fetch(`/api/muse/browser-login/${browserSession.id}/stop`, {
          method: 'POST', credentials: 'same-origin', keepalive: true,
          headers: { 'Content-Type': 'application/json',
                     'X-Tmuxweb-Muse': 'chat' },
          body: JSON.stringify({ token: browserSession.token }),
        }).catch(() => {});
        browserSession = null;
      }
    }, { once: true });

    render();
  }

  /* Shared account editor: settings page and sidebar account
   * groups both open this dialog. Alias / bound muse / switches /
   * proxy, re-login by importing a fresh export (replaces the
   * credential in place), probe, delete with confirmation. */
  async function editAccount(id, onChange) {
    let row;
    try {
      row = await api(`/api/muse/accounts/${encodeURIComponent(id)}`);
    } catch (error) { alert(error.message); return; }
    const dialog = document.createElement('dialog');
    dialog.innerHTML = `
      <form method="dialog" style="min-width:min(420px,90vw)">
        <h3>编辑 Muse 账号</h3>
        <label class="ts-field">别名
          <input data-f="name" value="${esc(row.name)}"></label>
        <label class="ts-field">绑定 muse_id（可选）
          <input data-f="muse_id" value="${esc(row.muse_id || '')}"
            autocomplete="off"></label>
        <label class="ts-field"><span>启用账号</span>
          <input type="checkbox" data-f="enabled"
            ${row.enabled ? 'checked' : ''}></label>
        <label class="ts-field"><span>headless 后端</span>
          <input type="checkbox" data-f="headless_enabled"
            ${row.headless_enabled ? 'checked' : ''}></label>
        <label class="ts-field">代理（留空用服务器默认）
          <input data-f="proxy" value="${esc(row.proxy || '')}"
            placeholder="http://127.0.0.1:7890" autocomplete="off"></label>
        <p class="ts-hint">${esc(row.id)} · cookie ${row.cookie_count}
          · ${esc(row.source)} · 指纹 ${esc(row.fingerprint)}
          ${row.last_probe ? `· probe ${esc(row.last_probe.state)}` : ''}</p>
        <label class="ts-field">重新登录：粘贴新会话导出 JSON（替换凭据，提交后清空）
          <textarea data-f="credential" rows="4" autocomplete="off"
            spellcheck="false"></textarea></label>
        <p class="ts-state" data-msg role="status"></p>
        <div class="ts-btns">
          <button type="button" class="ts-btn primary" data-save>保存</button>
          <button type="button" class="ts-btn" data-relogin>重新登录</button>
          <button type="button" class="ts-btn" data-probe>Probe</button>
          <button type="button" class="ts-btn" data-delete>删除</button>
          <button type="button" class="ts-btn" data-close>关闭</button>
        </div>
      </form>`;
    document.body.appendChild(dialog);
    const field = name => dialog.querySelector(`[data-f="${name}"]`);
    const msg = text => { dialog.querySelector('[data-msg]').textContent = text; };
    const done = () => { dialog.close(); dialog.remove(); onChange?.(); };
    dialog.querySelector('[data-close]').onclick = () => {
      dialog.close(); dialog.remove();
    };
    dialog.querySelector('[data-save]').onclick = async () => {
      const proxy = field('proxy').value.trim();
      try {
        await api(`/api/muse/accounts/${encodeURIComponent(id)}`, {
          method: 'PATCH',
          body: JSON.stringify({
            name: field('name').value,
            ...(field('muse_id').value.trim()
              ? { muse_id: field('muse_id').value.trim() }
              : { clear_muse_id: true }),
            enabled: field('enabled').checked,
            headless_enabled: field('headless_enabled').checked,
            ...(proxy ? { proxy } : { clear_proxy: true }),
          }) });
        done();
      } catch (error) { msg(error.message); }
    };
    dialog.querySelector('[data-relogin]').onclick = async () => {
      const box = field('credential');
      try {
        const credential = JSON.parse(box.value);
        await api(`/api/muse/accounts/${encodeURIComponent(id)}`, {
          method: 'PATCH',
          body: JSON.stringify({ credential, source: 'web_relogin' }) });
        box.value = '';
        msg('已重新登录，凭据已替换');
        onChange?.();
      } catch (error) { box.value = ''; msg(error.message); }
    };
    dialog.querySelector('[data-probe]').onclick = async () => {
      try {
        const result = await api(
          `/api/muse/accounts/${encodeURIComponent(id)}/probe`,
          { method: 'POST', body: '{}' });
        msg(`probe: ${result.probe.state} — ${result.probe.detail || ''}`);
        onChange?.();
      } catch (error) { msg(error.message); }
    };
    dialog.querySelector('[data-delete]').onclick = async () => {
      if (!confirm(`删除账号 ${row.name} 及其加密凭据？`)) return;
      try {
        await api(`/api/muse/accounts/${encodeURIComponent(id)}`,
                  { method: 'DELETE' });
        done();
      } catch (error) { msg(error.message); }
    };
    dialog.showModal();
  }

  window.TmuxMuseAccounts = { settings, editAccount };
})();
