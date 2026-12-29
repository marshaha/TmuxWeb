/* A visible drawer reads task rows and an indexed result cursor, never pane transcripts. */
(() => {
  const $ = id => document.getElementById(id);
  function mount({api, pane, label, close, formatWhen, matches, filterRows, searching}) {
    const drawer = $('inbox-drawer'), report = $('task-report');
    const tasks = $('inbox-tasks'), results = $('inbox-results'), note = $('task-status');
    const delegated = $('inbox-delegated'), feed = new Map();
    let view = 'pending', cursor = null, epoch = 0, timer = 0, loading = false;
    let lastTasks = '', lastResults = '', reporting = null;
    const stages = {assigned:'已委派', working:'执行中', delivered:'已交付', failed:'执行失败',review:'待审阅',acknowledged:'已接手，待人工处理',declined:'已拒绝'};
    function stage(c) {
      if (c.status === 'error' || c.status === 'timeout') return '传递失败';
      if (c.task_stage === 'assigned') {
        if (c.received_at) return '已确认接收';
        if (c.progress === 'submitted') return '已提交 · 待确认接收';
      }
      return stages[c.task_stage] || (c.status === 'ok' ? '已回复' : '失败');
    }
    function button(text, action) {
      const el=document.createElement('button'); el.type='button'; el.textContent=text;
      el.onclick=action; return el;
    }
    function timestamp(call, isResult) {
      return Number((isResult && call.finished) || call.created || call.received_at || 0);
    }
    function row(call, isResult) {
      const item=document.createElement('article'); item.className='task-row';
      const head=document.createElement('strong'), body=document.createElement('p'), link=document.createElement('a');
      head.textContent=label(call.parent)+' → '+label(call.child)+' · '+stage(call);
      body.textContent=call.task_result || call.error || call.reply_preview || call.question;
      const fileReview=['file_read','file_write'].includes(call.source);
      if(fileReview){
        head.textContent=(call.source==='file_read'?'文件读取申请':'文件写入申请')+' · '+stage(call);
        body.textContent='申请方填写：'+call.parent+' → '+label(call.child)+'\n'+call.question;
      }
      const received=!!call.received_at, ref=received || fileReview || call.source!=='message' ? call.child : call.parent;
      const url=new URL('/',location.href); url.searchParams.set('pane',ref);
      if(call.source==='message'){
        url.searchParams.set('relay',call.id);url.searchParams.set('side',received?'received':'sent');
        link.dataset.relayChat='';
      }
      link.href=url.pathname+url.search; link.textContent='打开对应 Chat'; link.onclick=close;
      const when=document.createElement('time');
      const ts=timestamp(call,isResult)*1000;
      const stamp=formatWhen(ts);
      when.textContent=stamp || '时间未知';
      if(stamp)when.dateTime=new Date(ts).toISOString();
      item.append(head,when,body,link);
      item.searchText=[call.id,call.parent,call.child,call.question,call.task_result,call.reply_preview,call.error].join(' ');
      if(fileReview && !isResult){
        const decide=async choice=>{
          try{
            await api('/api/relay/file-reviews/'+encodeURIComponent(call.id)+'/'+choice,{
              method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
            await refresh();
            window.TmuxNeedsYouInbox?.refreshCount();
          }catch(err){note.textContent=err.message;}
        };
        item.append(button('接手人工处理',()=>decide('acknowledged')),button('拒绝申请',()=>decide('declined')));
      } else if (isResult && !fileReview) {
        item.append(button('查看结果',async()=>{
          try {const d=await api('/api/agents/calls/'+encodeURIComponent(call.id)); body.textContent=d.task_result || d.reply || d.error || call.question;}
          catch(err){note.textContent=err.message;}
        }));
      } else if(call.child===pane() && call.status==='ok' && call.progress==='submitted'){
        if(call.task_stage==='assigned') item.append(button('开始执行',e=>update(call,'working','',e.currentTarget)));
        if(call.task_stage==='working') item.append(button('报告结果',()=>{
          reporting=call; report.hidden=false; $('task-result-text').value=''; $('task-result-text').focus();
        }));
      }
      return item;
    }
    // Pair by stable references. A reply in the reverse direction belongs to
    // the same thread, but every entry keeps its own direction and actions.
    function grouped(box, calls, isResult=false) {
      const groups = new Map();
      const previous = new Map([...box.querySelectorAll('details')].map(el=>[el.dataset.pair,el]));
      for(const call of calls.sort((a,b)=>timestamp(b,isResult)-timestamp(a,isResult))){
        const pair = [call.parent,call.child].sort();
        const key = JSON.stringify(pair);
        if(!groups.has(key))groups.set(key,[]);
        groups.get(key).push(call);
      }
      const entries = [];
      for(const [key,calls] of groups){
        if(calls.length===1){entries.push(row(calls[0],isResult));continue;}
        // Keep the newest delivery and its Chat link visible. Fold the older
        // exchanges for that pair, even when other pairs have newer activity.
        if(isResult)entries.push(row(calls.shift(),true));
        const group=document.createElement('details'),summary=document.createElement('summary');
        const count=document.createElement('small'), name=document.createElement('span');
        group.className='inbox-group';
        group.dataset.pair=key;
        const old=previous.get(key);
        group.open=old?.open ?? (box===tasks);
        if(old?.dataset.beforeSearch)group.dataset.beforeSearch=old.dataset.beforeSearch;
        name.textContent=(isResult?'更早 · ':'')+[...new Set(JSON.parse(key).map(label))].join(' ↔ ');
        summary.append(name,count);
        group.append(summary,...calls.map(c=>row(c,isResult)));
        entries.push(group);
      }
      box.replaceChildren(...entries);
    }
    function filter(){
      for(const box of [tasks,delegated,results]){
        for(const el of box.querySelectorAll('.task-row')){
          el.hidden=!matches(el.searchText,el.textContent);
        }
        for(const group of box.querySelectorAll('details')){
          const n=group.querySelectorAll('.task-row:not([hidden])').length;
          group.hidden=!n;
          group.querySelector('summary small').textContent=n+' 条';
          if(searching()){
            if(!group.dataset.beforeSearch)group.dataset.beforeSearch=group.open?'open':'closed';
            if(n)group.open=true;
          }else if(group.dataset.beforeSearch){
            group.open=group.dataset.beforeSearch==='open';
            delete group.dataset.beforeSearch;
          }
        }
      }
    }
    async function update(call,stage,result,control) {
      if (call.child !== pane()) { note.textContent='请在接收 Chat 更新此任务'; return; }
      control.disabled=true;
      try {
        await api('/api/relay/tasks/'+encodeURIComponent(call.id),{method:'POST',headers:{'Content-Type':'application/json'},
          body:JSON.stringify({pane:pane(),stage,result})});
        report.hidden=true; reporting=null; note.textContent='已记录'; await refresh();
      } catch(err){note.textContent=err.message;}
      finally{control.disabled=false;}
    }
    // Duration changes every poll even if the task and its controls are unchanged.
    function signature(id,rows){
      return JSON.stringify([id,rows.map(({duration,...c})=>[c,label(c.parent),label(c.child)])]);
    }
    async function refresh() {
      if(loading || drawer.hidden || document.hidden)return;
      const serial=epoch, id=pane(); loading=true;
      try {
        if(view!=='results'){
          const data=await api('/api/relay/tasks');
          if(serial!==epoch || id!==pane())return;
          const rows=(data.items||[]).filter(c=>['assigned','working','review'].includes(c.task_stage) && !['error','timeout'].includes(c.status));
          const key=signature(id,rows);
          if(key!==lastTasks){
            const reviews = rows.filter(c=>c.task_stage==='review');
            const active = rows.filter(c=>c.task_stage!=='review');
            grouped(tasks,reviews);
            grouped(delegated,active);
            $('inbox-task-empty').hidden=!!active.length;
            lastTasks=key;
          }
        }else{
          const data=await api('/api/relay/results'+(cursor===null?'':'?after='+cursor));
          if(serial!==epoch)return;
          cursor=data.cursor ?? cursor;
          for(const c of data.items||[]) feed.set(c.id,c);
          while(feed.size>100) feed.delete(feed.keys().next().value);
          const rows=[...feed.values()].reverse(), key=signature('',rows);
          if(key!==lastResults){grouped(results,rows,true);lastResults=key;}
          $('relay-no-results').hidden=!!rows.length || !!document.querySelector('#inbox-activity .inbox-item');
        }
        filterRows();
      }catch(err){if(serial===epoch)note.textContent=err.message;}
      finally{if(serial===epoch)loading=false;}
    }
    function tab(which){
      view=which; epoch++;loading=false;
      $('inbox-pending-section').hidden=which!=='pending';
      $('inbox-task-section').hidden=which!=='tasks';
      drawer.querySelector('.inbox-list').scrollTop=0;
      $('inbox-result-section').hidden=which!=='results';
      for(const btn of drawer.querySelectorAll('[data-inbox-tab]'))btn.setAttribute('aria-pressed',String(btn.dataset.inboxTab===which));
      note.textContent=''; filterRows(); refresh();
    }
    for(const btn of drawer.querySelectorAll('[data-inbox-tab]'))btn.onclick=()=>tab(btn.dataset.inboxTab);
    report.onsubmit=e=>{
      e.preventDefault();const output=$('task-result-text').value.trim();
      if(reporting && output && e.submitter)update(reporting,e.submitter.value,output,e.submitter);
    };
    return {
      open(){clearInterval(timer);tab('pending');timer=setInterval(refresh,9000);},
      close(){epoch++;loading=false;clearInterval(timer);report.hidden=true;reporting=null;},
      refresh, filter
    };
  }
  window.TmuxRelayActivity={mount};
})();
