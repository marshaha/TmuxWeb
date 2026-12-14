/*
 * Theme selection, applied before first paint so a dark theme never flashes cream.
 *
 *   <html data-theme="chatgpt">        ← written here, read by /assets/theme.css
 *   localStorage['tmux-theme'] = name  ← remembered per browser
 *
 * TmuxTheme.set(name) switches and re-broadcasts; the settings panel uses it.
 */
(() => {
  const KEY = 'tmux-theme';
  const LAYOUT_KEY = 'tmux-console-layout';
  const layoutNames = new Set(['auto', 'classic', 'compact', 'workbench']);
  const mobileLayout = window.matchMedia?.('(max-width:760px)');
  const ownerConsole = document.documentElement.dataset.screen === 'index' && !window.TmuxShare;
  let layoutOverride;
  function readLayout(){
    if(layoutOverride) return layoutOverride;
    try {
      const saved = localStorage.getItem(LAYOUT_KEY);
      return layoutNames.has(saved) ? saved : 'auto';
    } catch { return 'auto'; }
  }
  function getLayout(themeName = read()){
    const preferred = readLayout();
    const recommended = THEMES.find(theme => theme.name === themeName)?.layout || 'classic';
    const requested = preferred === 'auto' ? recommended : preferred;
    const narrow = !!mobileLayout?.matches;
    const active = (requested === 'compact' && !narrow) || (requested === 'workbench' && narrow)
      ? 'classic' : requested;
    return { available: ownerConsole, preferred, recommended, requested, active };
  }
  function paintLayout(themeName){
    if(!ownerConsole) return;
    const layout = getLayout(themeName);
    document.documentElement.dataset.consoleLayout = layout.active;
    document.dispatchEvent(new CustomEvent('tmuxweb:layout', { detail: layout }));
  }
  function setLayout(name){
    if(!ownerConsole || !layoutNames.has(name)) return;
    layoutOverride = name;
    try { localStorage.setItem(LAYOUT_KEY, name); } catch {}
    paintLayout();
    saveToAccount({ layout: name });
  }
  // `page`/`accent` only feed the swatch in the settings panel
  const THEMES = [
    { name: 'orca', label: 'Orca', hint: '深色工作区 · 会话分页与文件分栏', page: '#202020', accent: '#9ebeff' },
    { name: 'warm', label: '随系统', hint: '随系统切换浅色与深色', page: '#f2f2f7', accent: '#005fc7' },
    { name: 'chatgpt', label: 'ChatGPT', hint: '白底 + 绿色强调', page: '#ffffff', accent: '#10a37f' },
    { name: 'claude', label: 'Claude', hint: '米白 + 陶土橙', page: '#faf9f5', accent: '#d97757' },
    { name: 'github', label: 'GitHub', hint: '白底 + 蓝色强调', page: '#ffffff', accent: '#0969da' },
    { name: 'claude-code', label: 'Claude Code', hint: '深色终端 + 橙色强调', page: '#1a1917', accent: '#d97757' },
    { name: 'night', label: '夜间', hint: '中性深灰 + 蓝色强调', page: '#15161a', accent: '#7aa2f7' },
    { name: 'momo', layout: 'compact', label: '绒紫 · 可爱', hint: '淡紫底 · 软圆气泡与小兔', page: '#f8f4ff', accent: '#6541aa' },
    { name: 'studio', layout: 'workbench', label: '松墨 · 商务', hint: '深青顶栏 · 轻量会话排版', page: '#ffffff', accent: '#0a605b' },
  ];
  const known = new Set(THEMES.map(theme => theme.name));

  // The account's theme rides in a cookie the server sets (login + every save), so a second device paints in
  // the right palette immediately; localStorage stays as the fallback for the login page and for browsers
  // that never synced.
  function fromCookie() {
    const match = document.cookie.match(/(?:^|;\s*)tmux_theme=([^;]+)/);
    if (!match) return '';
    const name = decodeURIComponent(match[1]);
    return known.has(name) ? name : '';
  }

  function read() {
    const fromServer = fromCookie();
    if (fromServer) return fromServer;
    try {
      const saved = localStorage.getItem(KEY);
      return saved && known.has(saved) ? saved : 'orca';
    } catch {
      return 'orca';
    }
  }

  function writeCookie(name) {
    try {
      document.cookie = name === 'warm'
        ? 'tmux_theme=; Max-Age=0; path=/'
        : `tmux_theme=${encodeURIComponent(name)}; Max-Age=31536000; path=/; SameSite=Lax`;
    } catch { /* cookies disabled: the fallback below still works for this session */ }
  }

  // Reconcile with the account: a device that has not seen this console before picks up the stored theme.
  async function syncWithAccount() {
    try {
      const response = await fetch('/api/prefs', { credentials: 'same-origin', cache: 'no-store' });
      if (!response.ok) return;                       // logged out: nothing to reconcile
      const data = await response.json();
      const stored = (data.prefs || {}).theme;
      if (stored && known.has(stored) && stored !== read()) {
        writeCookie(stored);
        try { localStorage.setItem(KEY, stored); } catch {}
        paint(stored);
        document.dispatchEvent(new CustomEvent('tmuxweb:theme', { detail: { name: stored } }));
      }
      // The layout follows the account too. A choice made on this page while the answer was on its way wins.
      const layout = (data.prefs || {}).layout;
      if (ownerConsole && !layoutOverride && layoutNames.has(layout) && layout !== readLayout()) {
        try { localStorage.setItem(LAYOUT_KEY, layout); } catch {}
        paintLayout();
      } else if (ownerConsole && !layoutNames.has(layout) && readLayout() !== 'auto') {
        saveToAccount({ layout: readLayout() });   // chosen here before layouts synced: carry it over
      }
    } catch { /* offline: keep what we painted */ }
  }

  // Persist to the account; the optimistic paint below means the switch feels instant even on a slow link.
  async function saveToAccount(prefs) {
    if (!window.fetch) return;
    try {
      await fetch('/api/prefs', {
        method: 'PUT',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(prefs),
      });
    } catch { /* the local copy is already applied; the next page load retries */ }
  }

  const systemDark = window.matchMedia?.('(prefers-color-scheme: dark)');
  function paint(name) {
    const root = document.documentElement;
    root.toggleAttribute('data-orca', name === 'orca');
    if (name === 'orca' || (name === 'warm' && systemDark?.matches)) root.setAttribute('data-theme', 'night');
    else if (name === 'warm') root.removeAttribute('data-theme');
    else root.setAttribute('data-theme', name);
    paintLayout(name);
  }

  function set(name) {
    const wanted = known.has(name) ? name : 'warm';
    try { localStorage.setItem(KEY, wanted); } catch { /* private mode: still applies for this page */ }
    writeCookie(wanted);
    paint(wanted);
    document.dispatchEvent(new CustomEvent('tmuxweb:theme', { detail: { name: wanted } }));
    saveToAccount({ theme: wanted });
    return wanted;
  }

  systemDark?.addEventListener?.('change', () => paint(read()));
  mobileLayout?.addEventListener?.('change', () => paintLayout());
  window.addEventListener('storage', event => {
    if(event.key !== LAYOUT_KEY && event.key !== null) return;
    layoutOverride = undefined;
    paintLayout();
  });
  paint(read());
  syncWithAccount();
  window.TmuxTheme = { get: read, set, list: () => THEMES.slice(), getLayout, setLayout };
})();
