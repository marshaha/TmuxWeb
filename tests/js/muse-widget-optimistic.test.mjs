// Muse option-widget click (Web): optimistic user bubble + 生成中
// at click time, rolled back on failure.  The handler is DOM-bound
// inside console-app.js, so this pins the wiring in source order:
// bubble before the respond request, rollback in the catch.
// Run with: node --test tests/js/muse-widget-optimistic.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';

const root = path.join(path.dirname(new URL(import.meta.url).pathname),
  '..', '..');
const source = fs.readFileSync(
  path.join(root, 'web', 'assets', 'console-app.js'), 'utf8');

function widgetHandler() {
  const start = source.indexOf("closest('[data-muse-widget]')");
  assert.notEqual(start, -1, 'missing widget click handler');
  const end = source.indexOf("closest('[data-delivery-index]')", start);
  assert.notEqual(end, -1, 'missing handler end marker');
  return source.slice(start, end);
}

test('widget click shows optimistic bubble and 生成中 before respond', () => {
  const handler = widgetHandler();
  const bubble = handler.indexOf('addOptimisticMessage(optionText)');
  const respond = handler.indexOf('/widget/respond');
  assert.notEqual(bubble, -1, 'no optimistic bubble on widget click');
  assert.notEqual(respond, -1, 'no widget respond request');
  assert.ok(bubble < respond, 'bubble must precede the request');
  assert.match(handler, /label:'生成中'/);
  assert.match(handler, /widgetBtn\.classList\.add\('chosen'\)/);
});

test('widget click failure rolls back bubble, chosen and 生成中', () => {
  const handler = widgetHandler();
  const failure = handler.slice(handler.indexOf('.catch('));
  assert.match(failure, /state\.pendingMessages\.delete\(localId\)/);
  assert.match(failure, /widgetBtn\.classList\.remove\('chosen'\)/);
  assert.match(failure, /b\.disabled=false/);
  assert.match(failure, /harnessState=\{running:false/);
  assert.match(failure, /state\.waiting=false/);
});

test('widget click success reconciles bubble to selected_text', () => {
  const handler = widgetHandler();
  assert.match(handler, /result\?\.selected_text/);
  assert.match(handler, /setOptimisticStatus\(localId,'sent'\)/);
});
