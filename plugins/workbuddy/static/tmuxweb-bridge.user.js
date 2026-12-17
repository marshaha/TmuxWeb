// ==UserScript==
// @name         TmuxWeb 桥 · WorkBuddy
// @namespace    https://tmuxweb.local/workbuddy-bridge
// @version      0.1.2
// @description  让 WorkBuddy 网页对话能用 #编号 找别的 tmuxweb 窗口（ask/send），并把结果喂回对话
// @match        https://www.workbuddy.ai/*
// @match        https://workbuddy.ai/*
// @grant        GM_xmlhttpRequest
// @grant        GM_getValue
// @grant        GM_setValue
// @connect      172.21.0.1
// @connect      127.0.0.1
// @connect      localhost
// @run-at       document-idle
// ==/UserScript==

// 在页面里运行的桥：
//   1. 看住 Assistant 消息，发现 "@@tmuxweb ask #600 问题" / "@@tmuxweb send #600 文本"
//      就给 tmuxweb 的 /api/relay/ask 或 /api/relay/message 发请求，caller 是本会话的 #编号；
//   2. 把拿到结果（或“已发送”）塞回输入框当成一条用户消息发出去，模型下一轮就能看到。
// 配置：第一次运行用 GM_setValue 存下 base / token，见下方 CONFIG 块。

