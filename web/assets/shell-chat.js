// Only server-verified prompts can be answered, always with an explicit submit.
(() => {
  const shells = /^(?:bash|bsh|zsh|sh|ash|dash|ksh|fish|bsd-csh|csh|tcsh|pwsh|powershell)(?:\.exe)?$/i;
  const front = command=>String(command||'').split('/').pop().replace(/^-/,'').toLowerCase();
  const programs = /^(?:sudo|doas|su|ssh|scp|rsync|git|apt|apt-get|brew|dnf|yum|pip3?|python3?|node|npm|pnpm|yarn|cargo|make|curl|wget|docker|kubectl|tar|cp|mv|rm|cat|grep|tail|sleep|env|xargs|tee|less|gpg|openssl)$/;
  const prefix = /^(?:\([^()\n]{1,48}\)[ \t]+){0,3}/;
  const identified = /^(?:[\w.-]+@[\w.-]+(?:[: ][^$#%>\n]{0,160})?|\[[^\]\n]{1,120}@[^\]\n]{1,120}\]|PS [A-Za-z]:\\[^>\n]{0,160})[ \t]?[$#%>](?=[ \t]|$)/;
  const short = /^([$%❯])(?=[ \t]|$)/;
  const ohMyZsh = /^➜[ \t]+\S{1,120}(?:[ \t]+git:\([^)]{1,80}\))?(?:[ \t]+✗)?(?=[ \t]|$)/;

  function prompt(line, job='') {
    const env = line.match(prefix)[0];
    const body = line.slice(env.length);
    const special = job==='java'||job==='bsh' ? body.match(/^bsh\s+%(?=\s|$)/) :
      /^(?:bsd-csh|tcsh|csh)$/.test(job) ? body.match(/^(?:[\w.-]{1,64})?([>%])(?=\s|$)/) :
      /^(?:bash|sh|bsh)$/.test(job) ? body.match(/^(?:ba|b)?sh-\d+(?:\.\d+){1,3}[$#](?=\s|$)/) : null;
    if (job==='java'&&!special) return null;
    const match = special || body.match(identified) || body.match(ohMyZsh) || body.match(short);
    if (!match) return null;
    const end = env.length + match[0].length;
    return {end, family: match[1] || 'named', command:line.slice(end).trimStart()};
  }

  // Two-line zsh themes put identity, cwd and a changing clock above the
  // editable line. A header is metadata only when the next line is a prompt.
  const location = /^(?:[#%❯]\s+)?([\w.-]{1,64})\s*@\s*([\w.-]{1,128})(?:\s+in\s+|:\s*|\s+)((?:~|\/|[A-Za-z]:\\).{0,1024}?)(?:\s+\[((?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?)\])?$/;
  function header(line) {
    if (!line || line.length>1400) return '';
    const match=line.trimEnd().replace(prefix,'').match(location);
    if (!match || /[$#%❯>](?:\s|$)/.test(match[3])) return '';
    const [,user,host,path,clock]=match;
    return user+'@'+host+' · '+path+(clock?' · '+clock:'');
  }

  function parse(command, text, cursor) {
    const job=front(cursor?.command || command);
    const shell=shells.test(job)||job==='java';
    if (!shell && !programs.test(job)) return null;
    const raw=text.replace(/\r\n?/g,'\n').split('\n');
    if (raw.at(-1)==='') raw.pop(); // trailing capture-pane newline
    const height=raw.length;
    while (raw.length && !raw.at(-1).trim()) raw.pop();
    const lines=raw.map(line=>line.trimEnd());
    const prompts=lines.map((line,i)=>{
      const p=prompt(line,job);
      const context=i && (p?.family!=='named') && header(lines[i-1]);
      if (context && (p || /^#(?:\s|$)/.test(line))) {
        return {family:'paired', context, end:p?.end||1, command:p?p.command:line.slice(1).trimStart()};
      }
      return p;
    });
    // Repeated headers are stronger evidence than bare "$ example" in output.
    const paired=prompts.filter(p=>p?.family==='paired').length;
    const family=paired?'paired':prompts.some(p=>p?.family==='named')?'named':prompts.find(Boolean)?.family;
    if (!family) return null;
    const matches=prompts.filter(p=>p?.family===family);
    if (!shell && !paired && !matches.some(p=>family==='named' ||
        front(p.command.split(/\s+/,1)[0])===job) && matches.filter(p=>p.command).length<2) return null;
    const blocks=[];
    let start=0, commands=0;
    function output(end) {
      const body=lines.slice(start,end).join('\n');
      if (body.trim()) blocks.push({kind:'output',text:body});
    }
    prompts.forEach((p,i)=>{
      if (p?.family!==family && !(paired && p?.family==='named')) return;
      output(p.context?i-1:i);
      const last=i===lines.length-1;
      const atInput=last && shell && (p.context || family==='named' || matches.length>=2 || !p.command) &&
        cursor?.below===height-i-1 && Number.isInteger(cursor.x) && cursor.x>=p.end &&
        (p.command || cursor.x<=raw[i].length);
      const context=p.context || (p.family==='named' && p.command ? lines[i].slice(0,p.end).trimEnd() : '');
      const meta=context?{context}:{};
      if (atInput) {
        blocks.push({kind:p.command?'draft':'ready',text:p.command||lines[i],...meta});
      } else if (p.command) {
        blocks.push({kind:'command',text:p.command,...meta});
        commands++;
      } else if (last) {
        blocks.push({kind:'prompt',text:lines[i],...meta});
      }
      start=i+1;
    });
    output(lines.length);
    const active=['ready','draft'].includes(blocks.at(-1)?.kind);
    return (commands || active) && blocks.length<=500 ? blocks : null;
  }

  // Passive hints only. A static screen or a historical prompt is not a signal.
  function interaction(text) {
    const tail=text.trimEnd();
    const line=tail.slice(tail.lastIndexOf('\n')+1).trim();
    if (!line || line.length>300 || prompt(line)) return '';
    if (/(?:password|passwd|passphrase|passcode|secret|token|verification code|api[ _-]?key|private key|\b(?:otp|pin|2fa|mfa)\b|密码|密碼|口令|密钥|密鑰|金鑰|验证码|驗證碼).*[:：]$/i.test(line)) return 'password';
    if (/^(?:\[sudo\]\s*)?(?:password(?: for [^:\n]+)?|[^\s]+['’]s password|enter passphrase(?: for key [^\n]+)?|(?:请输入)?(?:[^：:\s]+的)?(?:密码|密碼)|[^:\n]{1,80} (?:的密码|的密碼))\s*[:：]$/i.test(line)) return 'password';
    if (/(?:\[(?:y\/n|yes\/no)\]|\((?:y\/n|yes\/no(?:\/\[fingerprint\])?)\))\s*[?？:：]?$/i.test(line)) return 'confirm';
    if (/^(?:press (?:the )?(?:enter|return|any key) to (?:continue|proceed|exit)|按(?:下)?(?:回车|回車|任意键|任意鍵)(?:键|鍵)?(?:继续|繼續|退出))[ .…:：]*$/i.test(line)) return 'continue';
    return '';
  }

  function element(tag, name, text) {
    const el = document.createElement(tag);
    if (name) el.className=name;
    if (text!=null) el.textContent=text;
    return el;
  }

  function highlight(code, text, budget) {
    // Do not interpret output as HTML, Markdown, links or executable commands.
    const tokens = /"[^"\n]*"|'[^'\n]*'|&&|\|\||[|;<>]|[^\s"'|;&<>]+|\S/g;
    let from=0, first=true;
    for (const match of text.matchAll(tokens)) {
      if (!budget.left) break;
      const word=match[0];
      const op=/^[|;&<>]/.test(word);
      const kind=op?'op':first?'bin':/^['"]/.test(word)?'str':/^--?\w/.test(word)?'flag':'';
      first=op;
      if (!kind) continue;
      if (from<match.index) code.append(text.slice(from,match.index));
      code.append(element('span','sh-'+kind,word));
      from=match.index+word.length;
      budget.left--;
    }
    if (from<text.length) code.append(text.slice(from));
  }

  function blockNode(block, budget) {
    if (['prompt','ready','draft'].includes(block.kind)) {
      const line=element('div','shell-prompt');
      if(block.context)line.append(element('div','shell-context',block.context));
      line.append(block.kind==='draft'?'编辑中 · '+block.text:block.text);
      return line;
    }
    const cmd=block.kind==='command';
    const article=element('article','chat-message '+(cmd?'user':'assistant'));
    article.setAttribute('aria-label',cmd?'Shell 命令':'终端输出');
    const body=element('div',cmd?'chat-bubble':'assistant-body');
    const pre=element('pre');
    const code=element('code');
    if (cmd) highlight(code,block.text,budget);
    else code.textContent=block.text;
    pre.append(code);
    if (block.context) body.append(element('div','shell-context',block.context));
    body.append(pre);
    article.append(body);
    return article;
  }

  function answerCard(question, submit) {
    const box=element('fieldset','shell-answer');
    box.append(element('legend','',question.label));
    const controls=element('div','shell-answer-controls');
    const send=element('button','shell-confirm',question.kind==='continue'?'按回车继续':'确认提交');
    send.type='button';
    let value='';
    const status=element('span','shell-answer-status');
    status.setAttribute('role','status');
    if(question.kind==='confirm'){
      send.disabled=true;
      for(const [v,title] of [['y','是 (Y)'],['n','否 (N)']]){
        const label=element('label'), choice=element('input');
        choice.type='radio';choice.name='shell-choice';choice.value=v;
        choice.onchange=()=>{value=v;send.disabled=false;};
        label.append(choice,title);
        controls.append(label);
      }
    }else if(question.kind==='text'){
      send.disabled=true;
      const entry=element('input','shell-answer-input');
      entry.type='text';entry.maxLength=128;entry.autocomplete='off';
      entry.placeholder='普通文本，请勿输入密码';
      entry.setAttribute('aria-label',question.label);
      entry.oninput=()=>{
        value=entry.value;
        const valid=/^[\p{L}\p{N}_ .@+/-]+$/u.test(value);
        send.disabled=!valid||!value.trim();
        status.textContent=value&&!valid?'仅支持普通文字、数字或路径':'';
      };
      controls.append(entry);
    }
    send.onclick=async()=>{
      if(box.disabled||send.disabled||!box.isConnected)return;
      box.disabled=true;
      status.textContent='提交中…';
      try{
        await submit(question.id,value);
        status.textContent='已发送，等待画面更新';
      }catch(error){
        status.textContent=error.status===409?'画面已变化，请核对终端':
          error.status===403?'没有输入权限':'未确认提交，请核对终端';
      }
    };
    controls.append(send);
    box.append(controls,status);
    return box;
  }

  function create(term, renderRaw, fit, submit) {
    const frame=term.parentElement;
    const shell=frame.parentElement;
    const header=shell.querySelector('.agent-label');
    const toggle=element('button','shell-toggle');
    toggle.type='button';
    const chat=element('section','shell-chat');
    chat.setAttribute('aria-label','终端画面中的命令与输出');
    header.append(toggle);
    frame.before(chat);
    let card=null, questionId=null;
    function dismiss(){
      card?.remove();card=null;questionId=null;
    }
    let snapshot=null, foreground=null, caret='', previous=[], blocks=null, raw=false;

    function reset() {
      dismiss();
      snapshot=null;previous=[];blocks=null;raw=false;
      chat.replaceChildren();
      term.textContent='';
      frame.hidden=false;
      chat.hidden=toggle.hidden=true;
    }

    function render() {
      const structured=!!blocks&&!raw;
      toggle.hidden=!blocks;
      toggle.textContent=structured?'查看原文':'对话显示';
      frame.hidden=structured;
      if(card)card.hidden=raw;
      chat.hidden=!structured;
      if (!structured) {
        if (previous.length) {chat.replaceChildren();previous=[];}
        renderRaw(snapshot);
        fit();
        return;
      }
      if (term.firstChild) term.textContent='';
      // Preserve the stable prefix, including selection in earlier output.
      let i=0;
      while (i<previous.length && i<blocks.length &&
             previous[i].kind===blocks[i].kind && previous[i].text===blocks[i].text &&
             previous[i].context===blocks[i].context) i++;
      while (chat.childElementCount>i) chat.lastElementChild.remove();
      const fragment=document.createDocumentFragment();
      for (;i<blocks.length;i++) fragment.append(blockNode(blocks[i],{left:8}));
      chat.append(fragment);
      previous=blocks;
    }
    toggle.onclick=()=>{raw=!raw;render();};
    reset();
    return {reset, dismiss, get inputState(){return blocks?.at(-1)?.kind;}, paint(command, text, plain, cursor) {
      const q=cursor?.question;
      const actionable=submit && !cursor?.sensitive && interaction(plain)!=='password' &&
        (!window.TmuxShare || window.TmuxShare.grants?.includes('input')) &&
        ['text','continue','confirm'].includes(q?.kind) && typeof q.label==='string' &&
        q.label.length<=160 && /^[a-f0-9]{64}$/.test(q.id) && plain.trimEnd().split('\n').at(-1)===q.label;
      const id=actionable?q.id:null;
      const key=cursor?[cursor.x,cursor.below,cursor.command].join(':'):'';
      if (snapshot===text && foreground===command && key===caret && id===questionId) return false;
      caret=key;
      foreground=command;
      snapshot=text;
      blocks=parse(command,plain,cursor);
      if(questionId!==id){
        dismiss();
        if(id){
          card=answerCard(q,submit);
          questionId=id;
          frame.after(card);
        }
      }
      if(card && blocks?.at(-1)?.kind==='output'){
        const tail=blocks.at(-1);
        tail.text=tail.text.slice(0,-q.label.length).trimEnd();
        if(!tail.text)blocks.pop();
      }
      render();
      return true;
    }};
  }
  window.TmuxShellChat={parse,interaction,create};
})();
