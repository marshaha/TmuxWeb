import {AnsiUp} from '/assets/ansi_up.js?v=1';
import {marked} from '/assets/marked.esm.js?v=1';
(() => {
  const ansi=new AnsiUp();
  const state={hosts:[],panes:[],treeOpen:new Set(),pendingMessages:new Map(),chatReceipts:new Map(),transcripts:new Map(),transcriptsEdit:new Map(),drafts:new Map(),transcriptMessages:[],transcriptLimit:40,beforeCursor:null,hasMore:false,loadingEarlier:false,selected:null,ws:null,termWs:null,stick:true,mode:'chat',xterm:null,fit:null,resizeObserver:null,hiddenTimer:null,transcriptTimer:null,transcriptFailures:0,transcriptMtime:null,transcriptSig:null,filesPane:null,filesPicked:new Set(),filesAnchor:null,terminalMods:{ctrl:false,alt:false},kbShift:false,kbSymbols:false,viewportFitTimers:[],paneState:new Map(),stateAt:0,filesMode:false,filesPath:null,filesData:null,filesHidden:false,favorites:new Set(),capturePending:null,captureTimer:null,capturePainted:0,captureFitWidth:0,captureFitSize:0,serverVersion:'',versionToast:{shownFor:'',dismissedFor:'',visible:false},versionPollRound:0};
  const $=id=>document.getElementById(id),list=$('pane-list'),term=$('terminal'),scroll=$('scroll'),input=$('input'),send=$('send');
  try{const saved=JSON.parse(localStorage.getItem('tmux-tree-open')||'[]');if(Array.isArray(saved))state.treeOpen=new Set(saved.filter(key=>typeof key==='string'));}catch{localStorage.removeItem('tmux-tree-open');}
  function esc(s){return String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
  // 附件：和 /preview（多窗口里的窗口）共用 /assets/composer-files.js 这一份实现
  let composerFiles=null;
  const tailAnsi=new AnsiUp();
  let tailLoop=null, collapsedTailPane=null, expandedForm='';
  function panePathOf(pane){
    const meta=(state.panes||[]).find(item=>item.id===pane);
    return (meta&&meta.path)||'';
  }
  // Structured harness chats (dsh, Muse, WorkBuddy) share one path: no
  // terminal, rows over SSE, sends are idempotent POSTs. Provider
  // specifics (dsh workspaces/deliveries) stay dsh-only below.
  function harnessOf(id){
    return typeof id==='string' ? (id.startsWith('dsh:') ? 'dsh'
      : id.startsWith('muse:') ? 'muse'
      : id.startsWith('workbuddy:') ? 'workbuddy' : null) : null;
  }
  function dshPane(id){return typeof id==='string' && id.startsWith('dsh:');}
  function musePane(id){return typeof id==='string' && id.startsWith('muse:');}
  function workbuddyPane(id){return typeof id==='string' && id.startsWith('workbuddy:');}
  function harnessPane(id){return dshPane(id) || musePane(id) || workbuddyPane(id);}
  const harnessLabel = id => harnessOf(id)==='muse' ? 'Muse'
    : harnessOf(id)==='workbuddy' ? 'WorkBuddy' : 'dsh';
  // A Muse host row is id "muse" (legacy single) or "muse:<muse_id>"
  // (multi-Muse); each such row is its own sidebar group. An account
  // row is id "muse-account:<account_id>" with icon "muse" and an
  // account_id; its sessions carry mode "account" and open in the
  // same Muse chat as virtual ones.
  function isMuseAccountHost(host){
    return String(host?.id||'').startsWith('muse-account:')
      || (host?.icon==='muse' && !!host?.account_id);}
  function museAccountIdOf(host){
    return host?.account_id
      || (String(host?.id||'').startsWith('muse-account:')
        ? String(host.id).slice('muse-account:'.length) : '');}
  const isMuseHost = host => host?.id==='muse'
    || String(host?.id||'').startsWith('muse:') || isMuseAccountHost(host);
  const museIdOf = host => host?.muse_id
    || (String(host?.id||'').startsWith('muse:') ? String(host.id).slice(5) : '');
  // A WorkBuddy account row is id "workbuddy-account:<account_id>"
  // (name = account name, provider "workbuddy"); its tasks are
  // workbuddy: chat_sessions grouped under that workspace_id.
  const isWorkBuddyHost = host =>
    String(host?.id||'').startsWith('workbuddy-account:');
  const workbuddyAccountIdOf = host => host?.account_id
    || (isWorkBuddyHost(host)
      ? String(host.id).slice('workbuddy-account:'.length) : '');
  // Official Muse squiggle-M mark (#0082FB), inlined so every page that renders
  // the sidebar gets it without a sprite entry (same artwork as
  // the iOS MuseLogo asset).
  const MUSE_ICON_SVG = '<svg class="ico muse-icon" viewBox="0 0 100 100" aria-hidden="true">'
    + '<path fill="none" stroke="#0082FB" stroke-width="11" stroke-linecap="round" stroke-linejoin="round" d="M20 82 C14 50 22 20 33 24 C42 27 45 48 50 62 C56 46 60 22 70 24 C82 26 84 56 80 82"/></svg>';
  // POST /api/muse/sessions body per mode: account-native chats are
  // created under a Muse account, virtual ones under a Muse.
  function museSessionBody(mode,museId,accountId){
    if(mode==='account')return {mode:'account',account_id:accountId};
    return museId?{muse_id:museId,mode:'virtual'}:{mode:'virtual'};}
  // Normalise GET /api/muse/accounts items for the picker; the
  // account whose group button was clicked stays selectable even if
  // the list read failed or lags the directory.
  function museAccountOptions(items,presetId,presetName){
    const seen=new Set(),out=[];
    for(const item of items||[]){
      const id=typeof item==='string'?item:item?.id;
      if(!id||seen.has(id))continue;
      seen.add(id);
      out.push({id,name:(typeof item==='object'&&item?.name)||id});}
    if(presetId&&!seen.has(presetId))
      out.unshift({id:presetId,name:presetName||presetId});
    return out;}
  // Muse sessions sit under one collapsible header per server
  // group_kind/group_label （主聊 / Side Chat / 直连 · 账号名）,
  // main first, then side, then direct; rows without the fields
  // (older server) form one headerless group and stay flat.
  // Headers default open, so only the closed ones are persisted
  // (museClosed, shared with shell.js), unlike the open-set tree.
  function museGroups(chats){
    const order={main:0,side:1,direct:2};
    const groups=new Map();
    for(const chat of chats||[]){
      const kind=chat?.group_kind||'',label=chat?.group_label||'';
      const key=kind+'\n'+label;
      if(!groups.has(key))groups.set(key,{kind,label,chats:[]});
      groups.get(key).chats.push(chat);}
    // Official list position (remote_order) first, stamp for
    // ties / rows without a position yet (mirrors shell.js).
    for(const group of groups.values())
      group.chats=group.chats.map((chat,i)=>[chat,i])
        .sort((a,b)=>{
          const ao=Number.isInteger(a[0].remote_order)?a[0].remote_order:null;
          const bo=Number.isInteger(b[0].remote_order)?b[0].remote_order:null;
          if(ao!==null&&bo!==null&&ao!==bo)return ao-bo;
          if((ao===null)!==(bo===null))return ao===null?1:-1;
          return ((b[0].remote_updated_at||0)
            -(a[0].remote_updated_at||0))||a[1]-b[1];})
        .map(pair=>pair[0]);
    return [...groups.values()].sort((a,b)=>
      (order[a.kind]??3)-(order[b.kind]??3));}
  function museGroupKey(hostId,group){
    return 'muse-group:'+hostId+':'+group.kind+':'+group.label;}
  function museGroupKeys(hostId,chats){
    return museGroups(chats).filter(group=>group.kind||group.label)
      .map(group=>museGroupKey(hostId,group));}
  const museClosed=new Set();
  try{const closed=JSON.parse(localStorage.getItem('tmux-muse-group-closed')||'[]');
    if(Array.isArray(closed))for(const key of closed)
      if(typeof key==='string')museClosed.add(key);}catch{}
  function saveMuseClosed(){
    try{localStorage.setItem('tmux-muse-group-closed',
      JSON.stringify([...museClosed]));}catch{}}
  const harnessHeader = id => harnessOf(id)==='muse' ? 'X-Tmuxweb-Muse'
    : harnessOf(id)==='workbuddy' ? 'X-Tmuxweb-Workbuddy' : 'X-Tmuxweb-Dsh';
  // WorkBuddy tasks keep their own REST shape (/tasks/, not /sessions/).
  const harnessEndpoint = id => workbuddyPane(id)
    ? '/api/workbuddy/tasks/' + encodeURIComponent(id.slice('workbuddy:'.length))
    : '/api/' + harnessOf(id) + '/sessions/'
      + encodeURIComponent(id.slice(id.indexOf(':')+1));
  const dshEndpoint = harnessEndpoint;
  const harnessAttempts = new Map();
  // Unified Chat capabilities (0.130.0): computed once per selection
  // from the session row the server sent; every surface below gates
  // on these fields, never on id prefixes. Missing caps fail closed.
  const CAP_KEYS=['terminal','transcript','translate','share','handoff_source','handoff_target','model_label','model_switch','attachments','files','queue','interrupt','prompt_card','rename','archive'];
  function capsOf(pane){const raw=pane?.capabilities||{};const caps={};for(const k of CAP_KEYS)caps[k]=raw[k]===true;return caps;}
  function selectedCaps(){return state.selectedCaps||capsOf(null);}
  // Attach entry title follows caps.attachments; repaintSelectedHeader
  // re-runs this when a directory refresh flips the selected row's
  // caps (e.g. an account chat whose server row lands after the
  // synthetic blank row), so the tooltip never contradicts the
  // data-cap-attachments visibility.
  function syncAttachTitle(id){
    const button=$('attach');if(!button)return;
    button.title=selectedCaps().attachments?(harnessPane(id)?'添加附件到当前 '+harnessLabel(id)+' 对话':'添加附件（存到 pane 目录下的 upload_files）'):'此对话不支持附件';}
  // Synthetic blank-chat rows carry the provider's full caps template
  // (mirrors the server rows) so the first screen gates identically
  // before the directory refresh swaps in the real row.
  const CAP_TEMPLATES={
    muse:{terminal:false,transcript:true,translate:true,share:true,
      handoff_source:true,handoff_target:true,model_label:true,
      model_switch:false,attachments:true,files:true,queue:true,
      interrupt:true,prompt_card:false,rename:true,archive:true},
    // Account side chats are server-worker routed (no daemon):
    // attachments ride the same uploads/receipts path as virtual
    // sessions, session files have no worker path and stay off.
    // Mirrors the server's _caps_for_row account row.
    museAccount:{terminal:false,transcript:true,translate:true,share:true,
      handoff_source:true,handoff_target:true,model_label:true,
      model_switch:false,attachments:true,files:false,queue:true,
      interrupt:true,prompt_card:false,rename:true,archive:true},
    dsh:{terminal:false,transcript:true,translate:true,share:false,
      handoff_source:false,handoff_target:false,model_label:true,
      model_switch:true,attachments:true,files:false,queue:false,
      interrupt:false,prompt_card:false,rename:true,archive:true},
    // Mirrors plugins/workbuddy CAPABILITIES (stop via /tasks/<id>/stop).
    workbuddy:{terminal:false,transcript:true,translate:true,share:false,
      handoff_source:false,handoff_target:false,model_label:true,
      model_switch:true,attachments:true,files:false,queue:false,
      interrupt:true,prompt_card:false,rename:true,archive:true}};
  // 每 harness 默认界面（设置页存 prefs interface_defaults 的 JSON 字符串）：
  // 新建会话默认沿用、可单次覆盖；这里只缓存一份，打开新建对话框时再读一次，
  // 设置页改完也会发 tmuxweb:interface-defaults 事件过来。不新增轮询。
  let INTERFACE_HARNESSES=['claude','codex','kimi','agy','hermes'];
  // Harnesses with a live mode-switch endpoint; codex/plugin rows only
  // carry a new-session default, no in-session switch.
  const MODE_SWITCH_HARNESSES=['claude','kimi','agy','hermes'];
  const INTERFACE_NAMES={claude:'Claude Code',codex:'Codex',kimi:'Kimi',agy:'Antigravity',hermes:'Hermes'};
  function interfaceModeLabel(provider,mode){
    if(provider==='hermes')return mode==='structured'?'网关发送':'终端发送';
    return mode==='structured'?'结构化':'原生 TUI';}
  let interfaceDefaults={claude:'native',codex:'native',kimi:'native',agy:'native',hermes:'native'};
  function parseInterfaceDefaults(raw){
    const out={};for(const name of INTERFACE_HARNESSES)out[name]='native';
    let data=raw;
    if(typeof raw==='string'&&raw.trim()){try{data=JSON.parse(raw);}catch{return out;}}
    if(data&&typeof data==='object')for(const name of INTERFACE_HARNESSES)
      if(data[name]==='native'||data[name]==='structured')out[name]=data[name];
    return out;}
  function applyInterfaceDefaults(raw){
    interfaceDefaults=parseInterfaceDefaults(raw);
    // 新建对话框开着时只更新「沿用默认（…）」的标注，保留用户已选的单次覆盖
    if($('session-dialog')?.open)syncAgentHint();}
  async function loadInterfaceDefaults(){
    try{const data=await api('/api/prefs');
      if(Array.isArray(data?.harness_catalog)&&data.harness_catalog.length){
        INTERFACE_HARNESSES=data.harness_catalog.map(row=>row.id);
        for(const row of data.harness_catalog)INTERFACE_NAMES[row.id]=row.label||row.id;}
      applyInterfaceDefaults((data&&data.prefs||{}).interface_defaults);}catch{/* 用缓存的默认 */}}
  globalThis.addEventListener?.('tmuxweb:interface-defaults',event=>applyInterfaceDefaults(event.detail));
  // 当前会话的界面模式显示：knownInterfaceModes 是最近一次 GET/POST 确认的模式，
  // pane 数据里的 interface_revision 变了（其他端切换的 mode_changed 广播经既有
  // hosts 轮询带回来）就刷新显示，不另起轮询。
  const knownInterfaceModes=new Map(),paneInterfaceRevisions=new Map();
  function paneInterfaceRevision(pane){
    const rev=pane?.interface_revision??pane?.capabilities?.interface_revision;
    return rev==null?null:rev;}
  function noteInterfaceRevisions(panes){
    for(const pane of panes||[]){
      const rev=paneInterfaceRevision(pane);if(rev==null||!pane.id)continue;
      const prev=paneInterfaceRevisions.get(pane.id);
      paneInterfaceRevisions.set(pane.id,rev);
      if(prev!==undefined&&prev!==rev&&pane.id===state.selected)
        refreshInterfaceModeDisplay(pane.id);}}
  async function refreshInterfaceModeDisplay(id){
    const pane=state.panes.find(p=>p.id===id),provider=pane?.provider;
    if(!MODE_SWITCH_HARNESSES.includes(provider))return;
    try{const info=await api(`/api/panes/${encodeURIComponent(id)}/${provider}-mode`);
      if(state.selected!==id)return;
      if(info&&(info.mode==='native'||info.mode==='structured'))
        knownInterfaceModes.set(id,{provider,mode:info.mode});
      if(info&&info.revision!=null)paneInterfaceRevisions.set(id,info.revision);
    }catch{knownInterfaceModes.delete(id);}
    if(state.selected!==id)return;
    paintPaneHeader(state.panes.find(p=>p.id===id));
    if(!$('model-menu').hidden)showInterfaceMode(true);
    refreshTranscript(id,{force:true,refresh:true});}
  let harnessStream = null, harnessReady = false, harnessOffline = false, directoryRetry;
  // what the open harness chat is doing, as its own event stream reports it
  let harnessState = {running:false, since:null, label:''};
  function consoleHosts(hosts){
    return (hosts || []).map(host=>host.chat_sessions?.length
      ? {...host, panes:[...(host.panes || []).filter(p=>!harnessPane(p.id)),
          ...host.chat_sessions.map(p=>{
            const muse=musePane(p.id)||p.provider==='muse';
            // Fill attribution from the owning Muse row when the
            // session row itself does not carry it yet.
            const museName=muse?(p.muse_name||host.name||'Muse'):p.muse_name;
            return {session:(muse&&p.group_label)||p.provider,command:p.provider,
              target:p.workspace||p.provider,path:'',...p,
              ...(muse?{muse_id:p.muse_id||museIdOf(host),muse_name:museName,
                account_id:p.account_id||museAccountIdOf(host)||undefined,
                mode:p.mode||(isMuseAccountHost(host)?'account':undefined),
                host_id:host.id,host_name:museName,
                target:museName}:{})};
          })]} : host);
  }
  let deltaTimer = null;
  function closeHarnessStream(){
    harnessStream?.close();
    harnessStream=null;
    harnessReady=false;
    harnessOffline=false;
    harnessState={running:false,since:null,label:''};
    clearTimeout(deltaTimer); deltaTimer=null;
  }
  function followHarness(id){
    if(harnessStream || document.hidden || state.selected!==id)return;
    if(musePane(id))refreshMuseApprovals();
    const label=harnessLabel(id);
    $('transcript').classList.add('active');
    $('message-shell').hidden=true;
    $('status-text').textContent='正在连接 '+label+'…';
    const source=new EventSource(harnessEndpoint(id)+'/events');
    harnessStream=source;
    const rows=new Map();
    // Delta text accumulates off-DOM and renders in one batch per
    // 100ms (then one rAF): a token stream must not re-parse the
    // bubble's Markdown per token. The transcript diff then only
    // rebuilds the streaming bubble, never the whole list.
    const pendingDelta=new Map();
    const paint=()=>applyTranscriptUpdate(id,Array.from(rows.values()),state.stick!==false,false);
    const flushDelta=()=>{
      deltaTimer=null;
      if(harnessStream!==source || state.selected!==id || !pendingDelta.size)return;
      for(const [pid,text] of pendingDelta){
        // delta{id} is the prompt id, shared by the user row and
        // its reply: only the assistant row carrying it grows.
        let row=null;
        for(const value of rows.values())
          if(value.messageId===pid && value.role==='assistant'){row=value;break;}
        if(row)row.text=(row.text||'')+text;
        else rows.set('delta:'+pid,{id:'muse-delta-'+pid,messageId:pid,
          role:'assistant',text,streaming:true});
      }
      pendingDelta.clear();
      requestAnimationFrame(()=>{ if(harnessStream===source && state.selected===id)paint(); });
    };
    const normalize=row=>{
      // Rows key by seq: user and assistant rows share the prompt id.
      const key=row.seq!=null ? 'seq'+row.seq : String(row.id ?? '');
      // Muse widget embed tokens never render raw (server strips
      // them too; this covers rows stored before widget support).
      const clean=String(row.text ?? row.content ?? '')
        .replace(/\[\[hatch_widget:[^\]]*\]\]/g,'').trim();
      const text=clean
        + (row.error ? (clean ? '\n\n' : '') + '⚠ ' + row.error : '');
      return [key,{id:harnessOf(id)+'-'+key,messageId:row.id,role:row.role,
        timestamp:row.at ?? row.time ?? row.timestamp,
        text,files:row.files,seq:row.seq,failed:!!row.failed||!!row.error,
        remoteId:row.remote_id||undefined,
        widgets:Array.isArray(row.widgets)?row.widgets:undefined,
        attachments:Array.isArray(row.attachments)?row.attachments:undefined}];
    };
    source.onmessage=event=>{
      if(harnessStream!==source || state.selected!==id)return;
      let frame;
      try { frame=JSON.parse(event.data); } catch { return; }
      if(frame.type==='offline'){
        harnessReady=false; harnessOffline=true;
        $('status-text').textContent=label+' 离线，消息将排队发送';
        syncSendButton(); syncProgress();
        return;
      }
      const showState=()=>{state.waiting=harnessState.running;state.waitingSince=harnessState.running?harnessState.since:null;syncProgress();};
      if(frame.type==='state'){
        harnessState={running:!!frame.running,state:frame.state||'',since:frame.since||(frame.running?(harnessState.running?harnessState.since:Date.now()/1000):null),label:frame.label||''};
        if(musePane(id)){
          harnessOffline=/离线|排队/.test(harnessState.label);
          if(harnessOffline)$('status-text').textContent='Muse '+harnessState.label+'，消息将排队发送';
          if(harnessState.state==='waiting_approval')refreshMuseApprovals();
        }
        showState();return;
      }
      if(frame.type==='delta'){
        const key=String(frame.id ?? '');
        if(!key || typeof frame.text!=='string')return;
        pendingDelta.set(key,(pendingDelta.get(key)||'')+frame.text);
        if(deltaTimer===null)deltaTimer=setTimeout(flushDelta,100);
        return;
      }
      if(frame.type==='snapshot'){rows.clear();pendingDelta.clear();clearTimeout(deltaTimer);deltaTimer=null;}
      for(const row of frame.type==='snapshot' ? (frame.messages||[]) : [frame.message]){
        if(!row)continue;
        const [key,entry]=normalize(row);
        if(entry.messageId!=null)pendingDelta.delete(String(entry.messageId));
        // A final assistant row supersedes its delta placeholder.
        if(frame.type==='message' && entry.role==='assistant'){
          for(const [k,v] of rows)
            if(v.streaming && v.messageId===entry.messageId)rows.delete(k);
        }
        rows.set(key,entry);
      }
      while(rows.size>TRANSCRIPT_PAGE_MAX)rows.delete(rows.keys().next().value);
      harnessReady=true; harnessOffline=false;
      $('status-text').textContent=rows.size?label+' · 实时':label+' · 暂无消息';
      syncSendButton();
      paint();
      showState();
    };
    source.onerror=()=>{
      if(harnessStream!==source)return;
      harnessReady=false;
      $('status-text').textContent=musePane(id)
        ? 'Muse 连接中断，消息将排队发送' : label+' 连接中断，正在重连…';
      syncSendButton();
    };
  }
  function randomId(){
    const bytes=crypto.getRandomValues(new Uint8Array(16));
    bytes[6]=(bytes[6]&15)|64;bytes[8]=(bytes[8]&63)|128;
    const hex=Array.from(bytes,n=>n.toString(16).padStart(2,'0')).join('');
    return [hex.slice(0,8),hex.slice(8,12),hex.slice(12,16),hex.slice(16,20),hex.slice(20)].join('-');
  }
  async function postHarnessRaw(id,text,requestId,receipts){
    const res=await api(harnessEndpoint(id)+'/messages',{method:'POST',
      headers:{'Content-Type':'application/json',[harnessHeader(id)]:'chat'},
      body:JSON.stringify({id:requestId,text,...(receipts.length?{receipts}:{})})});
    if((dshPane(id)||workbuddyPane(id)) && res.accepted!==true)throw Error();
    return res;
  }
  // Muse queues offline prompts server-side (the POST answers
  // {queued:true}); the uuid keeps a retry from duplicating.
  const postHarness = postHarnessRaw;
  async function sendHarness(id,text,draft=text){
    let attempt=harnessAttempts.get(id);
    const files=composerFiles?.snapshot() || [];
    if(files.length && !capsOf(state.panes.find(x=>x.id===id)).attachments){setSendState('此对话不支持附件','bad');return;}
    if(musePane(id) && files.length>8){setSendState('每条消息最多 8 个附件，请移除多余附件','bad');return;}
    if((!harnessReady && !musePane(id)) || attempt?.busy || files.some(f=>!f.receipt || f.pane!==id) || (!text.trim() && !files.length))return;
    const receipts=files.map(f=>f.receipt);
    const signature=JSON.stringify(receipts);
    if(text.length>16000){setSendState('消息超过 16000 字，请分开发送','bad');return;}
    if(!attempt || attempt.text!==text || attempt.signature!==signature){
      attempt={id:randomId(),text,signature};
      harnessAttempts.set(id,attempt);
    }
    attempt.busy=true;
    syncSendButton();setSendState('发送中…');
    try{
      const res=await postHarness(id,text,attempt.id,receipts);
      if(state.drafts.get(id)===draft)state.drafts.delete(id);
      if(state.selected===id){
        if(input.value===draft){input.value='';input.style.height='auto';}
        if(files.length)composerFiles.consume(files);
        if(res.queued)setSendState('已排队，Muse 上线后自动发送','ok');
        else if(res.command)setSendState(res.note || ('/'+res.command+(res.ok?' 已执行':' 未成功')),res.ok?'ok':'bad');
        else setSendState(harnessLabel(id)+' 已接收','ok');
      }
      harnessAttempts.delete(id);
      if(state.selected===id&&selectedCaps().queue)loadQueue();
      return true;
    }catch(error){
      if(state.selected===id){
        if(error.status===409 && files.length){
          composerFiles.invalidate(files);
          setSendState('文件引用已失效，点附件重新上传','bad');
        }else setSendState('尚未确认，已保留草稿，请核对后重试','bad');
      }
    }finally{
      attempt.busy=false;
      if(state.selected===id)syncSendButton();
    }
  }
  function mountComposerFiles(){
    if(!window.TmuxFiles)return;
    composerFiles=window.TmuxFiles.mount({
      strip:$('uploads'),button:$('attach'),picker:$('upload-input'),drop:document.querySelector('.composer'),
      pane:()=>state.selected||'',path:()=>panePathOf(state.selected||''),
      // harness 原生附件（dsh / Muse 同一分片协议）：PUT
      // /api/<provider>/sessions/<sid>/uploads/<token>?name&offset&total，
      // 完成回 {receipt}，发送时 receipts 透传（postHarnessRaw）。
      // Muse 单文件上限 32MiB，超限在上传前拦下（push 的 catch 会
      // 把这条标成失败并提示）；入口显隐由 caps.attachments 门控。
      // Muse fail-closed：caps.attachments 为假（旧 daemon）时
      // 粘贴/拖拽也不发起上传；dsh 保持原有行为。
      nativeUpload:pane=>harnessPane(pane)
        && !(musePane(pane) && !capsOf(state.panes.find(x=>x.id===pane)).attachments)?item=>{
        if(musePane(pane) && (item.file?.size ?? item.size)>32*1024*1024)
          throw Error('单个附件不能超过 32 MiB');
        item.token ||= randomId();
        return {headers:{[harnessHeader(pane)]:'chat'},chunkUrl:(offset,total)=>
          harnessEndpoint(pane)+'/uploads/'+item.token+'?'+new URLSearchParams({name:item.name,offset,total})};
      }:null,
      onError:message=>showError(message),
      onBusy:busy=>{
        if(!harnessPane(state.selected))$('send').disabled=!state.selected||busy;
        syncSendButton();
      },
    });
  }
  function attachmentsPrompt(){return composerFiles?composerFiles.prompt():'';}
  function attachmentsPending(){return composerFiles?composerFiles.pending():false;}
  function clearAttachments(){if(composerFiles)composerFiles.clear();}
  function takeAttachments(){return composerFiles?composerFiles.take():[];}
  function restoreAttachments(list){if(composerFiles)composerFiles.restore(list);}
  function discardAttachments(list){if(composerFiles)composerFiles.discard(list);}
  function syncAttachments(){if(composerFiles)composerFiles.syncButton();}
  function showError(msg){if(msg)hideLoadCard();const el=$('error');el.textContent=msg;el.style.display=msg?'block':'none';}
  function isMobile(){return matchMedia('(max-width:760px)').matches;}
  // 触屏设备（含 iPad 这种宽度 > 760 的）一律不自动聚焦输入框：一进聊天就弹键盘很讨厌
  function isTouch(){return matchMedia('(pointer:coarse)').matches
      ||(matchMedia('(hover:none)').matches&&navigator.maxTouchPoints>0);}
  function canAutoFocusComposer(){return !isMobile()&&!isTouch();}
  // A closing drawer can still cover both the menu and the composer while
  // WebKit animates its transform. Release pointer and focus targets immediately.
  function syncDrawerInteraction(){
    const drawer=$('sidebar'), mobile=isMobile();
    const open=drawer.classList.contains('open');
    drawer.inert=mobile&&!open;
    for(const id of ['menu','chat-corner-menu']){
      if(mobile)$(id).setAttribute('aria-expanded',String(open));
      else $(id).removeAttribute('aria-expanded');
    }
  }
  function setDrawerOpen(open){
    $('sidebar').classList.toggle('open',open);
    syncDrawerInteraction();
  }
  function openSidebar(){
    if(isMobile()){
      restoreChatNavigation();
      if(keyboardWanted())document.activeElement.blur();
      if(document.querySelector('.app').classList.contains('mobile-composing'))setComposing(false);
      setDrawerOpen(true);
    }else{
      document.querySelector('.app').classList.remove('sidebar-collapsed');
      localStorage.setItem('tmux-sidebar-collapsed','0');
    }
  }
  function closeSidebar(){
    if(!$('project-editor').hidden)closeProjectEditor(false);
    window.TmuxPanePreview?.hide();
    if(isMobile()){setDrawerOpen(false);}else{document.querySelector('.app').classList.add('sidebar-collapsed');localStorage.setItem('tmux-sidebar-collapsed','1');}}
  // Terminal sizing. A soft keyboard firing visualViewport/resize/ResizeObserver for ~250ms used to refit and
  // repaint six times, each fit sending a new rows/cols to the PTY (tmux then redraws the whole screen).
  // Now: fit once now (so the box lifts with the keyboard), once when it settles, and only notify the PTY
  // when cols/rows actually changed.
  let termSizeTimer=null,termSizeSent='';
  function notifyTermSize(){
    clearTimeout(termSizeTimer);
    termSizeTimer=setTimeout(()=>{
      if(state.mode!=='terminal'||!state.xterm||state.termWs?.readyState!==WebSocket.OPEN)return;
      const xterm=state.xterm,signature=`${xterm.cols}x${xterm.rows}`;
      if(signature===termSizeSent)return;
      termSizeSent=signature;
      state.termWs.send(JSON.stringify({type:'resize',cols:xterm.cols,rows:xterm.rows}));
      // the repaint lands at the final size: show its last rows
      setTimeout(()=>{try{xterm.scrollToBottom();}catch{};try{xterm.refresh(0,Math.max(0,xterm.rows-1));}catch{}},120);
    },250);
  }
  function fitTerminalNow(){
    if(state.mode!=='terminal'||!state.fit||!state.xterm||document.hidden)return;
    const xterm=state.xterm,cols=xterm.cols,rows=xterm.rows;
    const viewport=xterm.element?.querySelector('.xterm-viewport');
    const atBottom=!viewport||viewport.scrollTop+viewport.clientHeight>=viewport.scrollHeight-8,scrollTop=viewport?viewport.scrollTop:0;
    try{state.fit.fit();}catch{return;}
    // Repaint every row on each settle fit. The grid often keeps its cols/rows while the
    // canvas was resized under it (keyboard animations move the box by fractions of a cell),
    // and then only the rows tmux happened to redraw came back -- on a phone that looked like
    // "only the last line survived". This runs a handful of times per transition, not per frame.
    try{xterm.refresh(0,Math.max(0,xterm.rows-1));}catch{}
    if(xterm.cols===cols&&xterm.rows===rows){notifyTermSize();return;}
    if(!atBottom&&viewport)viewport.scrollTop=scrollTop;else if(viewport)viewport.scrollTop=viewport.scrollHeight;
    // Tell the PTY once, after the size settles. Sending every intermediate size made tmux paint
    // at e.g. 28 rows while the box was still animating, so the rows of the final repaint were
    // written into an xterm that had already scrolled them away -- the phone then showed a screen
    // that started eleven lines late with a black hole below.
    notifyTermSize();
  }
  function scheduleTerminalFit(){if(state.mode!=='terminal'||!state.fit||!state.xterm)return;state.viewportFitTimers.forEach(clearTimeout);state.viewportFitTimers=[0,300].map(delay=>setTimeout(()=>requestAnimationFrame(fitTerminalNow),delay));}
  function syncVisualViewport(){
    const style=document.documentElement.style, viewport=window.visualViewport;
    const focused=document.activeElement;
    // iOS can report the last keyboard height (or zero) on standalone launch and restore.
    // CSS sizes the page until an editor actually needs the keyboard's visible rectangle.
    const editing=focused?.matches('textarea, input:not([type]), input:is([type=text],[type=search],[type=password],[type=email],[type=url],[type=tel],[type=number])') || focused?.isContentEditable;
    if(!isMobile() || !editing || !viewport || viewport.scale!==1 || !(viewport.height>0)){
      style.removeProperty('--visual-height');
      style.removeProperty('--visual-top');
      return;
    }
    style.setProperty('--visual-height',Math.round(viewport.height)+'px');
    style.setProperty('--visual-top',Math.max(0,Math.round(viewport.offsetTop))+'px');
  }
  document.addEventListener('focusin',syncVisualViewport);
  document.addEventListener('focusout',()=>requestAnimationFrame(syncVisualViewport));
  window.addEventListener('pageshow',syncVisualViewport);
  function handleVisualViewportChange(){syncVisualViewport();scheduleTerminalFit();}
  // The composer and the terminal's input row both want the keyboard-open layout;
  // decide from the focused element so one field's blur cannot cancel the other.
  // The keyboard's final height can arrive well after blur (iOS reports it late), so re-apply the
  // layout a few times; the fit itself is a no-op unless cols/rows really changed.
  function settleViewport(){syncVisualViewport();fitCapture();scheduleTerminalFit();
    [140,400,800].forEach(delay=>setTimeout(()=>{syncVisualViewport();fitCapture();scheduleTerminalFit();},delay));}
  function keyboardWanted(){return document.activeElement===input || document.activeElement===$('terminal-input');}
  function setComposing(active) {
    if (!isMobile()) return;
    if (active && document.activeElement === input && state.mode === 'chat') {
      $('main').closest('.app').classList.add('mobile-chat-compact');
    }
    const follow = state.mode === 'chat' && state.stick && atBottom();
    document.querySelector('.app').classList.toggle('mobile-composing',active);
    settleViewport();
    if (follow) scroll.scrollTop = scroll.scrollHeight;
    if (!active) return;
    const editor = document.activeElement;
    setTimeout(() => {
      if (editor === document.activeElement && keyboardWanted()) {
        editor.scrollIntoView({block:'nearest',inline:'nearest'});
      }
    },60);
  }
  function toast(message,ms=2600){const el=$('toast');if(!el)return;state.versionToast.visible=false;el.classList.remove('has-action');el.textContent=message;el.hidden=false;
    requestAnimationFrame(()=>el.classList.add('show'));clearTimeout(toast.timer);
    toast.timer=setTimeout(()=>{el.classList.remove('show');toast.timer=setTimeout(()=>{el.hidden=true;},200);},ms);}
  // ---- 版本轮询（借 Open WebUI：svelte.config.js pollInterval:60000 + src/routes/+layout.svelte:111——
  // 服务端发版后，旧客户端自己发现并提示刷新。TmuxWeb 不学它静默强制刷新：用户可能正在输入或看输出，
  // 整页刷新会丢草稿与滚动位置，所以只弹 toast，给刷新按钮；点“稍后”后同一版本不再打扰。
  // 节奏复用现有的 20s 一轮 loadPanes：每 3 轮查一次版本 ≈ 60s，与 Open WebUI 的 60s 轮询同频，
  // 不另起定时器；切到后台标签时 loadPanes 本来就跳过，版本检查也跟着停。
  const VERSION_CHECK_EVERY_ROUNDS=3;
  function serverVersionBaseline(){
    const meta=document.querySelector('meta[name="server-version"]');
    const value=meta?String(meta.content||'').trim():'';
    return value&&!value.startsWith('__')?value:'';
  }
  function shouldCheckVersion(round,every){return round>0&&round%every===0;}
  function shouldShowVersionToast(baseline,fetched,shownFor,dismissedFor,visible){
    if(!baseline||!fetched||baseline===fetched)return false;
    if(dismissedFor===fetched)return false;
    if(shownFor===fetched&&visible)return false;
    return true;
  }
  function showVersionToast(version){
    const el=$('toast');if(!el)return;
    clearTimeout(toast.timer); // 别让一条普通 toast 的隐藏定时器半路收走这个常驻提示
    state.versionToast.shownFor=version;state.versionToast.visible=true;
    el.classList.add('has-action');
    el.textContent='';
    const label=document.createElement('span');
    label.textContent='有新版本';
    const refresh=document.createElement('button');
    refresh.type='button';refresh.textContent='刷新';
    refresh.onclick=()=>{location.reload();};
    const later=document.createElement('button');
    later.type='button';later.textContent='稍后';later.classList.add('ghost');
    later.onclick=()=>{state.versionToast.dismissedFor=version;state.versionToast.visible=false;el.classList.remove('show');toast.timer=setTimeout(()=>{el.hidden=true;},200);};
    el.append(label,refresh,later);
    el.hidden=false;
    requestAnimationFrame(()=>el.classList.add('show'));
  }
  async function checkServerVersion(){
    // 不走 api()：它在 401 时会直接跳登录页、非 200 时抛错；版本检查必须在旧服务端
    // （404，无此端点）、会话过期（401）、网络失败时都静默跳过，下轮再查。
    try{
      const response=await fetch('/api/version',{headers:{'Cache-Control':'no-cache'}});
      if(!response.ok)return;
      const data=await response.json();
      const fetched=typeof data?.version==='string'?data.version.trim():'';
      if(!fetched)return;
      if(!state.serverVersion){state.serverVersion=fetched;return;} // 页面没带基线：认领当前版，不提示
      if(!shouldShowVersionToast(state.serverVersion,fetched,state.versionToast.shownFor,state.versionToast.dismissedFor,state.versionToast.visible))return;
      showVersionToast(fetched);
    }catch{/* 网络失败或响应不是 JSON：静默跳过，下轮再查 */}
  }
  // ---- 网络状态灯：绿=通畅，黄=吃力，红=不通
  const netWatch={samples:[],offline:false};
  function netSample(ms,ok){
    netWatch.samples.push({ms:Math.round(ms),ok});
    if(netWatch.samples.length>8)netWatch.samples.shift();
    paintNetDot();
  }
  function netStateOf(){
    if(typeof navigator!=='undefined'&&navigator.onLine===false)return 'down';
    const recent=netWatch.samples.slice(-6);
    if(!recent.length)return 'ok';
    if(recent.some(item=>!item.ok))return 'down';
    // 红只留给"真的不通"（请求失败 / 离线）；慢就是黄
    const average=recent.reduce((sum,item)=>sum+item.ms,0)/recent.length;
    return average>800?'busy':'ok';
  }
  function paintNetDot(){
    const dot=$('net-dot');if(!dot)return;
    const state=netStateOf();
    const recent=netWatch.samples.slice(-6);
    const average=recent.length?Math.round(recent.reduce((sum,item)=>sum+item.ms,0)/recent.length):0;
    const label=state==='ok'?'网络：通畅':state==='busy'?'网络：吃力':'网络：不通';
    dot.className='net-dot'+(state==='ok'?'':' '+state);
    const text=average?`${label}（最近 ${average}ms）`:label;
    dot.title=text;dot.setAttribute('aria-label',text);
  }
  // 给测试用（函数都在闭包里）
  window.TmuxNet={sample:netSample,state:netStateOf,paint:paintNetDot};
  window.addEventListener('offline',()=>{netWatch.offline=true;paintNetDot();});
  window.addEventListener('online',()=>{netWatch.offline=false;netWatch.samples=[];paintNetDot();});

  // ---- 远端加载卡：pane 在子节点/慢链路上时，别让人对着空白等
  // 远端加载的状态就显示在 idle / thinking 那一行：加载时状态本身没有意义，
  // 再弹一张卡片反而把界面切开。这里只维护数据，画由 syncProgress() 统一负责。
  const loadCard={shownAt:0,bytes:0,total:0,started:0,kind:'',label:'',tick:null,timer:null};
  function formatBytes(n){if(!n)return '0 B';if(n<1024)return `${n} B`;if(n<1024*1024)return `${(n/1024).toFixed(1)} KB`;return `${(n/1024/1024).toFixed(1)} MB`;}
  function paneLoadLabel(id){const found=state.panes.find(p=>p.id===id);if(!found)return id;const host=state.hosts.find(h=>h.id===(found.host_id||''))||{};const name=host.prefix?`${host.prefix}#${found.number}`:(found.number!=null?`#${found.number}`:id);return `${name} · ${host.name||host.id||''}`.trim();}
  function loadingActive(){return !!loadCard.shownAt;}
  function loadingLabel(){return loadCard.kind==='fed'?'子节点加载中':loadCard.kind==='remote'?'远端加载中':'加载中';}
  function loadingDetail(){const elapsed=(performance.now()-loadCard.started)/1000;
    const percent=loadCard.total>0?Math.min(100,Math.round(loadCard.bytes/loadCard.total*100)):null;
    const parts=[`${elapsed.toFixed(1)}s`];
    if(percent!=null)parts.push(`${percent}%`);
    if(loadCard.bytes)parts.push(formatBytes(loadCard.bytes)+(loadCard.total>0?` / ${formatBytes(loadCard.total)}`:''));
    const speed=elapsed>0.35?loadCard.bytes/elapsed:0;
    if(speed)parts.push(`${formatBytes(Math.round(speed))}/s`);
    return parts.join(' · ');}
  function showLoadCard(id){
    loadCard.shownAt=Date.now();loadCard.started=performance.now();loadCard.bytes=0;loadCard.total=0;
    loadCard.label=paneLoadLabel(id);
    const found=state.panes.find(p=>p.id===id)||{};
    const host=state.hosts.find(h=>h.id===(found.host_id||''))||{};
    loadCard.kind=host.kind||'';
    syncProgress();
    clearInterval(loadCard.tick);loadCard.tick=setInterval(syncProgress,200);
    clearTimeout(loadCard.timer);loadCard.timer=setTimeout(()=>{if(loadCard.shownAt&&Date.now()-loadCard.shownAt>45000)hideLoadCard();},48000);
  }
  function updateLoadCard(info){loadCard.bytes=info.received||0;loadCard.total=info.total||0;syncProgress();}
  // 给测试用的钩子（页面里的函数都在闭包里，外面看不到）
  window.TmuxLoadCard={show:showLoadCard,hide:hideLoadCard,update:updateLoadCard};
  // 顶栏按钮排真溢出时才加 .scrolls（画左侧分界阴影）：否则"能滑"和"就是这排"看不出区别
  function syncTopActionsScroll(){
    const acts=document.querySelector('.top-actions');if(!acts)return;
    acts.classList.toggle('scrolls',acts.scrollWidth>acts.clientWidth+1);
  }
  (function watchTopActions(){
    const acts=document.querySelector('.top-actions');if(!acts)return;
    acts.addEventListener('scroll',syncTopActionsScroll,{passive:true});
    window.addEventListener('resize',syncTopActionsScroll);
    syncTopActionsScroll();
    if(window.ResizeObserver)new ResizeObserver(syncTopActionsScroll).observe(acts);
    setTimeout(syncTopActionsScroll,600);
  })();
  // Layout presets only rearrange the authenticated console's existing actions.
  (function setupConsoleLayout(){
    const actions=document.querySelector('.top-actions');
    if(window.TmuxShare||!actions)return;
    const root=document.documentElement;
    const search=$('chat-search-button'),fullscreen=$('fullscreen');
    const primary=[search,fullscreen].filter(Boolean).map(button=>{
      const anchor=document.createComment('classic toolbar slot');
      button.before(anchor);
      return {button,anchor};
    });
    const more=document.createElement('button');
    const sheet=document.createElement('dialog');
    if(typeof sheet.showModal==='function'){
      more.type='button';more.id='layout-more';more.className='icon-btn';
      more.setAttribute('aria-label','更多操作');more.setAttribute('aria-haspopup','dialog');
      more.setAttribute('aria-controls','layout-actions');more.setAttribute('aria-expanded','false');
      more.innerHTML='<svg class="ico" viewBox="0 0 24 24" fill="currentColor" stroke="none" aria-hidden="true"><circle cx="5" cy="12" r="1.6"/><circle cx="12" cy="12" r="1.6"/><circle cx="19" cy="12" r="1.6"/></svg>';
      actions.append(more);
      sheet.id='layout-actions';sheet.setAttribute('aria-labelledby','layout-actions-title');
      sheet.innerHTML='<header><h2 id="layout-actions-title">会话操作</h2><button type="button" autofocus>完成</button></header><div class="layout-action-list"></div>';
      const list=sheet.querySelector('.layout-action-list');
      const items=[
        ['chat-search-button','对话内搜索'],['share-button','分享'],['handoff-open','交接到其他会话'],['fav-toggle','收藏到主页'],
        ['grid-add','加到多窗口'],['agents-button','协作记录'],['fullscreen','全屏'],
        ['tabs-toggle','切换分页栏'],['route-switch','下载线路'],['pane-close','关闭此窗格']
      ];
      const canUse=()=>root.dataset.consoleLayout==='compact';
      more.addEventListener('click',()=>{
        if(sheet.open||!canUse())return;
        list.replaceChildren();
        for(const [id,label] of items){
          const original=$(id);
          if(!original||original.hidden||getComputedStyle(original).display==='none')continue;
          const row=document.createElement('button');row.type='button';
          row.textContent=id==='route-switch'&&original.textContent.trim()
            ? label+' · '+original.textContent.trim()
            : /^(tabs-toggle|fullscreen)$/.test(id) ? original.getAttribute('aria-label')||original.title||label : label;
          row.disabled=original.disabled;
          if(original.hasAttribute('aria-pressed'))row.setAttribute('aria-pressed',original.getAttribute('aria-pressed'));
          row.addEventListener('click',()=>{
            if(!canUse()||original.hidden||original.disabled||getComputedStyle(original).display==='none')return;
            sheet.close();
            original.click(); // Preserve the current user gesture, including fullscreen.
          });
          list.append(row);
        }
        sheet.showModal();
        more.setAttribute('aria-expanded','true');
      });
      sheet.querySelector('header button').addEventListener('click',()=>sheet.close());
      sheet.addEventListener('click',event=>{
        if(event.target!==sheet)return;
        const box=sheet.getBoundingClientRect();
        if(event.clientX<box.left||event.clientX>box.right||event.clientY<box.top||event.clientY>box.bottom)sheet.close();
      });
      sheet.addEventListener('close',()=>more.setAttribute('aria-expanded','false'));
      sheet.addEventListener('keydown',event=>{if(event.key==='Escape')event.stopPropagation();});
      document.body.append(sheet);
      root.setAttribute('data-layout-tools','');
    }
    let last;
    function update(){
      const current=root.dataset.consoleLayout;
      if(current===last)return;
      if(sheet.open)sheet.close();
      if(current==='workbench'&&last!=='workbench')actions.prepend(...primary.map(({button})=>button));
      else if(last==='workbench'){
        for(const {button,anchor} of primary)anchor.after(button);
      }
      last=current;
      syncTopActionsScroll();
    }
    update();
    document.addEventListener('tmuxweb:layout',update);
  })();
  // "本轮"的边界 = 最后一条用户消息。授权用 turn 作用域时靠它判断过期。
  window.TmuxTurn={key:()=>{const list=state.transcriptMessages||[];for(let i=list.length-1;i>=0;i--){const m=list[i];if(m&&(m.role==='user'||m.kind==='user'))return String(m.id||m.uuid||'');}return '';}};
  function hideLoadCard(){if(!loadCard.shownAt)return;loadCard.shownAt=0;loadCard.kind='';loadCard.label='';
    clearInterval(loadCard.tick);clearTimeout(loadCard.timer);syncProgress();}

  // 带进度的 JSON 请求：读流、算百分比和速度。拿不到 body 就退回普通 api()。
  async function apiProgress(url,onProgress,signal){
    const started=performance.now();
    const response=await fetch(url,{credentials:'same-origin',signal});
    if(response.status===401){location='/login';throw new Error('登录已失效');}
    if(!response.ok){let detail=`HTTP ${response.status}`;try{detail=(await response.json()).detail||detail;}catch{}throw Object.assign(new Error(detail),{status:response.status});}
    const total=Number(response.headers.get('content-length')||0);
    if(!response.body||typeof response.body.getReader!=='function'){
      const text=await response.text();onProgress&&onProgress({received:text.length,total:total||text.length,elapsed:(performance.now()-started)/1000});
      return JSON.parse(text);
    }
    const reader=response.body.getReader();const chunks=[];let received=0;
    for(;;){const {done,value}=await reader.read();if(done)break;
      chunks.push(value);received+=value.length;
      onProgress&&onProgress({received,total,elapsed:(performance.now()-started)/1000});}
    const text=await new Blob(chunks).text();
    return JSON.parse(text);
  }

  async function api(url,opts={}){
    const started=performance.now();
    let response;
    try{
      const early=!opts.method&&window.TmuxEarly?.(url);
      response=early&&await early.catch(()=>null);
      if(!response||opts.signal?.aborted)response=await fetch(url,opts);
    }catch(error){if(!opts.signal?.aborted)netSample(performance.now()-started,false);throw error;}
    netSample(performance.now()-started,response.ok||response.status===304);
    const r=response;if(r.status===401){location='/login';throw Object.assign(new Error('登录已失效'),{status:401});}if(!r.ok){let d={};try{d=await r.json()}catch{}const detail=Array.isArray(d.detail)?d.detail.map(item=>item?.msg||JSON.stringify(item)).join('；'):d.detail;throw Object.assign(new Error(detail||`HTTP ${r.status}`),{status:r.status});}return r.json();}
  async function refreshHost(hostId,button){
    if(!hostId)return;
    if(button)button.classList.add('busy');
    try{
      const d=await api(`/api/hosts?refresh=1&host=${encodeURIComponent(hostId)}`,{cache:'no-store'});
      applyHosts(d);
      const host=(d.hosts||[]).find(item=>item.id===hostId);
      if(host&&host.error)showError(`${host.name||hostId}: ${host.error}`);else showError('');
    }catch(e){showError(e.message);}
    finally{if(button)button.classList.remove('busy');}
  }
  async function refreshMuseAccount(accountId,button){
    if(!accountId||button?.classList.contains('busy'))return;
    if(button)button.classList.add('busy');
    try{
      const r=await api(`/api/muse/accounts/${encodeURIComponent(accountId)}/sync?history=0`,{method:'POST'});
      await loadPanes(true);
      showError(r.created?`已刷新，新增 ${r.created} 个对话`:'');
    }catch(e){showError('刷新失败：'+e.message);}
    finally{if(button)button.classList.remove('busy');}
  }
  // 冷启动先把「上次看到的服务器树」画出来：从 /hosts 返回时不再白屏等一轮 SSH 探测
  function flattenHostPanes(hosts) {
    return hosts.flatMap(host=>{
      const panes=(host.panes||[]).map(p=>({...p,host_id:p.host_id||host.id,host_name:p.host_name||host.name||host.id}));
      for(const id of new Set([state.wantedPane,state.selected])){
        if(id && host.dsh_drafts?.includes(id)){
          // a chat with no message yet: listed only while it is the one being opened
          const made=host.dsh_new?.find(row=>row.id===id);
          panes.push({id,host_id:host.id,host_name:host.name,title:'新对话',session:'dsh',command:'dsh',provider:'dsh',
            ...(made?{workspace_id:made.workspace_id,managed:true}:{}),capabilities:{...CAP_TEMPLATES.dsh}});
        }
      }
      return panes;
    });
  }
  let directoryRead = 'loading', directoryRequest = 0, directoryPending;
  let landingRecentKey = '';
  function paintChatLanding() {
    if (state.selected) return;
    $('main').setAttribute('data-chat-empty','');
    const hasPanes = state.panes.length > 0;
    const incomplete = state.hosts.some(h => h.stale || h.error || h.status === 'offline' ||
      h.listing_state === 'unavailable' || h.listing_state === 'cached');
    const local = state.hosts.find(h => h.id === 'localhost' && !h.stale && !h.error &&
      h.status !== 'offline' && !['unavailable','cached'].includes(h.listing_state));
    const wanted = state.wantedPane;
    let title,detail;
    if (wanted) {
      title = '等待窗口 ' + wanted;
      detail = '主机目录中出现这个窗口后，将自动打开对话。';
    } else if (hasPanes) {
      title = '选择一个 tmux 会话';
      detail = directoryRead === 'ready' && !incomplete ? '按名称、主机或编号找到对话。' : '可以从已保存的目录打开对话。';
    } else if (directoryRead === 'loading' || directoryRead === 'cache') {
      title = '正在读取会话';
      detail = '正在连接主机目录…';
    } else if (directoryRead === 'error' || incomplete || !local) {
      title = '暂时无法取得完整目录';
      detail = '可以重新读取主机上的会话。';
    } else {
      title = '还没有会话';
      detail = '在本机创建第一个 tmux 会话。';
    }
    if (window.TmuxShare?.landing) [title,detail] = window.TmuxShare.landing(title,detail);   // a visitor's words for the same states
    const set = (id,text) => { if ($(id).textContent !== text) $(id).textContent = text; };
    set('landing-title',title);
    set('landing-detail',detail);
    $('workspace-empty-jump').hidden = !hasPanes;
    $('landing-create').hidden = !!wanted || hasPanes || directoryRead !== 'ready' || !local;
    $('landing-retry').hidden = directoryRead === 'loading' || directoryRead === 'cache' ||
      !(wanted || directoryRead === 'error' || incomplete || !hasPanes && !local);
    const links = $('landing-recent');
    const recent = [];
    if (hasPanes && !wanted) {
      const ids = window.TmuxRecents?.recentIds?.() || [];
      if (ids.length) {
        const byId = new Map(state.panes.map(p => [p.id,p]));
        for (const id of ids) {
          const pane = byId.get(id);
          if (pane) recent.push([id,paneDisplayName(pane) || pane.window_name || id,paneLabel(pane)]);
          if (recent.length === 3) break;
        }
      }
    }
    const key = JSON.stringify(recent);
    if (key === landingRecentKey) return;
    landingRecentKey = key;
    links.hidden = !recent.length;
    const buttons = recent.map(([id,name,number]) => {
      const link = document.createElement('a');
      link.href = '/?pane=' + encodeURIComponent(id);
      link.dataset.landingPane = id;
      const tag = document.createElement('small');
      tag.textContent = number;
      const label = document.createElement('span');
      label.textContent = name;
      link.title = name;
      link.append(tag,label);
      return link;
    });
    const previous = links.contains(document.activeElement) && document.activeElement.dataset.landingPane;
    links.replaceChildren(...buttons);
    if (previous) (buttons.find(b => b.dataset.landingPane === previous) || $('workspace-empty-jump')).focus({preventScroll:true});
  }
  $('landing-create').onclick = () => openSessionDialog('localhost','');
  $('landing-retry').onclick = () => loadPanes(true);
  $('landing-recent').onclick = event => {
    const link = event.target.closest('a[data-landing-pane]');
    if (!link || event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    if (state.panes.some(p => p.id === link.dataset.landingPane)) selectPane(link.dataset.landingPane);
  };
  function paintCachedHosts(){
    if(!window.TmuxPaneCache)return false;
    const cached=TmuxPaneCache.readHosts(6*3600*1000);
    if(!cached)return false;
    state.hosts=consoleHosts(cached.hosts);
    state.panes=flattenHostPanes(state.hosts);
    if(window.TmuxRecents)TmuxRecents.setHosts(state.hosts);
    window.TmuxSidebar.setHosts(state.hosts);
    renderList();
    state.staleSnapshot=true;
    directoryRead='cache';
    paintChatLanding();
    // 顺手把上次看的 pane 也选上：聊天气泡同样先从本地缓存画出来，
    // 不用等 /api/hosts（SSH 探测慢的时候那几秒就是"全量刷新"的观感）
    applyWantedPane();
    return true;
  }

  // 副标题只拼"真的有值"的字段。以前直接拼 p.target/p.command，缓存里少字段（或
  // 子节点/新建 pane 来不及带全）就会在顶栏印出 "undefined · undefined · /path"。
  function paneHeaderParts(p){
    const parts=[];
    const push=value=>{const text=(value==null?'':String(value)).trim();if(text&&!parts.includes(text))parts.push(text);};
    push(p&&p.target);
    push(p&&p.command);
    // 界面模式（原生 TUI/结构化，Hermes 为终端/网关发送）：pane 自带优先，
    // 否则用最近一次 GET/POST 确认的值；revision 变化时会刷新这一行。
    const known=p&&knownInterfaceModes.get(p.id);
    const mode=(p&&(p.interface_mode==='native'||p.interface_mode==='structured'))
      ?p.interface_mode:(known&&known.provider===p.provider?known.mode:'');
    if(mode&&INTERFACE_HARNESSES.includes(p.provider))
      push(interfaceModeLabel(p.provider,mode));
    push(p&&p.path);
    if(!parts.length)push(p&&p.session);
    return parts;
  }
  function paintPaneHeader(p){
    const sub=$('selected-sub');if(!sub)return;
    sub.textContent=paneHeaderParts(p).join(' · ')||'（缺少窗格信息）';
  }
  function applyHosts(d){directoryRead='ready';state.hosts=consoleHosts([...(d.hosts||[]), ...(d.chat_hosts||[])]);if(window.TmuxRecents)TmuxRecents.setHosts(state.hosts);state.panes=flattenHostPanes(state.hosts);noteInterfaceRevisions(state.panes);window.TmuxSidebar.setHosts(state.hosts);renderHostList();syncFilesEntry();applyWantedPane();paintChatLanding();repaintSelectedHeader();loadFavorites();refreshPaneStates();}

  /** hosts 刷新后把已选中 pane 的顶栏对齐真数据（缓存先画过头时不会一直停在旧值）。 */
  function repaintSelectedHeader(){
    renderWorkspaceTabs();
    if(!state.selected){return;}
    // 顶栏标题也要跟着真数据走：缓存先画时还没有 custom_name（用户起的名字）
    if(typeof paintChatTitle==='function')paintChatTitle();
    const live=state.panes.find(p=>p.id===state.selected);
    if(!live){return;}
    paintPaneHeader(live);
    const wasTranslatable=selectedCaps().translate;
    state.selectedCaps=capsOf(live);
    // Cached hosts deliberately omit capabilities. A pending frame will
    // pick up live permissions itself, without losing its scroll callback.
    if(wasTranslatable!==state.selectedCaps.translate && state.mode==='chat' &&
       state.transcriptMessages.length && !transcriptRenderPending){
      scheduleTranscriptRender(state.selected,state.transcriptMessages);
    }
    for(const key of CAP_KEYS)
      $('main').toggleAttribute('data-cap-'+key.replaceAll('_','-'),state.selectedCaps[key]);
    syncAttachTitle(state.selected);
    // A restored tab can be selected before its directory row and permissions arrive.
    if($('model-toggle').disabled===state.selectedCaps.model_switch ||
       $('model-pick-wrap').hidden===state.selectedCaps.model_label){
      resetPaneModels(state.selected);
    }
    if(!state.selectedCaps.model_switch&&state.selectedCaps.model_label){
      const m=live.model,label=[m?.provider,m?.model,m?.effort].filter(Boolean).join(' · ')||live.provider||'模型';
      if($('model-current').textContent!==label)resetPaneModels(state.selected);
      else $('model-pick-wrap').hidden=false;
    }
    $('handoff-open').disabled=!capsOf(live).handoff_source||!!window.TmuxShare;
    $('share-button').disabled=!live.capabilities?.share;
    const num=$('selected-number');
    if(num&&live.number){num.hidden=false;num.textContent=paneLabel(live);}
  }
  function loadPanes(force = false) {
    if (directoryPending && (!force || directoryPending.force)) return directoryPending.promise;
    const pending = {force};
    directoryPending = pending;
    pending.promise = readPaneDirectory(force).finally(() => {
      if (directoryPending === pending) directoryPending = null;
    });
    return pending.promise;
  }
  async function readPaneDirectory(force){
    const request = ++directoryRequest;
    if (force && !state.selected) $('landing-retry').disabled = true;
    if(projectView)loadProjects();
    try{const d=await api('/api/hosts'+(force?'?refresh=1':''));
      if (request !== directoryRequest) return;
      directoryRead='ready';state.hosts=consoleHosts([...(d.hosts||[]), ...(d.chat_hosts||[])]);
      
      clearTimeout(directoryRetry);
      if(d.dsh_pending)directoryRetry=setTimeout(()=>loadPanes(),1500);
      if(window.TmuxPaneCache&&d.hosts)TmuxPaneCache.saveHosts([...(d.hosts||[]), ...(d.chat_hosts||[])]);if(window.TmuxRecents)TmuxRecents.setHosts(state.hosts);state.panes=flattenHostPanes(state.hosts);noteInterfaceRevisions(state.panes);const valid=new Set();for(const host of state.hosts){valid.add(host.id);for(const key of (window.TmuxSidebar.dshKeys?.(host)||[]))valid.add(key);for(const p of host.panes||[]){const session=ownerSession(p);valid.add(`${host.id}/${session}`);valid.add(`${host.id}/${session}/${p.window}:${p.window_name||''}`);}}state.treeOpen=new Set([...state.treeOpen].filter(key=>valid.has(key)||key.startsWith('project:')));localStorage.setItem('tmux-tree-open',JSON.stringify([...state.treeOpen]));window.TmuxSidebar.setHosts(state.hosts);renderHostList();syncFilesEntry();applyWantedPane();loadFavorites();refreshPaneStates();if(state.selected)repaintSelectedHeader();if(state.selected&&!state.panes.some(p=>p.id===state.selected)){
        // A partial hosts response can temporarily omit a remote pane.
        state.wantedPane=state.selected;
        state.wantedMode=state.mode;
        selectPane(null, {remember:false});
      }
      if(state.wantedPane)$('selected-title').textContent='等待窗口 '+state.wantedPane;
    }catch(e){
      if (request !== directoryRequest) return;
      directoryRead='error';showError(e.message);
    }finally{
      if (request === directoryRequest) {
        $('landing-retry').disabled=false;
        paintChatLanding();
      }
    }}

  function applyWantedPane(){
    const wanted=state.wantedPane;
    if(!wanted)return;
    let pane=state.panes.find(p=>p.id===wanted);
    if(!pane && /^#?\d{1,5}$/.test(wanted.trim())){
      const number=Number(wanted.replace('#',''));
      pane=state.panes.find(p=>p.number===number);
    }
    if(pane)selectPane(pane.id,{mode:state.wantedMode});
  }

  function replaceConsoleQuery(edit){
    const url=new URL(location.href);
    edit(url.searchParams);
    if(url.href!==location.href)history.replaceState(history.state,'',url);
  }

  function rememberPane(id){
    // The URL belongs to this tab. Shared storage is only a default for a new bare URL.
    replaceConsoleQuery(params=>{
      if(id){
        params.set('pane',id);
        params.set('mode',state.mode);
      }else{
        params.delete('pane');
        params.delete('mode');
      }
    });
    localStorage.setItem('tmux-last-pane',id||'');
    window.TmuxBotSidebar?.setActive?.(id);
  }
  function syncFavButton(){syncAttachments();const btn=$('fav-toggle');if(!btn)return;const gridButton=$('grid-add');if(gridButton)gridButton.disabled=!state.selected;const on=!!state.selected&&state.favorites.has(state.selected);btn.disabled=!state.selected;const closeButton=$('pane-close');if(closeButton)closeButton.disabled=!state.selected;btn.classList.toggle('on',on);btn.setAttribute('aria-pressed',on?'true':'false');btn.title=on?'取消收藏':'收藏到主页';btn.setAttribute('aria-label',btn.title);const use=btn.querySelector('use');if(use)use.setAttribute('href',on?'#i-star-fill':'#i-star');}
  function syncStars(){syncFavButton();document.querySelectorAll('[data-star]').forEach(node=>{const on=state.favorites.has(node.dataset.star);node.classList.toggle('on',on);node.title=on?'取消收藏':'收藏到主页';const use=node.querySelector('use');if(use)use.setAttribute('href',on?'#i-star-fill':'#i-star');});}
  // ---- 改 tmux 会话名 / 窗口名（窗口名就是侧栏显示的那个名字）
  async function renameTmuxSession(host,session){
    if(!session)return;
    const answer=await fileDialog({title:'改会话名',message:`${session} → 新的会话名（字母/数字/点/横线/下划线，最长 64）`,
      input:true,value:session,confirmLabel:'改名'});
    if(!answer.ok||!answer.value||answer.value===session)return;
    try{
      const done=await api('/api/sessions/rename',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({host:host||'localhost',session,name:answer.value})});
      toast(`会话已改成 ${done.session}`);
      // 会话名变了，pane id 不变；重拉一次树即可
      await loadPanes();
    }catch(error){toast(`改名失败：${error.message}`,4200);}
  }
  // 新建 Muse 对话先选模式：虚拟会话（默认）与账号原生都走
  // POST /api/muse/sessions（账号原生带 account_id，在所选账号下
  // 建原生对话），Side Chat 从 daemon 预创建池领取真实对话
  // （POST channels，池空时服务端长等待）。从账号分组点 + 时
  // 预选账号原生与该账号。
  async function loadMuseAccounts(presetId,presetName){
    try{
      const data=await api('/api/muse/accounts',
        {headers:{'X-Tmuxweb-Muse':'chat'}});
      return museAccountOptions(data.items||data.accounts||[],
        presetId,presetName);
    }catch{return museAccountOptions([],presetId,presetName);}
  }
  // muse-accounts.js（设置页 + 账号弹窗）按需懒加载。
  function withMuseAccounts(fn){
    if(window.TmuxMuseAccounts){fn(window.TmuxMuseAccounts);return;}
    const script=document.createElement('script');
    script.src='/assets/muse-accounts.js';
    script.onload=()=>fn(window.TmuxMuseAccounts);
    document.head.appendChild(script);
  }
  function chooseMuseMode(museName,accounts,presetAccountId){
    const options={title:'新建 Muse 对话',
      message:`在 ${museName} 新建对话，选择模式`,
      confirmLabel:'创建',choice:'virtual',
      choices:[
        {value:'virtual',label:'虚拟会话',
         description:'Muse app 不可见，由主聊处理（默认）'},
        {value:'account',label:'账号原生',
         description:accounts.length
           ?'在所选 Muse 账号下创建原生对话，Muse app 可见'
           :'暂无 Muse 账号，先用下方「添加 Muse 账号」登录',
         select:accounts.length?{label:'选择账号',
           value:presetAccountId||accounts[0].id,
           options:accounts.map(account=>({value:account.id,
             label:account.name&&account.name!==account.id
               ?`${account.name}（${account.id}）`:account.id}))}:null},
        {value:'add_account',label:'＋ 添加 Muse 账号',confirmLabel:'去登录',
         description:'手机号/邮箱验证码登录（推荐），导入与服务器浏览器为备选'},
        {value:'side_chat',label:'Side Chat',
         description:'绑定真实对话，隔离唤醒'}]};
    if(presetAccountId)options.choice='account';
    return fileDialog(options);
  }
  let museNewBusy=false;
  // Harness workspaces/chats are changed through the harness's own registry.
  async function harnessManage(button){
    const data=button.dataset;
    const call=(url,method,body,header='X-Tmuxweb-Dsh')=>api(url,{method,headers:{'Content-Type':'application/json',[header]:'chat'},
      ...(body?{body:JSON.stringify(body)}:{})});
    const name=data.dshTitle||data.museTitle||data.wbName||'';
    if(button.disabled)return;
    try{
      if('wbRenameAccount' in data){
        const answer=await fileDialog({title:'改 WorkBuddy 账户名',message:`${name} → 新名称（最长 60 字）`,
          input:true,value:name,confirmLabel:'改名'});
        if(!answer.ok||!answer.value||answer.value===name)return;
        button.disabled=true;
        await api('/api/workbuddy/accounts/'+encodeURIComponent(data.wbRenameAccount),
          {method:'PATCH',headers:{'Content-Type':'application/json','X-Tmuxweb-Workbuddy':'page'},
           body:JSON.stringify({name:answer.value})});
        toast('账户已改名');
      }else if('wbNewTask' in data){
        const accountId=data.wbNewTask, hostId=data.wbHost||('workbuddy-account:'+accountId);
        const answer=await fileDialog({title:'新建 WorkBuddy 任务',
          message:`在「${name||'WorkBuddy'}」新建任务，输入首条消息`,
          input:true,value:'',confirmLabel:'创建'});
        if(!answer.ok||!answer.value)return;
        button.disabled=true;
        toast('正在创建 WorkBuddy 任务…',60000);
        const form=new FormData();
        form.append('prompt',answer.value);
        form.append('account_id',accountId);
        const made=await api('/api/workbuddy/tasks',{method:'POST',
          headers:{'X-Tmuxweb-Workbuddy':'page'},body:form});
        const paneId='workbuddy:'+made.id;
        state.treeOpen.add(hostId);
        state.treeOpen.add('dsh-groups:'+hostId);
        state.treeOpen.add('dsh-groups:'+hostId+'/workbuddy-account:'+accountId);
        saveTree();
        state.wantedPane=paneId;
        await loadPanes();
        if(!state.panes.some(pane=>pane.id===paneId)){
          // hosts may lag the create (or a directory read was
          // already in flight); open the task anyway, the next
          // refresh swaps in the server row.
          const fresh={id:paneId,title:made.title||answer.value.slice(0,60),
            provider:'workbuddy',workspace:'任务',
            workspace_id:'workbuddy-account:'+accountId,
            session:'workbuddy',command:'workbuddy',target:name,path:'',
            host_id:hostId,host_name:name,account_id:accountId,
            account_name:name,managed:true,
            capabilities:{...CAP_TEMPLATES.workbuddy}};
          state.panes.push(fresh);
          state.hosts.find(h=>h.id===hostId)?.panes?.push(fresh);
        }
        toast('WorkBuddy 任务已创建');
        if(state.selected!==paneId)selectPane(paneId,{mode:'chat'});
        return;
      }
      if('museEditAccount' in data){
        withMuseAccounts(accounts=>accounts?.editAccount(
          data.museEditAccount,()=>loadPanes()));
        return;
      }
      if('museNew' in data){
        if(museNewBusy){toast('正在创建 Side Chat（池空时排队等待补池）…',4200);return;}
        const museId=data.museId||'', museName=data.museName||'Muse';
        const presetAccountId=data.museAccountId||'';
        button.disabled=true;
        const accounts=await loadMuseAccounts(presetAccountId,museName);
        const answer=await chooseMuseMode(museName,accounts,presetAccountId);
        if(!answer.ok){button.disabled=false;return;}
        if(answer.choice==='add_account'){
          button.disabled=false;
          withMuseAccounts(accounts=>accounts?.addAccount(()=>{
            toast('账号已添加，再点 + 即可创建账号原生对话',4200);
            loadPanes();
          }));
          return;
        }
        const accountId=answer.choice==='account'
          ?(answer.selectValue||presetAccountId):'';
        if(answer.choice==='account'&&!accountId){
          toast('暂无 Muse 账号，先用「添加 Muse 账号」登录',4200);return;}
        const accountName=accounts.find(a=>a.id===accountId)?.name||museName;
        museNewBusy=true;
        let made;
        try{
          if(answer.choice==='side_chat'){
            // The claim long-waits server-side while the pool refills
            // (up to 600s); keep the waiting toast up until it settles.
            toast('正在创建 Side Chat（池空时排队等待补池）…',600000);
            made=await call('/api/muse/channels','POST',
              museId?{muse_id:museId,title:''}:{title:''},'X-Tmuxweb-Muse');
            toast('Side Chat 已创建');
          }else if(answer.choice==='account'){
            made=await call('/api/muse/sessions','POST',
              museSessionBody('account',museId,accountId),'X-Tmuxweb-Muse');
            toast('账号原生对话已创建');
          }else{
            // Attribute the new chat to this Muse; a server that does not
            // know muse_id/mode yet (validation error naming it) gets one
            // plain retry instead of a dead button.
            made=await call('/api/muse/sessions','POST',
              museSessionBody('virtual',museId,''),'X-Tmuxweb-Muse')
              .catch(error=>{
                if(/extra|unsupported|unexpected|unrecognized|unknown field|not supported/i.test(error.message))
                  return call('/api/muse/sessions','POST',{},'X-Tmuxweb-Muse');
                throw error;
              });
          }
        }catch(error){
          if(answer.choice==='side_chat'&&error.status===503)
            toast('Muse 离线，无法创建 Side Chat',4200);
          else if(answer.choice==='side_chat')
            toast(`创建 Side Chat 失败：${error.message}`,4200);
          else if(answer.choice==='account')
            toast(`创建账号原生对话失败：${error.message}`,4200);
          else toast(`Muse 操作失败：${error.message}`,4200);
          return;
        }finally{museNewBusy=false;}
        const sid=made.pane?.startsWith('muse:') ? made.pane.slice(5)
          : [made.session,made.id,made.item?.id].find(v=>typeof v==='string'&&v)?.replace(/^muse:/,'');
        if(sid){
          state.wantedPane='muse:'+sid;
          await loadPanes();
          if(!state.panes.some(pane=>pane.id===state.wantedPane)){
            // a blank chat may not be listed yet; open it anyway
            const ownerName=answer.choice==='account'?accountName:museName;
            const fresh={id:state.wantedPane,title:made.title||'新对话',provider:'muse',workspace:ownerName,
              session:'muse',command:'muse',target:ownerName,path:'',
              host_id:answer.choice==='account'?'muse-account:'+accountId:(data.museNew||'muse'),
              host_name:ownerName,
              mode:made.mode||made.item?.mode||answer.choice,
              account_id:made.account_id||made.item?.account_id||accountId||undefined,
              muse_id:made.muse_id||made.item?.muse_id||museId,
              muse_name:made.muse_name||made.item?.muse_name||ownerName,
              managed:true,capabilities:{...(answer.choice==='account'
                ?CAP_TEMPLATES.museAccount:CAP_TEMPLATES.muse)}};
            state.panes.push(fresh);
            state.hosts.find(h=>h.id===fresh.host_id)?.panes?.push(fresh);
          }
          if(state.selected!==state.wantedPane)selectPane(state.wantedPane,{mode:'chat'});
          return;
        }
        toast('Muse 对话已创建');
      }else if('museRenameChat' in data){
        const answer=await fileDialog({title:'改对话名',message:`${name} → 新名称（最长 120 字）`,
          input:true,value:name,confirmLabel:'改名'});
        if(!answer.ok||!answer.value||answer.value===name)return;
        button.disabled=true;
        await call(harnessEndpoint(data.museRenameChat),'PATCH',{title:answer.value},'X-Tmuxweb-Muse');
        toast('已改名');
      }else if('museArchiveChat' in data){
        const answer=await fileDialog({title:'归档 Muse 对话',names:[name],danger:true,confirmLabel:'归档',
          warning:'对话从列表隐藏，记录保留，可在 Muse 里恢复。'});
        if(!answer.ok)return;
        button.disabled=true;
        await call(harnessEndpoint(data.museArchiveChat),'DELETE',null,'X-Tmuxweb-Muse');
        toast('对话已归档');
      }else if('dshNewWorkspace' in data){
        const host=state.hosts.find(item=>item.id===data.dshNewWorkspace);
        const near=(host?.dsh_workspaces||[]).map(item=>item.path).find(path=>path?.startsWith('/'))||'';
        const answer=await fileDialog({title:'添加 dsh 工作区',message:'dsh 所在服务器上的文件夹路径。文件夹不存在时会创建。',
          input:true,value:near?near.slice(0,near.lastIndexOf('/')+1):'/',confirmLabel:'添加'});
        if(!answer.ok||!answer.value)return;
        button.disabled=true;
        const made=await call('/api/dsh/workspaces','POST',{path:answer.value});
        state.treeOpen.add('dsh-groups:'+data.dshNewWorkspace);
        state.treeOpen.add('dsh-groups:'+data.dshNewWorkspace+'/'+made.workspace);
        toast(made.created?'工作区已添加':'这个文件夹已经是工作区');
      }else if('dshNewChat' in data){
        button.disabled=true;
        const made=await call('/api/dsh/workspaces/'+encodeURIComponent(data.dshNewChat)+'/sessions','POST');
        state.treeOpen.add(data.dshKey);
        state.wantedPane=made.pane;
        await loadPanes();
        if(state.selected!==made.pane&&state.panes.some(pane=>pane.id===made.pane))selectPane(made.pane,{mode:'chat'});
        return;
      }else if('dshRenameWorkspace' in data||'dshRenameChat' in data){
        const chat='dshRenameChat' in data;
        const answer=await fileDialog({title:chat?'改对话名':'改工作区名',message:`${name} → 新名称（最长 120 字）`,
          input:true,value:name,confirmLabel:'改名'});
        if(!answer.ok||!answer.value||answer.value===name)return;
        button.disabled=true;
        await call(chat?dshEndpoint(data.dshRenameChat):'/api/dsh/workspaces/'+encodeURIComponent(data.dshRenameWorkspace),
          'PATCH',{title:answer.value},chat?harnessHeader(data.dshRenameChat):'X-Tmuxweb-Dsh');
        toast('已改名');
      }else if('dshRemoveWorkspace' in data){
        const count=Number(data.dshCount)||0;
        const answer=await fileDialog({title:'移除 dsh 工作区',names:[name],danger:true,confirmLabel:'移除',
          warning:'只从列表移除：文件夹、文件和对话记录都会保留。'+(count?`其中 ${count} 个对话会回到「未指定工作区」。`:'')});
        if(!answer.ok)return;
        button.disabled=true;
        await call('/api/dsh/workspaces/'+encodeURIComponent(data.dshRemoveWorkspace),'DELETE');
        toast('工作区已移除');
      }else if('dshArchiveChat' in data){
        const id=data.dshArchiveChat;
        const answer=await fileDialog({title:'归档对话',names:[name],danger:true,confirmLabel:'归档',
          warning:workbuddyPane(id)?'对话从列表隐藏，WorkBuddy 上的记录保留。':'对话从列表隐藏，记录保留，可在 dsh 里恢复。'});
        if(!answer.ok)return;
        button.disabled=true;
        try{await call(dshEndpoint(id),'DELETE',null,harnessHeader(id));}
        catch(error){
          if(error.status!==423)throw error;
          const stop=await fileDialog({title:'对话还在运行',names:[name],danger:true,confirmLabel:'停止并归档',
            warning:'这个对话有正在进行的任务。归档会先停止它。'});
          if(!stop.ok)return;
          await call(dshEndpoint(id)+'?stop=1','DELETE',null,harnessHeader(id));
        }
        toast('对话已归档');
      }
      await loadPanes();
    }catch(error){toast(`${'wbRenameAccount' in data||'wbNewTask' in data?'WorkBuddy':'museNew' in data||'museRenameChat' in data||'museArchiveChat' in data?'Muse':'dsh'} 操作失败：${error.message}`,4200);}
    finally{button.disabled=false;}
  }
  async function renameTmuxWindow(paneId,current){
    if(!paneId)return;
    const answer=await fileDialog({title:'改窗口名',message:'这个名字会出现在侧栏和 tmux 状态栏上',
      input:true,value:current||'',confirmLabel:'改名'});
    if(!answer.ok||!answer.value)return;
    try{
      const done=await api(`/api/panes/${encodeURIComponent(paneId)}/rename`,{method:'POST',
        headers:{'Content-Type':'application/json'},body:JSON.stringify({name:answer.value})});
      toast(`窗口已改名为 ${done.window}`);
      await loadPanes();
    }catch(error){toast(`改名失败：${error.message}`,4200);}
  }

  // 顶栏上这个名字：有收藏标签时显示标签，否则是 tmux 窗口名。双击改名时两处都写，
  // 保证改完标题立刻跟着变（收藏标签优先，不同步的话会出现"改了没反应"）。
  function paneDisplayName(pane){
    return window.TmuxRecents?.displayName?.(pane) || pane.custom_name || window.TmuxRecents?.nameFor?.(pane.id) || pane.title || '';
  }
  function paintChatTitle(){
    const title=$('selected-title');
    const pane=state.panes.find(item=>item.id===state.selected);
    title.disabled=!pane;
    title.dataset.pane=pane?.id||'';
    if(!pane)return;
    const shown=paneDisplayName(pane)||pane.target||pane.id;
    title.textContent=shown;
    document.title=pane.number?`${paneLabel(pane)} · ${shown} · Tmux Chat`:`${shown} · Tmux Chat`;
  }

  async function renameChatName(id){
    const pane=state.panes.find(item=>item.id===id);
    if(!pane)return;
    if(harnessPane(id)){
      // a harness chat has one name, kept by the harness itself, so its own pages show the same one
      const answer=await fileDialog({title:'改对话名',message:`${pane.number?paneLabel(pane)+' · ':''}${pane.title} → 新名称（最长 120 字）`,
        input:true,value:pane.title,confirmLabel:'改名',dismissOnBackdrop:false});
      if(!answer.ok||!answer.value.trim()||answer.value===pane.title)return;
      try{
        await api(harnessEndpoint(id),{method:'PATCH',headers:{'Content-Type':'application/json',[harnessHeader(id)]:'chat'},body:JSON.stringify({title:answer.value})});
        await loadPanes();
        if(state.selected===id)paintChatTitle();
        toast('已改名');
      }catch(error){toast(`改名失败：${error.message}`,4200);}
      return;
    }
    const current=paneDisplayName(pane)||pane.window_name||'';
    const answer=await fileDialog({title:'改对话名字',
      message:`目标 ${pane.number ? paneLabel(pane) : id}（${id}）。留空可恢复默认对话名`,
      input:true,value:current,confirmLabel:'改名',dismissOnBackdrop:false});
    if(!answer.ok)return;
    if(state.selected!==id){
      toast('当前对话已切换，改名已取消');
      return;
    }
    const name=answer.value;
    try{
      const saved=await api(`/api/panes/${encodeURIComponent(id)}/name`,{method:'POST',
        headers:{'Content-Type':'application/json'},body:JSON.stringify({name})});
      let pinError;
      try{
        await api(`/api/home/recent/pin/${encodeURIComponent(id)}`,{method:'PATCH',
          headers:{'Content-Type':'application/json'},body:JSON.stringify({label:saved.custom_name})});
      }catch(error){if(error.status!==404)pinError=error;}
      if(window.TmuxRecents&&TmuxRecents.refresh)await TmuxRecents.refresh();
      const changed=state.panes.find(item=>item.id===id);
      if(changed)changed.custom_name=saved.custom_name;
      for(const host of state.hosts){
        const listed=host.panes?.find(item=>item.id===id);
        if(listed)listed.custom_name=saved.custom_name;
      }
      window.TmuxPaneCache?.saveHosts(state.hosts);
      if(state.selected===id)paintChatTitle();
      renderWorkspaceTabs();
      renderHostList();
      toast(pinError?`对话已改名，收藏标签同步失败：${pinError.message}`:(name?`已改名为 ${saved.custom_name}`:'已恢复默认对话名'));
    }catch(error){toast(`改名失败：${error.message}`,4200);}
  }

  // The title owns the exact local or federated pane ID that was painted with it.
  function wireChatNameRename(){
    const title=$('selected-title');
    if(!title||title.dataset.renameWired)return;
    title.dataset.renameWired='1';
    title.classList.add('renameable');
    let pressedPane;
    title.addEventListener('pointerdown',()=>{pressedPane=title.dataset.pane;});
    title.addEventListener('pointercancel',()=>{pressedPane=null;});
    title.addEventListener('click',event=>{
      const id=title.dataset.pane;
      const samePress=event.detail===0 || pressedPane===id;
      pressedPane=null;
      if(samePress && id && id===state.selected && $('file-dialog').hidden)renameChatName(id);
    });
  }

  async function loadFavorites(){try{const d=await api('/api/home/favorites');state.favorites=new Set(d.favorites||[]);syncStars();if(window.TmuxRecents)TmuxRecents.setFavorites([...state.favorites]);}catch{}}
  async function toggleFavorite(id){const on=state.favorites.has(id);try{if(on){await api(`/api/home/favorites/${encodeURIComponent(id)}`,{method:'DELETE'});state.favorites.delete(id);}else{await api('/api/home/favorites',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({pane:id})});state.favorites.add(id);}syncStars();if(window.TmuxRecents)TmuxRecents.setFavorites([...state.favorites]);}catch(e){showError(e.message);}}
  const harnessForms = window.TmuxHarnessInteractions;
  function syncNativeForm(poll=false){
    const pane=state.mode==='chat' && state.panes.find(p=>p.id===state.selected);
    const observed=pane && state.needsInput?.get(pane.id);
    const signal=observed?.source==='cursor_menu_notice' ? null : observed;
    const followup=tailLoop?.pane===pane?.id && tailLoop?.followup;
    if(pane && (followup || harnessForms.codex.notice(signal)))state.codexFormPane=pane.id;
    const context={pane,signal,followup,transcript:state.transcriptProvider,
      openCodex:!!pane && state.codexFormPane===pane.id && !!$('native-form').dataset.open};
    const adapter=harnessForms.select(context);
    window.TmuxNativeForm?.sync(adapter ? pane.id : '', adapter?.read(context), poll,
      adapter===harnessForms.hermes && state.nativeProbe?.has(pane.id),adapter?.name,pane?.capabilities?.native_form);
  }
  function currentInteraction(){
    const status=state.needsInput?.get(state.selected);
    if(harnessForms.hermes.notice(status)){
      const pane=state.panes.find(p=>p.id===state.selected);
      if(pane?.provider==='hermes' || pane?.command==='hermes')return null;
    }
    // The native form owns queued Codex questions, including its terminal fallback.
    if(['codex_followup','codex_tool_permission'].includes(status?.source))return null;
    if(status?.kind==='notice')return status;
    return (state.questionPane===state.selected&&state.questionNotice)||status;
  }
  function syncQuestionNotice(id,data){
    if(data.unchanged&&!Object.hasOwn(data,'open_questions'))return;
    const questions=data.open_questions||[];
    state.questionPane=id;
    state.questionNotice=questions.length?{
      kind:'notice',title:'Codex 提问',hint:'会话记录中还没有对应的工具结果，可展开实时作答。',
      read_only:true,revision:JSON.stringify(questions.map(q=>q.id)),
      options:questions.map(q=>({label:q.text}))
    }:null;
    window.TmuxPrompt?.showStatus(currentInteraction());
  }
  let labelPanes, paneLabels;
  function relayPaneLabel(id){
    if(labelPanes!==state.panes){
      labelPanes=state.panes;
      paneLabels=new Map(labelPanes.filter(p=>p.number).map(p=>[p.id,paneLabel(p)]));
    }
    return paneLabels.get(id)||id;
  }
  const replyTextKeys=['reply','answer','message','response','result','text'];
  function structuredReplyHtml(raw){
    const original='<pre class="relay-json">'+htmlEscape(raw)+'</pre>';
    if(raw.length>49152)return original;
    // JSON numbers carry display precision (e.g. 12.340, or a 64-bit counter).
    // Keep their original lexemes in the display tree. Quoted strings stay intact.
    const tokens=/"(?:\\.|[^"\\])*"|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?/g;
    const data=JSON.parse(raw.replace(tokens,token=>token.startsWith('"')?token:JSON.stringify(token)));
    let remaining=64;
    function fields(value,depth){
      if(value===null || typeof value!=='object')return esc(value);
      const entries=Object.entries(value);
      if(entries.length>remaining || depth>4)return null;
      remaining-=entries.length;
      if(!entries.length)return Array.isArray(value)?'[]':'{}';
      if(Array.isArray(value) && value.every(v=>v===null || typeof v!=='object')){
        return value.map(v=>esc(v)).join(', ');
      }
      const rows=[];
      for(const [key,item] of entries){
        const cell=fields(item,depth+1);
        if(cell===null)return null;
        rows.push('<dt>'+esc(key)+'</dt><dd>'+cell+'</dd>');
      }
      return '<dl class="relay-fields">'+rows.join('')+'</dl>';
    }
    let summary='';
    if(!Array.isArray(data)){
      const rows=[];
      for(const [key,label] of [['status','状态'],['conclusion','结论'],['rc','返回码']]){
        if(!Object.hasOwn(data,key) || typeof data[key]==='object')continue;
        rows.push('<dt>'+label+'</dt><dd>'+esc(data[key])+'</dd>');
        delete data[key];
      }
      if(rows.length)summary='<dl class="relay-fields relay-summary">'+rows.join('')+'</dl>';
    }
    const content=Object.keys(data).length || !summary?fields(data,0):'';
    if(content===null)return original;
    return summary+content+'<details class="relay-raw"><summary>原始 JSON</summary>'+original+'</details>';
  }
  // Recognize the complete wire record, including its per-request reply marker.
  // Text alone never supplies a pane link. Route IDs come from this console's ledger.
  function relayTurns(messages){
    const turns=new Map(),requests=new Map();
    for(const message of messages){
      const raw=message.text;
      if(typeof raw!=='string')continue;
      if(message.role==='user' && raw.startsWith('[TMUXWEB_RELAY')){
        const match=/^\[TMUXWEB_RELAY(?: · ([^\]\r\n]{1,120}))?\]\r?\n([\s\S]+)\r?\n\r?\n直接在本会话回一行：以下标记后紧跟完整答案（JSON 字符串，换行用 \\n）。\r?\nTMUXWEB_REPLY_([a-f0-9]{24}):\s*$/u.exec(raw);
        if(!match)continue;
        const call=message.relay_receipt;
        const status=({ok:'已回复',timeout:'目标会话已接收 · 等待回复超时',error:'目标会话已接收 · 调用失败'})[call?.status]
          || ({working:'目标会话处理中',blocked:'目标会话等待人工处理'})[call?.progress] || '目标会话已接收';
        const ask={source:match[1]||'Relay',body:match[2],call,status};
        turns.set(message,ask);
        requests.set(match[3],requests.has(match[3])?null:ask);
      }else if(message.role==='assistant' && raw.startsWith('TMUXWEB_REPLY_')){
        const match=/^TMUXWEB_REPLY_([a-f0-9]{24}):\s*([\s\S]+)$/u.exec(raw);
        const ask=match && requests.get(match[1]);
        if(!ask)continue;
        try{
          const answer=JSON.parse(match[2]);
          const object=answer!==null && typeof answer==='object';
          const keys=object?Object.keys(answer):[];
          const textWrapper=keys.length===1 && replyTextKeys.includes(keys[0]) && typeof answer[keys[0]]==='string';
          const structured=object && !textWrapper;
          const body=structured?match[2]:textWrapper?answer[keys[0]]:answer;
          if(typeof body!=='string'||!body)continue;
          ask.status=ask.call?.status==='timeout'?'目标会话已回复 · 调用已超时':'目标会话已回复';
          turns.set(message,{...ask,body,reply:true,structured});
        }catch{/* An incomplete streamed reply remains an ordinary assistant turn. */}
      }
    }
    return turns;
  }
  const receiptClock=new Intl.DateTimeFormat(document.documentElement.lang || undefined,{
    year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'
  });
  // Ledger creation is the sender's event time. Status updates must not move its card.
  function sentAt(call){return Number.isFinite(call.created) && call.created>0 ? call.created : Infinity;}
  function relayCard(call, message, status, incoming=false, plain=false, wire=null){
    const source=call.parent?relayPaneLabel(call.parent):wire?.source==='mcp'?'MCP':'Relay';
    const dest=relayPaneLabel(call.child);
    const [from,to]=wire?.reply?[dest,source]:[source,dest];
    let body=wire?.body??message.text??'';
    const prefix=body.match(/^\s*\[\s*([^\]\s]+)\s*→\s*([^\]\s]+)\s*\]\s*/u);
    if(!wire && prefix && prefix[1]===from && prefix[2]===to)body=body.slice(prefix[0].length);
    const peer=incoming?call.parent:call.child;
    const target='/?pane='+encodeURIComponent(peer);
    const href=(call.id && (incoming || call.source==='message' || call.relay_ask))
      ? target+'&amp;relay='+encodeURIComponent(call.id)+'&amp;side='+(incoming?'sent':'received') : target;
    const action=incoming?'返回发送方 Chat':'打开目标 Chat';
    const content=wire?.structured
      ? (plain?'<pre class="relay-json">'+htmlEscape(body)+'</pre>':structuredReplyHtml(body))
      : incoming
      ? `<div class="receipt-body">${plain?htmlEscape(body):userBubbleHtml({...message,text:body})}</div>`
      : `<p>${esc(body)}</p>`;
    const link=peer?`<a data-relay-chat href="${href}" aria-label="${esc(relayPaneLabel(peer))} ${action}">${action}</a>`:'';
    // The reverse transcript turn owns the answer. A receipt only reports progress.
    const stage=({assigned:'已委派',working:'执行中',delivered:'已交付',failed:'执行失败'})[call.task_stage];
    const delivery=stage && !wire?.reply ? stage+' · '+status : status;
    const date=messageDate(wire?.reply ? message.timestamp || call.finished :
      incoming ? message.timestamp || call.received_at || call.created : call.created || message.timestamp);
    const clock=date ? `<time datetime="${date.toISOString()}">${esc(receiptClock.format(date))}</time>` : '';
    return `<article class="relay-receipt" data-call-id="${esc(call.id||'')}" data-sent-at="${sentAt(call)}"><header class="receipt-head"><div class="receipt-route"><span>${esc(from)}</span> → <span>${esc(to)}</span></div>${clock}</header>
      ${content}<footer><span>${esc(delivery)}</span>${link}</footer></article>`;
  }
  let relayView=null, manualCopyDialog;
  function relayLocation(params){
    const id=params.get('relay'),side=params.get('side'),pane=params.get('pane');
    return pane && /^[a-f0-9]{12}$/.test(id||'') && ['sent','received'].includes(side)
      ? {id,side,pane,pending:true,offset:0} : null;
  }
  function leaveRelayView(){
    relayView=null;
    replaceConsoleQuery(params=>{params.delete('relay');params.delete('side');});
  }
  document.addEventListener('click',event=>{
    const link=event.target.closest?.('a[data-relay-chat]');
    if(!link || event.defaultPrevented || event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey)return;
    const target=relayLocation(new URL(link.href).searchParams);
    if(!target || !state.panes.some(p=>p.id===target.pane))return;
    event.preventDefault();
    history.pushState({relayNavigation:true},'',link.href);
    relayView=target;
    selectPane(target.pane);
  });
  window.addEventListener('popstate',()=>{
    if(!relayView && !history.state?.relayNavigation)return;
    const params=new URLSearchParams(location.search),pane=params.get('pane');
    relayView=relayLocation(params);
    if(!pane)return;
    if(state.panes.some(item=>item.id===pane))selectPane(pane);
    else{state.wantedPane=pane;loadPanes();}
  });
  function sameTurn(a,b){
    return !!a && !!b && String(a.id)===String(b.id) && a.role===b.role && a.timestamp===b.timestamp && a.text===b.text;
  }
  function setRelaySender(view,call,previous,following){
    view.call=call;
    view.sender={id:'relay:'+call.id,role:'relay',timestamp:call.created,text:call.question};
    view.previous=previous;
    view.following=following;
  }
  function senderSlot(view,live){
    if(!view?.sender)return -1;
    const previous=view.previous?live.findIndex(m=>sameTurn(m,view.previous)):-1;
    return previous>=0?previous+1:live.findIndex(m=>sameTurn(m,view.following));
  }
  let senderLedger=null, outboundSnapshot=null;
  function refreshSenderLedger(){
    const pane=state.selected, session=state.transcriptSession;
    if(!pane || !session || state.mode!=='chat' || harnessPane(pane))return;
    const first=state.transcriptMessages.find(m=>m.timestamp)?.timestamp;
    const since=messageDate(first)?.getTime()/1000 || 0;
    const key=JSON.stringify([pane,session,since,state.hasMore]);
    if(senderLedger?.key!==key)senderLedger={key,pane,session,calls:[],revision:'',next:0};
    const ledger=senderLedger;
    if(ledger.pending || Date.now()<ledger.next)return;
    ledger.pending=true;
    ledger.next=Date.now()+9000;
    const query=new URLSearchParams({session,first:since,has_more:!!state.hasMore,revision:ledger.revision});
    api('/api/panes/'+encodeURIComponent(pane)+'/relay-history?'+query).then(result=>{
      if(senderLedger!==ledger || state.selected!==pane || state.transcriptSession!==session)return;
      if(!Array.isArray(result.calls) || (ledger.revision && ledger.revision===result.revision))return;
      ledger.revision=result.revision;
      const changed=ledger.calls.length || result.calls.length;
      ledger.calls=result.calls;
      if(!changed)return;
      redrawRelayTimeline();
    }).catch(()=>{}).finally(()=>{ledger.pending=false;});
  }
  function redrawRelayTimeline(){
    // A queued streaming frame already reads the latest receipts. Never cancel its newer messages.
    if(transcriptRenderPending || state.mode!=='chat')return;
    const anchor=state.stick?null:firstVisibleMessage();
    renderTranscriptNow();
    if(anchor)restoreAnchor(anchor);
    else if(state.stick)scroll.scrollTop=scroll.scrollHeight;
  }
  function relayTimeline(live){
    const view=relayView;
    if(view?.history){renderUnplacedReceipts([]);return view.history;}
    const slot=senderSlot(view,live);
    const rows=slot<0?live:[...live.slice(0,slot),view.sender,...live.slice(slot)];
    const history=senderLedger?.pane===state.selected && senderLedger.session===state.transcriptSession ? senderLedger.calls : [];
    const snapshot=outboundSnapshot?.pane===state.selected ? outboundSnapshot.calls : [];
    let calls=history;
    const unplaced=[];
    if(snapshot.length){
      // Status includes calls (e.g. plugin asks) that never enter relay-history.
      // A bound ledger record owns the full question. Status previews are limited to 280 chars.
      const seen=new Set(history.map(call=>call.id)),extra=[];
      let first;
      for(const row of live){
        first=messageDate(row.timestamp)?.getTime()/1000;
        if(first)break;
      }
      for(const call of snapshot){
        if(seen.has(call.id) || (slot>=0 && call.id===view.id))continue;
        seen.add(call.id);
        const at=sentAt(call);
        if(first && Number.isFinite(at) && at>=first)extra.push(call);
        else if(!first || !Number.isFinite(at) || awaitingRelay(call))unplaced.push(call);
      }
      if(extra.length)calls=history.concat(extra).sort((a,b)=>a.created-b.created || a.id.localeCompare(b.id));
    }
    if(view?.outbound && slot<0 && !calls.some(c=>c.id===view.id) && !unplaced.some(c=>c.id===view.id))unplaced.push(view.outbound);
    renderUnplacedReceipts(unplaced);
    if(!calls.length)return slot===0?rows.slice(0,TRANSCRIPT_PAGE_MAX):rows;
    const merged=[];
    let i=0;
    function insert(call){
      if(slot>=0 && call.id===view.id)return;
      merged.push({id:'relay:'+call.id,role:'relay',timestamp:call.created,text:call.question,senderCall:call});
    }
    for(const row of rows){
      const at=messageDate(row.timestamp)?.getTime()/1000;
      while(i<calls.length && calls[i].created<at)insert(calls[i++]);
      merged.push(row);
    }
    while(i<calls.length)insert(calls[i++]);
    return merged;
  }
  function locateRelay(){
    const view=relayView;
    if(!view?.pending || view.pane!==state.selected)return;
    const message=view.sender || (view.history||state.transcriptMessages).find(m=>m.relay_receipt?.id===view.id);
    const target=message && state.renderedMessages.get(String(message.id))?.node;
    if(target)focusRelay(view,target);
  }
  function focusRelay(view,target){
    view.pending=false;
    state.stick=false;
    target.classList.add('relay-location');
    target.tabIndex=-1;
    target.focus({preventScroll:true});
    target.scrollIntoView({block:'start',behavior:'instant'});
  }
  async function readRelayHistory(view){
    if(view.loading || view.failed)return;
    view.loading=true;
    try{
      const result=await api('/api/panes/'+encodeURIComponent(view.pane)+'/relay-context/'
        +encodeURIComponent(view.id)+'?side='+view.side+'&offset='+view.offset+'&size=250');
      if(view!==relayView || state.selected!==view.pane || state.mode!=='chat')return;
      if(result.notice || result.session_id!==state.transcriptSession){
        if(result.notice && view.side==='sent' && result.call?.id===view.id && result.call.parent===view.pane){
          // A history poll may have placed the sender while context was loading.
          const placed=state.renderedMessages.get('relay:'+view.id)?.node;
          if(placed){focusRelay(view,placed);return;}
          view.outbound={...result.call,deliveryLabel:result.notice};
          renderTranscriptNow();
          const receipt=state.renderedMessages.get('relay:'+view.id)?.node ||
            $('relay-receipts').querySelector('[data-call-id="'+view.id+'"]');
          if(receipt)focusRelay(view,receipt);
        }
        toast(result.notice||'会话记录已切换，无法定位原消息。',5000);
        view.failed=true;
        return;
      }
      const rows=result.messages||[],previous=view.history;
      if(!previous && !view.pending)return;
      if(previous && $('transcript-messages').getBoundingClientRect().bottom>
          scroll.getBoundingClientRect().bottom+scroll.clientHeight)return;
      if(!previous && view.side==='sent')setRelaySender(view,result.call,null,rows[0]);
      const live=state.transcriptMessages,position=previous && firstVisibleMessage();
      if(previous){
        // Retain the visible end of the preceding batch as the next one arrives.
        const index=previous.findIndex(m=>String(m.id)===position?.id);
        const keep=Math.max(0,index-10,previous.length+rows.length-TRANSCRIPT_PAGE_MAX);
        view.history=previous.slice(keep).concat(rows);
      }else if(senderSlot(view,live)<0){
        const anchor=view.sender||result.anchor;
        if(!anchor){view.failed=true;toast('当前记录中未找到原消息。',5000);return;}
        view.history=[anchor,...rows];
      }
      view.more=result.more;
      view.offset+=rows.length;
      if(!previous)rememberRelayAnchor(view);
      renderTranscriptNow();
      if(position)restoreAnchor(position);
    }catch(error){
      if(view===relayView){view.failed=true;toast('消息定位失败 · '+error.message,5000);}
    }finally{view.loading=false;}
  }
  function advanceRelayHistory(){
    const view=relayView,historyRows=view?.history;
    if(!historyRows || view.loading || view.failed || $('transcript-messages').getBoundingClientRect().bottom>
        scroll.getBoundingClientRect().bottom+scroll.clientHeight)return;
    const position=firstVisibleMessage();
    const visible=historyRows.find(m=>String(m.id)===position?.id);
    if(!visible)return;
    if(state.transcriptMessages.some(m=>sameTurn(m,visible))){
      view.history=null;
      renderTranscriptNow();
      restoreAnchor(position);
    }else if(view.more){
      readRelayHistory(view);
    }
  }
  function awaitingRelay(call){
    return ['waiting','ready','sending'].includes(call.return_state) || ['assigned','working'].includes(call.task_stage)
      || call.status==='running';
  }
  function outboundLabel(call,panes,observedAt){
    const live=panes.find(p=>p.id===call.child);
    const recent=observedAt>=call.created&&Date.now()/1000-observedAt<90;
    const phase=({submitted:'已提交 · 尚未确认接收',pasted:'已粘贴',unsubmitted:'已粘贴 · 回车未确认',
      retrying:'正在重试回车',working:'对方已开始',blocked:'等待人工确认'})[call.progress]||'尚未确认接收';
    let label=phase;
    if(call.status==='timeout')label='等待超时 · '+phase;
    else if(call.status==='error'&&call.progress!=='unsubmitted')label='发送失败';
    else if(call.status==='ok'&&call.source!=='message')label='已回复';
    else if(recent&&live?.needs_input&&['submitted','working','blocked'].includes(call.progress))label='目标会话等待人工处理';
    else if(call.source==='message'&&call.progress==='submitted'&&recent&&live?.status==='busy')label='已提交 · 目标会话运行中';
    if(call.received_at && !(call.relay_ask && ['ok','timeout','error'].includes(call.status)))label='目标会话已接收';
    const returned={ready:'已回复 · 等待发送方空闲',sending:'正在回传 · 待确认',submitted:'回复已提交给发送方',received:'发送方已接收回复',uncertain:'回传未确认，请核对发送方 Chat',session_changed:'原会话已切换，回复保留在此'};
    if(returned[call.return_state])label=returned[call.return_state];
    return label;
  }
  function renderUnplacedReceipts(calls){
    const box=$('relay-receipts');
    if(!calls.length){
      if(!box.hidden){box.hidden=true;box.replaceChildren();delete box.dataset.sig;}
      return;
    }
    const html=calls.sort((a,b)=>sentAt(a)-sentAt(b)).map(call=>
      relayCard(call,{text:call.question},call.deliveryLabel)).join('');
    const target=relayView?.outbound && calls.some(c=>c.id===relayView.id);
    if(box.dataset.sig!==html){
      const expanded=box.firstElementChild?.open;
      const waiting=calls.filter(awaitingRelay).length;
      box.dataset.sig=html;
      box.innerHTML='<details><summary>其他协作记录 · '+calls.length+(waiting?' · '+waiting+' 待处理':'')+'</summary>'+html+'</details>';
      box.firstElementChild.open=!!expanded;
      box.hidden=false;
    }
    if(target && relayView.pending)box.firstElementChild.open=true;
  }
  function showOutbound(calls,panes,observedAt){
    const pane=state.selected;
    const rows=calls.filter(c=>c.id && c.parent===pane).map(call=>({
      ...call,deliveryLabel:outboundLabel(call,panes,observedAt)
    }));
    // Duration changes every poll. Only redraw for changes visible in Chat.
    const sig=JSON.stringify(rows.map(c=>[c.id,c.created,c.child,c.question,c.deliveryLabel,c.task_stage,c.status,c.return_state,c.received_at,c.progress]));
    if(outboundSnapshot?.pane===pane && outboundSnapshot.sig===sig)return;
    const hadCalls=outboundSnapshot?.calls.length;
    outboundSnapshot={pane,calls:rows,sig};
    if(!rows.length && !hadCalls)return;
    const current=relayView?.sender && rows.find(call=>call.id===relayView.id);
    if(current)relayView.call={...relayView.call,...current};
    if(state.transcriptMessages.length || senderLedger?.calls.length)redrawRelayTimeline();
    else if(!relayView?.history)renderUnplacedReceipts(rows.slice());
  }
  async function refreshPaneStates(){
    const now=Date.now();
    if(now-(state.stateAt||0)<9000)return;
    state.stateAt=now;
    refreshSenderLedger();
    try{
      const sender=state.selected,selection=paneSelection;
      const {panes=[],outbound=[],observed_at=0}=await api('/api/panes/status'+(sender?'?sender='+encodeURIComponent(sender):''));
      if(sender===state.selected && selection===paneSelection)showOutbound(outbound,panes,observed_at);
      state.paneState=new Map(panes.map(p=>[p.id,p.status]));
      const needs=new Map(panes.filter(p=>p.needs_input&&p.prompt).map(p=>[p.id,p.prompt]));
      const changed=needs.size!==(state.needsInput?.size||0) ||
        [...needs].some(([id,prompt])=>!state.needsInput?.has(id) || state.needsInput.get(id).revision!==prompt.revision);
      state.needsInput=needs;
      state.nativeProbe=new Set(panes.filter(p=>p.native_probe).map(p=>p.id));
      window.TmuxNeedsYouInbox?.setStates(panes,observed_at);
      window.TmuxBotSidebar?.setStates(panes);
      syncNativeForm(true);
      if(state.mode==='chat')window.TmuxPrompt?.showStatus(currentInteraction());
      applyPaneStates();
      if(changed && state.chatReceipts.size && state.transcriptMessages.length)renderTranscriptNow();
      if(changed||projectView)renderList();
      if(changed)window.TmuxNeedsYouInbox?.noticeChanged();
      syncProgress();
    }catch{}
  }
  function applyPaneStates(){if(window.TmuxRecents)TmuxRecents.setStates(state.paneState);document.querySelectorAll('[data-pane]').forEach(button=>{const dot=button.querySelector('.pane-state');if(!dot)return;const status=state.paneState.get(button.dataset.pane)||'unknown',name='pane-state '+status;if(dot.className!==name){dot.className=name;dot.title=status==='idle'?'空闲，可接收中继':status==='busy'?'正在运行':'状态未知';}});}
  function formatSize(bytes){if(!bytes)return '0 B';const units=['B','KB','MB','GB','TB'];let value=bytes,index=0;while(value>=1024&&index<units.length-1){value/=1024;index++;}return (index?(value<10?value.toFixed(1):Math.round(value)):value)+' '+units[index];}
  function setFileStatus(message){$('file-status').textContent=message||'拖拽文件到此处上传';}
  // per-pane sidebar memory: only consulted when 设置 → 侧栏 打开了「按 pane 记住」
  const SIDEBAR_MEMORY_KEY='tmux-sidebar-memory';
  const FILES_VIEW_KEY='tmux-files-view';
  function filesMemoryOn(){try{return localStorage.getItem(SIDEBAR_MEMORY_KEY)==='pane';}catch{return false;}}
  function readFilesView(pane){try{const all=JSON.parse(localStorage.getItem(FILES_VIEW_KEY)||'{}');const entry=all[pane];return entry&&typeof entry.open==='boolean'?entry:null;}catch{return null;}}
  function writeFilesView(){
    if(!filesMemoryOn()||!state.selected)return;
    try{
      const all=JSON.parse(localStorage.getItem(FILES_VIEW_KEY)||'{}');
      all[state.selected]={open:!!state.filesMode,path:state.filesPath||''};
      const panes=Object.keys(all);
      // 只留最近写入的 60 个 pane，避免这个映射无限长大
      if(panes.length>60){for(const key of panes.slice(0,panes.length-60))delete all[key];}
      localStorage.setItem(FILES_VIEW_KEY,JSON.stringify(all));
    }catch{}
  }
  const wideWorkspace=matchMedia('(min-width: 1180px)');
  const filesHome=document.createComment('sidebar files');
  $('file-panel').before(filesHome);
  function dockWorkspaceFiles(){
    const dock=$('workspace-files'), panel=$('file-panel');
    const sideBySide=wideWorkspace.matches;
    if(sideBySide && panel.parentNode!==dock)dock.append(panel);
    else if(!sideBySide && panel.parentNode===dock)filesHome.after(panel);
    dock.hidden=!sideBySide || !state.filesMode;
    $('pane-list').hidden=state.filesMode && !sideBySide;
    $('workspace-show-files').setAttribute('aria-expanded',String(!!state.filesMode));
  }

  const workspace=window.TmuxWorkspaceTabs.store(api,()=>state.selected,()=>renderWorkspaceTabs(false));
  const openTabs=workspace.tabs;
  const workspaceTabNodes=new Map();
  // Pointer-gesture stabilization (#413): activation is immediate
  // (selection, aria-current, store order), but the strip's visual
  // order freezes from pointerdown until the gesture settles, so
  // the second click of a double-click lands on the same button
  // instead of the tab -- or dismiss button -- that recent-use
  // reordering would slide under the pointer. A dismissed tab
  // leaves a same-width placeholder for the same reason. Only an
  // actual activation (open/dismiss click) earns the settle
  // reveal: a native swipe (pointerdown -> pointercancel, no
  // click), a drag, or a long-press menu without a selection
  // must keep the scroll position the user left, never snap
  // back to the selected tab. Fast clicks at other points still
  // hit the tab they land on; long-press menus open on the
  // frozen tab under the finger.
  let tabGestureHold=false,tabGesturePointer=false,tabGestureTimer=0,
      tabGestureActivated=false;
  function flushTabGesture(){
    clearTimeout(tabGestureTimer);tabGestureTimer=0;
    if(!tabGestureHold)return;
    tabGestureHold=false;
    const reveal=tabGestureActivated;
    tabGestureActivated=false;
    renderWorkspaceTabs(reveal,reveal);
  }
  function cancelTabGesture(){
    // The browser took the gesture over for native scrolling:
    // unfreeze the order in place, preserving scrollLeft.
    clearTimeout(tabGestureTimer);tabGestureTimer=0;
    tabGesturePointer=false;
    tabGestureActivated=false;
    if(!tabGestureHold)return;
    tabGestureHold=false;
    renderWorkspaceTabs(false);
  }
  function settleTabGesture(){
    clearTimeout(tabGestureTimer);
    tabGestureTimer=setTimeout(flushTabGesture,450);
  }
  function trackWorkspaceTab(reveal=true){
    if(state.selected)workspace.visit(state.selected,state.mode);
    renderWorkspaceTabs(reveal);
  }
  // The tab strip can be folded away to give Chat or the terminal its full height.
  let tabsHidden=false;
  try{tabsHidden=localStorage.getItem('tmux-tabs-hidden')==='1';}catch{}
  $('tabs-toggle').addEventListener('click',()=>{
    tabsHidden=!tabsHidden;
    try{localStorage.setItem('tmux-tabs-hidden',tabsHidden?'1':'0');}catch{}
    renderWorkspaceTabs(!tabsHidden);
    window.dispatchEvent(new Event('resize'));   // the terminal refits to its new height
  });
  function renderWorkspaceTabs(reveal=true,forceReveal=false){
    const strip=$('workspace-strip'),list=$('workspace-tabs');
    const noTabs=window.TmuxShare?.kind==='pane' || (!state.selected && !openTabs.size);   // one shared pane has nothing to switch between
    strip.hidden=noTabs || tabsHidden;
    const toggle=$('tabs-toggle'),label=tabsHidden?'显示分页栏':'隐藏分页栏';
    toggle.hidden=noTabs;
    toggle.title=label;toggle.setAttribute('aria-label',label);
    toggle.setAttribute('aria-expanded',String(!tabsHidden));
    // Keep each button under the pointer (and its keyboard focus) across selection
    // and directory updates. Local and federated panes can share a number and title.
    for(const [id,tab] of workspaceTabNodes){
      if(!openTabs.has(id)){
        // Mid-gesture removal keeps the neighbours still: an
        // inert placeholder holds the dismissed tab's width
        // until the gesture settles and the strip reorders.
        if(tabGestureHold && tab.isConnected && tab.offsetWidth){
          const placeholder=document.createElement('div');
          placeholder.className='workspace-tab-placeholder';
          placeholder.setAttribute('aria-hidden','true');
          placeholder.style.width=tab.offsetWidth+'px';
          tab.replaceWith(placeholder);
        }else tab.remove();
        workspaceTabNodes.delete(id);
      }
    }
    for(const id of openTabs.keys()){
      const pane=state.panes.find(p=>p.id===id);
      const name=pane?(paneDisplayName(pane)||pane.session||id):id;
      const label=pane?.number?paneLabel(pane)+' · '+name:name;
      let tab=workspaceTabNodes.get(id);
      if(!tab){
        tab=document.createElement('div');
        tab.className='workspace-tab';
        tab.innerHTML=`<button type="button"><svg class="ico" aria-hidden="true"><use href="#i-${harnessPane(id)?'chat':'terminal'}"/></svg><span></span></button><button type="button" title="移除分页">×</button>`;
        tab.firstElementChild.dataset.open=id;
        tab.firstElementChild.setAttribute('aria-haspopup','menu');
        tab.firstElementChild.setAttribute('aria-controls','workspace-tab-menu');
        tab.lastElementChild.dataset.dismiss=id;
        workspaceTabNodes.set(id,tab);
        list.append(tab);
      }
      const button=tab.firstElementChild;
      if(button.lastElementChild.textContent!==label){
        button.lastElementChild.textContent=label;
        button.title=label;
        tab.lastElementChild.setAttribute('aria-label','移除分页 '+label);
      }
      const unavailable=!pane;
      if(button.disabled!==unavailable)button.disabled=unavailable;
      if(id===state.selected){
        if(!button.hasAttribute('aria-current'))button.setAttribute('aria-current','page');
      }else if(button.hasAttribute('aria-current'))button.removeAttribute('aria-current');
    }
    // Activation moves a tab rightmost; moving its node must not drop the
    // keyboard focus that activated it. Mid pointer gesture the
    // visual order (and scroll position) stays frozen instead --
    // see tabGestureHold -- and the settle flush reorders and
    // reveals the selected tab.
    if(!tabGestureHold){
      for(const placeholder of list.querySelectorAll('.workspace-tab-placeholder'))
        placeholder.remove();
      const focused=list.contains(document.activeElement)?document.activeElement:null;
      let position=list.firstElementChild;
      for(const id of openTabs.keys()){
        const tab=workspaceTabNodes.get(id);
        if(tab!==position)list.insertBefore(tab,position);
        position=tab.nextElementSibling;
      }
      if(focused && focused.isConnected && document.activeElement!==focused)
        focused.focus({preventScroll:true});
      if(forceReveal || list.dataset.active!==state.selected){
        list.dataset.active=state.selected||'';
        const active=reveal && list.querySelector('[aria-current]')?.parentElement;
        if(active && active.offsetLeft<list.scrollLeft)list.scrollLeft=active.offsetLeft;
        else if(active && active.offsetLeft+active.offsetWidth>list.scrollLeft+list.clientWidth)list.scrollLeft=active.offsetLeft+active.offsetWidth-list.clientWidth;
      }
    }
    $('workspace-show-files').disabled=!state.selected||(harnessPane(state.selected)&&!museFilesOn());
  }
  $('bot-panel')?.addEventListener('click',event=>{
    const link=event.target.closest('a[data-bot-pane]');
    if(!link || event.defaultPrevented || event.button!==0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey)return;
    const id=link.dataset.botPane;
    if(!state.panes.some(p=>p.id===id))return;
    event.preventDefault();
    if(id!==state.selected)selectPane(id,{mode:'chat'});
    else if(state.mode!=='chat')setMode('chat');
    if(isMobile())closeSidebar();
  });
  function closeWorkspaceTabs(ids,anchor){
    const before=[...openTabs.keys()];
    const index=before.indexOf(state.selected);
    workspace.remove(ids);
    if(ids.includes(state.selected)){
      const candidates=[anchor,...before.slice(index+1),...before.slice(0,index).reverse()];
      const next=candidates.find(id=>openTabs.has(id) && state.panes.some(p=>p.id===id));
      if(!next){state.filesMode=false;syncFilesPanel();}
      selectPane(next||null,{fromTab:'keyboard'});
    }
    renderWorkspaceTabs();
  }
  // Gesture hold wiring (see tabGestureHold): freeze on strip
  // pointerdown, settle 450ms after release -- long enough for
  // the second click of a double-click -- and flush at once
  // when the pointer presses anywhere else. pointercancel is
  // the native-scroll takeover: it settles nothing and reveals
  // nothing.
  $('workspace-tabs').addEventListener('pointerdown',event=>{
    if(!event.isPrimary || event.button!==0)return;
    if(!event.target.closest('.workspace-tab'))return;
    tabGestureHold=true;tabGesturePointer=true;
    clearTimeout(tabGestureTimer);tabGestureTimer=0;
  });
  document.addEventListener('pointerup',()=>{
    if(!tabGesturePointer)return;
    tabGesturePointer=false;
    settleTabGesture();
  });
  document.addEventListener('pointercancel',cancelTabGesture);
  document.addEventListener('pointerdown',event=>{
    if(tabGestureHold && !$('workspace-tabs').contains(event.target))
      flushTabGesture();
  },true);
  window.addEventListener('blur',flushTabGesture);
  window.TmuxWorkspaceTabs.bindMenu($('workspace-tabs'),$('workspace-tab-menu'),closeWorkspaceTabs);
  $('workspace-tabs').addEventListener('click',event=>{
    const button=event.target.closest('button');
    if(!button)return;
    // An open/dismiss click is the activation the settle
    // reveal exists for; record it before any flush.
    if(tabGestureHold && (button.dataset.open || button.dataset.dismiss))
      tabGestureActivated=true;
    // Keyboard/programmatic activation has no pointer target to
    // stabilize: reorder and reveal immediately.
    if(!event.detail)flushTabGesture();
    if(button.dataset.open && button.dataset.open!==state.selected)selectPane(button.dataset.open,{fromTab:event.detail?'pointer':'keyboard'});
    if(button.dataset.dismiss){
      closeWorkspaceTabs([button.dataset.dismiss]);
      $('workspace-tabs').querySelector('[aria-current]')?.focus({preventScroll:true});
    }
  });
  workspace.sync();
  window.addEventListener('online',workspace.sync);
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)workspace.sync();});
  $('workspace-show-files').onclick=()=>{
    if(!wideWorkspace.matches){
      const sidebarHidden=isMobile()?!$('sidebar').classList.contains('open'):
        document.querySelector('.app').classList.contains('sidebar-collapsed');
      if(!$('bot-panel').hidden)$('host-view').click();
      if(sidebarHidden || !state.filesMode)openSidebar();
      if(sidebarHidden && state.filesMode)return;
    }
    $('files-toggle').click();
  };
  wideWorkspace.addEventListener('change',dockWorkspaceFiles);
  // Muse 会话文件：caps.files 为真才有入口（旧 daemon 不渲染）；
  // dsh 行为不变（无入口）。路径一律相对会话根（根 path=""、
  // parent=null），端点 /api/muse/sessions/{sid}/files*，写操作带
  // X-Tmuxweb-Muse: chat。离线 503 / 超时 504 的 detail 由 api()
  // 原样抛到文件状态行。
  function museFilesOn(id=state.selected){
    return musePane(id)&&capsOf(state.panes.find(x=>x.id===id)).files;}
  // 账号会话文件只读：listing.readonly 为真时藏全部写入口
  // （上传/新建/改名/删除/勾选），服务端写端点同样 501 兜底。
  function filesReadonly(){
    return state.filesPane===state.selected&&!!state.filesData?.readonly;}
  function filesEndpoint(id){
    return musePane(id)?harnessEndpoint(id)+'/files'
      :`/api/panes/${encodeURIComponent(id)}/files`;}
  function filesWriteHeaders(id){
    return musePane(id)?{'Content-Type':'application/json','X-Tmuxweb-Muse':'chat'}
      :{'Content-Type':'application/json'};}
  // 入口显隐：原生聊天 CSS 默认藏 files-toggle / workspace-show-files，
  // muse 且 caps.files 时内联覆盖显示，其余情况清掉内联让 CSS 决定
  // （dsh / 旧 daemon 不渲染入口）。git / 打包下载是 pane 专属，muse 藏。
  function syncFilesEntry(){
    const on=museFilesOn()&&!window.TmuxShare;
    $('main')?.toggleAttribute('data-cap-files',
      capsOf(state.panes.find(x=>x.id===state.selected)).files);
    for(const id of ['files-toggle','workspace-show-files']){
      const el=$(id);if(!el)continue;
      if(on){el.style.setProperty('display','inline-flex','important');
        el.title='会话文件';el.setAttribute('aria-label','会话文件');
        if(id==='workspace-show-files')el.disabled=false;}
      else{el.style.removeProperty('display');
        if(id==='workspace-show-files'){el.title='文件浏览器';
          el.setAttribute('aria-label','文件浏览器');
          el.disabled=!state.selected||harnessPane(state.selected);}
        else{el.title='文件（当前 pane 目录）';
          el.setAttribute('aria-label','文件');}}
    }
    const git=$('git-open');if(git)git.hidden=on;
    const dl=$('file-download');if(dl)dl.hidden=on;
    if(harnessPane(state.selected)&&!on&&state.filesMode){
      state.filesMode=false;syncFilesPanel();}
  }
  function syncFilesPanel(){const panel=$('file-panel');panel.hidden=!state.filesMode;dockWorkspaceFiles();const muse=museFilesOn();panel.setAttribute('aria-label',muse?'会话文件':'Pane files');$('file-path').placeholder=muse?'会话文件 · 相对路径（空 = 根目录）':'';$('files-toggle').classList.toggle('active',state.filesMode);$('files-toggle').title=state.filesMode?'隐藏文件面板':(muse?'会话文件':'显示文件面板');if(!state.filesMode){setFileStatus('');}writeFilesView();}
  async function openFiles(path){
    const pane=state.selected;
    if(!pane){setFileStatus('先选择一个 pane');return;}
    const muse=musePane(pane);
    if(harnessPane(pane)&&!museFilesOn(pane))return;
    state.filesMode=true;syncFilesPanel();setFileStatus('读取目录…');
    // muse 相对路径：空 = 会话根；容忍用户输入的开头的 / 或 ./
    const rel=muse?String(path??'').replace(/^\/+/, '').replace(/^\.\//,''):path;
    const query=[`hidden=${state.filesHidden?1:0}`];
    if(muse)query.push(`path=${encodeURIComponent(rel)}`);
    else if(path)query.push(`path=${encodeURIComponent(path)}`);
    const seq=(state.filesSeq||0)+1;state.filesSeq=seq;
    try{
      const d=await api(`${filesEndpoint(pane)}?${query.join('&')}`,
        muse?{headers:{'X-Tmuxweb-Muse':'chat'}}:{});
      if(!state.filesMode||pane!==state.selected||seq!==state.filesSeq)return;
      state.filesPane=pane;state.filesData=d;
      state.filesPath=d.path??rel??'';state.filesPicked.clear();
      writeFilesView();showPath(state.filesPath);syncFileSelection();
      if(muse){$('file-host').textContent='会话文件';}
      else{const owner=state.hosts.find(h=>(h.panes||[]).some(x=>x.id===pane));
        $('file-host').textContent=owner?owner.name:pane.includes('~')?'remote':'localhost';}
      $('file-host').hidden=false;
      renderFiles();syncFileSelection();
      setFileStatus(`${(d.entries||[]).length} 项${d.truncated?'（已截断）':''} · ${d.readonly?'账号文件 · 只读':'拖拽文件可上传'}`);
    }catch(e){setFileStatus(e.message);}
  }
  function showPath(path){const field=$('file-path');field.value=path||'';field.title=path||'';field.scrollLeft=field.scrollWidth;}
  function togglePick(path){if(!path)return;if(state.filesPicked.has(path))state.filesPicked.delete(path);else state.filesPicked.add(path);state.filesAnchor=path;syncFileSelection();}
  function selectRange(path){const entries=(state.filesData&&state.filesData.entries)||[];const order=entries.map(entry=>entry.path);const anchor=order.indexOf(state.filesAnchor);const target=order.indexOf(path);if(anchor<0||target<0){togglePick(path);return;}const [from,to]=anchor<target?[anchor,target]:[target,anchor];for(let index=from;index<=to;index+=1)state.filesPicked.add(order[index]);state.filesAnchor=path;syncFileSelection();}
  function syncFileSelection(){const picked=state.filesPicked;const download=$('file-download');if(download)download.title=picked.size?`打包下载选中的 ${picked.size} 项`:'打包下载当前目录';const total=((state.filesData&&state.filesData.entries)||[]).length;const all=total>0&&picked.size===total;const readonly=filesReadonly();$('file-pick-all').hidden=!picked.size||readonly;$('file-pick-all').textContent=all?'取消全选':'全选';$('file-pick-none').hidden=!picked.size||all||readonly;$('file-zip').hidden=!picked.size||museFilesOn();const mkdirBtn=$('file-mkdir');if(mkdirBtn)mkdirBtn.hidden=!museFilesOn()||readonly;const choose=$('file-choose');if(choose)choose.hidden=readonly;const renameBtn=$('file-rename');if(renameBtn)renameBtn.hidden=picked.size!==1||readonly;const deleteBtn=$('file-delete');if(deleteBtn)deleteBtn.hidden=!picked.size||readonly;const zip=$('file-zip');if(zip){zip.disabled=!picked.size;zip.textContent=picked.size?`下载 zip (${picked.size})`:'下载 zip';}document.querySelectorAll('.file-row[data-entry]').forEach(row=>{const on=picked.has(row.dataset.entry);row.classList.toggle('picked',on);const box=row.querySelector('.file-check');if(box){box.checked=on;box.style.display=readonly?'none':'';}});}
  function renderFiles(){const data=state.filesData;if(!data)return;$('file-list').innerHTML=(data.parent!=null?`<button class="file-row" data-dir="${esc(data.parent)}"><span class="file-icon dir"><svg class="ico"><use href="#i-parent"/></svg></span><span class="file-name dir">..</span></button>`:'')+data.entries.map(entry=>{const isDir=entry.type==='dir';return `<button class="file-row${state.filesPicked.has(entry.path)?' picked':''}" data-entry="${esc(entry.path)}" data-type="${esc(entry.type)}"><input class="file-check" type="checkbox" tabindex="-1" aria-label="选择 ${esc(entry.name)}"><span class="file-icon${isDir?' dir':''}"><svg class="ico"><use href="#i-${isDir?'folder':(entry.type==='link'?'link':'file')}"/></svg></span><span class="file-name${isDir?' dir':''}">${esc(entry.name)}</span><span class="file-meta">${isDir?'':formatSize(entry.size)}</span></button>`;}).join('');}
  function downloadFile(path){const href=`${filesEndpoint(state.selected)}/download?path=${encodeURIComponent(path)}`;
    const name=String(path||'').split('/').filter(Boolean).pop()||'文件';
    // 移动端必须先确认：iOS 直接打开下载链接会跳进没返回按钮的预览
    const ask=TmuxDownload.maybe(href,{name,meta:path});
    setFileStatus(`下载 ${name}`);return ask;}
  async function downloadArchive(paths,label){if(!paths.length||!state.selected)return;if(musePane(state.selected)){setFileStatus('会话文件不支持打包下载，请逐个下载');return;}const button=$('file-zip');if(button)button.disabled=true;setFileStatus(`打包 ${label}…`);try{
    if(TmuxDownload.isIOSApp){
      const name=(fileBase(state.filesPath)||'files')+'.zip';
      const saved=await TmuxDownload.maybe(`/api/panes/${encodeURIComponent(state.selected)}/files/zip`,
        {name,zip:{base:state.filesPath||'',paths}});
      setFileStatus(saved?`已分享 ${label}`:'');
      return;
    }
    // 先看能不能走直连（TS/局域网）：让浏览器直接下 zip，不让整个包绕一遍 Cloudflare
    const direct=(window.TmuxTransfer&&TmuxTransfer.zipHref)?await TmuxTransfer.zipHref({pane:state.selected,base:state.filesPath||'',paths:paths}).catch(()=>null):null;
    if(direct){TmuxDownload.maybe(direct,{name:`${((state.filesPath||'files').split('/').filter(Boolean).pop())||'files'}.zip`});setFileStatus(`已交给直连下载：${label}`);return;}
    const response=await fetch(`/api/panes/${encodeURIComponent(state.selected)}/files/zip`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({base:state.filesPath||'',paths:paths})});if(!response.ok){let detail=`HTTP ${response.status}`;try{detail=(await response.json()).detail||detail;}catch{}throw new Error(detail);}const blob=await response.blob();const stem=((state.filesPath||'files').split('/').filter(Boolean).pop())||'files';const url=URL.createObjectURL(blob);TmuxDownload.maybe(url,{name:`${stem}.zip`,meta:formatSize(blob.size)});setTimeout(()=>URL.revokeObjectURL(url),60000);setFileStatus(`已打包 ${label} · ${formatSize(blob.size)}`);}catch(e){setFileStatus(`打包失败：${e.message}`);}finally{if(button)button.disabled=false;syncFileSelection();}}
  // muse 上传：PUT .../files/upload?name=&dir=&offset=&total= 分片
  // （块 ≤4MiB，头 X-Tmuxweb-Muse: chat，完成回 {path,name,size}）。
  // 不复用 TmuxUpload.chunkUrl：它要求完成回 {receipt}（附件协议），
  // 会话文件完成回的是 {path,name,size}。409 带服务端 offset 时对齐续传。
  async function uploadMuseFile(pane,file,directory,onProgress){
    const total=file.size,chunkMax=4*1024*1024;
    let offset=0,guard=0,result=null;
    do{
      if(++guard>Math.ceil(total/chunkMax)+8)throw new Error('上传进度不一致，请重试');
      const end=Math.min(offset+chunkMax,total);
      const query=new URLSearchParams({name:file.name,dir:directory||'',
        offset:String(offset),total:String(total)});
      const response=await fetch(`${harnessEndpoint(pane)}/files/upload?${query}`,
        {method:'PUT',headers:{'X-Tmuxweb-Muse':'chat'},
         body:file.slice(offset,end)});
      const data=await response.json().catch(()=>({}));
      if(response.status===409&&Number.isFinite(Number(data.offset))){
        offset=Number(data.offset);onProgress?.(offset,total);continue;}
      if(!response.ok)throw new Error(data.detail||`HTTP ${response.status}`);
      result=data;
      const acked=Number(data.offset);
      offset=end<total&&Number.isFinite(acked)&&acked>offset?acked:end;
      onProgress?.(offset,total);
    }while(offset<total);
    return result;
  }
  async function uploadFiles(files,directory){
    if(!files.length||!state.selected)return;
    if(filesReadonly()){setFileStatus('账号文件只读，不能上传');return;}
    const pane=state.selected,muse=musePane(pane);
    if(harnessPane(pane)&&!museFilesOn(pane))return;
    for(const file of files){
      setFileStatus(`上传 ${file.name}…`);
      try{
        const onProgress=(done,total)=>setFileStatus(
          `上传 ${file.name} ${total?Math.round(done/total*100):100}%`);
        if(muse&&file.size>32*1024*1024)throw new Error('单个文件不能超过 32 MiB');
        if(muse)await uploadMuseFile(pane,file,directory||'',onProgress);
        else{
          if(!window.TmuxUpload)throw new Error('上传模块未加载');
          await TmuxUpload.upload({pane,dir:directory,name:file.name,file,onProgress});
        }
      }catch(e){setFileStatus(`${file.name}: ${e.message}`);return;}
    }
    setFileStatus(`已上传 ${files.length} 个文件`);
    openFiles(directory??state.filesPath??(muse?'':null));
  }
  // ---- 文件面板：重命名 / 删除 ----
  function fileBase(path){return String(path||'').split('/').filter(Boolean).pop()||String(path||'');}
  function fileEntry(path){const entries=(state.filesData&&state.filesData.entries)||[];return entries.find(entry=>entry.path===path)||null;}

  function fileDialog(options){
    return new Promise(resolve=>{
      const box=$('file-dialog'),input=$('fd-input'),recRow=$('fd-check'),recBox=$('fd-recursive'),ok=$('fd-ok');
      $('fd-title').textContent=options.title||'';
      const names=(options.names||[]).filter(Boolean);
      const choices=options.choices||[];
      let choice=choices.some(item=>item.value===options.choice)
        ? options.choice : choices[0]?.value;
      $('fd-msg').innerHTML=(names.length
        ? `<strong>${names.map(esc).join('、')}</strong>${options.warning?`<span class="fd-warn">${esc(options.warning)}</span>`:''}`
        : esc(options.message||''))
        + choices.map(item=>`<button type="button" data-fd-choice="${esc(item.value)}" aria-pressed="${item.value===choice}"
            style="display:block;width:100%;text-align:left;margin-top:8px;padding:10px 12px;border:1px solid var(--line);border-radius:10px;background:var(--card);color:var(--ink);cursor:pointer;font:inherit">
            <strong>${esc(item.label)}</strong>
            <span style="display:block;margin-top:2px;color:var(--muted);font-size:11.5px">${esc(item.description||'')}</span>
          </button>`
          + (item.select?`<label data-fd-select-wrap="${esc(item.value)}"
              style="display:block;margin:6px 2px 0 12px;font-size:11.5px;color:var(--muted)">${esc(item.select.label||'选择')}
              <select data-fd-select="${esc(item.value)}"
                style="display:block;width:100%;margin-top:4px;padding:8px 10px;border:1px solid var(--line);border-radius:9px;background:var(--card);color:var(--ink);font:inherit">
              ${(item.select.options||[]).map(option=>`<option value="${esc(option.value)}"${option.value===item.select.value?' selected':''}>${esc(option.label)}</option>`).join('')}
              </select></label>`:'')).join('');
      const paintChoices=()=>{
        for(const node of box.querySelectorAll('[data-fd-choice]')){
          const on=node.dataset.fdChoice===choice;
          node.setAttribute('aria-pressed',on?'true':'false');
          node.style.borderColor=on?'var(--accent)':'var(--line)';
          node.style.background=on?'var(--card-hover)':'var(--card)';
          node.style.boxShadow=on?'inset 0 0 0 1px var(--accent)':'none';
        }
        // a choice's select (e.g. which Muse account) shows only
        // while that choice is the selected one
        for(const wrap of box.querySelectorAll('[data-fd-select-wrap]'))
          wrap.style.display=wrap.dataset.fdSelectWrap===choice?'block':'none';
        ok.textContent=choices.find(item=>item.value===choice)?.confirmLabel
          ||options.confirmLabel||'确定';
      };
      for(const select of box.querySelectorAll('[data-fd-select]'))
        select.onchange=()=>{choice=select.dataset.fdSelect;paintChoices();};
      for(const node of box.querySelectorAll('[data-fd-choice]')){
        node.onclick=()=>{choice=node.dataset.fdChoice;paintChoices();};
        node.ondblclick=()=>finish(true);
      }
      paintChoices();
      $('fd-msg').hidden=!options.message && !names.length && !choices.length;
      input.hidden=!options.input;
      if(options.input)input.value=options.value||'';
      recRow.hidden=!options.recursive;
      recBox.checked=!!options.recursive;
      ok.className='dl-btn '+(options.danger?'danger':'primary');
      box.hidden=false;requestAnimationFrame(()=>box.classList.add('on'));
      const finish=accepted=>{
        box.hidden=true;box.classList.remove('on');
        box.onclick=null;box.onkeydown=null;ok.onclick=null;
        box.querySelector('[data-fd="cancel"]').onclick=null;
        resolve(accepted?{ok:true,value:input.value.trim(),recursive:recBox.checked,choice,
          selectValue:box.querySelector(`[data-fd-select="${CSS.escape(choice||'')}"]`)?.value||''}:{ok:false});
      };
      box.querySelector('[data-fd="cancel"]').onclick=()=>finish(false);
      ok.onclick=()=>finish(true);
      box.onclick=event=>{if(event.target===box && options.dismissOnBackdrop!==false)finish(false);};
      box.onkeydown=event=>{
        if(event.key==='Escape'){event.preventDefault();finish(false);}
        // Enter on a choice button selects it (native click); Enter
        // anywhere else confirms with the current (default) choice.
        else if(event.key==='Enter'&&!event.target.closest?.('[data-fd-choice],[data-fd-select]')){
          event.preventDefault();finish(true);}
      };
      setTimeout(()=>{
        if(options.input){
          input.focus();
          const dot=input.value.lastIndexOf('.');           // 只选主名，扩展名留着
          const end=dot>0?dot:input.value.length;
          try{input.setSelectionRange(0,end);}catch{}
        }else ok.focus();
      },30);
    });
  }

  async function renameFile(path){
    if(!path||!state.selected)return false;
    const before=fileBase(path);
    const answer=await fileDialog({title:'重命名',message:path,input:true,value:before,confirmLabel:'重命名'});
    if(!answer.ok)return false;
    const name=answer.value;
    if(!name||name===before)return false;
    try{
      const response=await fetch(`${filesEndpoint(state.selected)}/rename`,{method:'POST',
        headers:filesWriteHeaders(state.selected),body:JSON.stringify({path,name})});
      const data=await response.json().catch(()=>({}));
      if(!response.ok)throw new Error(data.detail||`HTTP ${response.status}`);
      setFileStatus(`已重命名 → ${data.name||name}`);
      state.filesPicked.delete(path);
      await openFiles(state.filesPath);
      return true;
    }catch(error){setFileStatus(`重命名失败：${error.message}`);return false;}
  }

  async function deleteFiles(paths){
    const list=(paths||[]).filter(Boolean);
    if(!list.length||!state.selected)return false;
    const entries=list.map(fileEntry);
    const hasDir=entries.some(entry=>entry&&entry.type==='dir');
    const names=list.map(fileBase);
    const preview=names.slice(0,5).join('、')+(names.length>5?` 等 ${names.length} 项`:'');
    const answer=await fileDialog({title:names.length>1?`删除 ${names.length} 项`:'删除',
      names:names.length>5?[...names.slice(0,5),`等 ${names.length} 项`]:names,
      message:names.slice(0,5).join('、'),warning:'删除后无法恢复。',
      confirmLabel:'删除',danger:true,recursive:hasDir});
    if(!answer.ok)return false;
    try{
      const response=await fetch(`${filesEndpoint(state.selected)}/delete`,{method:'POST',
        headers:filesWriteHeaders(state.selected),body:JSON.stringify({paths:list,recursive:answer.recursive})});
      const data=await response.json().catch(()=>({}));
      if(!response.ok)throw new Error(data.detail||`HTTP ${response.status}`);
      const failed=data.failed||[];
      setFileStatus(failed.length?`已删除 ${(data.deleted||[]).length} 项，${failed.length} 项失败：${failed[0].error||failed[0].path||''}`:`已删除 ${(data.deleted||list).length} 项`);
      list.forEach(path=>state.filesPicked.delete(path));
      await openFiles(state.filesPath);
      return true;
    }catch(error){setFileStatus(`删除失败：${error.message}`);return false;}
  }

  async function mkdirFile(){
    if(!museFilesOn())return;
    const dir=state.filesPath||'';
    const answer=await fileDialog({title:'新建文件夹',
      message:`当前目录：${dir||'根目录'}`,input:true,value:'',
      confirmLabel:'创建'});
    if(!answer.ok)return;
    const name=answer.value;
    if(!name||name.includes('/')){setFileStatus('文件夹名不能为空且不能含 /');return;}
    try{
      const response=await fetch(`${filesEndpoint(state.selected)}/mkdir`,
        {method:'POST',headers:filesWriteHeaders(state.selected),
         body:JSON.stringify({path:dir?`${dir}/${name}`:name})});
      const data=await response.json().catch(()=>({}));
      if(!response.ok)throw new Error(data.detail||`HTTP ${response.status}`);
      setFileStatus(`已创建文件夹 ${name}`);
      await openFiles(dir);
    }catch(error){setFileStatus(`创建失败：${error.message}`);}
  }

  let fileMenuTarget=null;
  function hideFileMenu(){const menu=$('file-menu');if(menu)menu.hidden=true;fileMenuTarget=null;}
  function showFileMenu(x,y,path){
    const menu=$('file-menu');if(!menu)return;
    const entry=fileEntry(path)||{type:'file',path,name:fileBase(path)};
    fileMenuTarget=entry;
    menu.querySelector('[data-fm="open"]').hidden=entry.type!=='dir';
    const previewBtn=menu.querySelector('[data-fm="preview"]');
    if(previewBtn)previewBtn.hidden=!(museFilesOn()&&entry.type!=='dir');
    const downloadBtn=menu.querySelector('[data-fm="download"]');
    downloadBtn.hidden=musePane(state.selected)&&entry.type==='dir';
    const readonly=filesReadonly();
    menu.querySelector('[data-fm="rename"]').hidden=readonly;
    menu.querySelector('[data-fm="delete"]').hidden=readonly;
    downloadBtn.textContent=entry.type==='dir'?'打包下载':'下载';
    menu.hidden=false;
    const width=menu.offsetWidth||140,height=menu.offsetHeight||132;
    menu.style.left=`${Math.round(Math.max(6,Math.min(x,window.innerWidth-width-8)))}px`;
    menu.style.top=`${Math.round(Math.max(6,Math.min(y,window.innerHeight-height-8)))}px`;
  }

  // muse 文件预览走 raw（inline）；pane 点击仍是下载，行为不变。
  function previewFile(path){
    const name=fileBase(path);
    openMarkdownViewer(
      `${filesEndpoint(state.selected)}/raw?path=${encodeURIComponent(path)}`,name);
  }
  function setupFileMenu(){
    const list=$('file-list'),menu=$('file-menu');
    if(!list||!menu)return;
    if(!menu.querySelector('[data-fm="preview"]')){
      const preview=document.createElement('button');
      preview.type='button';preview.dataset.fm='preview';preview.textContent='预览';
      menu.querySelector('[data-fm="download"]').before(preview);
    }
    list.addEventListener('contextmenu',event=>{
      const row=event.target.closest('.file-row[data-entry]');
      if(!row)return;
      event.preventDefault();
      showFileMenu(event.clientX,event.clientY,row.dataset.entry);
    });
    // 触摸：长按 520ms 弹同一个菜单（移动端没有右键）
    let timer=0,origin=null;
    list.addEventListener('pointerdown',event=>{
      if(event.pointerType==='mouse')return;
      const row=event.target.closest('.file-row[data-entry]');
      if(!row)return;
      origin={x:event.clientX,y:event.clientY,path:row.dataset.entry};
      clearTimeout(timer);
      timer=setTimeout(()=>{if(origin)showFileMenu(origin.x,origin.y,origin.path);origin=null;},520);
    },{passive:true});
    const stop=event=>{
      if(event.type==='pointermove'&&origin&&Math.hypot(event.clientX-origin.x,event.clientY-origin.y)<8)return;
      clearTimeout(timer);
      if(event.type!=='pointermove')origin=null;
    };
    ['pointerup','pointercancel','pointermove'].forEach(type=>list.addEventListener(type,stop,{passive:true}));
    menu.addEventListener('click',event=>{
      const button=event.target.closest('[data-fm]');
      if(!button||!fileMenuTarget)return;
      const entry=fileMenuTarget;
      hideFileMenu();
      const action=button.dataset.fm;
      if(action==='open')openFiles(entry.path);
      else if(action==='preview')previewFile(entry.path);
      else if(action==='download'){
        if(entry.type==='dir')downloadArchive([entry.path],entry.name||fileBase(entry.path));
        else downloadFile(entry.path);
      }else if(action==='rename')renameFile(entry.path);
      else if(action==='delete')deleteFiles([entry.path]);
    });
    document.addEventListener('pointerdown',event=>{
      if(!menu.hidden&&!event.target.closest('#file-menu'))hideFileMenu();
    },true);
    document.addEventListener('keydown',event=>{if(event.key==='Escape'&&!menu.hidden)hideFileMenu();});
    list.addEventListener('keydown',event=>{
      const row=event.target.closest('.file-row[data-entry]');
      const picked=[...state.filesPicked];
      const focused=row&&row.dataset.entry;
      if(filesReadonly())return;
      if(event.key==='F2'){
        const path=picked.length===1?picked[0]:focused;
        if(path){event.preventDefault();renameFile(path);}
      }else if(event.key==='Delete'){
        const paths=picked.length?picked:(focused?[focused]:[]);
        if(paths.length){event.preventDefault();deleteFiles(paths);}
      }
    });
  }

  // ---- 侧栏悬停预览：和 home 卡片共用 /assets/pane-preview.js + /api/home 的数据
  // 会话树的行和「最近」的行都绑上；手机（没有 hover）模块本身不绑。
  const previewEntries=new Map();
  const forceSidebarPreview=new URLSearchParams(location.search).has('preview');
  function previewDelay(){
    try{
      const raw=localStorage.getItem('tmux-preview-delay');
      if(raw===null||raw==='')return 2000;
      if(raw==='off')return null;                     // 设置里关掉
      const seconds=Number(raw);                      // 设置里存的是秒：1/2/3
      return Number.isFinite(seconds)&&seconds>=0?seconds*1000:2000;
    }catch{return 2000;}
  }
  async function loadPreviewEntries(){
    if(document.hidden||previewDelay()===null)return;
    try{
      const board=await api('/api/home');
      previewEntries.clear();
      for(const entry of [...(board.favorites||[]),...(board.recent||[])]){
        if(!entry||!entry.pane)continue;
        // 收藏条目带 preview/agent_preview，「最近」条目只有标题：别被后到的空条目覆盖
        const previous=previewEntries.get(entry.pane);
        const richer=previous&&(previous.agent_preview||previous.preview);
        if(richer&&!(entry.agent_preview||entry.preview))continue;
        previewEntries.set(entry.pane,entry);
      }
    }catch{/* 预览是锦上添花，取不到就算了 */}
  }
  function setupPanePreview(){
    if(!window.TmuxPanePreview)return;
    TmuxPanePreview.mount({
      force:forceSidebarPreview,
      data:()=>previewEntries,
      canShow:pane=>!harnessPane(pane)&&pane!==state.selected,
      delay:previewDelay,
      render:text=>markdown(text),
      onChat:pane=>{selectPane(pane,{mode:'chat'});if(isMobile())closeSidebar();},
      onFull:pane=>{location=`/grid?add=${encodeURIComponent(pane)}`;},
      // 会话树里大多数 pane 不在 /api/home 的收藏/最近里：悬停时按需取最后几条消息
      fetch:pane=>api(`/api/panes/${encodeURIComponent(pane)}/transcript?limit=8`)
        .then(data=>TmuxPanePreview.previewFromTranscript(data)),
    });
    if(!TmuxPanePreview.hoverable)return;          // 手机 web 默认关闭（bind 也会再看一次）
    TmuxPanePreview.bind($('pane-list'),{selector:'[data-pane]',paneOf:element=>element.dataset.pane});
    // 账号级偏好（设置面板里改的）覆盖本浏览器一次，之后每页都读 localStorage
    api('/api/prefs').then(data=>{
      applyInterfaceDefaults((data&&data.prefs||{}).interface_defaults);
      const stored=(data&&data.prefs||{}).preview;
      if(stored==='off'||stored==='1'||stored==='2'||stored==='3'){
        try{localStorage.setItem('tmux-preview-delay',stored);}catch{}
      }
    }).catch(()=>{}).then(loadPreviewEntries);
    setInterval(loadPreviewEntries,60_000);
    document.addEventListener('visibilitychange',loadPreviewEntries);
  }

  function setupRecentPreview(){
    // 「最近」块是 recents.js 挂载时生成的，这里等它出现再绑（同一份面板逻辑）
    if(!window.TmuxPanePreview||!TmuxPanePreview.hoverable)return;
    const list=$('recent-list');
    // steadyDelay：最近的行是一行里好几个小块（编号/圆点/标题/时间/动作），
    // 鼠标从编号滑到标题会连跨几个子元素；不加这个，每次跨界都重计延时，
    // 只有把鼠标停在某一个子元素上满 2 秒才出预览。会话树那边保持原样。
    if(list)TmuxPanePreview.bind(list,{selector:'.recent-row',paneOf:element=>element.dataset.row,steadyDelay:true});
  }


  // ---- Git 面板：改动 / 检查点 / 回滚 / worktree -------------------------
  // 后端在 /api/panes/{pane}/git*（见 docs/git-workflow.md）。这里只负责显示和按钮，
  // 所有判断都以服务端返回为准：子节点窗格没有 shell，服务端会回 501 并带一句人话。
  function gitTime(iso){const d=new Date(iso);if(Number.isNaN(d.getTime()))return iso||'';
    const pad=v=>String(v).padStart(2,'0');
    return `${pad(d.getMonth()+1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;}
  function gitUrl(suffix){return `/api/panes/${encodeURIComponent(state.selected)}/git${suffix||''}`;}
  function renderGitPanel(data){
    const panel=$('git-panel');if(!panel)return;
    const title=$('gp-title'),sub=$('gp-sub');
    $('gp-checkpoint').disabled=!data.repo;$('gp-worktree').disabled=!data.repo;
    if(!data.repo){title.textContent='Git';sub.textContent='这个目录不是 git 仓库';}
    else{
      title.textContent=`Git · ${data.branch||'detached'}`;
      const count=(data.changes||[]).length;
      sub.textContent=(count?`${count} 个文件有改动`:'工作区干净')+` · ${data.root}`;
      sub.title=data.root||'';
    }
    const message=$('gp-message');
    if(message&&data.repo&&!message.dataset.touched){message.value=data.suggested_message||'';}
    $('gp-branch').textContent=data.repo&&data.branch?`· ${data.branch}`:'';
    const changes=$('gp-changes'),checkpoints=$('gp-checkpoints');
    $('gp-changes-count').textContent=data.repo?`(${(data.changes||[]).length})`:'';
    if(!data.repo){changes.innerHTML='<li class="gp-empty">不是仓库，没什么可看的</li>';}
    else if(!(data.changes||[]).length){changes.innerHTML='<li class="gp-empty">工作区干净</li>';}
    else{
      changes.innerHTML=data.changes.map(item=>
        `<li data-gp-path="${esc(item.path)}" title="看这个文件的 diff">`
        +`<span class="gp-code">${esc(item.code)}</span>`
        +`<span class="gp-path">${esc(item.path)}</span></li>`).join('');
    }
    const list=data.checkpoints||[];
    if(!list.length){checkpoints.innerHTML='<li class="gp-empty">还没有检查点</li>';}
    else{
      checkpoints.innerHTML=list.map(item=>
        `<li><span class="gp-when">${esc(gitTime(item.at))}</span>`
        +`<span class="gp-path" title="${esc(item.ref)}">${esc(item.sha)}</span>`
        +`<button class="chip-btn" type="button" data-gp-restore="${esc(item.ref)}" title="把工作区退回到这个检查点">回滚</button></li>`).join('');
    }
  }
  async function loadGitPanel(){
    if(!state.selected)return;
    try{renderGitPanel(await api(gitUrl()));}
    catch(error){renderGitPanel({repo:false});$('gp-sub').textContent=error.message||'取不到 git 状态';}
  }
  async function openGitPanel(){
    if(!state.selected){toast('先选一个窗格');return;}
    $('git-panel').hidden=false;
    $('gp-diff-wrap').hidden=true;
    $('gp-commit-result').hidden=true;
    if($('gp-message'))delete $('gp-message').dataset.touched;
    $('gp-changes').innerHTML='<li class="gp-empty">加载中…</li>';
    $('gp-checkpoints').innerHTML='<li class="gp-empty">加载中…</li>';
    await loadGitPanel();
  }
  async function gpCheckpoint(){
    try{
      const result=await api(gitUrl('/checkpoint'),
        {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({label:''})});
      toast(result.created?`已建立检查点 ${String(result.ref).split('/').pop()}`:result.detail,3600);
      loadGitPanel();
    }catch(error){toast(error.message||'建立检查点失败',4000);}
  }
  function gpCommitResult(result){
    const box=$('gp-commit-result');box.hidden=false;
    const bits=[];
    if(result.sha)bits.push(`已提交 ${result.sha}`);
    if(result.pushed)bits.push('已推送');
    if(result.pr_url)bits.push('PR 已开');
    const head=bits.length?bits.join(' · '):'什么都没做';
    box.innerHTML=esc(head)+(result.pr_url?` · <a href="${esc(result.pr_url)}" target="_blank" rel="noopener noreferrer">打开 PR</a>`:'')
      +(result.detail?`<br><span class="gp-result-detail">${esc(result.detail)}</span>`:'');
    box.className='gp-result'+(result.exit?' bad':'');
  }
  async function gpCommit(push, pr){
    if(!state.selected)return;
    const message=($('gp-message').value||'').trim();
    const button=$(pr?'gp-commit-pr':push?'gp-commit-push':'gp-commit');
    const label=button.textContent;button.disabled=true;button.textContent='提交中…';
    try{
      const result=await api(gitUrl('/commit'),{method:'POST',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({message,push:!!push||!!pr,pr:!!pr})});
      gpCommitResult(result);
      await loadGitPanel();
      if(state.filesMode&&state.filesPath)openFiles(state.filesPath);
    }catch(error){
      $('gp-commit-result').hidden=false;$('gp-commit-result').className='gp-result bad';
      $('gp-commit-result').textContent=error.message||'提交失败';
    }finally{button.disabled=false;button.textContent=label;}
  }
  async function gpWorktree(){
    const name=prompt('给这份 worktree 起个名字（会建分支 wt/<名字>）','task');
    if(!name)return;
    try{
      const result=await api(gitUrl('/worktree'),
        {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name})});
      toast(`worktree：${result.path}（分支 ${result.branch}）`,6000);
      loadGitPanel();
    }catch(error){toast(error.message||'worktree 创建失败',4000);}
  }
  const diffReview = window.TmuxDiffReview.mount({api, pane:()=>state.selected, targets:()=>state.panes, label:relayPaneLabel});
  let diffRequest = 0;
  async function gpDiff(base, path){
    const pane = state.selected, request = ++diffRequest;
    const wrap=$('gp-diff-wrap');wrap.hidden=false;
    diffReview.hide();
    $('gp-diff-base').textContent=[base||'(工作区 vs HEAD)',path].filter(Boolean).join(' · ');
    $('gp-diff').textContent='加载中…';
    const params = new URLSearchParams();
    if(base) params.set('base',base);
    if(path) params.set('path',path);
    const url = gitUrl('/diff'+(params.size?'?'+params:''));
    try{
      const data=await api(url);
      if(request!==diffRequest || pane!==state.selected || wrap.hidden)return;
      $('gp-diff').textContent=[data.stat,String(data.patch||'').trim()].filter(Boolean).join('\n\n')
        ||'没有已跟踪文件的差异（未跟踪文件不在 git diff 里，用文件面板看）';
      diffReview.show(pane,url,path,data);
    }catch(error){if(request===diffRequest && pane===state.selected)$('gp-diff').textContent=error.message||'取不到 diff';}
  }
  async function gpRestore(ref){
    if(!confirm(`回滚到检查点 ${String(ref).split('/').pop()}？\n检查点之后新增的未跟踪文件不会被删除。`))return;
    try{
      const data=await api(gitUrl('/restore'),
        {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({ref})});
      const extra=(data.untracked||[]).length?`（${data.untracked.length} 个未跟踪文件保留）`:'';
      toast(data.matches?`已回滚到这个检查点${extra}`:`回滚没完全对上：还有 ${(data.remaining||[]).length} 个文件有差异`,5000);
      loadGitPanel();
      if(state.filesMode&&state.filesPath)openFiles(state.filesPath);
    }catch(error){toast(error.message||'回滚失败',4000);}
  }

  // ---- 排队：agent 正忙时把消息存到服务端，这一轮结束自动发 ---------------
  // 后端是 /api/panes/{pane}/queue（message_queue.py）：持久化，重启不丢；
  // 模式 mode='queue' 等空闲再发，'steer' 先按中断键再发。
  const queueState={items:[],native:null,timer:null,request:0,pane:null};
  function queueUrl(suffix){const id=state.selected;
    return (harnessPane(id)?harnessEndpoint(id):`/api/panes/${encodeURIComponent(id)}`)
      +'/queue'+(suffix||'');}
  function queueHeaders(){return harnessPane(state.selected)
    ?{'Content-Type':'application/json',[harnessHeader(state.selected)]:'chat'}
    :{'Content-Type':'application/json'};}
  function renderQueueStrip(){
    const strip=$('queue-strip');if(!strip)return;
    const items=queueState.items||[];
    // Kimi 自己的队列（它忙的时候直接打进去的消息）：读屏得到，⚡ 就是它的 Ctrl+S。
    const native=queueState.native?.items?.length||queueState.native?.jobs?.length?queueState.native:null;
    const jobs=native?.jobs||[];
    const codex=native?.provider==='codex';
    strip.hidden=!items.length&&!native;
    if(!items.length&&!native){strip.textContent='';return;}
    // Kimi 的 Ctrl+S 把消息送进正在跑的这一轮，不打断；其他 harness 先按中断键再发。
    const pane=state.panes.find(p=>p.id===state.selected)||{};
    const steerNow=pane.capabilities?.steer==='turn'?'发送到当前回合（不打断）':(pane.provider||pane.command)==='kimi'?'立刻送进当前这一轮（Kimi Ctrl+S，不打断）':'打断并立刻发';
    strip.innerHTML=items.map(item=>
      `<span class="qs-item${item.state==='failed'?' failed':''}" title="${esc(item.error||'')}">`
      +`<span class="qs-text">${esc(String(item.text||'').replace(/\s+/g,' ').slice(0,80))}</span>`
      +(item.state==='pending'
        ? `<button type="button" class="qs-btn" data-queue-steer="${esc(item.id)}" title="${item.mode==='steer'?steerNow+'（已是这个模式）':'改成'+steerNow}">${item.mode==='steer'?'⚡':'⇢⚡'}</button>`
        : `<span class="qs-state">${item.uncertain?'发送未确认':item.state==='failed'?'发送失败':item.state==='queued'?'排队中':item.state==='running'?'运行中':'发送中'}</span>`)
      +((item.state==='sending'&&!harnessPane(state.selected))?'':`<button type="button" class="qs-btn" data-queue-cancel="${esc(item.id)}" title="${item.state==='failed'?'移除记录':'取消这条'}">×</button>`)+`</span>`).join('')
      +(jobs.length?`<span class="qs-item native" title="${esc(jobs.map(job=>job.command).join('\n'))}">`
        +`<span class="qs-state">后台 ${jobs.length}${native.more_jobs?'+':''}</span><span class="qs-text">${esc(jobs[0].command)}</span></span>`:'')
      +(native?(native.items||[]).map((text,index)=>
        `<span class="qs-item native" title="在 ${codex?'Codex':'Kimi'} 原生队列中等待">`
        +`<span class="qs-text">${esc(String(text).slice(0,80))}</span>`
        +(index===native.items.length-1
          ?(native.steer
            ?`<button type="button" class="qs-btn" data-queue-native-steer title="立刻送进当前这一轮（Kimi Ctrl+S，不打断）" aria-label="立刻发送 Kimi 队列里的消息">⚡</button>`
            :`<span class="qs-state">${codex?'Codex 排队中':'这一轮结束后发出'}</span>`)
          :'')+`</span>`).join(''):'');
  }
  async function loadQueue(){
    const pane=state.selected,request=++queueState.request;
    const on=!!pane&&capsOf(state.panes.find(x=>x.id===pane)).queue;
    if(queueState.pane!==pane||!on){
      queueState.pane=pane;queueState.items=[];queueState.native=null;renderQueueStrip();
      if(!on)return;
    }
    const data=await api(queueUrl(),{headers:queueHeaders()}).catch(()=>null);
    if(!data||request!==queueState.request||state.selected!==pane)return;
    // muse items carry status queued|running; pane items carry state.
    queueState.items=(data.items||[]).map(item=>item.state?item
      :{...item,state:item.status||'queued'});
    queueState.native=data.native||null;
    renderQueueStrip();
  }
  function scheduleQueuePoll(ms){
    clearTimeout(queueState.timer);
    queueState.timer=setTimeout(()=>{if(state.selected&&!document.hidden)loadQueue().then(()=>scheduleQueuePoll(4000));},ms);
  }
  async function enqueueMessage(text){
    const url=queueUrl();
    const data=await api(url,{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({text,submit:true,mode:'queue'})});
    if(url!==queueUrl())return data;
    await loadQueue();scheduleQueuePoll(2000);
    return data;
  }
  async function setQueueMode(itemId,mode){
    try{await api(queueUrl(`/${encodeURIComponent(itemId)}/mode`),{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify({text:'',mode})});
      await loadQueue();}
    catch(error){toast(error.message||'改不了这条的发送方式',3600);}
  }
  async function cancelQueueItem(itemId){
    try{await api(queueUrl(`/${encodeURIComponent(itemId)}`),{method:'DELETE',headers:queueHeaders()});await loadQueue();}
    catch(error){toast(error.message||'取消失败',3600);}
  }
  // 测试钩子：队列的读取/渲染都在闭包里，外面点不到
  window.TmuxQueue={load:()=>loadQueue(),state:queueState,render:renderQueueStrip};
  function setupQueueStrip(){
    const strip=$('queue-strip');if(!strip)return;
    strip.addEventListener('click',event=>{
      const cancel=event.target.closest('[data-queue-cancel]');
      if(cancel){cancelQueueItem(cancel.dataset.queueCancel);return;}
      const steer=event.target.closest('[data-queue-steer]');
      if(steer){setQueueMode(steer.dataset.queueSteer,'steer');return;}
      const native=event.target.closest('[data-queue-native-steer]');
      if(native){
        native.disabled=true;
        api(queueUrl('/native/steer'),{method:'POST'}).then(()=>toast('已送进 Kimi 当前这一轮',2400),
          error=>toast(error.message||'没能立刻送出',3600)).finally(()=>loadQueue());
      }
    });
  }
  function setupGitPanel(){
    const panel=$('git-panel');if(!panel)return;
    const open=$('git-open');if(open)open.addEventListener('click',openGitPanel);
    function closePanel(){ ++diffRequest; diffReview.hide(); panel.hidden=true; }
    $('gp-close').addEventListener('click',closePanel);
    panel.addEventListener('click',event=>{if(event.target===panel)closePanel();});
    $('gp-checkpoint').addEventListener('click',gpCheckpoint);
    $('gp-worktree').addEventListener('click',gpWorktree);
    $('gp-changes').addEventListener('click',event=>{
      const row=event.target.closest('[data-gp-path]');
      gpDiff('',row?row.dataset.gpPath:'');
    });
    const message=$('gp-message');
    if(message)message.addEventListener('input',()=>{message.dataset.touched='1';});
    $('gp-commit').addEventListener('click',()=>gpCommit(false,false));
    $('gp-commit-push').addEventListener('click',()=>gpCommit(true,false));
    $('gp-commit-pr').addEventListener('click',()=>gpCommit(true,true));
    $('gp-checkpoints').addEventListener('click',event=>{
      const button=event.target.closest('[data-gp-restore]');
      if(button)gpRestore(button.dataset.gpRestore);
    });
    document.addEventListener('keydown',event=>{
      if(event.key==='Escape'&&!panel.hidden){panel.hidden=true;}
    });
  }
  function setupFiles(){$('files-toggle').onclick=()=>{if(!state.filesMode&&harnessPane(state.selected)&&!museFilesOn())return;state.filesMode=!state.filesMode;syncFilesPanel();if(state.filesMode)openFiles(state.filesPane===state.selected?state.filesPath:null);};
    $('file-reload').onclick=()=>{if(state.filesMode)openFiles(state.filesPath);};
    $('file-close').onclick=()=>{state.filesMode=false;syncFilesPanel();};
    $('file-path').addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();const value=$('file-path').value.trim();if(!value){if(museFilesOn()){openFiles('');$('file-path').blur();}else showPath(state.filesPath);return;}openFiles(value);$('file-path').blur();}else if(e.key==='Escape'){showPath(state.filesPath);$('file-path').blur();}});
    $('file-path').addEventListener('focus',()=>{const field=$('file-path');field.scrollLeft=field.scrollWidth;try{field.setSelectionRange(field.value.length,field.value.length);}catch{}});
    $('file-path').addEventListener('blur',()=>{if($('file-path').value!==(state.filesPath||''))showPath(state.filesPath);});
        $('file-pick-all').onclick=()=>{const entries=(state.filesData&&state.filesData.entries)||[];const all=entries.length>0&&state.filesPicked.size===entries.length;state.filesPicked.clear();if(!all)entries.forEach(entry=>state.filesPicked.add(entry.path));syncFileSelection();};
    $('file-pick-none').onclick=()=>{state.filesPicked.clear();state.filesAnchor=null;syncFileSelection();};
    $('file-zip').onclick=()=>downloadArchive([...state.filesPicked],`${state.filesPicked.size} 项`);
    $('file-rename').onclick=()=>{const picked=[...state.filesPicked];renameFile(picked[0]||state.filesAnchor||'');};
    $('file-delete').onclick=()=>deleteFiles([...state.filesPicked]);
    if(!$('file-mkdir')){
      const mkdirBtn=document.createElement('button');
      mkdirBtn.className='chip-btn';mkdirBtn.id='file-mkdir';mkdirBtn.type='button';
      mkdirBtn.textContent='新建文件夹';mkdirBtn.hidden=true;
      mkdirBtn.onclick=()=>mkdirFile();
      $('file-actions').prepend(mkdirBtn);
    }
    setupFileMenu();
    $('file-download').onclick=()=>{const picked=[...state.filesPicked];if(picked.length){downloadArchive(picked,`${picked.length} 项`);return;}if(!state.filesPath)return;downloadArchive([state.filesPath],`${state.filesPath.split('/').filter(Boolean).pop()||'目录'}`);};
    $('file-input').onchange=e=>{const files=Array.from(e.target.files||[]);e.target.value='';if(files.length)uploadFiles(files,state.filesPath||'');};
    $('file-list').onclick=e=>{const row=e.target.closest('.file-row');if(!row)return;
      const box=e.target.closest('.file-check');
      if(box){if(box.checked)state.filesPicked.add(row.dataset.entry);else state.filesPicked.delete(row.dataset.entry);state.filesAnchor=row.dataset.entry;syncFileSelection();return;}
      if(row.dataset.dir!==undefined){if(!(e.ctrlKey||e.metaKey||e.shiftKey))openFiles(row.dataset.dir);return;}
      if(e.shiftKey){selectRange(row.dataset.entry);return;}
      if(e.ctrlKey||e.metaKey){togglePick(row.dataset.entry);return;}
      if(row.dataset.type==='dir'){openFiles(row.dataset.entry);return;}
      if(museFilesOn()&&(textPreviewFile(fileBase(row.dataset.entry))
          ||IMAGE_VIEWER_EXTS.test((row.dataset.entry.split('.').pop()||''))
          ||/\.pdf$/i.test(row.dataset.entry))){
        previewFile(row.dataset.entry);return;}
      downloadFile(row.dataset.entry);};
    const panel=$('file-panel');let depth=0;
    panel.addEventListener('dragenter',e=>{e.preventDefault();depth++;panel.classList.add('dragging');});
    panel.addEventListener('dragover',e=>{e.preventDefault();});
    panel.addEventListener('dragleave',e=>{e.preventDefault();depth=Math.max(0,depth-1);if(!depth)panel.classList.remove('dragging');});
    panel.addEventListener('drop',e=>{e.preventDefault();depth=0;panel.classList.remove('dragging');const files=Array.from(e.dataTransfer.files||[]);if(files.length)uploadFiles(files,state.filesPath||'');});}
  // Filter metadata immediately, then scan recent content in cancellable batches.
  let paneSearchQuery='';
  let contentRun=null;

  function parsePaneSearchTerms(query){return window.TmuxSearch.tokens(query);}
  function paneSearchHaystack(pane,host,prompt){
    const parts=[...(pane.search_aliases||[]),pane.custom_name,pane.title,pane.target,pane.command,pane.provider,pane.id,pane.path,
      pane.workspace,pane.session,pane.window,pane.window_name,host&&host.name,host&&host.id,
      pane.muse_id,pane.muse_name,pane.host_name,pane.account_id,pane.mode,
      pane.group_kind,pane.group_label,
      host&&host.account_id,
      host&&(host.muse_id||(String(host.id||'').startsWith('muse:')?String(host.id).slice(5):''))];
    if(pane.bot_chat)parts.push('Bot',pane.bot_chat,window.TmuxBotSidebar?.cachedName?.(host?.id,pane.bot_chat));
    if(pane.number!=null&&pane.number!==''){parts.push(String(pane.number),(pane.prefix?pane.prefix+'#':'#')+pane.number);}
    if(prompt){parts.push(prompt.title,prompt.hint);
      for(const option of prompt.options||[]){parts.push(option.label,option.description);}
      for(const toggle of prompt.toggles||[]){parts.push(toggle.label);}}
    return parts.map(value=>value==null?'':String(value)).join(' ').toLowerCase();}
  function paneMatchesSearch(pane,host,terms,prompt){
    if(!terms||!terms.length)return true;
    const hay=paneSearchHaystack(pane,host,prompt);
    return terms.every(term=>/^#\d+$/.test(term)?term==='#'+pane.number||pane.search_aliases?.includes(term):window.TmuxSearch.matches(hay,term));}
  function filterHostsForSearch(hosts,terms,needsInput,hits){
    if(!terms||!terms.length)return {hosts:hosts,matched:0};
    let matched=0;const filtered=[];
    for(const host of hosts||[]){
      const panes=(host.panes||[]).filter(pane=>{
        const prompt=needsInput&&needsInput.get?needsInput.get(pane.id):undefined;
        const ok=paneMatchesSearch(pane,host,terms,prompt)||hits?.has(pane.id);
        if(ok)matched++;
        return ok;});
      if(panes.length)filtered.push({...host,panes});}
    return {hosts:filtered,matched};}
  function ownerSession(pane){
    const parts=pane.id.split('~');
    return parts.length===3?parts[1]+'/'+pane.session:pane.session;
  }
  const treePages=new Map();
  let lastTreeQuery='', lastTreeMarkup='';
  function treePage(key, rows, render, budget=120, level='panes', expanded=null) {
    return window.TmuxSidebar.pageRows?.(key, rows, render, treePages, budget, level, expanded) ?? rows.map(row => render(row,budget)).join('');
  }
  function treeDetails(key,label,children,kind,count,extra='',tail='',forceOpen=false,cls='',dshRoot=false){const open=(forceOpen||state.treeOpen.has(key))?' open':'';return `<details class="tree-group tree-${kind}${cls?' '+cls:''}" data-tree="${esc(key)}"${open}${dshRoot?' data-dsh-root':''}><summary${dshRoot?' title="dsh"':''}>${extra}<span class="tree-label">${esc(label)}</span><span class="tree-count">${count}</span>${tail}</summary><div class="tree-children">${children}</div></details>`;}
  let projectView=localStorage.getItem('tw-project-view')==='1', projectMap=new Map(), projectNames=[], projectRead=0;
  let projectsReadAt = 0, mentionProjectsPending = false;
  let expandNewProjects=false, projectLoadError='';
  function ensureMentionProjects(){
    if (mentionProjectsPending || Date.now()-projectsReadAt < 30000) return;
    mentionProjectsPending=true;
    loadProjects().finally(()=>{
      mentionProjectsPending=false;
      if (completeMatch?.kind==='pane') renderInputComplete(true);
    });
  }
  const removingProjectMembers=new Set();
  async function loadProjects(){
    const version=++projectRead;
    if(projectLoadError){projectLoadError='';if(projectView)renderList();}
    try{
      const result=await api('/api/pane-projects');
      if(version!==projectRead)return;
      projectMap=new Map(Object.entries(result.memberships||{}));
      window.TmuxRecents?.setProjects?.(projectMap);
      projectNames=result.names||[];
      if(projectView && expandNewProjects){
        for(const name of ['',...projectNames])state.treeOpen.add('project:'+name);
        saveTree();
      }
      projectsReadAt=Date.now();
      const edit=projectEdit;
      if(edit?.group&&edit.ready&&!edit.busy){
        const members=new Set([...projectMap].filter(([,names])=>names.includes(edit.group)).map(([id])=>id));
        if(members.size!==edit.members.size||[...members].some(id=>!edit.members.has(id))){
          edit.members=members;
          edit.index=null;
          renderGroupEditor(edit);
        }
      }
      if(projectView)renderList();
    }catch(error){
      if(version!==projectRead)return;
      projectLoadError=error.message;
      if(projectView){if(projectsReadAt)showError(error.message);else renderList();}
    }
  }
  const projectStatusRows=new Map();
  const projectPicker=$('project-picker');
  const projectPickerList=$('project-picker-list');
  const projectStatusLabels={pending:'等你',working:'运行中'};
  const projectPickerPages=new Map();
  function renderProjectPicker(){
    const {project,status}=projectPicker.dataset;
    const rows=projectStatusRows.get(project)?.[status]||[];
    const choiceRow=({pane,host})=>{
      const title=paneDisplayName(pane)||pane.session||pane.id;
      const details=[host.name||host.id,pane.number?paneLabel(pane):pane.id];
      if(pane.session && pane.session!==title)details.push(pane.session);
      return `<button type="button" data-choice="${esc(pane.id)}"><strong>${esc(title)}</strong><small>${esc(details.join(' · '))}</small></button>`;
    };
    const html=(window.TmuxSidebar.pageRows?.('/project-picker',rows,choiceRow,projectPickerPages) ?? rows.map(choiceRow).join(''))||'<p>当前没有'+projectStatusLabels[status]+'的会话</p>';
    $('project-picker-title').textContent=(project||'未归入项目')+' · '+projectStatusLabels[status]+'（'+rows.length+'）';
    if(projectPickerList.dataset.sig===html)return;
    const focused=document.activeElement?.dataset.choice;
    projectPickerList.innerHTML=html;
    projectPickerList.dataset.sig=html;
    if(focused){
      const next=[...projectPickerList.children].find(el=>el.dataset.choice===focused);
      (next||$('project-picker-close')).focus({preventScroll:true});
    }
  }
  projectPickerList.onclick=event=>{
    const pageButton=event.target.closest('.tree-page button');
    if(pageButton){
      window.TmuxSidebar.changeTreePage?.(pageButton,projectPickerPages,projectPickerList,renderProjectPicker);
      return;
    }
    const choice=event.target.closest('[data-choice]');
    if(!choice || !state.panes.some(p=>p.id===choice.dataset.choice))return;
    projectPicker.close();
    selectPane(choice.dataset.choice);
  };
  projectPicker.addEventListener('keydown',event=>{
    if(event.key==='Escape')event.stopPropagation(); // Only dismiss the top dialog on mobile.
  });
  function projectTree(hosts, searching){
    projectStatusRows.clear();
    if(!projectsReadAt)return projectLoadError
      ? `<div class="project-load-note" role="status">${esc(projectLoadError)} <button type="button" data-retry-projects>重试</button></div>`
      : '<div class="project-load-note" role="status">正在读取项目…</div>';
    const groups=window.TmuxSidebar.projectGroups(hosts,searching?[]:projectNames,projectMap);
    return treePage('/projects',groups,([name,rows],memberBudget)=>{
      const pending=rows.filter(({pane})=>state.needsInput?.has(pane.id));
      const working=rows.filter(({pane})=>!state.needsInput?.has(pane.id)&&state.paneState?.get(pane.id)==='busy');
      projectStatusRows.set(name,{pending,working});
      const jump=(items,status)=>items.length?`<button type="button" class="project-jump" data-project="${esc(name)}" data-project-status="${status}"${items.length>1?' aria-haspopup="dialog" aria-controls="project-picker"':''}>${items.length} ${projectStatusLabels[status]}</button>`:'';
      const key='project:'+name;
      const expanded=searching||state.treeOpen.has(key);
      const members=expanded?treePage(key,rows,({pane,host})=>{
        const title=paneDisplayName(pane)||pane.session||pane.target;
        const label=esc(paneLabel(pane));
        const ref=esc(window.TmuxSidebar.projectPaneRef(pane,host));
        const action=name
          ? `<button type="button" class="project-manage" data-remove-member="${esc(pane.id)}" data-project="${esc(name)}" title="移出本组" aria-label="从 ${esc(name)} 移出 ${label}" ${removingProjectMembers.has(pane.id)?'disabled':''}><svg class="ico" aria-hidden="true"><use href="#i-trash"/></svg></button>`
          : `<button type="button" class="project-manage" data-edit-pane="${esc(pane.id)}" title="加入项目" aria-label="为 ${label} 选择项目"><svg class="ico" aria-hidden="true"><use href="#i-plus"/></svg></button>`;
        return `<div class="project-pane"><button type="button" class="pane${pane.id===state.selected?' selected':''}" data-pane="${esc(pane.id)}" title="${esc(title)} · ${ref}"><span class="member-line"><span class="pane-state ${esc(state.paneState?.get(pane.id)||'unknown')}"></span><span class="member-scroll">${esc(title)}</span><span class="member-ref">${ref}</span></span>${contentSnippet(pane.id)}</button>${action}</div>`;
      },memberBudget):'';
      const manage=name?`<button type="button" class="project-manage" data-edit-group="${esc(name)}" title="管理成员" aria-label="管理 ${esc(name)} 的成员"><svg class="ico" aria-hidden="true"><use href="#i-members"/></svg></button>`:'';
      return `<details class="project-group" data-tree="${esc(key)}"${searching||state.treeOpen.has(key)?' open':''}><summary><span>${esc(name||'未归入项目')} · ${rows.length}</span>${jump(pending,'pending')}${jump(working,'working')}${manage}</summary>${members}</details>`;
    },120,'projects',([name])=>searching || state.treeOpen.has('project:'+name));
  }
  function setProjectView(on){
    if(projectView!==on)expandNewProjects=false;
    projectView=on;
    localStorage.setItem('tw-project-view',on?'1':'0');
    renderList();
    if(on)loadProjects();
  }
  $('project-view').onclick=()=>setProjectView(true);
  $('host-view').onclick=()=>setProjectView(false);
  function syncProjectTools(){
    if ($('sidebar').classList.contains('browsing-recent') || $('sidebar').classList.contains('browsing-rooms')) return;
    $('project-actions').hidden=!projectView;
    const browsingOther=!$('bot-panel').hidden || $('room-panel')?.hidden === false;
    $('host-view').setAttribute('aria-pressed',String(!projectView && !browsingOther));
    $('project-view').setAttribute('aria-pressed',String(projectView && !browsingOther));
  }
  let projectEdit=null;
  function closeProjectEditor(restoreFocus=true){
    const edit=projectEdit;
    if(!edit)return;
    projectEdit=null;
    $('project-editor').hidden=true;
    $('sidebar').classList.remove('editing-project');
    if(!restoreFocus)return;
    const selector=edit.group?'[data-edit-group='+CSS.escape(edit.group)+']':edit.pane?'[data-edit-pane='+CSS.escape(edit.pane)+']':'#project-create';
    const origin=edit.origin&&list.querySelector('details[data-tree='+CSS.escape(edit.origin)+']');
    const trigger=edit.trigger?.isConnected?edit.trigger:origin?.querySelector(selector)||origin?.querySelector('summary')||list.querySelector(selector)||$('project-create');
    trigger?.focus({preventScroll:true});
  }
  function indexGroupCandidates(edit){
    const rows=[],seen=new Set();
    function append(pane,host,live){
      if(seen.has(pane.id))return;
      seen.add(pane.id);
      const alias=window.TmuxRecents?.nameFor(pane.id)||'';
      const hay=paneSearchHaystack(pane,host)+' '+[alias,host.hostname,pane.index,pane.pane_id].filter(v=>v!=null).join(' ').toLowerCase();
      const title=paneDisplayName(pane)||pane.target||pane.id;
      const location=[host.name||host.id,pane.number?paneLabel(pane):pane.id,pane.target,live?'':'不在当前列表'].filter(Boolean).join(' · ');
      rows.push({id:pane.id,title,location,number:pane.number,aliases:pane.search_aliases,hay,live});
    }
    for(const host of state.hosts)for(const pane of host.panes||[])append(pane,host,true);
    for(const id of edit.members)if(!seen.has(id))append({id},{id:id.includes('~')?id.split('~')[0]:'localhost'},false);
    edit.hosts=state.hosts;
    return rows;
  }
  function renderGroupEditor(edit){
    if(!edit.index||edit.hosts!==state.hosts)edit.index=indexGroupCandidates(edit);
    const terms=parsePaneSearchTerms($('project-filter').value);
    const members=[],candidates=[];
    for(const row of edit.index){
      const member=edit.members.has(row.id);
      if(!member&&!row.live)continue;
      if(terms.every(term=>/^#\d+$/.test(term)?term==='#'+row.number||row.aliases?.includes(term):window.TmuxSearch.matches(row.hay,term))){
        (member?members:candidates).push(row);
      }
    }
    const rows=members.concat(candidates);
    const html=rows.slice(0,edit.limit).map(row=>
      `<div class="project-candidate"><span>${esc(row.title)}<small>${esc(row.location)}</small></span><button type="button" data-member-id="${esc(row.id)}" ${edit.busy?'disabled':''}>${edit.members.has(row.id)?'移出':'加入'}</button></div>`).join('');
    const results=$('project-results');
    const content=html+(rows.length>edit.limit?'<button type="button" data-more-members>显示更多</button>':'');
    if(edit.content!==content){results.innerHTML=content;edit.content=content;}
    $('project-status').textContent=edit.note||(!rows.length?'没有匹配的会话':'');
  }
  async function openProjectEditor(pane=null,group=null,trigger=null){
    const edit={pane,group,trigger,origin:trigger?.closest('details')?.dataset.tree,initial:new Set(),members:new Set(),limit:40};
    projectEdit=edit;
    window.TmuxPanePreview?.hide();
    $('sidebar').classList.add('editing-project');
    $('project-editor').hidden=false;
    $('project-dialog-title').textContent=group?group+' · 成员':pane?'管理 '+paneLabel(state.panes.find(p=>p.id===pane))+' 的分组':'新建项目';
    $('project-name-field').hidden=!!(pane||group);
    $('project-name').value='';
    $('project-name').required=!pane&&!group;
    $('project-filter-field').hidden=!group;
    $('project-filter').value='';
    $('project-options').replaceChildren();
    $('project-options').hidden=!pane;
    $('project-results').replaceChildren();
    $('project-results').hidden=!group;
    $('project-save').hidden=!!group;
    $('project-save').textContent=pane?'保存':'创建';
    $('project-save').disabled=!!(pane||group);
    $('project-cancel').textContent=group?'返回分组':'取消';
    $('project-status').textContent=pane||group?'正在读取项目…':'';
    if(!pane&&!group){$('project-name').focus();return;}
    $('project-dialog-title').focus({preventScroll:true});
    try{
      const data=await api('/api/pane-projects');
      if(projectEdit!==edit)return;
      if(group){
        edit.members=new Set(Object.keys(data.memberships||{}).filter(id=>data.memberships[id].includes(group)));
        edit.ready=true;
        renderGroupEditor(edit);
        return;
      }
      edit.initial=new Set(data.memberships?.[pane]||[]);
      const labels=data.names.map(name=>{
        const label=document.createElement('label'),box=document.createElement('input');
        box.type='checkbox';box.value=name;box.checked=edit.initial.has(name);
        label.append(box,document.createTextNode(name));
        return label;
      });
      $('project-options').replaceChildren(...labels);
      $('project-status').textContent=labels.length?'':'还没有项目，请先新建项目。';
      $('project-save').disabled=!labels.length;
    }catch(error){if(projectEdit===edit)$('project-status').textContent=error.message;}
  }
  $('project-create').onclick=event=>openProjectEditor(null,null,event.currentTarget);
  $('project-cancel').onclick=()=>closeProjectEditor();
  $('project-filter').oninput=()=>{
    const edit=projectEdit;
    if(edit?.group&&edit.ready){edit.limit=40;edit.note='';renderGroupEditor(edit);$('project-results').scrollTop=0;}
  };
  $('project-editor').addEventListener('keydown',event=>{
    if(event.key==='Escape'){event.preventDefault();event.stopPropagation();closeProjectEditor();}
  });
  function patchPaneProjects(id,changes){
    return api('/api/panes/'+encodeURIComponent(id)+'/projects',{method:'PATCH',
      headers:{'Content-Type':'application/json'},body:JSON.stringify(changes)});
  }
  async function removeProjectMember(button){
    const {removeMember:id,project}=button.dataset;
    if(removingProjectMembers.has(id))return;
    removingProjectMembers.add(id);
    const restoreFocus=document.activeElement===button;
    button.disabled=true;
    try{
      await patchPaneProjects(id,{remove:[project]});
      ++projectRead;
      projectMap.set(id,(projectMap.get(id)||[]).filter(name=>name!==project));
      toast('已从「'+project+'」移出');
      if(projectView)loadProjects();
    }catch(error){toast(error.message||'移出失败，请重试',4000);}
    finally{
      removingProjectMembers.delete(id);
      button.disabled=false;
      renderList();
      if(restoreFocus&&projectView&&!projectEdit&&document.activeElement===document.body){
        const group=list.querySelector('[data-tree='+CSS.escape('project:'+project)+']');
        (group?.querySelector('[data-remove-member='+CSS.escape(id)+']')||group?.querySelector('summary'))?.focus({preventScroll:true});
      }
    }
  }
  $('project-results').onclick=async event=>{
    const edit=projectEdit,button=event.target.closest('button');
    if(!edit?.group||!button||edit.busy)return;
    if(button.hasAttribute('data-more-members')){
      const shown=edit.limit;
      edit.limit+=40;
      renderGroupEditor(edit);
      $('project-results').querySelectorAll('[data-member-id]')[shown]?.focus();
      return;
    }
    const id=button.dataset.memberId,remove=edit.members.has(id);
    edit.busy=true;
    for(const control of $('project-results').querySelectorAll('button'))control.disabled=true;
    try{
      const result=await patchPaneProjects(id,remove?{remove:[edit.group]}:{add:[edit.group]});
      ++projectRead;
      projectMap.set(id,result.projects);
      if(result.projects.includes(edit.group))edit.members.add(id);else edit.members.delete(id);
      edit.note=remove?'已移出分组':'已加入分组';
      renderList();
      if(projectEdit!==edit&&projectEdit?.group)loadProjects();
    }catch(error){edit.note=error.message;}
    finally{
      edit.busy=false;
      if(projectEdit===edit){
        edit.content=null;
        const restore=document.activeElement===button||document.activeElement===document.body;
        renderGroupEditor(edit);
        if(restore)$('project-results').querySelector('[data-member-id='+CSS.escape(id)+']')?.focus({preventScroll:true});
      }
    }
  };
  $('project-form').onsubmit=async event=>{
    event.preventDefault();
    const edit=projectEdit;
    if(!edit||edit.group||$('project-save').disabled)return;
    const name=$('project-name').value.trim();
    if(!edit.pane&&!name){$('project-status').textContent='请输入项目名称';return;}
    $('project-save').disabled=true;
    try{
      let message;
      if(edit.pane){
        const selected=new Set([...$('project-options').querySelectorAll('input:checked')].map(box=>box.value));
        const add=[...selected].filter(n=>!edit.initial.has(n)),remove=[...edit.initial].filter(n=>!selected.has(n));
        if(add.length||remove.length)await patchPaneProjects(edit.pane,{add,remove});
        message='已保存会话项目';
      }else{
        const result=await api('/api/pane-projects',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({project:name})});
        message=result.created?'项目已创建':'项目已存在';
      }
      if(projectEdit===edit){closeProjectEditor();setProjectView(true);toast(message);}
      else if(projectView)loadProjects();
    }catch(error){
      if(projectEdit===edit){$('project-status').textContent=error.message;$('project-save').disabled=false;}
    }
  };
  let importedChats=[];
  async function loadImportedChats(){
    try{
      const result=await api('/api/imported-chats',{cache:'no-store'});
      importedChats=result.chats||[];
      renderList();
    }catch(error){console.warn('读取导入的分享失败',error.message);}
  }
  function renderList(){
    if(lastTreeQuery!==paneSearchQuery){treePages.clear();lastTreeQuery=paneSearchQuery;}
    const terms=parsePaneSearchTerms(paneSearchQuery);const searching=terms.length>0;
    const view=searching?filterHostsForSearch(state.hosts,terms,state.needsInput,contentRun?.hits):{hosts:state.hosts,matched:0};
    syncProjectTools();
    if(projectEdit?.group&&projectEdit.ready&&!projectEdit.busy&&projectEdit.hosts!==state.hosts)renderGroupEditor(projectEdit);
    const siblingCounts=new Map();
    const windowId=(host,p)=>JSON.stringify([host,ownerSession(p),p.window]);
    if(searching&&!projectView)for(const host of state.hosts)for(const pane of host.panes||[]){
      const key=windowId(host.id,pane);
      siblingCounts.set(key,(siblingCounts.get(key)||0)+1);
    }
    let html=projectView?projectTree(view.hosts,searching):treePage('/hosts',view.hosts,(host,hostBudget)=>{
      const hostOpen=searching||state.treeOpen.has(host.id);
      const sessions=new Map();
      if(hostOpen)for(const pane of host.panes||[]){
        if(harnessPane(pane.id))continue;
        const session=ownerSession(pane),key=pane.window+':'+(pane.window_name||'');
        if(!sessions.has(session))sessions.set(session,new Map());
        const windows=sessions.get(session);
        if(!windows.has(key))windows.set(key,[]);
        windows.get(key).push(pane);
      }
      const sessionHtml=treePage(host.id,[...sessions],([session,windows],sessionBudget)=>{
        const sessionKey=host.id+'/'+session;
        const windowHtml=searching||state.treeOpen.has(sessionKey)?treePage(sessionKey,[...windows],([windowKey,panes],windowBudget)=>{
      const first=panes[0],label=`${first.window}${first.window_name?': '+first.window_name:''}`;
      const single=panes.length===1 && (!searching||siblingCounts.get(windowId(host.id,first))===1);
      const windowTreeKey=sessionKey+'/'+windowKey;
      const expanded=single||searching||state.treeOpen.has(windowTreeKey);
      const leaves=expanded?treePage(windowTreeKey,[...panes].sort((a,b)=>((state.needsInput&&state.needsInput.has(b.id)?1:0)-(state.needsInput&&state.needsInput.has(a.id)?1:0))),p=>`<button class="pane ${p.id===state.selected?'selected':''}${state.needsInput&&state.needsInput.has(p.id)?' needs-you':''}" data-pane="${esc(p.id)}"><div class="pane-row"><span class="dot ${p.active?'active':''}"></span><span class="pane-num">${paneLabel(p)}</span>${state.needsInput&&state.needsInput.has(p.id)?'<span class="pane-need">等你</span>':''}<span class="pane-target">${single?esc(label):"pane "+esc(p.index)+" · "+esc(p.command)}</span><span class="pane-star ${state.favorites.has(p.id)?'on':''}" data-star="${esc(p.id)}" role="button" tabindex="-1" title="${state.favorites.has(p.id)?'取消收藏':'收藏到主页'}"><svg class="ico"><use href="#i-${state.favorites.has(p.id)?'star-fill':'star'}"/></svg></span><span class="pane-state ${state.paneState.get(p.id)||'unknown'}"></span></div><div class="pane-title">${esc(paneDisplayName(p)||p.window_name||'(无标题)')}</div><div class="pane-meta">${esc(p.path)}</div>${contentSnippet(p.id)}</button>`,windowBudget):'';
      const rename=`<button class="tree-tool tree-rename" type="button" data-rename-window="${esc(first.id)}" data-rename-value="${esc(first.window_name||'')}" title="改窗口名" aria-label="改窗口名"><svg class="ico"><use href="#i-pencil"/></svg></button>`;
      if(single)return `<div class="single-window">${leaves}${rename}</div>`;
      return treeDetails(windowTreeKey,label,leaves,'window',String(panes.length),'',rename,searching);
        },sessionBudget,'windows',([key,panes])=>panes.length===1 || searching || state.treeOpen.has(sessionKey+'/'+key)):'';
      const anchor=windows.values().next().value[0];
      const addPane=`<button class="host-add" type="button" data-new-pane="${esc(anchor.id)}" data-session-host="${esc(host.id)}" data-parent-session="${esc(session)}" data-session-path="${esc(anchor.path||'')}" title="在此会话新建 pane" aria-label="新建 pane"><svg class="ico"><use href="#i-plus"/></svg></button>`;
      return treeDetails(`${host.id}/${session}`,session,windowHtml,'session',`${windows.size} windows`,'',
      `<button class="tree-tool tree-rename" type="button" data-rename-session="${esc(session)}" data-rename-host="${esc(host.id)}" title="改会话名" aria-label="改会话名"><svg class="ico"><use href="#i-pencil"/></svg></button>`+addPane,searching);},hostBudget,'sessions',([name])=>searching || state.treeOpen.has(host.id+'/'+name));
      const firstPath=(host.panes&&host.panes[0]&&host.panes[0].path)||'';
  const chats=hostOpen?(host.panes||[]).filter(p=>dshPane(p.id)||workbuddyPane(p.id)):[];
  const museChats=hostOpen?(host.panes||[]).filter(p=>musePane(p.id)):[];
  // a chat with no message yet is listed only while it is open, under the workspace it joined
  const freshChat=hostOpen&&host.dsh_new?.find(row=>row.id===state.selected);
  if(freshChat)chats.unshift({id:freshChat.id,title:'新对话',workspace_id:freshChat.workspace_id,managed:true,capabilities:{...CAP_TEMPLATES.dsh}});
  const expanded=key=>searching||state.treeOpen.has(key);
  const dshTool=(attr,value,label,icon,extra='')=>`<button class="tree-tool tree-rename dsh-tool" type="button" data-dsh-${attr}="${esc(value)}"${extra} title="${label}" aria-label="${label}"><svg class="ico" aria-hidden="true"><use href="#i-${icon}"/></svg></button>`;
  const museTool=(attr,value,label,icon,extra='')=>`<button class="tree-tool tree-rename muse-tool" type="button" data-muse-${attr}="${esc(value)}"${extra} title="${label}" aria-label="${label}"><svg class="ico" aria-hidden="true"><use href="#i-${icon}"/></svg></button>`;
  // Muse sessions group under a collapsible header per server
  // group （主聊 / Side Chat / 直连 · 账号名） under their host
  // row: online dot, #N, title, rename/archive on hover (same row
  // language as dsh). Headerless rows (older server) stay flat.
  const museOnline=host.status!=='offline';
  const museRow=p=>{
    const museName=p.muse_name||host.name||'Muse';
    const accountMode=p.mode==='account'||isMuseAccountHost(host);
    const row=`<button type="button" class="pane dsh-row muse-row ${p.id===state.selected?'selected':''}" data-pane="${esc(p.id)}" ${p.id===state.selected?'aria-current="page"':''}><span class="dot ${museOnline?'active':'offline'}" title="${esc(museName)}${accountMode?' · 账号原生':''} ${museOnline?'在线':'离线'}"></span>${p.number?`<span class="pane-num">${esc(paneLabel(p))}</span>`:''}<span class="dsh-name">${esc(paneDisplayName(p)||'Muse 对话')}</span>${accountMode?'<span class="muse-mode-badge">账号</span>':''}<span class="pane-star ${state.favorites.has(p.id)?'on':''}" data-star="${esc(p.id)}" role="button" tabindex="-1" title="${state.favorites.has(p.id)?'取消收藏':'收藏到主页'}"><svg class="ico"><use href="#i-${state.favorites.has(p.id)?'star-fill':'star'}"/></svg></span><span class="pane-state ${p.active?'busy':'idle'}"></span></button>`;
    return `<div class="dsh-chat">${row}${museTool('rename-chat',p.id,'改对话名','pencil',` data-muse-title="${esc(p.title||'')}"`)}${museTool('archive-chat',p.id,'归档对话','trash',` data-muse-title="${esc(p.title||'')}"`)}</div>`;
  };
  const museRows=museChats.length?treePage('muse-groups:'+host.id,
    museGroups(museChats),(group,room)=>{
      if(!group.kind&&!group.label)
        return treePage('muse:'+host.id,group.chats,museRow,room);
      const key=museGroupKey(host.id,group);
      const open=searching||!museClosed.has(key);
      return treeDetails(key,group.label||group.kind,
        open?treePage(key,group.chats,museRow,room):'',
        'session',String(group.chats.length),'','',open,'muse-group');
    },hostBudget,'windows',
    group=>searching||(!group.kind&&!group.label)
      ||!museClosed.has(museGroupKey(host.id,group))):'';
  const chatRows=hostOpen?window.TmuxSidebar.dshTree?.(host,chats,hostBudget,treePages,expanded,
    (key,label,count,children,dshRoot,tail)=>treeDetails(key,label,expanded(key)?children():'','session',count,'',tail||'',searching,'',dshRoot),
    p=>{const row=`<button type="button" class="pane dsh-row ${p.id===state.selected?'selected':''}" data-pane="${esc(p.id)}" ${p.id===state.selected?'aria-current="page"':''}>${p.number?`<span class="pane-num">${esc(paneLabel(p))}</span>`:''}<span class="dsh-name">${esc(p.title)}</span><span class="pane-star ${state.favorites.has(p.id)?'on':''}" data-star="${esc(p.id)}" role="button" tabindex="-1" title="${state.favorites.has(p.id)?'取消收藏':'收藏到主页'}"><svg class="ico"><use href="#i-${state.favorites.has(p.id)?'star-fill':'star'}"/></svg></span><span class="pane-state ${p.active?'busy':'idle'}"></span></button>`;
      return p.managed?`<div class="dsh-chat">${row}${dshTool('rename-chat',p.id,'改对话名','pencil',` data-dsh-title="${esc(p.title)}"`)}${dshTool('archive-chat',p.id,'归档对话','trash',` data-dsh-title="${esc(p.title)}"`)}</div>`:row;},
    isWorkBuddyHost(host)||host.id==='workbuddy'?undefined:{root:()=>`<button class="host-add dsh-tool" type="button" data-dsh-new-workspace="${esc(host.id)}" title="添加 dsh 工作区" aria-label="添加 dsh 工作区"><svg class="ico" aria-hidden="true"><use href="#i-plus"/></svg></button>`,
     group:group=>dshTool('rename-workspace',group.id,'改工作区名','pencil',` data-dsh-title="${esc(group.label)}"`)
       +dshTool('remove-workspace',group.id,'移除工作区','trash',` data-dsh-title="${esc(group.label)}" data-dsh-count="${group.chats.length}"`)
       +`<button class="host-add dsh-tool" type="button" data-dsh-new-chat="${esc(group.id)}" data-dsh-key="${esc(group.key)}" title="在此工作区新建对话" aria-label="新建对话"><svg class="ico" aria-hidden="true"><use href="#i-plus"/></svg></button>`})||'':'';
  return treeDetails(host.id,host.name||host.id,museRows+chatRows+sessionHtml,'host',host.listing_state==='unavailable'?'待获取':String((host.panes||[]).length),
    (host.icon==='muse'||isMuseAccountHost(host)
      ?`<span class="host-icon muse-host-icon" role="img" aria-label="Muse 账号" title="Muse 账号">${MUSE_ICON_SVG}</span>`
      :`<span class="host-icon" role="img" aria-label="${host.kind==='fed'?'子节点':host.kind==='chat'?'对话':'服务器'}" title="${host.kind==='fed'?'子节点':host.kind==='chat'?'对话':'服务器'}"><svg class="ico" aria-hidden="true"><use href="#i-${host.kind==='fed'?'node':host.kind==='chat'?'chat':'server'}"/></svg></span>`)
    +`<span class="host-status" title="${esc(host.error || (host.status==='offline'?'连接不可达':'连接可达'))}"></span>`,
    isMuseHost(host)?(isMuseAccountHost(host)?`<button class="host-refresh muse-tool" type="button" data-muse-refresh-account="${esc(museAccountIdOf(host))}" title="刷新 ${esc(host.name||'')} 的 Side Chat 列表" aria-label="刷新 Side Chat 列表"><svg class="ico"><use href="#i-refresh"/></svg></button><button class="host-add muse-tool" type="button" data-muse-edit-account="${esc(museAccountIdOf(host))}" title="编辑账号 ${esc(host.name||'')}" aria-label="编辑账号"><svg class="ico" aria-hidden="true"><use href="#i-pencil"/></svg></button>`:'')+`<button class="host-add muse-tool" type="button" data-muse-new="${esc(host.id)}" data-muse-id="${esc(museIdOf(host))}" data-muse-account-id="${esc(museAccountIdOf(host))}" data-muse-name="${esc(host.name||'Muse')}" title="在 ${esc(host.name||'Muse')} 新建对话" aria-label="在 ${esc(host.name||'Muse')} 新建对话"><svg class="ico" aria-hidden="true"><use href="#i-plus"/></svg></button>`
    :isWorkBuddyHost(host)?`<button class="host-add wb-tool" type="button" data-wb-rename-account="${esc(workbuddyAccountIdOf(host))}" data-wb-name="${esc(host.name||'')}" title="改账户名 ${esc(host.name||'')}" aria-label="改账户名"><svg class="ico" aria-hidden="true"><use href="#i-pencil"/></svg></button><button class="host-add wb-tool" type="button" data-wb-new-task="${esc(workbuddyAccountIdOf(host))}" data-wb-host="${esc(host.id)}" data-wb-name="${esc(host.name||'WorkBuddy')}" title="在 ${esc(host.name||'WorkBuddy')} 新建任务" aria-label="在 ${esc(host.name||'WorkBuddy')} 新建任务"><svg class="ico" aria-hidden="true"><use href="#i-plus"/></svg></button>`
    :host.kind==='chat'?'':`<button class="host-add" type="button" data-new-session="${esc(host.id)}" data-session-path="${esc(firstPath)}"`
    + ` title="在该主机新建 tmux 会话" aria-label="新建 tmux 会话"><svg class="ico"><use href="#i-plus"/></svg></button>`
    + `<button class="host-refresh" type="button" data-refresh-host="${esc(host.id)}"`
    + ` title="刷新这台主机的 pane 列表" aria-label="刷新主机"><svg class="ico"><use href="#i-refresh"/></svg></button>`,searching,
    // status comes from the cheap ping; a failed pane listing keeps the last
    // list on the row, so mark it instead of pretending these are live panes
    (host.status==='offline'?'offline ':'')+(host.stale?'stale':''));},120,'hosts',host=>searching || state.treeOpen.has(host.id));
    const imports=projectView?[]:importedChats.filter(chat=>terms.every(term=>window.TmuxSearch.matches((chat.name+' '+chat.url).toLowerCase(),term)));
    if(imports.length){
      const links=searching||state.treeOpen.has('imported-chats')?treePage('/imports',imports,chat=>`<a class="imported-chat" href="${esc(chat.url)}" referrerpolicy="no-referrer" title="${esc(chat.name)}"><svg class="ico" aria-hidden="true"><use href="#i-link"/></svg><span>${esc(chat.name)}</span></a>`,20):'';
      html+=treeDetails('imported-chats','导入的分享',links,'imports',String(imports.length),'','',searching);
    }
    if(projectPicker.open)renderProjectPicker();
    const countEl=$('pane-search-count');
    if(countEl){
      countEl.hidden=!searching;
      if(searching){
        const progress=contentRun?.pending?' · 正在查正文…':'';
        const unread=contentRun?.unread?' · '+contentRun.unread+' 个会话未完整搜索':'';
        countEl.textContent=`命中 ${view.matched+imports.length} 个`+progress+unread;
      }
    }
    if(searching&&!view.matched&&!imports.length){
      const label=contentRun?.pending?'正在搜索聊天记录…':contentRun?.unread?'已查内容没有匹配':'没有匹配的会话';
      if(lastTreeMarkup!==label){lastTreeMarkup=label;list.innerHTML='<div class="tree-empty">'+label+'</div>';}
      return;}
    // replacing an identical tree swallows clicks and resets the scroll position
    if(lastTreeMarkup!==html){lastTreeMarkup=html;list.innerHTML=html;}
    if(window.TmuxRecents){TmuxRecents.markActive(state.selected||null);}}
  function closeConnections(keepTerminal){
    closeHarnessStream();
    stopCapture();
    hideLoadCard();
    clearReadRecovery();
    cancelTranscriptRead();
    if (earlierRead) {
      earlierRead.abort();
      earlierRead = null;
      state.loadingEarlier = false;
      syncEarlierBar();
    }
    cancelScheduledTranscriptRender();stopLiveTail();state.termPending='';state.viewportFitTimers.forEach(clearTimeout);state.viewportFitTimers=[];if(state.termWs){state.termWs.close();state.termWs=null;}if(state.transcriptTimer){clearTimeout(state.transcriptTimer);state.transcriptTimer=null;}if(state.resizeObserver){state.resizeObserver.disconnect();state.resizeObserver=null;}if(!keepTerminal&&state.xterm){state.xterm.dispose();state.xterm=null;state.fit=null;$('terminal-host').innerHTML='';}}
  let sessionCatalogRequest=0;
  function syncBotFields(){
    const picker=$('session-bot'), choice=picker.value, creating=choice==='new';
    const agent=$('session-agent'), option=picker.selectedOptions[0];
    $('session-bot-name-field').hidden=!creating;
    $('session-bot-name').required=creating;
    $('session-path-field').hidden=!!choice;
    agent.disabled=!!choice && !creating;
    for(const item of agent.options){
      item.disabled=!!choice && !item.dataset.botAgent;
    }
    if(agent.disabled)agent.value=option.dataset.agent||'';
    else if(creating && !agent.selectedOptions[0]?.dataset.botAgent)
      agent.value=Array.from(agent.options).find(item=>item.dataset.botAgent)?.value||'';
    const anchor=$('session-dialog').dataset.anchor;
    $('session-name-label').textContent=choice?'分 Chat 名称（可选）':anchor?'窗口名称（可选）':'会话名称';
    $('session-name').required=!anchor && !choice;
    $('session-name').placeholder=choice?'默认使用工具名':anchor?'默认使用工具名或 shell':'my-agent';
    syncAgentHint();
  }
  async function loadSessionAgents(hostId){const select=$('session-agent'), request=++sessionCatalogRequest;
    const picker=$('session-bot');
    picker.replaceChildren(new Option('普通会话',''));
    picker.disabled=false;
    $('session-permissions').hidden=true;
    $('session-full-access').checked=true;
    select.dataset.launchPermissions='';
    $('session-bot-field').hidden=true;
    select.disabled=false;
    $('session-kimi-mode').hidden=true;$('session-kimi-chat').dataset.agent='';$('session-kimi-chat').value='';
    select.innerHTML='<option value="">无（普通 shell）</option>';$('session-args-field').hidden=true;$('session-args').value='';
    try{const data=await api(`/api/hosts/${encodeURIComponent(hostId)}/agents`);
      if(state.sessionHost!==hostId || request!==sessionCatalogRequest)return;
      select.dataset.launchPermissions=(data.launch_permissions||[]).join(' ');
      select.dataset.structuredChat=(data.structured_chat || (data.kimi_chat ? ['kimi'] : [])).join(' ');
      for(const agent of data.agents||[]){const option=document.createElement('option');option.value=agent.name;
        option.textContent=agent.label||agent.name;option.dataset.path=agent.path||'';
        if(data.bot_agents?.includes(agent.name))option.dataset.botAgent='1';
        select.appendChild(option);}
      const anchorId=$('session-dialog').dataset.anchor;
      const anchorPane=state.panes.find(p=>p.id===anchorId);
      if(data.bot_agents?.length && (!anchorId || anchorPane?.bot_chat)){
        if(data.allow_bot_create!==false)picker.add(new Option('＋ 新建 Bot','new'));
        for(const bot of data.bots||[]){
          const option=new Option(bot.name+' · '+bot.agent,bot.id);
          option.dataset.agent=bot.agent;
          option.dataset.home=bot.home;
          picker.add(option);
        }
        $('session-bot-field').hidden=false;
        if(anchorPane?.bot_chat){picker.value=anchorPane.bot_chat.split('/')[0];picker.disabled=true;}
      }
      syncBotFields();
      syncAgentHint();
      select.dataset.count=String((data.agents||[]).length);
      if(!(data.agents||[]).length){const option=document.createElement('option');option.value='';option.disabled=true;
        option.textContent='这台主机没检测到 agent';select.appendChild(option);}
    }catch(error){select.dataset.count='0';}}
  // 会话界面选择：目录内 harness（含 codex 与插件新增）默认「沿用默认」
  // （设置页的每 harness 默认，提交 interface_mode:""），选原生/结构化即
  // 单次覆盖。
  function syncAgentHint(){
    $('session-bot-tools').hidden=$('session-bot').value!=='new'||$('session-agent').value!=='hermes';
    const select=$('session-agent');const option=select.options[select.selectedIndex];
    const agent=select.value;
    const supportsPermissions=!!agent && (select.dataset.launchPermissions||'').split(' ').includes(agent);
    $('session-permissions').hidden=!supportsPermissions;
    const path=(option&&option.dataset.path)||'';const hint=$('session-agent-hint');
    const local=(state.sessionHost||'localhost')==='localhost';
    const managedChat=!!agent && (select.dataset.structuredChat || '').split(' ').includes(agent) && local;
    const harness=INTERFACE_HARNESSES.includes(agent);
    // hermes 两种界面都保留终端，不在 structured_chat 名单里，本机即可选发送方式
    const showInterface=local && (harness ? (agent==='hermes'||managedChat) : managedChat);
    const modeSelect=$('session-kimi-chat');
    if(modeSelect.dataset.agent!==agent){
      // 换了 agent 就回到「沿用默认」，不把上一个 harness 的覆盖带过来
      modeSelect.dataset.agent=agent;
      modeSelect.replaceChildren(...(harness
        ? [new Option('沿用默认',''),new Option(interfaceModeLabel(agent,'native'),'native'),
           new Option(interfaceModeLabel(agent,'structured'),'structured')]
        : [new Option('终端','terminal'),new Option('结构化 Chat + 终端','acp')]));
      modeSelect.value=harness?'':'terminal';
    }
    if(harness){
      const fallback=modeSelect.querySelector('[value=""]');
      if(fallback)fallback.textContent=
        `沿用默认（${interfaceModeLabel(agent,interfaceDefaults[agent])}）`;
    }
    $('session-kimi-mode').hidden=!showInterface;
    const effective=!showInterface?'native'
      :harness?(modeSelect.value||interfaceDefaults[agent])
      :(modeSelect.value==='acp'?'structured':'native');
    const agyChat=showInterface && agent==='agy' && effective==='structured';
    $('session-args').placeholder=agyChat?'--conversation ID（留空新建）':'--model sonnet …';
    // 结构化 claude/kimi/codex 不吃启动参数；agy 要 --conversation，hermes 终端照常
    $('session-args-field').hidden=!agent ||
      (showInterface && effective==='structured' && agent!=='agy' && agent!=='hermes');
    if($('session-bot').value)$('session-args-field').hidden=true;
    if($('session-bot').value){
      const home=$('session-bot').selectedOptions[0]?.dataset.home;
      hint.textContent=(home?'Bot home：'+home+'。':'')+'每个分 Chat 使用并信任自己的工作目录。';
      hint.hidden=false;return;
    }
    if(agyChat){hint.textContent='需先在本机运行 agy 登录。填写 --conversation ID 可续聊。';hint.hidden=false;return;}
    let text=path?`将运行：${option.textContent} · ${path}`+(supportsPermissions?'。指定工作目录并留空启动参数时，自动信任该目录。':''):'';
    if(showInterface&&agent==='hermes')
      text+=(text?'。':'')+'网关发送保留 Hermes 终端，斜杠命令仍走终端。';
    hint.textContent=text;hint.hidden=!text;}
  function openSessionDialog(hostId,path,anchor='',session=''){
    state.sessionHost=hostId;
    $('session-dialog').dataset.anchor=anchor;
    $('session-dialog').dataset.chatId=Array.from(crypto.getRandomValues(new Uint8Array(12)), b=>b.toString(16).padStart(2,'0')).join('');
    $('session-bot-skills').checked=$('session-bot-mcp').checked=true;
    $('session-bot-name').value='';
    $('session-bot-name').required=false;
    $('session-bot-name-field').hidden=true;
    $('session-path-field').hidden=false;
    $('session-dialog-title').textContent=anchor?'新建 pane':'新建 tmux 会话';
    $('session-name-label').textContent=anchor?'窗口名称（可选）':'会话名称';
    $('session-name').required=!anchor;
    $('session-name').placeholder=anchor?'默认使用工具名或 shell':'my-agent';
    const host=state.hosts.find(item=>item.id===hostId);
    $('session-host-label').textContent=`主机：${host?host.name:hostId}`+(anchor?' · '+session:'');$('session-name').value='';$('session-path').value=path||'';
    $('session-status').textContent='';$('session-create').disabled=false;loadSessionAgents(hostId);
    loadInterfaceDefaults();
    if(typeof $('session-dialog').showModal==='function')$('session-dialog').showModal();else $('session-dialog').setAttribute('open','');
    $('session-name').focus();}
  let launchingPane=null;
  async function submitSessionForm(){const hostId=state.sessionHost||'localhost';const anchor=$('session-dialog').dataset.anchor;
    const handoffCb=state.handoffCreate;
    const botChoice=$('session-bot').value;
    const name=$('session-name').value.trim()||((anchor || botChoice)?($('session-agent').value||'shell'):'');
    if(!name){$('session-status').textContent='请填写会话名称';return;}
    const agent=$('session-agent').value;
    if(botChoice && !agent){$('session-status').textContent='本机尚未安装该 harness';return;}
    if(state.handoffCreate && !agent && !botChoice){
      $('session-status').textContent='交接目标必须是 harness 会话，请选择 Agent（纯 shell 不能作为目标）';return;}
    const bot=botChoice ? {chat_id:$('session-dialog').dataset.chatId,
      ...(botChoice==='new'?{bot_name:$('session-bot-name').value.trim(),
        inherit_skills:$('session-bot-skills').checked,inherit_mcp:$('session-bot-mcp').checked}:{bot_id:botChoice})} : {};
    $('session-create').disabled=true;$('session-status').textContent='正在创建会话…';
    try{const result=await api(anchor?`/api/panes/${encodeURIComponent(anchor)}/windows`:'/api/sessions',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({host:hostId,name,...bot,path:botChoice?'':$('session-path').value.trim(),
        ...(!$('session-permissions').hidden?{full_access:$('session-full-access').checked}:{}),
        ...(!$('session-permissions').hidden && !botChoice && $('session-path').value.trim() &&
          ($('session-args-field').hidden || !$('session-args').value.trim())?{trust_workspace:true}:{}),
        agent,agent_args:$('session-args-field').hidden?'':$('session-args').value.trim(),
        // "" = 沿用设置页的每 harness 默认；native/structured = 本次覆盖。
        interface_mode:INTERFACE_HARNESSES.includes(agent)&&!$('session-kimi-mode').hidden
          ?$('session-kimi-chat').value:'',
        structured_chat:false})});
      state.treeOpen.add(hostId);if(result.session&&result.session.session)state.treeOpen.add(`${hostId}/${result.session.session}`);
      if(handoffCb && handoffCb!==state.handoffCreate)return;
      state.handoffCreate=null;
      $('session-dialog').close();
      const fresh=result.panes?.[0];
      const host=state.hosts.find(item=>item.id===hostId);
      if(fresh && host){
        const created=new Map(result.panes.map(pane=>[pane.id,pane]));
        for(const id of created.keys()){
          state.transcripts.delete(id);
          window.TmuxPaneCache?.forgetTranscript?.(id);
        }
        applyHosts({hosts:state.hosts.map(item=>item!==host?item:{...host,
          panes:[...(host.panes||[]).filter(pane=>!created.has(pane.id)),...created.values()]})});
        launchingPane=agent?{id:fresh.id,agent,until:Date.now()+60000}:null;
        if(handoffCb){handoffCb(fresh.id,{created:true});}
        else selectPane(fresh.id);
      }else if(!anchor){
        // Created but no pane reported: identify the exact
        // session on the exact host, polling briefly for a
        // delayed inventory. The handoff dialog's token
        // decides whether this late result still applies;
        // never substitute another pane.
        const findCreated=()=>state.panes.find(item=>item.host_id===hostId && item.session===result.session.session);
        await refreshHost(hostId);
        let pane=findCreated();
        for(let attempt=0;handoffCb&&!pane&&attempt<6;attempt++){
          await new Promise(resolve=>setTimeout(resolve,700));
          await refreshHost(hostId);
          pane=findCreated();
        }
        if(pane){
          launchingPane=agent?{id:pane.id,agent,until:Date.now()+60000}:null;
          if(handoffCb){handoffCb(pane.id,{created:true});}
          else selectPane(pane.id);
        }else if(handoffCb){handoffCb(null,{created:true,session:result.session.session});}
      }else if(handoffCb){handoffCb(null,{created:true,session:result.session.session});}
      const bits=[anchor?`已在 ${result.session.session} 新建 pane`:`已创建会话 ${result.session.session}`];
      if(result.session.created_dir)bits.push('已新建目录');
      if(result.session.command)bits.push(result.session.command);
      toast(bits.join(' · '));
    }catch(error){$('session-status').textContent=`创建失败：${error.message}`;}
    finally{$('session-create').disabled=false;}}
  function openPaneCloseDialog(){const id=state.selected;if(!id)return;
    const pane=state.panes.find(item=>item.id===id)||{};
    $('pane-close-sub').textContent=[pane.number?`#${pane.number}`:'',pane.target||id,
      pane.command?`· ${pane.command}`:''].filter(Boolean).join(' ');
    $('pane-close-status').textContent='';$('pane-close-confirm').disabled=false;
    if(typeof $('pane-close-dialog').showModal==='function')$('pane-close-dialog').showModal();
    else $('pane-close-dialog').setAttribute('open','');
    $('pane-close-cancel').focus();}
  // 模型选择：按 provider 分组、可折叠（Hermes 一个 config 里常有好几组）。
  // 默认当前模型所在组展开、其余折叠；用户手动折叠/展开过的 provider
  // 按 provider 记在 localStorage，之后以记住的状态为准。搜索时的临时
  // 展开不写记忆，清空搜索恢复记住的状态。
  const MODEL_GROUP_FOLD_KEY='tmuxweb.model-group-fold';
  function modelGroupFoldMemory(){
    try{const data=JSON.parse(localStorage.getItem(MODEL_GROUP_FOLD_KEY)||'{}');
      return data&&typeof data==='object'&&!Array.isArray(data)?data:{};}catch{return {};}}
  function rememberModelGroupFold(provider,open){
    if(!provider)return;
    try{const memory=modelGroupFoldMemory();memory[provider]=!!open;
      localStorage.setItem(MODEL_GROUP_FOLD_KEY,JSON.stringify(memory));}catch{}}
  function isCurrentModelGroup(group){
    return group.provider===modelState.currentProvider ||
      (!!modelState.current && group.models.includes(modelState.current) &&
       (!modelState.currentProvider || group.synthetic));}
  function defaultOpenModelGroups(groups){
    const memory=modelGroupFoldMemory();
    return new Set(groups.filter(group=>
      typeof memory[group.provider]==='boolean'
        ? memory[group.provider] : isCurrentModelGroup(group))
      .map(group=>group.provider));}
  let modelState={groups:[],current:'',currentProvider:'',pickerOnly:false,open:new Set()};
  function modelLabel(){const name=(modelState.current||'选择模型')+(modelState.current&&modelState.currentEffort?' · '+modelState.currentEffort:'');
    return modelState.currentProvider?`${modelState.currentProvider} · ${name}`:name;}
  function renderModelMenu(){
    $('model-current').textContent=modelLabel();
    const host=$('model-groups');host.innerHTML='';
    if(modelState.nativePicker || modelState.pickerOnly){
      const button=document.createElement('button');
      button.type='button';button.className='model-item';
      button.textContent='打开原生模型菜单';
      button.onclick=()=>switchModel('','');
      host.appendChild(button);if(modelState.pickerOnly)return;}
    // Codex takes a reasoning level with the model; offer the levels the current model accepts.
    const levels=(modelState.efforts||{})[modelState.current]||[];
    if(levels.length){
      const row=document.createElement('div');row.className='model-efforts';row.setAttribute('role','group');row.setAttribute('aria-label','推理强度');
      const tag=document.createElement('span');tag.textContent='推理强度';row.appendChild(tag);
      for(const level of levels){
        const pick=document.createElement('button');
        pick.type='button';pick.className='model-effort'+(level===modelState.currentEffort?' is-current':'');
        pick.textContent=level;pick.dataset.effort=level;
        if(level===modelState.currentEffort)pick.setAttribute('aria-pressed','true');
        pick.onclick=event=>{event.stopPropagation();switchModel(modelState.current,'',level);};
        row.appendChild(pick);}
      host.appendChild(row);}
    if(!modelState.groups.length){
      const empty=document.createElement('div');empty.className='model-empty';
      empty.textContent='这个 provider 没有返回模型列表';host.appendChild(empty);}
    for(const group of modelState.groups){
      const wrap=document.createElement('div');
      wrap.className='model-group'+(modelState.open.has(group.provider)?' open':'');
      wrap.dataset.provider=group.provider;
      const head=document.createElement('button');
      head.type='button';head.className='model-group-head';
      head.setAttribute('aria-expanded',String(modelState.open.has(group.provider)));
      head.innerHTML=`<svg class="ico model-caret"><use href="#i-chevron"/></svg><span>${esc(group.provider+(modelState.source==='host_cache'?' · 主机缓存':modelState.source==='aliases'?' · 常用别名':''))}</span><span class="count">${group.models.length}</span>`;
      // 重绘会把被点的节点从文档里摘掉，若不拦住冒泡，外面那层"点别处就关"会当成点了外面
      head.onclick=event=>{event.stopPropagation();
        const open=!modelState.open.has(group.provider);
        if(open)modelState.open.add(group.provider);
        else modelState.open.delete(group.provider);
        rememberModelGroupFold(group.provider,open);
        renderModelMenu();
        filterModels($('model-filter').value);};
      wrap.appendChild(head);
      const items=document.createElement('div');items.className='model-group-items';
      for(const model of group.models){
        const item=document.createElement('button');
        item.type='button';item.className='model-item'+((model===modelState.current||model===modelState.currentPreset)&&(group.provider===modelState.currentProvider||group.synthetic)?' is-current':'');
        item.dataset.model=model;item.dataset.provider=group.provider;item.textContent=model;
        item.onclick=event=>{event.stopPropagation();switchModel(model,group.provider);};
        items.appendChild(item);}
      wrap.appendChild(items);host.appendChild(wrap);}
    if(harnessPane(state.selected)||state.panes.find(p=>p.id===state.selected)?.provider==='agy')return;
    const custom=document.createElement('button');
    custom.type='button';custom.className='model-item';custom.style.paddingLeft='8px';
    custom.textContent='自定义模型 id…';custom.onclick=()=>{
      const value=(prompt('模型 id（会发给 agent 的 /model 命令）')||'').trim();
      if(value)switchModel(value,modelState.currentProvider||'');};
    host.appendChild(custom);
  }
  function filterModels(query){const q=(query||'').trim().toLowerCase();
    for(const group of $('model-groups').querySelectorAll('.model-group')){
      let shown=0;
      for(const item of group.querySelectorAll('.model-item')){
        const hit=!q||window.TmuxSearch.contains(item.textContent.toLowerCase(),q);
        item.style.display=hit?'':'none';if(hit)shown++;}
      group.style.display=shown?'':'none';
      // 搜索时临时展开命中组；清空后恢复记住的折叠状态（不写记忆）
      group.classList.toggle('open',q?shown>0:modelState.open.has(group.dataset.provider));
      group.querySelector('.model-group-head')
        ?.setAttribute('aria-expanded',String(group.classList.contains('open')));}}
  let interfaceModeVersion=0;
  // blockers 归一化：服务端给 {queue,pending_calls,resend,hook_approval}，
  // 也容忍数组/字符串形态，免得契约演进时 UI 静默吞掉阻止原因。
  function interfaceBlockers(info){
    const raw=info?.blockers,out=[];
    const push=(key,text)=>out.push({key,text});
    if(Array.isArray(raw)){
      for(const item of raw){
        if(!item)continue;
        if(typeof item==='string')push(item,item);
        else push(String(item.kind||item.type||item.code||'blocker'),
          String(item.message||item.detail||item.label||item.kind||item.type||JSON.stringify(item)));}
      return out;}
    if(raw&&typeof raw==='object'){
      if(raw.queue)push('queue',`排队消息 ${raw.queue} 条尚未发送`);
      if(raw.pending_calls)push('pending_calls','有待答请求或委派任务未结清');
      if(raw.resend)push('resend','有消息正在重试发送');
      if(raw.hook_approval)push('hook_approval','终端里有待批准的请求');
      if(raw.draft)push('draft','终端里有未发送草稿');
      for(const [key,value] of Object.entries(raw)){
        if(!value||['queue','pending_calls','resend','hook_approval','draft'].includes(key))continue;
        push(key,`${key}=${value}`);}
      return out;}
    if(typeof raw==='string'&&raw)push(raw,raw);
    return out;}
  const interfaceHasDraft=blockers=>
    blockers.some(b=>/draft|草稿/i.test(b.key+' '+b.text));
  async function showInterfaceMode(open){
    const version=++interfaceModeVersion,id=state.selected;
    document.querySelector('#model-menu [data-chat-interface]')?.remove();
    document.querySelector('#model-menu [data-chat-interface-note]')?.remove();
    const pane=state.panes.find(p=>p.id===id);
    const provider=pane?.provider;
    if(!open||!MODE_SWITCH_HARNESSES.includes(provider))return;
    const url=`/api/panes/${encodeURIComponent(id)}/${provider}-mode`;
    let info=null,error=null;
    try{info=await api(url);}catch(e){error=e;}
    if(version!==interfaceModeVersion||state.selected!==id||$('model-menu').hidden)return;
    const button=document.createElement('button');
    button.id=provider+'-interface';button.dataset.chatInterface=provider;
    button.type='button';button.className='model-item';
    const note=document.createElement('div');
    note.className='model-empty';note.dataset.chatInterfaceNote=provider;
    if(error||!info||!['native','structured'].includes(info.mode)){
      button.disabled=true;button.textContent='界面模式读取失败';
      note.textContent=(error&&error.message)||'服务端没有返回当前模式';
      $('model-filter').after(note);note.before(button);return;}
    knownInterfaceModes.set(id,{provider,mode:info.mode});
    if(info.revision!=null)paneInterfaceRevisions.set(id,info.revision);
    paintPaneHeader(state.panes.find(p=>p.id===id));
    const current=interfaceModeLabel(provider,info.mode);
    const next=info.mode==='structured'?'native':'structured';
    const nextLabel=interfaceModeLabel(provider,next);
    if(info.switching){
      button.disabled=true;button.textContent=`当前${current} · 正在切换…`;
      note.textContent='另一端正在切换这个会话的界面，等它完成后再操作。';
    }else if(info.eligible===false){
      // 不可切换也要明示当前模式和原因（如 agy 运行中、非本机托管会话）
      button.disabled=true;button.textContent=`当前${current}（不可切换）`;
      note.textContent=info.reason||'当前启动方式不支持切换';
    }else{
      button.textContent=`当前${current} · 切换到${nextLabel}`;
      button.title=provider==='hermes'?'保留当前终端，切换消息发送方式'
        :'重启 '+INTERFACE_NAMES[provider]+' 并续接当前会话';
      button.onclick=event=>{event.stopPropagation();
        if(id===state.selected)openInterfaceSwitchDialog(id,provider);};
      const blockers=interfaceBlockers(info);
      if(blockers.length)
        note.textContent='切换前需处理：'+blockers.map(b=>b.text).join('；');
    }
    $('model-filter').after(button);
    if(note.textContent)button.after(note);
  }
  // 模式切换确认：切换前重新 GET 拿 {mode,revision,blockers}，有 blockers 时
  // 让用户选等排队完成 / 取消队列 / 放弃，草稿明确警告，绝不静默丢。
  let interfaceSwitch=null,interfaceSwitchWired=false;
  function wireInterfaceSwitch(){
    if(interfaceSwitchWired)return;interfaceSwitchWired=true;
    $('interface-mode-abandon').onclick=()=>{
      if(interfaceSwitch?.busy)return;$('interface-mode-dialog').close();};
    $('interface-mode-confirm').onclick=()=>submitInterfaceSwitch('reject');
    $('interface-mode-wait').onclick=()=>submitInterfaceSwitch('wait');
    $('interface-mode-cancel-queue').onclick=()=>submitInterfaceSwitch('cancel');
    $('interface-mode-dialog').addEventListener('cancel',event=>{
      if(interfaceSwitch?.busy)event.preventDefault();});
    $('interface-mode-dialog').addEventListener('close',()=>{
      if(!interfaceSwitch?.busy)interfaceSwitch=null;});
  }
  async function openInterfaceSwitchDialog(id,provider){
    wireInterfaceSwitch();
    if(interfaceSwitch?.busy)return;
    openModelMenu(false);
    let info;
    try{info=await api(`/api/panes/${encodeURIComponent(id)}/${provider}-mode`);}
    catch(error){toast(`读取当前模式失败：${error.message}`,4500);loadPanes(true);return;}
    if(state.selected!==id)return;
    if(!info||!['native','structured'].includes(info.mode)){
      toast('服务端没有返回当前模式',4500);return;}
    knownInterfaceModes.set(id,{provider,mode:info.mode});
    if(info.revision!=null)paneInterfaceRevisions.set(id,info.revision);
    if(info.switching||info.eligible===false){
      toast(info.switching?'另一端正在切换这个会话的界面':(info.reason||'当前启动方式不支持切换'),4500);
      loadPanes(true);return;}
    interfaceSwitch={id,provider,info,busy:false,status:''};
    renderInterfaceSwitch();
    const dialog=$('interface-mode-dialog');
    if(typeof dialog.showModal==='function'&&!dialog.open)dialog.showModal();
    else dialog.setAttribute('open','');
    $('interface-mode-abandon').focus();
  }
  function renderInterfaceSwitch(){
    const sw=interfaceSwitch;if(!sw)return;
    const {id,provider,info}=sw;
    const next=info.mode==='structured'?'native':'structured';
    const current=interfaceModeLabel(provider,info.mode);
    const nextLabel=interfaceModeLabel(provider,next);
    $('interface-mode-title').textContent=
      `切换到${nextLabel}`;
    $('interface-mode-sub').textContent=
      `${INTERFACE_NAMES[provider]} · 当前${current} → ${nextLabel}`;
    $('interface-mode-hint').textContent=info.eligible===false
      ?(info.reason||'当前启动方式不支持切换')
      :provider==='hermes'
        ?'保留 Hermes 终端，普通消息改用'+nextLabel+'。斜杠命令仍走终端。'
        :'将重启此窗格的 '+INTERFACE_NAMES[provider]+' 并续接原对话。';
    const blockers=interfaceBlockers(info);
    const list=$('interface-mode-blockers');
    list.replaceChildren(...blockers.map(b=>{
      const item=document.createElement('li');item.textContent=b.text;return item;}));
    list.hidden=!blockers.length;
    // 草稿警告：终端草稿可能随重启丢失；本页输入框草稿保留、不静默丢
    const warnings=[];
    if(interfaceHasDraft(blockers))
      warnings.push('终端里有未发送草稿：切换可能丢失它，不会替你保存。建议放弃切换，先处理草稿。');
    const localDraft=(state.selected===id?input.value:state.drafts.get(id))||'';
    if(localDraft.trim())
      warnings.push('输入框里有未发送草稿：切换不会删除它，会保留在本页输入框里。');
    const draftEl=$('interface-mode-draft');
    draftEl.textContent=warnings.join(' ');
    draftEl.hidden=!warnings.length;
    const blocked=blockers.length>0,eligible=info.eligible!==false&&!info.switching;
    $('interface-mode-confirm').hidden=blocked||!eligible;
    $('interface-mode-wait').hidden=!blocked||!eligible;
    const cancelBtn=$('interface-mode-cancel-queue');
    cancelBtn.hidden=!blocked||!eligible;
    const hasQueue=blockers.some(b=>b.key==='queue');
    cancelBtn.disabled=sw.busy||!hasQueue;
    cancelBtn.title=hasQueue?'只取消尚未发送的排队消息，其他阻止项仍需处理'
      :'没有排队消息可取消，其他阻止项需等它完成或放弃切换';
    for(const btn of [$('interface-mode-confirm'),$('interface-mode-wait'),
                      $('interface-mode-abandon')])btn.disabled=sw.busy;
    $('interface-mode-status').textContent=sw.status||'';
  }
  async function submitInterfaceSwitch(onBusy){
    const sw=interfaceSwitch;if(!sw||sw.busy)return;
    const {id,provider,info}=sw;
    const next=info.mode==='structured'?'native':'structured';
    const nextLabel=interfaceModeLabel(provider,next);
    sw.busy=true;
    sw.status=onBusy==='wait'?'正在等排队完成，完成后自动切换…'
      :onBusy==='cancel'?'正在取消队列并切换…':'正在切换…';
    renderInterfaceSwitch();
    try{
      const result=await api(`/api/panes/${encodeURIComponent(id)}/${provider}-mode`,
        {method:'POST',headers:{'Content-Type':'application/json'},
         body:JSON.stringify({mode:next,session:info.session,child:info.child,
           revision:info.revision??null,on_busy:onBusy})});
      knownInterfaceModes.set(id,{provider,mode:result?.mode||next});
      if(result?.revision!=null)paneInterfaceRevisions.set(id,result.revision);
      sw.busy=false;interfaceSwitch=null;
      $('interface-mode-dialog').close();
      toast('已切换到'+nextLabel,2600);
      if(state.selected===id){
        paintPaneHeader(state.panes.find(p=>p.id===id));
        refreshTranscript(id,{force:true,refresh:true});}
      loadPanes(true);
    }catch(error){
      sw.busy=false;
      if(error.status===409){
        // 显示服务端原因并刷新：重读 mode/revision/blockers 后可重新选择
        sw.status=`切换被拒绝（409）：${error.message}。已刷新当前状态，可重新选择。`;
        toast(error.message,4500);
        loadPanes(true);
        if(state.selected===id)refreshTranscript(id,{force:true,refresh:true});
        try{
          const fresh=await api(`/api/panes/${encodeURIComponent(id)}/${provider}-mode`);
          if(fresh&&['native','structured'].includes(fresh.mode)){
            sw.info=fresh;
            knownInterfaceModes.set(id,{provider,mode:fresh.mode});
            if(fresh.revision!=null)paneInterfaceRevisions.set(id,fresh.revision);
            if(state.selected===id)paintPaneHeader(state.panes.find(p=>p.id===id));}
        }catch{/* 保留旧状态，状态行已说明原因 */}
      }else{
        sw.status=`切换失败：${error.message}`;
      }
      if(interfaceSwitch===sw&&$('interface-mode-dialog').open)renderInterfaceSwitch();
    }
  }
  // Reuse the live actions so file selection keeps its user gesture and
  // permission changes take effect even while the panel is open.
  const composerPlus=$('composer-plus'),composerTools=$('composer-tools');
  function toolsOpen(){return composerPlus.getAttribute('aria-expanded')==='true';}
  function closeComposerTools(restore=false){
    if(!toolsOpen())return;
    composerPlus.setAttribute('aria-expanded','false');
    if(restore)composerPlus.focus({preventScroll:true});
  }
  function toolButtons(){
    return [...composerTools.querySelectorAll('button:not(:disabled)')].filter(b=>b.getClientRects().length);
  }
  composerPlus.onclick=e=>{
    if(toolsOpen()){closeComposerTools(true);return;}
    if(!$('model-menu').hidden)openModelMenu(false);
    composerPlus.setAttribute('aria-expanded','true');
    if(!e.detail)toolButtons()[0]?.focus({preventScroll:true});
  };
  composerPlus.parentElement.addEventListener('keydown',e=>{
    if(!toolsOpen() && e.target!==composerPlus)return;
    if(e.key==='Escape'){e.preventDefault();closeComposerTools(true);return;}
    if(!['ArrowDown','ArrowUp','Home','End'].includes(e.key))return;
    e.preventDefault();
    if(!toolsOpen())composerPlus.click();
    const buttons=toolButtons(),i=buttons.indexOf(e.target),n=buttons.length;
    const index=e.key==='Home'?0:e.key==='End'?n-1:e.key==='ArrowDown'?(i+1)%n:i<=0?n-1:i-1;
    buttons[index]?.focus();
  });
  // Close before dispatch so the model picker can measure its own anchor.
  composerTools.addEventListener('click',e=>{
    if(e.target.closest('#attach,#tr-chat-options,#model-toggle'))closeComposerTools(true);
  },true);
  function dismissComposerTools(e){
    if(toolsOpen()&&!composerPlus.contains(e.target)&&!composerTools.contains(e.target))closeComposerTools();
  }
  document.addEventListener('pointerdown',dismissComposerTools,true);
  document.addEventListener('focusin',dismissComposerTools,true);
  matchMedia('(max-width:760px)').addEventListener('change',()=>closeComposerTools());

  function openModelMenu(open){
    void showInterfaceMode(open);
    const menu=$('model-menu'),toggle=$('model-toggle');
    menu.hidden=!open;toggle.setAttribute('aria-expanded',open?'true':'false');
    if(open){$('model-filter').value='';filterModels('');
      menu.style.removeProperty('--menu-offset');
      const rect=menu.getBoundingClientRect();
      const offset=Math.max(8-rect.left, Math.min(0, window.innerWidth-8-rect.right));
      if(offset)menu.style.setProperty('--menu-offset', Math.round(offset)+'px');
      $('model-filter').focus({preventScroll:true});}
  }
  function applyModels(data){const current=(data.current||'').trim();
    modelState={groups:[],current,currentProvider:(data.current_provider||data.provider_label||'').trim(),
      pickerOnly:!!data.picker_only,nativePicker:!!data.native_picker,source:data.catalog_source,open:new Set(),
      currentPreset:data.current_preset||'',currentEffort:data.current_effort||'',efforts:data.efforts||{}};
    const groups=(data.groups||[]).filter(group=>(group.models||[]).length);
    modelState.groups=groups.length?groups:
      (data.presets||[]).length?[{provider:modelState.currentProvider||'模型',models:data.presets,synthetic:true}]:[];
    modelState.open=defaultOpenModelGroups(modelState.groups);
    renderModelMenu();}
  function resetPaneModels(id){
    state.modelsToken=(state.modelsToken||0)+1;
    modelState={groups:[],current:'',currentProvider:'',pickerOnly:false,open:new Set()};
    openModelMenu(false);
    const pane=state.panes.find(item=>item.id===id);
    const caps=capsOf(pane);
    $('model-pick-wrap').hidden=!caps.model_label;
    const toggle=$('model-toggle');
    toggle.disabled=!caps.model_switch;
    toggle.title=caps.model_switch?'切换这个 agent 使用的模型':'当前模型（只读）';
    const model=pane?.model;
    $('model-current').textContent=caps.model_switch?'选择模型'
      :[model?.provider,model?.model,model?.effort].filter(Boolean).join(' · ')
        ||pane?.provider||'模型';
  }
  const modelReads=new Map();
  function modelCacheKey(id){
    const pane=state.panes.find(item=>item.id===id);
    return JSON.stringify([id,pane?.pane_pid||'',pane?.provider||'',pane?.command||'',pane?.path||'']);
  }
  async function loadPaneModels(id){
    if(!id)return;
    const token=++state.modelsToken, key=modelCacheKey(id), cache=window.TmuxPaneCache;
    const cached=cache?.readModels(key), host=$('model-groups');
    if(cached)applyModels(cached);
    else host.textContent='正在读取模型…';
    let pending=modelReads.get(key);
    if(!pending){
      pending=api((dshPane(id)||workbuddyPane(id))?dshEndpoint(id)+'/models':'/api/panes/'+encodeURIComponent(id)+'/models').finally(()=>modelReads.delete(key));
      modelReads.set(key,pending);
    }
    try{
      const data=await pending;
      if(id!==state.selected||token!==state.modelsToken)return;
      cache?.saveModels(key,data);
      // 折叠状态在 localStorage 里，applyModels 会按记忆/默认重算，
      // 缓存先画再换新数据不会把用户刚折叠的组又展开
      if(!cached || JSON.stringify(cached)!==JSON.stringify(data))applyModels(data);
      filterModels($('model-filter').value);
    }catch(error){
      if(id!==state.selected||token!==state.modelsToken)return;
      if([401,403,404,422].includes(error.status)){
        cache?.saveModels(key,null);
        resetPaneModels(id);
      }
      if(!cached || [401,403,404,422].includes(error.status))host.textContent='读取失败：'+error.message;
      else {const note=document.createElement('div');note.className='model-empty';note.textContent='暂时无法更新，显示缓存模型';host.append(note);}
    }
  }
  async function switchModel(model,provider,effort=''){const id=state.selected;if(!id)return;
    openModelMenu(false);
    const body=model?{model,provider:provider||'',...(effort?{effort}:{})}:{};
    if(dshPane(id)||workbuddyPane(id)){
      // the harness records the choice itself; it applies from the next step
      if(!model||!provider)return;
      try{const chosen=await api(dshEndpoint(id)+'/model',{method:'POST',
          headers:{'Content-Type':'application/json',[harnessHeader(id)]:'chat'},body:JSON.stringify({model,provider})});
        if(id!==state.selected)return;
        window.TmuxPaneCache?.saveModels(modelCacheKey(id),null);
        rememberModelGroupFold(provider,true);
        applyModels({...chosen,provider:harnessOf(id),catalog_source:'provider'});
        toast(`已切换到 ${chosen.current_provider} · ${chosen.current}，从下一步开始生效`,2600);
      }catch(error){toast(`切换模型失败：${error.message}`,5200);}
      return;
    }
    try{const result=await api(`/api/panes/${encodeURIComponent(id)}/model`,{method:'POST',
        headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
      if(id!==state.selected)return;
      window.TmuxPaneCache?.saveModels(modelCacheKey(id),null);
      if(result.command==='/model'){
        setTimeout(()=>{if(state.selected!==id||state.mode!=='chat')return;
          if($('inspect-interaction').hidden)$('chat-reply-panel').dispatchEvent(new Event('open-reply'));
          else window.TmuxPrompt?.inspect(()=>state.mode==='chat'&&!harnessPane(state.selected)?state.selected:null);},500);
      }
      if(result.status==='applied'){
        // the CLI confirmed it: show the new model now, then read the list again
        if(provider)rememberModelGroupFold(provider,true);
        modelState.current=model;modelState.currentPreset='';if(result.effort)modelState.currentEffort=result.effort;
        renderModelMenu();
        toast(`已切换到 ${model}${result.effort?' · '+result.effort:''}${result.saved_default?'；'+(modelState.label||'agent')+' 同时把它存成了新会话的默认模型':''}`,result.saved_default?4200:2400);
        loadPaneModels(id);
      }else toast(result.command==='/model'?'已在 agent 里打开模型菜单，用方向键选':`已发送：${result.command}（终端还没有确认，请看一下 agent 的回应）`,3600);
    }catch(error){toast(`切换模型失败：${error.message}`,5200);}}
  async function closeSelectedPane(){const id=state.selected;if(!id)return;
    const button=$('pane-close-confirm');button.disabled=true;$('pane-close-status').textContent='正在关闭…';
    try{const result=await api(`/api/panes/${encodeURIComponent(id)}`,{method:'DELETE'});
      $('pane-close-dialog').close();closeConnections();state.selected=null;paintChatTitle();rememberPane(null);paintChatLanding();
      $('message-shell').hidden=true;$('empty').style.display='grid';$('input').disabled=true;$('send').disabled=true;
      $('selected-number').hidden=true;
      if(!result.session_alive){$('selected-title').textContent='选择一个会话';$('selected-sub').textContent='窗格已关闭，会话也随之结束';}
      state.wantedPane=null;
      await loadPanes();
      // 刚关掉的那个 pane 不能被“自动恢复”选中：同一个会话还有别的 pane 就落到它上面
      const stale=!state.selected||state.selected===id||!state.panes.some(p=>p.id===state.selected);
      if(stale){const sibling=state.panes.find(p=>p.session===result.session&&p.id!==id);
        if(sibling)selectPane(sibling.id);
        else{state.selected=null;paintChatTitle();closeConnections();paintChatLanding();
          $('selected-title').textContent='选择一个会话';$('selected-number').hidden=true;
          $('selected-sub').textContent=result.session_alive?'窗格已关闭':'窗格已关闭，会话也随之结束';
          $('message-shell').hidden=true;$('empty').style.display='grid';
          $('input').disabled=true;$('send').disabled=true;syncFavButton();}}
      toast(`已关闭 ${result.pane}${result.session_alive?'，会话仍在':'，会话也随之结束'}`);
    }catch(error){$('pane-close-status').textContent=`关闭失败：${error.message}`;}
    finally{button.disabled=false;}}
  // Muse egress approval cards (CLI egress.approvals): pending
  // approvals for the selected account chat render above the
  // composer; buttons are exactly the server decision_options.
  const APPROVAL_LABELS={allow:'允许',allow_once:'允许一次',
    allow_always:'始终允许',deny:'拒绝',deny_once:'拒绝一次',
    deny_always:'始终拒绝',approve:'批准',reject:'拒绝'};
  let museApprovalTimer=null,museApprovalBusy=false;
  async function refreshMuseApprovals(){
    const box=$('muse-approvals');
    if(!box)return;
    if(!musePane(state.selected)){box.hidden=true;box.innerHTML='';return;}
    const sid=state.selected.slice(5);
    try{
      const data=await api(
        `/api/muse/chats/${encodeURIComponent(sid)}/approvals`);
      if(state.selected!=='muse:'+sid)return;
      const pending=(data.pending||[]).filter(a=>a.is_actionable!==false);
      if(!pending.length){box.hidden=true;box.innerHTML='';return;}
      box.innerHTML=pending.map(a=>{
        const meta=[a.method,a.host,a.path].filter(Boolean).join(' ');
        const buttons=(a.decision_options||[]).map(d=>
          `<button type="button" class="muse-approval-btn ${/deny|reject/.test(d)?'deny':'allow'}" data-approval="${esc(a.approval_id)}" data-decision="${esc(d)}">${esc(APPROVAL_LABELS[d]||d)}</button>`).join('');
        return `<div class="muse-approval-card"><div class="muse-approval-title">授权请求</div>`
          +(a.purpose?`<p class="muse-approval-purpose">${esc(a.purpose)}</p>`:'')
          +(meta?`<div class="muse-approval-meta">${esc(meta)}</div>`:'')
          +`<div class="muse-approval-actions">${buttons}</div></div>`;
      }).join('');
      box.hidden=false;
    }catch(_error){ /* keep last card; next poll retries */ }
  }
  document.addEventListener('click',event=>{
    const btn=event.target.closest('[data-approval]');
    if(!btn||museApprovalBusy||!musePane(state.selected))return;
    museApprovalBusy=true;
    const sid=state.selected.slice(5);
    btn.closest('.muse-approval-card')
      ?.querySelectorAll('button').forEach(b=>{b.disabled=true;});
    api(`/api/muse/chats/${encodeURIComponent(sid)}/approvals/`
        +`${encodeURIComponent(btn.dataset.approval)}/decide`,
      {method:'POST',
       headers:{'Content-Type':'application/json','X-Tmuxweb-Muse':'chat'},
       body:JSON.stringify({decision:btn.dataset.decision})})
      .then(()=>{setSendState('授权已提交','ok');refreshMuseApprovals();})
      .catch(error=>{showError(error.message||'授权提交失败');
        refreshMuseApprovals();})
      .finally(()=>{museApprovalBusy=false;});
  });
  museApprovalTimer=setInterval(refreshMuseApprovals,15000);
  $('transcript').addEventListener('click',event=>{
    const widgetBtn=event.target.closest('[data-muse-widget]');
    if(widgetBtn){
      event.preventDefault();
      if(widgetBtn.disabled||!musePane(state.selected))return;
      const sid=state.selected.slice(5);
      const row=state.transcriptMessages?.find(
        msg=>msg.id===widgetBtn.closest('article')?.dataset.id);
      const group=widgetBtn.closest('.muse-widget-options');
      group?.querySelectorAll('button').forEach(b=>{b.disabled=true;});
      widgetBtn.classList.add('chosen');
      // Optimistic user bubble + 生成中 at click time, like a
      // composer send: the respond round-trip (upstream two-step)
      // and the reply generation must not look like a dead click.
      // reconcilePending swaps the bubble for the server user row
      // when it lands; the server state frame owns 生成中 from
      // the respond on.  Failure rolls all of it back.
      const pane=state.selected;
      const optionText=widgetBtn.textContent.trim();
      harnessState={running:true,state:'running',
        since:Date.now()/1000,label:'生成中'};
      const localId=optionText?addOptimisticMessage(optionText):null;
      if(!localId){state.waiting=true;state.waitingSince=Date.now()/1000;syncProgress();}
      api(`/api/muse/chats/${encodeURIComponent(sid)}/widget/respond`,
        {method:'POST',
         headers:{'Content-Type':'application/json','X-Tmuxweb-Muse':'chat'},
         body:JSON.stringify({widget_id:widgetBtn.dataset.museWidget,
           option_index:Number(widgetBtn.dataset.optionIndex),
           assistant_message_id:row?.remoteId||null})})
        .then(result=>{
          // Match the bubble to the text upstream actually took,
          // so reconciliation pairs it with the server user row.
          const pending=localId&&state.pendingMessages.get(localId);
          if(pending&&result?.selected_text
              &&result.selected_text!==pending.text){
            pending.text=result.selected_text;renderTranscriptNow();
          }
          if(localId)setOptimisticStatus(localId,'sent');
          setSendState('已发送选项','ok');
        })
        .catch(error=>{
          group?.querySelectorAll('button').forEach(b=>{b.disabled=false;});
          widgetBtn.classList.remove('chosen');
          if(localId)state.pendingMessages.delete(localId);
          if(state.selected===pane){
            harnessState={running:false,state:'',since:null,label:''};
            state.waiting=false;state.waitingSince=null;
            renderTranscriptNow();syncProgress();
          }
          showError(error.message||'选项发送失败');
        });
      return;
    }
    const delivery=event.target.closest('[data-delivery-index]');
    if(delivery && dshPane(state.selected)){
      const row=state.transcriptMessages.find(msg=>msg.id===delivery.closest('article')?.dataset.id);
      if(row)openDelivery(row,Number(delivery.dataset.deliveryIndex),delivery);
      return;
    }
    const dismiss=event.target.closest('[data-tr-dismiss]');
    if(dismiss){
      const id=dismiss.dataset.trDismiss,pending=state.pendingMessages.get(id);
      if(pending?.pane===state.selected&&pending.direct&&['translate-failed','failed'].includes(pending.status)){
        state.pendingMessages.delete(id);renderTranscriptNow();
      }
      return;
    }
    const resend=event.target.closest('[data-resend]');
    if(resend){event.preventDefault();resendPending(resend.dataset.resend);return;}
    const translate=event.target.closest('[data-translate]');
    if(translate){event.preventDefault();translation?.show(translate);return;}
    const messageCopy=event.target.closest('[data-msg-copy]');
    if(messageCopy){
      const text=state.messageText?.get(messageCopy.dataset.msgCopy);
      if(!text)toast('没有可复制的内容');
      else copyText(text,messageCopy);
      return;
    }
    const quote=event.target.closest('[data-msg-quote]');
    if(quote){quoteMessage(quote);return;}
    // 再次发送（借自 Open WebUI 的 regenerate/edit）：只把原文填回输入框，
    // 不自动发送——用户可改完再回车，避免对 agent 重复执行同一条指令。
    const messageResend=event.target.closest('[data-msg-resend]');
    if(messageResend){const text=(state.messageText&&state.messageText.get(messageResend.dataset.msgResend))||'';if(!text||!state.selected||input.disabled)return;input.value=text;input.dispatchEvent(new Event('input'));input.focus();input.setSelectionRange(input.value.length,input.value.length);return;}
    const localLink=event.target.closest('a[href]');
    if(localLink&&looksLikeMarkdownLink(localLink)&&!event.metaKey&&!event.ctrlKey&&!event.shiftKey){
      event.preventDefault();openMarkdownViewer(localLink.getAttribute('href'),localLink.textContent.trim()||'');return;}
    handleBlockAction(event);
  });
  function handleBlockAction(event){
    const button=event.target.closest('[data-block-copy],[data-block-source]');
    if(!button)return;
    const wrap=button.closest('.block-wrap');
    if(!wrap)return;
    if(button.hasAttribute('data-block-copy'))copyText(wrap.dataset.kind==='table'?wrap.dataset.tsv:wrap.dataset.source,button);
    else toggleBlockSource(wrap,button);
  }
  function paneCwd(){const pane=state.panes.find(item=>item.id===state.selected);return pane&&pane.path?pane.path.replace(/\/+$/,''):'';}
  function fileLinkHref(raw,baseCwd){const value=String(raw||'').trim();if(!value)return '';
    // real URLs and in-page anchors stay untouched
    if(/^(?:https?:|mailto:|tel:|data:|blob:|javascript:|#)/i.test(value))return value;
    if(value.startsWith('//'))return value;
    let path=value;
    if(/^file:\/\//i.test(path))path=path.slice(7).replace(/^localhost/i,'');
    // marked percent-encodes hrefs, so undo that before touching the filesystem
    try{if(/%[0-9A-Fa-f]{2}/.test(path))path=decodeURIComponent(path);}catch(_error){}
    // editors link to "file.md:3685": keep the file, drop the line/column suffix
    if(!/^[A-Za-z]:[\\/]/.test(path))path=path.replace(/^(.*?):\d+(?::\d+)?$/,(match,file)=>file||match);
    const cwd=baseCwd!==undefined?baseCwd:paneCwd();
    if(/^~\//.test(path)&&cwd)path=cwd.replace(/[^/]*$/,'')+path.slice(2);
    const absolute=path.startsWith('/')||/^[A-Za-z]:[\\/]/.test(path);
    if(!absolute){if(!cwd)return value;path=cwd+'/'+path;}
    if(!state.selected)return value;
    return `/api/panes/${encodeURIComponent(state.selected)}/files/raw?path=${encodeURIComponent(path)}`;}
  // 消息里的路径（/a/b、~/x、report.md）后处理成链接：目录 → 左侧文件面板，文件 → 下载，
  // markdown → 预览（带下载按钮）。实现在 /assets/path-links.js。
  function fileDownloadHref(path){return `/api/panes/${encodeURIComponent(state.selected)}/files/download?path=${encodeURIComponent(path)}`;}
  // 长会话一下子上百条消息，逐条扫文本太费；改成"碰到哪条处理哪条"：
  // 鼠标移入 / 手指按下 时才扫这一条，结果打上 data-paths 不重复处理。
  function enhancePathsLazy(container, force){
    if(!container||SAFE_MODE||NOLINK_MODE)return;
    if(container.dataset.pathsBound==='1'&&!force)return;
    if(container.dataset.pathsBound==='1'){eagerPass(container);return;}
    container.dataset.pathsBound='1';
    const touch=event=>{
      const message=event.target.closest&&event.target.closest('.chat-message');
      if(!message||message.dataset.paths==='1')return;
      message.dataset.paths='1';
      enhancePaths(message);
    };
    container.addEventListener('pointerover',touch,true);
    container.addEventListener('pointerdown',event=>{
      touch(event);
      // 触摸没有 hover：这一次按下去就顺手把刚生成的路径打开
      if(event.pointerType==='mouse')return;
      const {clientX,clientY}=event;
      if(window.TmuxPaths&&window.TmuxPaths.activateAt)window.TmuxPaths.activateAt(clientX,clientY,event.target.closest('.chat-message')||event.target);
    },true);
    container.addEventListener('focusin',touch,true);
    eagerPass(container);
  }

  // 最后几条不必等悬停：视频/图片预览要一打开就能看到。
  // 每次整段重渲染（轮询刷新会换掉 DOM）之后要重新跑一遍，否则新节点永远没人处理。
  function eagerPass(container){
    const run=()=>{[...container.querySelectorAll('.chat-message')].slice(-8).forEach(message=>{
      if(message.dataset.paths==='1')return;message.dataset.paths='1';enhancePaths(message);});};
    if(window.requestIdleCallback)requestIdleCallback(run,{timeout:600});else setTimeout(run,120);
  }
  function enhancePaths(root){
    if(!root||!window.TmuxPaths||!state.selected)return;
    const pane=state.selected, cwd=panePathOf(pane)||'';
    window.TmuxPaths.enhance(root,{
      pane,cwd,
      onDir:path=>{
        if(state.selected!==pane)return;
        if(!wideWorkspace.matches){
          if(!$('bot-panel').hidden)$('host-view').click();
          openSidebar();
        }
        openFiles(path);
      },
      onFile:path=>{const dir=path.replace(/[^/]*$/,'')||path;openFiles(dir);downloadFile(path);},
      onMd:path=>openMarkdownViewer(`/api/panes/${encodeURIComponent(state.selected)}/files/raw?path=${encodeURIComponent(path)}`,path.split('/').pop()),
      onPreview:path=>openMarkdownViewer(`/api/panes/${encodeURIComponent(state.selected)}/files/raw?path=${encodeURIComponent(path)}`,path.split('/').pop()),
      onMissing:path=>showError(`找不到：${path}`),
      onError:message=>showError(message),
    });
    // .plink 生成之后才轮得到视频卡片（顺序反了的话视频永远拿不到链接）
    enhanceVideos(root);
  }
  // 附件预览、票据、静态资源都是应用自己的地址，别当成"本地文件"去 rewrite
  const APP_URL_RE=/^\/(api|t|assets)\//;
  function rewriteLocalLinks(root,baseCwd){if(!root||harnessPane(state.selected))return;
    root.querySelectorAll('a[href]').forEach(link=>{if(link.dataset.upload==='1'||link.hasAttribute('data-relay-chat'))return;
      const href=link.getAttribute('href')||'';if(APP_URL_RE.test(href))return;
      const next=fileLinkHref(href,baseCwd);if(next===href)return;
      link.setAttribute('href',next);link.setAttribute('target','_blank');link.setAttribute('rel','noopener noreferrer');
      link.dataset.localFile='1';
      link.title=(link.title||'')+ (link.title?' · ':'') + '本地文件';});
    // Only Markdown links explicitly included in this reply contribute to its file list.
    // Plain-text path detection remains lazy and directories keep their existing action.
    const assistant=root.querySelector('article.chat-message.assistant .assistant-body');
    if(assistant && !harnessPane(state.selected)){
      const linked=new Map();
      for(const link of assistant.querySelectorAll('a[data-local-file="1"]')){
        const href=link.getAttribute('href'),name=markdownViewerName(href);
        if(name && /\.[\w+-]{1,12}$/u.test(name) && linked.size<8)linked.set(href,name);
      }
      if(linked.size){
        const files=document.createElement('details');
        files.className='delivery-files linked-files';
        files.name='chat-related-files';
        const summary=document.createElement('summary');
        summary.textContent='相关文件';
        files.append(summary);
        files.addEventListener('toggle',()=>{
          if(!files.open){while(files.lastChild!==summary)files.lastChild.remove();return;}
          for(const [href,name] of linked){
            const link=document.createElement('a');
            link.href=href;link.textContent=name;link.dataset.localFile='1';
            files.append(link);
          }
        });
        assistant.after(files);
      }
    }
    // images pointing at local paths would otherwise 404 against the console origin
    root.querySelectorAll('img[src]').forEach(image=>{if(image.dataset.upload==='1')return;
      const src=image.getAttribute('src')||'';if(APP_URL_RE.test(src))return;
      const next=fileLinkHref(src,baseCwd);if(next===src)return;
      image.setAttribute('src',next);image.dataset.localFile='1';image.classList.add('local-image');
      image.title=image.title||'本地图片';});
    enhanceVideos(root);}
  function enhanceVideos(root){if(window.TmuxVideo&&!SAFE_MODE&&!NOVIDEO_MODE)window.TmuxVideo.enhance(root);}
  const MD_VIEWER_EXTS=/^(md|markdown|mdx|txt|text|log|json|jsonl|ya?ml|csv|tsv|xml|html?|css|ini|toml|py|js|mjs|cjs|ts|tsx|jsx|java|kt|cs|c|cpp|cc|h|hpp|rs|go|sh|bash|zsh|ps1|rb|php|lua|swift|sql|diff|patch|v|sv|vhd|vh|svh|tcl)$/i;
  function textPreviewFile(name){
    return MD_VIEWER_EXTS.test(name.split('.').pop()) || /^(README|CHANGELOG|LICENSE|Makefile|Dockerfile)$/i.test(name);
  }
  const IMAGE_VIEWER_EXTS=/^(png|jpe?g|gif|webp)$/i;
  function markdownViewerBase(href){try{const url=new URL(href,location.origin);
    const path=url.searchParams.get('path')||'';return path.replace(/[^/]*$/,'');}catch(_error){return '';}}
  function markdownViewerName(href){try{const url=new URL(href,location.origin);
    const path=url.searchParams.get('path')||'';return path.split('/').pop()||'文件';}catch(_error){return '文件';}}
  function looksLikeMarkdownLink(link){
    if(!link||!link.dataset.localFile)return false;
    const href=link.getAttribute('href')||'';
    if(!href.includes('/files/raw?'))return false;
    let path='';
    try{path=new URL(href,location.origin).searchParams.get('path')||'';}catch(_error){return false;}
    const ext=(path.split('.').pop()||'').toLowerCase();
    return textPreviewFile(path.split('/').pop()) || IMAGE_VIEWER_EXTS.test(ext) || ext==="pdf" || !!link.closest(".linked-files");}
  function layoutFileViewer(){
    const panel=$('md-viewer').querySelector('.md-panel'), modal=!wideWorkspace.matches;
    panel.setAttribute('role',modal?'dialog':'complementary');
    if(modal)panel.setAttribute('aria-modal','true');else panel.removeAttribute('aria-modal');
    document.querySelector('.app').inert=modal && !$('md-viewer').hidden;
    if(modal && !$('md-viewer').hidden && !panel.contains(document.activeElement))$('md-close').focus();
  }
  wideWorkspace.addEventListener('change',layoutFileViewer);
  const previewGrip=$('md-resize'), previewPanel=$('md-panel');
  const previewWidthKey='tmux-file-preview-width';
  const minPreviewWidth=350;
  const maxPreviewWidth=()=>Math.min(Math.floor(innerWidth*.6),innerWidth-640);
  const previewWidth=()=>Math.round(previewPanel.getBoundingClientRect().width);
  let previewDrag=null;
  try{
    const saved=Number(localStorage.getItem(previewWidthKey));
    if(Number.isFinite(saved) && saved>=minPreviewWidth)
      document.body.style.setProperty('--preferred-preview-width',saved+'px');
  }catch{}
  function setPreviewWidth(width,save){
    const px=Math.max(minPreviewWidth,Math.min(maxPreviewWidth(),Math.round(width)));
    document.body.style.setProperty('--preferred-preview-width',px+'px');
    if(save){try{localStorage.setItem(previewWidthKey,String(px));}catch{}}
  }
  function describePreviewWidth(){
    if(!wideWorkspace.matches || $('md-viewer').hidden)return;
    previewGrip.setAttribute('aria-valuemin',minPreviewWidth);
    previewGrip.setAttribute('aria-valuemax',maxPreviewWidth());
    previewGrip.setAttribute('aria-valuenow',previewWidth());
  }
  // The available keyboard range also changes when a saved width stays constant.
  new ResizeObserver(describePreviewWidth).observe(previewPanel);
  window.addEventListener('resize',describePreviewWidth);
  previewGrip.addEventListener('keydown',event=>{
    const width=previewWidth();
    const sizes={ArrowLeft:width+32,ArrowRight:width-32,Home:minPreviewWidth,End:maxPreviewWidth()};
    if(!Object.hasOwn(sizes,event.key))return;
    event.preventDefault();
    setPreviewWidth(sizes[event.key],true);
  });
  previewGrip.addEventListener('pointerdown',event=>{
    if(event.button!==0 || previewDrag)return;
    event.preventDefault();
    previewGrip.focus({preventScroll:true});
    previewDrag={id:event.pointerId,x:event.clientX,width:previewWidth()};
    previewGrip.setPointerCapture(event.pointerId);
    document.body.classList.add('resizing-preview');
  });
  previewGrip.addEventListener('pointermove',event=>{
    if(previewDrag?.id===event.pointerId)setPreviewWidth(previewDrag.width+previewDrag.x-event.clientX,false);
  });
  previewGrip.addEventListener('pointerup',event=>{
    if(previewDrag?.id===event.pointerId)setPreviewWidth(previewDrag.width+previewDrag.x-event.clientX,true);
  });
  previewGrip.addEventListener('lostpointercapture',()=>{
    previewDrag=null;
    document.body.classList.remove('resizing-preview');
  });
  function showFileViewer(expanded){
    if(expanded)window.TmuxAgents?.close();
    $('md-viewer').hidden=!expanded;
    $('md-restore').hidden=expanded;
    document.body.classList.toggle('viewer-open',expanded);
    layoutFileViewer();
  }
  $('md-fold').addEventListener('click',()=>{
    showFileViewer(false);
    $('md-restore').focus({preventScroll:true});
  });
  $('md-restore').addEventListener('click',()=>{
    showFileViewer(true);
    $('md-fold').focus({preventScroll:true});
  });
  function beginFileViewer(trigger){
    const previous=state.viewer;
    previous?.controller?.abort();
    if(previous?.mediaUrl)URL.revokeObjectURL(previous.mediaUrl);
    const view={controller:new AbortController(),trigger:trigger||previous?.trigger||document.activeElement};
    state.viewer=view;
    $('md-picker').hidden=true;
    $('md-picker').onchange=null;
    $('md-open').hidden=false;
    $('md-download').hidden=false;
    $('md-toggle').hidden=true;
    showFileViewer(true);
    $('md-body').className='md-body';
    $('md-body').textContent='加载中…';
    return view;
  }
  async function openDelivery(row,index,trigger){
    const file=row.files.find(f=>f.index===index);
    if(!file)return;
    const view=beginFileViewer(trigger);
    const href=dshEndpoint(state.selected)+'/deliveries/'+row.seq+'/'+index;
    const title=$('md-title'),body=$('md-body'),picker=$('md-picker');
    title.textContent=file.name;
    $('md-path').textContent=file.description||'';
    $('md-open').hidden=true;
    const download=$('md-download');
    download.href=href+'?download=true';
    download.download=file.name;
    bindPreviewDownload(download,file.name);
    picker.replaceChildren(...row.files.map(f=>new Option(f.name,String(f.index))));
    picker.value=String(index);
    picker.hidden=row.files.length<2;
    picker.onchange=()=>openDelivery(row,Number(picker.value),trigger);
    try{
      if (htmlDocument(file.name)) {
        await loadHtmlPreview(view, file.name, download.href);
        return;
      }
      const result=await api(href,{cache:'no-store',signal:view.controller.signal});
      if(state.viewer!==view)return;
      $('md-path').textContent=[file.description,formatSize(result.size)].filter(Boolean).join(' · ');
      if(result.kind==='text'){
        if(result.truncated)$('md-path').textContent+=' · 仅预览前 128 KiB';
        showTextPreview(view,file.name,result.text,true);
      }else if(result.kind==='media' && ['image/png','image/gif','image/jpeg','image/webp','application/pdf'].includes(result.mime)){
        const bytes=Uint8Array.from(atob(result.data),c=>c.charCodeAt(0));
        view.mediaUrl=URL.createObjectURL(new Blob([bytes],{type:result.mime}));
        const pdf=result.mime==='application/pdf', node=document.createElement(pdf?'object':'img');
        if(pdf){node.type=result.mime;node.data=view.mediaUrl;node.setAttribute('aria-label',file.name);node.textContent='当前浏览器无法显示 PDF，可下载查看。';}
        else{node.src=view.mediaUrl;node.alt=file.name;}
        body.replaceChildren(node);
      }else body.textContent=result.kind==='large'?'文件超过 2 MiB，可下载查看。':'此格式可下载后查看。';
    }catch(error){if(state.viewer===view)body.textContent='预览失败：'+error.message;}
  }
  const HTML_PREVIEW_LIMIT=8*1024*1024;
  const htmlDocument=name=>/\.html?$/i.test(name);

  async function loadHtmlPreview(view,name,href){
    const response=await fetch(href,{cache:'no-store',signal:view.controller.signal});
    if(!response.ok){let detail='';try{detail=(await response.clone().json()).detail||'';}catch{}
      throw new Error(detail||'读取失败（'+response.status+'）');}
    const body=$('md-body');
    const tooLarge='网页超过 8 MiB，可下载后查看。';
    if(Number(response.headers.get('Content-Length'))>HTML_PREVIEW_LIMIT){
      await response.body.cancel();
      if(state.viewer===view)body.textContent=tooLarge;
      return;
    }
    const {text,truncated}=await readPreviewText(response,HTML_PREVIEW_LIMIT);
    if(state.viewer!==view)return;
    if(truncated){body.textContent=tooLarge;return;}

    // The trusted wrapper restricts navigations of the document frame as well as
    // subresource loads. A data URL keeps the HTML opaque even outside the viewer.
    const policy="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; media-src data: blob:; frame-src data:; worker-src 'none'; form-action 'none'; base-uri 'none'";
    const reader=new FileReader();
    const cancel=()=>reader.abort();
    view.controller.signal.addEventListener('abort',cancel,{once:true});
    try {
      await new Promise((resolve,reject)=>{
        reader.onload=resolve;
        reader.onerror=()=>reject(reader.error);
        reader.onabort=()=>reject(new DOMException('Aborted','AbortError'));
        reader.readAsDataURL(new Blob([text],{type:'text/html;charset=utf-8'}));
      });
    } finally {view.controller.signal.removeEventListener('abort',cancel);}
    if(state.viewer!==view)return;
    const frame=document.createElement('iframe');
    frame.title='网页预览 · '+name;
    frame.setAttribute('sandbox','allow-scripts');
    frame.referrerPolicy='no-referrer';
    frame.srcdoc=`<!doctype html><meta http-equiv="Content-Security-Policy" content="${policy}">
      <meta name="referrer" content="no-referrer"><style>html,body,iframe{border:0;margin:0;width:100%;height:100%;display:block}</style>
      <iframe title="网页内容" sandbox="allow-scripts" referrerpolicy="no-referrer" src="${reader.result}"></iframe>`;
    const source=document.createElement('pre'), toggle=$('md-toggle');
    source.hidden=true;
    body.classList.add('html-preview');
    body.replaceChildren(frame,source);
    toggle.hidden=false;
    toggle.textContent='源码';
    toggle.setAttribute('aria-pressed','false');
    view.toggleText=()=>{
      const showSource=source.hidden;
      if(showSource && !source.hasChildNodes()){
        const maxChars=128*1024;
        source.textContent=text.length>maxChars ? text.slice(0,maxChars)+'\n…（源码预览已截断）' : text;
      }
      frame.hidden=showSource;
      source.hidden=!showSource;
      toggle.textContent=showSource?'网页':'源码';
      toggle.setAttribute('aria-pressed',String(showSource));
    };
  }

  async function readPreviewText(response,limit=128*1024){
    const reader=response.body.getReader(), decoder=new TextDecoder();
    let remaining=limit,text='';
    try{
      while(true){
        const {value,done}=await reader.read();
        if(done)return {text:text+decoder.decode(),truncated:false};
        const count=Math.min(remaining,value.byteLength);
        text+=decoder.decode(value.subarray(0,count),{stream:true});
        remaining-=count;
        if(count<value.byteLength){
          await reader.cancel();
          return {text,truncated:true};
        }
      }
    }finally{reader.releaseLock();}
  }
  function showTextPreview(view,name,text,delivery=false){
    const body=$('md-body'), toggle=$('md-toggle');
    const ext=(name.split('.').pop()||'').toLowerCase();
    const prose=/^(?:md|mdx|markdown|txt|text|readme|changelog|license)$/.test(ext);
    const languages={py:'python',js:'javascript',mjs:'javascript',cjs:'javascript',ts:'typescript',sh:'shell',rb:'ruby',yml:'yaml',sv:'systemverilog',v:'verilog'};
    const language=languages[ext] || (/^[a-z0-9+#-]{1,20}$/.test(ext)?ext:'text');
    function paint(asMarkdown){
      const article=document.createElement('article'), content=document.createElement('div');
      article.className='assistant';content.className='assistant-body';article.append(content);
      let limited=false;
      if(asMarkdown){
        const template=document.createElement('template');
        template.innerHTML=markdown(text);
        // Preserve the dsh file boundary. Its preview opens only declared deliveries.
        for(const link of template.content.querySelectorAll('a[href]')){
          const href=link.getAttribute('href');
          if(delivery || !/^(?:https?:|mailto:|file:|[^:]*$)/i.test(href))link.replaceWith(...link.childNodes);
        }
        if(delivery)for(const image of template.content.querySelectorAll('img'))image.replaceWith(image.alt);
        const nodes=template.content.querySelectorAll('*').length;
        const extra=template.content.querySelectorAll('pre,table').length*16;
        const occupied=document.getElementsByTagName('*').length-body.getElementsByTagName('*').length;
        limited=occupied+nodes+extra+24>12000;
        if(!limited)content.append(template.content);
      }
      if(!asMarkdown || limited){
        const pre=document.createElement('pre'), code=document.createElement('code');
        code.className='language-'+(prose?'text':language);
        code.textContent=text;pre.append(code);content.append(pre);
        if(limited)content.prepend('文档排版较复杂，已显示源码，可下载完整文件。');
      }
      body.replaceChildren(article);
      enhanceBlocks(body,{diagrams:asMarkdown && !delivery});
      if(asMarkdown && !delivery)rewriteLocalLinks(body,view.base);
      toggle.textContent=asMarkdown?'源码':'Markdown';
      toggle.setAttribute('aria-pressed',String(!asMarkdown));
      toggle.hidden=limited;
      view.toggleText=()=>paint(!asMarkdown);
      body.scrollTop=0;
    }
    paint(prose);
  }
  function bindPreviewDownload(downloadButton,name,meta){
    downloadButton.onclick=event=>{
      if(!TmuxDownload.isMobile())return;
      event.preventDefault();
      TmuxDownload.maybe(downloadButton.href,{name,meta});
    };
  }
  // A room has no single working directory. Never resolve arbitrary text
  // against the adjacent pane or fetch remote images from an agent reply.
  window.TmuxRoomMarkdown = text => {
    const template=document.createElement('template');
    template.innerHTML=markdown(text);
    const nodes=template.content.querySelectorAll('*');
    if(nodes.length>40)return null;
    for(const node of nodes){
      if(node.localName==='img'){node.replaceWith(node.alt||'');continue;}
      if(node.localName==='a'){node.replaceWith(...node.childNodes);continue;}
      if(!/^(p|br|hr|strong|em|del|pre|code|blockquote|ol|ul|li|table|thead|tbody|tr|th|td|h[1-6])$/.test(node.localName))return null;
      for(const attr of node.getAttributeNames())node.removeAttribute(attr);
    }
    const box=document.createElement('div');
    box.className='room-markdown';
    box.append(template.content);
    return box;
  };
  window.TmuxRoomPreview = (url,name) => {
    if(!/^\/api\/rooms\/[a-zA-Z0-9_-]+\/files\/[a-f0-9]{32}$/.test(url))return;
    return openMarkdownViewer(url+'?path='+encodeURIComponent(name),name,true);
  };
  async function openMarkdownViewer(href,title,roomFile=false){
    const body=$('md-body');
    const view=beginFileViewer();
    view.base=markdownViewerBase(href);
    $('md-title').textContent=title||markdownViewerName(href);
    $('md-path').textContent='';
    $('md-open').setAttribute('href',href);
    const path=new URL(href,location.origin).searchParams.get('path')||'';
    const downloadButton=$('md-download');
    if(downloadButton&&path){
      downloadButton.download=markdownViewerName(href);
      downloadButton.setAttribute('href',roomFile?href+'&download=1':href.includes('/files/raw?')?href.replace('/files/raw?','/files/download?'):fileDownloadHref(path));
      bindPreviewDownload(downloadButton,path.split('/').filter(Boolean).pop()||'文件',path);
    }else if(downloadButton){
      downloadButton.hidden=true;
      downloadButton.onclick=null;
      downloadButton.removeAttribute('href');
    }
    const ext=path.split('.').pop().toLowerCase();
    if(htmlDocument(path)){
      $('md-path').textContent=path;
      try{await loadHtmlPreview(view,markdownViewerName(href),href);}
      catch(error){if(state.viewer===view)body.textContent='预览失败：'+error.message;}
      return;
    }
    if(IMAGE_VIEWER_EXTS.test(ext) || ext==='pdf'){
      const pdf=ext==='pdf', node=document.createElement(pdf?'object':'img');
      if(pdf){node.type='application/pdf';node.data=href;node.setAttribute('aria-label',title||path);node.textContent='可下载 PDF 查看。';}
      else{node.alt=title||path;node.src=href;node.onerror=()=>{if(state.viewer===view)body.textContent='图片读取失败，可下载查看。';};}
      body.replaceChildren(node);
      return;
    }
    if(!textPreviewFile(markdownViewerName(href))){body.textContent='此格式可下载后查看。';return;}
    try{
      const response=await fetch(href,{cache:'no-store',signal:view.controller.signal});
      if(!response.ok){let detail='';try{detail=(await response.json()).detail||'';}catch{}
        throw new Error(detail||(response.status===404?'文件不存在':'读取失败（'+response.status+'）'));}
      const {text,truncated}=await readPreviewText(response);
      if(state.viewer!==view)return;
      const path=markdownViewerName(href);
      $('md-path').textContent=(truncated?'仅预览前 128 KiB · ':'')+(new URL(href,location.origin).searchParams.get('path')||'');
      showTextPreview(view,path,text,roomFile||musePane(state.selected));
    }catch(error){
      if(state.viewer===view)body.textContent=String(error.message||error);
    }
  }
  function closeMarkdownViewer(returnFocus=true){
    const viewer=$('md-viewer');
    const view=state.viewer;
    if(!view)return;
    view?.controller?.abort();
    if(view?.mediaUrl)URL.revokeObjectURL(view.mediaUrl);
    viewer.hidden=true;
    $('md-restore').hidden=true;
    document.body.classList.remove('viewer-open');
    document.querySelector('.app').inert=false;
    $('md-picker').replaceChildren();
    $('md-picker').onchange=null;
    $('md-body').replaceChildren();
    state.viewer=null;
    if(returnFocus && view?.trigger?.isConnected)view.trigger.focus({preventScroll:true});
  }
  $('load-earlier').addEventListener('click',loadEarlier);
  $('md-viewer').addEventListener('click',event=>{
    if(event.target.closest('[data-md-close]')){closeMarkdownViewer();return;}
    handleBlockAction(event);
    // links inside a previewed document open the next document in place
    const link=event.target.closest('#md-body a[href]');
    if(link&&looksLikeMarkdownLink(link)&&!event.metaKey&&!event.ctrlKey&&!event.shiftKey){
      event.preventDefault();openMarkdownViewer(link.getAttribute('href'),link.textContent.trim()||'');}});
  $('md-toggle').addEventListener('click',()=>state.viewer?.toggleText?.());
  document.addEventListener('keydown',event=>{if(event.key==='Escape' && !$('md-viewer').hidden)closeMarkdownViewer();});
  // Keep every loaded message mounted. Rich blocks fall back to readable source
  // when necessary to leave room for the rest of the page within the DOM budget.
  const TRANSCRIPT_PAGE=40,TRANSCRIPT_PAGE_MAX=500;
  function sinceSeconds(value){if(!value)return 0;let seconds=0;
    if(typeof value==='number')seconds=value>1e12?value/1000:value;
    else{const parsed=Date.parse(String(value));if(!Number.isNaN(parsed))seconds=parsed/1000;
      else{const numeric=Number(value);if(Number.isFinite(numeric))seconds=numeric;}}
    if(!seconds)return 0;const delta=Date.now()/1000-seconds;
    return delta>0&&delta<86400?Math.round(delta):0;}
  function humanElapsed(seconds){if(seconds<3)return '';if(seconds<60)return `${seconds}s`;
    if(seconds<3600)return `${Math.floor(seconds/60)}m${String(seconds%60).padStart(2,'0')}s`;
    return `${Math.floor(seconds/3600)}h${String(Math.floor((seconds%3600)/60)).padStart(2,'0')}m`;}
  function waitingForKimiCache(){
    if(!state.selected)return false;
    if(tailLoop?.pane===state.selected && typeof tailLoop.cacheWait==='boolean')return tailLoop.cacheWait;
    return currentInteraction()?.blocking_reason==='kimi_cache_expiry';
  }
  function waitingForCommandApproval(){
    if(!state.selected)return false;
    if(tailLoop?.pane===state.selected && typeof tailLoop.commandApproval==='boolean')return tailLoop.commandApproval;
    return ['codex_screen_notice','codex_command_approval'].includes(state.needsInput?.get(state.selected)?.source);
  }
  function agentWorking(){
    if(!state.selected || waitingForCommandApproval() || waitingForKimiCache())return false;
    // plain shells have no turn to wait for; only agents get the progress line
    if(!state.transcriptProvider&&!state.waiting)return false;
    if(state.waiting)return true;
    return !!state.transcriptProvider&&!!state.paneState&&state.paneState.get(state.selected)==='busy';}
  const taskRecipients = new Map(), sendingTasks = new Set();
  // Let the browser reflow drafts on width changes. Older WebViews need an explicit height.
  const autoSizeChatInput=CSS.supports('field-sizing','content');
  function sizeChatInput(){
    if(autoSizeChatInput)return;
    input.style.height='auto';
    if(input.value)input.style.height=Math.min(input.scrollHeight,82)+'px';
  }
  function syncSendButton(){
    const button=$('send');if(!button)return;
    const text=input.value.trim();
    const working=state.mode==='chat'&&!!state.selected&&agentWorking();
    const recipient = taskRecipients.get(state.selected);
    const chip = $('task-recipient');
    chip.hidden = !recipient;
    chip.disabled = sendingTasks.has(state.selected);
    if (recipient && chip.firstElementChild.textContent !== recipient.label) {
      chip.firstElementChild.textContent = recipient.label;
      chip.setAttribute('aria-label',recipient.label+'，取消委派');
    }
    const stop=working&&!text&&!recipient&&!composerFiles?.count()&&selectedCaps().interrupt;
    if(harnessPane(state.selected))button.disabled=!stop&&((!harnessReady&&!musePane(state.selected))
      ||(!text&&!composerFiles?.count())
      ||!!composerFiles?.blocked()||!!harnessAttempts.get(state.selected)?.busy);
    const mode=recipient?'delegate':stop?'stop':'send';
    if(button.dataset.mode!==mode){
      button.dataset.mode=mode;
      button.innerHTML=stop?'<svg class="ico"><use href="#i-stop"/></svg>':'<svg class="ico"><use href="#i-arrow-up"/></svg>';
      button.title=stop?(harnessPane(state.selected)?'停止当前回合':'停止当前推理（Esc）'):recipient?'发送委派任务':'发送';
      button.setAttribute('aria-label',stop?'停止':recipient?'发送委派任务':'发送');
      button.classList.toggle('stop',stop);}
  }
  async function stopAgent(){
    const pane=state.selected;if(!pane||!selectedCaps().interrupt)return;
    const button=$('send');button.disabled=true;setSendState('正在停止…');
    try{
      if(workbuddyPane(pane)){
        await api(harnessEndpoint(pane)+'/stop',
          {method:'POST',headers:{[harnessHeader(pane)]:'chat'}});
        setSendState('已停止','ok');
      }else if(harnessPane(pane)){
        // Same Stop surface, caps-routed: cancel the running prompt
        // through the queue endpoint (daemon drops its bridge files).
        await loadQueue();
        const running=(queueState.items||[]).find(i=>i.state==='running')
          ||(queueState.items||[])[0];
        if(!running)throw Error('没有正在运行的回合');
        await api(queueUrl(`/${encodeURIComponent(running.id)}`),
          {method:'DELETE',headers:queueHeaders()});
        await loadQueue();
        setSendState('已停止','ok');
      }else{
        const result=await api(`/api/panes/${encodeURIComponent(pane)}/interrupt`,{method:'POST'});
        setSendState(result&&result.key==='C-q'?'已发送 Ctrl+Q':'已发送 Esc','ok');
      }
    }catch(error){showError(error.message);setSendState('停止失败','bad');}
    finally{setTimeout(()=>{button.disabled=!state.selected;if(button.disabled===false)setSendState('');syncSendButton();},700);}
  }
  function syncProgress(){
    const box=$('agent-progress'),dot=$('status-dot');
    const working=state.mode==='chat'&&!!state.selected&&agentWorking();
    syncStepActivity(working);
    translation?.sync();
    // the strip sits above the composer: thinking while the agent reasons, idle otherwise
    if(box){
      // 加载中优先：这时候 remote 的状态还没到，显示 idle/thinking 都是假的
      const loading=state.mode==='chat'&&!!state.selected&&loadingActive();
      // a sleeping conversation keeps its history on screen; the label says why nothing moves
      const asleep=!!state.hibernated&&!!state.panes.find(p=>p.id===state.selected)?.sleep_session;
      box.hidden=!(state.mode==='chat'&&!!state.selected);
      box.classList.toggle('working',working||loading);
      const dshDoing=harnessPane(state.selected)&&harnessState.running?(harnessState.label||'thinking'):'';
      const label=loading?loadingLabel():state.screenStatus?state.screenStatus:dshDoing?dshDoing:asleep?(window.TmuxShare&&!window.TmuxShare.grants.includes('input')?'已休眠':'已休眠 · 正在唤醒原会话'):waitingForKimiCache()?'等待 Kimi 缓存选择':waitingForCommandApproval()?'等待命令审批':working?'thinking':'idle';
      if($('agent-progress-label').textContent!==label)$('agent-progress-label').textContent=label;
      $('agent-progress-elapsed').textContent=loading?loadingDetail():(working?humanElapsed(sinceSeconds(state.waitingSince)):'');
      box.title=loading?loadCard.label:'';
    }
    if(dot){
      if(working){dot.className='status-dot busy';}
      else if(state.mode==='chat'&&state.selected){dot.className='status-dot live';}
    }
    const status=$('status-text');
    if(status&&state.mode==='chat'&&state.selected&&!harnessPane(state.selected)&&state.transcriptProvider){
      status.textContent=working?`${state.transcriptProvider} · thinking…`:`${state.transcriptProvider} transcript`;}
    syncSendButton();
    syncLiveTail();
  }
  function syncEarlierBar(){const bar=$('earlier-bar'),button=$('load-earlier');
    if(!bar)return;
    const capped=state.transcriptLimit>=TRANSCRIPT_PAGE_MAX;
    bar.hidden=!(state.hasMore&&state.mode==='chat'&&state.selected);
    button.disabled=!!state.loadingEarlier||capped;
    button.textContent=state.loadingEarlier?'加载中…':(capped?`只保留最近 ${TRANSCRIPT_PAGE_MAX} 条`:'加载更早的消息');
    button.title=capped?`一次最多展开 ${TRANSCRIPT_PAGE_MAX} 条（性能预算：约 12k 节点封顶），再多就卡了`:'每次最多读取 40 条';}
  // The message at the top of the viewport, with its distance from the
  // viewport top. Used to keep the reader's place across a rebuild: a
  // scrollHeight delta cannot do that under content-visibility, where
  // off-screen messages count their 150px intrinsic size and a rebuild
  // forgets every remembered size (the delta can go negative and throw the
  // reader to the top). The anchor's own position is measured live.
  function firstVisibleMessage(){const host=$('transcript'),viewTop=scroll.getBoundingClientRect().top;
    for(const node of host.querySelectorAll('.chat-message')){
      const rect=node.getBoundingClientRect();
      if(rect.bottom>viewTop+1)return {id:node.dataset.id||'',top:rect.top-viewTop};}
    return null;}
  function restoreAnchor(anchor){if(!anchor||!anchor.id)return;
    const node=$('transcript').querySelector(`[data-id="${CSS.escape(anchor.id)}"]`);
    if(!node)return;
    const viewTop=scroll.getBoundingClientRect().top;
    scroll.scrollTop+=node.getBoundingClientRect().top-viewTop-anchor.top;}
  let earlierRead = null;
  async function loadEarlier(){const id=state.selected;
    if(!id||!state.hasMore||state.loadingEarlier||state.transcriptLimit>=TRANSCRIPT_PAGE_MAX)return;
    state.loadingEarlier=true;syncEarlierBar();
    const selection=paneSelection,session=state.transcriptSession,cursor=state.beforeCursor;
    if(!session||!cursor){state.loadingEarlier=false;syncEarlierBar();toast('请刷新最近消息后重试。');return;}
    const limit=Math.min(TRANSCRIPT_PAGE,TRANSCRIPT_PAGE_MAX-state.transcriptMessages.length);
    const controller = new AbortController();
    earlierRead = controller;
    try{const d=await api(`/api/panes/${encodeURIComponent(id)}/transcript?limit=${limit}&windowed=1&before=${encodeURIComponent(cursor)}&cached_session=${encodeURIComponent(session)}`,{signal:controller.signal});
      if(controller !== earlierRead || selection!==paneSelection||state.selected!==id||state.mode!=='chat')return;
      if(session!==state.transcriptSession||session!==d.session_id||cursor!==state.beforeCursor)return;
      const current=state.transcriptMessages,known=new Set(current.map(m=>String(m.id)));
      const older=(d.messages||[]).filter(m=>!known.has(String(m.id)));
      if(!older.length||older.length>limit)throw new Error('历史记录已变化，请刷新后重试。');
      const messages=older.concat(current).slice(-TRANSCRIPT_PAGE_MAX);
      // The reader can keep scrolling while a remote answers, including back to the live end.
      const follow=state.stick && atBottom() && !relayView;
      const anchor=follow ? null : firstVisibleMessage();
      state.transcriptLimit=messages.length;
      state.beforeCursor=d.before_cursor||null;
      state.hasMore=!!d.has_more;
      const entry=state.transcripts.get(id);
      if(entry&&entry.session===session){
        Object.assign(entry,{messages,limit:messages.length,hasMore:state.hasMore,beforeCursor:state.beforeCursor});
        pruneMemoryTails(id);
      }
      renderTranscriptNow(messages);
      // The earlier-history bar can disappear when this batch reaches the start.
      // Finish its layout before restoring the reader, including in WebKit.
      state.loadingEarlier=false;syncEarlierBar();
      if(follow)scroll.scrollTop=scroll.scrollHeight;else restoreAnchor(anchor);
      syncReaderPosition();
    }catch(error){if(earlierRead === controller && selection===paneSelection&&state.selected===id)showError(error.message);}
    finally{
      if (earlierRead === controller) {
        earlierRead = null;
        if(state.loadingEarlier){state.loadingEarlier=false;syncEarlierBar();}
      }
    }}
  // Retain previously loaded pages only when a fresh tail overlaps the
  // same native session. A rotation or missed burst must never bridge a gap.
  function acceptTail(d){
    const rows=d.messages||[],prior=state.transcriptMessages;
    if(d.session_id&&d.session_id===state.transcriptSession&&rows.length&&state.beforeCursor){
      const idx=prior.findIndex(m=>m.id===rows[0].id);
      if(idx>0&&d.has_more&&idx+rows.length<=TRANSCRIPT_PAGE_MAX){
        d.messages=prior.slice(0,idx).concat(rows);
        d.before_cursor=state.beforeCursor;
        d.has_more=state.hasMore;
      }
    }
    state.beforeCursor=d.before_cursor||null;
    state.transcriptLimit=Math.max(TRANSCRIPT_PAGE,d.messages?.length||0);
  }
  const messageSizes=new WeakMap();
  function pruneMemoryTails(id){
    let left=8*1024*1024;
    const entries=[...state.transcripts.entries()].sort((a,b)=>b[1].at-a[1].at);
    for(const [key,item] of entries){
      if(key===id||!item.bytes){
        item.bytes=0;
        for(const row of item.messages||[]){
          let size=messageSizes.get(row);
          if(size==null){size=2*JSON.stringify(row).length;messageSizes.set(row,size);}
          item.bytes+=size;
        }
      }
      if(item.bytes>left||(item.at&&Date.now()-item.at>60000))state.transcripts.delete(key);
      else left-=item.bytes;
    }
  }
  function cachedTranscript(id){
    const memory=state.transcripts.get(id);
    if(memory&&(!memory.at||Date.now()-memory.at<=60000))return memory;
    if(memory)state.transcripts.delete(id);
    if(!window.TmuxPaneCache)return null;
    const disk=TmuxPaneCache.readTranscript(id,7*24*3600*1000);
    if(!disk)return null;
    // 从磁盘读出来的也放进内存工作集，后面 refresh 会就地覆盖
    state.transcripts.set(id,{...disk,at:0,mode:'transcript'});
    pruneMemoryTails(id);
    return state.transcripts.get(id);
  }
  function rememberTranscript(id,d){if(!id||!d||!Array.isArray(d.messages))return;const previous=cachedTranscript(id)||{};
    const panePid=state.panes.find(p=>p.id===id)?.pane_pid||'';
    const session=d.session_id||'';
    const relay=previous.session===session && previous.panePid===panePid?previous.relay:null;
    state.transcripts.set(id,{...previous,session,relay,beforeCursor:state.beforeCursor,limit:state.transcriptLimit,model:d.model||'',hasMore:!!d.has_more,
      messages:d.messages,toolSteps:d.tool_steps||null,provider:d.provider||previous.provider||'',
      mode:d.mode||'transcript',panePid,mtime:d.mtime,sig:d.signature||transcriptSignature(d),at:Date.now()});
    pruneMemoryTails(id);
    if(window.TmuxPaneCache && !d.stepsOnly)TmuxPaneCache.saveTranscript(id,{messages:d.messages,panePid,session,provider:d.provider||'',mtime:d.mtime,sig:d.signature||transcriptSignature(d)});
    // keep the working set small: eight panes is more than a human switches between
    if(state.transcripts.size>8){const stale=[...state.transcripts.entries()].filter(([key])=>key!==id&&key!==state.selected)
      .sort((a,b)=>a[1].at-b[1].at);for(const [key] of stale.slice(0,state.transcripts.size-8))state.transcripts.delete(key);}}
  function rememberRelayAnchor(view){
    const entry=state.transcripts.get(view.pane);
    if(!entry?.session || (!view.call && !view.history))return;
    entry.relay={id:view.id,side:view.side,at:Date.now(),call:view.call,previous:view.previous,
      following:view.following,history:view.history,more:view.more,offset:view.offset};
  }
  // 服务端明确说"这个会话还没有消息"时，手里那份缓存就是别的会话的（窗格编号被
  // 新窗格沿用、或者刚才配错了会话）：扔掉并清空画面，不能继续顶着显示。
  const EMPTY_SESSION='this session has no messages yet';
  function dropStaleTranscript(id){
    state.transcripts.delete(id);window.TmuxPaneCache?.forgetTranscript?.(id);
    state.transcriptSig='';state.transcriptMtime=null;state.transcriptSession='';state.hasMore=false;
    renderTranscriptNow([]);syncEarlierBar();showTranscriptNotice(id,'');
  }
  function recentTranscript(id){
    const entry=state.transcripts.get(id);
    const pid=state.panes.find(p=>p.id===id)?.pane_pid||'';
    return entry?.session && entry.sig && entry.panePid===pid && Date.now()-entry.at<=60000?entry:null;
  }
  function paintCachedRelay(view){
    const entry=recentTranscript(view.pane);
    if(!entry)return null;
    const incoming=view.side==='received' && entry.messages.some(m=>m.relay_receipt?.id===view.id);
    if(!incoming){
      const saved=entry.relay;
      if(!saved || saved.id!==view.id || saved.side!==view.side || Date.now()-saved.at>60000)return null;
      if(saved.call)setRelaySender(view,saved.call,saved.previous,saved.following);
      if(senderSlot(view,entry.messages)<0){
        if(!saved.history)return null;
        Object.assign(view,{history:saved.history,more:saved.more,offset:saved.offset});
      }
    }
    state.transcriptLimit=entry.limit;
    state.beforeCursor=entry.beforeCursor||null;
    state.transcriptSession=entry.session;
    state.transcriptSig=entry.sig;
    state.transcriptMtime=entry.mtime;
    state.transcriptProvider=entry.provider;
    state.hasMore=entry.hasMore;
    if(entry.model){modelState.current=entry.model;$('model-current').textContent=modelLabel();}
    $('transcript').classList.add('active');
    renderTranscriptNow(entry.messages);
    syncEarlierBar();
    syncProgress();
    return entry;
  }
  function savePaneUi(id){
    if(!id)return;
    const entry=cachedTranscript(id);
    if(entry && state.mode==='chat'){
      entry.scrollTop=scroll.scrollTop;
      entry.stick=state.stick;
      entry.readerAnchor=state.stick || relayView ? null : firstVisibleMessage();
    }
    state.drafts.set(id,input.value);
  }
  function restorePaneUi(id){
    const entry=cachedTranscript(id),selection=paneSelection;
    if(!entry)return;
    requestAnimationFrame(()=>{
      if(selection!==paneSelection || state.selected!==id || relayView || state.mode!=='chat')return;
      scroll.scrollTop=entry.stick!==false ? scroll.scrollHeight : (entry.scrollTop ?? 0);
      if(entry.readerAnchor)restoreAnchor(entry.readerAnchor);
      syncReaderPosition();
    });
  }
  function paintCachedTranscript(id){const entry=cachedTranscript(id);if(!entry||!entry.messages||!entry.messages.length)return false;
    const pid=state.panes.find(p=>p.id===id)?.pane_pid;
    if(pid && entry.panePid && entry.panePid!==pid)return false;
    term.textContent='';$('transcript').classList.add('active');$('message-shell').hidden=true;
    clientTrace(null,`cache:${entry.messages.length}`,id);
    state.transcriptMtime=entry.mtime;state.transcriptSig=entry.sig;state.transcriptProvider=entry.provider||'';renderTranscriptNow(entry.messages);
    const recent=recentTranscript(id);
    if(recent){
      state.transcriptLimit=recent.limit;
      state.beforeCursor=recent.beforeCursor||null;
      state.transcriptSession=recent.session;
      state.hasMore=recent.hasMore;
      syncEarlierBar();
    }else state.needsFullTranscript=true;
    $('status-dot').className='status-dot live';$('status-text').textContent=`${entry.provider||'缓存'} · 更新中…`;
    restorePaneUi(id);return true;}
  // ---- 下载线路：浏览器 → 本机这一跳（TS / 局域网 / CF）；点子节点 pane 时也切换它的线路
  const ROUTE_LABELS = { ts: 'TS', lan: '局域网', cf: 'CF' };
  const ROUTE_ORDER = ['ts', 'lan', 'cf'];
  const ROUTE_KIND = { ts: 'tailnet', lan: 'lan', cf: 'public' };

  function paintRoute(value) {
    const button = $('route-switch');
    if (!button) return;
    const route = ROUTE_LABELS[value] ? value : 'ts';
    button.textContent = ROUTE_LABELS[route];
    button.dataset.route = route;
    button.title = `下载线路：${ROUTE_LABELS[route]}（点一下换下一条：TS → 局域网 → CF）`;
  }

  function currentRoute() {
    try {
      if (window.TmuxTransfer && TmuxTransfer.routePref) return TmuxTransfer.routePref();
    } catch { /* 没加载就用默认 */ }
    return 'ts';
  }

  async function cycleRoute() {
    const next = ROUTE_ORDER[(ROUTE_ORDER.indexOf(currentRoute()) + 1) % ROUTE_ORDER.length];
    try {
      if (window.TmuxTransfer && TmuxTransfer.setRoutePref) TmuxTransfer.setRoutePref(next);
      if (window.TmuxTransfer && TmuxTransfer.forget) TmuxTransfer.forget();  // 换线路就别用旧的缓存源站
    } catch { /* 记不住就只在这一次生效 */ }
    paintRoute(next);
    const pane = String(state.selected || '');
    if (!pane.includes('~')) { toast(`下载线路：${ROUTE_LABELS[next]}`); return; }
    const hostId = pane.split('~')[0];
    try {
      const saved = await api(`/api/fed/nodes/${encodeURIComponent(hostId)}/route`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ kind: ROUTE_KIND[next] }),
      });
      toast(`下载线路：${ROUTE_LABELS[next]} · 子节点现在走 ${saved.base_url}`);
    } catch (error) {
      const missing = /没有/.test(String(error.message || ''));
      toast(missing ? `这个节点没有${ROUTE_LABELS[next]}地址` : `切换失败：${error.message}`);
    }
  }

  function closeChatReply(){
    const panel=$('chat-reply-panel');
    panel.querySelector('iframe')?.remove();
    panel.hidden=true;
  }

  function replyFrame(pane){
    const frame=document.createElement('iframe');
    frame.title='实时作答';
    frame.src='/term?embed=1&reply=1&pane='+encodeURIComponent(pane);
    return frame;
  }

  $('chat-reply-panel').addEventListener('open-reply',event=>{
    if(!state.selected || state.mode!=='chat')return;
    closeChatReply();
    const panel=$('chat-reply-panel');
    const frame=replyFrame(state.selected);
    $('chat-reply-title').textContent='实时作答 · '+(event.detail?.label || $('selected-title').textContent);
    panel.hidden=false;
    panel.appendChild(frame);
    $('chat-reply-close').focus();
  });
  $('chat-reply-close').onclick=()=>{
    closeChatReply();
    const inspect=$('inspect-interaction');
    (inspect.hidden ? ($('live-tail').hidden ? $('chat-mode') : $('live-tail-toggle')) : inspect).focus();
  };
  function openSidebarPane(id) {
    if (id && id === state.selected && state.mode === 'chat' && !relayView) {
      window.TmuxPanePreview?.hide();
    } else {
      selectPane(id);
    }
    if (isMobile()) closeSidebar();
  }
  let paneSelection=0;
  function defaultPaneMode(id,mode){
    const pane=state.panes.find(p=>p.id===id);
    if(!pane||harnessPane(id)||relayView?.pane===id||pane.capabilities?.terminal===false||
       (window.TmuxShare&&!window.TmuxShare.grants?.includes('terminal')))return 'chat';
    const chosen=mode||openTabs.get(id);
    if(chosen)return chosen;
    if(pane.sleep_session||pane.bot_chat||launchingAgent(id))return 'chat';
    if(typeof pane.capabilities?.transcript==='boolean')return pane.capabilities.transcript?'chat':'terminal';
    // Older hosts may omit capabilities. Directory and prompt text change on cd.
    const command=String(pane.command||'').split('/').pop();
    return pane.provider||/^(codex|claude|hermes|kimi)(?:\.exe)?$/i.test(command)?'chat':'terminal';
  }
  window.addEventListener('tmuxweb:room-chat', event => {
    const id = event.detail;
    if (!state.panes.some(pane => pane.id === id)) return;
    event.preventDefault();
    selectPane(id, {mode:'chat'});
    if (isMobile()) closeSidebar();
  });
  function selectPane(id,{remember=true,mode,fromTab=false}={}){
    closeComposerTools();
    window.TmuxPanePreview?.hide();
    manualCopyDialog?.close();
    if (id !== state.selected) {restoreChatNavigation();closeMarkdownViewer(false);}
    senderLedger=null;outboundSnapshot=null;
    window.TmuxTranslation?.cancelPreview();
    paneSelection++;
    transcriptNotice.hidden=true;
    delete transcriptNotice.dataset.pane;
    state.needsFullTranscript=false;
    if(relayView && id!==relayView.pane && (remember || id))leaveRelayView();
    if(state.selected!==id){closeInputComplete();window.TmuxChatSearch?.close();}closeChatReply();if(state.selected!==id)collapsedTailPane=null;if(state.selected&&state.selected!==id){savePaneUi(state.selected);clearAttachments();}syncAttachments();
    setTimeout(syncAttachments,0);if(window.TmuxRecents){TmuxRecents.touch(id);TmuxRecents.markActive(id);}closeConnections();state.questionNotice=null;state.questionPane=null;state.selected=id;
    $('main').toggleAttribute('data-native-chat',harnessPane(id));
    $('main').toggleAttribute('data-muse-chat',musePane(id));
    state.selectedCaps=capsOf(state.panes.find(x=>x.id===id));
    for(const key of CAP_KEYS)
      $('main').toggleAttribute('data-cap-'+key.replaceAll('_','-'),state.selectedCaps[key]);
    syncFilesEntry();
    syncAttachTitle(id);
    applyViewMode(defaultPaneMode(id,mode));
    if(remember){state.wantedPane=null;state.wantedMode=null;rememberPane(id);}
    $('main').toggleAttribute('data-chat-empty',!id);trackWorkspaceTab(fromTab!=='pointer');renderUnplacedReceipts([]);state.stateAt=0;state.transcriptSession=null;state.hibernated=false;refreshPaneStates();state.transcriptProvider='';syncNativeForm();if(window.TmuxPrompt)TmuxPrompt.refresh();state.transcriptMtime=null;state.transcriptSession=null;state.transcriptSig=null;state.transcriptMessages=[];state.transcriptLimit=TRANSCRIPT_PAGE;state.beforeCursor=null;state.hasMore=false;state.loadingEarlier=false;state.waiting=false;state.waitingSince=null;$('transcript').classList.remove('active');syncProgress();if(state.filesPane&&state.filesPane!==id){state.filesPane=null;state.filesData=null;state.filesPath=null;$('file-list').innerHTML='';showPath('');state.filesPicked.clear();syncFileSelection();$('file-host').textContent='';$('file-host').hidden=true;setFileStatus('');}renderList();term.textContent='';$('transcript-messages').innerHTML='';state.renderedMessages=new Map();$('message-shell').hidden=!id;$('empty').style.display=id?'none':'grid';input.disabled=!id;send.disabled=!id;if($('inspect-interaction'))$('inspect-interaction').disabled=!id;input.value=id?(state.drafts.get(id)||''):'';sizeChatInput();$('status-dot').className='status-dot';$('status-text').textContent=id?'连接中…':'未连接';if(!id){paintChatTitle();paintChatLanding();$('selected-title').textContent='选择一个会话';document.title='Tmux Chat';$('selected-number').hidden=true;$('selected-sub').textContent='从左侧选择 tmux pane';syncFavButton();const ab=$('agents-button');if(ab)ab.disabled=true;if(window.TmuxAgents)TmuxAgents.close();
      const sb=$('chat-search-button');if(sb)sb.disabled=true;if(window.TmuxChatSearch)TmuxChatSearch.close();return;}const p=state.panes.find(x=>x.id===id);const num=$('selected-number');if(num){num.hidden=!p.number;num.textContent=p.number?paneLabel(p):'';num.title=p.number?`窗口编号 ${paneLabel(p)}（relay 里可以直接写这个）`:'';}paintChatTitle();paintPaneHeader(p);$('agent-name').textContent=p.command;$('agent-mark').textContent=(p.command||'T')[0].toUpperCase();$('handoff-open').disabled=!selectedCaps().handoff_source||!!window.TmuxShare;$('share-button').disabled=!(p.capabilities&&p.capabilities.share);$('agents-button').disabled=false;if(window.TmuxAgents&&!harnessPane(id))TmuxAgents.refresh();
    const searchBtn=$('chat-search-button');if(searchBtn)searchBtn.disabled=false;syncFavButton();
    queueState.items=[];renderQueueStrip();
    if(harnessPane(id)){
      clearTimeout(queueState.timer);
      if(museFilesOn(id)){
        // muse 会话文件面板和 pane 一样按记忆恢复；相对路径，根为 ''
        const memory=filesMemoryOn(),remembered=memory?readFilesView(id):null;
        if(memory){
          if(remembered&&remembered.open){state.filesMode=true;openFiles(remembered.path||'');}
          else{state.filesMode=false;syncFilesPanel();}
        }else if(state.filesMode)openFiles(state.filesPane===id?state.filesPath:'');
        else syncFilesPanel();
      }else{state.filesMode=false;syncFilesPanel();}
      resetPaneModels(id);window.TmuxAgents?.close();
      state.stick=true;state.transcriptSession=id;state.transcriptProvider=harnessOf(id);
      $('transcript').classList.add('active');$('message-shell').hidden=true;
      syncEarlierBar();syncProgress();showError('');setSendState('');
      followHarness(id);
      if(selectedCaps().queue){loadQueue();scheduleQueuePoll(4000);}
      if(isMobile())closeSidebar();
      return;
    }
    clientTrace(null,'sel:cleared',id);
    if(state.mode==='terminal'){connectTerminal(id);}
    else if(relayView?.pane===id){
      state.stick=false;
      connectTranscript(id,true,paintCachedRelay(relayView));
    }
    else if(paintCachedTranscript(id)){clientTrace(null,'sel:cached',id);
      const cached=recentTranscript(id);
      if(cached)connectTranscript(id,true,cached);
      else refreshTranscript(id);}  // instant paint, then revalidate
    else {connectTranscript(id,true);}
    clientTrace(null,'sel:connected',id);
    resetPaneModels(id);
    clientTrace(null,'sel:models',id);
    loadQueue().then(()=>scheduleQueuePoll(4000));
    if(!fromTab&&state.mode==='chat'&&!relayView&&canAutoFocusComposer())input.focus();
    const memory=filesMemoryOn();
    const remembered=memory?readFilesView(id):null;
    if(memory){
      // 开启记忆后，没见过的 pane 就是"上次没开文件面板"，不要从上一个 pane 继承
      if(remembered&&remembered.open){state.filesMode=true;openFiles(remembered.path||null);}
      else {state.filesMode=false;syncFilesPanel();}
    }else if(state.filesMode){openFiles(null);}
    if(isMobile() || (!fromTab && !document.documentElement.hasAttribute('data-orca')))closeSidebar();}
  function transcriptSignature(d){const messages=d.messages||[];return `${d.mtime}|${messages.length}|${messages.length?messages[messages.length-1].id:''}`;}
  function mergeIncrementalMessages(existing,incoming,sinceId){
    // 增量只在锚点仍是本地列表尾时才能接上；对不上（切 pane/加载更早消息/会话轮换）
    // 就返回 null，调用方走全量刷新，绝不把两段不连续的消息拼在一起
    if(!Array.isArray(existing)||!existing.length||!Array.isArray(incoming))return null;
    if(String(existing[existing.length-1].id)!==String(sinceId))return null;
    const seen=new Set(existing.map(message=>String(message.id)));
    return existing.concat(incoming.filter(message=>!seen.has(String(message.id)))).slice(-TRANSCRIPT_PAGE_MAX);}
  function atBottom(){return scroll.scrollHeight-scroll.scrollTop-scroll.clientHeight<90;}
  function syncReaderPosition(){
    state.stick=!relayView?.history && atBottom();
    const display=state.stick?'none':'block';
    if($('jump').style.display!==display)$('jump').style.display=display;
  }
  function htmlEscape(value){return value.replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
  function stripAnsi(value){return value.replace(/\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))/g,'');}
  function cleanDisplayAnsi(value){return value.replace(/\x1b\[([0-9;]*)m/g,(all,raw)=>{const values=(raw||'0').split(';').map(Number),kept=[];for(let i=0;i<values.length;i++){const n=values[i];if(n===7||n===27||(n>=40&&n<=49)||(n>=100&&n<=107))continue;if(n===48){if(values[i+1]===5)i+=2;else if(values[i+1]===2)i+=4;continue;}kept.push(n);}return kept.length?`\x1b[${kept.join(';')}m`:'';});}
  function terminalWidth(ch){const cp=ch.codePointAt(0);if(/\p{Mark}/u.test(ch)||cp===0x200d||cp===0xfe0f)return 0;return cp>=0x1100&&(cp<=0x115f||cp===0x2329||cp===0x232a||(cp>=0x2e80&&cp<=0xa4cf&&cp!==0x303f)||(cp>=0xac00&&cp<=0xd7a3)||(cp>=0xf900&&cp<=0xfaff)||(cp>=0xfe10&&cp<=0xfe19)||(cp>=0xfe30&&cp<=0xfe6f)||(cp>=0xff00&&cp<=0xff60)||(cp>=0xffe0&&cp<=0xffe6)||(cp>=0x1f300&&cp<=0x1faff)||(cp>=0x20000&&cp<=0x3fffd))?2:1;}
  function isTableLine(line){const plain=stripAnsi(line);return /[┌┬┐├┼┤└┴┘│─]/u.test(plain);}
  function renderTableLine(line){const plain=stripAnsi(line),cells=[];for(const ch of plain){const width=terminalWidth(ch),kind=width===2?' wide':width===0?' zero':'';cells.push(`<span class="terminal-cell${kind}">${ch===' '? '&nbsp;':htmlEscape(ch)}</span>`);}return `<span class="terminal-table-line">${cells.join('')}</span>`;}
  function renderCapture(content){return cleanDisplayAnsi(content).split('\n').map(line=>isTableLine(line)?renderTableLine(line):ansi.ansi_to_html(line)).join('\n');}
  // Escape raw HTML through the renderer: pre-escaping the source double-escaped every
  // code block ("-->" became "--&gt;"), which also broke mermaid sources.
  const mdEscape=value=>String(value==null?'':value).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
  marked.use({renderer:{html(token){return mdEscape(token&&(token.text!=null?token.text:token.raw));}}});
  // 渲染器崩溃排查用：`?safe=1` 关掉所有后处理（路径链接/视频卡片/交互卡片/mermaid），
  // `?plain=1` 连 markdown 都不解析。Chrome 的 STATUS_BREAKPOINT 是整页崩溃，控制台里
  // 什么都看不到，只能靠这两个开关把范围切小。
  const URL_FLAGS=new URLSearchParams(location.search);
  // 性能预算（?perf=1）：左上角实时指标，超标立即变红并写进服务日志
  const PERF_MODE=new URLSearchParams(location.search).get('perf')==='1'
    || (()=>{try{return localStorage.getItem('tmux-perf')==='1'}catch{return false}})();
  if(PERF_MODE&&window.TmuxPerf)window.TmuxPerf.start();
  const SAFE_MODE=URL_FLAGS.get('safe')==='1';
  const PLAIN_MODE=URL_FLAGS.get('plain')==='1';
  const NOLINK_MODE=URL_FLAGS.get('nolink')==='1';      // 只关路径链接
  const NOVIDEO_MODE=URL_FLAGS.get('novideo')==='1';    // 只关视频卡片
  window.__tmuxSafeMode=SAFE_MODE;
  window.addEventListener('error',event=>{try{clientTrace(null,`jserr:${(event.message||'').slice(0,80)}`);}catch(_e){}});
  window.addEventListener('unhandledrejection',event=>{try{clientTrace(null,`reject:${String(event.reason).slice(0,80)}`);}catch(_e){}});
  // 崩溃取线索：每渲染一批就报一条"画到哪了"，服务端日志里能看到最后一次是哪条消息。
  // 用 sendBeacon 不占请求队列；页面对同一个 pane 的同一批只报一次。
  let traceAt=0, traceKey='';
  // 滚动时才崩 → 光知道"渲染到哪"不够，还得知道"当时屏幕上是谁"。
  let visObserver=null, visPending=null, visTimer=null;
  function watchVisibility(host){
    if(!('IntersectionObserver' in window))return;
    if(!visObserver){
      visObserver=new IntersectionObserver(entries=>{
        const seen=new Set(visPending||[]);
        entries.forEach(entry=>{
          const id=entry.target.dataset.id;
          if(!id)return;
          if(entry.isIntersecting)seen.add(id);else seen.delete(id);
        });
        visPending=[...seen];
        clearTimeout(visTimer);
        visTimer=setTimeout(()=>{clientTrace([],'visible:'+(visPending||[]).join(','));},400);
      },{threshold:0.35});
    }
    host.querySelectorAll('.chat-message[data-id]').forEach(node=>{
      if(node.dataset.visWatched==='1')return;
      node.dataset.visWatched='1';
      visObserver.observe(node);
    });
  }
  function clientTrace(messages, note, paneOverride){
    try{
      if(!state.selected&&!paneOverride)return;
      const last=(messages&&messages.length)?messages[messages.length-1]:null;
      const pane=paneOverride||state.selected;
      const key=`${pane}|${last?last.id:''}|${messages?messages.length:0}|${note||''}`;
      if(key===traceKey&&Date.now()-traceAt<4000)return;
      traceKey=key;traceAt=Date.now();
      const body=JSON.stringify({pane,last_id:last?String(last.id):'',rendered:messages?messages.length:0,note:note||''});
      if(navigator.sendBeacon)navigator.sendBeacon('/api/client-trace',new Blob([body],{type:'application/json'}));
      else fetch('/api/client-trace',{method:'POST',headers:{'Content-Type':'application/json'},body,keepalive:true});
    }catch{}
  }
  function markdown(value){const raw=String(value==null?'':value);
    if(PLAIN_MODE||window.__tmuxPlainMode)return `<pre class="plain-message">${mdEscape(raw)}</pre>`;
    // 中文加粗的 CommonMark 围栏问题：**任务：**它 → 不渲染，见 assets/markdown-cjk.js
    const fixed=window.TmuxMarkdownCjk?window.TmuxMarkdownCjk.fix(raw):raw;
    const html=marked.parse(fixed,{gfm:true,breaks:false,async:false});
    return window.TmuxMarkdownCjk?window.TmuxMarkdownCjk.strip(html):html;}
  // Compare messages the way a human would: the agent may re-wrap, trim or add blank lines
  function messageTextKey(text){return String(text==null?'':text).replace(/\r\n/g,'\n').replace(/[ \t]+/g,' ').replace(/\s+/g,' ').trim();}
  function reconcilePending(messages){
    const waiting=[...state.pendingMessages].filter(([,pending])=>pending.pane===state.selected&&!['failed','unsubmitted','translating','translate-failed'].includes(pending.status))
      .sort((a,b)=>(a[1].createdAt||0)-(b[1].createdAt||0));
    if(!waiting.length)return;
    // only messages that were not part of the transcript when the user hit send
    const baseline=waiting[0][1].baselineIds;
    const fresh=messages.filter(message=>message.role==='user'&&!baseline.has(String(message.id)));
    if(!fresh.length)return;
    for(const [localId,pending] of waiting){
      const key=messageTextKey(pending.text);
      const match=fresh.find(message=>{
        const id=String(message.id),receiptKey=state.selected+'|'+id;
        if(pending.baselineIds.has(id)||state.chatReceipts.has(receiptKey))return false;
        if(messageTextKey(message.text)===key)return true;
        const wrapper=String(message.text).match(/^## 用户请求\r?\n([\s\S]*?)(?:\r?\n\s*<environment_context>|$)/);
        return wrapper&&messageTextKey(wrapper[1])===key;
      });
      if(!match)continue;
      state.chatReceipts.set(state.selected+'|'+match.id,true);
      if(state.chatReceipts.size>500)state.chatReceipts.delete(state.chatReceipts.keys().next().value);
      state.pendingMessages.delete(localId);
    }
  }
  // A sent bubble belongs right after the transcript as it looked when the user hit send,
  // not after whatever the agent wrote in the meantime.
  function pendingAnchorIndex(messages,pending){const baseline=pending.baselineIds||new Set();
    for(let index=messages.length-1;index>=0;index--){if(baseline.has(String(messages[index].id)))return index+1;}
    return 0;}
  // 子节点 pane 的编号带节点前缀（child#12），本机仍是 #12；两边各自的 #N 会撞号
  function paneLabel(pane){if(!pane||!pane.number)return '—';return (pane.prefix?pane.prefix+'#':'#')+pane.number;}
  function userBubbleHtml(message){
    // 附件那一行只有一个文件名，看不出是什么：交给 upload-cards 换成预览图
    const pane=message.pane||state.selected;
    const sent=!harnessPane(pane)&&window.TmuxUploads?TmuxUploads.bubbleHtml(message.text,pane):htmlEscape(message.text);
    return message.original?'<div class="tr-original" dir="auto">'+htmlEscape(message.original)+'</div>'+sent:sent;
  }
  function deliveryHtml(pending,localId){
    if(pending.status==='translating'){
      const label=pending.retry?'翻译重试 '+pending.retry+'/3':pending.queued?'等待翻译':'翻译中…';
      return '<span class="message-delivery tr-delivery" role="status">'+label+'</span>';
    }
    if(pending.direct&&['translate-failed','failed'].includes(pending.status)){
      const reason=pending.status==='failed'?'发送未确认，请核对后重发':pending.reason;
      return `<span class="message-delivery tr-delivery failed" role="status"><span>${esc(reason)}</span><button class="retry-send" type="button" data-resend="${esc(localId)}">重发</button><button class="retry-send" type="button" data-tr-dismiss="${esc(localId)}">移除</button></span>`;
    }
    if(pending.status==='sending')return `<span class="message-delivery"><span class="pending-wave"><i></i><i></i><i></i></span>发送中</span>`;if(pending.status==='sent')return `<span class="message-delivery sent">已提交 · 尚未确认接收</span>`;if(pending.status==='retrying')return `<span class="message-delivery"><span class="pending-wave"><i></i><i></i><i></i></span>已粘贴 · 正在重试提交…</span>`;if(pending.status==='unsubmitted')return `<span class="message-delivery failed">已粘贴 · 回车未确认<button class="retry-send" type="button" data-resend="${esc(localId||'')}">重发</button></span>`;return `<span class="message-delivery failed">发送失败<button class="retry-send" type="button" data-resend="${esc(localId||'')}" title="重新发送这条消息">重发</button></span>`;}
  function msgResendButton(message){
    if(!message||message.role!=='user')return '';
    return `<button class="msg-copy" type="button" data-msg-resend="${esc(message.id)}" aria-label="编辑后再次发送" title="将原文放回输入框">编辑</button>`;
  }
  function messageDate(ts){
    if(ts==null || ts==='' || ts===0)return null;
    const numeric=typeof ts==='number'||/^\d+(\.\d+)?$/.test(String(ts).trim());
    const d=numeric?new Date(Number(ts)>1e12?Number(ts):Number(ts)*1000):new Date(ts);
    return Number.isFinite(d.getTime()) ? d : null;
  }
  const clockTime=ts=>{
    const d=messageDate(ts);
    if(!d)return '';
    const pad=value=>String(value).padStart(2,'0'),now=new Date();
    return `${d.toDateString()===now.toDateString()?'':`${pad(d.getMonth()+1)}-${pad(d.getDate())} `}${pad(d.getHours())}:${pad(d.getMinutes())}`;
  };
  // Summarize typed metadata only. Tool output and free text are never activity signals.
  const toolActions=new Map([
    ['运行命令',['bash','shell','terminal','exec','exec_command','shell_command','run_command','execute_command']],
    ['读取文件',['read','readfile','read_file','readmediafile','view_image']],
    ['编辑文件',['edit','editfile','edit_file','multi_edit','multiedit','apply_patch','patch','str_replace_file','strreplacefile']],
    ['写入文件',['write','write_file','writefile']],['查找文件',['glob','ls','list_directory','globdirectory']],
    ['搜索内容',['grep','search','search_files','file_search']],['搜索网页',['websearch','web_search','searchweb']],
    ['读取网页',['webfetch','web_fetch','web_extract','fetchurl']],['更新计划',['todowrite','todo_write','update_plan','todo']],
    ['派出子 Agent',['task','agent','spawn_agent','delegate_task','subagent','launch_agent','createagent','runagent']],
    ['等待子 Agent',['wait_agent','waitagent','taskoutput']],['通知子 Agent',['send_input','send_message','sendmessage','followup_task']],
    ['恢复子 Agent',['resume_agent']],['停止子 Agent',['close_agent','interrupt_agent','taskstop']],
    ['管理后台进程',['process_manage']],['检查进度',['wait','write_stdin','job_output']],
    ['批量调用',['tool_call','multi_tool_use.parallel']],['生成图片',['image_generation']]
  ].flatMap(([label,names])=>names.map(name=>[name,label])));
  const programLabels=new Map([
    ['运行 Python',['python','python3']],['运行脚本',['node','ruby','perl','bash','sh','zsh']],
    ['查看进程',['ps','top']],['等待',['sleep']],['列出目录',['ls']],['读取文件',['head','cat','tail']],
    ['搜索内容',['rg','grep']],['查找文件',['find']],['构建项目',['make','cmake','ninja']],
    ['运行测试',['pytest']],['访问网络',['curl','wget']],['远程连接',['ssh']],['传输文件',['scp']]
  ].flatMap(([label,names])=>names.map(name=>[name,label])));
  const processLabels=new Map(Object.entries({wait:'等待进程',poll:'检查进程',status:'检查进程',list:'列出进程',
    log:'读取进程日志',logs:'读取进程日志',kill:'终止进程',stop:'停止进程',read:'读取进程输出',
    send:'发送进程输入',write:'写入进程输入',submit:'提交进程输入'}));
  function stepLabel(step){
    const short=step.name.replace(/^(functions|collaboration)\./,''),key=short.toLowerCase();
    if(short.startsWith('mcp__'))return 'MCP · '+short.slice(5).replaceAll('__',' / ');
    const hint=!window.TmuxShare&&typeof step.preview==='string'?step.preview:'';
    if(step.program)return (programLabels.get(step.program)||'运行命令')+' · '+(hint||step.program);
    if(key==='process_manage' && processLabels.has(step.action))return processLabels.get(step.action)+' · '+step.action;
    if(key==='tool_call')return step.batch>1?'批量调用 '+step.batch+' 个工具':'调用工具';
    const action=toolActions.get(key);
    return (action||'调用工具')+(step.agents>1?' × '+step.agents:'')+' · '+(hint||short);
  }
  const stepTime=step=>messageDate(step.returned_at)||messageDate(step.timestamp);
  const stepStatus=step=>step.status==='failed'?'失败':step.status==='returned'?'已返回':'已调用';
  function syncStepActivity(working){
    const node=$('transcript-messages')?.lastElementChild;
    if(!node?.classList.contains('tool-steps'))return;
    const stamp=Number(node.dataset.activity);
    const age=stamp?Math.floor((Date.now()-stamp)/1000):null;
    const busy=working&&!state.hibernated&&!state.needsInput?.has(state.selected)&&!state.transcriptMessages.at(-1)?.turn_final;
    // A missing return is not a heartbeat. Keep long silences visible even
    // when the pane still reports busy or the remote connection stalls.
    const quiet=busy&&age>=90;
    const label=quiet?'等待更新':busy?'工作中':'最近活动';
    const time=age===null?'':age<0||age>=3600?clockTime(stamp):age<3?'刚刚':age<60?age+' 秒前':Math.floor(age/60)+' 分钟前';
    node.classList.toggle('is-working',busy&&!quiet);
    const badge=node.querySelector('.tool-state'),at=node.querySelector('.tool-age');
    if(badge.textContent!==label)badge.textContent=label;
    if(at.textContent!==time)at.textContent=time;
  }
  function updateToolSteps(node,steps){
    const items=steps.items.slice(-32);
    // Concurrent calls may return out of order. Show the latest actual event.
    const last=items.reduce((a,b)=>{
      const at=stepTime(a),bt=stepTime(b);
      return at&&bt&&at>bt?a:b;
    });
    const failed=items.filter(step=>step.status==='failed').length;
    const pending=items.filter(step=>step.status==='called').length;
    if(!node){
      node=document.createElement('details');
      node.className='tool-steps';
      node.innerHTML='<summary></summary><ol aria-label="工具与子 Agent 调用记录"></ol>';
    }
    node.dataset.activity=stepTime(last)?.getTime()||'';
    node.querySelector('summary').innerHTML=
      `<span class="tool-state"></span><span class="chat-activity-text">${esc(stepLabel(last))}</span><time class="tool-age"></time>`+
      `<span class="tool-meta"><span class="tool-count">${steps.truncated?'最近 ':''}${items.length} 步</span> · ${stepStatus(last)}`+
      (pending&&last.status!=='called'?` · ${pending} 项未返回`:'')+
      (failed?` · <span class="tool-failure">${failed} 项失败</span>`:'')+'</span>';
    node.querySelector('ol').innerHTML=items.map(step=>{
      const at=clockTime(step.returned_at||step.timestamp);
      const start=messageDate(step.timestamp),end=messageDate(step.returned_at);
      const duration=start&&end&&end-start>=1000?Math.round((end-start)/1000)+'s':'';
      return `<li class="chat-activity-row${step.status==='failed'?' tool-failure':''}"><span class="tool-name">${esc(stepLabel(step))}</span><span>${stepStatus(step)}${duration?' · '+duration:''}</span>${at?`<time>${esc(at)}</time>`:''}</li>`;
    }).join('');
    return node;
  }
  // harness 历史附件 [{id,name,mime,size,sha256}]（user / assistant
  // 都可能带）：图片缩略图预览、文件 chip（名+大小），都指向
  // GET /api/<provider>/sessions/<sid>/attachments/<aid>（owner 鉴权，
  // 图片 inline）。样式复用 upload-cards 的 upload-grid/thumb/file。
  const ATTACHMENT_IMAGE_MIMES=new Set(['image/png','image/jpeg','image/gif','image/webp','image/avif','image/bmp']);
  function harnessAttachmentsHtml(message){
    const list=Array.isArray(message.attachments)?message.attachments:[];
    if(!list.length || !harnessPane(state.selected))return '';
    const items=list.filter(att=>att && att.id!=null && att.id!=='').map(att=>{
      const name=String(att.name||'附件');
      const href=harnessEndpoint(state.selected)+'/attachments/'+encodeURIComponent(att.id);
      if(ATTACHMENT_IMAGE_MIMES.has(String(att.mime||'').toLowerCase()))
        return `<a class="upload-thumb" href="${esc(href)}" target="_blank" rel="noopener" title="${esc(name)}">`
          +`<img src="${esc(href)}" alt="${esc(name)}" loading="lazy" decoding="async"`
          +` onerror="this.closest('.upload-thumb').classList.add('broken')"></a>`;
      const size=att.size!=null?formatSize(Number(att.size)||0):'';
      return `<a class="upload-file" href="${esc(href)}" download="${esc(name)}" title="${esc(name)}">`
        +`<svg class="ico"><use href="#i-file"/></svg><span>${esc(name)}</span>`
        +(size?`<span style="color:var(--muted);flex:none">${esc(size)}</span>`:'')+'</a>';
    }).join('');
    return items?`<div class="upload-grid">${items}</div>`:'';
  }
  // Muse structured widgets: option buttons (dashed, like the
  // Muse app) send the chosen text via the widget protocol;
  // unknown kinds show a placeholder, never the raw token.
  function museCleanText(text){
    // Sandbox file links render as remote_files chips below; strip
    // the markup so old stored rows never show a bare filename.
    return String(text||'').replace(/\[\[hatch_widget:[^\]]*\]\]/g,'')
      .replace(/!?\[([^\]]*)\]\(sandbox:\/\/workspace\/[^)\s]+\)/g,
        (m,label)=>label && !/\.[a-z0-9]{1,8}$/i.test(label)?label:'')
      .replace(/sandbox:\/\/workspace\/[^\s)\]]+/g,'')
      .replace(/\[(?:image|file):[^\]\s]+\s+workspace\/[^\]\s]+\]/g,'')
      .replace(/\n{3,}/g,'\n\n').trim();
  }
  // Muse generated files (remote_files from sandbox links):
  // chips onto the session files gateway -- download for every
  // file, inline preview (files/raw) for images/text/pdf.
  const REMOTE_PREVIEW_EXT=/\.(png|jpe?g|gif|webp|avif|bmp|md|markdown|txt|log|json|csv|pdf)$/i;
  const REMOTE_IMAGE_EXT=/\.(png|jpe?g|gif|webp|avif|bmp)$/i;
  function museRemoteFilesHtml(message){
    const list=Array.isArray(message.remote_files)?message.remote_files:[];
    if(!list.length || !harnessPane(state.selected))return '';
    const items=list.filter(f=>f && typeof f.path==='string'
      && f.path.startsWith('workspace/')).map(f=>{
      const name=String(f.name||f.path.split('/').pop()||'文件');
      const base=harnessEndpoint(state.selected)+'/files/';
      const q='?path='+encodeURIComponent(f.path);
      if(REMOTE_IMAGE_EXT.test(name))
        return `<a class="upload-thumb" href="${esc(base+'raw'+q)}" target="_blank" rel="noopener" title="${esc(name)}">`
          +`<img src="${esc(base+'raw'+q)}" alt="${esc(name)}" loading="lazy" decoding="async"`
          +` onerror="this.closest('.upload-thumb').classList.add('broken')"></a>`;
      const preview=REMOTE_PREVIEW_EXT.test(name)
        ? `<a href="${esc(base+'raw'+q)}" target="_blank" rel="noopener" style="flex:none">预览</a>`:'';
      return `<span class="upload-file"><svg class="ico"><use href="#i-file"/></svg>`
        +`<a href="${esc(base+'download'+q)}" download="${esc(name)}" title="下载 ${esc(name)}">${esc(name)}</a>${preview}</span>`;
    }).join('');
    return items?`<div class="upload-grid">${items}</div>`:'';
  }
  function museWidgetsHtml(message){
    const widgets=Array.isArray(message.widgets)?message.widgets:[];
    if(!widgets.length)return '';
    return widgets.map(widget=>{
      if(widget.kind!=='option'||!Array.isArray(widget.options))
        return '<div class="muse-widget-unknown">不支持的交互组件</div>';
      const selected=widget.status==='selected';
      const buttons=widget.options.map((option,index)=>{
        const chosen=selected&&widget.selected_index===index;
        return `<button type="button" class="muse-widget-option${chosen?' chosen':''}" data-muse-widget="${esc(widget.widget_id)}" data-option-index="${index}"${selected?' disabled':''}>${esc(option)}</button>`;
      }).join('');
      return `<div class="muse-widget-options">${buttons}</div>`;
    }).join('');
  }
  function transcriptBubble(message, plain=false, receipt='', call=null, wire=null, allowQuote=false){
    if(call){
      const label=call.deliveryLabel || (call.return_state==='received'?'发送方已接收回复':call.relay_ask && call.status==='ok'?'已回复':call.status==='timeout'?'等待超时':call.received_at?'目标会话已接收':(call.status==='error'?'发送失败':'尚未确认接收'));
      return `<article class="chat-message user" data-id="${esc(message.id)}"><div class="chat-user-wrap outgoing-relay">${relayCard(call,message,label)}</div></article>`;
    }
    if(message.role==='delivery' && dshPane(state.selected)){
      const files=message.files || [], shown=files.slice(0,8);
      const buttons=shown.map(file=>`<button type="button" data-delivery-index="${file.index}" title="${esc(file.description||file.name)}">${esc(file.name)}</button>`).join('');
      const more=files.length>shown.length ? `<button type="button" data-delivery-index="${files[8].index}">查看其余 ${files.length-8} 项</button>` : '';
      return `<article class="chat-message assistant" data-id="${esc(message.id)}"><div class="delivery-files"><strong>交付文件 · ${files.length}</strong>${buttons}${more}</div></article>`;
    }
    if(message.role==='audit')return `<article class="chat-message assistant" data-id="${esc(message.id)}"><div class="assistant-body"><small>审批记录 · ${esc(clockTime(message.timestamp))}</small><p>${esc(message.text)}</p></div></article>`;
    if(message.role==='status'||message.role==='activity'){
      // A harness event that is not a message, such as a compaction: a quiet divider in the history.
      const at=clockTime(message.timestamp);
      if(message.role==='activity')return `<article class="chat-message chat-activity${message.failed?' failed':''}" data-id="${esc(message.id)}"><div class="chat-activity-row" role="note"><span class="chat-activity-text">${esc(message.text)}</span>${at?`<time>${esc(at)}</time>`:''}</div></article>`;
      return `<article class="chat-message chat-status" data-id="${esc(message.id)}"><div class="chat-status-row" role="note"><span>${esc(message.text)}${at?` · ${esc(at)}`:''}</span></div></article>`;
    }
    if(message.role==='interaction'){
      return '<article class="chat-message assistant" data-id="'+esc(message.id)+'"><div class="assistant-body"><strong>提问记录</strong><pre class="interaction-text">'+htmlEscape(message.text)+'</pre></div></article>';
    }
    const clock=message.relay_return || wire || message.relay_receipt ? '' : clockTime(message.timestamp);
    const translate=message.role==='assistant'&&selectedCaps().translate&&!message.relay_return&&!wire&&!globalThis.TmuxShare&&message.text
      ? `<button class="msg-copy" type="button" data-translate="${esc(message.id)}" title="用翻译模型译为中文">翻译</button>`:'';
    const quote=allowQuote && message.text && (message.role==='assistant'||message.role==='user') &&
      !wire && !message.relay_return && !message.relay_receipt
      ? `<button class="msg-copy" type="button" data-msg-quote="${esc(message.id)}" title="引用到草稿">引用</button>`:'';
    const copy=`<div class="msg-actions">${clock?`<span class="msg-time">${esc(clock)}</span>`:''}${msgResendButton(message)}${quote}<button class="msg-copy" type="button" data-msg-copy="${esc(message.id)}" title="复制整条消息（含代码/表格源码）">复制全部</button>${translate}</div>`;
    if(message.relay_return){
      const route=message.relay_return,atChild=message.role==='assistant';
      const card=relayCard(route,message,atChild?'委派回复':'委派回复 · 本会话已接收',atChild,plain,{reply:true,body:route.body});
      return `<article class="chat-message ${atChild?'assistant':'user'}" data-id="${esc(message.id)}"><div class="chat-user-wrap incoming-relay">${card}${copy}</div></article>`;
    }
    if(wire){
      const route=wire.call||{child:state.selected};
      const card=relayCard(route,message,wire.status,true,plain,wire);
      return `<article class="chat-message ${wire.reply?'assistant':'user'}" data-id="${esc(message.id)}"><div class="chat-user-wrap incoming-relay">${card}${copy}</div></article>`;
    }
    if(message.role==='user' && message.relay_receipt){
      const card=relayCard(message.relay_receipt,message,'已接收',true,plain);
      return `<article class="chat-message user" data-id="${esc(message.id)}"><div class="chat-user-wrap incoming-relay">${card}${copy}</div></article>`;
    }
    const text=plain?`<pre class="plain-message">${htmlEscape(String(message.text||''))}</pre>`:null;
    const attachments=harnessAttachmentsHtml(message)+museRemoteFilesHtml(message);
    return message.role==='user'
      ? `<article class="chat-message user" data-id="${esc(message.id)}"><div class="chat-user-wrap"><div class="chat-bubble">${text??userBubbleHtml(message)}${attachments}</div>${receipt?`<span class="message-delivery sent">${receipt}</span>`:''}${copy}</div></article>`
      : `<article class="chat-message assistant" data-id="${esc(message.id)}"><div class="assistant-body">${text??markdown(museCleanText(message.text))}${museWidgetsHtml(message)}${attachments}${copy}</div></article>`;
  }
  // Borrowed from Open WebUI (src/lib/components/chat/Messages/Markdown.svelte:121):
  // while streaming, marked parses at most once per animation frame — every
  // update that lands inside the same frame only replaces the pending text —
  // and when done the final text parses immediately. Upstream cancels the
  // pending frame in onDestroy; here a pane switch / mode change does the
  // same (closeConnections), and the frame callback drops a render whose
  // pane is no longer selected, so a stale frame can never paint over a
  // new pane. The other half of A2 — streamLargeDeltasAsRandomChunks in
  // streaming/index.ts, re-chunking large deltas into random 1–3 char
  // pieces — is a typewriter effect for providers that send large chunks
  // at once; TmuxWeb's transcript arrives whole, so that half is
  // deliberately not taken.
  let transcriptRenderFrame=null, transcriptRenderPending=null;
  function cancelScheduledTranscriptRender(){if(transcriptRenderFrame!=null){cancelAnimationFrame(transcriptRenderFrame);transcriptRenderFrame=null;}transcriptRenderPending=null;}
  function renderTranscriptNow(messages){cancelScheduledTranscriptRender();renderTranscript(messages);}
  function scheduleTranscriptRender(paneId,messages,afterRender){
    transcriptRenderPending={paneId,messages,afterRender};
    if(transcriptRenderFrame!=null)return;
    transcriptRenderFrame=requestAnimationFrame(()=>{
      transcriptRenderFrame=null;
      const pending=transcriptRenderPending;transcriptRenderPending=null;
      if(!pending||state.selected!==pending.paneId||state.mode!=='chat')return;
      renderTranscript(pending.messages);
      if(pending.afterRender)pending.afterRender();});}
  // Streaming poll path: coalesce into one render per frame; the final
  // update (agent no longer waiting) renders immediately, like upstream's
  // `done` branch. The scroll-to-bottom runs inside the same frame, right
  // after the DOM write — never ahead of it.
  function applyTranscriptUpdate(paneId,messages,scrollToBottom,done){
    const after=scrollToBottom?()=>{if(state.stick!==false)scroll.scrollTop=scroll.scrollHeight;}:null;
    if(done){renderTranscriptNow(messages);if(after)after();return;}
    scheduleTranscriptRender(paneId,messages,after);}
  // A streaming agent appends one message at a time. Rebuilding every bubble (and
  // re-parsing every markdown block) for each of them is what made a long chat
  // feel heavy, so an append-only update only renders the new tail.
  function renderTranscript(messages=state.transcriptMessages){hideLoadCard();
    messages=messages.slice(-TRANSCRIPT_PAGE_MAX);
    state.transcriptMessages=messages;
    refreshSenderLedger();
    reconcilePending(messages);
    const originals=window.TmuxTranslation?.match(state.selected,state.transcriptSession||state.transcripts.get(state.selected)?.session,messages);
    messages=relayTimeline(messages);
    state.messageText=new Map(messages.map(message=>[String(message.id),String(message.text||'')]));
    const host=$('transcript-messages'),before=state.renderedMessages||new Map(),next=new Map();
    const pending=new Map();
    const local=[...state.pendingMessages].filter(([,message])=>message.pane===state.selected)
      .sort((a,b)=>(a[1].createdAt||0)-(b[1].createdAt||0));
    const pendingTail=local.slice(-TRANSCRIPT_PAGE_MAX);
    const formal=messages.slice(Math.max(0,messages.length+pendingTail.length-TRANSCRIPT_PAGE_MAX));
    for(const [id,message] of pendingTail){
      const index=pendingAnchorIndex(formal,message),slot=pending.get(index)||[];
      slot.push({id,message});pending.set(index,slot);
    }
    const ordered=[];
    const holder=document.createElement('div');
    let budget=9500-(formal.length+pendingTail.length)*14;
    let changed=false;
    function append(id,revision,makeHtml,fallback){
      let item=before.get(id);
      const same=item&&(Array.isArray(revision)
        ? revision.every((value,index)=>value===item.revision[index]):item.revision===revision);
      if(!same||item.cost>budget+14){
        holder.innerHTML=makeHtml();
        enhanceBlocks(holder);rewriteLocalLinks(holder);
        let cost=holder.querySelectorAll('*').length;
        if(fallback&&cost>budget+14){
          holder.innerHTML=fallback();
          cost=holder.querySelectorAll('*').length;
        }
        item={revision,node:holder.firstElementChild,cost};
        changed=true;
      }
      budget=Math.max(0,budget+14-item.cost);
      next.set(id,item);ordered.push(item.node);
    }
    const activity=!relayView?.history && !harnessPane(state.selected) && state.transcripts.get(state.selected)?.toolSteps;
    let latestUser=null;
    if(activity){
      for(let i=state.transcriptMessages.length-1;i>=0;i--){
        if(state.transcriptMessages[i].role==='user'){latestUser=state.transcriptMessages[i];break;}
      }
    }
    const composing=pendingTail.some(([,m])=>!['failed','unsubmitted','translating','translate-failed'].includes(m.status));
    const steps=!composing && Array.isArray(activity?.items) && activity.items.length &&
      (activity.anchor??null)===(latestUser?.id??null) && activity.items.every(x=>typeof x?.name==='string')?activity:null;
    // Reserve an explicit allowance. Operational rows never consume message slots.
    if(steps)budget=Math.max(0,budget-160);
    const allowQuote=!relayView && quoteEnabled();
    const wireTurns=relayTurns(formal);
    const receipts=new Map();
    let nextRole='';
    for(let i=formal.length-1;i>=0;i--){
      const msg=formal[i];
      if(msg.role==='user'&&state.chatReceipts.has(state.selected+'|'+msg.id)){
        const label=!nextRole&&state.needsInput?.has(state.selected)?'等待人工处理':
          nextRole==='assistant'?'对方已开始回复':'对方已收到';
        receipts.set(String(msg.id),label);
      }
      if(msg.role==='user'||msg.role==='assistant')nextRole=msg.role;
    }
    for(let index=0;index<=formal.length;index++){
      if(steps && index===formal.length){
        const id='tool-steps:'+String(steps.anchor),revision=JSON.stringify(steps);
        if(!state.messageText.has(id)){
          let item=before.get(id);
          if(!item?.node.classList.contains('tool-steps')){
            item={node:updateToolSteps(null,steps),revision};
            item.node.dataset.id=id;changed=true;
          }else if(item.revision!==revision){
            updateToolSteps(item.node,steps);
            item.revision=revision;changed=true;
          }
          next.set(id,item);ordered.push(item.node);
        }
      }
      for(const {id,message} of pending.get(index)||[]){
        const bubble=plain=>`<article class="chat-message user pending" data-id="${esc(id)}"><div class="chat-user-wrap"><div class="chat-bubble">${plain?htmlEscape(message.text):userBubbleHtml(message)}</div>${deliveryHtml(message,id)}</div></article>`;
        append(id,message.direct?[message.status,message.queued,message.reason]:message.status,()=>bubble(false),()=>bubble(true));
      }
      if(index===formal.length)break;
      const source=formal[index],id=String(source.id);
      const original=originals?.get(id);
      const message=original?{...source,original}:source;
      const receipt=receipts.get(id)||'';
      const senderCall=message.senderCall || (message===relayView?.sender?relayView.call:null);
      const wire=wireTurns.get(source);
      const revision=[message.role,message.timestamp,message.text,message.files,original,receipt,
        message.role==='assistant' && selectedCaps().translate,wire?.status,wire && relayPaneLabel(state.selected),wire?.call?.parent && relayPaneLabel(wire.call.parent),senderCall?.deliveryLabel,senderCall?.received_at,senderCall?.status,senderCall?.return_state,senderCall?.progress,JSON.stringify(message.widgets||null),message.relay_return?.id, message.relay_return?.body, message.relay_receipt?.id, message.relay_receipt?.task_stage, senderCall?.task_stage,
        message.attachments?JSON.stringify(message.attachments):null,message.remote_files?JSON.stringify(message.remote_files):null,
        message.relay_receipt && relayPaneLabel(message.relay_receipt.parent),
        message.relay_receipt && relayPaneLabel(message.relay_receipt.child),allowQuote];
      // Avoid building a huge Markdown tree before the DOM budget can apply.
      const huge=typeof message.text==='string' && message.text.length>65536;
      append(id,revision,()=>transcriptBubble(message,huge,receipt,senderCall,wire,allowQuote),()=>transcriptBubble(message,true,receipt,senderCall,wire,allowQuote));
    }
    for(const [id,item] of before){
      if(next.get(id)===item)continue;
      visObserver?.unobserve(item.node);
      item.node.remove();
      changed=true;
    }
    if(!host.firstElementChild){
      host.append(...ordered);
    }else{
      let position=host.firstElementChild;
      for(const node of ordered){
        if(node===position)position=position.nextElementSibling;
        else {host.insertBefore(node,position);changed=true;}
      }
    }
    for(const node of [...host.children])if(!next.has(node.dataset.id))node.remove();
    if(ordered.length){
      transcriptNotice.hidden=true;
      if(messages.length){
        delete transcriptNotice.dataset.pane;
        if(launchingPane?.id===state.selected)launchingPane=null;
      }
    }
    state.renderedMessages=next;
    translation?.sync();
    if(steps)syncStepActivity(agentWorking());
    host.classList.add('active');$('message-shell').hidden=true;
    if(changed){enhancePathsLazy(host,true);if(PERF_MODE)watchVisibility(host);clientTrace(messages,'update');}
    locateRelay();
  }
  const CODE_LANG_RE=/language-([\w+#-]+)/;
  // Extensions declare capabilities. The host owns both actions and the original Markdown.
  function quoteEnabled(){
    return !window.TmuxShare && !!window.TmuxExtensions?.catalog().actions.some(a=>a.command==='composer.quote');
  }
  let quoteAvailable=quoteEnabled();
  document.addEventListener('tmuxweb:extensions',()=>{
    const enabled=quoteEnabled();
    if(enabled===quoteAvailable)return;
    quoteAvailable=enabled;
    if(state.mode==='chat' && state.selected && !relayView && !transcriptRenderPending &&
       state.transcriptMessages.length)scheduleTranscriptRender(state.selected,state.transcriptMessages);
  });
  async function quoteMessage(button){
    const key=button.dataset.msgQuote,text=state.messageText?.get(key);
    if(!text || relayView || !state.selected || state.mode!=='chat' || !quoteEnabled())return;
    if(input.disabled || input.readOnly){toast('当前会话无法编辑草稿');return;}
    if(button.hasAttribute('aria-busy'))return;
    const pane=state.selected,session=state.transcriptSession,selection=paneSelection;
    button.setAttribute('aria-busy','true');
    try{
      await window.TmuxExtensions.refresh();
      if(pane!==state.selected || session!==state.transcriptSession || selection!==paneSelection ||
         state.mode!=='chat' || relayView || !button.isConnected || state.messageText?.get(key)!==text ||
         !quoteEnabled() || input.disabled || input.readOnly){
        toast('扩展或会话已变化，请重新选择');return;
      }
      const next=input.value+(input.value?'\n\n':'')+text.replace(/\r\n?/g,'\n').split('\n').map(line=>'> '+line).join('\n')+'\n';
      if(input.maxLength>=0 && next.length>input.maxLength){toast('引用超出草稿长度');return;}
      input.value=next;
      input.dispatchEvent(new Event('input',{bubbles:true}));
      input.focus({preventScroll:true});
    }catch{toast('引用失败，请重试');}
    finally{button.removeAttribute('aria-busy');}
  }
  function manualCopy(text){
    manualCopyDialog?.close();
    const dialog=document.createElement('dialog'),box=document.createElement('div');
    manualCopyDialog=dialog;
    dialog.className='message-menu';
    dialog.setAttribute('aria-label','手动复制');
    dialog.onclose=()=>{dialog.remove();if(manualCopyDialog===dialog)manualCopyDialog=null;};
    dialog.onclick=e=>{if(e.target===dialog)dialog.close();};
    const area=document.createElement('textarea'),close=document.createElement('button');
    area.readOnly=true;area.value=text;area.setAttribute('aria-label','手动复制');
    close.type='button';close.textContent='关闭';close.onclick=()=>dialog.close();
    box.append('复制失败，请手动复制',area,close);
    dialog.append(box);document.body.append(dialog);
    dialog.showModal();area.select();
  }
  let copyTimer,lastCopyMessage='',copyAttempt=0;
  function reportCopy(ok){
    const status=$('copy-status');
    if(!status)return;
    clearTimeout(copyTimer);
    const message=ok?'复制成功':'复制失败';
    lastCopyMessage=lastCopyMessage===message?message+'\u00a0':message;
    status.textContent=lastCopyMessage;
    status.classList.add('show');
    copyTimer=setTimeout(()=>{status.classList.remove('show');status.textContent='';},1800);
  }
  const copyFeedback=new WeakMap();
  async function copyText(text,button){const value=String(text==null?'':text);let ok=false;
    const attempt=++copyAttempt,selection=paneSelection;
    try{if(navigator.clipboard&&window.isSecureContext){await navigator.clipboard.writeText(value);ok=true;}}catch{}
    if(attempt!==copyAttempt || selection!==paneSelection)return ok;
    if(!ok){const focused=document.activeElement;const area=document.createElement('textarea');area.value=value;area.setAttribute('readonly','');
      area.style.cssText='position:fixed;top:-1000px;left:-1000px;opacity:0';document.body.appendChild(area);
      area.select();try{ok=document.execCommand('copy');}catch{ok=false;}
      const restore=document.activeElement===area;area.remove();
      if(restore && focused?.isConnected)focused.focus({preventScroll:true});}
    reportCopy(ok);
    if(!ok && button?.hasAttribute('data-msg-copy') && button.isConnected &&
       state.messageText?.get(button.dataset.msgCopy)===value)manualCopy(value);
    if(button){
      const label=button.querySelector('.btn-label')||button;
      const old=copyFeedback.get(button);
      const original=old?.original??label.textContent;
      if(old)clearTimeout(old.timer);
      button.classList.toggle('copied',ok);
      label.textContent=ok?'已复制':'复制失败';
      const timer=setTimeout(()=>{
        label.textContent=original;button.classList.remove('copied');copyFeedback.delete(button);
      },1400);
      copyFeedback.set(button,{original,timer});
    }
    return ok;}
  function tableMarkdown(table){const rows=[...table.querySelectorAll('tr')];if(!rows.length)return '';
    const line=row=>'| '+[...row.children].map(cell=>String(cell.textContent).trim().replace(/\|/g,'\\|')).join(' | ')+' |';
    const head=line(rows[0]),width=rows[0].children.length,divider='| '+Array(width).fill('---').join(' | ')+' |';
    return [head,divider,...rows.slice(1).map(line)].join('\n');}
  function tableTsv(table){return [...table.querySelectorAll('tr')].map(row=>[...row.children].map(cell=>String(cell.textContent).trim()).join('\t')).join('\n');}
  function blockShell(kind,kindLabel){const wrap=document.createElement('div');wrap.className='block-wrap';wrap.dataset.kind=kind;
    wrap.innerHTML=`<div class="block-bar"><span class="block-kind">${kindLabel}</span>`
      +`<button class="block-btn" type="button" data-block-copy title="${kind==='table'?'复制为 TSV':kind==='mermaid'?'复制 mermaid 源码':'复制代码'}"><svg class="ico"><use href="#i-copy"/></svg><span class="btn-label">复制</span></button>`
      +(kind==='table'||kind==='mermaid'?`<button class="block-btn" type="button" data-block-source title="切换源码/渲染">源码</button>`:'')
      +'</div>';return wrap;}
  let mermaidLoading=null;
  function loadMermaid(){if(window.mermaid)return Promise.resolve(window.mermaid);
    if(mermaidLoading)return mermaidLoading;
    mermaidLoading=new Promise((resolve,reject)=>{const script=document.createElement('script');
      script.src='/assets/mermaid/mermaid.min.js';
      script.onload=()=>{try{window.mermaid.initialize({startOnLoad:false,theme:'neutral',securityLevel:'strict',
        flowchart:{htmlLabels:false},fontFamily:'ui-sans-serif,system-ui'});resolve(window.mermaid);}catch(error){reject(error);}};
      script.onerror=()=>reject(new Error('无法加载 mermaid'));document.head.appendChild(script);});
    return mermaidLoading;}
  function enhanceBlocks(root,{diagrams=true}={}){root.querySelectorAll('article.assistant .assistant-body').forEach(body=>{
    body.querySelectorAll('pre').forEach(pre=>{if(pre.closest('.block-wrap,.plain-message'))return;
      const code=pre.querySelector('code')||pre,source=code.textContent||'',
        lang=(code.className.match(CODE_LANG_RE)||[])[1]||'';
      if(lang==='mermaid' && diagrams){const wrap=blockShell('mermaid','mermaid');wrap.dataset.source=source;
        const rendered=document.createElement('div');rendered.className='mermaid-target block-rendered';
        rendered.innerHTML='<span class="block-kind">渲染中…</span>';
        const sourceView=document.createElement('pre');sourceView.className='block-source';sourceView.hidden=true;sourceView.textContent=source;
        wrap.append(rendered,sourceView);pre.replaceWith(wrap);
        loadMermaid().then(mermaid=>mermaid.render('m'+Math.random().toString(36).slice(2),source))
          .then(result=>{
            const markup=result&&result.svg?result.svg:String(result||'');
            const elements=(markup.match(/<[a-z]/gi)||[]).length;
            if(!rendered.isConnected)return;
            if(elements+document.getElementsByTagName('*').length>12000){
              sourceView.hidden=false;wrap.dataset.sourceShown='1';rendered.hidden=true;return;
            }
            rendered.innerHTML=markup;
          })
          .catch(error=>{rendered.innerHTML=`<p class="block-error">mermaid 渲染失败：${htmlEscape(String(error.message||error))}</p>`;
            sourceView.hidden=false;wrap.dataset.sourceShown='1';});
        return;}
      const wrap=blockShell('code',lang||'code');wrap.dataset.source=source;
      pre.replaceWith(wrap);wrap.appendChild(pre);});
    body.querySelectorAll('table').forEach(table=>{if(table.closest('.block-wrap'))return;
      const wrap=blockShell('table','table');wrap.dataset.source=tableMarkdown(table);wrap.dataset.tsv=tableTsv(table);
      const sourceView=document.createElement('pre');sourceView.className='block-source';sourceView.hidden=true;sourceView.textContent=wrap.dataset.source;
      const holder=document.createElement('div');holder.className='table-holder block-rendered';
      table.replaceWith(wrap);wrap.append(holder,sourceView);holder.appendChild(table);});});}
  function toggleBlockSource(wrap,button){const source=wrap.querySelector('.block-source');const target=wrap.querySelector('.block-rendered');
    if(!source||!target)return;const showSource=source.hidden;source.hidden=!showSource;target.hidden=showSource;
    button.textContent=showSource?'渲染':'源码';button.setAttribute('aria-pressed',String(showSource));}
  function addOptimisticMessage(text,original,direct){
    if(relayView?.pending||relayView?.history)leaveRelayView();
    const localId='pending-'+Date.now()+'-'+Math.random().toString(36).slice(2);
    const baselineIds=new Set(state.transcriptMessages.map(message=>String(message.id)));
    const pane=state.selected;
    state.pendingMessages.set(localId,{pane,text,original,direct,submit:true,
      status:direct?'translating':'sending',queued:direct&&directSends.has(pane),baselineIds,createdAt:Date.now()});
    if(!direct){state.waiting=true;state.waitingSince=Date.now()/1000;syncProgress();}
    renderTranscriptNow();
    requestAnimationFrame(()=>{if(state.selected===pane){scroll.scrollTop=scroll.scrollHeight;state.stick=true;}});
    return localId;
  }
  function setOptimisticStatus(localId,status){
    const pending=state.pendingMessages.get(localId);
    if(!pending)return;
    pending.status=status;
    if(pending.pane!==state.selected)return;
    renderTranscriptNow();
    if(state.stick)requestAnimationFrame(()=>{
      if(state.stick&&state.selected===pending.pane)scroll.scrollTop=scroll.scrollHeight;
    });
  }
  // 轮询间隔：跑任务时靠 1.5s 的 tail 给实时感，transcript 2s 看一次结果就够了；
  // 空闲越久越省：30s 内 1.5s，之后 3s，5 分钟后 5s，10 分钟后 10s。
  // 高延迟链路上每次轮询都是一次往返，空闲时拉长间隔是最便宜的省法。
  function transcriptPollDelay(){
    if(state.waiting)return 2000;
    const idleFor=state.lastTranscriptChange?Date.now()-state.lastTranscriptChange:1e9;
    return idleFor<30000?1500:idleFor<300000?3000:idleFor<600000?5000:10000;
  }
  let transcriptRead = null;
  let readRetryAt = 0;
  function clearReadRecovery() {
    if (!readRetryAt) return;
    readRetryAt = 0;
    state.transcriptFailures = 0;
    const retry = $('chat-read-retry');
    if (retry.contains(document.activeElement)) {
      if (!scroll.hasAttribute('tabindex')) scroll.tabIndex = -1;
      scroll.focus({preventScroll:true});
    }
    retry.hidden = true;
  }
  function planReadRecovery(reason, includeDetail = true) {
    const base = Math.min(30000,1000 * 2 ** Math.min(state.transcriptFailures,5));
    const delay = Math.round(base * (0.8 + Math.random() * 0.2));
    state.transcriptFailures++;
    readRetryAt = Date.now() + delay;
    $('read-retry-now').removeAttribute('aria-disabled');
    $('read-retry-status').textContent = '对话读取失败 · ' + Math.ceil(delay/1000) + ' 秒后重试';
    const detail = $('read-retry-detail');
    detail.textContent = includeDetail ? reason : '';
    detail.title = detail.textContent;
    $('chat-read-retry').hidden = false;
    return delay;
  }
  $('read-retry-now').onclick = () => {
    if (state.selected && !transcriptRead) {
      refreshTranscript(state.selected,{force:true,refresh:true});
    }
  };
  function cancelTranscriptRead() {
    if (!transcriptRead) return;
    if (transcriptRead.kind === 'connect') connectingSelection = null;
    transcriptRead.controller.abort();
    transcriptRead = null;
  }
  function beginTranscriptRead(selection,kind) {
    cancelTranscriptRead();
    if (readRetryAt) {
      $('read-retry-status').textContent = '正在重新读取对话…';
      $('read-retry-now').setAttribute('aria-disabled','true');
    }
    const read = {selection,kind,controller:new AbortController()};
    transcriptRead = read;
    return read;
  }
  async function refreshTranscript(id,{force=false,refresh=false}={}){if(state.selected!==id||state.mode!=='chat')return;
    if(harnessPane(id)){if(refresh)closeHarnessStream();return followHarness(id);}
    const selection=paneSelection;
    if(connectingSelection===selection)return;
    if (!force && !refresh && Date.now() < readRetryAt) {
      scheduleTranscriptPoll(id,readRetryAt-Date.now());
      return;
    }
    if(transcriptNotice.dataset.pane===id){
      return connectTranscript(id,false);
    }
    const kind = refresh ? 'refresh' : force ? 'full' : 'poll';
    if (transcriptRead?.selection === selection &&
        (kind === 'poll' || transcriptRead.kind === 'refresh' || transcriptRead.kind === kind)) return;
    const read = beginTranscriptRead(selection,kind);
    const fullFirst=!!state.needsFullTranscript;state.needsFullTranscript=false;
    const limit=TRANSCRIPT_PAGE;
    // 缓存只画了最后 40 条，全量补齐后内容会变长：读者原本就在最底部，补完也得还在底部
    const first=state.transcriptMtime===null;
    // 稳态轮询才挂长轮询：force/手动刷新走全量立即回；有基线（sig 或 since）才有得等
    const steady=!force&&!refresh&&!fullFirst,longPoll=steady&&(!!state.transcriptSig||state.transcriptMessages.length>0);
    const sinceId=(!force&&!refresh&&!fullFirst&&state.transcriptMessages.length)?String(state.transcriptMessages[state.transcriptMessages.length-1].id):'';
    let nextDelay=null;const asked=Date.now();
    try{const sig=!fullFirst&&state.transcriptSig?`&sig=${encodeURIComponent(state.transcriptSig)}`:'';
      const since=sinceId?`&since=${encodeURIComponent(sinceId)}`:'';
      const wait=longPoll?'&wait=20':'';
      const d=await api(`/api/panes/${encodeURIComponent(id)}/transcript?limit=${limit}&windowed=1${refresh?'&refresh=1':''}${sig}${since}${wait}`,{signal:read.controller.signal});if(read !== transcriptRead || selection!==paneSelection||state.selected!==id||state.mode!=='chat')return;
      // 后台重试的状态也走这条轮询：必须在 unchanged 早退之前同步，否则
      // transcript 不动时气泡永远收不到终态。
      if (d.error && !d.messages?.length && !d.unchanged) throw new Error(d.error);
      if(!d.error && (d.messages?.length || (d.unchanged && state.transcriptMessages.length)))window.TmuxNeedsYouInbox?.viewed(id);
      syncResendState(d);
      syncQuestionNotice(id,d);
      showError('');clearReadRecovery();$('status-dot').className='status-dot live';
      // 服务端真的挂住过（long_poll）才立即再挂；远端 pane 和旧服务端没这个标记，
      // 沿用原来的退避间隔，不会被打成紧循环
      // An "unchanged" answer that came straight back was not held, whatever it says: pace it.
      nextDelay=d.long_poll&&!(d.unchanged&&Date.now()-asked<400)?0:transcriptPollDelay();
      if(d.unchanged){state.waiting=!!d.waiting;state.waitingSince=d.waiting_since||null;syncProgress();
        return;}
      if(d.session_id && state.transcriptSession && d.session_id!==state.transcriptSession && relayView){
        leaveRelayView();
        toast('会话记录已切换。');
      }
      if(!d.incremental)acceptTail(d);
      if(d.session_id)state.transcriptSession=d.session_id;
      state.hibernated=!!d.hibernated;
      const signature=d.signature||transcriptSignature(d),changed=force||signature!==state.transcriptSig;
      if(!d.incremental)state.hasMore=!!d.has_more;
      syncEarlierBar();
      if(d.model){modelState.current=d.model;$('model-current').textContent=modelLabel();}
      if(d.provider&&/^(codex|claude|hermes|kimi|agy)$/.test(d.provider))$('model-pick-wrap').hidden=false;
      state.transcriptProvider=d.provider||'';state.waiting=!!d.waiting;state.waitingSince=d.waiting_since||null;syncProgress();
      const follow=state.stick && !relayView && (atBottom() || fullFirst);
      if(d.incremental){
        const merged=mergeIncrementalMessages(state.transcriptMessages,d.messages,sinceId);
        if(!merged){await refreshTranscript(id,{force:true});return;}
        state.transcriptLimit=Math.max(TRANSCRIPT_PAGE,merged.length);
        if(merged.length===TRANSCRIPT_PAGE_MAX)state.hasMore=true;
        rememberTranscript(id,{...d,has_more:state.hasMore,messages:merged,stepsOnly:!d.messages.length});
        if(changed){state.lastTranscriptChange=Date.now();state.transcriptSig=signature;state.transcriptMtime=d.mtime;applyTranscriptUpdate(id,merged,follow||first,!d.waiting);syncProgress();}
        else {refreshSenderLedger();syncProgress();}
      }else{
        rememberTranscript(id,d);
        if(changed){state.lastTranscriptChange=Date.now();state.transcriptSig=signature;state.transcriptMtime=d.mtime;applyTranscriptUpdate(id,d.messages,follow||first,!d.waiting);syncProgress();}
        else {refreshSenderLedger();syncProgress();}
      }
    }catch(e){if(read !== transcriptRead || selection!==paneSelection)return;
      if(emptyTranscript(id,e) && state.selected===id && !relayView){
        if(state.transcripts.has(id))dropStaleTranscript(id);
        else showTranscriptNotice(id);
        nextDelay=5000;}
      else nextDelay=planReadRecovery(e.message);}
    finally{
      if (transcriptRead === read) {
        transcriptRead = null;
        if(selection===paneSelection)scheduleTranscriptPoll(id,nextDelay==null?transcriptPollDelay():nextDelay);
      }
    }}
  const tailNav=$('live-keys-nav'), keyboardToggle=$('live-keyboard-toggle');
  function expandTailKeys(open){
    keyboardToggle.setAttribute('aria-expanded',String(open));
    tailNav.hidden=!open;
    if(open)tailNav.scrollLeft=0;
    else if(tailLoop)tailLoop.keys=tailLoop.keys.filter(entry=>entry.physical);
  }
  keyboardToggle.onclick=()=>{
    if(tailLoop)expandTailKeys(tailNav.hidden);
  };
  const tailText=$('live-tail-text');
  const desktopKeys=matchMedia('(hover:hover) and (pointer:fine)');
  function syncTailKeyboard(){
    tailText.tabIndex=desktopKeys.matches ? 0 : -1;
    tailText.title=desktopKeys.matches?'点击使用物理键盘，Shift+Esc 退出':'';
    if(!desktopKeys.matches && document.activeElement===tailText)tailText.blur();
  }
  desktopKeys.addEventListener('change',syncTailKeyboard);
  syncTailKeyboard();
  const tailNamedKeys={ArrowUp:'Up',ArrowDown:'Down',ArrowLeft:'Left',ArrowRight:'Right',
    Enter:'Enter',Escape:'Escape',Tab:'Tab',' ':'Space',Backspace:'BSpace',Delete:'DC',
    Home:'Home',End:'End',PageUp:'PPage',PageDown:'NPage'};
  tailText.addEventListener('keydown',event=>{
    if(!desktopKeys.matches || document.activeElement!==tailText || document.hidden ||
        !tailLoop || tailNav.disabled || event.isComposing || event.metaKey || event.altKey)return;
    if(event.shiftKey && event.key==='Escape'){
      event.preventDefault();
      $('live-tail-toggle').focus({preventScroll:true});
      return;
    }
    let key=tailNamedKeys[event.key], text='';
    if(event.ctrlKey){
      const letter=event.key.toLowerCase();
      if(event.shiftKey || !['c','d','q','u'].includes(letter) || (letter==='c' && !window.getSelection().isCollapsed))return;
      key='C-'+letter;
    }else if(event.shiftKey && event.key==='ArrowLeft')key='S-Left';
    else if(event.shiftKey && event.key==='Tab')key='BTab';
    else if(!key && /^[A-Za-z0-9]$/.test(event.key))key=event.key;
    else if(!key && [...event.key].length===1)text=event.key;
    if(!key && !text)return;
    event.preventDefault();
    event.stopPropagation();
    if(event.repeat && (tailLoop.keys.length || key==='Enter' || key==='Escape' || event.ctrlKey))return;
    queueTailInput(key,text,true);
  });
  tailText.addEventListener('blur',()=>{
    if(tailLoop)tailLoop.keys=tailLoop.keys.filter(entry=>!entry.physical);
  });
  tailNav.onclick=event=>{
    const button=event.target.closest('button[data-key]');
    if(button && !tailNav.hidden)queueTailInput(button.dataset.key);
  };
  async function queueTailInput(key,text='',physical=false){
    const loop=tailLoop;
    if(!loop || tailNav.disabled || loop.pane!==state.selected)return;
    loop.keys.push({key,text,physical});
    if(loop.sending)return;
    loop.sending=true;
    try{
      while(loop.keys.length && tailLoop===loop && loop.pane===state.selected && !tailNav.disabled){
        const entry=loop.keys.shift();
        await api('/api/panes/'+encodeURIComponent(loop.pane)+(entry.text?'/input':'/key'),{
          method:'POST',headers:{'Content-Type':'application/json'},signal:loop.controller.signal,
          body:JSON.stringify(entry.text?{text:entry.text,submit:false}:{key:entry.key})
        });
      }
    }catch(error){
      if(tailLoop===loop)toast(error.message);
    }finally{
      loop.keys.length=0;
      loop.sending=false;
      if(tailLoop===loop)loop.refresh();
    }
  };
  function cancelTailRead(){
    if(!tailLoop)return;
    window.TmuxPrompt?.observeCodexScreen(tailLoop.pane, null);
    clearTimeout(tailLoop.timer);
    tailLoop.controller.abort();
    tailLoop=null;
    $('codex-followup-key').hidden=true;
    expandTailKeys(false);
    tailNav.disabled=true;
  }
  function showApprovalHint(found){
    const button=$('inspect-interaction');
    const label=found?'查看命令审批':'查看交互';
    if(button.textContent!==label)button.textContent=label;
  }
  function stopLiveTail(){
    showApprovalHint(false);
    cancelTailRead();
    const inspect=$('inspect-interaction'),bar=$('interaction-placement').closest('.cf-bar');
    if(inspect.parentNode!==bar)bar.prepend(inspect);
    $('live-tail').hidden=true;
    $('live-tail-text').textContent='';
  }
  function syncLiveTail(){
    const id=state.selected;
    const box=$('live-tail'),pre=$('live-tail-text'),toggle=$('live-tail-toggle');
    const available=id&&!harnessPane(id)&&state.mode==='chat'&&$('transcript').classList.contains('active')
      &&state.panes.find(p=>p.id===id)?.capabilities?.terminal!==false;
    if(!available){stopLiveTail();return;}
    const revision=$('native-form').dataset.open;
    const expanded=collapsedTailPane!==id && (!revision || expandedForm===revision);
    if(box.hidden)box.hidden=false;
    const head=$('live-tail-head'),inspect=$('inspect-interaction');
    if(inspect.parentNode!==head)head.append(inspect);
    if(toggle.getAttribute('aria-expanded')!==String(expanded))toggle.setAttribute('aria-expanded',String(expanded));
    $('live-tail-surface').hidden=!expanded;
    if(!expanded||document.hidden){
      showApprovalHint(false);
      cancelTailRead();
      if(!expanded&&pre.textContent)pre.textContent='';
      return;
    }
    if(tailLoop?.pane===id)return;
    cancelTailRead();
    const loop={pane:id,controller:new AbortController(),timer:null,digest:null,keys:[]};
    tailLoop=loop;
    expandTailKeys(false);
    tailNav.disabled=true;
    pre.textContent='正在读取…';
    loop.refresh=()=>{
      clearTimeout(loop.timer);
      if(loop.reading)loop.again=true;
      else tick();
    };
    async function tick(){
      let delay=1500;
      const positionGeneration=window.TmuxTerminalSelection?.generation();
      loop.reading=true;
      try{
        const data=await api('/api/panes/'+encodeURIComponent(id)+'/tail?lines=12&color=1',{signal:loop.controller.signal});
        if(tailLoop!==loop)return;
        tailNav.disabled=false;
        const followup=data.codex_tool_permission || data.codex_followup || (!data.codex_verified_approval && data.codex_screen_notice) || null;
        const followupChanged=loop.followup?.revision!==followup?.revision || loop.followup===undefined;
        loop.followup=followup;
        if(followupChanged){
          $('codex-followup-key').hidden=followup?.source!=='codex_followup';
          syncNativeForm(true);
        }
        const approval=data.codex_command_approval===true;
        if(loop.commandApproval!==approval){
          loop.commandApproval=approval;
          syncProgress();
        }
        showApprovalHint(approval);
        const notice=data.codex_position_approval || data.codex_verified_approval || data.codex_screen_notice || data.cursor_menu_notice;
        const cacheWait=notice?.blocking_reason==='kimi_cache_expiry';
        if(loop.cacheWait!==cacheWait){loop.cacheWait=cacheWait;syncProgress();}
        if(positionGeneration===window.TmuxTerminalSelection?.generation())
          window.TmuxPrompt?.observeCodexScreen(id, data.codex_screen_revision || '', notice, data.codex_hook_checked===true, data.codex_hook_unavailable===true && !data.codex_position_approval);
        const noticeRevision=notice?.revision || '';
        if((loop.noticeRevision || '')!==noticeRevision)window.TmuxNeedsYouInbox?.noticeChanged();
        loop.noticeRevision=noticeRevision;
        if(loop.digest!==data.digest){
          loop.digest=data.digest;
          const styled=data.ansi;
          if(styled && !/[\x00-\x08\x0b-\x1f\x7f-\x9f]/.test(styled.replace(/\x1b\[[0-9;]*m/g,''))){
            pre.innerHTML=tailAnsi.ansi_to_html('\x1b[0m'+styled+'\x1b[0m');
          }else{
            pre.textContent=data.text||'当前屏幕没有文字';
          }
          if(state.stick)scroll.scrollTop=scroll.scrollHeight;
        }else if(!state.waiting&&state.paneState?.get(id)!=='busy'){
          delay=5000;
        }
      }catch(error){
        if(tailLoop!==loop)return;
        if(loop.commandApproval!==undefined || loop.cacheWait!==undefined){
          delete loop.cacheWait;
          delete loop.commandApproval;
          syncProgress();
        }
        loop.followup=null;
        $('codex-followup-key').hidden=true;
        if(positionGeneration===window.TmuxTerminalSelection?.generation())
          window.TmuxPrompt?.observeCodexScreen(id, '', null, false, true);
        window.TmuxPrompt?.showStatus(currentInteraction());
        showApprovalHint(false);
        tailNav.disabled=true;
        loop.keys.length=0;
        pre.textContent='暂时无法读取终端，稍后重试';
        loop.digest=null;
        delay=5000;
      }
      loop.reading=false;
      if(tailLoop===loop)loop.timer=setTimeout(tick,loop.again?0:delay);
      loop.again=false;
    }
    tick();
  }
  $('native-form').addEventListener('native-form-change',()=>{
    const card=$('native-form'), follow=state.stick;
    expandedForm='';
    syncLiveTail();
    window.TmuxPrompt?.showStatus(currentInteraction());
    if(card.dataset.open && follow)card.scrollIntoView({block:'start'});
  });
  function openInlineTerminal(){
    if(!state.selected || state.mode!=='chat')return;
    collapsedTailPane=null;
    expandedForm=$('native-form').dataset.open || '';
    syncLiveTail();
    if(tailLoop?.pane!==state.selected)return;
    expandTailKeys(true);
    const focusTarget=desktopKeys.matches?tailText:keyboardToggle;
    focusTarget.focus({preventScroll:true});
    keyboardToggle.scrollIntoView({block:'nearest',inline:'nearest'});
  }
  $('native-open-terminal').onclick=openInlineTerminal;
  $('position-terminal').onclick=openInlineTerminal;
  $('terminal-position').addEventListener('position-refresh',()=>tailLoop?.refresh());
  $('live-tail-toggle').onclick=()=>{
    const open=$('live-tail-toggle').getAttribute('aria-expanded')==='true';
    collapsedTailPane=open?state.selected:null;
    expandedForm=open?'':$('native-form').dataset.open || '';
    syncLiveTail();
  };
  function scheduleTranscriptPoll(id,delay){
    if(!id||state.selected!==id||state.mode!=='chat')return;
    if(!$('transcript').classList.contains('active'))return;
    if(document.hidden)return;                       // resumed by visibilitychange
    clearTimeout(state.transcriptTimer);              // 手动刷新和定时刷新只留一个循环
    state.transcriptTimer=setTimeout(()=>refreshTranscript(id),delay);
  }
  document.addEventListener('visibilitychange',()=>{
    if (document.hidden) {
      closeHarnessStream();
      clearTimeout(state.transcriptTimer);
      if (transcriptRead?.kind === 'poll') cancelTranscriptRead();
    }
    syncNativeForm(true);
    syncLiveTail();
    if(!document.hidden&&state.selected&&state.mode==='chat'&&$('transcript').classList.contains('active')){
      refreshTranscript(state.selected);
    }
  });
  window.addEventListener('focus',()=>{
    if(!document.hidden&&state.selected&&state.mode==='chat'&&$('transcript').classList.contains('active')){
      refreshTranscript(state.selected);
    }
  });
  // Agent CLIs draw a full-screen TUI. Falling back to the raw screen stream for
  // them rebuilds ~550 lines / 7000 nodes twice a second and locks up Chrome, so an
  // empty or unreadable transcript gets a notice plus a retry instead. Shell panes
  // keep the old behaviour (their screen *is* the content).
  const AGENT_COMMAND=/^(claude|codex|kimi|python|hermes|gemini|opencode)/i;
  function isAgentPane(id){const pane=state.panes.find(item=>item.id===id);return !!(pane&&!harnessPane(id)&&(pane.provider||AGENT_COMMAND.test(String(pane.command||''))));}
  function launchingAgent(id){
    return launchingPane?.id===id && Date.now()<launchingPane.until?launchingPane.agent:'';
  }
  let connectingSelection=null;
  const transcriptNotice=$('transcript-notice');
  $('empty-screen').onclick=()=>setMode('terminal');
  $('empty-ask')?.addEventListener('click',()=>input.focus());
  const startMessages=new Set(['Codex transcript not found','could not determine Claude session id',
    'Hermes session not found','could not determine Kimi session id','structured transcript is not supported for this pane']);
  function emptyTranscript(id,error){
    if(error.status && error.status!==409)return false;
    if(error.message===EMPTY_SESSION)return true;
    return !!launchingAgent(id) && (startMessages.has(error.message) ||
      (error.status===409 && error.message==='HTTP 409'));
  }
  function showTranscriptNotice(id,error=''){
    hideLoadCard();
    const pane=state.panes.find(item=>item.id===id);
    const agent=pane?.provider || launchingAgent(id) || pane?.command;
    const label=({codex:'Codex',claude:'Claude Code',hermes:'Hermes',kimi:'Kimi',agy:'Antigravity'})[agent] || agent;
    const title=error?'暂时无法读取对话':label?'新的 '+label+' 对话':'新对话';
    const detail=error || '这是一个新会话。在下方提问，或告诉我你想完成什么。';
    if($('empty-ask'))$('empty-ask').hidden=!!error||input.disabled||input.readOnly;
    if(!error)clearReadRecovery();
    const heading=$('transcript-notice-title'),description=$('transcript-notice-detail');
    if(heading.textContent!==title)heading.textContent=title;
    if(description.textContent!==detail)description.textContent=detail;
    transcriptNotice.dataset.pane=id;
    transcriptNotice.hidden=!error && $('transcript-messages').childElementCount>0;
    $('transcript').classList.add('active');
    $('status-dot').className='status-dot';
    $('status-text').textContent=error?'读取失败 · 将自动重试':'等待消息';
  }
  function retryTranscript(id,delay=4000,cached=null){
    clearTimeout(state.transcriptTimer);
    state.transcriptTimer=setTimeout(()=>{
      if(state.selected===id&&state.mode==='chat'&&!document.hidden)connectTranscript(id,false,cached);
    },delay);
  }

  async function connectTranscript(id,allowFallback=false,cached=null){const view=relayView,selection=paneSelection;
    if(harnessPane(id))return followHarness(id);
    const senderParam=view?.side==='sent'?'&sent_relay='+encodeURIComponent(view.id):'';
    const validate=cached?'&sig='+encodeURIComponent(cached.sig)+'&cached_session='+encodeURIComponent(cached.session):'';
    if(connectingSelection===selection)return;
    const read = beginTranscriptRead(selection,'connect');
    connectingSelection=selection;
    const retrying=transcriptNotice.dataset.pane===id;
    if(!retrying){
      if(!cachedTranscript(id))showLoadCard(id);
      $('status-dot').className='status-dot live';$('status-text').textContent='正在读取对话…';
    }
    $('message-shell').hidden=true;$('transcript').classList.add('active');
    try{const d=await apiProgress(`/api/panes/${encodeURIComponent(id)}/transcript?limit=${TRANSCRIPT_PAGE}&windowed=1${senderParam}${validate}`,info=>{if(!retrying && read===transcriptRead)updateLoadCard(info);},read.controller.signal);if(read!==transcriptRead||selection!==paneSelection||view!==relayView||state.selected!==id||state.mode!=='chat')return;
      if (d.error && !d.messages?.length && !d.unchanged) throw new Error(d.error);
      clearReadRecovery();
      syncQuestionNotice(id,d);
      state.waiting=!!d.waiting;state.waitingSince=d.waiting_since||null;
      if(cached && d.unchanged){
        cached.at=Date.now();
        syncProgress();
        scheduleTranscriptPoll(id,transcriptPollDelay());
        return;
      }
      let position=null;
      if(cached && view){
        // A changed ledger or session must establish the anchor against fresh rows.
        const target=document.activeElement,viewport=scroll.getBoundingClientRect();
        const rect=target?.classList.contains('relay-location') && target.getBoundingClientRect();
        const atAnchor=rect && rect.bottom>viewport.top && rect.top<viewport.bottom;
        if(!atAnchor && d.session_id===cached.session)position=firstVisibleMessage();
        cached.relay=null;
        Object.assign(view,{history:null,sender:null,call:null,previous:null,following:null,offset:0,pending:atAnchor});
        if(d.session_id!==cached.session)view.pending=true;
      }
      acceptTail(d);
      state.hasMore=!!d.has_more;syncEarlierBar();
      if(!d.messages||!d.messages.length){
        state.transcriptSession=d.session_id;
        if(view?.side==='sent' && view.pending)readRelayHistory(view);
        if(isAgentPane(id)||launchingAgent(id)||retrying){showError('');showTranscriptNotice(id,d.error||'');retryTranscript(id);return;}
        $('transcript').classList.remove('active');if(allowFallback){showError('');connect(id);}else showError('该会话还没有消息');return;}
      showError('');state.transcriptMtime=d.mtime;state.transcriptSig=d.signature||transcriptSignature(d);rememberTranscript(id,d);
      if(d.model){modelState.current=d.model;$('model-current').textContent=modelLabel();}
      if(d.provider&&/^(codex|claude|hermes|kimi|agy)$/.test(d.provider))$('model-pick-wrap').hidden=false;
      state.transcriptProvider=d.provider||'';
      state.transcriptSession=d.session_id;
      const placement=d.relay_sender;
      if(view?.side==='sent' && placement?.call?.id===view.id && placement.call.parent===id){
        setRelaySender(view,placement.call,d.messages[placement.index-1],d.messages[placement.index]);
        rememberRelayAnchor(view);
      }
      renderTranscriptNow(d.messages);syncProgress();
      if(position)restoreAnchor(position);
      if(view?.pending)readRelayHistory(view);
      if(!view && !cached){
        const entry=cachedTranscript(id);
        requestAnimationFrame(()=>{
          if(relayView || state.selected!==id || paneSelection!==selection)return;
          scroll.scrollTop=entry?.scrollTop??scroll.scrollHeight;
          state.stick=entry?.stick!==false;
        });
      }
      state.transcriptTimer=setTimeout(()=>refreshTranscript(id),1000);
    }catch(e){
      if(read!==transcriptRead||selection!==paneSelection||view!==relayView||state.selected!==id||state.mode!=='chat')return;
      if(emptyTranscript(id,e) && (cached||state.transcripts.has(id))){dropStaleTranscript(id);cached=null;}
      if(cached){retryTranscript(id,planReadRecovery(e.message),cached);return;}
      if(isAgentPane(id)||launchingAgent(id)||retrying){
        const waiting=emptyTranscript(id,e);
        showError('');showTranscriptNotice(id,waiting?'':e.message);
        retryTranscript(id,waiting?5000:planReadRecovery(e.message,false));return;
      }
      $('transcript').classList.remove('active');if(allowFallback){showError('');connect(id);}else showError(e.message);
    }finally{
      if (transcriptRead === read) {
        transcriptRead = null;
        connectingSelection=null;
        if(state.selected===id)syncLiveTail();
      }
    }}
  // A log pane changes several times a second. Rebuilding its DOM on every frame
  // (and re-fitting the font) is what used to lock up Chrome, so paint at most
  // every CAPTURE_PAINT_MS, keep only the tail, and only re-fit on width change.
  const CAPTURE_PAINT_MS=500, CAPTURE_MAX_LINES=600;
  // A 60KB screen is already ~7000 nodes after ansi_to_html: keep the tail under
  // both a line and a byte cap so one pathological frame cannot freeze the tab.
  const CAPTURE_MAX_BYTES=160000;
  function trimCapture(content){
    let text=String(content);
    const lines=text.split('\n');
    if(lines.length>CAPTURE_MAX_LINES){text='… 只显示最近 '+CAPTURE_MAX_LINES+' 行 …\n'+lines.slice(-CAPTURE_MAX_LINES).join('\n');}
    if(text.length>CAPTURE_MAX_BYTES){
      const tail=text.slice(-CAPTURE_MAX_BYTES);
      const cut=tail.indexOf('\n');
      text='… 输出过长，已跳过前面 '+text.length+' 字节 …\n'+(cut>=0?tail.slice(cut+1):tail);
    }
    return text;
  }
  let shellChat, passwordLock=null;
  function lockShellPassword(lock){
    if(lock && !passwordLock){
      passwordLock={readOnly:input.readOnly,placeholder:input.placeholder};
      input.readOnly=true;
      input.placeholder='密码请在终端输入';
    }else if(!lock && passwordLock){
      Object.assign(input,passwordLock);
      passwordLock=null;
    }
  }
  function renderRawCapture(text){
    // ANSI spans and per-cell table markup can otherwise exceed the chat DOM budget.
    let cells=0,escapes=0;
    for(const line of text.split('\n')){
      if(/[┌┬┐├┼┤└┴┘│─]/u.test(line))cells+=line.length+1;
      escapes+=line.split('\x1b').length-1;
      if(cells+escapes*2>4800){term.textContent=stripAnsi(text);return;}
    }
    term.innerHTML=renderCapture(text);
  }
  function queueCapture(frame){state.capturePending=frame;if(state.captureTimer)return;
    const wait=Math.max(0,CAPTURE_PAINT_MS-(performance.now()-(state.capturePainted||0)));
    state.captureTimer=setTimeout(paintCapture,wait);}
  function paintCapture(){state.captureTimer=null;const frame=state.capturePending;state.capturePending=null;
    if(frame?.content==null||state.mode!=='chat'||document.hidden)return;
    const {content,cursor}=frame;
    const follow=state.stick&&atBottom(),oldTop=scroll.scrollTop,oldHeight=scroll.scrollHeight;
    state.capturePainted=performance.now();
    const pane=state.panes.find(p=>p.id===state.selected);
    const text=trimCapture(content);
    shellChat ||= window.TmuxShellChat.create(term,renderRawCapture,fitCapture,(observed,answer)=>{
      if(!capturePane||state.selected!==capturePane||state.mode!=='chat'||document.hidden||
          state.ws?.readyState!==WebSocket.OPEN||state.capturePending||passwordLock)
        throw Object.assign(new Error(),{status:409});
      return api('/api/panes/'+encodeURIComponent(capturePane)+'/shell-answer',{
        method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({observed,answer})});
    });
    const plain=stripAnsi(text);
    const changed=shellChat.paint(pane?.command,text,plain,cursor);
    if(changed||!state.screenStatus){
      const hint=cursor?.sensitive?'password':window.TmuxShellChat.interaction(plain)||cursor?.question?.kind||shellChat.inputState;
      lockShellPassword(hint==='password');
      const label={text:'等待输入',ready:'Shell 等待输入',draft:'命令编辑中',password:'等待密码 · 请在终端输入',confirm:'可能在等待确认 · Y/N',continue:'可能在等待按键'}[hint];
      setScreenStatus(label||(state.screenStatus?'画面有更新':'已同步'));
      if(!label)state.screenTimer=setTimeout(()=>setScreenStatus('画面暂无变化'),4500);
    }
    hideLoadCard();
    showError('');
    if(follow){scroll.scrollTop=scroll.scrollHeight;state.stick=true;$('jump').style.display='none';}
    else{scroll.scrollTop=oldTop+(scroll.scrollHeight-oldHeight);state.stick=false;$('jump').style.display='block';}}
  function fitCapture(){if(term.parentElement?.hidden)return;const p=state.panes.find(x=>x.id===state.selected);if(!p||!term.parentElement)return;const available=term.parentElement.clientWidth-44,base=7.83,columns=Math.max(p.width||120,20),ideal=Math.floor(available/columns),size=Math.max(8,Math.min(13,ideal/base*13));if(state.captureFitWidth===available&&state.captureFitSize===size)return;state.captureFitWidth=available;state.captureFitSize=size;term.style.fontSize=size+'px';}
  let capturePane=null,captureRetry=null;
  function setScreenStatus(label){
    clearTimeout(state.screenTimer);
    state.screenStatus=label;
    if(!loadingActive()&&$('agent-progress-label').textContent!==label)$('agent-progress-label').textContent=label;
  }
  function stopCapture(pause=false){
    clearTimeout(state.screenTimer);
    state.screenStatus='';
    shellChat?.dismiss();
    if(!pause){lockShellPassword(false);capturePane=null;shellChat?.reset();}
    clearTimeout(captureRetry);captureRetry=null;
    clearTimeout(state.captureTimer);state.captureTimer=null;
    state.capturePending=null;state.capturePainted=0;
    const ws=state.ws;
    state.ws=null;
    if(ws)ws.close();
  }
  function connect(id){
    stopCapture();
    capturePane=id;
    $('transcript').classList.remove('active');
    $('message-shell').hidden=false;
    openCapture();
  }
  function openCapture(){
    const id=capturePane;
    if(!id||state.selected!==id||state.mode!=='chat'||document.hidden||state.ws)return;
    state.screenStatus='';
    showLoadCard(id);
    const proto=location.protocol==='https:'?'wss':'ws';
    const ws=new WebSocket(`${proto}://${location.host}/ws/panes/${encodeURIComponent(id)}`);
    state.ws=ws;
    const current=()=>state.ws===ws&&state.selected===id&&state.mode==='chat';
    ws.onopen=()=>{
      if(!current())return;
      showError('');$('status-dot').className='status-dot live';$('status-text').textContent='彩色文本实时显示';
    };
    ws.onmessage=e=>{
      if(!current())return;
      const d=JSON.parse(e.data);
      if(d.type==='capture')queueCapture(d);
    };
    ws.onclose=()=>{
      if(!current())return;
      shellChat?.dismiss();
      state.ws=null;setScreenStatus('重连中…');$('status-dot').className='status-dot';$('status-text').textContent='重连中…';
      captureRetry=setTimeout(openCapture,1500);
    };
    ws.onerror=()=>{if(current())showError('实时连接失败，正在重试');};
  }
  document.addEventListener('visibilitychange',()=>{
    if(!capturePane)return;
    if(document.hidden)stopCapture(true);
    else openCapture();
  });
  // xterm parses on the main thread; a firehose pane can outrun it. Batch writes
  // into one rAF and drop the oldest backlog instead of growing without bound.
  const TERM_BACKLOG_MAX=1_500_000, TERM_BACKLOG_KEEP=700_000;
  const termQueues=new WeakMap();
  function pushTerminal(xterm,chunk){let q=termQueues.get(xterm);
    if(!q){q={parts:[],bytes:0,scheduled:false,ready:false};termQueues.set(xterm,q);
      xterm.write('',()=>{q.ready=true;});}
    q.parts.push(chunk);q.bytes+=chunk.length;
    if(q.bytes>TERM_BACKLOG_MAX){let dropped=0;while(q.bytes>TERM_BACKLOG_KEEP&&q.parts.length>1){const part=q.parts.shift();q.bytes-=part.length;dropped+=part.length;}
      if(dropped)q.parts.unshift('\r\n\x1b[2m… 输出过快，已跳过 '+dropped+' 字节 …\x1b[0m\r\n');}
    if(q.scheduled)return;q.scheduled=true;
    requestAnimationFrame(()=>{q.scheduled=false;if(!q.parts.length)return;const text=q.parts.join('');q.parts=[];q.bytes=0;
      if(state.xterm!==xterm)return;try{xterm.write(text);}catch{}});}
  // The terminal library arrives on demand (see TERMINAL_BUNDLE_SOURCES): Chat never waits for it.
  let terminalLib=null;
  function loadTerminalLib(){
    if(window.Terminal&&window.FitAddon)return Promise.resolve();
    return terminalLib||=new Promise((done,failed)=>{
      const script=document.createElement('script');
      script.src=window.TMUX_TERMINAL_SRC;
      script.onload=()=>done();
      script.onerror=()=>{terminalLib=null;script.remove();failed(new Error('terminal library'));};
      document.head.append(script);
    });
  }
  // Fetch it quietly once the page has settled, so the first switch to the terminal is instant.
  window.addEventListener('load',()=>setTimeout(()=>loadTerminalLib().catch(()=>{}),2500));
  function connectTerminal(id,reuse){
    if(!(window.Terminal&&window.FitAddon)){
      $('status-text').textContent='正在载入终端…';
      loadTerminalLib().then(()=>{if(state.selected===id&&state.mode==='terminal'&&!state.termWs)connectTerminal(id,reuse);},
        ()=>{if(state.selected===id&&state.mode==='terminal')showError('终端组件加载失败，请检查网络后重试');});
      return;
    }
    // reuse keeps the canvas that is already on screen (pause → resume): the old screen stays visible
    // until the new attach actually starts sending, and only then is it cleared and redrawn — no black gap
    let xterm,fit,reused=false;
    if(reuse&&state.xterm&&state.fit){xterm=state.xterm;fit=state.fit;reused=true;try{fit.fit();}catch{}}
    else{
      xterm=new Terminal({cursorBlink:true,disableStdin:false,convertEol:false,scrollback:10000,fontSize:13,fontFamily:'ui-monospace,SFMono-Regular,Menlo,Monaco,Consolas,monospace',theme:{background:'#111111',foreground:'#e7e5df',cursor:'#faf9f5',selectionBackground:'#5a574f88'}});
      fit=new FitAddon.FitAddon();
      state.xterm=xterm;state.fit=fit;xterm.loadAddon(fit);
      xterm.options.fontSize=terminalFont();
      xterm.open($('terminal-host'));
      // the row above the key bar is the soft-keyboard target; xterm's textarea only serves hardware keys
      if(isMobile())xterm.textarea?.setAttribute('inputmode','none');
      try{fit.fit();}catch{}
      // bound once per terminal, routed to whichever socket is current: rebinding on every (re)connect
      // used to stack a second handler on a reused terminal and double every keystroke
      xterm.onData(data=>{const live=state.termWs;if(live&&live.readyState===WebSocket.OPEN)live.send(JSON.stringify({type:'input',data}));});
    }

    termSizeSent=`${xterm.cols}x${xterm.rows}`;
    const proto=location.protocol==='https:'?'wss':'ws',ws=new WebSocket(`${proto}://${location.host}/ws/terminal/${encodeURIComponent(id)}?cols=${xterm.cols}&rows=${xterm.rows}`);state.termWs=ws;ws.binaryType='arraybuffer';
    const resize=()=>{if(!state.fit||state.xterm!==xterm)return;fitTerminalNow();};
    // coalesce: a keyboard transition produces a frame-by-frame stream of size changes
    state.resizeObserver=new ResizeObserver(()=>{clearTimeout(state.termFitTimer);state.termFitTimer=setTimeout(()=>requestAnimationFrame(resize),90);});
    state.resizeObserver.observe($('terminal-host'));
    let fresh=reused;   // drop the frozen screen on the first frame of the new attach, not before
    ws.onopen=()=>{if(state.termWs!==ws)return;showError('');$('status-dot').className='status-dot live';$('status-text').textContent='终端已连接';flushTerminalPending();requestAnimationFrame(()=>requestAnimationFrame(resize));if(!isMobile())xterm.focus();scheduleTerminalFit();};
    ws.onmessage=e=>{if(state.termWs!==ws)return;hideLoadCard();
      const text=typeof e.data==='string'?e.data:new TextDecoder().decode(e.data);
      if(fresh){fresh=false;const q=termQueues.get(xterm);if(q){q.parts.length=0;q.bytes=0;}try{xterm.reset();}catch{}}
      pushTerminal(xterm,text);};
    ws.onclose=()=>{if(state.termWs!==ws || state.selected!==id)return;$('status-dot').className='status-dot';$('status-text').textContent='显示已断开';};
    ws.onerror=()=>{if(state.termWs===ws)showError('终端连接失败');};

  }
  // The terminal field is a keyboard proxy, not a local buffer: whatever appears in it is
  // sent immediately and the field is emptied again. That is the only model that survives
  // editing: a mirrored buffer cannot express "cursor moved left, typed a letter" and used
  // to re-send the whole line. Backspace on the empty field sends DEL, Enter sends CR, and
  // the Ctrl/Alt keys of the key bar apply to the next character typed (Ctrl then c = ^C).
  // Typing can start before the socket is open (mode switch, reconnect): hold the bytes
  // rather than dropping them, otherwise the first character of a command vanishes.
  function sendTerminalData(data){
    if(!data)return;
    if(state.termWs?.readyState!==WebSocket.OPEN){state.termPending=(state.termPending||'')+data;return;}
    state.termWs.send(JSON.stringify({type:'input',data}));
  }
  function flushTerminalPending(){
    const pending=state.termPending||'';state.termPending='';
    if(pending&&state.termWs?.readyState===WebSocket.OPEN)state.termWs.send(JSON.stringify({type:'input',data:pending}));
  }
  function withMods(text){
    let data=text;
    const ctrl=state.terminalMods.ctrl,alt=state.terminalMods.alt;
    if(ctrl&&text.length===1&&/[a-zA-Z]/.test(text))data=String.fromCharCode(text.toUpperCase().charCodeAt(0)&31);
    else if(ctrl&&text.length===1&&/[\[\\\]^_]/.test(text))data=String.fromCharCode(text.charCodeAt(0)&31);
    if(alt)data='\x1b'+data;
    if(ctrl||alt){state.terminalMods.ctrl=false;state.terminalMods.alt=false;updateTerminalMods();}
    return data;
  }
  // iOS puts a "form assistant" bar (up/down arrows + Done) above the keyboard for any focusable
  // *form control*, and it cannot be removed from a web page. A contenteditable element is not a
  // form control, so Safari leaves that bar out -- which is what Termius looks like. `?kb=input`
  // switches back to a real <input> if some iOS build misbehaves with contenteditable.
  function useEditableCapture(){
    const field=$('terminal-input');
    if(!field||field.isContentEditable)return;
    let forced=false;
    try{forced=localStorage.getItem('tmux-kb-input')==='1';}catch{}
    if(KB_MODE==='input'||forced)return;
    const editable=document.createElement('div');
    editable.id='terminal-input';
    editable.className='terminal-kb-input';
    editable.setAttribute('contenteditable','true');
    editable.setAttribute('inputmode','text');
    editable.setAttribute('enterkeyhint','send');
    editable.setAttribute('autocapitalize','off');
    editable.setAttribute('autocorrect','off');
    editable.setAttribute('spellcheck','false');
    editable.setAttribute('aria-hidden','true');
    field.replaceWith(editable);
  }
  // iOS attaches a native accessory bar to the web view whenever an editable element is focused;
  // it cannot be hidden from the page, so on iOS the keyboard is only summoned on purpose.
  // read once: choosing a pane rewrites the URL to '/', which would drop the flag
  const KB_MODE=new URLSearchParams(location.search).get('kb')||'';
  function keyboardOnTerminalTap(){
    const forced=KB_MODE;
    if(forced==='auto')return true;
    if(forced==='manual')return false;
    const ios=/iP(hone|ad|od)/.test(navigator.userAgent)
      ||(navigator.platform==='MacIntel'&&navigator.maxTouchPoints>1);
    return !ios;
  }
  function setupTerminalInput(){
    const field=$('terminal-input');
    if(!field)return;
    const editable=field.isContentEditable;
    const read=()=>editable?field.textContent:field.value;
    const clear=()=>{
      if(!editable){field.value='';return;}
      field.textContent='';
      // keep the caret at the end, otherwise iOS starts typing in front of old text
      const range=document.createRange();
      range.selectNodeContents(field);
      range.collapse(false);
      const selection=getSelection();
      if(selection){selection.removeAllRanges();selection.addRange(range);}
    };
    let composing=false;
    const flush=()=>{                       // send what the keyboard produced, then empty the box
      const value=read();
      if(!value)return;
      clear();
      sendTerminalData(withMods(value));
    };
    field.addEventListener('compositionstart',()=>{composing=true;});
    field.addEventListener('compositionend',()=>{composing=false;flush();});
    field.addEventListener('input',()=>{if(!composing)flush();});
    // a contenteditable does not fire `input` for a backspace on an empty element
    field.addEventListener('beforeinput',event=>{
      if(event.inputType!=='deleteContentBackward')return;
      if(read())return;
      event.preventDefault();
      sendTerminalData(withMods('\x7f'));
    });
    field.addEventListener('keydown',event=>{
      if(event.isComposing||composing)return;
      const meta=event.metaKey,ctrl=event.ctrlKey||state.terminalMods.ctrl,alt=event.altKey||state.terminalMods.alt;
      const named=terminalSequences[event.key];
      if(meta)return;                                   // leave Cmd/Ctrl shortcuts alone
      if(ctrl&&(event.key==='v'||event.key==='V'))return; // paste: the input event delivers it
      if(event.key==='Enter'){event.preventDefault();clear();sendTerminalData(withMods('\r'));return;}
      if(event.key==='Backspace'){if(!read()){event.preventDefault();sendTerminalData(withMods('\x7f'));}return;}
      if(named&&!ctrl&&!alt){event.preventDefault();sendTerminalData(withMods(named));return;}   // arrows, Tab, Esc, PgUp/PgDn, Home/End
      if((ctrl||alt)&&event.key.length===1){event.preventDefault();sendTerminalData(withMods(event.key));return;}
    });
    field.addEventListener('focus',()=>setComposing(true));
    field.addEventListener('blur',()=>setTimeout(()=>setComposing(keyboardWanted()),120));
    // Tapping the terminal brings up the keyboard -- except on iOS, where the system keyboard drags
    // along a native "↑ ↓ Done" accessory bar that no web page can remove (WKFormAccessoryView).
    // There the keyboard is opt-in: tap the keyboard key in the bar when you want to type.
    // xterm stops propagation on its own element, so listen in the capture phase
    $('terminal-host')?.addEventListener('pointerdown',event=>{
      if(!isMobile())return;
      if(window.getSelection&&String(window.getSelection()))return;   // selecting text, don't fight it
      if(event.target.closest?.('#terminal-jump'))return;
      if(!keyboardOnTerminalTap()){
        if(kbCustom())toggleTypePad(true);
        else field.focus({preventScroll:true});
        return;
      }
      field.focus({preventScroll:true});
    },true);
    // some engines deliver the touch before any pointer event; keep both paths
    $('terminal-host')?.addEventListener('touchstart',event=>{
      if(!isMobile()||event.touches.length!==1)return;
      if(window.getSelection&&String(window.getSelection()))return;
      if(!keyboardOnTerminalTap()){
        if(kbCustom())toggleTypePad(true);
        else field.focus({preventScroll:true});
        return;
      }
      field.focus({preventScroll:true});
    },{capture:true,passive:true});
  }
  const terminalSequences={Escape:'\x1b',Tab:'\t',BackTab:'\x1b[Z',Enter:'\r',ArrowUp:'\x1b[A',ArrowDown:'\x1b[B',ArrowRight:'\x1b[C',ArrowLeft:'\x1b[D',PageUp:'\x1b[5~',PageDown:'\x1b[6~',Home:'\x1b[H',End:'\x1b[F',Delete:'\x1b[3~'};
  // the browser sends 'Backspace' for both; DEL and BS are different keys to a terminal
  function updateTerminalMods(){document.querySelectorAll('[data-mod]').forEach(button=>button.classList.toggle('active',!!state.terminalMods[button.dataset.mod]));}
  function sendTerminalKey(key){if(state.mode!=='terminal'||state.termWs?.readyState!==WebSocket.OPEN)return;let data=terminalSequences[key]||key;if(state.terminalMods.ctrl&&key.length===1)data=String.fromCharCode(key.toUpperCase().charCodeAt(0)&31);if(state.terminalMods.alt)data='\x1b'+data;state.termWs.send(JSON.stringify({type:'input',data}));state.terminalMods.ctrl=false;state.terminalMods.alt=false;updateTerminalMods();}
  // ---- our own keyboard: the system one brings iOS' "up/down/Done" bar along, this does not.
  const KEY_LAYOUTS={
    lower:[['q','w','e','r','t','y','u','i','o','p'],
           ['a','s','d','f','g','h','j','k','l'],
           ['z','x','c','v','b','n','m']],
    upper:[['Q','W','E','R','T','Y','U','I','O','P'],
           ['A','S','D','F','G','H','J','K','L'],
           ['Z','X','C','V','B','N','M']],
    symbols:[['1','2','3','4','5','6','7','8','9','0'],
             ['-','/',':',';','(',')','$','&','@','%'],
             ['.',',','?','!','#','*','+','=','_','~']]
  };
  function kbCustom(){
    const forced=KB_MODE;
    if(forced==='custom')return true;
    if(forced==='system')return false;
    try{
      const saved=localStorage.getItem('tmux-kb-custom');
      if(saved==='1')return true;
      if(saved==='0')return false;
    }catch{}
    const ios=/iP(hone|ad|od)/.test(navigator.userAgent)
      ||(navigator.platform==='MacIntel'&&navigator.maxTouchPoints>1);
    return ios;
  }
  function renderTypePad(){
    const pad=$('terminal-type');
    if(!pad)return;
    const layout=state.kbSymbols?'symbols':(state.kbShift?'upper':'lower');
    const rows=KEY_LAYOUTS[layout];
    let html='';
    rows.forEach((row,index)=>{
      html+='<div class="tk-row">';
      if(index===2)html+='<button class="terminal-key action wide" type="button" data-type-key="shift">shift</button>';
      for(const character of row){
        const escaped=character.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
        html+=`<button class="terminal-key" type="button" data-type-char="${escaped}">${escaped}</button>`;
      }
      if(index===0)html+='<button class="terminal-key action" type="button" data-type-key="back" aria-label="退格">⌫</button>';
      if(index===1)html+='<button class="terminal-key action" type="button" data-type-key="space" aria-label="空格">␣</button><button class="terminal-key action" type="button" data-type-key="next" aria-label="下一组按键"><svg class="ico" aria-hidden="true"><use href="#i-chevron-left"/></svg></button>';
      if(index===2)html+='<button class="terminal-key action wide" type="button" data-type-key="back">del</button>';
      html+='</div>';
    });
    html+='<div class="tk-row"><button class="terminal-key action" type="button" data-type-key="previous" aria-label="上一组按键"><svg class="ico" aria-hidden="true"><use href="#i-chevron-left"/></svg></button>'
      + `<button class="terminal-key action" type="button" data-type-key="digits">${state.kbSymbols?'abc':'123'}</button>`
      + '<button class="terminal-key action" type="button" data-mod="ctrl">ctrl</button>'
      + '<button class="terminal-key action" type="button" data-mod="alt">alt</button>'
      + '<button class="terminal-key grow" type="button" data-type-key="space">空格</button>'
      + '<button class="terminal-key action" type="button" data-type-key="enter">ret</button>'
      + '<button class="terminal-key action wide" type="button" data-type-key="system">系统键盘</button>'
      + '</div>';
    pad.innerHTML=html;
    updateTerminalMods();
  }
  function typePadSend(text){
    if(!text)return;
    sendTerminalData(withMods(text));
  }
  function toggleTypePad(open){
    const keys=$('terminal-keys');
    if(!keys)return;
    const wanted=open===undefined?!keys.classList.contains('type-open'):!!open;
    keys.classList.toggle('type-open',wanted);
    keys.classList.remove('ext-open');
    $('terminal-more').setAttribute('aria-pressed','false');
    $('terminal-kb').setAttribute('aria-pressed',String(wanted));
    if(wanted){
      $('terminal-input')?.blur();                     // never both keyboards at once
      renderTypePad();
      $('terminal-type').scrollLeft=0;
    }
    scheduleTerminalFit();
  }
  function setupTypePad(){
    const pad=$('terminal-type');
    if(!pad)return;
    let repeatTimer=null,repeatDelay=null;
    const stopRepeat=()=>{clearTimeout(repeatDelay);clearInterval(repeatTimer);repeatDelay=null;repeatTimer=null;};
    let repeated=false;
    pad.addEventListener('pointerdown',event=>{
      stopRepeat();
      repeated=false;
      if(!event.target.closest('[data-type-key="back"]'))return;
      repeatDelay=setTimeout(()=>{
        repeated=true;
        typePadSend('\x7f');
        repeatTimer=setInterval(()=>typePadSend('\x7f'),70);
      },380);
    });
    pad.addEventListener('click',event=>{
      const key=event.target.closest('[data-type-key],[data-type-char]');
      if(!key)return;
      event.preventDefault();
      const character=key.dataset.typeChar;
      if(character!==undefined){
        typePadSend(character);
        if(state.kbShift&&!state.kbSymbols){state.kbShift=false;renderTypePad();}
        return;
      }
      switch(key.dataset.typeKey){
        case 'shift':state.kbSymbols=false;state.kbShift=!state.kbShift;renderTypePad();pad.scrollLeft=0;break;
        case 'digits':state.kbSymbols=!state.kbSymbols;state.kbShift=false;renderTypePad();pad.scrollLeft=0;break;
        case 'space':typePadSend(' ');break;
        case 'enter':typePadSend('\r');break;
        case 'back':if(!repeated || event.detail===0)typePadSend('\x7f');break;
        case 'next':pad.scrollLeft=pad.scrollWidth;pad.querySelector('[data-type-key="previous"]').focus({preventScroll:true});break;
        case 'previous':pad.scrollLeft=0;pad.querySelector('[data-type-key="next"]').focus({preventScroll:true});break;
        case 'system':
          try{localStorage.setItem('tmux-kb-custom','0');}catch{}
          toggleTypePad(false);
          $('terminal-input')?.focus({preventScroll:true});
          break;
      }
    });
    pad.addEventListener('pointerup',stopRepeat);
    pad.addEventListener('pointercancel',stopRepeat);
    pad.addEventListener('pointerleave',stopRepeat);
  }
  function setupTerminalKeyboardButton(){
    const button=$('terminal-kb'),field=$('terminal-input');
    if(!button||!field)return;
    const sync=()=>button.setAttribute('aria-pressed',String(document.activeElement===field || $('terminal-keys').classList.contains('type-open')));
    button.addEventListener('click',()=>{
      if(kbCustom()){
        toggleTypePad();
        setTimeout(sync,60);
        return;
      }
      if(document.activeElement===field)field.blur();
      else field.focus({preventScroll:true});
      setTimeout(sync,60);
    });
    field.addEventListener('focus',sync);
    field.addEventListener('blur',()=>setTimeout(sync,60));
  }
  async function pasteIntoTerminal(){
    try{
      const text=await navigator.clipboard.readText();
      if(text)sendTerminalData(text.replace(/\r?\n/g,'\r'));
    }catch{showError('浏览器不允许直接读剪贴板，请长按粘贴');}
  }
  function setupTerminalControls(){
    const keys=$('terminal-keys');
    // Keep the input focus on taps. Dispatch only the completed click so a swipe cannot type.
    keys.addEventListener('pointerdown',e=>{if(e.target.closest('.terminal-key'))e.preventDefault();});
    keys.addEventListener('click',e=>{
      const button=e.target.closest('.terminal-key');
      if(!button)return;
      e.preventDefault();
      if(button.dataset.keyGroup){
        for(const tab of keys.querySelectorAll('[data-key-group]')){
          const selected=tab===button;
          tab.setAttribute('aria-pressed',String(selected));
          $(tab.getAttribute('aria-controls')).hidden=!selected;
        }
        $('terminal-ext').scrollLeft=0;
        return;
      }
      if(button.dataset.mod){
        const mod=button.dataset.mod;state.terminalMods[mod]=!state.terminalMods[mod];updateTerminalMods();
      }else if(button.dataset.text){
        sendTerminalData(withMods(button.dataset.text));
      }else if(button.dataset.ctrlKey){
        sendTerminalData(String.fromCharCode(button.dataset.ctrlKey.toUpperCase().charCodeAt(0)&31));
      }else if(button.dataset.key){
        sendTerminalKey(button.dataset.key);
      }else if(button.dataset.paste){
        // 扩展键盘里的 paste 按钮（原来只有被删掉的那份重复处理器认它）
        pasteIntoTerminal();
      }
    });
    $('terminal-paste')?.addEventListener('click',pasteIntoTerminal);
    $('terminal-more')?.addEventListener('click',()=>{
      const keys=$('terminal-keys');
      if(keys.classList.contains('type-open'))toggleTypePad(false);
      const open=keys.classList.toggle('ext-open');
      $('terminal-more').setAttribute('aria-pressed',String(open));
      // the extended pad replaces the soft keyboard (that is how it fits): hide the keyboard first
      if(open)$('terminal-input')?.blur();
      else if(!kbCustom())$('terminal-input')?.focus({preventScroll:true});
      scheduleTerminalFit();
    });
    // 这里以前还有一份 #terminal-ext 的 pointerdown 处理器 —— 而 #terminal-ext 就在
    // #terminal-keys 里面，同一个按键会先命中它、再冒泡到上面那个委托处理器，
    // 一次点击发两遍（↑ 每次都跳两行）。ext 的按键本来就由上面那个处理器覆盖（含 paste 的单独 click），
    // 所以整块删掉，只留一处出口。
    setupTerminalKeyboardButton();
    setupTypePad();
    setupTerminalZoom();
    setupTerminalJump();
  }
  // 这里原来还有一段"按住 280ms 后滑动换方向键"的 pad 逻辑，指向 #terminal-pad ——
  // 那个元素在 index.html 里根本不存在，那段代码永远 return，是死代码。已删。
  // ---- pinch to zoom the terminal font (the column count follows), remembered per browser
  function terminalFont(){const saved=Number(localStorage.getItem('tmux-term-font'));return saved>=9&&saved<=22?saved:13;}
  function setTerminalFont(size){
    const clamped=Math.max(9,Math.min(22,Math.round(size)));
    if(!state.xterm||state.xterm.options.fontSize===clamped)return;
    state.xterm.options.fontSize=clamped;
    localStorage.setItem('tmux-term-font',String(clamped));
    try{state.fit?.fit();}catch{}
    notifyTermSize();
  }
  function setupTerminalZoom(){
    const host=$('terminal-host');
    if(!host)return;
    let startDistance=0,startFont=13;
    const distance=touches=>Math.hypot(touches[0].clientX-touches[1].clientX,touches[0].clientY-touches[1].clientY);
    host.addEventListener('touchstart',event=>{
      if(event.touches.length!==2)return;
      startDistance=distance(event.touches);
      startFont=state.xterm?state.xterm.options.fontSize||13:13;
    },{passive:true});
    host.addEventListener('touchmove',event=>{
      if(event.touches.length!==2||!startDistance)return;
      const ratio=distance(event.touches)/startDistance;      // always measured from the pinch start
      if(Math.abs(ratio-1)<0.05)return;
      setTerminalFont(startFont*ratio);
    },{passive:true});
    host.addEventListener('touchend',()=>{startDistance=0;},{passive:true});
  }
  function setupTerminalJump(){
    const button=$('terminal-jump');
    if(!button)return;
    const sync=()=>{
      if(state.mode!=='terminal'||!state.xterm)return;
      const viewport=state.xterm.element?.querySelector('.xterm-viewport');
      if(!viewport)return;
      const away=viewport.scrollHeight-viewport.scrollTop-viewport.clientHeight>40;
      button.hidden=!away;
    };
    button.addEventListener('click',()=>{
      try{state.xterm?.scrollToBottom();state.xterm?.refresh(0,Math.max(0,(state.xterm?.rows||1)-1));}catch{}
      button.hidden=true;
    });
    setInterval(sync,700);
  }
  function applyViewMode(mode){
    closeComposerTools();
    if(state.mode===mode)return;
    restoreChatNavigation();
    window.TmuxTranslation?.cancelPreview();
    state.mode=mode;
    const terminal=mode==='terminal';
    document.querySelector('.app').classList.toggle('terminal-view',terminal);
    for(const [id,active,title] of [['chat-mode',!terminal,'聊天视图'],['terminal-mode-button',terminal,'终端视图']]){
      const button=$(id);
      button.classList.toggle('active',active);
      button.setAttribute('aria-pressed',String(active));
      button.title=active?title+'（当前）':title;
    }
    if(!terminal){$('terminal-input')?.blur();toggleTypePad(false);}
    syncFullscreen();
  }
  function setMode(mode){
    if(state.mode===mode || (mode==='terminal'&&harnessPane(state.selected)))return;
    if(relayView)leaveRelayView();
    closeChatReply();
    closeConnections();
    applyViewMode(mode);
    if(state.selected){
      trackWorkspaceTab();
      replaceConsoleQuery(params=>params.set('mode',mode));
      if(mode==='terminal')connectTerminal(state.selected);
      else connectTranscript(state.selected,true);
    }
    syncNativeForm();window.TmuxPrompt?.refresh();
    syncEarlierBar();syncProgress();
    if(mode==='chat'&&state.selected&&canAutoFocusComposer())input.focus();
  }
  // Full screen is the whole page with the sidebar folded away; the sidebar can still be opened there.
  // Where the browser cannot put an element full screen (iPhone), only the sidebar is folded.
  const fullscreenApp=()=>document.querySelector('.app');
  let sidebarBeforeFullscreen=null,fullscreenEntering=false;
  function isFullscreen(){return document.fullscreenElement===fullscreenApp()||fullscreenApp().classList.contains('page-full');}
  function syncFullscreen(){const active=isFullscreen();
    if(!active&&!fullscreenEntering&&sidebarBeforeFullscreen!==null){
      // Left with Esc or the button: the sidebar goes back to how it was before.
      if(!isMobile())fullscreenApp().classList.toggle('sidebar-collapsed',sidebarBeforeFullscreen);
      sidebarBeforeFullscreen=null;
    }
    const label=$('fullscreen').querySelector('span');if(label)label.textContent=active?'退出全屏':(state.mode==='terminal'?'终端全屏':'对话全屏');$('fullscreen').title=active?'退出全屏':'全屏显示（侧边栏收起，可再展开）';setTimeout(()=>{if(state.fit&&state.termWs?.readyState===WebSocket.OPEN){state.fit.fit();state.termWs.send(JSON.stringify({type:'resize',cols:state.xterm.cols,rows:state.xterm.rows}));}},80);}
  async function toggleFullscreen(){const app=fullscreenApp();
    if(isFullscreen()){app.classList.remove('page-full');if(document.fullscreenElement)await document.exitFullscreen();}
    else{
      sidebarBeforeFullscreen=app.classList.contains('sidebar-collapsed');
      if(isMobile())setDrawerOpen(false);else app.classList.add('sidebar-collapsed');
      fullscreenEntering=true;
      try{if(!app.requestFullscreen)throw new Error('unsupported');await app.requestFullscreen();}catch{app.classList.add('page-full');}
      fullscreenEntering=false;
    }
    syncFullscreen();}
  let sendStateTimer=0;
  function setSendState(text,kind){
    const el=$('send-state');if(!el)return;
    clearTimeout(sendStateTimer);
    el.textContent=text||'';
    el.className='send-state'+(kind?' '+kind:'');
    if(kind==='ok'&&text)sendStateTimer=setTimeout(()=>{el.textContent='';el.className='send-state';},1400);
  }
  function sendResultState(result){
    if(result&&result.status==='pasted_not_submitted')return {text:'已粘贴但未提交',kind:'bad'};
    if(result&&(result.status==='retrying'||result.retrying))return {text:'正在重试提交…',kind:'retrying'};
    return {text:'已发送 ✓',kind:'ok'};
  }
  // 后台重试的终态 → 乐观气泡该变成什么：还在重试不用动，提交了变已发送，
  // 到上限或被新发送顶掉都按未提交显示（旧文字已被新发送的 C-u 清掉，
  // 本来也没提交，显示未提交是实话）。
  function resendAction(resend){
    if(!resend||!resend.status)return null;
    if(resend.status==='submitted')return 'sent';
    if(resend.status==='failed'||resend.status==='superseded')return 'failed';
    return null;
  }
  function syncResendState(d){
    const action=resendAction(d&&d.resend);
    if(!action)return;
    for(const [localId,pending] of state.pendingMessages){
      if(pending.pane!==state.selected||pending.status!=='retrying')continue;
      setOptimisticStatus(localId,action);
      if(action==='failed')setSendState('已粘贴但未提交','bad');
    }
  }

  async function resendPending(localId){
    const pending=state.pendingMessages.get(localId);
    if(!pending||pending.pane!==state.selected)return;
    if(pending.direct){
      if(['translate-failed','failed','unsubmitted'].includes(pending.status))scheduleDirect(localId);
      return;
    }
    pending.status='sending';
    setOptimisticStatus(localId,'sending');
    setSendState('重发中…');
    try{
      if(harnessPane(pending.pane)){
        // attempt id is reused inside sendHarness, so a retry of an
        // unconfirmed send cannot duplicate server-side.
        const ok=await sendHarness(pending.pane,pending.text,pending.text);
        setOptimisticStatus(localId,ok?'sent':'failed');
        setSendState(ok?'已发送 ✓':'发送失败',ok?'ok':'bad');
        return;
      }
      const d=await api(`/api/panes/${encodeURIComponent(pending.pane)}/input`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({text:pending.text,submit:pending.submit!==false})});
      const st=sendResultState(d);
      setOptimisticStatus(localId,st.kind==='bad'?'unsubmitted':st.kind==='retrying'?'retrying':'sent');
      if(st.kind==='bad')setSendState(st.text,st.kind);else if(st.kind==='retrying')setSendState(st.text,st.kind);else setSendState('已发送 ✓','ok');
      showError('');
    }catch(e){
      setOptimisticStatus(localId,'failed');
      setSendState('发送失败','bad');
      showError(e.message);
    }
  }
  async function sendDelegation(caller, recipient, typed) {
    if (sendingTasks.has(caller)) return;
    if (attachmentsPrompt() || attachmentsPending()) { setSendState('附件属于当前 Chat，请先移除附件','bad'); return; }
    if (!typed.trim()) { setSendState('请输入任务内容','bad'); return; }
    if ([...typed].length > 20000) { setSendState('委派任务最多 20000 字','bad'); return; }
    sendingTasks.add(caller);
    syncSendButton();
    setSendState('正在委派…');
    try {
      const reply = await api('/api/relay/message',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({caller,target:recipient.id,text:typed,submit:true,delegate:true,agent_only:true,return_result:true})});
      const current = state.selected === caller;
      const draft = current ? input.value : state.drafts.get(caller);
      if ((reply.submitted || reply.retrying) && draft === typed && taskRecipients.get(caller) === recipient) {
        state.drafts.delete(caller);
        taskRecipients.delete(caller);
        if (current) { input.value=''; input.style.height='auto'; closeInputComplete(); }
      }
      if (current) {
        setSendState(reply.submitted?'委派已提交':reply.retrying?'正在重试回车':'回车未确认，请核对目标 Chat',
          reply.submitted?'ok':reply.retrying?'retrying':'bad');
        state.stateAt=0;
        refreshPaneStates();
      }
    } catch (error) {
      if (state.selected === caller) setSendState(error.message+' · 草稿已保留，请核对任务记录','bad');
    } finally { sendingTasks.delete(caller); if(state.selected===caller)syncSendButton(); }
  }
  const translation=window.TmuxTranslation?.attach({
    chat(){
      const id=state.selected;
      if(!id||state.mode!=='chat'||!translatablePane(id))return null;
      const session=state.transcriptSession||state.transcripts.get(id)?.session;
      const pid=state.panes.find(p=>p.id===id)?.pane_pid;
      return {id,session,key:JSON.stringify([id,session||'pid:'+pid])};
    },
    latest(){
      if(!state.selected||state.mode!=='chat'||relayView?.history||state.waiting||agentWorking()||
         !translatablePane(state.selected))return null;
      const last=state.transcriptMessages.at(-1);
      if(last?.role!=='assistant')return null;
      return state.renderedMessages?.get(String(last.id))?.node.querySelector('[data-translate]')||null;
    },
    source:id=>state.messageText?.get(id),
    render(output,result,original){
      // Parse in inert templates so translated images cannot initiate requests.
      const before=document.createElement('template'),after=document.createElement('template');
      before.innerHTML=markdown(original);
      after.innerHTML=markdown(result);
      const allowed=new Set(Array.from(before.content.querySelectorAll('a[href]'),a=>a.getAttribute('href')));
      for(const link of after.content.querySelectorAll('a[href]')){
        const href=link.getAttribute('href');
        if(!allowed.has(href)||!/^https?:\/\//i.test(href))link.replaceWith(...link.childNodes);
        else{link.target='_blank';link.rel='noopener noreferrer';}
      }
      for(const image of after.content.querySelectorAll('img'))image.replaceWith(image.alt||'');
      const count=after.content.querySelectorAll('*').length;
      if(count+document.querySelectorAll('.chat-translation *').length>1000||document.getElementsByTagName('*').length+count+1>12000){
        output.textContent=result;output.classList.add('tr-plain');
      }else{
        output.append(after.content);
        for(const table of output.querySelectorAll('table'))table.tabIndex=0;
      }
    },
    notice:message=>toast(message,4200),
    follow(){if(state.stick!==false)scroll.scrollTop=scroll.scrollHeight;}
  });
  function translatablePane(id){
    if(harnessPane(id))return true;
    const pane=state.panes.find(item=>item.id===id);
    const provider=pane?.provider||state.transcriptProvider||pane?.command||'';
    return /^(codex|claude|claude-code|hermes|kimi|opencode|gemini|workbuddy|qwen)(?:\.exe)?$/i.test(provider);
  }
  // Serialize direct sends per pane, including the handoff to its input or queue.
  // Each job owns its original text and upload references, never the live composer.
  const directSends=new Map();
  function scheduleDirect(localId){
    const pending=state.pendingMessages.get(localId);
    const {pane,direct}=pending,selection=paneSelection,previous=directSends.get(pane);
    if(pending.status!=='translating'){
      pending.queued=!!previous;
      pending.retry=0;
      pending.text=direct.display;
      pending.original=null;
      setOptimisticStatus(localId,'translating');
    }
    const job=Promise.resolve(previous).then(()=>runDirect(localId,pending,selection))
      .finally(()=>{if(directSends.get(pane)===job)directSends.delete(pane);});
    directSends.set(pane,job);
  }
  async function runDirect(localId,pending,selection){
    const {pane,direct}=pending;
    const {typed,key,prompt,receipts,requestId}=direct;
    const plugin=window.TmuxTranslation;
    const selected=()=>selection===paneSelection&&pane===state.selected;
    const active=()=>selected()&&!passwordLock&&plugin.directMode(typed)===key&&
      (requestId?(musePane(pane)||harnessReady):!waitingForKimiCache());
    let record,delivering=false;
    try{
      if(pending.queued){pending.queued=false;setOptimisticStatus(localId,'translating');}
      // Explicit delivery retries reuse the exact translation and dsh request ID.
      const content=direct.translated||await plugin.translateDirect(typed,active,retry=>{
        pending.retry=retry;
        const label=state.renderedMessages?.get(localId)?.node.querySelector('.tr-delivery');
        if(label)label.textContent='翻译重试 '+retry+'/3';
      });
      if(!active())throw Error('对话或翻译设置已变化');
      if(requestId&&content.length>16000)throw Error('译文超过 16000 字');
      direct.translated=content;
      const text=prompt?prompt+'\n\n'+content:content;
      record=plugin.remember(pane,state.transcriptSession,state.transcriptMessages,text,typed);
      pending.text=text;pending.original=record?.original;
      pending.baselineIds=new Set(state.transcriptMessages.map(message=>String(message.id)));
      setOptimisticStatus(localId,'sending');
      delivering=true;
      if(requestId){
        await postHarness(pane,text,requestId,receipts);
        setOptimisticStatus(localId,'sent');
      }else if(!prompt&&state.waiting){
        const data=await enqueueMessage(text);
        state.pendingMessages.delete(localId);
        if(selected()){renderTranscriptNow();setSendState('已排队（'+data.pending+'）','ok');}
      }else{
        state.waiting=true;state.waitingSince=Date.now()/1000;syncProgress();
        const result=await api('/api/panes/'+encodeURIComponent(pane)+'/input',{method:'POST',
          headers:{'Content-Type':'application/json'},body:JSON.stringify({text,submit:true})});
        const st=sendResultState(result);
        setOptimisticStatus(localId,st.kind==='bad'?'unsubmitted':st.kind==='retrying'?'retrying':'sent');
        if(selected()){setSendState(st.text,st.kind);refreshTranscript(pane,{force:true});}
      }
    }catch(error){
      plugin.forget(record);
      pending.reason=!active()?'会话或设置已变化，未发送':
        error.status>=400&&error.status<500?error.message:'翻译失败，未发送';
      setOptimisticStatus(localId,delivering?'failed':'translate-failed');
      if(delivering&&selected()&&!requestId)refreshTranscript(pane,{force:true});
    }
  }
  function startDirect(pane,typed,prompt,key){
    const harness=harnessPane(pane);
    if(typed.length>16000){setSendState('单条翻译最多 16000 字','bad');return;}
    if(harness&&((!harnessReady&&!musePane(pane))||harnessAttempts.get(pane)?.busy||
      composerFiles?.snapshot().some(f=>!f.receipt||f.pane!==pane)))return;
    if(musePane(pane) && (composerFiles?.count()||0)>8){setSendState('每条消息最多 8 个附件，请移除多余附件','bad');return;}
    const files=takeAttachments();
    const display=prompt?prompt+'\n\n'+typed:typed;
    const direct={key,typed,display,prompt:harness?'':prompt,
      receipts:harness?files.map(f=>f.receipt):[],requestId:harness?randomId():null};
    discardAttachments(files);
    state.drafts.delete(pane);
    input.value='';input.style.height='auto';syncSendButton();setSendState('');
    const id=addOptimisticMessage(display,null,direct);
    scheduleDirect(id);
    if(!isMobile())input.focus();
  }
  const translating=new Set();
  async function sendInput(){
    if(passwordLock){toast('密码请在终端输入',3000);return;}
    // 普通附件直接引用上传时的绝对路径，原生附件仍然提交服务端回执。
    const prompt=attachmentsPrompt();
    const typed=input.value;
    const pane=state.selected;
    if(!pane||translating.has(pane)||attachmentsPending())return;
    const recipient=taskRecipients.get(pane);
    if(recipient)return sendDelegation(pane,recipient,typed);
    if(!harnessPane(pane)&&waitingForKimiCache()){
      setSendState('草稿已保留，请先处理 Kimi 缓存选择','bad');
      return;
    }
    let content=typed;
    if(state.mode==='chat'&&translatablePane(pane)){
      const directKey=window.TmuxTranslation?.directMode(typed);
      if(directKey)return startDirect(pane,typed,prompt,directKey);
      let translationSource;
      const job=window.TmuxTranslation?.outgoing(typed,label=>translationSource=label);
      if(job){
        const selection=paneSelection,session=state.transcriptSession;
        const files=composerFiles?.snapshot()||[];
        translating.add(pane);setSendState('正在核对翻译设置…');
        try{
          content=await job;
          if(selection!==paneSelection||state.selected!==pane)return;
          if(input.value===typed&&state.mode==='chat'&&!passwordLock){
            content=await window.TmuxTranslation.preview(typed,content,translationSource);
            if(selection!==paneSelection||state.selected!==pane)return;
            if(content===null){setSendState('已取消，草稿已保留','ok');return;}
          }
          const now=composerFiles?.snapshot()||[];
          if(input.value!==typed||state.mode!=='chat'||passwordLock||taskRecipients.has(pane)||
            !translatablePane(pane)||waitingForKimiCache()||attachmentsPending()||attachmentsPrompt()!==prompt||
            (session&&session!==state.transcriptSession)||now.length!==files.length||
            now.some((f,i)=>f.receipt!==files[i].receipt)){
            setSendState('内容或会话已变化，未发送','bad');return;
          }
        }catch(error){
          if(selection===paneSelection){
            setSendState('英译失败，草稿已保留','bad');toast(error.message,4200);
          }
          return;
        }finally{translating.delete(pane);}
      }
    }
    const remember=text=>content!==typed?window.TmuxTranslation?.remember(
      pane,state.transcriptSession,state.transcriptMessages,text,typed):null;
    if(harnessPane(pane)){
      const record=remember(content);
      // Same optimistic bubble as pane Chat: clear now, reconcile
      // when the SSE user row lands, failed bubble offers resend.
      const localId=addOptimisticMessage(content,record?.original);
      input.value='';input.style.height='auto';syncSendButton();
      const ok=await sendHarness(pane,content,typed);
      setOptimisticStatus(localId,ok?'sent':'failed');
      if(!ok)window.TmuxTranslation?.forget(record);
      else if(!isMobile())input.focus();
      return;
    }
    const text=prompt?(content.trim()?`${prompt}\n\n${content}`:prompt):content;
    if(!text.trim())return;
    // 条带在按 Enter 这一刻就收起来（以前等 POST 回来才清，那一秒图片还留着）
    // agent 正忙：排到服务端队列，等这一轮结束自动发（以前是直接塞进去，容易被吞）
    if(typed.startsWith('[TmuxWeb handoff v1 ') && (state.waiting || prompt)){
      setSendState(state.waiting?'请等目标空闲后再发送交接':'交接草稿请单独发送','bad');
      return;
    }
    if(!prompt&&state.waiting){
      const selection=paneSelection;
      translating.add(pane);
      const record=remember(text);
      try{
        const data=await enqueueMessage(text);
        if(selection!==paneSelection||input.value!==typed)return;
        input.value='';input.style.height='auto';send.disabled=!state.selected;
        setSendState(`已排队（${data.pending}）`,'ok');
        toast('已排队，这一轮结束会自动发出',3000);
        if(!isMobile())input.focus();
      }catch(error){window.TmuxTranslation?.forget(record);showError(error.message);setSendState('排队失败','bad');}
      finally{translating.delete(pane);}
      return;
    }
    const attachments=prompt?takeAttachments():[];
    const record=remember(text);
    const localId=addOptimisticMessage(text,record?.original);input.value='';input.style.height='auto';send.disabled=true;setSendState('发送中…');try{const d=await api(`/api/panes/${encodeURIComponent(pane)}/input`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({text,submit:true})});const st=sendResultState(d);setOptimisticStatus(localId,st.kind==='bad'?'unsubmitted':st.kind==='retrying'?'retrying':'sent');setSendState(st.text,st.kind);showError('');discardAttachments(attachments);if(!isMobile())input.focus();state.stick=true;refreshTranscript(pane,{force:true});}catch(e){window.TmuxTranslation?.forget(record);setOptimisticStatus(localId,'failed');showError(e.message);setSendState('发送失败，点消息上的重发','bad');
    // 不把原文放回输入框：这条消息已经在聊天里显示出来了（带「重发」），
    // 再放一份到输入框，用户会以为要重打一遍，也容易连发两条相同的。
    if(!isMobile())input.focus();
  }finally{send.disabled=!state.selected;}}
  // A leading @ sets the task recipient. Inline @ inserts a reference.
  function inputCommands(){return [
    {key:'jixu',label:'继续',text:'继续'},
    {key:'zongjie',label:'总结',text:'总结一下目前的进展：已完成什么、正在做什么、还剩什么'},
    {key:'jiancha',label:'检查',text:'检查一下有没有错误或遗漏，有问题先说清楚再改'},
    {key:'xiubaocuo',label:'修报错',text:'这个报错是什么原因？先定位根因再修，不要只改表面'},
    {key:'jieshi',label:'解释',text:'解释一下这段代码是做什么的，关键逻辑讲清楚'},
    {key:'zicha',label:'自查',text:'提交前自查一遍：测试跑过没有、有没有多余改动、有没有漏掉的需求'},
  ];}
  function matchInputCompletion(text,cursor){
    // 光标前的当前词：@ 或 / 开头，前面是行首或空白，中间无空白。
    // 邮箱（a@b）、路径（http://x）、算式（3/4）里的 @ / 前面不是
    // 空白，不触发；词后打了空格也视为已放弃补全。
    const value=String(text==null?'':text),at=cursor==null?value.length:cursor;
    const before=value.slice(0,at);
    const match=/(^|\s)([@\/])([^\s@\/]*)$/.exec(before);
    if(!match)return null;
    return {kind:match[2]==='@'?'pane':'command',start:match.index+match[1].length,query:match[3]||''};
  }
  function filterPaneCompletions(panes,query,selected='',memberships=new Map(),addressing=false){
    const mine = memberships.get(selected) || [];
    const q=String(query||'').trim().toLowerCase();
    const groups = p => memberships.get(p.id) || [];
    const eligible = p => p.id !== selected && capsOf(p).handoff_target;
    const matches=(panes||[]).filter(p => p?.id && (!addressing || eligible(p))).filter(p=>{
      if(!q)return true;
      return window.TmuxSearch.contains([p.custom_name,p.title,p.target,p.command,p.session,p.host_name,p.host_id,p.muse_id,p.muse_name,p.prefix,p.id,paneLabel(p),p.number,...(p.search_aliases||[]),...groups(p)]
        .filter(Boolean).join(' ').toLowerCase(),q);
    });
    const rank = p => (String(p.number)===q.replace(/^#/,'') ? 2 : 0) + Number(groups(p).some(name=>mine.includes(name)));
    return matches.sort((a,b)=>rank(b)-rank(a));
  }
  function filterCommandCompletions(query){
    const q=String(query||'').trim().toLowerCase();
    return inputCommands().filter(c=>!q||window.TmuxSearch.contains(c.label.toLowerCase(),q)||c.key.includes(q));
  }
  const skillPrefixes={codex:'$',hermes:'/skill ',claude:'/',kimi:'/skill:',dsh:'/',workbuddy:'/'};
  function installedSkills(data){
    const prefix=skillPrefixes[data?.provider];
    if(typeof prefix!=='string' || !Array.isArray(data?.skills))return null;
    const names=data.skills.slice(0,512).filter(name=>typeof name==='string' &&
      /^[\p{L}\p{N}_][\p{L}\p{N}_.-]{0,95}$/u.test(name));
    const commands=Array.isArray(data.commands)?data.commands.filter(name=>typeof name==='string' &&
      /^[a-z0-9][a-z0-9_-]{0,95}$/i.test(name)).slice(0,512):[];
    return {provider:data.provider,skills:names,commands};
  }
  function showSkillCatalog(catalog,data){
    const prefix=skillPrefixes[data.provider];
    catalog.data=data;
    catalog.inline=data.provider==='codex' || data.provider==='dsh' || data.provider==='workbuddy';
    catalog.items=data.skills.map(name=>({kind:'skill',label:name,text:prefix+name+' ',sub:'Skill · '+prefix+name}));
    catalog.commands=data.commands.map(name=>({kind:'native',label:'/'+name,text:'/'+name+' ',sub:data.provider+' 命令'}));
    catalog.hint=catalog.items.length || catalog.commands.length?'':'未发现已安装的技能';
  }
  async function readSkillSuggestions(pane,catalog){
    const url=(dshPane(pane.id)||workbuddyPane(pane.id))?dshEndpoint(pane.id)+'/commands':'/api/panes/'+encodeURIComponent(pane.id)+'/skills';
    try{return await api(url);}catch(error){
      if(error.status!==503 || catalog.data)throw error;
      await new Promise(resolve=>setTimeout(resolve,900));
      if(state.completionSkills!==catalog || state.selected!==pane.id ||
         completeMatch?.kind!=='command' || document.activeElement!==input)throw error;
      return api(url);
    }
  }
  function skillSuggestions(query,atStart){
    const pane=state.panes.find(p=>p.id===state.selected);
    if(!pane || !(dshPane(pane.id) || workbuddyPane(pane.id) || isAgentPane(pane.id)))return {items:[],hint:''};
    const key=JSON.stringify([pane.id,pane.pane_pid||'',pane.path||'',pane.provider||'',pane.command||'']);
    let catalog=state.completionSkills;
    if(!catalog || catalog.key!==key){
      catalog={key,items:[],data:null,hint:'正在读取技能…',expires:0};
      state.completionSkills=catalog;
      const cached=installedSkills(window.TmuxPaneCache?.readSkills(key));
      if(cached)showSkillCatalog(catalog,cached);
    }
    if(Date.now()>=catalog.expires){
      catalog.expires=Infinity;
      const oldHint=catalog.hint, oldData=catalog.data;
      readSkillSuggestions(pane,catalog).then(result=>{
        if(state.completionSkills!==catalog)return;
        const data=installedSkills(result);
        if(!data)throw new Error('无效的技能目录');
        if(!oldData || oldData.provider!==data.provider || oldData.skills.length!==data.skills.length ||
           oldData.commands.join()!==data.commands.join() || oldData.skills.some((name,i)=>name!==data.skills[i]))showSkillCatalog(catalog,data);
        catalog.hint=catalog.items.length || catalog.commands?.length?'':'未发现已安装的技能';
        window.TmuxPaneCache?.saveSkills(key,data);
        catalog.expires=Date.now()+15000;
      }).catch(error=>{
        if(state.completionSkills!==catalog)return;
        if([401,403,404].includes(error.status)){
          catalog.items=[];catalog.commands=[];catalog.data=null;
          window.TmuxPaneCache?.saveSkills(key,null);
        }
        catalog.hint=catalog.data?'暂时无法更新，显示已缓存技能':'技能目录暂时无法读取';
        catalog.expires=Date.now()+5000;
      }).finally(()=>{
        if((oldData!==catalog.data || oldHint!==catalog.hint) && state.completionSkills===catalog &&
           state.selected===pane.id && completeMatch?.kind==='command' && document.activeElement===input)
          renderInputComplete(true);
      });
    }
    const q=query.toLowerCase();
    const skills=(atStart || catalog.inline)?catalog.items.filter(item=>
      window.TmuxSearch.contains(item.label.toLowerCase(),q) || item.text.trim().slice(1).toLowerCase().startsWith(q)):[];
    const normalized=q.replaceAll('_','-');
    const commands=atStart?(catalog.commands||[]).filter(item=>
      window.TmuxSearch.contains(item.label.toLowerCase().replaceAll('_','-'),normalized)):[];
    return {items:q?commands.concat(skills):skills.concat(commands),hint:catalog.hint};
  }
  function applyCompletion(text,cursor,match,replacement){
    // 把 [match.start, cursor) 的 token 换成 replacement，返回新文本与新光标。
    const value=String(text==null?'':text),at=cursor==null?value.length:cursor;
    const next=value.slice(0,match.start)+replacement+value.slice(at);
    return {text:next,cursor:match.start+replacement.length};
  }
  let completeMatch=null,completeItems=[],completeIndex=0,completeOpen=false,completeSuppressed=false;
  function closeInputComplete(){
    completeMatch=null;completeItems=[];completeIndex=0;completeOpen=false;
    const box=$('input-complete');if(box)box.hidden=true;
    input.removeAttribute('aria-activedescendant');
  }
  function paintCompleteSelection(){
    const box=$('input-complete');if(!box)return;
    input.setAttribute('aria-activedescendant','complete-option-'+completeIndex);
    box.querySelectorAll('[data-complete-index]').forEach(node=>{
      node.classList.toggle('selected',Number(node.dataset.completeIndex)===completeIndex);
      node.setAttribute('aria-selected',String(Number(node.dataset.completeIndex)===completeIndex));
    });
  }
  function completeMove(step){
    if(!completeItems.length)return;
    $('input-complete').dataset.navigated='1';
    completeIndex=(completeIndex+step+completeItems.length)%completeItems.length;
    paintCompleteSelection();
    $('input-complete').children[completeIndex]?.scrollIntoView({block:'nearest'});
  }
  let completionLimit=40;
  function renderInputComplete(keepSelection=false){
    const box=$('input-complete');if(!box){completeOpen=false;return;}
    if(!completeMatch||completeSuppressed){closeInputComplete();return;}
    const skills=completeMatch.kind==='command'
      ?skillSuggestions(completeMatch.query,completeMatch.start===0):{items:[],hint:''};
    const previous=keepSelection && box.dataset.navigated==='1' && completeItems[completeIndex];
    const addressing = completeMatch.start === 0 && !dshPane(state.selected);
    const items=completeMatch.kind==='pane'
      ?filterPaneCompletions(state.panes,completeMatch.query,state.selected,projectMap,addressing).map(p=>{
        const address=p.number?paneLabel(p):p.id;
        const groups=projectMap.get(p.id)||[];
        return {kind:'pane',id:p.id,text:'@'+address.replace(/^#/,'')+' ',label:paneDisplayName(p)||p.target||p.id,
          sub:[address,p.host_name||p.host_id,p.command,...groups].filter(Boolean).join(' · ')};
      })
      :skills.items.concat(filterCommandCompletions(completeMatch.query).map(c=>({kind:'command',label:c.label,text:c.text,sub:c.text})));
    if(!keepSelection)completionLimit=completeMatch.kind==='pane'?8:40;
    const remaining=items.length-completionLimit;
    if(remaining>0)items.splice(completionLimit,remaining,{kind:"more",label:"显示更多",sub:String(remaining)+" 项",text:""});
    completeItems=items;completeIndex=previous?Math.max(0,items.findIndex(item=>previous.kind==='pane'?item.id===previous.id:item.text===previous.text)):0;
    if(!keepSelection)box.dataset.navigated='';
    if(!items.length && !skills.hint){box.hidden=true;completeOpen=false;input.removeAttribute('aria-activedescendant');return;}
    box.innerHTML=items.map((item,i)=>`<button type="button" class="complete-item${i===completeIndex?' selected':''}" data-complete-index="${i}" id="complete-option-${i}" role="option" aria-selected="${i===completeIndex}"><span class="complete-label">${esc(item.label)}</span><span class="complete-sub">${esc(item.sub||'')}</span></button>`).join('');
    if(skills.hint){const status=document.createElement('div');status.className='complete-sub';status.textContent=skills.hint;box.append(status);}
    box.hidden=false;completeOpen=items.length>0;
    if(completeOpen)input.setAttribute('aria-activedescendant','complete-option-'+completeIndex);
    else input.removeAttribute('aria-activedescendant');
    if(previous)box.children[completeIndex]?.scrollIntoView({block:'nearest'});
  }
  function refreshInputComplete(fromTyping){
    if(fromTyping)completeSuppressed=false;
    if(completeSuppressed){closeInputComplete();return;}
    const pos=input.selectionStart;
    if(pos==null){closeInputComplete();return;}
    const match=matchInputCompletion(input.value,pos);
    // Cursor events following a handled arrow key must keep the active row.
    if(!fromTyping && completeOpen && match && match.start===completeMatch.start &&
       match.kind===completeMatch.kind && match.query===completeMatch.query)return;
    completeMatch=match;
    if(match?.kind==='pane')ensureMentionProjects();
    renderInputComplete();
  }
  function acceptInputComplete(item){
    const match=completeMatch;if(!match||!item)return;
    if(item.kind==="more"){completionLimit+=40;renderInputComplete(true);return;}
    // A dsh chat has no delegated tasks: there "@" only writes the agent's address.
    const route = item.kind === 'pane' && match.start === 0 && !dshPane(state.selected);
    if (route) taskRecipients.set(state.selected,{id:item.id,label:'委派给 '+item.text.trim()+' · '+item.label});
    const done=applyCompletion(input.value,input.selectionStart,match,route?'':item.text);
    closeInputComplete();
    input.value=done.text;
    input.dispatchEvent(new Event('input'));
    input.setSelectionRange(done.cursor,done.cursor);
    if(!isMobile())input.focus();
  }
  async function createShare(e){e.preventDefault();const result=$('share-result');result.textContent='创建中…';try{const d=await api('/api/shares',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({pane_id:state.selected,slug:$('share-slug').value.trim(),password:$('share-password').value,expires_in:Number($('share-expiry').value),allow_input:$('share-allow-input').checked,allow_model_switch:$('share-allow-model').checked,allow_terminal:$('share-allow-terminal').checked})});const url=new URL(d.url,location.origin).href;try{await navigator.clipboard.writeText(url);result.textContent=`已创建并复制：${url}`;}catch{result.textContent=`已创建：${url}`;}}catch(error){result.textContent=error.message;}}
  list.addEventListener('click',e=>{const add=e.target.closest('[data-new-session],[data-new-pane]');if(!add)return;
    e.preventDefault();e.stopPropagation();
    openSessionDialog(add.dataset.newSession||add.dataset.sessionHost,add.dataset.sessionPath||'',add.dataset.newPane,add.dataset.parentSession);},true);
  // 「最近」块里的星和树上的星是同一份收藏：谁改了都要通知另一边
  window.addEventListener('tmuxweb:favorites',()=>{loadFavorites();});
  list.addEventListener('toggle',event=>{
    const group=event.target;
    if(!group.matches('details[data-tree]') || !list.contains(group) || parsePaneSearchTerms(paneSearchQuery).length)return;
    const key=group.dataset.tree;
    // Muse group headers default open: persist the closed ones.
    const museGroup=key.startsWith('muse-group:');
    if(group.open===(museGroup?!museClosed.has(key):state.treeOpen.has(key)))return;
    if(projectView)expandNewProjects=false;
    const focused=group.firstElementChild===document.activeElement;
    const top=list.scrollTop;
    if(museGroup){if(group.open)museClosed.delete(key);else museClosed.add(key);saveMuseClosed();}
    else if(group.open)state.treeOpen.add(key);else state.treeOpen.delete(key);
    saveTree();renderList();
    if(focused)list.querySelector('details[data-tree="'+CSS.escape(key)+'"] > summary')?.focus({preventScroll:true});
    list.scrollTop=top;
  },true);
  list.onclick=e=>{
    const range=e.target.closest('[data-session-range]');
    if(range){window.TmuxSidebar.toggleSessionRange(range,treePages,list,renderList);return;}
    if(e.target.closest('[data-retry-projects]')){loadProjects();return;}
    const pageButton=e.target.closest('.tree-page button');
    if(pageButton){
      window.TmuxSidebar.changeTreePage?.(pageButton, treePages, list, renderList);
      return;
    }

    const statusButton=e.target.closest('[data-project-status]');
    if(statusButton){
      e.preventDefault();
      const {project,projectStatus:status}=statusButton.dataset;
      const rows=projectStatusRows.get(project)?.[status]||[];
      if(rows.length===1)selectPane(rows[0].pane.id);
      else if(rows.length){
        projectPickerPages.clear();
        Object.assign(projectPicker.dataset,{project,status});
        renderProjectPicker();
        projectPicker.showModal();
      }
      return;
    }
    const remove=e.target.closest('[data-remove-member]');
    if(remove){e.preventDefault();e.stopPropagation();removeProjectMember(remove);return;}
    const manage=e.target.closest('[data-edit-pane],[data-edit-group]');
    if(manage){
      e.preventDefault();e.stopPropagation();
      openProjectEditor(manage.dataset.editPane||null,manage.dataset.editGroup||null,manage);
      return;
    }
    const dshTool=e.target.closest('.dsh-tool,.muse-tool,.wb-tool');
    if(dshTool){e.preventDefault();e.stopPropagation();harnessManage(dshTool);return;}
    const renameSession=e.target.closest('[data-rename-session]');
    if(renameSession){e.preventDefault();e.stopPropagation();
      renameTmuxSession(renameSession.dataset.renameHost,renameSession.dataset.renameSession);return;}
    const renameWindow=e.target.closest('[data-rename-window]');
    if(renameWindow){e.preventDefault();e.stopPropagation();
      renameTmuxWindow(renameWindow.dataset.renameWindow,renameWindow.dataset.renameValue);return;}
    const star=e.target.closest('[data-star]');if(star){e.preventDefault();e.stopPropagation();toggleFavorite(star.dataset.star);return;}const museRefresh=e.target.closest('[data-muse-refresh-account]');if(museRefresh){e.preventDefault();e.stopPropagation();refreshMuseAccount(museRefresh.dataset.museRefreshAccount,museRefresh);return;}const refresh=e.target.closest('[data-refresh-host]');if(refresh){e.preventDefault();e.stopPropagation();refreshHost(refresh.dataset.refreshHost,refresh);return;}const b=e.target.closest('[data-pane]');if(b){e.preventDefault();openSidebarPane(b.dataset.pane);}};function saveTree(){try{localStorage.setItem('tmux-tree-open',JSON.stringify([...state.treeOpen]));}catch{}}function treeKeys(){if(projectView)return ['',...projectNames].map(name=>'project:'+name);const keys=[];for(const host of state.hosts||[]){keys.push(host.id,...(window.TmuxSidebar.dshKeys?.(host)||[]));for(const p of host.panes||[]){const session=ownerSession(p);keys.push(`${host.id}/${session}`);keys.push(`${host.id}/${session}/${p.window}:${p.window_name||''}`);}}return keys;}$('tree-expand').onclick=()=>{expandNewProjects=projectView;state.treeOpen=new Set(treeKeys());museClosed.clear();saveMuseClosed();saveTree();renderList();};$('tree-collapse').onclick=()=>{expandNewProjects=false;state.treeOpen=new Set();for(const host of state.hosts||[])for(const key of museGroupKeys(host.id,(host.panes||[]).filter(p=>musePane(p.id))))museClosed.add(key);saveMuseClosed();saveTree();renderList();};
  function contentSnippet(id){
    const hit=contentRun?.hits.get(id);
    return hit?'<div class="pane-search-snippet">'+(hit.cached?'浏览器缓存':hit.source==='screen'?'终端':'聊天')+' · '+contentRun.highlight(hit.snippet)+'</div>':'';
  }
  function searchCandidates(terms,hosts){
    const candidates=[];
    for(const host of hosts){
      for(const pane of host.panes||[]){
        if(harnessPane(pane.id))continue;
        const hay=paneSearchHaystack(pane,host,state.needsInput?.get(pane.id));
        if(terms.some(term=>/^#\d+$/.test(term)&&term!=='#'+pane.number&&!pane.search_aliases?.includes(term)))continue;
        const missing=terms.filter(term=>!window.TmuxSearch.matches(hay,term));
        if(!missing.length)continue;
        candidates.push({pane:pane.id,terms:missing,number:pane.number||0,pid:pane.pane_pid,host:host.name||host.id});
      }
    }
    return candidates.sort((a,b)=>b.number-a.number);
  }
  const searchRoutes={server_cache:'服务端缓存',local:'本机',agent:'WS',federation:'子节点',ssh:'SSH 回退',shared:'复用读取',online:'在线'};
  function paintSearchProgress(run){
    const el=$('pane-search-progress');el.hidden=!run;
    if(!run)return;
    const seconds=((performance.now()-run.started)/1000).toFixed(1);
    const via=Object.entries(run.routes).map(([key,n])=>(searchRoutes[key]||key)+' '+n);
    const details=['浏览器缓存命中 '+run.browser,...via].join(' · ');
    el.textContent=run.stage+' · 正文 '+run.done+'/'+run.total+' · '+seconds+' 秒\n'+details;
  }
  function browserMatch(candidate){
    const memory=state.transcripts.get(candidate.pane);
    const doc=memory?.messages?.length?memory:window.TmuxPaneCache?.readTranscript(candidate.pane,7*24*3600000);
    if(!doc||!doc.messages?.length)return null;
    if(candidate.pid&&doc.panePid&&String(candidate.pid)!==String(doc.panePid))return null;
    const age=Date.now()-(doc.at||doc.cachedAt||0);
    if(age<0||age>7*24*3600000)return null;
    const find=window.TmuxSearch.compile(candidate.terms);
    for(let i=doc.messages.length-1;i>=Math.max(0,doc.messages.length-500);i--){
      const text=doc.messages[i].text;
      if(typeof text!=='string')continue;
      const spans=find(text);
      if(!spans)continue;
      const snippet=window.TmuxSearch.excerpt(text,spans,160);
      return {snippet,cached:true,fresh:Boolean(candidate.pid&&doc.panePid&&age<25000)};
    }
    return null;
  }
  async function fetchSearchBatch(batch,run,cachedOnly){
    const body=batch.map(({pane,terms})=>({pane,terms}));
    const response=await fetch('/api/search/pane-content'+(cachedOnly?'?cached_only=1':''),{method:'POST',
      signal:run.controller.signal,headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    if(response.status===401){location='/login';throw new Error('登录已失效');}
    if(!response.ok)throw new Error('HTTP '+response.status);
    return (await response.json()).results;
  }
  function applySearchResult(run,hit){
    if(hit.snippet)run.hits.set(hit.pane,hit);
    else if(!hit.unavailable)run.hits.delete(hit.pane);
    if(hit.unavailable)run.unread++;
    for(const route of hit.routes||[])run.routes[route]=(run.routes[route]||0)+1;
    run.done++;
  }
  async function searchContent(run,remaining){
    const queues=new Map();
    function enqueue(item,route){
      if(!queues.has(route))queues.set(route,[]);
      queues.get(route).push(item);
    }
    try{
      run.stage='检查服务端缓存';run.progress(run);
      for(let i=0;i<remaining.length;i+=32){
        if(run.controller.signal.aborted)return;
        const batch=remaining.slice(i,i+32);
        try{
          const hits=await fetchSearchBatch(batch,run,true);
          if(run.controller.signal.aborted)return;
          const byPane=new Map(hits.map(hit=>[hit.pane,hit]));
          for(const item of batch){
            const hit=byPane.get(item.pane);
            if(!hit||hit.next)enqueue(item,hit?.next||'online');
            else applySearchResult(run,hit);
          }
        }catch(error){
          if(run.controller.signal.aborted)return;
          for(const item of batch)enqueue(item,'online');
        }
        run.render(run);run.progress(run);
      }
      for(const route of ['local','agent','federation','online','ssh']){
        const items=queues.get(route)||[];
        for(let i=0;i<items.length;i+=8){
          if(run.controller.signal.aborted)return;
          const batch=items.slice(i,i+8);
          const hosts=[...new Set(batch.map(item=>item.host))];
          run.stage='正在查询 '+searchRoutes[route]+' · '+hosts[0]+(hosts.length>1?' 等 '+hosts.length+' 台':'');
          run.progress(run);
          try{
            const hits=await fetchSearchBatch(batch,run,false);
            if(run.controller.signal.aborted)return;
            const byPane=new Map(hits.map(hit=>[hit.pane,hit]));
            for(const item of batch)applySearchResult(run,byPane.get(item.pane)||{pane:item.pane,unavailable:true});
          }catch(error){
            if(run.controller.signal.aborted)return;
            run.unread+=batch.length;run.done+=batch.length;
          }
          run.render(run);run.progress(run);
        }
      }
    }finally{
      if(!run.controller.signal.aborted){
        clearInterval(run.clock);run.pending=false;run.stage='搜索完成';run.render(run);run.progress(run);
      }
    }
  }
  async function searchBrowser(run,candidates){
    const remaining=[];
    for(let i=0;i<candidates.length;i++){
      if(run.controller.signal.aborted)return;
      const item=candidates[i],hit=browserMatch(item);
      if(hit){run.hits.set(item.pane,hit);run.browser++;}
      if(hit?.fresh)run.done++;
      else remaining.push(item);
      if(i%8===7)await new Promise(resolve=>setTimeout(resolve,0));
    }
    if(run.controller.signal.aborted)return;
    run.render(run);run.progress(run);
    if(!remaining.length){await searchContent(run,remaining);return;}
    run.timer=setTimeout(()=>searchContent(run,remaining),Math.max(0,450-(performance.now()-run.started)));
  }
  // One search pipeline. Each consumer owns its timer, hits and cancellation.
  function startPaneSearch(query,hosts,render,progress){
    const terms=parsePaneSearchTerms(query);
    if(!terms.length)return null;
    const candidates=searchCandidates(terms,hosts);
    const run={terms,render,progress,hits:new Map(),controller:new AbortController(),pending:true,unread:0,
      started:performance.now(),stage:'检查浏览器缓存',total:candidates.length,done:0,routes:{},browser:0,
      cancel(){clearTimeout(run.timer);clearInterval(run.clock);run.controller.abort();}};
    run.timer=setTimeout(()=>searchBrowser(run,candidates),65);
    return run;
  }
  function updatePaneSearch(query){
    contentRun?.cancel();
    paneSearchQuery=query;
    contentRun=startPaneSearch(query,state.hosts,renderList,paintSearchProgress);
    if(contentRun){
      contentRun.highlight=window.TmuxSearch.highlighter(contentRun.terms,esc);
      contentRun.tree=searchTreeKey();
      contentRun.clock=setInterval(()=>paintSearchProgress(contentRun),1000);
      const bots=state.hosts.filter(h=>h.panes?.some(p=>p.bot_chat)).map(h=>h.id);
      if(bots.length)window.TmuxBotSidebar?.chatNames?.(bots).then(()=>{
        if(query===paneSearchQuery)renderList();
      });
    }
    renderList();paintSearchProgress(contentRun);
  }
  function searchHandoffPanes(query,eligible,show,progress){
    const hosts=state.hosts.map(host=>({...host,panes:(host.panes||[]).filter(p=>eligible.has(p.id))}))
      .filter(host=>host.panes.length);
    const render=run=>{
      const {hosts:matches}=filterHostsForSearch(hosts,run?.terms,state.needsInput,run?.hits);
      show(new Set(matches.flatMap(host=>host.panes.map(p=>p.id))),run);
    };
    const run=startPaneSearch(query,hosts,render,progress);
    render(run);progress(run);
    return run;
  }
  function searchTreeKey(){
    return state.panes.map(p=>p.id+'@'+(p.pane_pid||'')).sort().join('|');
  }
  function renderHostList(){
    if(contentRun&&contentRun.tree!==searchTreeKey())updatePaneSearch(paneSearchQuery);
    else renderList();
  }
  function clearPaneSearch(){const field=$('pane-search');if(field)field.value='';updatePaneSearch('');}
  $('pane-search').addEventListener('input',event=>{if(!event.isComposing)updatePaneSearch(event.target.value);});
  $('pane-search').addEventListener('compositionend',event=>updatePaneSearch(event.target.value));
  $('pane-search').addEventListener('keydown',event=>{if(event.key==='Escape'){event.preventDefault();event.stopPropagation();clearPaneSearch();}});
  $('grid-add').onclick=()=>{if(!state.selected){showError('先选择一个 pane');return;}location='/grid?add='+encodeURIComponent(state.selected);};$('session-form').onsubmit=e=>{e.preventDefault();submitSessionForm();};$('session-cancel').onclick=()=>$('session-dialog').close();$('session-dialog').addEventListener('close',()=>{const cb=state.handoffCreate;state.handoffCreate=null;if(cb)cb(null,{cancelled:true});});$('session-bot').onchange=syncBotFields;$('session-kimi-chat').onchange=syncAgentHint;$('session-agent').onchange=()=>{const on=!!$('session-agent').value;$('session-args-field').hidden=!on;syncAgentHint();if(on)$('session-args').focus();};
  $('task-recipient').onclick=()=>{
    taskRecipients.delete(state.selected);
    syncSendButton();
    input.focus();
  };
  mountComposerFiles();
  wireChatNameRename();
  $('fav-toggle').onclick=()=>{if(state.selected)toggleFavorite(state.selected);};
  // One target list for every session picker, caps-driven: a chat is
  // eligible when it declares handoff_target (pane/muse); translation
  // additionally accepts dsh chats (the relay can ask them).
  function agentTargets(includeDsh){
    const hosts=new Map(state.hosts.map(h=>[h.id,h]));
    return state.panes.filter(p=>(capsOf(p).handoff_target||(includeDsh&&dshPane(p.id)))
      &&(p.provider||p.bot_chat||AGENT_COMMAND.test(p.command||'')))
      .map(p=>{
        const host=hosts.get(p.host_id),hostId=p.host_id||'localhost';
        const bot=p.bot_chat?hostId+'/'+p.bot_chat.split('/')[0]:'';
        return {id:p.id,hostId,bot,
          label:[paneLabel(p),p.provider||p.command,p.custom_name||p.session||p.title,p.host_name||host?.name||p.host_id].filter(Boolean).join(' · ')};
      });
  }
  window.TmuxTranslateTargets={targets:()=>agentTargets(true),search:searchHandoffPanes};
  window.TmuxHandoff.setup({
    api, selected:()=>state.selected,searchPanes:searchHandoffPanes,
    targets:()=>agentTargets(false),
    openTarget:(id,text)=>{
      if(!state.panes.some(p=>p.id===id)) throw new Error('目标已关闭');
      if(text && state.drafts.get(id)?.trim()) throw new Error('目标已有草稿，请先处理目标草稿');
      selectPane(id,{mode:'chat'});
      if(text){
        input.value=text;
        state.drafts.set(id,text);
        input.dispatchEvent(new Event('input',{bubbles:true}));
      }
    },
    closeMenu:()=>openModelMenu(false), toast,
    hosts:()=>state.hosts.filter(h=>h.kind!=='chat'&&!isMuseHost(h)&&!isWorkBuddyHost(h))
      .map(h=>({id:h.id,name:h.name||h.id})),
    sourceInfo:()=>{const pane=state.panes.find(p=>p.id===state.selected);
      return pane?{hostId:pane.host_id||'localhost',path:pane.path||''}:null;},
    createSession:(hostId,cb,sourceId)=>{state.handoffCreate=cb;
      const sourcePane=state.panes.find(p=>p.id===sourceId);
      // Default to the source path on the source host; on
      // another host leave the path empty rather than
      // borrowing an unrelated pane's directory.
      const path=sourcePane&&(sourcePane.host_id||'localhost')===hostId
        ?(sourcePane.path||''):'';
      openSessionDialog(hostId,path);}
  });
  $('model-toggle').onclick=()=>{if(harnessPane(state.selected)&&!selectedCaps().model_switch)return;const open=$('model-menu').hidden;openModelMenu(open);if(open)loadPaneModels(state.selected);};$('model-filter').oninput=event=>filterModels(event.target.value);document.addEventListener('click',event=>{if($('model-menu').hidden)return;const wrap=$('model-pick-wrap');if(!wrap.contains(event.target))openModelMenu(false);});document.addEventListener('keydown',event=>{if(event.key==='Escape'&&!$('model-menu').hidden){openModelMenu(false);if(composerPlus.offsetWidth)composerPlus.focus({preventScroll:true});}});$('route-switch').onclick=cycleRoute;paintRoute(currentRoute());window.addEventListener('tmux-route-change',()=>paintRoute(currentRoute()));$('pane-close').onclick=()=>openPaneCloseDialog();$('pane-close-cancel').onclick=()=>$('pane-close-dialog').close();$('pane-close-confirm').onclick=()=>closeSelectedPane();$('refresh').onclick=()=>{if(state.selected&&state.mode==='chat')refreshTranscript(state.selected,{force:true,refresh:true});loadPanes(true);};$('menu').onclick=openSidebar;$('sidebar-close').onclick=closeSidebar;$('drawer-backdrop').onclick=closeSidebar;$('chat-mode').onclick=()=>setMode('chat');$('terminal-mode-button').onclick=()=>setMode('terminal');$('fullscreen').onclick=toggleFullscreen;$('share-button').onclick=()=>{$('share-result').textContent='';$('share-slug').value=`share-${Date.now().toString(36)}`;$('share-allow-input').checked=true;$('share-allow-model').checked=false;$('share-allow-model').disabled=!selectedCaps().model_switch;$('share-allow-terminal').disabled=!selectedCaps().terminal;$('share-allow-terminal').checked=false;$('share-dialog').showModal();};$('share-cancel').onclick=()=>$('share-dialog').close();$('share-form').onsubmit=createShare;document.addEventListener('fullscreenchange',syncFullscreen);document.addEventListener('visibilitychange',()=>{
    clearTimeout(state.hiddenTimer);
    if(state.mode!=='terminal' || !state.selected)return;
    if(document.hidden){
      state.hiddenTimer=setTimeout(()=>{
        if(document.hidden && state.mode==='terminal')closeConnections(true);
      },15000);
    } else if(!state.termWs)connectTerminal(state.selected,true);
  });window.addEventListener('beforeunload',closeConnections);document.addEventListener('keydown',e=>{if(e.key==='Escape'){if($('sidebar').classList.contains('open'))closeSidebar();else if(fullscreenApp().classList.contains('page-full'))toggleFullscreen();}});
  send.onclick=()=>{
    // Dispatch the displayed action. A file-only message still has content.
    if(send.dataset.mode==='stop'){
      if(agentWorking()&&!input.value.trim()&&!composerFiles?.count())stopAgent();
      return;
    }
    sendInput();
  };
  input.addEventListener('focus',()=>{setComposing(true);refreshInputComplete(false);});input.addEventListener('blur',()=>setTimeout(()=>setComposing(keyboardWanted()),120));input.oninput=()=>{syncSendButton();sizeChatInput();if(state.selected)state.drafts.set(state.selected,input.value);refreshInputComplete(true);};input.onkeydown=e=>{
    // 补全弹窗打开时，方向键/Enter/Tab/Esc 归补全；Esc 只关弹窗，不停 agent。
    if(!completeOpen && completeMatch && e.key==='Escape'){e.preventDefault();completeSuppressed=true;closeInputComplete();return;}
    if(e.isComposing || e.keyCode===229)return;
    if(!completeOpen && !completeSuppressed && e.key==='Tab' && !e.shiftKey)refreshInputComplete(false);
    if(completeOpen){
      if(e.key==='Escape'){e.preventDefault();completeSuppressed=true;closeInputComplete();return;}
      if(e.key==='ArrowDown'){e.preventDefault();completeMove(1);return;}
      if(e.key==='ArrowUp'){e.preventDefault();completeMove(-1);return;}
      if((e.key==='Enter'&&!e.shiftKey&&!e.isComposing)||(e.key==='Tab'&&!e.shiftKey)){e.preventDefault();acceptInputComplete(completeItems[completeIndex]);return;}
    }
    if(e.key==='Escape'&&taskRecipients.has(state.selected)){e.preventDefault();$('task-recipient').click();return;}
    if(e.key==='Escape'&&state.mode==='chat'&&state.selected&&agentWorking()){e.preventDefault();stopAgent();return;}
    if(e.key!=='Enter'||e.shiftKey||e.isComposing||isMobile())return;e.preventDefault();sendInput();};
  // 光标移动（方向键/鼠标点选）也可能移进或移出一个 @ / / 词：跟着刷新；
  // mousedown 抢在 blur 之前接住点选，否则输入框一失焦弹窗就没了。
  input.addEventListener('keyup',()=>refreshInputComplete(false));
  input.addEventListener('click',()=>refreshInputComplete(false));
  input.addEventListener('blur',()=>closeInputComplete());
  document.addEventListener('click',event=>{if(!completeOpen)return;const box=$('input-complete');if(box&&!box.contains(event.target)&&event.target!==input)closeInputComplete();});
  {const box=$('input-complete');
  if(box){box.addEventListener('mousedown',event=>{const item=event.target.closest('[data-complete-index]');if(item)event.preventDefault();});
  box.addEventListener('click',event=>{const item=event.target.closest('[data-complete-index]');if(item)acceptInputComplete(completeItems[Number(item.dataset.completeIndex)]);});
  box.addEventListener('mousemove',event=>{const item=event.target.closest('[data-complete-index]');if(!item)return;const next=Number(item.dataset.completeIndex);box.dataset.navigated='1';if(next!==completeIndex){completeIndex=next;paintCompleteSelection();}});}}scroll.onscroll=()=>{
    advanceRelayHistory();
    syncReaderPosition();
    if (bottomSwipeUntil && performance.now() < bottomSwipeUntil && atBottom()) {
      bottomSwipeUntil = 0;
      restoreChatNavigation();
    }
    if(scroll.scrollTop<32&&state.hasMore&&state.beforeCursor&&!state.loadingEarlier&&!state.stick&&state.transcriptLimit<TRANSCRIPT_PAGE_MAX&&scroll.scrollHeight>scroll.clientHeight+32)loadEarlier();
  };
  function chatNavigationHidden() {
    return state.mode === 'chat' && isMobile() && $('main').closest('.app').classList.contains('mobile-chat-compact');
  }
  function restoreChatNavigation() {
    if (!chatNavigationHidden()) return;
    $('main').closest('.app').classList.remove('mobile-chat-compact');
    if (document.activeElement === input) input.blur();
    setComposing(false);
  }
  function openChatSidebar() {
    openSidebar();
    $('sidebar-close').focus({preventScroll:true});
  }
  $('chat-corner-menu').onclick = openChatSidebar;

  let navTouch = null;
  let bottomSwipeUntil = 0;
  scroll.addEventListener('touchstart', event => {
    navTouch = null;
    bottomSwipeUntil = 0;
    if (event.touches.length !== 1 || !chatNavigationHidden() ||
        event.target.closest('a,button,input,textarea,select,summary,pre,table,[contenteditable],#live-tail') ||
        !window.getSelection()?.isCollapsed) return;
    const touch = event.touches[0];
    navTouch = {x:touch.clientX, y:touch.clientY};
  }, {passive:true});
  scroll.addEventListener('touchcancel', () => {navTouch = null;}, {passive:true});
  scroll.addEventListener('touchend', event => {
    const start = navTouch;
    navTouch = null;
    if (!start || event.touches.length || !chatNavigationHidden() || !window.getSelection()?.isCollapsed) return;
    const touch = event.changedTouches[0];
    const dx = touch.clientX - start.x, dy = touch.clientY - start.y;
    if (start.x >= 16 && start.x <= 64 && dx >= 60 && dx > Math.abs(dy) * 1.5) {
      openChatSidebar();
    } else if (Math.abs(dy) >= 32 && Math.abs(dy) > Math.abs(dx) * 1.5) {
      if (dy > 0 || atBottom()) restoreChatNavigation();
      else bottomSwipeUntil = performance.now() + 1000;
    }
  }, {passive:true});
  const jumpButton = $('jump');
  // WebKit emits a focus-moving compatibility mousedown after a touch ends.
  jumpButton.addEventListener('mousedown', event => {
    if (event.button === 0) event.preventDefault();
  });
  jumpButton.onclick = event => {
    const keyboard = event.detail === 0 && document.activeElement === jumpButton;
    if (relayView?.pending || relayView?.history) { leaveRelayView(); renderTranscriptNow(); }
    state.stick = true;
    scroll.scrollTop = scroll.scrollHeight;
    jumpButton.style.display = 'none';
    if (keyboard) {
      const destination = $('transcript-messages').lastElementChild || scroll;
      if (!destination.hasAttribute('tabindex')) destination.tabIndex = -1;
      destination.focus({preventScroll:true});
    }
  };
  syncDrawerInteraction();
  window.addEventListener('pageshow',syncDrawerInteraction);
  matchMedia('(max-width:760px)').addEventListener('change',syncDrawerInteraction);
  window.addEventListener('resize',()=>{handleVisualViewportChange();if(!isMobile()){$('sidebar').classList.remove('open');document.querySelector('.app').classList.remove('mobile-composing','mobile-chat-compact');}fitCapture();scheduleTerminalFit();});if(window.visualViewport){visualViewport.addEventListener('resize',handleVisualViewportChange);visualViewport.addEventListener('scroll',handleVisualViewportChange);}useEditableCapture();setupTerminalControls();setupTerminalInput();setupFiles();setupGitPanel();setupQueueStrip();setupPanePreview();// 侧栏每次进控制台都从会话列表开始：文件面板是"我要看文件"这个动作的结果，不是一个
// 会跨页面加载记住的偏好。以前这里会读 localStorage，于是你上次开着文件面板，之后每次
// 进 chat（主页卡片、多窗口、直接链接）侧栏都先弹文件管理，看起来像是随机的。
try{localStorage.removeItem('tmux-files-mode');}catch{}syncVisualViewport();if(localStorage.getItem('tmux-sidebar-collapsed')==='1'&&!isMobile())document.querySelector('.app').classList.add('sidebar-collapsed');
  (function restoreConsoleLocation(){
    const initialParams=new URLSearchParams(location.search);
    if(['new','1'].includes(initialParams.get('projects'))&&!initialParams.has('pane')){
      setProjectView(true);
      openSidebar();
      if(initialParams.get('projects')==='new'){
        initialParams.set('projects','1');
        history.replaceState(history.state,'','/?'+initialParams.toString());
        openProjectEditor();
      }
      return;
    }
    relayView=relayLocation(initialParams);
    const requestedMode=relayView?'chat':initialParams.get('mode');
    state.wantedMode=['chat','terminal'].includes(requestedMode)?requestedMode:null;
    const wanted=(initialParams.get('pane')||localStorage.getItem('tmux-last-pane')||'').trim();
    state.wantedPane=wanted||null;
  })();
  // 「最近」块现在是三个页面共用的一份实现（assets/recents.js）
  if(window.TmuxRecents){
    TmuxRecents.mount({
      loadProjects: ensureMentionProjects,
      onPick: openSidebarPane,
      hideWhenFiles: true,
      // 名字先到的是「最近/收藏」，pane 标题后到：任一边更新都重画一次顶栏
      onNames: () => {
        if(projectEdit?.group&&projectEdit.ready){projectEdit.index=null;renderGroupEditor(projectEdit);}
        const id = state.selected;
        if (!id) { paintChatLanding(); return; }
        const p = state.panes.find(x => x.id === id);
        if (!p) return;
        paintChatTitle();
        renderWorkspaceTabs();
      },
    });
    TmuxRecents.setHosts(state.hosts);
    setupRecentPreview();
  }
  // 从「服务器管理」按返回设置回来：?settings=1 直接把设置打开，参数从地址里抹掉
  (function openSettingsFromQuery(){
    let wanted=false;
    try{wanted=new URLSearchParams(location.search).get('settings')==='1';}catch{}
    if(!wanted)return;
    replaceConsoleQuery(params=>params.delete('settings'));
    const attempt=(tries)=>{
      if(window.TmuxSettings&&TmuxSettings.open){TmuxSettings.open();return;}
      if(tries>0)setTimeout(()=>attempt(tries-1),120);
    };
    attempt(20);
  })();
  loadImportedChats();
  window.addEventListener('pageshow',event=>{if(event.persisted)loadImportedChats();});
  paintCachedHosts();state.serverVersion=serverVersionBaseline();loadPanes();setInterval(()=>{if(!document.hidden){loadPanes();state.versionPollRound++;if(shouldCheckVersion(state.versionPollRound,VERSION_CHECK_EVERY_ROUNDS))checkServerVersion();}},20000);
  // Plugin toggled in settings: chat host rows follow at once.
  document.addEventListener('tmuxweb:plugins-changed',()=>loadPanes());
  if(window.TmuxPrompt)TmuxPrompt.start(()=>state.mode==='chat'&&!harnessPane(state.selected)?state.selected:null,
    currentInteraction, toast, undefined, openInlineTerminal, ()=>{
      const caps=state.panes.find(p=>p.id===state.selected)?.capabilities;
      return caps?.native_form!=='view' && caps?.terminal!==false && caps?.position!==false;
    });
  $('inspect-interaction').onclick=()=>{
    if($('inspect-interaction').hidden)return;
    const afterTerminal=!$('chat-reply-panel').hidden;
    closeChatReply();
    window.TmuxPrompt?.inspect(()=>state.mode==='chat'&&!harnessPane(state.selected)?state.selected:null,'',0,afterTerminal);
  };
  setInterval(()=>{
    if(!document.hidden&&state.mode==='chat'&&state.transcripts.get(state.selected)?.toolSteps)syncStepActivity(agentWorking());
  },3000);
  setInterval(()=>{if(!document.hidden){syncNativeForm(true);refreshPaneStates();}},9000);
  // 子 agent 调用图：只在抽屉打开时轮询
  if(window.TmuxAgents)TmuxAgents.mount({getPane:()=>state.selected, findPane:ref=>{
    const normalized = String(ref || '').replace(/^localhost~(?=%)/,'').replace(/^[@#]?(\d+)$/,'#$1')
      .replace(/^([a-zA-Z][\w-]*)[:/](\d+)$/,'$1#$2');
    const pane = state.panes.find(p=>p.id === normalized || paneLabel(p) === normalized);
    return pane && {id:pane.id, label:pane.number ? paneLabel(pane) : pane.id};
  }});
  window.TmuxWorkspaceJump?.mount?.({panes:() => state.panes,titleFor:paneDisplayName,labelFor:paneLabel,
    recent:() => window.TmuxRecents?.recentIds?.() || [],selected:() => state.selected,select:selectPane});
  if(window.TmuxChatSearch)TmuxChatSearch.mount();
  // 等你回答收件箱（借鉴清单第 7 项）：亮灯历史 + 未读数，点记录跳 pane。
  if(window.TmuxNeedsYouInbox)TmuxNeedsYouInbox.start({onJump:pane=>selectPane(pane,{mode:'chat'}), api, pane:()=>state.selected, label:relayPaneLabel});
  // 从主页按铃铛过来：?inbox=1 直接把收件箱抽屉打开，参数从地址里抹掉
  (function openInboxFromQuery(){
    let wanted=false;
    try{wanted=new URLSearchParams(location.search).get('inbox')==='1';}catch{}
    if(!wanted)return;
    replaceConsoleQuery(params=>params.delete('inbox'));
    const attempt=(tries)=>{
      if(window.TmuxNeedsYouInbox&&TmuxNeedsYouInbox.open){TmuxNeedsYouInbox.open();return;}
      if(tries>0)setTimeout(()=>attempt(tries-1),120);
    };
    attempt(20);
  })();

  if('serviceWorker' in navigator)window.addEventListener('load',()=>navigator.serviceWorker.register('/sw.js').catch(()=>{}));
})();
(function initSidebarResize(){
  const KEY = 'tmux-side-w', DEFAULT = 280, MIN = 200;
  const handle = document.getElementById('side-resizer');
  const bar = document.getElementById('sidebar');
  if(!handle || !bar) return;
  const root = document.documentElement;
  const clamp = width => Math.max(MIN, Math.min(Math.min(640, Math.round(window.innerWidth * 0.6)), Math.round(width)));
  const apply = (width, save) => {
    const value = clamp(width);
    root.style.setProperty('--side-w', value + 'px');
    if(save){try{localStorage.setItem(KEY, String(value));}catch{}}
  };
  let saved = 0;
  try{saved = parseInt(localStorage.getItem(KEY) || '', 10);}catch{}
  if(saved) apply(saved, false);
  let dragging = false, startX = 0, startWidth = 0;
  handle.addEventListener('pointerdown', event => {
    if(event.button !== 0) return;
    event.preventDefault();
    dragging = true;
    startX = event.clientX;
    startWidth = bar.getBoundingClientRect().width;
    handle.setPointerCapture(event.pointerId);
    document.body.classList.add('resizing');
  });
  handle.addEventListener('pointermove', event => {
    if(dragging) apply(startWidth + (event.clientX - startX), false);
  });
  const finish = event => {
    if(!dragging) return;
    dragging = false;
    if(event && event.pointerId != null && handle.hasPointerCapture(event.pointerId)) handle.releasePointerCapture(event.pointerId);
    document.body.classList.remove('resizing');
    apply(bar.getBoundingClientRect().width, true);
  };
  handle.addEventListener('pointerup', finish);
  handle.addEventListener('pointercancel', finish);
  handle.addEventListener('dblclick', () => apply(DEFAULT, true));
  window.addEventListener('resize', () => apply(bar.getBoundingClientRect().width, false));
})();

