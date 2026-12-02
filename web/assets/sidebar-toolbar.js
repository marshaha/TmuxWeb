// Each page passes its existing inventory, including the cached first paint.
window.TmuxSidebar = {
  hosts: null,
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
