/* Only explicit confirmation may deliver a previewed context to a new harness. */
window.TmuxHandoff = {setup({api,selected,targets,searchPanes,openTarget,closeMenu,toast,hosts,createSession,sourceInfo}) {
  const el = name => document.getElementById('handoff-'+name);
  const dialog = el('dialog'), request = el('request'), download=el('download');
  const preview = el('preview'), status = el('status'), review = el('review'), confirm = el('confirm');
  const mode=el('mode'), provider=el('provider'), consent=el('consent');
  let source, plan, epoch = 0, opening=0, models=[], rows=[], names=new Map();
  // Create-new target gate: from the click until the exact
  // created pane is eligible (or the user explicitly picks
  // another target), preview stays disabled and the picker
  // must never auto-select an unrelated pane. `awaiting`
  // means creation succeeded but the created pane is not in
  // the eligible list yet; selection is cleared by then.
  let pendingCreate=null, createSeq=0;
  // Both pickers and the sidebar use the same cancellable metadata + content search.
  function picker(id,title){
    const field=el(id+'-row'),label=document.createElement('label');
    const search=document.createElement('input'),select=document.createElement('select');
    select.id='handoff-'+id;
    label.htmlFor=select.id;label.textContent=title;
    search.type='search';search.placeholder='搜索编号、主机、Bot 或正文';
    search.id=select.id+'-search';search.setAttribute('aria-label','搜索'+title);
    search.autocomplete='off';
    const progress=document.createElement('small');
    progress.className='handoff-search-progress';
    progress.setAttribute('role','status');
    field.append(label,search,select,progress);
    let run,signature;
    function stop(){
      run?.cancel();run=null;
      progress.hidden=true;
    }
    function updateProgress(task){
      progress.hidden=!task;
      if(!task)return;
      progress.textContent=(task.pending?'正在查正文 '+task.done+'/'+task.total:'搜索完成')+
        (task.unread?' · '+task.unread+' 个会话未完整搜索':'');
    }
    function show(matches,task){
      if(select.disabled||plan)return;
      const previous=select.value;
      const options=[];
      for(const row of rows){
        if(!matches.has(row.id))continue;
        const name=row.bot?'Bot · '+(names.get(row.bot)||row.bot.split('/')[1]):'';
        options.push([row.id,[name,row.label].filter(Boolean).join(' · ')]);
      }
      if(!options.length)options.push(['',task?.pending?'正在搜索聊天记录…':'没有匹配的会话']);
      const next=JSON.stringify(options);
      if(signature!==next){
        signature=next;
        select.replaceChildren(...options.map(([value,text])=>new Option(text,value)));
        if(previous&&matches.has(previous))select.value=previous;
        // While a created target is pending/awaited, never
        // fall back to the first unrelated pane: that would
        // enable preview to a session the user never picked.
        else if(id==='target'&&pendingCreate)select.value='';
        else if(options[0][0])select.value=options[0][0]; // listbox has no implicit first selection
      }
      // Adopt exactly the created pane once it is eligible,
      // even if it only appears in a later search refresh.
      if(id==='target'&&pendingCreate?.awaiting&&pendingCreate.createdId&&
         matches.has(pendingCreate.createdId)&&
         [...select.options].some(option=>option.value===pendingCreate.createdId)){
        const createdId=pendingCreate.createdId;
        pendingCreate=null;createBtn.disabled=false;
        select.value=createdId;
        consent.checked=false;reset();
        status.textContent='已新建目标会话，核对后点预览交接。';
        worker.filter(); // compressors recalc against the new target
        return;
      }
      if(previous!==select.value)changed();
    }
    function filter(){
      stop();
      if(id==='compressor'&&mode.value!=='harness')return;
      const eligible=new Set(rows.map(row=>row.id));
      if(id==='compressor')eligible.delete(target.value);
      run=searchPanes(search.value,eligible,show,updateProgress);
    }
    function changed(){
      consent.checked=false;reset();
      if(id==='target')worker.filter();
    }
    function onInput(){consent.checked=false;reset();filter();}
    search.oninput=event=>{if(!event.isComposing)onInput();};
    search.oncompositionend=onInput;
    search.onkeydown=e=>{if(e.key==='Enter'&&!e.isComposing){e.preventDefault();select.focus();}};
    // An explicit user pick supersedes a pending creation:
    // its late completion must not override this selection.
    // Programmatic value sets do not fire onchange.
    select.onchange=()=>{
      if(id==='target'&&pendingCreate){pendingCreate=null;createBtn.disabled=false;}
      changed();
    };
    return {filter,search,select,stop,clear(){stop();signature=null;search.value='';select.replaceChildren();}};
  }
  const destination=picker('target','目标会话'),target=destination.select;
  target.size=6;
  // Create-new target: reuse the host-side new-session dialog.
  // Source/request/mode stay put; the new pane is only selected
  // as target once it exists, never auto-submitted.
  const createRow=document.createElement('div');
  const hostPick=document.createElement('select');
  hostPick.id='handoff-create-host';hostPick.setAttribute('aria-label','新建会话主机');
  const createBtn=document.createElement('button');
  createBtn.type='button';createBtn.id='handoff-create-target';
  createBtn.textContent='＋ 新建会话作为目标';
  createRow.append(hostPick,createBtn);
  el('target-row').append(createRow);
  createBtn.onclick=()=>{
    if(!createSession)return;
    // One creation at a time; once it succeeded but the pane
    // is still missing (awaiting), creating another is an
    // explicit superseding choice.
    if(pendingCreate&&!pendingCreate.awaiting)return;
    const token=++createSeq, opened=opening, src=source;
    const pending={token,opening:opened,source:src,awaiting:false,createdId:null};
    pendingCreate=pending;
    createBtn.disabled=true;
    // The old preview/consent belong to the old target.
    // Request/mode/provider are left untouched throughout,
    // so edits made while creation is in flight survive.
    consent.checked=false;reset();
    status.textContent='正在新建目标会话，创建完成前不能预览。';
    createSession(hostPick.value||'localhost',(newId,info)=>{
      // Late completion across cancel/reopen/manual pick/
      // source change touches nothing.
      if(pendingCreate!==pending||pending.opening!==opening||
         !dialog.open||source!==src||selected()!==src)return;
      createBtn.disabled=false;
      if(info?.cancelled){
        pendingCreate=null;
        consent.checked=false;reset();
        status.textContent='已取消新建目标会话，请核对目标后预览。';
        return;
      }
      // Creation succeeded: clear the old selection first.
      // Preview stays disabled until the exact created pane
      // is eligible or the user explicitly picks another.
      pending.awaiting=true;
      pending.createdId=newId||null;
      rows=targets().filter(p=>p.id!==source);
      destination.clear();target.value='';
      consent.checked=false;
      destination.filter(); // adopts the exact pane if listed
      if(pendingCreate!==pending)return; // adopted in show()
      worker.filter(); // compressors recalc with no target
      reset();
      status.textContent='新建会话尚未出现在列表，预览已禁用；等它出现后自动选中，或手动另选目标。';
    },src);
  };
  const worker=picker('compressor','压缩会话'),compressor=worker.select;
  const fields=[mode,provider,consent,request,target,compressor,destination.search,worker.search,hostPick,createBtn];
  const compression=()=>['smart','harness'].includes(mode.value);
  function describe(){
    const smart=mode.value==='smart';
    el('provider-row').hidden=!smart||!models.length;
    el('compressor-row').hidden=mode.value!=='harness';
    el('consent-row').hidden=!compression()||(smart&&!models.length);
    if(mode.value==='harness'){
      el('hint').textContent=compressor.value?
        '预览会向所选 Harness 或 Bot 的现有 Chat 发送一次摘要请求。节选将留在该会话中，生成 handover.md 后请核对。':
        '请另选一个空闲的 Harness 或 Bot Chat，不能与来源或目标相同。';
      return;
    }
    const current=models.find(m=>m.id===provider.value);
    el('hint').textContent=smart
      ? current ? '摘要服务 · '+current.host+' · '+current.model+'。生成 handover.md，请核对后提交。' :
        '未发现摘要服务，可选 Harness / Bot 或按需交接。'
      : mode.value==='quick'?'只发送对话节选和最近的工具状态，不开放历史回查。':
        '提交后，接收方可通过本机的 TmuxWeb MCP 回查这份只读快照，30 分钟内可用，可随时撤销。';
  }
  function showAccess(grants){
    el('manage').hidden=!grants.length;
    el('access').replaceChildren(...grants.map(g=>{
      const row=document.createElement('div'),label=document.createElement('span'),btn=document.createElement('button');
      const pane=rows.find(o=>o.id===g.target);
      label.textContent=(pane?.label||g.target)+' · '+(g.active?'剩余约 '+Math.ceil(g.seconds/60)+' 分钟':'未提交');
      btn.type='button';btn.textContent='撤销';
      btn.onclick=async()=>{
        btn.disabled=true;
        try{
          await api('/api/chat/handoff/grants/'+g.revision,{method:'DELETE'});
          row.remove();
          if(!el('access').childElementCount)el('manage').hidden=true;
          toast('已撤销回查权限');
        }catch(error){btn.disabled=false;toast(error.message);}
      };
      row.append(label,btn);
      return row;
    }));
  }
  function reset() {
    epoch++;
    plan = null;
    status.textContent = '';
    preview.hidden = confirm.hidden = download.hidden = true;
    review.hidden=false;confirm.disabled=false;
    preview.textContent = '';
    describe();
    review.disabled = !!pendingCreate || !target.value || !request.value.trim() ||
      (compression()&&(!consent.checked||!(mode.value==='smart'?provider.value:compressor.value)));
  }
  request.addEventListener('input', reset);
  for (const field of [mode,provider]) field.addEventListener('change',()=>{consent.checked=false;reset();if(field===mode)worker.filter();});
  consent.addEventListener('change',reset);
  dialog.addEventListener('close', () => { opening++;createSeq++;pendingCreate=null;createBtn.disabled=false;destination.clear();worker.clear();reset(); request.value = ''; });
  el('open').onclick = () => {
    if(window.TmuxShare||!selected())return;
    closeMenu();
    source = selected();
    const opened=++opening;
    createSeq++;pendingCreate=null;
    for(const field of fields)field.disabled=false;
    models=[];provider.replaceChildren();mode.value='smart';consent.checked=false;
    el('manage').open=false;showAccess([]);
    rows=targets().filter(p=>p.id!==source);names=new Map();
    hostPick.replaceChildren(...(hosts?hosts():[]).map(h=>new Option(h.name||h.id,h.id)));
    if(!hostPick.options.length)hostPick.add(new Option('localhost','localhost'));
    // New target defaults to the source host (and, via
    // createSession, the source path), not the first host
    // or an unrelated pane's directory.
    const info=sourceInfo?.();
    if(info?.hostId&&[...hostPick.options].some(option=>option.value===info.hostId))
      hostPick.value=info.hostId;
    destination.clear();worker.clear();destination.filter();
    const botHosts=rows.filter(r=>r.bot).map(r=>r.hostId);
    if(botHosts.length)window.TmuxBotSidebar?.chatNames?.(botHosts).then(result=>{
      if(opening!==opened||!dialog.open||target.disabled||plan)return;
      names=result;destination.filter();worker.filter();
    });
    request.value = '';
    reset();
    if (!target.value) status.textContent = '请先打开另一个 harness 会话。';
    dialog.showModal();
    api('/api/chat/handoff/options?source='+encodeURIComponent(source)).then(data=>{
      if(opening!==opened||!dialog.open)return;
      models=data.models||[];
      provider.replaceChildren(...models.map(m=>new Option(m.id,m.id)));
      showAccess(data.grants||[]);
      if(mode.value==='smart'){reset();if(!rows.length)status.textContent='请先打开另一个 harness 会话。';}
    }).catch(()=>{if(opening===opened)toast('未能读取回查授权和模型，请稍后重试');});
  };
  async function action(send) {
    const seq = ++epoch, dest = target.value, before = plan;
    if (pendingCreate || review.disabled || !dest || !request.value.trim() || source !== selected() || (send && !before)) return;
    destination.stop();worker.stop();
    review.disabled = confirm.disabled = true;
    for(const field of fields)field.disabled=true;
    status.textContent = send ? '正在核对接收会话…' :
      compression()?'正在生成 handover.md…':'正在读取两个会话…';
    try {
      const result = await api('/api/chat/handoff', {method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({source,target:dest,request:request.value,mode:mode.value,
          model:mode.value==='smart'?provider.value:'',consent:compression()&&consent.checked,
          compressor:mode.value==='harness'?compressor.value:'',
          revision:send?before.revision:'',delivery:send?(before.direct?'direct':'draft'):'preview'})});
      if (seq !== epoch || !dialog.open || source !== selected()) return;
      if (send) {
        openTarget(dest,result.submitted?'':result.text);
        dialog.close();
        toast(result.submitted?'目标 harness 已接收交接':'已放入目标草稿，核对后点发送。');
      } else {
        plan = result;
        const info=compression()?'handover.md':(plan.incremental?'新增':'历史')+' '+plan.count+' 条';
        status.textContent = info+(plan.mode==='demand'?' · 可回查 '+plan.snapshot_count+' 条'+(plan.snapshot_limited?'（部分历史）':''):'')
          +(plan.omitted || plan.limited?' · 节选':'')+' · '+(plan.direct?'目标支持直接接收':'普通终端会话，将放入目标 Chat 草稿');
        review.hidden=compression();download.hidden=!compression();
        preview.textContent = compression()?'# handover.md\n\n'+plan.history+'\n\n## 当前请求\n\n'+request.value.trim()+'\n':
          plan.history || '没有新增对话。';
        preview.hidden = confirm.hidden = false;
        confirm.textContent = plan.direct?'确认发送':'打开目标草稿';
      }
    } catch (error) {
      if (seq === epoch) {
        for(const field of fields)field.disabled=false;
        consent.checked=false;reset();status.textContent=error.message;
      }
    } finally {
      if (seq === epoch)for(const field of fields)field.disabled=false;
      if (seq === epoch) { review.disabled = false; confirm.disabled = false; }
    }
  }
  download.onclick=()=>{
    if(!plan||!compression()||source!==selected())return;
    const link=document.createElement('a');
    link.href=URL.createObjectURL(new Blob([preview.textContent],{type:'text/markdown;charset=utf-8'}));
    link.download='handover.md';link.click();
    setTimeout(()=>URL.revokeObjectURL(link.href),30000);
  };
  review.onclick = ()=>action(false);
  confirm.onclick = ()=>action(true);
}};
