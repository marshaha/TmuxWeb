// Optional console-only Chat translation. The server owns the model catalog and credentials.
(() => {
  if (window.TmuxShare) return;
  const storage = 'tmuxweb.translation.v1';
  const defaults = {revision:'initial',
                    tone:'natural',view:'both',sentView:'both',outgoing:false,preview:true,original:true,incoming:false,incomingOff:false};
  function read() {
    try { return {...defaults,...JSON.parse(localStorage.getItem(storage))}; }
    catch { return {...defaults}; }
  }
  let prefs={...defaults}, enabled=null, version=0, timer, scheduled, controller;
  const headers={'Content-Type':'application/json','X-Tmuxweb-Translate':'chat'};
  async function request(path, data) {
    // Leave room for the server's 90s relay timeout and queueing.
    const abort=new AbortController(), timeout=setTimeout(()=>abort.abort(),
      path.startsWith('/preferences')?8000:path===''?150000:40000);
    try {
      const r=await fetch('/api/translate'+path,{headers,cache:'no-store',signal:abort.signal,
        ...(data?{method:'POST',body:JSON.stringify(data)}:{})});
      const value=await r.json().catch(()=>({}));
      if (!r.ok) throw Object.assign(Error(r.status===404?'智能翻译插件未启用':value.detail||'翻译服务不可用'),{status:r.status});
      return value;
    } finally { clearTimeout(timeout); }
  }
  const providers = new Map([['microsoft','Microsoft'],['google','Google'],['google2','Google2'],
    ['yandexfree','Yandex Free'],['deeplfree','DeepL Free']]);
  async function translate(text,target,onSource,chat=currentChat(),config=prefs) {
    if (text.length>16000) throw Error('单条翻译最多 16000 字');
    const {revision,tone}=config, stamp=version;
    const origin=chat?.room || config.engine==='harness'?{source:chat?.id,session:chat?.session||''}:{};
    const result=await request('',{revision,tone,target,text,...origin});
    if (stamp!==version || enabled===false) throw Error('翻译设置已变化');
    if (typeof result.text!=='string'||!result.text.trim()) throw Error('译文为空');
    const label=providers.get(result.freeProvider)
      ||({model:'模型',harness:'Harness/Bot'}[result.engine]);
    if(label)onSource?.((result.fallback?'已回退至免费接口 ':'翻译来自 ')+label);
    return result.text;
  }
  function reset() {
    cancelPreview();
    version++;
    clearTimeout(timer);scheduled=null;
    for(const button of document.querySelectorAll('[data-translate][data-phase]')){
      const body=button.closest('.assistant-body');
      body.classList.remove('translation-only');
      body.querySelector(':scope > .chat-translation')?.remove();
      button.disabled=false;
      button.textContent='翻译';
      delete button.dataset.phase;
    }
    controller?.sync();
  }
  const chatsKey='tmuxweb.translation.chats.v1';
  const signalKey='tmuxweb.translation.changed';
  let chats=new Map(),currentChat=()=>null,loaded=false,loading;
  function preferenceValues(row){
    return Object.fromEntries(Object.keys(defaults).filter(k=>k!=='revision').map(k=>[k,row[k]]));
  }
  function apply(data,broadcast=false){
    if(!data.preferences||!data.chats||!data.revision)throw Error('翻译设置读取失败');
    if(loaded&&data.revision===prefs.revision)return;
    prefs={...data.preferences,revision:data.revision,engine:data.engine,harness:data.harness};
    chats=new Map(Object.entries(data.chats));
    loaded=true;
    if(!prefs.original)clearOriginals();
    reset();
    if(broadcast)try{localStorage.setItem(signalKey,data.revision);}catch{}
  }
  async function refresh(){
    if(loading)return loading;
    const start=version;
    loading=(async()=>{
      let data=await request('/preferences'+(loaded?'?revision='+encodeURIComponent(prefs.revision):''));
      if(start!==version||!enabled)return;
      if(loaded&&data.revision===prefs.revision)return;
      // Only seed an unconfigured server. Never send the message cache or provider fields.
      if(!loaded&&!data.configured){
        const old=read();
        let rows=[],hasLocal=false;
        try{
          hasLocal=!!localStorage.getItem(storage);
          const legacy=JSON.parse(localStorage.getItem(chatsKey)||'[]');
          if(Array.isArray(legacy))rows=legacy.filter(row=>Array.isArray(row)&&row.length===2);
        }catch{}
        if((hasLocal||rows?.length)&&old.revision===data.revision){
          try{
            data=await request('/preferences',{revision:data.revision,preferences:preferenceValues(old),
              chats:Object.fromEntries(rows)});
          }catch(error){
            if(error.status===409)data=await request('/preferences');
            else if(![400,413].includes(error.status))throw error;
            else controller?.notice('旧翻译设置无法导入，请打开「译」重新设置');
          }
        }
      }
      if(start!==version||!enabled)return;
      apply(data);
      if(data.configured)try{localStorage.removeItem(storage);localStorage.removeItem(chatsKey);}catch{}
    })().finally(()=>{loading=null;});
    return loading;
  }
  function poll(){
    if(enabled&&!document.hidden)refresh().catch(()=>{});
  }
  window.addEventListener('storage',event=>{if(event.key===signalKey)poll();});
  window.addEventListener('focus',poll);
  document.addEventListener('visibilitychange',poll);
  setInterval(poll,30000);
  function plugins(rows) {
    const active=rows.some(row=>row.name==='translate'&&row.enabled);
    document.documentElement.classList.toggle('translation-enabled',active);
    if(enabled===active)return;
    enabled=active;
    if(active)poll();
    else {loaded=false;reset();}
  }
  async function settings(root) {
    root.innerHTML='<p class="ts-hint">正在读取翻译设置…</p>';
    let info;
    try {
      await refresh();
      info=await request('/options');
      if(info.revision!==prefs.revision)await refresh();
      if(info.revision!==prefs.revision)throw Error('设置已变化，请重新打开');
    }
    catch(error){root.textContent=error.message;return;}
    if(!root.isConnected)return;
    root.innerHTML=`
      <fieldset class="tr-options">
        <legend>智能翻译</legend>
        <label>翻译引擎<select class="ts-select" name="engine">
          <option value="model">模型线路</option><option value="harness">Harness / Bot 会话</option><option value="free">免费接口</option>
        </select></label>
        <div data-engine-model>
        <label>服务线路<select class="ts-select" name="route">
          <option value="default">服务器默认</option><option value="custom">自定义 · OpenAI 兼容</option>
        </select></label>
        <div data-custom>
          <label>基础 URL<input type="text" inputmode="url" name="translation-url" placeholder="https://…/v1" autocomplete="off" spellcheck="false"></label>
          <label>API Key<input name="translation-key" autocomplete="off" type="password" spellcheck="false"></label>
          <p class="ts-hint">仅支持公网 HTTPS。地址与密钥只写入服务器，更换时请同时填写。</p>
        </div>
        <label>翻译模型<input name="translation-model" spellcheck="false" autocomplete="off" placeholder="手填或从列表选择"></label>
        <div data-model-full hidden></div>
        <div class="tr-pick"><button type="button" class="ts-btn" data-models>获取列表</button>
          <select class="ts-select" name="choices" aria-label="选择翻译模型" hidden></select></div>
        </div>
        <div data-engine-harness hidden>
          <label>翻译会话<input type="search" name="harness-search" placeholder="搜索编号、主机、Bot 或正文" autocomplete="off" aria-label="搜索翻译会话"></label>
          <select class="ts-select" name="harness-choices" size="6" aria-label="选择翻译会话"></select>
          <p class="ts-hint" data-harness-progress aria-live="polite" hidden></p>
          <p class="ts-hint" data-harness-current></p>
          <label>或手动填写目标<input name="harness-target" spellcheck="false" autocomplete="off" placeholder="#12、host~%12 或 ext:bot"></label>
          <p class="ts-hint">翻译会把单条正文发给所选会话并等待回复（最长约 90 秒）。内容可能留在目标历史中，请使用可信、禁用工具的专用会话。</p>
          <label><input type="checkbox" name="allow-worker"> 允许此会话接收翻译内容并绑定当前目标</label>
        </div>
        <p class="ts-hint" data-summary></p>
        <label data-fallback><input type="checkbox" name="allow-free"> 主引擎失败时允许使用免费接口</label>
        <div data-engine-free hidden>
          <label>服务商<select class="ts-select" name="free-provider" aria-describedby="tr-privacy"></select></label>
          <div class="tr-probe">
            <span role="status" data-probe-state>未测试</span>
            <button type="button" class="ts-btn" data-probe>测试连接</button>
          </div>
          <p class="ts-hint" id="tr-privacy"></p>
        </div>
        <label data-tone>翻译风格<select class="ts-select" name="tone">
          <option value="natural">自然流畅</option><option value="technical">技术 · 保留术语</option><option value="literal">忠实直译</option>
        </select></label>
        <label>发送展示<select class="ts-select" name="sentView">
          <option value="both">双语 · 原文在上</option><option value="only">只显示英文译文</option>
        </select></label>
        <label>回复展示<select class="ts-select" name="view">
          <option value="both">原文与中文对照</option><option value="only">只看中文</option>
        </select></label>
        <label><input type="checkbox" name="outgoing"> 发送前译为英文</label>
        <label class="tr-review"><input type="checkbox" name="preview"> 发送前预览并确认英文译文（关闭后直接发送）</label>
        <label><input type="checkbox" name="original"> 在各设备本地缓存发送原文</label>
        <p class="ts-hint">每台设备最多保留 100 条原文，原文不会同步。关闭后各设备同步时会清空缓存。</p>
        <label><input type="checkbox" name="incoming"> 自动翻译最新完整回复</label>
        <details data-prompts>
          <summary>翻译提示词</summary>
          <p class="ts-hint">两份提示词由此服务器共用。系统会保留目标语言和 Markdown 保护规则。</p>
          <label>发送 · 英文<textarea name="en" maxlength="2000" rows="4" spellcheck="false"></textarea></label>
          <label>回复 · 中文<textarea name="zh" maxlength="2000" rows="4" spellcheck="false"></textarea></label>
          <button type="button" class="ts-btn" data-defaults>恢复默认提示词</button>
        </details>
        <p class="ts-hint">这些设置在此服务器的主控制台间同步。请勿翻译敏感内容。</p>
        <button type="button" class="ts-btn primary" data-save>保存翻译设置</button>
        <p class="ts-state" role="status"></p>
      </fieldset>`;
    const get=s=>root.querySelector(s),field=name=>get('[name="'+name+'"]');
    const model=field('translation-model'),key=field('translation-key'),url=field('translation-url');
    const route=field('route'),list=field('choices'),load=get('[data-models]'),save=get('[data-save]');
    const status=get('.ts-state');
    const service=field('free-provider'),allowFree=field('allow-free');
    const probe=get('[data-probe]'),health=get('[data-probe-state]');
    for(const [id,label] of providers)service.add(new Option(label,id));
    let probeId=0;
    function clearProbe(){
      ++probeId;
      probe.disabled=false;
      health.textContent='未测试';
      delete health.dataset.result;
    }
    probe.onclick=async()=>{
      const id=++probeId;
      probe.disabled=true;
      health.textContent='正在测试…';
      delete health.dataset.result;
      try{
        const data=await request('/probe',{freeProvider:service.value});
        if(id!==probeId||!root.isConnected||data.provider!==service.value)return;
        health.textContent='可用 · '+data.latencyMs+' ms';
        health.dataset.result='ok';
      }catch(error){
        if(id!==probeId)return;
        health.textContent=error.message;
        health.dataset.result='bad';
      }finally{if(id===probeId)probe.disabled=false;}
    };
    const custom=()=>route.value==='custom';
    const data=()=>({custom:custom(),url:url.value.trim(),key:key.value.trim()});
    for(const name of ['tone','view','sentView'])field(name).value=prefs[name];
    for(const name of ['incoming','outgoing','preview','original'])field(name).checked=prefs[name];
    const prompts=()=>({en:field('en').value.trim(),zh:field('zh').value.trim()});
    const fillPrompts=values=>{for(const lang of ['en','zh'])field(lang).value=values[lang];};
    get('[data-defaults]').onclick=()=>fillPrompts(info.defaults);
    field('original').onchange=()=>{field('sentView').disabled=!field('original').checked;};
    field('original').onchange();
    function showFullModel(){
      const full=get('[data-model-full]');
      full.hidden=model.scrollWidth<=model.clientWidth+1;
      full.textContent=full.hidden?'':model.value;
    }
    model.oninput=showFullModel;
    const resize=new ResizeObserver(()=>{
      if(!model.isConnected)resize.disconnect();
      else showFullModel();
    });
    resize.observe(model);
    function paint(){
      fillPrompts(info.prompts);
      key.value=url.value='';
      key.placeholder=info.custom?'已保存，留空沿用':'请填写密钥';
      model.value=info.model;
      showFullModel();
      route.value=info.custom?'custom':'default';
      get('[data-custom]').hidden=!custom();
      engine.value=['harness','free'].includes(info.engine)?info.engine:'model';
      service.value=info.freeProvider||'google2';
      allowFree.checked=info.allowFreeFallback===true;
      harnessTarget.value=info.harness||'';
      field('allow-worker').checked=false;
      paintEngine();
    }
    // Harness/Bot picker: lazy-loaded on first use, no polling. Pane rows and the
    // content search come from the console (same source as the handover pickers);
    // external Bots come from /api/ext-bots and are filtered locally.
    const engine=field('engine'),harnessSearch=field('harness-search'),
      harnessChoices=field('harness-choices'),harnessTarget=field('harness-target');
    let harnessRows=null,harnessLoading=false,harnessNames=new Map(),
      harnessRun=null,harnessTimer=null,harnessMatches=null;
    const harnessEngine=()=>engine.value==='harness';
    const freeEngine=()=>engine.value==='free';
    function harnessLabel(row){
      const name=row.bot?'Bot · '+(harnessNames.get(row.bot)||row.bot.split('/')[1]):'';
      return [name,row.label].filter(Boolean).join(' · ');
    }
    function paintHarnessCurrent(){
      const value=harnessTarget.value.trim();
      const row=(harnessRows||[]).find(r=>r.id===value);
      get('[data-harness-current]').textContent=value?
        '当前选择：'+(row?harnessLabel(row)+'（'+value+'）':value):'尚未选择翻译会话';
    }
    function renderHarnessChoices(){
      const query=harnessSearch.value.trim().toLowerCase(),options=[];
      for(const row of harnessRows||[]){
        const hit=row.id.startsWith('ext:')
          ?!query||harnessLabel(row).toLowerCase().includes(query)||row.id.includes(query)
          :!harnessMatches||harnessMatches.has(row.id);
        if(hit)options.push([row.id,harnessLabel(row)]);
      }
      const current=harnessTarget.value.trim();
      if(current&&!options.some(([id])=>id===current))options.unshift([current,'已保存 · '+current]);
      if(!options.length)options.push(['',harnessRows?'没有匹配的会话':'正在读取会话…']);
      harnessChoices.replaceChildren(...options.map(([value,text])=>new Option(text,value)));
      harnessChoices.value=current;
      paintHarnessCurrent();
    }
    async function loadHarnessRows(){
      if(harnessRows||harnessLoading)return;
      harnessLoading=true;
      renderHarnessChoices();
      const panes=window.TmuxTranslateTargets?.targets?.()||[];
      let bots=[];
      try{
        const r=await fetch('/api/ext-bots',{cache:'no-store'});
        if(r.ok)bots=((await r.json()).bots||[]).map(bot=>({id:'ext:'+bot.name,
          label:'外部 Bot · '+(bot.display_name?bot.display_name+' ('+bot.name+')':bot.name)+(bot.number?' · #'+bot.number:'')}));
      }catch{}
      harnessLoading=false;
      if(!root.isConnected)return;
      harnessRows=[...panes,...bots];
      searchHarness();
      const hosts=[...new Set(panes.filter(row=>row.bot).map(row=>row.hostId))];
      if(hosts.length)window.TmuxBotSidebar?.chatNames?.(hosts).then(names=>{
        if(root.isConnected){harnessNames=names;searchHarness();}
      }).catch(()=>{});
    }
    function searchHarness(){
      harnessRun?.cancel();harnessRun=null;
      if(!harnessEngine()||!harnessRows)return;
      const hook=window.TmuxTranslateTargets,query=harnessSearch.value,
        progress=get('[data-harness-progress]');
      if(!hook?.search||!query.trim()){
        harnessMatches=null;progress.hidden=true;renderHarnessChoices();return;
      }
      const eligible=new Set((harnessRows||[]).filter(row=>!row.id.startsWith('ext:')).map(row=>row.id));
      harnessRun=hook.search(query,eligible,
        matches=>{
          if(!root.isConnected){harnessRun?.cancel();return;}
          harnessMatches=matches;renderHarnessChoices();
        },
        task=>{
          if(!root.isConnected)return;
          progress.hidden=!task;
          if(task)progress.textContent=task.pending?'正在查正文 '+task.done+'/'+task.total:'搜索完成';
        });
    }
    function queueHarnessSearch(){
      harnessRun?.cancel();harnessRun=null;
      clearTimeout(harnessTimer);
      harnessTimer=setTimeout(searchHarness,180);
    }
    root.addEventListener('settings-close',()=>{clearTimeout(harnessTimer);harnessRun?.cancel();},{once:true});
    harnessSearch.oninput=event=>{if(!event.isComposing)queueHarnessSearch();};
    harnessSearch.oncompositionend=queueHarnessSearch;
    harnessChoices.onchange=()=>{
      if(harnessChoices.value){field('allow-worker').checked=false;harnessTarget.value=harnessChoices.value;paintHarnessCurrent();}
    };
    harnessTarget.oninput=()=>{field('allow-worker').checked=false;harnessChoices.value=harnessTarget.value.trim();paintHarnessCurrent();};
    function paintRoute(){
      const free=freeEngine(),show=free||allowFree.checked;
      get('[data-engine-free]').hidden=!show;
      get('[data-fallback]').hidden=free;
      get('[data-tone]').hidden=get('[data-prompts]').hidden=free;
      const summary=get('[data-summary]');
      summary.hidden=free||harnessEngine();
      summary.textContent=custom()
        ?(info.custom?'已保存自定义线路。切回默认并保存将移除自定义配置。':'请填写自定义线路的地址和密钥。')
        :(info.defaultReady?'服务器默认线路已配置，使用模型可能计费。':'服务器默认线路未配置。请选择其他引擎或配置自定义线路。');
      get('#tr-privacy').textContent=(free?'待译正文将发送给':'主引擎不可用时，待译正文将发送给')+
        providers.get(service.value)+'。测试仅发送固定样例，不读取对话。';
    }
    function paintEngine(){
      get('[data-engine-model]').hidden=harnessEngine()||freeEngine();
      get('[data-engine-harness]').hidden=!harnessEngine();
      paintRoute();
      if(harnessEngine()){loadHarnessRows();if(harnessRows)searchHarness();}
      else{clearTimeout(harnessTimer);harnessRun?.cancel();}
    }
    engine.onchange=()=>{
      allowFree.checked=engine.value===info.engine&&info.allowFreeFallback===true;
      clearProbe();paintEngine();status.textContent='';
    };
    service.onchange=allowFree.onchange=()=>{clearProbe();paintRoute();status.textContent='';};
    paint();
    let generation=0;
    function resetList(){generation++;list.hidden=true;status.textContent='';}
    route.onchange=()=>{
      key.value=url.value='';get('[data-custom]').hidden=!custom();
      model.value=custom()===info.custom?info.model:custom()?'':'deepseek-flash';
      showFullModel();
      paintRoute();resetList();
    };
    key.oninput=url.oninput=resetList;
    list.onchange=()=>{if(list.value){model.value=list.value;list.selectedIndex=0;showFullModel();}};
    load.onclick=async()=>{
      const stamp=++generation;
      load.disabled=true;status.textContent='获取中…';
      try{
        const {models}=await request('/models',data());
        if(stamp!==generation)return;
        list.replaceChildren(new Option('选择模型',''));
        for(const name of models)list.add(new Option(name,name));
        list.hidden=!models.length;status.textContent=models.length?'':'列表为空，请手填';
      }catch(e){if(stamp===generation)status.textContent=e.message;}
      finally{load.disabled=false;}
    };
    root.onkeydown=e=>{
      if(e.isComposing||e.key!=='Enter'||e.target.tagName!=='INPUT')return;
      e.preventDefault();
      if(e.target===harnessSearch)harnessChoices.focus();
      else save.click();
    };
    save.onclick=async()=>{
      const group=get('fieldset');
      group.disabled=true;
      resetList();status.textContent='保存中…';
      try{
        const edits=freeEngine()?info.prompts:prompts();
        if(!edits.en||!edits.zh)throw Error('请填写两份翻译提示词');
        if(info.revision!==prefs.revision)throw Error('设置已变化，请重新打开');
        const next={tone:field('tone').value,view:field('view').value,sentView:field('sentView').value,
          outgoing:field('outgoing').checked,preview:field('preview').checked,
          original:field('original').checked,incoming:field('incoming').checked,
          incomingOff:!!prefs.incomingOff&&!field('incoming').checked};
        const target=harnessEngine()?harnessTarget.value.trim():(info.harness||'');
        if(harnessEngine()&&!target)throw Error('请选择翻译用的 Harness / Bot');
        const allowFreeFallback=!freeEngine()&&allowFree.checked;
        const freeProvider=freeEngine()||allowFreeFallback?service.value:(info.freeProvider||'google2');
        const consent=field('allow-worker').checked;
        if(harnessEngine()&&(info.engine!=='harness'||target!==info.harness)&&!consent)
          throw Error('请确认允许所选会话接收翻译内容');
        const changed=(harnessEngine()&&consent)||engine.value!==(info.engine||'model')||target!==(info.harness||'')||
           (!harnessEngine()&&!freeEngine()&&(custom()!==info.custom||key.value||url.value||model.value.trim()!==info.model))||
           allowFreeFallback!==!!info.allowFreeFallback||freeProvider!==(info.freeProvider||'google2')||
           edits.en!==info.prompts.en||edits.zh!==info.prompts.zh;
        if(!changed&&!info.ready&&(next.incoming||next.outgoing))throw Error('请先配置翻译服务');
        const payload={revision:info.revision,preferences:next};
        if(changed){
          info=await request('/settings',{...(engine.value==='model'?data():{}),...payload,engine:engine.value,harness:target,rebind:consent,
            model:engine.value==='model'?model.value.trim():info.model,prompts:edits,freeProvider,allowFreeFallback});
          paint();
        }else Object.assign(info,await request('/preferences',payload));
        apply(info,true);
        status.textContent='已保存';
      }catch(e){status.textContent=e.message;}
      finally{group.disabled=false;}
    };
  }

  // The translation belongs to a specific user turn. Never match an old turn by English alone.
  const originalsKey='tmuxweb.cache.translation.originals.v1';
  let originals, pending=[];
  function loadOriginals(){
    if(originals)return originals;
    try{
      const rows=JSON.parse(localStorage.getItem(originalsKey));
      if(Array.isArray(rows))return originals=rows.filter(row=>row&&typeof row.original==='string').slice(-100);
    }catch{}
    return originals=[];
  }
  function clearOriginals(){
    pending=[];originals=[];
    document.querySelectorAll('.chat-bubble .tr-original').forEach(element=>element.remove());
    try{localStorage.removeItem(originalsKey);}catch{}
  }
  window.addEventListener('storage',event=>{
    if(event.key===originalsKey||event.key===null){
      originals=null;
      if(event.newValue===null){
        pending=[];
        document.querySelectorAll('.chat-bubble .tr-original').forEach(element=>element.remove());
      }
    }
  });
  function remember(pane,session,messages,text,original){
    if(!prefs.original||!original||original===text)return;
    const ids=new Set(messages.map(m=>String(m.id)));
    const row={pane,session,ids,anchor:String(messages.at(-1)?.id),text,original,at:Date.now()};
    pending.push(row);
    pending=pending.slice(-100);
    return row;
  }
  function forget(row){if(row)pending=pending.filter(item=>item!==row);}
  function match(pane,session,messages){
    const map=new Map();
    if(!prefs.original||!pane||!messages.length)return map;
    const records=loadOriginals();
    if(!records.length&&!pending.length)return map;
    const saved=new Map(records.filter(r=>r.pane===pane&&r.session===session).map(r=>[r.id,r]));
    pending=pending.filter(r=>Date.now()-r.at<86400000);
    const candidates=pending.filter(r=>r.pane===pane&&(!r.session||r.session===session));
    if(!saved.size&&!candidates.length)return map;
    // Loading older history must not attach the original to an identical earlier message.
    const positions=new Map(messages.map((m,i)=>[String(m.id),i]));
    const anchors=candidates.map(r=>positions.get(r.anchor)??-1);
    let dirty=false;
    for(const m of messages){
      if(m.role!=='user'||m.id==null||typeof m.text!=='string'||!m.text)continue;
      const id=String(m.id),old=saved.get(id);
      if(old&&old.text===m.text&&old.timestamp===m.timestamp){map.set(id,old.original);continue;}
      if(!candidates.length)continue;
      const text=m.text.match(/^## 用户请求\r?\n([\s\S]*?)(?:\r?\n\s*<environment_context>|$)/)?.[1]||m.text;
      const index=candidates.findIndex((r,i)=>positions.get(id)>anchors[i]&&!r.ids.has(id)&&r.text.trim()===text.trim());
      if(index<0)continue;
      anchors.splice(index,1);
      const row=candidates.splice(index,1)[0];
      forget(row);
      map.set(id,row.original);
      records.push({pane,session,id,timestamp:m.timestamp,text:m.text,original:row.original});
      dirty=true;
    }
    if(dirty){
      while(records.length>100)records.shift();
      let size=0;
      for(let i=records.length-1;i>=0;i--){
        size+=JSON.stringify(records[i]).length+1;
        if(size>160000){records.splice(0,i+1);break;}
      }
      try{localStorage.setItem(originalsKey,JSON.stringify(records));}catch{}
    }
    return map;
  }
  let previewDialog;
  function cancelPreview(){previewDialog?.close('cancel');}
  function preview(original,translated,origin){
    if(original===translated||!effective().outgoing||effective().review==='direct')return translated;
    const stamp=version;
    const dialog=document.createElement('dialog');
    dialog.className='tr-preview';
    dialog.setAttribute('aria-labelledby','tr-preview-title');
    dialog.innerHTML=`<form method="dialog">
      <h2 id="tr-preview-title">确认英文译文</h2>
      <details open><summary>原文</summary><div dir="auto"></div></details>
      <label>发送内容 · 可编辑<textarea name="translation" maxlength="16000" lang="en" rows="6" required></textarea></label>
      <footer><button type="button" autofocus>取消</button>
        <button type="submit" value="send">确认发送</button></footer>
    </form>`;
    dialog.querySelector('details div').textContent=original;
    if(origin)dialog.querySelector('h2').textContent+=' · '+origin;
    const area=dialog.querySelector('textarea'),submit=dialog.querySelector('[type=submit]');
    area.value=translated;
    area.oninput=()=>{submit.disabled=!area.value.trim()||area.value.length>16000;};
    area.oninput();
    dialog.querySelector('[type=button]').onclick=()=>dialog.close('cancel');
    dialog.addEventListener('keydown',event=>event.stopPropagation());
    document.body.append(dialog);
    previewDialog=dialog;
    return new Promise(resolve=>{
      dialog.onclose=()=>{
        const accepted=dialog.returnValue==='send'&&stamp===version&&area.value.trim();
        dialog.remove();
        if(previewDialog===dialog)previewDialog=null;
        resolve(accepted?area.value:null);
      };
      dialog.showModal();
    });
  }

  function globalOptions(){
    return {outgoing:prefs.outgoing?'on':'off',incoming:prefs.incoming?'auto':prefs.incomingOff?'off':'manual',
      review:prefs.preview===false?'direct':'preview',sentView:prefs.sentView,view:prefs.view};
  }
  const isTranslator=chat=>prefs.engine==='harness'&&!!chat?.id&&chat.id===prefs.harness;
  function effective(chat=currentChat()){
    const row=chats.get(chat?.key)||{};
    const options={...globalOptions(),...row};
    if(isTranslator(chat))return {...options,outgoing:false,incoming:'off'};
    return {...options,outgoing:options.outgoing==='on'};
  }
  function openChatOptions(chat,notice){
    if(!chat||!enabled)return;
    const dialog=document.createElement('dialog');
    dialog.className='tr-preview tr-chat';
    dialog.setAttribute('aria-labelledby','tr-chat-title');
    dialog.innerHTML=`<form method="dialog">
      <h2 id="tr-chat-title">聊天翻译</h2>
      <div class="tr-scope" role="group" aria-label="设置范围">
        <button type="button" aria-pressed="true">本对话</button>
        <button type="button" aria-pressed="false">全局默认</button>
      </div>
      <label><span>发送翻译</span><select name="outgoing">
        <option value="on">译为英文</option><option value="off">关闭 · 原样发送</option>
      </select></label>
      <label><span>译文发送方式</span><select name="review">
        <option value="preview">预览并确认</option><option value="direct">翻译后直接发送</option>
      </select></label>
      <label><span>发送展示</span><select name="sentView">
        <option value="both">双语 · 原文在上</option><option value="only">只显示英文译文</option>
      </select></label>
      <label><span>接收翻译</span><select name="incoming">
        <option value="auto">自动译为中文</option><option value="manual">仅手动翻译</option><option value="off">关闭</option>
      </select></label>
      <label><span>回复展示</span><select name="view">
        <option value="both">双语 · 原文在上</option><option value="only">只显示中文译文</option>
      </select></label>
      <small role="status"></small>
      <footer><button type="button" autofocus>取消</button><button type="submit" value="save">保存</button></footer>
    </form>`;
    const form=dialog.querySelector('form'),fields=[...form.querySelectorAll('select')];
    const scopes=[...form.querySelectorAll('.tr-scope button')];
    const openedVersion=version;
    const drafts=[{...chats.get(chat.key)},globalOptions()];
    let scope=0;
    function showScope(index){
      scope=index;
      scopes.forEach((button,i)=>button.setAttribute('aria-pressed',String(i===index)));
      for(const field of fields){
        field.parentElement.querySelector('.tr-inherited')?.remove();
        if(field.options[0].value==='')field.options[0].remove();
        if(!scope){
          const label=Array.from(field.options).find(o=>o.value===drafts[1][field.name])?.text;
          field.prepend(new Option('跟随默认',''));
          const hint=document.createElement('span');
          hint.className='tr-inherited';
          hint.textContent='默认 · '+label;
          field.parentElement.firstElementChild.append(hint);
        }
        field.value=drafts[scope][field.name]||'';
      }
      form.elements.sentView.disabled=!prefs.original;
      dialog.querySelector('small').textContent=(scope?
        '同步到此服务器的所有设备，保留对话单独设置。':'本对话设置跨设备同步。选「跟随默认」恢复全局设置。')+
        (prefs.original?'':'原文缓存已关闭。')+'翻译会将正文交给插件配置的翻译引擎。';
    }
    form.onchange=event=>{drafts[scope][event.target.name]=event.target.value;};
    scopes.forEach((button,index)=>button.onclick=()=>showScope(index));
    showScope(0);
    dialog.querySelector('footer [type=button]').onclick=()=>dialog.close();
    dialog.onclose=()=>dialog.remove();
    form.onsubmit=async event=>{
      event.preventDefault();
      if(!enabled||chat.key!==currentChat()?.key){dialog.close();return;}
      if(openedVersion!==version){dialog.close();notice('翻译设置已更改，请重新打开核对');return;}
      const values=Object.fromEntries(Object.entries(drafts[0]).filter(([,value])=>value));
      const global=drafts[1];
      const next={...prefs,outgoing:global.outgoing==='on',preview:global.review!=='direct',
        incoming:global.incoming==='auto',incomingOff:global.incoming==='off',sentView:global.sentView,view:global.view};
      for(const el of form.elements)el.disabled=true;
      try{
        const result=await request('/preferences',{revision:prefs.revision,preferences:preferenceValues(next),
          chats:{[chat.key]:values}});
        apply(result,true);
        dialog.close();
      }catch(error){
        if(error.status===409){dialog.close();poll();notice(error.message);return;}
        for(const el of form.elements)el.disabled=false;
        showScope(scope);
        dialog.querySelector('small').textContent=error.message;
      }
    };
    document.body.append(dialog);
    dialog.showModal();
  }

  function attach({latest,source,notice,follow,render,chat}) {
    currentChat=chat;
    const control=document.createElement('button');
    control.type='button';control.id='tr-chat-options';control.className='cf-attach';
    control.hidden=true;control.textContent='译';
    control.setAttribute('aria-haspopup','dialog');
    control.setAttribute('aria-label','聊天翻译设置');
    control.onclick=async()=>{
      const target=chat();
      try{await refresh();if(target?.key===chat()?.key)openChatOptions(target,notice);}
      catch(error){notice(error.message);}
    };
    document.getElementById('model-pick-wrap')?.before(control);
    let lastMode;
    async function show(button,auto=false) {
      if(!loaded){try{await refresh();}catch(error){notice(error.message);return;}}
      const options=effective();
      if(!enabled||button.disabled||options.incoming==='off')return;
      const body=button.closest('.assistant-body'),id=button.dataset.translate;
      let output=body.querySelector(':scope > .chat-translation');
      if(!output){
        const text=source(id);
        if(!text)return;
        const stamp=version;
        button.disabled=true;button.textContent='翻译中…';button.dataset.phase='working';
        try {
          let origin;
          const result=await translate(text,'zh',label=>origin=label);
          if(stamp!==version||!button.isConnected||text!==source(id))return;
          if(result===text){
            button.dataset.phase='skipped';
            button.textContent='无需翻译';
            return;
          }
          output=document.createElement('div');
          output.className='chat-translation';output.lang='zh-Hans';
          render(output,result,text);
          if(origin){
            const sourceLabel=document.createElement('small');
            sourceLabel.textContent=origin;
            sourceLabel.className='tr-source';
            output.append(sourceLabel);
          }
          button.parentElement.before(output);
        }catch(e){
          if(stamp!==version||!button.isConnected)return;
          button.textContent='重试翻译';button.dataset.phase='failed';
          notice(e.message);return;
        }finally{button.disabled=button.dataset.phase==='skipped';}
      }else output.hidden=!output.hidden;
      body.classList.toggle('translation-only',options.view==='only'&&!output.hidden);
      button.dataset.phase='done';
      button.textContent=output.hidden?'显示译文':options.view==='only'?'查看原文':'收起译文';
      if(auto)follow();
    }
    function sync(){
      const current=enabled?chat():null,options=effective(current);
      const mode=[!!current,isTranslator(current),options.outgoing,options.incoming,options.sentView,prefs.original].join('/');
      if(lastMode!==mode){
        lastMode=mode;
        control.hidden=!current||isTranslator(current);
        control.classList.toggle('tr-active',options.outgoing||options.incoming==='auto');
        control.title='本对话翻译 · 发送'+(options.outgoing?'英译':'原文')+' · 接收'+
          ({auto:'自动中译',manual:'手动',off:'关闭'})[options.incoming];
        document.documentElement.classList.toggle('tr-single',options.sentView==='only'||!prefs.original);
        document.documentElement.classList.toggle('tr-replies-off',options.incoming==='off');
      }
      const button=current&&options.incoming==='auto'&&!document.hidden?latest():null;
      if(scheduled===button)return;
      clearTimeout(timer);
      scheduled=button;
      if(!button||button.dataset.phase)return;
      timer=setTimeout(()=>{
        if(!button.dataset.phase&&button.isConnected&&!document.hidden&&latest()===button)show(button,true);
      },950);
    }
    controller={show,sync,notice};
    document.addEventListener('visibilitychange',sync);
    return controller;
  }
  function eligible(text){
    return enabled&&text.trim()&&!/^\s*(?:[/!@$]|#\d|\[?tmuxweb(?:\b|_)|[\[{]\s*")/i.test(text);
  }
  function directMode(text){
    if(!loaded||!eligible(text))return null;
    const options=effective();
    return options.outgoing&&options.review==='direct'?currentChat()?.key:null;
  }
  // Only the translation request is safe to replay. The server checks its revision.
  async function translateDirect(text,active,onRetry){
    const stamp=version;
    for(let attempt=0;;attempt++){
      if(!active()||stamp!==version)throw Error('对话或翻译设置已变化');
      try{return await translate(text,'en',label=>{if(active())controller?.notice(label);});}
      catch(error){
        if(error.status===409)await refresh().catch(()=>{});
        const transient=error.status>=500||[408,429].includes(error.status)||
          error instanceof TypeError||error.name==='AbortError';
        // A timeout or lost response can mean a real chat already received the request.
        if(prefs.engine==='harness'&&error.status!==429)throw error;
        if(!transient||attempt>=3||!active()||stamp!==version)throw error;
        onRetry(attempt+1);
        await new Promise(resolve=>setTimeout(resolve,500*2**attempt));
      }
    }
  }
  function outgoing(text,onSource) {
    if(!eligible(text))return null;
    const key=currentChat()?.key;
    return refresh().then(()=>{
      if(!loaded||!enabled||key!==currentChat()?.key)throw Error('对话或翻译设置已变化');
      return effective().outgoing?translate(text,'en',onSource):text;
    });
  }
  window.TmuxExtensions?.registerSettings?.('translate',settings);
  async function roomText(text,target,roomId) {
    // A room must not inherit the adjacent pane's identity or per-chat overrides.
    if(enabled===false)throw Error('智能翻译插件未启用');
    const config=loaded ? prefs : await request('/preferences').then(data =>
      ({...data.preferences,revision:data.revision,engine:data.engine}));
    return translate(text,target,null,{id:'room:'+roomId,session:roomId,room:true},config);
  }
  window.TmuxTranslation={roomText,plugins,settings,attach,outgoing,directMode,translateDirect,preview,cancelPreview,remember,forget,match,clearOriginals};
})();
