// Muse account sidebar (Web): account chat-host rows
// (id "muse-account:<account_id>", icon "muse"), account-native
// sessions (mode "account"), and the new-chat mode picker
// (virtual / account-native with account select / Side Chat).
// Run with: node --test tests/js/muse-account-sidebar.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';

const root = path.join(path.dirname(new URL(import.meta.url).pathname),
  '..', '..');
const sources = {
  console: fs.readFileSync(
    path.join(root, 'web', 'assets', 'console-app.js'), 'utf8'),
  shell: fs.readFileSync(
    path.join(root, 'web', 'assets', 'shell.js'), 'utf8'),
};

function grab(source, name) {
  const start = source.indexOf('  function ' + name + '(');
  assert.notEqual(start, -1, `missing function ${name}`);
  let depth = 0;
  for (let i = source.indexOf('{', start); i < source.length; i += 1) {
    if (source[i] === '{') depth += 1;
    else if (source[i] === '}') {
      depth -= 1;
      if (!depth) return source.slice(start, i + 1);
    }
  }
  throw new Error(`unbalanced ${name}`);
}

for (const [page, source] of Object.entries(sources)) {
  const {isMuseAccountHost, museAccountIdOf, museSessionBody,
    museAccountOptions} = new Function(
    grab(source, 'isMuseAccountHost')
    + grab(source, 'museAccountIdOf')
    + grab(source, 'museSessionBody')
    + grab(source, 'museAccountOptions')
    + 'return {isMuseAccountHost, museAccountIdOf, museSessionBody,'
    + ' museAccountOptions};')();

  test(`${page}: account host rows are recognised by id or icon+account_id`, () => {
    assert.equal(isMuseAccountHost(
      {id: 'muse-account:acct-1', icon: 'muse', account_id: 'acct-1'}), true);
    assert.equal(isMuseAccountHost(
      {id: 'muse-account:acct-1'}), true);
    assert.equal(isMuseAccountHost(
      {id: 'chat-acct', icon: 'muse', account_id: 'acct-2'}), true);
    assert.equal(isMuseAccountHost({id: 'muse:juyan'}), false);
    assert.equal(isMuseAccountHost({id: 'muse'}), false);
    assert.equal(isMuseAccountHost({id: 'localhost', icon: 'muse'}), false);
    assert.equal(isMuseAccountHost(null), false);
  });

  test(`${page}: account id comes from account_id, else the row id`, () => {
    assert.equal(museAccountIdOf(
      {id: 'muse-account:acct-1', account_id: 'acct-1'}), 'acct-1');
    assert.equal(museAccountIdOf({id: 'muse-account:acct-9'}), 'acct-9');
    assert.equal(museAccountIdOf({id: 'muse:juyan'}), '');
    assert.equal(museAccountIdOf(null), '');
  });

  test(`${page}: session bodies follow the server contract`, () => {
    assert.deepEqual(museSessionBody('account', 'juyan', 'acct-1'),
      {mode: 'account', account_id: 'acct-1'});
    assert.deepEqual(museSessionBody('virtual', 'juyan', ''),
      {muse_id: 'juyan', mode: 'virtual'});
    assert.deepEqual(museSessionBody('virtual', '', ''),
      {mode: 'virtual'});
  });

  test(`${page}: account options dedupe and keep the preset selectable`, () => {
    assert.deepEqual(museAccountOptions(
      [{id: 'acct-1', name: '主账号'}, {id: 'acct-1', name: 'dup'},
       {id: 'acct-2'}, {name: 'no id'}, null], '', ''),
      [{id: 'acct-1', name: '主账号'}, {id: 'acct-2', name: 'acct-2'}]);
    // clicked from an account group whose list read failed: the
    // preset account is still offered, first.
    assert.deepEqual(museAccountOptions([], 'acct-7', '账号七'),
      [{id: 'acct-7', name: '账号七'}]);
    assert.deepEqual(museAccountOptions(
      [{id: 'acct-7', name: '账号七'}], 'acct-7', '账号七'),
      [{id: 'acct-7', name: '账号七'}]);
  });

  test(`${page}: picker, icon and grouping markers are wired`, () => {
    for (const marker of [
      '账号原生', '选择账号', '/api/muse/accounts',
      'data-muse-account-id', 'muse-mode-badge', 'muse-host-icon',
      'MUSE_ICON_SVG', 'muse-sparkle-web',
      // the pre-existing modes stay available
      '虚拟会话', 'Side Chat', '/api/muse/channels',
    ]) assert.ok(source.includes(marker), `${page} missing ${marker}`);
  });
}

test('console: account sessions keep account attribution for chat reuse', () => {
  assert.ok(sources.console.includes(
    'account_id:p.account_id||museAccountIdOf(host)'));
  assert.ok(sources.console.includes("'muse-account:'+accountId"));
});
