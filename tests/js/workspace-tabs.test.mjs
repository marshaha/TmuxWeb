// Unit tests for the workspace tab store in web/assets/workspace-tabs.js.
// Visible order is oldest to newest, most recently used rightmost; only
// visit() (user activation) updates recency, load/sync just apply order.
// Run with: node --test tests/js/workspace-tabs.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';

const root = path.dirname(new URL(import.meta.url).pathname);
const source = fs.readFileSync(path.join(root, '..', '..', 'web', 'assets', 'workspace-tabs.js'), 'utf8');

function load({ cache, pending } = {}) {
  const storage = new Map();
  if (cache !== undefined) storage.set('tmux-workspace-tabs', JSON.stringify(cache));
  if (pending !== undefined) storage.set('tmux-workspace-tabs-pending', JSON.stringify(pending));
  const window = { addEventListener() {} };
  const sessionStorage = {
    getItem: key => storage.get(key) ?? null,
    setItem: (key, value) => storage.set(key, String(value)),
  };
  const document = { addEventListener() {}, activeElement: null };
  new Function('window', 'sessionStorage', 'document', 'innerWidth', 'innerHeight', source)(
    window, sessionStorage, document, 1200, 800);
  return { Tabs: window.TmuxWorkspaceTabs, storage };
}

// api defaults to a request that never lands, so visit()/remove() apply
// locally and queue without a sync response rewriting the order mid-test.
function makeStore({ cache, pending, api, active } = {}) {
  const { Tabs, storage } = load({ cache, pending });
  let redraws = 0;
  const store = Tabs.store(api ?? (() => new Promise(() => {})),
    () => active ?? null, () => { redraws += 1; });
  return { Tabs, store, storage, redraws: () => redraws };
}

const ids = store => [...store.tabs.keys()];
const savedPending = storage => JSON.parse(storage.get('tmux-workspace-tabs-pending') ?? '[]');
const flush = () => new Promise(resolve => setImmediate(resolve));

// A controllable api: each call parks until the test resolves it, in order.
function deferredApi() {
  const calls = [];
  const api = (url, opts) => new Promise(resolve => calls.push({ url, opts, resolve }));
  return { api, calls };
}

test('A -> B -> C -> A renders B, C, A with per-tab modes kept', () => {
  const { store, storage } = makeStore();
  store.visit('A', 'chat');
  store.visit('B', 'terminal');
  store.visit('C', 'chat');
  assert.deepEqual(ids(store), ['A', 'B', 'C']);
  store.visit('A', 'chat');
  assert.deepEqual(ids(store), ['B', 'C', 'A']);
  assert.equal(store.tabs.get('A'), 'chat');
  assert.equal(store.tabs.get('B'), 'terminal');
  // The saved cache carries the same visible order for the next load.
  assert.deepEqual(JSON.parse(storage.get('tmux-workspace-tabs')).map(entry => entry.id),
    ['B', 'C', 'A']);
  // Re-activating the already-active tab queues no new recency update.
  const queued = savedPending(storage).length;
  store.visit('A', 'terminal');
  assert.deepEqual(ids(store), ['B', 'C', 'A']);
  assert.equal(store.tabs.get('A'), 'terminal');
  assert.equal(savedPending(storage).length, queued);
});

test('restore applies cache order, last duplicate wins, newest ten survive', () => {
  const { store } = makeStore({
    cache: [{ id: 'A', mode: 'chat' }, { id: 'B', mode: 'terminal' }, { id: 'A', mode: 'terminal' }],
  });
  assert.deepEqual(ids(store), ['B', 'A']);
  assert.equal(store.tabs.get('A'), 'terminal');
  assert.equal(store.tabs.get('B'), 'terminal');

  const legacy = makeStore({ cache: ['%4', 'node~%4'] }).store;
  assert.deepEqual(ids(legacy), ['%4', 'node~%4']);
  assert.equal(legacy.tabs.get('%4'), null);

  const many = Array.from({ length: 12 }, (_, i) => ({ id: `t${i}`, mode: 'chat' }));
  const capped = makeStore({ cache: many }).store;
  assert.deepEqual(ids(capped), many.slice(2).map(entry => entry.id));
});

