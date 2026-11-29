/* Only explicit confirmation may deliver a previewed context to a new harness. */
window.TmuxHandoff = {setup({api,selected,targets,openTarget,closeMenu,toast}) {
  const el = name => document.getElementById('handoff-'+name);
  const dialog = el('dialog'), target = el('target'), request = el('request');
  const preview = el('preview'), status = el('status'), review = el('review'), confirm = el('confirm');
  let source, plan, epoch = 0;
  function reset() {
    epoch++;
    plan = null;
    status.textContent = '';
    preview.hidden = confirm.hidden = true;
    preview.textContent = '';
    review.disabled = !target.value || !request.value.trim();
  }
  for (const field of [target, request]) field.addEventListener('input', reset);
  dialog.addEventListener('close', () => { reset(); request.value = ''; });
  el('open').onclick = () => {
    closeMenu();
    source = selected();
    target.replaceChildren(...targets().filter(p=>p.id!==source).map(p=>new Option(p.label,p.id)));
    request.value = '';
    reset();
    if (!target.options.length) status.textContent = '请先打开另一个 harness 会话。';
    dialog.showModal();
  };
  async function action(send) {
    const seq = ++epoch, dest = target.value, before = plan;
    if (!dest || !request.value.trim() || source !== selected() || (send && !before)) return;
    review.disabled = confirm.disabled = true;
    status.textContent = send ? '正在核对接收会话…' : '正在读取两个会话…';
    try {
      const result = await api('/api/chat/handoff', {method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({source,target:dest,request:request.value,
          revision:send?before.revision:'',delivery:send?(before.direct?'direct':'draft'):'preview'})});
      if (seq !== epoch || !dialog.open || source !== selected()) return;
      if (send) {
        openTarget(dest,result.submitted?'':result.text);
        dialog.close();
        toast(result.submitted?'目标 harness 已接收交接':'已放入目标草稿，核对后点发送。');
      } else {
        plan = result;
        status.textContent = (plan.incremental?'新增':'历史')+' '+plan.count+' 条'
          +(plan.omitted || plan.limited?'（节选）':'')+' · '+(plan.direct?'目标支持直接接收':'普通终端会话，将放入目标 Chat 草稿');
        preview.textContent = plan.history || '没有新增对话。';
        preview.hidden = confirm.hidden = false;
        confirm.textContent = plan.direct?'确认发送':'打开目标草稿';
      }
    } catch (error) {
      if (seq === epoch) { reset(); status.textContent = error.message; }
    } finally {
      if (seq === epoch) { review.disabled = false; confirm.disabled = false; }
    }
  }
  review.onclick = ()=>action(false);
  confirm.onclick = ()=>action(true);
}};
