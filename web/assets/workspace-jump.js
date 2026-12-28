// Search the host directory already held by the console. Opening the picker is read-only.
window.TmuxWorkspaceJump = {
  mount({panes, titleFor, labelFor, recent, selected, select}) {
    const dialog = document.getElementById('workspace-jump');
    const input = document.getElementById('workspace-query');
    const list = document.getElementById('workspace-matches');
    const note = document.getElementById('workspace-match-count');
    const opener = document.getElementById('workspace-open-jump');
    if (!dialog || !input || !list || !note || !opener) return;
    const limit = 32;
    let index = [], matches = [], active = -1, frame = 0;

    function highlight(position, reveal) {
      list.children[active]?.setAttribute('aria-selected','false');
      active = position;
      const option = list.children[active];
      if (!option) {
        input.removeAttribute('aria-activedescendant');
        return;
      }
      option.setAttribute('aria-selected','true');
      input.setAttribute('aria-activedescendant',option.id);
      if (reveal) option.scrollIntoView({block:'nearest'});
    }
    function replaceRows(items) {
      const fragment = document.createDocumentFragment();
      for (const [i,item] of items.entries()) {
        const row = document.createElement('div');
        row.id = 'workspace-match-' + i;
        row.dataset.index = String(i);
        row.setAttribute('role','option');
        row.setAttribute('aria-selected','false');
        const ref = document.createElement('span');
        ref.className = 'workspace-match-ref';
        ref.textContent = item.ref;
        const labels = document.createElement('span');
        const name = document.createElement('strong');
        name.textContent = item.title;
        const meta = document.createElement('small');
        meta.textContent = item.meta;
        labels.append(name,meta);
        row.append(ref,labels);
        row.title = [item.ref,item.title,item.meta].join(' · ');
        fragment.append(row);
      }
      list.replaceChildren(fragment);
    }
    function draw(preserve) {
      const keep = preserve ? matches[active]?.id : null;
      const query = input.value.trim().toLowerCase();
      const words = query.split(/\s+/).filter(Boolean);
      const hits = index.filter(item => words.every(w => window.TmuxSearch.contains(item.search,w)));
      if (query) {
        const number = /^#?(\d+)$/.exec(query)?.[1];
        const rank = item => item.ref.toLowerCase() === query ? 0 : item.number === number ? 1 : 2;
        hits.sort((a,b) => rank(a)-rank(b));
      }
      const next = hits.slice(0,limit);
      const unchanged = next.length === matches.length && next.every((item,i) => {
        const old = matches[i];
        return old.id===item.id && old.ref===item.ref && old.title===item.title && old.meta===item.meta;
      });
      const count = !hits.length ? (query ? '没有匹配的会话' : '暂无会话') :
        hits.length > limit ? '显示前 ' + limit + ' 个，共 ' + hits.length + ' 个' : hits.length + ' 个会话';
      if (note.textContent !== count) note.textContent = count;
      matches = next;
      if (unchanged && preserve) return;
      const top = preserve ? list.scrollTop : 0;
      if (!unchanged) {
        replaceRows(next);
        active = -1;
      }
      highlight(next.length ? Math.max(0,next.findIndex(item => item.id===keep)) : -1,false);
      list.scrollTop = top;
    }

    function build() {
      frame = 0;
      if (!dialog.open) return;
      const visits = new Map(recent().map((id,i) => [id,i]));
      index = panes().map(p => {
        const ref = p.number ? labelFor(p) : p.id;
        const title = titleFor(p) || p.window_name || p.session || p.id;
        const meta = [p.host_name || p.host_id,p.session,p.provider].filter(Boolean).join(' · ');
        return {id:p.id,title,ref,meta,number:String(p.number ?? ''),
          search:[...(p.search_aliases||[]),ref,p.number,title,meta,p.prefix,p.host_id,p.target,p.id,p.window_name].filter(Boolean).join(' ').toLowerCase()};
      });
      index.sort((a,b) => (visits.get(a.id) ?? visits.size) - (visits.get(b.id) ?? visits.size));
      draw(true);
    }
    function queueBuild() {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => { frame = requestAnimationFrame(build); });
    }
    function sizeToViewport() {
      const viewport=window.visualViewport;
      if(!viewport)return;
      dialog.style.setProperty('--jump-y', viewport.offsetTop+'px');
      dialog.style.setProperty('--jump-h', viewport.height+'px');
    }
    function resetRows() {
      index = []; matches = []; active = -1;
      list.replaceChildren();
      input.removeAttribute('aria-activedescendant');
    }
    function open() {
      if (dialog.open) return;
      resetRows();
      input.value = '';
      note.textContent = '读取会话列表…';
      sizeToViewport();
      dialog.showModal();
      window.visualViewport?.addEventListener('resize',sizeToViewport);
      window.visualViewport?.addEventListener('scroll',sizeToViewport);
      queueBuild();
    }
    function choose(i) {
      const id = matches[i]?.id;
      if (!id) return;
      if (!panes().some(p => p.id === id)) { build(); return; }
      dialog.close();
      if (id !== selected()) select(id);
    }
    opener.onclick = open;
    document.getElementById('workspace-empty-jump')?.addEventListener('click',open);
    input.addEventListener('input',() => draw(false));
    input.addEventListener('keydown',event => {
      if (event.isComposing || event.keyCode === 229) return;
      if (event.key === 'Enter') {
        event.preventDefault();
        // An explicit query can be accepted before the deferred directory build has painted.
        if (active < 0 && frame && input.value.trim()) {
          cancelAnimationFrame(frame);
          build();
        }
        choose(active);
      }
      if ((event.key === 'ArrowDown' || event.key === 'ArrowUp') && matches.length) {
        event.preventDefault();
        highlight((active + (event.key === 'ArrowDown' ? 1 : -1) + matches.length) % matches.length,true);
      }
    });
    list.onclick = event => {
      const option = event.target.closest('[data-index]');
      if (option) choose(Number(option.dataset.index));
    };
    dialog.addEventListener('keydown',event => {
      if (event.key !== 'Escape' || event.isComposing || event.keyCode === 229) return;
      event.preventDefault();
      event.stopPropagation();
      dialog.close();
    });
    dialog.addEventListener('close',() => {
      if (dialog.open) return;
      window.visualViewport?.removeEventListener('resize',sizeToViewport);
      window.visualViewport?.removeEventListener('scroll',sizeToViewport);
      cancelAnimationFrame(frame);
      resetRows();
    });
    window.addEventListener('tmuxweb:sidebar-hosts',() => { if (dialog.open) queueBuild(); });
    document.addEventListener('keydown',event => {
      if (event.defaultPrevented || event.isComposing || event.repeat || event.shiftKey || event.altKey ||
          !(event.metaKey || event.ctrlKey) || event.key.toLowerCase() !== 'k' ||
          document.querySelector('dialog:modal') ||
          event.target.closest?.('input,textarea,select,[contenteditable],#live-tail,#terminal-mode')) return;
      event.preventDefault();
      open();
    });
  }
};
