import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';

const ROOT = path.resolve(import.meta.dirname, '..');

function load() {
  const store = new Map();
  const localStorage = {
    get length() { return store.size; },
    key: index => [...store.keys()][index] ?? null,
    getItem: key => (store.has(key) ? store.get(key) : null),
    setItem: (key, value) => store.set(key, String(value)),
    removeItem: key => store.delete(key),
  };
  const context = {window: {}, localStorage, JSON, Date, console};
  context.window = context;
  vm.createContext(context);
  const code = fs.readFileSync(path.join(ROOT, 'web/assets/pane-cache.js'), 'utf8');
  vm.runInContext(code, context);
  return {cache: context.window.TmuxPaneCache, store};
}

const host = (id, panes = 2) => ({
  id, name: id, kind: 'ssh',
  panes: Array.from({length: panes}, (_, i) => ({
    id: `${id}~%${i}`, number: i, session: 'work', window: 1, window_name: 'api',
    path: '/srv', title: '', heavy: 'x'.repeat(50),
  })),
});

test('hosts 只存画树需要的字段', () => {
  const {cache} = load();
  const h = host('h1');
  h.panes[1].search_aliases = ['old#32'];
  assert.equal(cache.saveHosts([h]), true);
  const read = cache.readHosts();
  assert.equal(read.hosts.length, 1);
  assert.equal(read.hosts[0].panes.length, 2);
  assert.equal(read.hosts[0].panes[1].search_aliases[0], 'old#32');
  assert.equal(read.hosts[0].panes[0].heavy, undefined);
});

test('过期的 hosts 缓存不返回', () => {
  const {cache} = load();
  cache.saveHosts([host('h1')]);
  assert.equal(cache.readHosts(-1), null);
});

test('transcript 只留最后 40 条', () => {
  const {cache} = load();
  const messages = Array.from({length: 120}, (_, i) => ({id: String(i), role: 'user', text: 'x' + i}));
  cache.saveTranscript('%1', {messages, mtime: 1, provider: 'hermes'});
  const read = cache.readTranscript('%1');
  assert.equal(read.messages.length, 40);
  assert.equal(read.messages[39].id, '119');
});

test('条数超出上限时先丢最久没看的', () => {
  const {cache, store} = load();
  for (let i = 0; i < 20; i += 1) {
    cache.saveTranscript(`%${i}`, {messages: [{id: '1', text: 'x'}], mtime: i});
    // 让 at 递增，避免同一毫秒内排序不稳
    const key = `tmuxweb.cache.tx.%${i}`;
    const value = JSON.parse(store.get(key));
    value.at = Date.now() - 1000 + i;
    store.set(key, JSON.stringify(value));
  }
  const keys = [...store.keys()].filter(k => k.startsWith('tmuxweb.cache.tx.'));
  assert.ok(keys.length <= 12, `应保留不超过 12 条，实际 ${keys.length}`);
  assert.equal(cache.readTranscript('%19') !== null, true, '刚看的那条不能删');
  assert.equal(cache.readTranscript('%0'), null, '最久没看的先删');
});

test('clear 清掉全部', () => {
  const {cache, store} = load();
  cache.saveHosts([host('h1')]);
  cache.saveTranscript('%1', {messages: [{id: '1', text: 'x'}]});
  cache.clear();
  assert.equal([...store.keys()].length, 0);
});

test('skill snapshots keep host contexts apart, preserve empty results and clear with pane caches', () => {
  const {cache} = load();
  cache.saveSkills('local', {provider:'codex', skills:['review']});
  cache.saveSkills('remote', {provider:'hermes', skills:[]});
  assert.deepEqual(Array.from(cache.readSkills('local').skills), ['review']);
  assert.equal(cache.readSkills('remote').skills.length, 0);
  cache.saveSkills('local', null);
  assert.equal(cache.readSkills('local'), null);
  cache.clear();
  assert.equal(cache.readSkills('remote'), null);
});

test('large rows cannot bypass either budget and old copies expire', () => {
  const {cache, store}=load();
  const put=(id,text)=>cache.saveTranscript(id,{messages:[{id:'a',text}]});
  for(let n=0;n<12;n++)put('%'+n,'中'.repeat(125000));
  assert.ok([...store.values()].reduce((n,s)=>n+s.length,0)<=1024*1024);
  assert.ok(cache.readTranscript('%11'));
  assert.equal(put('%11','a'.repeat(140000)),false);
  assert.equal(cache.readTranscript('%11'),null);
  assert.equal(put('%12','data:image/png;base64,1234567890'),false);
  store.set('tmuxweb.cache.tx.%13',JSON.stringify({at:1,messages:[{id:'old'}]}));
  assert.equal(cache.readTranscript('%13'),null);
  assert.ok(!store.has('tmuxweb.cache.tx.%13'));
});
