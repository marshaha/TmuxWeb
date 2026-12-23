/* Only explicit confirmation may deliver a previewed context to a new harness. */
window.TmuxHandoff = {setup({api,selected,targets,openTarget,closeMenu,toast}) {
  const el = name => document.getElementById('handoff-'+name);
  const dialog = el('dialog'), target = el('target'), request = el('request');
  const preview = el('preview'), status = el('status'), review = el('review'), confirm = el('confirm');
  const mode=el('mode'), provider=el('provider'), consent=el('consent');
  let source, plan, epoch = 0, opening=0, models=[];
  function describe(){
    const smart=mode.value==='smart';
    el('provider-row').hidden=!smart||!models.length;
    el('consent-row').hidden=!smart||!models.length;
    const current=models.find(m=>m.id===provider.value);
    el('hint').textContent=smart
      ? current ? '摘要服务 · '+current.host+' · '+current.model+'。摘要可能遗漏细节，请核对后提交。' :
        '尚无可用摘要模型，请在交接主机配置 TMUXWEB_HANDOFF_MODELS。'
      : mode.value==='quick'?'只发送对话节选和最近的工具状态，不开放历史回查。':
        '提交后，接收方可通过本机的 TmuxWeb MCP 回查这份只读快照，30 分钟内可用，可随时撤销。';
  }
  function showAccess(grants){
    el('manage').hidden=!grants.length;
    el('access').replaceChildren(...grants.map(g=>{
      const row=document.createElement('div'),label=document.createElement('span'),btn=document.createElement('button');
      const pane=[...target.options].find(o=>o.value===g.target);
      label.textContent=(pane?.text||g.target)+' · '+(g.active?'剩余约 '+Math.ceil(g.seconds/60)+' 分钟':'未提交');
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
    preview.hidden = confirm.hidden = true;
    preview.textContent = '';
    describe();
    review.disabled = !target.value || !request.value.trim() ||
      (mode.value==='smart'&&(!provider.value||!consent.checked));
  }
  for (const field of [target, request]) field.addEventListener('input', reset);
  for (const field of [mode,provider]) field.addEventListener('change',()=>{consent.checked=false;reset();});
  consent.addEventListener('change',reset);
  dialog.addEventListener('close', () => { opening++;reset(); request.value = ''; });
  el('open').onclick = () => {
    closeMenu();
    source = selected();
    const opened=++opening;
    for(const field of [mode,provider,consent,target,request])field.disabled=false;
    models=[];provider.replaceChildren();mode.value='demand';consent.checked=false;
    el('manage').open=false;showAccess([]);
    target.replaceChildren(...targets().filter(p=>p.id!==source).map(p=>new Option(p.label,p.id)));
    request.value = '';
    reset();
    if (!target.options.length) status.textContent = '请先打开另一个 harness 会话。';
    dialog.showModal();
    api('/api/chat/handoff/options?source='+encodeURIComponent(source)).then(data=>{
      if(opening!==opened||!dialog.open)return;
      models=data.models||[];
      provider.replaceChildren(...models.map(m=>new Option(m.id,m.id)));
      showAccess(data.grants||[]);
      if(mode.value==='smart')reset();
    }).catch(()=>{if(opening===opened)toast('未能读取回查授权和模型，请稍后重试');});
  };
  async function action(send) {
    const seq = ++epoch, dest = target.value, before = plan;
    if (review.disabled || !dest || !request.value.trim() || source !== selected() || (send && !before)) return;
    review.disabled = confirm.disabled = true;
    for(const field of [mode,provider,consent,target,request])field.disabled=true;
    status.textContent = send ? '正在核对接收会话…' :
      mode.value==='smart'?'正在生成摘要…':'正在读取两个会话…';
    try {
      const result = await api('/api/chat/handoff', {method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({source,target:dest,request:request.value,mode:mode.value,
          model:mode.value==='smart'?provider.value:'',consent:mode.value==='smart'&&consent.checked,
          revision:send?before.revision:'',delivery:send?(before.direct?'direct':'draft'):'preview'})});
      if (seq !== epoch || !dialog.open || source !== selected()) return;
      if (send) {
        openTarget(dest,result.submitted?'':result.text);
        dialog.close();
        toast(result.submitted?'目标 harness 已接收交接':'已放入目标草稿，核对后点发送。');
      } else {
        plan = result;
        const info=plan.mode==='smart'?'智能摘要':(plan.incremental?'新增':'历史')+' '+plan.count+' 条';
        status.textContent = info+(plan.mode==='demand'?' · 可回查 '+plan.snapshot_count+' 条'+(plan.snapshot_limited?'（部分历史）':''):'')
          +(plan.omitted || plan.limited?' · 节选':'')+' · '+(plan.direct?'目标支持直接接收':'普通终端会话，将放入目标 Chat 草稿');
        preview.textContent = plan.history || '没有新增对话。';
        preview.hidden = confirm.hidden = false;
        confirm.textContent = plan.direct?'确认发送':'打开目标草稿';
      }
    } catch (error) {
      if (seq === epoch) { reset(); status.textContent = error.message; }
    } finally {
      if (seq === epoch)for(const field of [mode,provider,consent,target,request])field.disabled=false;
      if (seq === epoch) { review.disabled = false; confirm.disabled = false; }
    }
  }
  review.onclick = ()=>action(false);
  confirm.onclick = ()=>action(true);
}};
