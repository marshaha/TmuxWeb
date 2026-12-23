import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
const scope = {};
new Function('window',fs.readFileSync(new URL('../web/assets/shell-chat.js', import.meta.url),'utf8'))(scope);
const {parse}=scope.TmuxShellChat;

test('plain prompts keep output, comments and leading whitespace separate',()=>{
  assert.deepEqual(parse('zsh','login\n$ pwd\n/tmp\n# note\n$ ls -a\n  a\n$   \n'),[
    {kind:'output', text:'login'},{kind:'command', text:'pwd'},
    {kind:'output', text:'/tmp\n# note'},{kind:'command',text:'ls -a'},
    {kind:'output',text:'  a'},{kind:'prompt',text:'$'}
  ]);
});

test('named bash, zsh, fish and pwsh prompts retain the command',()=>{
  for (const [cmd,head] of [['bash','(base) user@host:~/app$'],['zsh','user@mac project %'],
      ['-zsh','➜  demo git:(main) ✗'],['/bin/bash','[root@host repo]#'],['fish','user@host ~/a>'],
      ['pwsh','PS C:\\Dev>'],['zsh','❯'],['zsh','%']]){
    const rows=parse(cmd,head+' echo 1\r\n1\r\n'+head+' ');
    if (head.includes('@')) assert.equal(rows[0].context,head);
    assert.deepEqual(rows.map(r=>r.text),['echo 1','1',head],head);
  }
  assert.equal(parse('bash','a@b:~$ cat docs\n$ example\na@b:~$')[1].text,'$ example');
});

test('unsupported foreground apps, uncertain prompts and huge histories fall back to raw',()=>{
  for(const [cmd,text] of [['vim','$ command'],['codex','❯ help'],['sh','# Heading\n> quoted'],
      ['zsh','123% complete\n% '],['bash','output only'],['sh','$'],['sh','$ x\nresult\n'.repeat(300)]])
    assert.equal(parse(cmd,text),null);
});

test('foreground job keeps shell history but a lone example is insufficient',()=>{
  const screen='# demo @ host in ~ [12:34:56]\n$ sudo id\n[sudo] password for demo: ';
  assert.deepEqual(parse('sudo',screen).slice(-2),[
    {kind:'command',text:'sudo id',context:'demo@host · ~ · 12:34:56'},{kind:'output',text:'[sudo] password for demo:'}
  ]);
  assert.equal(parse('git','Usage\n$ example'),null);
  assert.equal(parse('vim',screen),null);
  assert.equal(parse('ssh','demo@host:~$ ssh target\nPassword:')[0].text,'ssh target');
});

test('passive prompts only inspect the final nonblank line',()=>{
  const {interaction}=scope.TmuxShellChat;
  for(const line of ['[sudo] password for demo:','[sudo] demo 的密码：',"demo@host's password:",'Enter passphrase for key /tmp/test:']){
    assert.equal(interaction('history\n'+line+' \n\n'),'password',line);
    assert.equal(interaction(line+'\n$ '),'');
  }
  for (const line of ['Continue? [Y/n]','Are you sure (yes/no/[fingerprint])?'])
    assert.equal(interaction(line),'confirm');
  assert.equal(interaction('Press ENTER to continue...'),'continue');
  for (const text of ['$ echo Password:', 'Password: incorrect','[y/N]\nDone', 'running','output [y/n] more',''])
    assert.equal(interaction(text),'');
});

test('two-line headers bind to the next command, not the previous output',()=>{
  const text='# demo @ gpu in ~/workspace [15:59:22]    \n$ cat docs   \n$ example\n# heading\n'+
             'demo@gpu:/tmp/中文 目录 [16:00]\n% pwd\n/tmp/中文 目录\n# demo @ gpu in / [16:01:00]\n$   \n  \n';
  const rows=parse('zsh',text,{x:2,below:1,command:'zsh'});
  assert.deepEqual(rows.map(row=>row.kind),['command','output','command','output','ready']);
  assert.equal(rows[0].context,'demo@gpu · ~/workspace · 15:59:22');
  assert.equal(rows[1].text,'$ example\n# heading');
  assert.equal(rows[2].context,'demo@gpu · /tmp/中文 目录 · 16:00');
  assert.equal(rows[4].context,'demo@gpu · / · 16:01:00');
});

test('terminal cursor distinguishes an editable line from submitted history',()=>{
  const head='# demo @ gpu in ~ [12:34:56]\n';
  const cursor={x:2,below:0,command:'zsh'};
  assert.equal(parse('sudo',head+'$ ls\n',cursor)[0].kind,'draft');
  assert.equal(parse('zsh',head+'$ \n',cursor)[0].kind,'ready');
  assert.equal(parse('zsh',head+'$ ls\n')[0].kind,'command');
  assert.equal(parse('zsh',head+'$ ls\n\n',cursor)[0].kind,'command');
  assert.equal(parse('zsh',head+'$ ls\n',{...cursor,command:'sudo'})[0].kind,'command');
  assert.equal(parse('zsh','$ example\n',cursor)[0].kind,'command');
  assert.equal(parse('zsh','$ pwd\n/tmp\n$ next',cursor).at(-1).kind,'draft');
  assert.equal(parse('zsh','# ordinary comment\n$ echo test')[0].text,'# ordinary comment');
  assert.equal(parse('zsh','user@host:~$ cat docs\n$ example\nuser@host:~$')[1].text,'$ example');
});

test('Bash, csh, tcsh and BeanShell recognize their own prompts only',()=>{
  for(const [job,head,example] of [['bash','bash-5.1$','echo hi'],['bsh','bsh %','print(7);'],
    ['java','bsh %','print(7);'],['bsd-csh','%','echo hi'],['csh','node%','echo hi'],
    ['tcsh','>','echo hi'],['sh','$','echo hi']]){
    const text=head+' '+example+'   \nhi   \n'+head+'     \n';
    const blocks=parse(job,text,{x:head.length+1,below:0,command:job});
    assert.deepEqual(blocks.map(b=>b.kind),['command','output','ready'],job);
    assert.equal(blocks[0].text,example);
  }
  assert.equal(parse('java','$ echo hi\nhi\n$ '),null);
  assert.equal(parse('bash','> quoted example\n> more'),null);
  for (const label of ['API token:', 'Enter passcode:', '请输入验证码：','SSH private key:'])
    assert.equal(scope.TmuxShellChat.interaction(label),'password');
});