(function () {
  'use strict';

  const DEFAULT_BASE = 'http://172.21.0.1:8787';
  const BASE = (GM_getValue('tmuxweb_base') || DEFAULT_BASE).replace(/\/+$/, '');
  const TOKEN = GM_getValue('tmuxweb_token') || '';
  document.documentElement.dataset.tmuxwebBridge = '0.1.2';
  document.documentElement.dataset.tmuxwebDebug = 'tok=' + (TOKEN || '').length + ' base=' + BASE;
  if (!TOKEN) {
    console.warn('[tmuxweb-bridge] 没有 token：请在 Tampermonkey 里给这个脚本设置 tmuxweb_token / tmuxweb_base');
    return;
  }

  const DIRECTIVE = /^\s*@@tmuxweb\s+(ask|send)\s+(#\d{1,5})\s*(.*)$/i;
  const SENT = new WeakSet();          // 已经处理过的消息节点
  let selfHandle = '';             // 本会话的 #编号

  function gm(path, { method = 'GET', body = null, timeout = 180000 } = {}) {
    return new Promise((resolve, reject) => {
      GM_xmlhttpRequest({
        url: BASE + path,
        method,
        headers: { 'Content-Type': 'application/json', 'X-TmuxWeb-Token': TOKEN },
        data: body == null ? undefined : JSON.stringify(body),
        timeout,
        onload: (r) => {
          let data = null;
          try { data = JSON.parse(r.responseText || 'null'); } catch (e) { /* keep null */ }
          resolve({ status: r.status, data });
        },
        onerror: () => reject(new Error('连不上 tmuxweb（' + BASE + '）')),
        ontimeout: () => reject(new Error('tmuxweb 请求超时')),
      });
    });
  }

  function taskIdFromUrl() {
    const m = /\/app\/conversation\/([0-9A-Za-z_-]+)/.exec(location.pathname + location.search);
    return m ? m[1] : '';
  }

  async function lookupSelfHandle() {
    const id = taskIdFromUrl();
    if (!id) return '';
    try {
      const res = await gm('/api/hosts');
      for (const host of (res.data && res.data.chat_hosts) || []) {
        for (const s of host.chat_sessions || []) {
          if (s.id === 'workbuddy:' + id && s.number) return '#' + s.number;
        }
      }
    } catch (e) { /* ignore */ }
    return '';
  }

  function composerEl() {
    return document.querySelector('textarea, [contenteditable="true"]') || null;
  }

  function sendButton() {
    const buttons = [...document.querySelectorAll('button')];
    return buttons.reverse().find((b) => /发送|Send/i.test((b.getAttribute('aria-label') || '') + ' ' + (b.innerText || ''))) || null;
  }

  function typeIntoChat(text) {
    const box = composerEl();
    if (!box) return false;
    box.focus();
    if (box.tagName === 'TEXTAREA' || box.tagName === 'INPUT') {
      const proto = Object.getPrototypeOf(box);
      const setter = Object.getOwnPropertyDescriptor(proto, 'value').set;
      setter.call(box, text);
      box.dispatchEvent(new Event('input', { bubbles: true }));
    } else {
      // Slate 编辑器只认 beforeinput/paste 这类事件；execCommand 只会改 DOM，
      // React 状态不更新，Send 按钮还是灰的。
      document.execCommand('selectAll', false, null);
      document.execCommand('delete', false, null);
      const dt = new DataTransfer();
      dt.setData('text/plain', text);
      box.dispatchEvent(new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true }));
    }
    return true;
  }

  function submitChat() {
    const btn = sendButton();
    if (btn && !btn.disabled) { btn.click(); return true; }
    const box = composerEl();
    if (box) box.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', bubbles: true }));
    return false;
  }

  async function runDirective(kind, target, rest) {
    const caller = selfHandle || (await lookupSelfHandle());
    if (!caller) return '（无法确定本会话的 #编号，'
      + '请先在 tmuxweb 控制台确认这个 WorkBuddy 任务有编号）';
    if (!rest.trim()) return '（缺少内容）';
    if (kind === 'ask') {
      const res = await gm('/api/relay/ask', {
        method: 'POST',
        body: { target, question: rest.trim(), timeout: 180, source: 'workbuddy', caller },
      });
      if (res.status !== 200 || !res.data) return '（' + target + ' 没有回复：HTTP ' + res.status + '）';
      return res.data.reply || '（空回复）';
    }
    const res = await gm('/api/relay/message', {
      method: 'POST',
      body: { target, text: rest.trim(), submit: true, source: 'workbuddy', caller },
    });
    if (res.status !== 200) return '（发给 ' + target + ' 失败：HTTP ' + res.status + '）';
    return '已发送给 ' + target;
  }

  async function handleMessage(node) {
    const text = node.innerText || '';
    if (!text.includes('@@tmuxweb')) return;
    const lines = text.split(/\r?\n/);
    for (const line of lines) {
      const m = DIRECTIVE.exec(line);
      if (!m) continue;
      const key = m[1] + '|' + m[2] + '|' + m[3].trim();
      if (SENT.has(node) && node.dataset.tmuxwebSeen && node.dataset.tmuxwebSeen.includes(key)) continue;
      node.dataset.tmuxwebSeen = (node.dataset.tmuxwebSeen || '') + key + '\n';
      let result;
      try { result = await runDirective(m[1].toLowerCase(), m[2], m[3]); }
      catch (e) { result = '（' + e.message + '）'; }
      const prefix = m[1].toLowerCase() === 'ask'
        ? '【' + m[2] + ' 的回复】\n' : '【tmuxweb】';
      typeIntoChat(prefix + result);
      await new Promise((r) => setTimeout(r, 400));
      submitChat();
      SENT.add(node);
      return;
    }
  }

  function watch() {
    const start = () => {
      const root = document.body || document.documentElement;
      const obs = new MutationObserver(() => {
        document.documentElement.dataset.tmuxwebMutations = String((+document.documentElement.dataset.tmuxwebMutations || 0) + 1);
        for (const node of document.querySelectorAll('[data-assistant-content=true]')) {
          if (!node.__tmuxwebObserved) {
            node.__tmuxwebObserved = true;
            handleMessage(node);
          }
        }
      });
      obs.observe(root, { childList: true, subtree: true, characterData: true });
      for (const node of document.querySelectorAll('[data-assistant-content=true]')) {
        node.__tmuxwebObserved = true;
        handleMessage(node);
      }
    };
    if (document.body) start(); else window.addEventListener('DOMContentLoaded', start);
  }

  watch();
  document.documentElement.dataset.tmuxwebWatch = String(!!window.MutationObserver);

  // 方便的调试入口
  window.__tmuxwebBridge = { base: BASE, get selfHandle() { return selfHandle; }, lookupSelfHandle };
})();
