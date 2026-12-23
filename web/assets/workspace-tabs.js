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
  function store(api, selected, redraw){
    const cache=read(cacheKey,[]);
    const tabs=new Map();
    for(const entry of (Array.isArray(cache)?cache:[]).slice(-10)){
      const id=typeof entry==='string'?entry:entry?.id;
      if(typeof id==='string' && id)tabs.set(id,['chat','terminal'].includes(entry?.mode)?entry.mode:null);
    }
    let recent=[...tabs.keys()], seed=[...recent], lastVisit=null;
    let queue=read(cacheKey+'-pending',[]), busy=false, retry=0;
    function save(){
      write(cacheKey,[...tabs].map(([id,mode])=>({id,mode})));
      write(cacheKey+'-pending',queue);
    }
    function apply(op){
      if(op.visit){
        if(!tabs.has(op.visit))tabs.set(op.visit,null);
        recent=recent.filter(id=>id!==op.visit);
        recent.push(op.visit);
        if(recent.length>10)tabs.delete(recent.shift());
      }else{
        for(const id of op.remove)tabs.delete(id);
        recent=recent.filter(id=>!op.remove.includes(id));
      }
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
        tabs.clear();
        for(const id of remote.tabs)tabs.set(id,modes.get(id)||null);
        recent=remote.recent.slice();
        for(const change of queue)apply(change);
        // A close on another device need not interrupt a conversation open here.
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
      const ids=[...list.children].map(row=>opener(row).dataset.open);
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
      if([...list.children].some(t=>opener(t).dataset.open===id))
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
