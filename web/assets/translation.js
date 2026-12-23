// Optional console-only Chat translation. The server owns the model catalog and credentials.
(() => {
  if (window.TmuxShare) return;
  const storage = 'tmuxweb.translation.v1';
  const defaults = {revision:'initial',
                    tone:'natural',view:'both',outgoing:false,incoming:false};
  function read() {
    try { return {...defaults,...JSON.parse(localStorage.getItem(storage))}; }
    catch { return {...defaults}; }
  }
  let prefs=read(), enabled=null, version=0, timer, scheduled, controller;
  const headers={'Content-Type':'application/json','X-Tmuxweb-Translate':'chat'};
  async function request(path, data) {
    const abort=new AbortController(), timeout=setTimeout(()=>abort.abort(),40000);
    try {
      const r=await fetch('/api/translate'+path,{headers,cache:'no-store',signal:abort.signal,
        ...(data?{method:'POST',body:JSON.stringify(data)}:{})});
      const value=await r.json().catch(()=>({}));
      if (!r.ok) throw Error(r.status===404?'智能翻译插件未启用':value.detail||'翻译服务不可用');
      return value;
    } finally { clearTimeout(timeout); }
  }
  async function translate(text,target) {
    if (text.length>16000) throw Error('单条翻译最多 16000 字');
    const {revision,tone}=prefs, stamp=version;
    const result=await request('',{revision,tone,target,text});
    if (stamp!==version || enabled===false) throw Error('翻译设置已变化');
    if (typeof result.text!=='string'||!result.text.trim()) throw Error('译文为空');
    return result.text;
  }
  function reset() {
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
  window.addEventListener('storage',e=>{
    if(e.key===storage||e.key===null){prefs=read();reset();}
  });
  function plugins(rows) {
    const active=rows.some(row=>row.name==='translate'&&row.enabled);
    document.documentElement.classList.toggle('translation-enabled',active);
    if (enabled===active) return;
    const prior=enabled;
    enabled=active;
    if (prior!==null) reset(); else controller?.sync();
  }
  async function settings(root) {
    root.innerHTML='<p class="ts-hint">正在读取翻译设置…</p>';
    let info;
    try { info=await request('/options'); }
    catch(error){root.textContent=error.message;return;}
    if(!root.isConnected)return;
    root.innerHTML=`
      <fieldset class="tr-options">
        <legend>智能翻译</legend>
        <label>服务线路<select class="ts-select" name="route">
          <option value="default">服务器默认</option><option value="custom">自定义 · OpenAI 兼容</option>
        </select></label>
        <div data-custom>
          <label>基础 URL<input type="text" inputmode="url" name="translation-url" placeholder="https://…/v1" autocomplete="off" spellcheck="false"></label>
          <label>API Key<input name="translation-key" autocomplete="off" type="password" spellcheck="false"></label>
          <p class="ts-hint">仅支持公网 HTTPS。地址与密钥只写入服务器，更换时请同时填写。</p>
        </div>
        <label>翻译模型<input name="translation-model" spellcheck="false" autocomplete="off" placeholder="手填或从列表选择"></label>
        <div class="tr-pick"><button type="button" class="ts-btn" data-models>获取列表</button>
          <select class="ts-select" name="choices" aria-label="选择翻译模型" hidden></select></div>
        <p class="ts-hint" data-summary></p>
        <label>翻译风格<select class="ts-select" name="tone">
          <option value="natural">自然流畅</option><option value="technical">技术 · 保留术语</option><option value="literal">忠实直译</option>
        </select></label>
        <label>回复展示<select class="ts-select" name="view">
          <option value="both">原文与中文对照</option><option value="only">只看中文</option>
        </select></label>
        <label><input type="checkbox" name="outgoing"> 发送前译为英文</label>
        <label><input type="checkbox" name="incoming"> 自动翻译最新完整回复</label>
        <p class="ts-hint">开关和风格仅影响此浏览器。翻译会把单条正文交给所选模型，可能计费。请勿发送敏感内容。</p>
        <button type="button" class="ts-btn primary" data-save>保存翻译设置</button>
        <p class="ts-state" role="status"></p>
      </fieldset>`;
    const get=s=>root.querySelector(s),field=name=>get('[name="'+name+'"]');
    const model=field('translation-model'),key=field('translation-key'),url=field('translation-url');
    const route=field('route'),list=field('choices'),load=get('[data-models]'),save=get('[data-save]');
    const status=get('[role=status]');
    const custom=()=>route.value==='custom';
    const data=()=>({custom:custom(),url:url.value.trim(),key:key.value.trim()});
    for(const name of ['tone','view'])field(name).value=prefs[name];
    for(const name of ['incoming','outgoing'])field(name).checked=prefs[name];
    function paint(){
      key.value=url.value='';
      key.placeholder=info.custom?'已保存，留空沿用':'请填写密钥';
      model.value=info.model;
      route.value=info.custom?'custom':'default';
      get('[data-custom]').hidden=!custom();
      get('[data-summary]').textContent=(info.ready?'已配置':'尚未配置')+' · 线路和模型由此服务器共用。切回默认并保存将移除自定义配置。';
    }
    paint();
    let generation=0;
    function resetList(){generation++;list.hidden=true;status.textContent='';}
    route.onchange=()=>{
      key.value=url.value='';get('[data-custom]').hidden=!custom();
      model.value=custom()===info.custom?info.model:custom()?'':'deepseek-flash';
      resetList();
    };
    key.oninput=url.oninput=resetList;
    list.onchange=()=>{if(list.value)model.value=list.value;};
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
    root.onkeydown=e=>{if(e.key==='Enter'&&e.target.tagName==='INPUT'){e.preventDefault();save.click();}};
    save.onclick=async()=>{
      const group=get('fieldset');
      group.disabled=true;
      resetList();status.textContent='保存中…';
      try{
        if(custom()!==info.custom||key.value||url.value||model.value.trim()!==info.model){
          info=await request('/settings',{...data(),model:model.value.trim(),revision:info.revision});
          paint();
        }
        const next={revision:info.revision,tone:field('tone').value,view:field('view').value,
                    outgoing:field('outgoing').checked,incoming:field('incoming').checked};
        if(!info.ready&&(next.incoming||next.outgoing))throw Error('请先配置翻译服务');
        localStorage.setItem(storage,JSON.stringify(next));
        prefs=next;reset();
        status.textContent='已保存';
      }catch(e){status.textContent=e.message;}
      finally{group.disabled=false;}
    };
  }

  function attach({latest,source,notice,follow}) {
    async function show(button,auto=false) {
      if(!enabled||button.disabled)return;
      const body=button.closest('.assistant-body'),id=button.dataset.translate;
      let output=body.querySelector(':scope > .chat-translation');
      if(!output){
        const text=source(id);
        if(!text)return;
        const stamp=version;
        button.disabled=true;button.textContent='翻译中…';button.dataset.phase='working';
        try {
          const result=await translate(text,'zh');
          if(stamp!==version||!button.isConnected||text!==source(id))return;
          output=document.createElement('div');
          output.className='chat-translation';output.lang='zh-Hans';
          output.textContent=result;
          button.parentElement.before(output);
        }catch(e){
          if(stamp!==version||!button.isConnected)return;
          button.textContent='重试翻译';button.dataset.phase='failed';
          notice(e.message);return;
        }finally{button.disabled=false;}
      }else output.hidden=!output.hidden;
      body.classList.toggle('translation-only',prefs.view==='only'&&!output.hidden);
      button.dataset.phase='done';
      button.textContent=output.hidden?'显示译文':prefs.view==='only'?'查看原文':'收起译文';
      if(auto)follow();
    }
    function sync(){
      const button=enabled&&prefs.incoming&&!document.hidden?latest():null;
      if(scheduled===button)return;
      clearTimeout(timer);
      scheduled=button;
      if(!button||button.dataset.phase)return;
      timer=setTimeout(()=>{
        if(!button.dataset.phase&&button.isConnected&&!document.hidden&&latest()===button)show(button,true);
      },950);
    }
    controller={show,sync};
    document.addEventListener('visibilitychange',sync);
    return controller;
  }
  function outgoing(text) {
    if(enabled===false||!prefs.outgoing||!text.trim()||
      /^\s*(?:[/!@$]|#\d|\[?tmuxweb(?:\b|_)|[\[{]\s*")/i.test(text))return null;
    return translate(text,'en');
  }
  window.TmuxTranslation={plugins,settings,attach,outgoing};
})();
