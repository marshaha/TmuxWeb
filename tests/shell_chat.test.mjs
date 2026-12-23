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
