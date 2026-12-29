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

  const builtins = THEMES.slice();
  const tokenNames = {
    page:'page',surface:'surface',sidebar:'sidebar',ink:'ink',muted:'muted',accent:'accent',
    onAccent:'on-accent',card:'card',cardHover:'card-hover',line:'line',lineStrong:'line-strong',
    bubble:'bubble',success:'green',danger:'danger',warning:'warning',focus:'focus',
  };
  const cacheKey = 'tmux-extension-theme-v1';
  let catalog = {revision:-1, actions:[], themes:[]}, choiceRevision=0;
  function addPalette(entry) {
    if(!entry || !/^[a-z][a-z0-9-]{0,39}\.[a-z][a-z0-9-]{0,39}$/.test(entry.name) ||
       !['light','dark'].includes(entry.base) || known.has(entry.name) ||
       !Object.keys(tokenNames).every(key=>/^#[a-f0-9]{6}$/i.test(entry.colors?.[key]))) return;
    known.add(entry.name);
    THEMES.push({label:entry.name,hint:'',...entry,page:entry.colors.page,accent:entry.colors.accent});
  }
  // Cache only the selected palette, never commands, grants, credentials or catalog metadata.
  try {
    if(!location.pathname.startsWith('/share')) addPalette(JSON.parse(localStorage.getItem(cacheKey)));
  } catch {}
  function updateCatalog(next) {
    if(!next || !Array.isArray(next.themes) || !Array.isArray(next.actions) ||
       !Number.isSafeInteger(next.revision) || next.revision<=catalog.revision || window.TmuxShare) return;
    const previous=read();
    catalog=next;
    THEMES.length=builtins.length;
    known.clear();
    builtins.forEach(theme=>known.add(theme.name));
    next.themes.forEach(addPalette);
    if(!known.has(previous)){
      writeCookie('orca');
      try {localStorage.setItem(KEY,'orca');} catch {}
    }
    const current=read();
    if(current!==previous || !builtins.some(theme=>theme.name===current))paint(current);
    document.dispatchEvent(new CustomEvent('tmuxweb:extensions', {detail:{revision:catalog.revision}}));
  }
  async function refreshCatalog() {
    if(window.TmuxShare || location.pathname.startsWith('/share') || location.pathname==='/login') return;
    const response=await fetch('/api/extensions/v1/catalog',{cache:'no-cache'});
    if(!response.ok)throw Error('无法验证扩展状态');
    updateCatalog(await response.json());
  }

  // The account's theme rides in a cookie the server sets (login + every save), so a second device paints in
  // the right palette immediately; localStorage stays as the fallback for the login page and for browsers
  // that never synced.
  function fromCookie() {
    const match = document.cookie.match(/(?:^|;\s*)tmux_theme=([^;]+)/);
    if (!match) return '';
    let name; try { name = decodeURIComponent(match[1]); } catch { return ""; }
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
    const revision=choiceRevision;
    try {
      const response = await fetch('/api/prefs', { credentials: 'same-origin', cache: 'no-store' });
      if (!response.ok) return;                       // logged out: nothing to reconcile
      const data = await response.json();
      updateCatalog(data.extensions);
      const stored = revision===choiceRevision && (data.prefs || {}).theme;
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
    const palette = THEMES.find(t=>t.name===name)?.colors;
    if(palette || root.hasAttribute?.('data-extension-theme')){
      const values = palette && {...palette, bg:palette.page, surface2:palette.cardHover, faint:palette.muted};
      for(const [key,variable] of Object.entries({...tokenNames,bg:'bg',surface2:'surface2',faint:'faint'})){
        if(values)root.style.setProperty('--'+variable,values[key]);
        else root.style.removeProperty('--'+variable);
      }
      root.toggleAttribute('data-extension-theme', !!palette);
      try {
        if(palette){
          const {version,sha256,base}=THEMES.find(t=>t.name===name);
          localStorage.setItem(cacheKey,JSON.stringify({name,colors:palette,base,version,sha256}));
        }
        else localStorage.removeItem(cacheKey);
      }catch{}
    }
    root.toggleAttribute('data-orca', name === 'orca');
    if (palette) root.setAttribute('data-theme',THEMES.find(t=>t.name===name).base==='dark'?'night':'light');
    else if (name === 'orca' || (name === 'warm' && systemDark?.matches)) root.setAttribute('data-theme', 'night');
    else if (name === 'warm') root.removeAttribute('data-theme');
    else root.setAttribute('data-theme', name);
    paintLayout(name);
  }

  function set(name) {
    choiceRevision++;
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
    if(event.key==='tmux-extension-changed') {refreshCatalog().catch(()=>{});return;}
    if(event.key===KEY && known.has(event.newValue)){paint(event.newValue);return;}
    if(event.key !== LAYOUT_KEY && event.key !== null) return;
    layoutOverride = undefined;
    paintLayout();
  });
  const settingsPanels=new Map();
  window.TmuxExtensions={registerSettings:(id,render)=>{
    if(typeof render==='function' && !settingsPanels.has(id))settingsPanels.set(id,render);
  },settings:id=>settingsPanels.get(id),catalog:()=>catalog,refresh:refreshCatalog,update:updateCatalog};
  document.addEventListener('visibilitychange',()=>{
    if(!document.hidden && catalog.revision>=0)refreshCatalog().catch(()=>{});
  });
  paint(read());
  syncWithAccount();
  window.TmuxTheme = { get: read, set, list: () => THEMES.slice(), getLayout, setLayout };
})();