test('sync orders by normalized recent, not membership, and never bumps the active tab', async () => {
  const { api, calls } = deferredApi();
  const { store, storage } = makeStore({
    cache: [{ id: 'A', mode: 'terminal' }, { id: 'B', mode: 'chat' },
            { id: 'C', mode: null }, { id: 'D', mode: 'chat' }],
    api, active: 'A',
  });
  const syncing = store.sync();
  assert.equal(calls.length, 1);
  // Membership order differs; recent has a duplicate B and a non-member X.
  calls[0].resolve({ tabs: ['D', 'C', 'B', 'A'], recent: ['B', 'X', 'A', 'B', 'C'] });
  await syncing;
  // D is missing from recent, so it prepends; B keeps its newest position;
  // active A stays where recent ranks it instead of jumping rightmost.
  assert.deepEqual(ids(store), ['D', 'A', 'B', 'C']);
  assert.equal(store.tabs.get('A'), 'terminal');
  assert.equal(store.tabs.get('D'), 'chat');
  // Sync queued no recency update of its own.
  assert.deepEqual(savedPending(storage), []);
});

test('sync prepends members missing from recent in membership order', async () => {
  const { api, calls } = deferredApi();
  const { store } = makeStore({ api });
  const syncing = store.sync();
  calls[0].resolve({ tabs: ['M1', 'M2', 'A', 'B'], recent: ['B', 'A'] });
  await syncing;
  assert.deepEqual(ids(store), ['M1', 'M2', 'B', 'A']);
});

test('a late sync response preserves pending local actions over its stale order', async () => {
  const { api, calls } = deferredApi();
  const { store, storage, redraws } = makeStore({
    cache: [{ id: 'A', mode: 'terminal' }, { id: 'B', mode: 'chat' }, { id: 'C', mode: 'chat' }],
    api, active: 'A',
  });
  const first = store.sync();
  // While the sync is in flight the user activates A, then closes B.
  store.visit('A', 'terminal');
  store.remove(['B']);
  assert.deepEqual(ids(store), ['C', 'A']);
  calls[0].resolve({ tabs: ['A', 'B', 'C'], recent: ['A', 'B', 'C'] });
  await first;
  await flush();
  // The stale response must not resurrect B or move A back left.
  assert.deepEqual(ids(store), ['C', 'A']);
  assert.equal(store.tabs.get('A'), 'terminal');
  assert.ok(redraws() >= 1);
  // The pending actions are then sent, in order, by the follow-up sync.
  assert.equal(calls.length, 2);
  const sent = JSON.parse(calls[1].opts.body);
  assert.deepEqual(sent.changes.map(change => change.visit ?? change.remove), ['A', ['B']]);
  calls[1].resolve({ tabs: ['C', 'A'], recent: ['C', 'A'] });
  await flush();
  assert.deepEqual(ids(store), ['C', 'A']);
  assert.deepEqual(savedPending(storage), []);
});

test('sync preserves an active tab closed elsewhere, with its mode, within the cap', async () => {
  const cache = [{ id: 'A', mode: 'terminal' },
    ...Array.from({ length: 9 }, (_, i) => ({ id: `t${i + 2}`, mode: 'chat' }))];
  const { api, calls } = deferredApi();
  const { store, storage } = makeStore({ cache, api, active: 'A' });
  const syncing = store.sync();
  const members = [...cache.slice(1).map(entry => entry.id), 'X'];
  calls[0].resolve({ tabs: members, recent: members });
  await syncing;
  // A is re-added rightmost and the oldest tab makes room: still ten.
  assert.deepEqual(ids(store), [...members.slice(1), 'A']);
  assert.equal(store.tabs.size, 10);
  assert.equal(store.tabs.get('A'), 'terminal');
  assert.deepEqual(savedPending(storage), []);
});

test('visiting an eleventh tab evicts the least recently used', () => {
  const { store } = makeStore();
  for (let i = 1; i <= 10; i += 1) store.visit(`t${i}`, 'chat');
  store.visit('t1', 'chat');
  assert.deepEqual(ids(store), ['t2', 't3', 't4', 't5', 't6', 't7', 't8', 't9', 't10', 't1']);
  store.visit('new', 'chat');
  assert.equal(store.tabs.size, 10);
  assert.ok(!store.tabs.has('t2'));
  assert.deepEqual(ids(store).at(-1), 'new');
  store.visit('newer', 'chat');
  assert.ok(!store.tabs.has('t3'));
  assert.deepEqual(ids(store), ['t4', 't5', 't6', 't7', 't8', 't9', 't10', 't1', 'new', 'newer']);
});

