// Reserve space for the lower levels of an open group. A full transcript and a deeply
// expanded directory share the document; per-branch pagination alone has no global bound.
const directoryRowReserve = {hosts:8, sessions:5, windows:2, projects:3, panes:1};
// Each page passes its existing inventory, including the cached first paint.
window.TmuxSidebar = {
  hosts: null,
  pageRows(key, rows, render, pages, budget=120, level='panes', expanded=null) {
    if (!rows.length) return '';
    if (level === 'sessions') return this.sessionRows(key,rows,render,pages,budget,expanded);
    const size = Math.max(1, Math.min(40, Math.floor(budget / directoryRowReserve[level])));
    const page = Math.min(pages.get(key) || 0, Math.ceil(rows.length / size) - 1);
    const start = page * size, end = Math.min(rows.length, start + size);
    const visible = rows.slice(start,end);
    // Closed siblings only consume their heading. An open host can use all remaining
    // rows when the others are closed; expanding all divides them among active branches.
    const branches = expanded ? visible.filter(expanded).length : 0;
    const childBudget = Math.max(1, Math.floor((budget-visible.length)/Math.max(1,branches)));
    const html = visible.map(row => render(row,childBudget)).join('');
    if (rows.length <= size) return html;
    // Keys are data, including user-chosen session and project names.
    const escapedKey = key.replace(/[&"<>]/g, c => ({'&':'&amp;', '"':'&quot;', '<':'&lt;', '>':'&gt;'}[c]));
    return `<div class="tree-page" data-tree-page="${escapedKey}" data-page="${page}">
      <button type="button" data-step="-1" aria-label="上一页"${start ? '' : ' disabled'}>上一页</button>
      <span>${start + 1}–${end} / ${rows.length}</span>
      <button type="button" data-step="1" aria-label="下一页"${end < rows.length ? '' : ' disabled'}>下一页</button>
    </div>` + html;
  },
  sessionRows(host, rows, render, pages, budget, expanded) {
    // Session headings share the sidebar's natural scroll. Bound the mounted
    // subtree on unusually large hosts, even when every window is expanded.
    const groupSize = 48;
    function headings(items) {
      const openCount = items.filter(expanded).length;
      const room = Math.max(1, Math.floor((budget-items.length)/Math.max(1,openCount)));
      return items.map(row => render(row,room)).join('');
    }
    if (rows.length <= groupSize) return headings(rows);
    const escape = value => value.replace(/[&"<>]/g, c => ({'&':'&amp;', '"':'&quot;', '<':'&lt;', '>':'&gt;'}[c]));
    const active = Math.min(pages.get(host) ?? 0, Math.floor((rows.length-1)/groupSize));
    let html = '';
    for (let start=0; start<rows.length; start+=groupSize) {
      const group = start/groupSize, end = Math.min(start+groupSize,rows.length);
      const label = escape(rows[start][0]) + ' … ' + escape(rows[end-1][0]);
      html += `<button class="session-range" data-session-range="${group}" data-range-host="${escape(host)}" type="button" aria-expanded="${group===active}">${label}</button>`;
      if (group===active) html += headings(rows.slice(start,end));
    }
    return html;
  },
  toggleSessionRange(button,pages,tree,redraw) {
    const {rangeHost,sessionRange} = button.dataset;
    pages.set(rangeHost, button.getAttribute('aria-expanded')==='true' ? -1 : Number(sessionRange));
    redraw();
    tree.querySelector(`[data-range-host="${CSS.escape(rangeHost)}"][data-session-range="${sessionRange}"]`)?.focus({preventScroll:true});
  },
  dshGroups(hostId, chats, workspaces) {
    chats = (chats || []).filter(chat => !String(chat.id).startsWith('muse:'));
    const key = 'dsh-groups:' + hostId;
    const groups = new Map(), labels = new Map();
    // The harness's own workspaces come first, in its order, and stay listed while empty.
    for (const workspace of workspaces || []) {
      groups.set(workspace.id, {key:key+'/'+workspace.id, label:workspace.title, id:workspace.id,
        path:workspace.path, managed:true, chats:[]});
      labels.set(workspace.title, (labels.get(workspace.title)||0) + 1);
    }
    for (const chat of chats || []) {
      const label = chat.workspace || '未指定工作区';
      const id = chat.workspace_id || label;
      if (!groups.has(id)) {
        groups.set(id, {key:key+'/'+id, label, id, chats:[]});
        labels.set(label, (labels.get(label)||0) + 1);
      }
      groups.get(id).chats.push(chat);
    }
    for (const group of groups.values()) {
      if (labels.get(group.label)>1) group.label += ' · '+group.id.slice(0,6);
    }
    return {key, groups:[...groups.values()]};
  },
  dshKeys(host) {
    const {key,groups} = this.dshGroups(host.id, host.chat_sessions, host.dsh_workspaces);
    return groups.length ? [key,...groups.map(group=>group.key)] : [];
  },
  // tools, when given, supplies the buttons of a page that can change the list:
  // tools.root(host) for the dsh row and tools.group(group, host) for a workspace row.
  dshTree(host, chats, budget, pages, expanded, branch, leaf, tools) {
    // One chat tree per host: dsh hosts show dsh chats, a WorkBuddy
    // account host (workbuddy-account:<id>; legacy cached rows were
    // plain 'workbuddy') shows that account's tasks; muse groups
    // separately. Never mix.
    const own = host.id === 'workbuddy'
      || String(host.id || '').startsWith('workbuddy-account:')
      ? 'workbuddy:' : 'dsh:';
    chats = (chats || []).filter(chat => String(chat.id).startsWith(own));
    const workspaces = host.dsh_workspaces;
    if (!chats.length && !workspaces?.length) return '';
    const {key,groups} = this.dshGroups(host.id, chats, workspaces);
    return branch(key,host.chat_label||'dsh',chats.length,()=>this.pageRows(key,groups,(group,room)=>
      branch(group.key,group.label,group.chats.length,()=>this.pageRows(group.key,group.chats,leaf,pages,room),
        false,group.managed&&tools?tools.group(group,host):''),
      pages,budget,'windows',group=>expanded(group.key)),true,workspaces&&tools?tools.root(host):'');
  },
  changeTreePage(button, pages, tree, redraw) {
    const {treePage:key, page} = button.parentElement.dataset;
    const step = Number(button.dataset.step);
    pages.set(key, Math.max(0, Number(page) + step));
    redraw();
    const controls = tree.querySelector(`.tree-page[data-tree-page="${CSS.escape(key)}"]`);
    (controls?.querySelector(`[data-step="${step}"]:enabled`) || controls?.querySelector('button:enabled'))?.focus({preventScroll:true});
  },
  projectPaneRef(pane, host) {
    const number = pane.number ? '#' + pane.number : pane.id;
    if (pane.prefix && pane.number) return pane.prefix + number;
    return host.id === 'localhost' ? number : (host.name || host.id) + ' · ' + number;
  },
  projectGroups(hosts, names, memberships) {
    const groups = new Map(names.map(name => [name, []]));
    for (const host of hosts) {
      for (const pane of host.panes || []) {
        const projects = memberships.get(pane.id);
        for (const name of projects?.length ? projects : ['']) {
          if (!groups.has(name)) groups.set(name, []);
          groups.get(name).push({host, pane});
        }
      }
    }
    return [...groups].sort(([a], [b]) => Number(!a) - Number(!b) || a.localeCompare(b));
  },
  setHosts(hosts) {
    this.hosts = hosts;
    const counter = document.getElementById('pane-count');
    if (counter) {
      const panes = hosts.reduce((n, host) => n + (host.panes || []).length, 0);
      counter.textContent = hosts.length + (hosts.length === 1 ? ' host · ' : ' hosts · ') +
        panes + (panes === 1 ? ' pane' : ' panes');
    }
    window.dispatchEvent(new Event('tmuxweb:sidebar-hosts'));
  }
};
// Use the same input path as deleting the text, including cancelling online searches.
for (const field of document.querySelectorAll('.pane-search-field')) {
  const input = field.querySelector('input');
  const clear = field.querySelector('button');
  clear.addEventListener('mousedown', event => event.preventDefault());
  clear.addEventListener('click', () => {
    input.value = '';
    input.focus({preventScroll:true});
    input.dispatchEvent(new Event('input', {bubbles:true}));
  });
}
// Keep the collapse button outside the scroller. Plugins append links inside the row.
for (const frame of document.querySelectorAll('.sidebar-tool-frame')) {
  const row = frame.firstElementChild;
  function updateEdges() {
    frame.classList.toggle('more-left', row.scrollLeft > 1);
    frame.classList.toggle('more-right', row.scrollWidth - row.clientWidth - row.scrollLeft > 1);
  }
  row.addEventListener('scroll', updateEdges, {passive: true});
  row.addEventListener('wheel', event => {
    if (event.ctrlKey || Math.abs(event.deltaY) <= Math.abs(event.deltaX)) return;
    const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? row.clientWidth : 1;
    const before = row.scrollLeft;
    row.scrollLeft += event.deltaY * unit;
    if (row.scrollLeft !== before) event.preventDefault();
  }, {passive: false});
  new ResizeObserver(updateEdges).observe(row);
  new MutationObserver(updateEdges).observe(row, {childList: true});
  updateEdges();
}
