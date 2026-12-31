/* 本地缓存：让"打开一个 pane"和"从服务器管理返回"不必先白等一轮网络。
 *
 * 只存"最后看到的样子"，永远不当作真值：读出来先画上去（标成缓存），
 * 后面照旧走网络覆盖。所以缓存坏了/过期了，最多是闪一下旧内容，
 * 不会让界面停在错误状态。
 *
 *   TmuxPaneCache.saveHosts(hosts)         / readHosts(maxAgeMs)
 *   TmuxPaneCache.saveTranscript(id, data) / readTranscript(id, maxAgeMs)
 *   TmuxPaneCache.clear()
 *
 * 体积上限硬顶住 localStorage 的 5MB：单条 transcript 只留最后 40 条消息，
 * 总量超了按最久没用的先删。
 */
(function () {
  // A share page keeps its own copies: the same browser may also hold the owner's console,
  // or another share, and neither may paint the other's panes.
  const share = window.TmuxShare ? window.TmuxShare.slug : '';
  const scope = share ? '.share.' + share : '';
  const HOSTS_KEY = 'tmuxweb.cache.hosts.v1' + scope;
  const SKILLS_KEY = 'tmuxweb.cache.skills.v1' + scope;
  const MODELS_KEY = 'tmuxweb.cache.models.v1' + scope;
  const TX_PREFIX = 'tmuxweb.cache.tx.' + (share ? share + '~' : '');
  const MAX_TX = 12;
  const PER_TX_CHARS = 128 * 1024;
  const TOTAL_CHARS = 1024 * 1024;
  const TX_MESSAGES = 40;

  function readJSON(key) {
    try { return JSON.parse(localStorage.getItem(key) || 'null'); } catch (_error) { return null; }
  }

  function writeJSON(key, value) {
    try {
      localStorage.setItem(key, JSON.stringify(value));
      return true;
    } catch (_error) {
      prune(0);                       // 空间不够：把缓存让出来再试一次
      try {
        localStorage.setItem(key, JSON.stringify(value));
        return true;
      } catch (_error) { return false; }
    }
  }

  function txKeys() {
    const keys = [];
    for (let index = 0; index < localStorage.length; index += 1) {
      const key = localStorage.key(index);
      if (key && key.startsWith(TX_PREFIX)) keys.push(key);
    }
    return keys;
  }

  // Entries start with the timestamp. Eviction must not decode all cached
  // conversations on each append. Reserve room for the replacement first.
  function prune(keepCount, keepKey, incoming=0) {
    const entries=[];
    let total=incoming;
    for(const key of txKeys()){
      if(key===keepKey)continue;
      const raw=localStorage.getItem(key)||'';
      const at=Number(/^\{"at":(\d+)/.exec(raw.slice(0,36))?.[1]||0);
      if(!at||raw.length>PER_TX_CHARS||Date.now()-at>7*86400000){
        localStorage.removeItem(key);
        continue;
      }
      entries.push({key,at,size:raw.length});
      total+=raw.length;
    }
    entries.sort((a,b)=>b.at-a.at);
    while(entries.length&&(entries.length>keepCount||total>TOTAL_CHARS)){
      const oldest=entries.pop();
      localStorage.removeItem(oldest.key);
      total-=oldest.size;
    }
  }

  // ---------------------------------------------------------------- hosts
  function saveHosts(hosts) {
    const compact = (hosts || []).map(host => ({
      id: host.id,
      name: host.name,
      kind: host.kind,
      prefix: host.prefix || '',
      status: host.status || '',
      error: host.error || '',
      chat_sessions: host.chat_sessions,
      dsh_drafts: host.dsh_drafts,
      panes: (host.panes || []).map(pane => ({
        id: pane.id, number: pane.number, prefix: pane.prefix || '',
        search_aliases: pane.search_aliases,
        session: pane.session, window: pane.window, window_name: pane.window_name,
        // target / command 必须存：顶栏副标题拿它们拼，少了会在"缓存先画"那一瞬
        // 显示成 "undefined · undefined · /path"（历史 bug）。
        target: pane.target || '', command: pane.command || '',
        provider: pane.provider || '', pane_pid: pane.pane_pid || '',
        path: pane.path, title: pane.title || '', custom_name: pane.custom_name || '',
      })),
    }));
    return writeJSON(HOSTS_KEY, {at: Date.now(), hosts: compact});
  }

  function readHosts(maxAge) {
    const data = readJSON(HOSTS_KEY);
    if (!data || !Array.isArray(data.hosts) || !data.hosts.length) return null;
    const age = Date.now() - (data.at || 0);
    if (maxAge && age > maxAge) return null;
    // 旧版缓存里没有 target/command（顶栏副标题要它们）。形状不对就当没有缓存：
    // 宁可多等一次网络，也别拿半份数据先把顶栏画成 "undefined · undefined · /path"。
    const first = ((data.hosts[0] || {}).panes || [])[0];
    if (first && (!('target' in first) || !('command' in first))) return null;
    return {hosts: data.hosts, at: data.at || 0, age};
  }

  // ---------------------------------------------------------------- transcripts
  function saveTranscript(id, data) {
    if (!id || !data || !Array.isArray(data.messages) || !data.messages.length) return false;
    try {
      const key=TX_PREFIX+id,rows=[];
      const head=JSON.stringify({at:Date.now(),mtime:data.mtime||null,provider:data.provider||'',
        panePid:data.panePid||'',session:data.session,sig:data.sig||''}).slice(0,-1)+',"messages":[';
      let remaining=PER_TX_CHARS-head.length-2;
      for(let i=data.messages.length-1;i>=0&&rows.length<TX_MESSAGES;i--){
        const row=data.messages[i];
        if(row.text?.length>remaining)break;
        const part=JSON.stringify(row);
        remaining-=part.length+(rows.length?1:0);
        if(remaining<0||/data:[^",]{1,100};base64,/i.test(part))break;
        rows.push(part);
      }
      if(!rows.length){forgetTranscript(id);return false;}
      const payload=head+rows.reverse().join(',')+']}';
      const old=localStorage.getItem(key);
      if(old&&old.slice(old.indexOf(','))===payload.slice(payload.indexOf(',')))return true;
      prune(MAX_TX-1,key,payload.length);
      localStorage.setItem(key,payload);
      return true;
    } catch {return false;}
  }

  function forgetTranscript(id) {
    try { localStorage.removeItem(TX_PREFIX + id); } catch { /* Storage may be disabled. */ }
  }

  function readTranscript(id, maxAge) {
    if (!id) return null;
    let data;
    try {
      const raw=localStorage.getItem(TX_PREFIX+id);
      if(!raw)return null;
      if(raw.length>PER_TX_CHARS){forgetTranscript(id);return null;}
      data=JSON.parse(raw);
    } catch {forgetTranscript(id);return null;}
    if (!data || !Array.isArray(data.messages) || !data.messages.length) return null;
    const age = Date.now() - (data.at || 0);
    if (age > Math.min(maxAge||Infinity,7*86400000)||data.messages.length>TX_MESSAGES) {forgetTranscript(id);return null;}
    return {messages: data.messages, mtime: data.mtime, provider: data.provider,
            sig: data.sig, session:data.session, age, cachedAt:data.at, panePid:data.panePid || ''};
  }

  function catalogEntries(storageKey) {
    const entries = readJSON(storageKey);
    return Array.isArray(entries) ? entries.filter(e => e && Date.now() - e.at < 7 * 86400000) : [];
  }

  function readSkills(key, storageKey=SKILLS_KEY) {
    return catalogEntries(storageKey).find(e => e.key === key)?.data || null;
  }

  function saveSkills(key, data, storageKey=SKILLS_KEY) {
    const saved = catalogEntries(storageKey);
    const previous = saved.find(e => e.key === key);
    if (data && previous && Date.now() - previous.at < 86400000 &&
        JSON.stringify(previous.data) === JSON.stringify(data)) return;
    const entries = saved.filter(e => e.key !== key).slice(0, 11);
    if (data) entries.unshift({key, data, at: Date.now()});
    let value = JSON.stringify(entries);
    while (value.length > 240000 && entries.length) {
      entries.pop();
      value = JSON.stringify(entries);
    }
    try { localStorage.setItem(storageKey, value); } catch { /* in-memory suggestions remain available */ }
  }

  function clear() {
    if(!share)window.TmuxTranslation?.clearOriginals();
    try { localStorage.removeItem(SKILLS_KEY); localStorage.removeItem(MODELS_KEY); localStorage.removeItem(HOSTS_KEY); } catch (_error) {}
    for (const key of txKeys()) {
      try { localStorage.removeItem(key); } catch (_error) {}
    }
  }

  try { prune(MAX_TX); } catch { /* no local storage */ }
  window.TmuxPaneCache = {saveHosts, readHosts, saveTranscript, readTranscript, forgetTranscript, saveSkills, readSkills,
    readModels: key => readSkills(key, MODELS_KEY), saveModels: (key,data) => saveSkills(key,data,MODELS_KEY), clear};
})();
