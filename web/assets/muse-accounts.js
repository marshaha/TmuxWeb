/* Muse plugin settings + sidebar account dialogs.
 *
 * Default login is pure headless: phone/email + one-time code in
 * two steps (POST /api/muse/headless-login/start, poll
 * GET /api/muse/headless-login/{id}, POST .../otp, POST .../cancel).
 * Importing a session export and the kVNC server-browser login are
 * fallbacks, folded into a <details> "备选" section everywhere.
 *
 * Credentials are write-only here: the API never returns them, the
 * import box is cleared after submit, the code box is cleared after
 * verify, and nothing is kept in localStorage. */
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
    if (!response.ok) {
      const error = new Error(data.detail || `请求失败 ${response.status}`);
      error.status = response.status;
      throw error;
    }
    return data;
  }

  /* The sidebar dialogs can open on pages without settings.js, so
   * the account UI carries its own minimal styles (scoped, once). */
  function ensureStyle() {
    if (document.getElementById('tmux-muse-accounts-style')) return;
    const style = document.createElement('style');
    style.id = 'tmux-muse-accounts-style';
    style.textContent = `
      /* A boolean uses the Settings switch geometry, independent of text field sizing. */
      .tma-toggle{display:flex;align-items:center;justify-content:space-between;gap:14px;min-height:44px;
        width:100%;font-size:14px;line-height:1.45;color:var(--ink);cursor:pointer;overflow-wrap:anywhere}
      .tma-toggle input[role=switch]{appearance:none;-webkit-appearance:none;flex:none;box-sizing:border-box;
        position:relative;margin:0;width:42px;height:24px;border:1px solid var(--line,#dddcd5);border-radius:99px;
        background:color-mix(in srgb,var(--ink) 28%,var(--card));cursor:pointer}
      .tma-toggle input::after{content:"";position:absolute;inset:2px auto auto 2px;width:18px;height:18px;
        border-radius:50%;background:var(--switch-thumb,#fff);box-shadow:0 1px 3px #0003}
      .tma-toggle input:checked{background:#4f9a65;border-color:#4f9a65}
      .tma-toggle input:checked::after{transform:translateX(18px)}
      .tma-toggle input:focus-visible{outline:2px solid var(--accent,#c96442);outline-offset:3px}
      @media(prefers-reduced-motion:no-preference){
        .tma-toggle input,.tma-toggle input::after{transition:background .15s,border-color .15s,transform .15s}}
      @media(forced-colors:active){
        .tma-toggle input[role=switch]{appearance:auto}
        .tma-toggle input::after{display:none}}
      .tma-links{display:grid;gap:10px;margin-bottom:12px;padding:12px;background:var(--card);
        border:1px solid var(--line);border-radius:14px;min-width:0;overflow-wrap:anywhere}
      .tma-links summary{cursor:pointer;font-weight:600;padding:5px 0}
      .tma-links :is(input,select,textarea){box-sizing:border-box;width:100%;max-width:100%;min-width:0}
      .tma-links .ts-field{margin:8px 0}
      .tma-links .ts-btn{height:auto;min-height:38px;white-space:normal;max-width:100%}
      .tma-links .ts-hint{margin:6px 0;line-height:1.5}
      .tma-links [data-link-row]{border-top:1px solid var(--line);padding-top:10px;margin-top:10px}
      .tma-links [data-link-secret]{padding:10px;border-radius:10px;background:var(--surface2);margin-top:10px}
      .tma-links [data-link-secret] textarea{font:13px/1.5 monospace;resize:vertical;color:var(--ink);background:var(--card)}
      .tma-backend{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:4px 14px 12px}
      .tma-backend .ts-hint{margin:0;line-height:1.6}
      [data-accounts] .ts-plugin[data-account]{flex-wrap:wrap;align-items:center;margin-bottom:8px}
      [data-accounts] .ts-plugin-main{flex-basis:100%}
      [data-accounts] .tma-toggle{width:auto;gap:8px;margin-inline-end:auto;font-size:13px}
      [data-accounts] .ts-btn{max-width:100%;white-space:normal;height:auto;min-height:36px}
      @media(max-width:600px){
        [data-accounts] .tma-toggle{width:100%}
        [data-accounts] .ts-btn{flex:auto;min-height:44px}}
      .tma-headless{border:1px solid var(--line,#dddcd5);border-radius:14px;
        padding:14px;margin:0 0 14px;background:var(--card,#fff)}
      .tma-headless .ts-field input,.tma-headless .ts-field select{min-width:0;max-width:100%}
      .tma-headless .ts-btn.primary{min-height:38px}
      .tma-headless .ts-state:empty{display:none}
      @media(max-width:600px){.tma-headless .ts-btns .ts-btn{flex:auto;min-height:44px}}

      .tma-headless [hidden]{display:none!important}
      .tma-headless .tma-otp input{letter-spacing:.35em;font-size:16px;text-align:center}
      .tma-alt{border:1px solid var(--line,#dddcd5);border-radius:12px;
        padding:10px 12px;margin:14px 0}
      .tma-alt>summary{cursor:pointer;font-weight:650;font-size:13px;padding:2px 0}
      .tma-alt h4{margin:16px 0 12px;font-size:14px}
      .tma-alt .ts-file+h4{border-top:1px solid var(--line);padding-top:16px}
      .tma-alt .ts-file [data-pick]{color:var(--accent);font-weight:600}
      .tma-alt .ts-file [data-clear]{min-width:36px;padding-inline:6px}
      .tma-alt .ts-file [hidden]{display:none}
      .tma-alt .ts-file .ts-file-name{overflow-wrap:anywhere}
      .tma-alt .ts-btns{align-items:stretch}
      .tma-alt .tma-toggle{margin-bottom:12px}
      @media(max-width:480px){
        .tma-alt .ts-file{display:grid;grid-template-columns:minmax(0,1fr) auto auto;gap:8px}
        .tma-alt .ts-file .ts-file-name{grid-column:1/-1;grid-row:2}
        .tma-alt .ts-file [data-import]{grid-column:3}
        .tma-alt .ts-btns .ts-btn{flex:auto;padding-inline:8px}
      }
      dialog.tma-dialog{border:1px solid var(--line,#dddcd5);border-radius:14px;
        padding:18px;background:var(--card,#fff);color:var(--ink,#242421);
        width:min(460px,92vw);box-sizing:border-box}
      dialog.tma-dialog::backdrop{background:rgba(0,0,0,.32)}
      .tma-dialog h3{margin:0 0 12px;font-size:15px}
      .tma-dialog h4{margin:14px 0 8px;font-size:12.5px}
      .tma-dialog .ts-field{display:flex;flex-direction:column;gap:5px;
        margin-bottom:10px;font-size:12px;color:var(--muted,#73716b)}
      .tma-dialog .ts-field input,.tma-dialog .ts-field select,
      .tma-dialog .ts-field textarea{box-sizing:border-box;width:100%;
        padding:8px 10px;border:1px solid var(--line,#dddcd5);border-radius:9px;
        background:var(--card,#fff);color:inherit;font:13px inherit;outline:none}
      .tma-dialog .ts-field input{height:36px}
      .tma-dialog .ts-hint{margin:0 0 10px;color:var(--muted,#73716b);
        font-size:12px;line-height:1.6}
      .tma-dialog .ts-state{margin:6px 0 0;min-height:16px;
        color:var(--muted,#73716b);font-size:12px}
      .tma-dialog .ts-state.bad{color:var(--danger,#b34b43)}
      .tma-dialog .ts-btns{display:flex;flex-wrap:wrap;gap:8px;margin-top:8px}
      .tma-dialog .ts-btn{height:auto;min-height:36px;max-width:100%;white-space:normal;overflow-wrap:anywhere;padding:6px 12px;
        border:1px solid var(--line,#dddcd5);border-radius:9px;
        background:var(--card,#fff);color:inherit;font:500 13px/1.4 system-ui;cursor:pointer}
      @media(pointer:coarse){.tma-dialog .ts-btn{min-height:44px}}
      .tma-dialog .ts-btn:disabled{opacity:.5;cursor:default}
      .tma-dialog .ts-btn.primary{border-color:var(--accent,#c96442);
        background:var(--accent,#c96442);color:#fff}`;
    document.head.appendChild(style);
  }

  /* Two-step headless login markup. `extra` fields (account name,
   * re-login target) render above the identifier and are frozen
   * while a login session is live; mark them data-hl-extra. */
  function headlessHtml(extra = '') {
    return `
      <div class="tma-headless" data-hl>
        <p class="ts-hint">推荐：手机号或邮箱 + 验证码两步登录，不用打开浏览器。
          验证码只用于本次登录，服务器不存密码，凭据加密存服务器（0600），界面永不回显。</p>
        ${extra}
        <label class="ts-field">手机号或邮箱
          <input data-hl-identifier autocomplete="username" inputmode="email"
            placeholder="138… 或 you@example.com"></label>
        <div class="ts-btns">
          <button type="button" class="ts-btn primary" data-hl-send>发送验证码</button>
          <button type="button" class="ts-btn" data-hl-cancel hidden>取消</button>
        </div>
        <div data-hl-step2 hidden>
          <label class="ts-field tma-otp">验证码
            <input data-hl-otp autocomplete="one-time-code" inputmode="numeric"
              maxlength="10" placeholder="输入收到的验证码"></label>
          <div class="ts-btns">
            <button type="button" class="ts-btn primary" data-hl-verify>登录</button>
            <button type="button" class="ts-btn" data-hl-resend>重新发送</button>
            <button type="button" class="ts-btn" data-hl-cancel>取消</button>
          </div>
        </div>
        <p class="ts-state" data-hl-status role="status"></p>
      </div>`;
  }

  const POLL_MS = 1200;        // starting / verifying
  const POLL_WAIT_MS = 5000;   // need_otp: only watch for expiry
  const LOGIN_TIMEOUT_MS = 10 * 60 * 1000;
  const RESEND_COOLDOWN_S = 30;

  /* Wire one headless login box. payload(identifier) returns the
   * start body ({name, identifier, account_id?}); onDone(account)
   * fires once the server reports state "done". The returned
   * destroy() cancels a live session (page/dialog going away must
   * not leave a half-finished login on the server). */
  function mountHeadlessLogin(scope, { payload, onDone }) {
    const el = selector => scope.querySelector(selector);
    const identifierBox = el('[data-hl-identifier]');
    const sendButton = el('[data-hl-send]');
    const step2 = el('[data-hl-step2]');
    const otpBox = el('[data-hl-otp]');
    const verifyButton = el('[data-hl-verify]');
    const resendButton = el('[data-hl-resend]');
    const statusBox = el('[data-hl-status]');
    const cancelButtons = [...scope.querySelectorAll('[data-hl-cancel]')];
    const extraFields = [...scope.querySelectorAll('[data-hl-extra]')];

    let sessionId = null;
    let phase = 'idle'; // idle|starting|need_otp|verifying|error
    let timer = null;
    let cooldownTimer = null;
    let deadline = 0;
    let failures = 0;
    let generation = 0; // bumped on cancel/resend: stale polls die

    const status = (text, bad = false) => {
      statusBox.textContent = text;
      statusBox.className = 'ts-state' + (bad ? ' bad' : '');
    };

    function stopTimers() {
      clearTimeout(timer); timer = null;
      clearInterval(cooldownTimer); cooldownTimer = null;
    }

    function setPhase(next) {
      phase = next;
      const active = ['starting', 'need_otp', 'verifying'].includes(next);
      identifierBox.disabled = active;
      extraFields.forEach(field => { field.disabled = active; });
      sendButton.disabled = active;
      sendButton.hidden = next === 'need_otp' || next === 'verifying';
      step2.hidden = !(next === 'need_otp' || next === 'verifying');
      otpBox.disabled = next !== 'need_otp';
      verifyButton.disabled = next !== 'need_otp';
      resendButton.disabled = next !== 'need_otp' || !!cooldownTimer;
      cancelButtons.forEach(button => { button.hidden = !active; });
    }

    function startCooldown() {
      clearInterval(cooldownTimer);
      let left = RESEND_COOLDOWN_S;
      const paint = () => {
        resendButton.textContent = left > 0 ? `重新发送（${left}s）` : '重新发送';
        resendButton.disabled = phase !== 'need_otp' || left > 0;
      };
      paint();
      cooldownTimer = setInterval(() => {
        left -= 1;
        if (left <= 0) { clearInterval(cooldownTimer); cooldownTimer = null; }
        paint();
      }, 1000);
    }

    function finish(text, bad) {
      stopTimers();
      sessionId = null;
      otpBox.value = '';
      setPhase(bad ? 'error' : 'idle');
      if (text) status(text, bad);
    }

    function schedule(ms) {
      clearTimeout(timer);
      const gen = generation;
      timer = setTimeout(() => { if (gen === generation) poll(); }, ms);
    }

    function applyState(data) {
      const detail = typeof data?.detail === 'string' ? data.detail : '';
      switch (data?.state) {
        case 'need_otp': {
          const first = phase !== 'need_otp';
          setPhase('need_otp');
          status(detail
            || `验证码已发送到 ${identifierBox.value.trim()}，请输入验证码`);
          if (first) { startCooldown(); otpBox.focus(); }
          schedule(POLL_WAIT_MS);
          break;
        }
        case 'verifying':
          setPhase('verifying');
          status(detail || '正在验证…');
          schedule(POLL_MS);
          break;
        case 'done': {
          const account = data.account || null;
          finish('登录成功，账号已保存');
          onDone?.(account);
          break;
        }
        case 'error':
          finish(detail || '登录失败，请重新发送验证码', true);
          break;
        case 'cancelled':
          finish(detail || '登录已取消');
          break;
        default: // starting, or a state we do not know yet
          setPhase('starting');
          status(detail || '正在发送验证码…');
          schedule(POLL_MS);
      }
    }

    async function poll() {
      if (!sessionId) return;
      const gen = generation;
      if (Date.now() > deadline) {
        cancelSession();
        finish('登录超时，请重新发送验证码', true);
        return;
      }
      try {
        const data = await api(
          `/api/muse/headless-login/${encodeURIComponent(sessionId)}`);
        if (gen !== generation || !sessionId) return;
        failures = 0;
        applyState(data);
      } catch (error) {
        if (gen !== generation || !sessionId) return;
        if (error.status === 404 || error.status === 410) {
          finish('登录会话已过期，请重新发送验证码', true);
        } else if (++failures > 8) {
          finish(`读取登录状态失败：${error.message}`, true);
        } else {
          schedule(2000);
        }
      }
    }

    function cancelSession(keepalive = false) {
      if (!sessionId) return;
      const id = sessionId;
      sessionId = null;
      const path = `/api/muse/headless-login/${encodeURIComponent(id)}/cancel`;
      if (keepalive) {
        fetch(path, {
          method: 'POST', credentials: 'same-origin', keepalive: true,
          headers: { 'Content-Type': 'application/json',
                     'X-Tmuxweb-Muse': 'chat' },
          body: '{}',
        }).catch(() => {});
      } else {
        api(path, { method: 'POST', body: '{}' }).catch(() => {});
      }
    }

    async function start() {
      const identifier = identifierBox.value.trim();
      if (!identifier) {
        status('先填手机号或邮箱', true);
        identifierBox.focus();
        return;
      }
      let body;
      try {
        body = payload(identifier);
      } catch (error) { status(error.message, true); return; }
      generation += 1; // a resend replaces the previous session
      cancelSession();
      stopTimers();
      otpBox.value = '';
      deadline = Date.now() + LOGIN_TIMEOUT_MS;
      failures = 0;
      setPhase('starting');
      status('正在发送验证码…');
      const gen = generation;
      try {
        const data = await api('/api/muse/headless-login/start', {
          method: 'POST', body: JSON.stringify(body) });
        if (gen !== generation) return;
        if (!data.id) throw new Error('服务器未返回登录会话');
        sessionId = data.id;
        applyState(data);
      } catch (error) {
        if (gen !== generation) return;
        finish(error.status === 404
          ? '服务器尚未支持验证码登录，可用下方备选方式'
          : error.message, true);
      }
    }

    async function verify() {
      const code = otpBox.value.trim();
      if (!sessionId) return;
      if (!code) {
        status('先填验证码', true);
        otpBox.focus();
        return;
      }
      const gen = generation;
      setPhase('verifying');
      status('正在验证…');
      try {
        const data = await api(
          `/api/muse/headless-login/${encodeURIComponent(sessionId)}/otp`,
          { method: 'POST', body: JSON.stringify({ code }) });
        if (gen !== generation || !sessionId) return;
        otpBox.value = '';
        if (data.state) applyState(data);
        else schedule(POLL_MS);
      } catch (error) {
        if (gen !== generation || !sessionId) return;
        otpBox.value = '';
        if (error.status === 404 || error.status === 410) {
          finish('登录会话已过期，请重新发送验证码', true);
        } else {
          // A wrong code may come back as an HTTP error instead of
          // state need_otp; either way the user retries in place.
          setPhase('need_otp');
          status(error.message, true);
          otpBox.focus();
          schedule(POLL_WAIT_MS);
        }
      }
    }

    sendButton.onclick = start;
    resendButton.onclick = start;
    verifyButton.onclick = verify;
    cancelButtons.forEach(button => {
      button.onclick = () => {
        generation += 1;
        cancelSession();
        finish('已取消登录');
      };
    });
    identifierBox.onkeydown = event => {
      if (event.key === 'Enter') { event.preventDefault(); start(); }
    };
    otpBox.onkeydown = event => {
      if (event.key === 'Enter') { event.preventDefault(); verify(); }
    };
    setPhase('idle');

    return {
      destroy() {
        generation += 1;
        stopTimers();
        cancelSession(true);
      },
    };
  }

  function mountLinks(root) {
    const panel=root.querySelector('[data-links]'), list=panel.querySelector('[data-link-items]');
    const box=panel.querySelector('[data-link-secret]'), secret=box.querySelector('textarea');
    const note=panel.querySelector('[role=status]'), id=panel.querySelector('[data-link-id]');
    const bot=panel.querySelector('select');
    let busy=false, loaded=false;
    function clear(){secret.value='';box.hidden=true;}
    root.addEventListener('settings-close',clear,{once:true});
    panel.ontoggle=()=>{
      if(!panel.open)clear();
      else if(!loaded)load();
    };
    async function load(){
      try {
        const data=await api('/api/muse/links',{cache:'no-store'});
        if(!panel.isConnected)return;
        bot.replaceChildren(new Option('仅虚拟会话',''));
        for(const b of data.bots||[])bot.add(new Option(b.display_name?b.display_name+' · '+b.name:b.name,b.name));
        list.innerHTML=(data.items||[]).map(row=>`
          <div data-link-row="${esc(row.id)}" data-revision="${esc(row.revision)}">
            <strong>${esc(row.id)}</strong> · ${row.active?(row.online?'在线':'离线'):'已撤销'}
            <p class="ts-hint">${row.bot?'外部机器人 · '+esc(row.bot):'仅虚拟会话'}</p>
            <div class="ts-btns">
              <button class="ts-btn" type="button" data-action="rotate">${row.active?'轮换密钥':'重新签发'}</button>
              ${row.active?'<button type="button" class="ts-btn danger" data-action="revoke">撤销</button>':''}
            </div>
          </div>`).join('');
        for(const row of list.querySelectorAll('[data-link-row]:not(:has([data-action=revoke]))')){
          const binding=bot.cloneNode(true);
          binding.setAttribute('aria-label','重新绑定外部机器人');
          row.querySelector('p').replaceWith(binding);
        }
        loaded=true;
      }catch(e){note.textContent=e.message;}
    }
    panel.onclick=async event=>{
      const button=event.target.closest('[data-action]');
      if(!button||busy)return;
      const action=button.dataset.action;
      if(action==='hide'){clear();return;}
      if(action==='copy'){
        try{await navigator.clipboard.writeText(secret.value);note.textContent='已复制，请妥善保管';}
        catch{secret.select();note.textContent='请手动复制';}
        return;
      }
      if(action==='refresh'){await load();return;}
      if(!loaded||!box.hidden){note.textContent='请先保存密钥并点击完成';return;}
      const row=button.closest('[data-link-row]');
      const body=row?{muse_id:row.dataset.linkRow,revision:row.dataset.revision}:{muse_id:id.value.trim(),bot:bot.value};
      if(row?.querySelector('select'))body.bot=row.querySelector('select').value;
      if(!/^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/.test(body.muse_id)){
        note.textContent='部署 ID 请使用字母、数字、下划线或连字符，以字母或数字开头';id.focus();return;
      }
      if(row&&!confirm(`${button.textContent} · ${body.muse_id}？现有连接会断开，旧密钥立即失效。`))return;
      busy=button.disabled=true;
      try{
        const data=await api('/api/muse/links/'+action,{method:'POST',body:JSON.stringify(body),cache:'no-store'});
        if(!panel.isConnected)return;
        if(data.token&&panel.open){
          box.querySelector('strong').textContent=body.muse_id+' · 密钥仅显示一次';
          secret.value=data.token;
          box.hidden=false;
          panel.open=true;
          secret.focus();
          id.value='';
        }
        note.textContent=data.token?'密钥已签发':'已撤销直连';
        await load();
      }catch(e){note.textContent=e.message;}
      finally{busy=button.disabled=false;}
    };
  }

  async function settings(root) {
    ensureStyle();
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
    let headlessLogin = null;
    let altOpen = false; // 备选折叠区 across re-renders

    function render(message = '', bad = false) {
      // Re-rendering replaces the login box; a live session cannot
      // continue in a detached DOM, so cancel it server-side.
      headlessLogin?.destroy();
      headlessLogin = null;
      const s = state.settings;
      const browser = state.browser;
      const accountOptions = state.accounts.map(row =>
        `<option value="${esc(row.id)}">${esc(row.name)}</option>`).join('');
      root.innerHTML = `
        <details class="tma-links" data-links>
          <summary>Muse 直连 · 添加 Muse / 管理密钥</summary>
          <p class="ts-hint">虚拟会话使用出站 WSS。账号登录无需密钥。仅可绑定未配置 Webhook 的机器人，离线时可继续长轮询。</p>
          <label class="ts-field">部署 ID<input data-link-id maxlength="64" autocomplete="off" spellcheck="false" autocapitalize="none" placeholder="mars"></label>
          <label class="ts-field">外部机器人（可选）<select aria-label="外部机器人"></select></label>
          <div class="ts-btns"><button type="button" class="ts-btn primary" data-action="issue">添加并签发</button>
            <button type="button" class="ts-btn" data-action="refresh">刷新</button></div>
          <div data-link-secret hidden>
            <strong></strong>
            <textarea readonly rows="3" autocomplete="off" spellcheck="false" aria-label="Muse 直连密钥"></textarea>
            <div class="ts-btns"><button class="ts-btn" type="button" data-action="copy">复制密钥</button>
              <button class="ts-btn" type="button" data-action="hide">完成</button></div>
          </div>
          <div class="ts-hint" role="status"></div>
          <p class="ts-hint">在该 Muse 机器运行 <code>python3 daemon.py --install-token</code>，按提示粘贴。密钥保存在 ~/.muse-link-token（0600）。设置 MUSE_LINK_ID 为部署 ID，MUSE_LINK_URL 为 <code>wss://${esc(location.host)}/api/muse/link</code>，再启动 daemon。</p>
          <div data-link-items></div>
        </details>
        <div class="tma-backend">
          <label class="tma-toggle"><span>启用 Noise 直连（headless worker）</span>
            <input type="checkbox" role="switch" data-setting="headless_enabled"
              ${s.headless_enabled ? 'checked' : ''}></label>
          <p class="ts-hint">默认关闭。启用后，还需为下方的账号单独开启 Noise 直连。<br>
            只有 Noise 才能直连 side chat 并产生原生轮次；headless 只是 worker 无浏览器运行的方式，不是另一条直连通道。关闭时账号 side chat 不能直连。仅在发送前失败时回退到 hook，避免重复发送。Noise 入口为 hatch.metaaivm.com。</p>
        </div>
        <h3>添加 / 重新登录账号</h3>
        ${headlessHtml(`
          <label class="ts-field">名字（新建时可选，留空用手机号/邮箱）
            <input data-hl-name data-hl-extra autocomplete="off"></label>
          <label class="ts-field">绑定 muse_id（可选，新建时生效）
            <input data-hl-muse data-hl-extra autocomplete="off"></label>
          <label class="ts-field">重新登录已有账号（可选，登录后替换其凭据）
            <select data-hl-target data-hl-extra>
              <option value="">新建账号</option>${accountOptions}
            </select></label>`)}
        <h3>账号</h3>
        <div data-accounts>${state.accounts.length ? state.accounts.map(row => `
          <div class="ts-plugin" data-account="${esc(row.id)}">
            <div class="ts-plugin-main">
              <span class="ts-plugin-name">${esc(row.name)}</span>${row.email ? `<p class="ts-hint">邮箱 ${esc(row.email)}</p>` : ''}
              <p class="ts-hint">${esc(row.id)} · Muse ${esc(row.muse_id || '未绑定')}
                · cookie ${row.cookie_count} · ${esc(row.source)}
                · 指纹 ${esc(row.fingerprint)}
                ${row.last_probe ? `· 连接状态 ${esc(row.last_probe.state)}` : ''}
                ${row.sync_alert ? `· ⚠ 同步异常（连续失败 ${row.sync_fail_count || 0} 次${row.last_success_at ? '，上次成功 ' + new Date(row.last_success_at * 1000).toLocaleString() : '，从未成功'}）` : row.last_success_at ? `· 同步成功 ${new Date(row.last_success_at * 1000).toLocaleString()}` : ''}
                ${row.proxy ? `· 代理 ${esc(row.proxy)}` : ''}</p>
            </div>
            <label class="tma-toggle">Noise 直连
              <input type="checkbox" role="switch" aria-label="${esc(row.name)} 的 Noise 直连" data-headless ${row.headless_enabled ? 'checked' : ''}></label>
            <button type="button" class="ts-btn" data-edit>编辑</button>
            <button type="button" class="ts-btn" data-probe title="检测该账号当前能否连上 Muse（凭据是否有效）">检测连接状态</button>
            <button type="button" class="ts-btn" data-delete>删除</button>
          </div>`).join('') : '<p class="ts-hint">还没有账号，用上方验证码登录添加。</p>'}
        </div>
        <details class="tma-alt" data-alt ${altOpen ? 'open' : ''}>
          <summary>备选登录方式（导入 / 服务器浏览器）</summary>
          <h4>导入账号</h4>
          <label class="ts-field">名字<input data-name autocomplete="off"></label>
          <label class="ts-field">绑定 muse_id（可选）<input data-muse autocomplete="off"></label>
          <label class="ts-field">会话导出 JSON（提交后清空）
            <textarea data-credential rows="4" autocomplete="off" spellcheck="false"
              placeholder="在这里粘贴 JSON，或选择导出文件"></textarea></label>
          <div class="ts-file">
            <input type="file" data-file accept=".json,application/json" hidden>
            <button class="ts-btn" type="button" data-pick>
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor"
                stroke-width="1.8" stroke-linejoin="round" aria-hidden="true"><path d="M3 18V5h7l2 3h9v4M3 18l3-7h16l-3 8H3z"/></svg>选择文件</button>
            <span class="ts-file-name" data-filename role="status">未选择文件</span>
            <button class="ts-btn" type="button" data-clear hidden aria-label="移除所选文件">移除</button>
            <button type="button" class="ts-btn primary" data-import disabled>导入</button>
          </div>
          <h4>服务器浏览器登录（kVNC）</h4>
          <p class="ts-hint">在一次性登录容器（经宿主机 7890 代理）里亲自登录 Muse，完成后点导出，
            会话进加密账号库，容器与 profile 随即销毁，下个账号新容器。密码只进 Muse 登录页，服务器不存密码。
            仅 tailnet 可用，会话 15 分钟过期。</p>
          <label class="tma-toggle"><span>启用服务器浏览器登录（headful Chrome + noVNC，
            仅 tailnet，一次性容器，导出后销毁）</span>
            <input type="checkbox" role="switch" data-setting="browser_login_enabled"
              ${s.browser_login_enabled ? 'checked' : ''}></label>
          ${browser.available === false
            ? `<p class="ts-hint">服务器缺少组件：${esc((browser.missing || []).join('、'))}</p>` : ''}
          <label class="ts-field">名字（新建时可选）
            <input data-browser-name autocomplete="off"></label>
          <label class="ts-field">绑定 muse_id（可选）
            <input data-browser-muse autocomplete="off"></label>
          <label class="ts-field">重新登录已有账号（可选，导出替换其凭据）
            <select data-relogin-target>
              <option value="">新建账号</option>${accountOptions}
            </select></label>
          <div class="ts-btns">
            <button type="button" class="ts-btn primary" data-browser-start
              ${s.browser_login_enabled && browser.available ? '' : 'disabled'}>开始登录</button>
            <button type="button" class="ts-btn" data-browser-export disabled>完成登录，导出会话</button>
            <button type="button" class="ts-btn" data-browser-stop disabled>停止</button>
          </div>
          <div data-vnc></div>
        </details>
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
      mountLinks(root);
      const alt = root.querySelector('[data-alt]');
      alt.ontoggle = () => { altOpen = alt.open; };
      headlessLogin = mountHeadlessLogin(root.querySelector('[data-hl]'), {
        payload: identifier => {
          const target = root.querySelector('[data-hl-target]');
          const name = root.querySelector('[data-hl-name]').value.trim()
            || (target.value
              ? target.options[target.selectedIndex].textContent
              : identifier);
          const museId = root.querySelector('[data-hl-muse]').value.trim();
          return { name, identifier,
                   ...(museId && !target.value ? { muse_id: museId } : {}),
                   ...(target.value ? { account_id: target.value } : {}) };
        },
        onDone: account => reload('登录成功，账号已保存'
          + (account?.name ? `：${account.name}` : ''))
          .catch(error => render(error.message, true)),
      });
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
            await reload(`连接状态: ${result.probe.state} — ${result.probe.detail || ''}`);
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
      const box = root.querySelector('[data-credential]');
      const pick = root.querySelector('[data-pick]'), clear = root.querySelector('[data-clear]');
      const filename = root.querySelector('[data-filename]'), submit = root.querySelector('[data-import]');
      pick.onclick = () => file.click();
      function updateSource() {
        const selected = file.files[0];
        filename.textContent = selected?.name || '未选择文件';
        filename.classList.toggle('picked', !!selected);
        clear.hidden = !selected;
        box.disabled = !!selected;
        submit.disabled = !selected && !box.value.trim();
      }
      file.onchange = updateSource;
      box.oninput = updateSource;
      clear.onclick = () => { file.value = ''; updateSource(); pick.focus(); };
      submit.onclick = async () => {
        if (submit.disabled) return;
        submit.disabled = pick.disabled = clear.disabled = box.disabled = true;
        try {
          // Keep credentials out of the rendered file preview.
          const selected = file.files[0];
          const credential = JSON.parse(selected ? await selected.text() : box.value);
          if (!submit.isConnected) return;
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
          render(error instanceof SyntaxError ? '无法解析 JSON，请检查导出文件或粘贴的内容。' : error.message, true);
        }
      };
      root.querySelector('[data-browser-start]').onclick = async () => {
        try {
          browserSession = await api('/api/muse/browser-login/start', {
            method: 'POST',
            body: JSON.stringify({
              name: root.querySelector('[data-browser-name]').value,
              muse_id: root.querySelector('[data-browser-muse]').value || null }) });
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
              name: root.querySelector('[data-browser-name]').value,
              muse_id: root.querySelector('[data-browser-muse]').value || null,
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
      // Leaving settings stops live logins: neither a half-finished
      // code login nor a logged-in browser container (and its
      // profile) may sit unattended.
      headlessLogin?.destroy();
      headlessLogin = null;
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
   * proxy, re-login by verification code (default) or by importing
   * a fresh export (fallback, folded), probe, delete with
   * confirmation. */
  async function editAccount(id, onChange) {
    ensureStyle();
    let row;
    try {
      row = await api(`/api/muse/accounts/${encodeURIComponent(id)}`);
    } catch (error) { alert(error.message); return; }
    const dialog = document.createElement('dialog');
    dialog.className = 'tma-dialog';
    dialog.innerHTML = `
      <form method="dialog">
        <h3>编辑 Muse 账号</h3>
        <label class="ts-field">别名
          <input data-f="name" value="${esc(row.name)}"></label>
        <label class="ts-field">绑定 muse_id（可选）
          <input data-f="muse_id" value="${esc(row.muse_id || '')}"
            autocomplete="off"></label>
        <label class="tma-toggle"><span>启用账号</span>
          <input type="checkbox" role="switch" data-f="enabled"
            ${row.enabled ? 'checked' : ''}></label>
        <label class="tma-toggle"><span>Noise 直连（headless worker）</span>
          <input type="checkbox" role="switch" data-f="headless_enabled"
            ${row.headless_enabled ? 'checked' : ''}></label>
        <label class="ts-field">代理（留空用服务器默认）
          <input data-f="proxy" value="${esc(row.proxy || '')}"
            placeholder="http://127.0.0.1:7890" autocomplete="off"></label>
        <p class="ts-hint">${row.email ? `邮箱 ${esc(row.email)} · ` : ''}${esc(row.id)} · cookie ${row.cookie_count}
          · ${esc(row.source)} · 指纹 ${esc(row.fingerprint)}
          ${row.last_probe ? `· 连接状态 ${esc(row.last_probe.state)}` : ''}</p>
        <h4>重新登录（验证码，推荐）</h4>
        ${headlessHtml()}
        <details class="tma-alt">
          <summary>备选：导入会话 JSON 重新登录</summary>
          <label class="ts-field">粘贴新会话导出 JSON（替换凭据，提交后清空）
            <textarea data-f="credential" rows="4" autocomplete="off"
              spellcheck="false"></textarea></label>
          <div class="ts-btns">
            <button type="button" class="ts-btn" data-relogin>导入替换凭据</button>
          </div>
        </details>
        <p class="ts-state" data-msg role="status"></p>
        <div class="ts-btns">
          <button type="button" class="ts-btn primary" data-save>保存</button>
          <button type="button" class="ts-btn" data-probe title="检测该账号当前能否连上 Muse（凭据是否有效）">检测连接状态</button>
          <button type="button" class="ts-btn" data-delete>删除</button>
          <button type="button" class="ts-btn" data-close>关闭</button>
        </div>
      </form>`;
    document.body.appendChild(dialog);
    const field = name => dialog.querySelector(`[data-f="${name}"]`);
    const msg = text => { dialog.querySelector('[data-msg]').textContent = text; };
    const headlessLogin = mountHeadlessLogin(dialog.querySelector('[data-hl]'), {
      payload: identifier => ({
        name: field('name').value.trim() || row.name,
        identifier, account_id: id }),
      onDone: () => { msg('已重新登录，凭据已替换'); onChange?.(); },
    });
    // Esc / close button / save / delete all end here: a live code
    // login is cancelled, a finished one is already session-less.
    dialog.addEventListener('close', () => {
      headlessLogin.destroy();
      dialog.remove();
    });
    dialog.querySelector('form').onsubmit = event => event.preventDefault();
    const done = () => { dialog.close(); onChange?.(); };
    dialog.querySelector('[data-close]').onclick = () => dialog.close();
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
        msg(`连接状态: ${result.probe.state} — ${result.probe.detail || ''}`);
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

  /* Sidebar "add account" entry (new-chat picker): verification
   * code by default, import folded as fallback. The kVNC server
   * browser needs its settings toggle + iframe, so it stays on
   * the settings page; the fallback note points there. */
  function addAccount(onChange) {
    ensureStyle();
    const dialog = document.createElement('dialog');
    dialog.className = 'tma-dialog';
    dialog.innerHTML = `
      <form method="dialog">
        <h3>添加 Muse 账号</h3>
        ${headlessHtml(`
          <label class="ts-field">名字（可选，留空用手机号/邮箱）
            <input data-hl-name data-hl-extra autocomplete="off"></label>
          <label class="ts-field">绑定 muse_id（可选）
            <input data-add-muse data-hl-extra autocomplete="off"></label>`)}
        <details class="tma-alt">
          <summary>备选：导入会话 JSON</summary>
          <label class="ts-field">会话导出 JSON（cookies/token，提交后即清空）
            <textarea data-add-credential rows="4" autocomplete="off"
              spellcheck="false"></textarea></label>
          <div class="ts-btns">
            <button type="button" class="ts-btn" data-add-import>导入</button>
          </div>
          <p class="ts-hint">服务器浏览器（kVNC）登录在 设置 → Muse 账号
            的备选区。</p>
        </details>
        <p class="ts-state" data-msg role="status"></p>
        <div class="ts-btns">
          <button type="button" class="ts-btn" data-close>关闭</button>
        </div>
      </form>`;
    document.body.appendChild(dialog);
    const msg = text => { dialog.querySelector('[data-msg]').textContent = text; };
    const headlessLogin = mountHeadlessLogin(dialog.querySelector('[data-hl]'), {
      payload: identifier => {
        const museId = dialog.querySelector('[data-add-muse]').value.trim();
        return {
          name: dialog.querySelector('[data-hl-name]').value.trim() || identifier,
          identifier, ...(museId ? { muse_id: museId } : {}) };
      },
      onDone: account => { dialog.close(); onChange?.(account); },
    });
    dialog.addEventListener('close', () => {
      headlessLogin.destroy();
      dialog.remove();
    });
    dialog.querySelector('form').onsubmit = event => event.preventDefault();
    dialog.querySelector('[data-close]').onclick = () => dialog.close();
    dialog.querySelector('[data-add-import]').onclick = async () => {
      const box = dialog.querySelector('[data-add-credential]');
      try {
        const credential = JSON.parse(box.value);
        const account = await api('/api/muse/accounts', {
          method: 'POST',
          body: JSON.stringify({
            credential,
            name: dialog.querySelector('[data-hl-name]').value,
            muse_id: dialog.querySelector('[data-add-muse]').value || null,
            source: 'web_import' }) });
        box.value = '';
        dialog.close();
        onChange?.(account);
      } catch (error) { box.value = ''; msg(error.message); }
    };
    dialog.showModal();
    dialog.querySelector('[data-hl-identifier]').focus();
  }

  window.TmuxExtensions?.registerSettings?.('muse',settings);
  window.TmuxMuseAccounts = { settings, editAccount, addAccount };
})();
