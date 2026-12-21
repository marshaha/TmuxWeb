/* Desktop downloads directly. On iOS keep the chat open throughout file saving. */
(function () {
  const isIOS = /iPhone|iPad|iPod/i.test(navigator.userAgent) || navigator.standalone === true
    || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  const isIOSApp = isIOS && (navigator.standalone === true ||
    window.matchMedia('(display-mode: standalone), (display-mode: fullscreen)').matches);
  const MOBILE = /Android|iPhone|iPad|iPod|Windows Phone/i.test(navigator.userAgent)
    || isIOS || (window.matchMedia && window.matchMedia('(hover: none) and (pointer: coarse)').matches);

  let sheet = null;

  function isMobile() { return MOBILE; }

  function fire(href) {
    const link = document.createElement('a');
    link.href = href;
    link.rel = 'noopener';
    link.setAttribute('download', '');
    // 直连源站的地址是另一个 origin；如果它其实连不上（换了网络、证书过期），
    // 浏览器会把当前页面导航过去、然后白屏 —— 用户看到的是"点了下载没反应，控制台也没了"。
    // 放到新标签里，最坏情况只是一个打不开的标签页，控制台还留着。
    try {
      if (new URL(href, location.href).origin !== location.origin) link.target = '_blank';
    } catch (_error) { /* 相对地址：留在当前页 */ }
    document.body.appendChild(link);
    link.click();
    link.remove();
  }

  function go(href) {
    if (isIOSApp) return ask({href});
    // 页面在 Cloudflare 域名上，但用户可能就在同一局域网/tailnet 里：能直连就把
    // 字节改发到直连源站（票据鉴权），连不通就原样下 —— 用户看不到差别。
    if (window.TmuxTransfer && window.TmuxTransfer.downloadHref) {
      window.TmuxTransfer.downloadHref(href).then(fire).catch(() => fire(href));
      return;
    }
    fire(href);
  }

  // iOS Quick Look can replace the whole standalone app with no way back.
  // Fetch within the current session. Never navigate to a file or a transfer ticket.
  const limit = 32 * 1024 * 1024;
  const tooLarge = '文件超过 32 MB，请在 Safari 中下载。';

  async function readFile(href, zip, signal) {
    const url = new URL(href, location.href);
    if (url.origin !== location.origin) throw new Error('请在 Safari 中下载此文件。');
    const response = await fetch(url.href, {
      ...(zip ? {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(zip)} : {}),
      credentials:'same-origin', cache:'no-store', redirect:'error', signal
    });
    if (!response.ok) throw new Error('读取失败（HTTP ' + response.status + '）');
    const length = Number(response.headers.get('Content-Length'));
    if (length > limit) {
      response.body?.cancel().catch(() => {});
      throw new Error(tooLarge);
    }
    if (!response.body) throw new Error('文件没有响应内容');
    const reader = response.body.getReader();
    const parts = [];
    let size = 0;
    try {
      for (;;) {
        const {done, value} = await reader.read();
        if (done) break;
        size += value.byteLength;
        if (size > limit) {
          reader.cancel().catch(() => {});
          throw new Error(tooLarge);
        }
        parts.push(value);
      }
    } finally {
      reader.releaseLock();
    }
    return new Blob(parts, {type:response.headers.get('Content-Type')?.split(';')[0] || ''});
  }

  async function prepare(panel, options, signal) {
    const {href, name, blob, zip} = options;
    const note = panel.querySelector('.dl-sheet-note');
    const ok = panel.querySelector('[data-dl="ok"]');
    const address = panel.querySelector('.dl-address');
    function fallback(reason) {
      ok.hidden = true;
      note.textContent = reason;
      // Only expose ordinary authenticated file URLs, never share or transfer tokens.
      if (!href || zip || window.TmuxShare) return;
      const url = new URL(href, location.href);
      if (url.origin !== location.origin || !/^\/api\/(panes\/[^/]+\/files\/download|dsh\/sessions\/[^/]+\/deliveries\/\d+\/\d+)$/.test(url.pathname)
          || [...url.searchParams.keys()].some(key => !['path','download'].includes(key))) return;
      address.value = location.origin + url.pathname + url.search;
      address.hidden = false;
      address.onclick = () => address.select();
      note.textContent += ' 可复制下方地址到已登录的 Safari。';
    }
    ok.disabled = true;
    ok.textContent = '准备中…';
    if (!navigator.share || !navigator.canShare) {
      fallback('当前环境不支持分享文件，请在 Safari 中下载。');
      return;
    }
    let data;
    try {
      data = blob || await readFile(href, zip, signal);
    } catch (error) {
      if (!signal.aborted) fallback(error.message === tooLarge ? tooLarge : '文件读取失败，请检查登录状态或网络。');
      return;
    }
    if (signal.aborted || !panel.open) return;
    if (data.size > limit) throw new Error(tooLarge);
    let file = new File([data], name, {type:data.type});
    let hint = '在分享菜单中选择「存储到文件」。';
    if (/\.(md|markdown)$/i.test(name) && !navigator.canShare({files:[file]})) {
      file = new File([data], name + '.txt', {type:'text/plain'});
      hint = '系统不支持分享 Markdown，将另存为 .txt 副本。';
    }
    if (!navigator.canShare({files:[file]})) {
      fallback('系统不支持分享此格式，请在 Safari 中下载。');
      return;
    }
    note.textContent = hint;
    ok.disabled = false;
    ok.textContent = '分享并保存';
    // Web Share needs a fresh user activation, after the asynchronous read.
    ok.onclick = async () => {
      ok.disabled = true;
      try {
        await navigator.share({files:[file]});
        if (panel.open) panel.close('ok');
      } catch (error) {
        if (error.name !== 'AbortError') fallback('无法分享此文件，请在 Safari 中下载。');
      } finally {
        ok.disabled = false;
      }
    };
  }

  function ask(options = {}) {
    if (sheet?.open) sheet.close();
    const panel = sheet = document.createElement('dialog');
    const iosSave = isIOSApp && (options.href || options.blob);
    const controller = new AbortController();
    panel.className = 'dl-sheet';
    panel.setAttribute('aria-labelledby', 'dl-title');
    panel.setAttribute('closedby', 'any');
    panel.innerHTML = `
      <div class="dl-sheet-card">
        <h1 class="dl-sheet-title" id="dl-title">下载文件</h1>
        <div class="dl-details">
          <div class="dl-sheet-name"></div>
          <div class="dl-sheet-meta"></div>
          <div class="dl-sheet-note" role="status"></div>
          <input class="dl-address" aria-label="文件地址" readonly hidden>
        </div>
        <div class="dl-sheet-actions">
          <button type="button" class="dl-btn" data-dl="cancel" autofocus>关闭</button>
          <button type="button" class="dl-btn primary" data-dl="ok">下载</button>
        </div>
      </div>`;
    const name = options.name || '未命名文件';
    panel.querySelector('.dl-sheet-name').textContent = name;
    panel.querySelector('.dl-sheet-meta').textContent = options.meta || '';
    panel.querySelector('[data-dl="cancel"]').onclick = () => panel.close();
    panel.onclick = event => { if (event.target === panel) panel.close(); };
    // Keep Escape out of the underlying preview while retaining native dialog dismissal.
    panel.onkeydown = event => event.stopPropagation();
    const result = new Promise(resolve => {
      panel.onclose = () => {
        controller.abort();
        panel.remove();
        if (sheet === panel) sheet = null;
        resolve(panel.returnValue === 'ok');
      };
    });
    document.body.appendChild(panel);
    panel.showModal();
    const ok = panel.querySelector('[data-dl="ok"]');
    if (iosSave) {
      prepare(panel, {...options, name}, controller.signal).catch(error => {
        if (!panel.open) return;
        controller.abort();
        panel.querySelector('.dl-sheet-note').textContent = error.message || '文件读取失败';
        ok.hidden = true;
      });
    } else {
      ok.onclick = () => {
        panel.close('ok');
        if (options.href) go(options.href);
      };
    }
    return result;
  }

  function maybe(href, options) {
    if (!MOBILE) { go(href); return Promise.resolve(true); }
    return ask({ ...(options || {}), href });
  }

  window.TmuxDownload = { isIOSApp, isMobile, maybe, ask, go };
})();
