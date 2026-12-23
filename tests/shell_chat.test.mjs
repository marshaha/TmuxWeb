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
    {kind:'command',text:'sudo id'},{kind:'output',text:'[sudo] password for demo:'}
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
