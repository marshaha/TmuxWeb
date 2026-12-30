/* Account-wide open tabs; the active pane and its Chat/Terminal mode belong to this window. */
window.TmuxWorkspaceTabs = (() => {
  const cacheKey='tmux-workspace-tabs';
  function read(key, fallback){
    try { return JSON.parse(sessionStorage.getItem(key)) ?? fallback; }
    catch { return fallback; }
  }
  function write(key, value){
    try { sessionStorage.setItem(key, JSON.stringify(value)); } catch {}
  }
  // Visible order is oldest to newest, most recently used rightmost: the Map's
  // iteration order is the render order, and `recent` mirrors it for eviction.
  function store(api, selected, redraw){
    const cache=read(cacheKey,[]);
    const tabs=new Map();
    // The cache is saved in visible order. A repeated id's last entry is its
    // newest position and mode, so move it to the tail as it is read; only
    // the newest ten distinct tabs survive.
    for(const entry of (Array.isArray(cache)?cache:[])){
      const id=typeof entry==='string'?entry:entry?.id;
      if(typeof id!=='string' || !id)continue;
      tabs.delete(id);
      tabs.set(id,['chat','terminal'].includes(entry?.mode)?entry.mode:null);
    }
    while(tabs.size>10)tabs.delete(tabs.keys().next().value);
    let recent=[...tabs.keys()], seed=[...recent], lastVisit=null;
    let queue=read(cacheKey+'-pending',[]), busy=false, retry=0;
    queue=(Array.isArray(queue)?queue:[]).filter(op=>op && typeof op.key==='string' && op.key &&
      ((typeof op.visit==='string' && op.visit) || Array.isArray(op.remove)));
    for(const op of queue)if(op.remove)op.remove=op.remove.filter(id=>typeof id==='string' && id);
    function save(){
      write(cacheKey,[...tabs].map(([id,mode])=>({id,mode})));
      write(cacheKey+'-pending',queue);
    }
    function apply(op){
      if(op.visit){
        // Activation moves the tab to the rightmost end, keeping its mode.
        const mode=tabs.has(op.visit)?tabs.get(op.visit):null;
        tabs.delete(op.visit);
        tabs.set(op.visit,mode);
        recent=recent.filter(id=>id!==op.visit);
        recent.push(op.visit);
        while(tabs.size>10)tabs.delete(recent.shift());
      }else{
        const removed=new Set(op.remove);
        for(const id of removed)tabs.delete(id);
        recent=recent.filter(id=>!removed.has(id));
      }
    }
    // Server `tabs` is membership only; `recent` is the order. Dedupe recent
    // keeping each id's last (newest) position, drop non-members, and prepend
    // members missing from recent in their existing membership order: with no
    // recorded use they are older than every ranked tab. O(n), n capped at 10.
    function normalizedOrder(members, ranked){
      const memberSet=new Set(members), seen=new Set(), order=[];
      for(let i=ranked.length-1;i>=0;i--){
        const id=ranked[i];
        if(memberSet.has(id) && !seen.has(id)){seen.add(id);order.push(id);}
      }
      order.reverse();
      return [...members.filter(id=>!seen.has(id)),...order].slice(-10);
    }
    async function sync(){
      if(busy)return;
      busy=true;
      clearTimeout(retry);
      const batch=queue.slice(0,32);
      let again=false;
      try{
        const opts=batch.length || seed.length ? {method:'PATCH',headers:{'Content-Type':'application/json'},
          body:JSON.stringify({seed,changes:batch})} : {};
        const remote=await api('/api/workspace/tabs',opts);
        if(!Array.isArray(remote.tabs) || !Array.isArray(remote.recent))throw Error('invalid tabs');
        queue.splice(0,batch.length);
        seed=[];
        const modes=new Map(tabs);
        const members=[...new Set(remote.tabs.filter(id=>typeof id==='string' && id))];
        recent=normalizedOrder(members,remote.recent);
        tabs.clear();
        for(const id of recent)tabs.set(id,modes.get(id)??null);
        // Local actions taken while this sync was in flight are newer than the
        // response: replay them over the normalized order.
        for(const change of queue)apply(change);
        // A close on another device need not interrupt a conversation open here.
        // An active tab that is still a member keeps its ranked position; sync
        // itself never counts as activation.
        const active=selected();
        if(active && !tabs.has(active))apply({visit:active});
        for(const [id,mode] of modes)if(tabs.has(id))tabs.set(id,mode);
        save();
        redraw();
        again=queue.length>0;
      }catch{
        retry=setTimeout(sync,15000);
      }finally{
        busy=false;
        if(again)queueMicrotask(sync);
      }
    }
    function mutate(op){
      apply(op);
      const key=Array.from(crypto.getRandomValues(new Uint8Array(16)),v=>v.toString(16).padStart(2,'0')).join('');
      queue.push({...op,key});
      save();
      sync();
    }
    return {tabs, sync,
      visit(id,mode){
        if(!tabs.has(id) || lastVisit!==id){lastVisit=id;mutate({visit:id});}
        if(tabs.get(id)!==mode){tabs.set(id,mode);save();}
      },
      remove(ids){if(ids.length)mutate({remove:ids});}
    };
  }

  function bindMenu(list,menu,onCloseTabs){
    let timer, press, suppress, target, choices;
    const buttons=[...menu.querySelectorAll('button')];
    const native=typeof menu.showPopover==='function';
    const tabOf=el=>el.closest('.workspace-tab');
    const opener=tab=>tab?.querySelector('[data-open]');
    function stop(){clearTimeout(timer);press=null;}
    function close(focus=false){
      if(!target)return;
      const button=opener(target);
      button?.setAttribute('aria-expanded','false');
      target=null;
      if(native && menu.matches(':popover-open'))menu.hidePopover();
      menu.hidden=true;
      if(focus)button?.focus({preventScroll:true});
    }
    function open(tab){
      close();
      const button=opener(tab);
      if(!button)return;
      // Placeholder rows hold a dismissed tab's width during a
      // pointer gesture; they are not tabs and carry no opener.
      const ids=[...list.children].map(row=>opener(row)?.dataset.open).filter(Boolean);
      const index=ids.indexOf(button.dataset.open);
      choices={left:ids.slice(0,index),right:ids.slice(index+1),others:ids.filter(id=>id!==button.dataset.open)};
      target=tab;
      for(const item of buttons)item.disabled=!choices[item.dataset.side].length;
      button.setAttribute('aria-expanded','true');
      menu.hidden=false;
      if(native)menu.showPopover();
      const anchor=tab.getBoundingClientRect(),box=menu.getBoundingClientRect();
      menu.style.left=Math.max(4,Math.min(anchor.left,innerWidth-box.width-4))+'px';
      menu.style.top=(anchor.bottom+box.height+4<=innerHeight?anchor.bottom+2:Math.max(4,anchor.top-box.height-2))+'px';
      (buttons.find(item=>!item.disabled)||menu).focus({preventScroll:true});
    }
    list.addEventListener('pointerdown',e=>{
      stop();suppress=null;
      const tab=tabOf(e.target);
      if(!tab || !e.isPrimary || e.button!==0)return;
      press={tab,x:e.clientX,y:e.clientY};
      timer=setTimeout(()=>{if(tab.isConnected){suppress=tab;open(tab);}stop();},500);
    });
    list.addEventListener('pointermove',e=>{
      if(press && Math.hypot(e.clientX-press.x,e.clientY-press.y)>8)stop();
    });
    for(const type of ['pointerup','pointercancel','pointerleave'])list.addEventListener(type,stop);
    list.addEventListener('scroll',stop,{passive:true});
    list.addEventListener('click',e=>{
      if(suppress && tabOf(e.target)===suppress){suppress=null;e.preventDefault();e.stopImmediatePropagation();}
    },true);
    list.addEventListener('contextmenu',e=>{
      const tab=tabOf(e.target);
      if(tab){e.preventDefault();stop();suppress=tab;if(target!==tab)open(tab);}
    });
    list.addEventListener('keydown',e=>{
      if(e.key==='ContextMenu' || (e.shiftKey && e.key==='F10')){
        const tab=tabOf(e.target);
        if(tab){e.preventDefault();open(tab);}
      }
    });
    menu.addEventListener('click',e=>{
      const action=e.target.closest('button');
      if(!target || !action || action.disabled)return;
      const id=opener(target).dataset.open, ids=choices[action.dataset.side];
      close(true);
      if([...list.children].some(t=>opener(t)?.dataset.open===id))
        onCloseTabs(ids,id);
    });
    menu.addEventListener('keydown',e=>{
      if(e.key==='Escape'){e.preventDefault();close(true);return;}
      if(e.key==='Tab'){close(true);return;}
      const enabled=buttons.filter(b=>!b.disabled);
      if(!enabled.length)return;
      const i=enabled.indexOf(document.activeElement);
      const idx={ArrowDown:i+1,ArrowUp:i-1,Home:0,End:enabled.length-1}[e.key];
      if(idx!==undefined){e.preventDefault();enabled[(idx+enabled.length)%enabled.length].focus();}
    });
    menu.addEventListener('toggle',()=>{if(target && !menu.matches(':popover-open'))close();});
    document.addEventListener('pointerdown',e=>{if(target && !menu.contains(e.target))close();},true);
    window.addEventListener('resize',()=>close());
  }
  return {store,bindMenu};
})();