test('sync caps membership at the newest ten', async () => {
  const { api, calls } = deferredApi();
  const { store } = makeStore({ api });
  const members = Array.from({ length: 11 }, (_, i) => `t${i}`);
  const syncing = store.sync();
  calls[0].resolve({ tabs: members, recent: members });
  await syncing;
  assert.deepEqual(ids(store), members.slice(1));
});

// Minimal DOM stand-ins: just what bindMenu touches, so close-left/right can
// be checked against the visible (rendered) order without a browser.
class El {
  constructor(dataset = {}) {
    this.dataset = dataset;
    this.children = [];
    this.listeners = {};
    this.disabled = false;
    this.hidden = false;
    this.style = {};
    this.isConnected = true;
  }
  addEventListener(type, fn) { (this.listeners[type] ??= []).push(fn); }
  emit(type, event) { for (const fn of this.listeners[type] ?? []) fn(event); }
  querySelector() { return this.children.find(child => child.dataset.open) ?? null; }
  querySelectorAll() { return this.children; }
  closest(selector) {
    if (selector === '.workspace-tab') return this.tab ?? null;
    if (selector === 'button') return this.dataset.side ? this : null;
    return null;
  }
  setAttribute() {}
  getBoundingClientRect() { return { left: 0, top: 0, bottom: 20, width: 100, height: 40 }; }
  focus() {}
  contains(el) { return el === this || this.children.includes(el); }
  matches() { return false; }
}

function menuFor(Tabs, order, onCloseTabs) {
  const list = new El();
  list.children = order.map(id => {
    const row = new El();
    const button = new El({ open: id });
    button.tab = row;
    row.children = [button];
    return row;
  });
  const menu = new El();
  menu.children = ['left', 'right', 'others'].map(side => new El({ side }));
  Tabs.bindMenu(list, menu, onCloseTabs);
  const openOn = id => {
    const row = list.children.find(child => child.children[0].dataset.open === id);
    list.emit('contextmenu', { target: row.children[0], preventDefault() {} });
  };
  const choose = side => menu.emit('click', { target: menu.children.find(b => b.dataset.side === side) });
  const disabled = side => menu.children.find(b => b.dataset.side === side).disabled;
  return { openOn, choose, disabled };
}

test('close left/right/others follow the visible order after activation moves a tab', () => {
  const { Tabs, store } = makeStore();
  store.visit('A', 'chat');
  store.visit('B', 'chat');
  store.visit('C', 'chat');
  store.visit('A', 'chat');
  assert.deepEqual(ids(store), ['B', 'C', 'A']);

  const closed = [];
  const onCloseTabs = (toClose, anchor) => { closed.push([toClose, anchor]); store.remove(toClose); };

  let menu = menuFor(Tabs, ids(store), onCloseTabs);
  menu.openOn('C');
  assert.equal(menu.disabled('left'), false);
  assert.equal(menu.disabled('right'), false);
  menu.choose('left');
  assert.deepEqual(closed.at(-1), [['B'], 'C']);
  assert.deepEqual(ids(store), ['C', 'A']);

  menu = menuFor(Tabs, ids(store), onCloseTabs);
  menu.openOn('C');
  menu.choose('right');
  assert.deepEqual(closed.at(-1), [['A'], 'C']);
  assert.deepEqual(ids(store), ['C']);

  store.visit('B', 'chat');
  store.visit('A', 'chat');
  assert.deepEqual(ids(store), ['C', 'B', 'A']);
  menu = menuFor(Tabs, ids(store), onCloseTabs);
  menu.openOn('A');
  assert.equal(menu.disabled('right'), true);
  assert.equal(menu.disabled('left'), false);
  menu.openOn('B');
  menu.choose('others');
  assert.deepEqual(closed.at(-1), [['C', 'A'], 'B']);
  assert.deepEqual(ids(store), ['B']);
});
