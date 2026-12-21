// Shared by the console, the compact sidebar and Home. Keep the wire tokens
// (including quotes) intact so the server can tell "*" from a wildcard.
(() => {
  function tokens(query) {
    return String(query || '').trim().toLowerCase().match(/"[^"]+"|“[^”]+”|\S+/gu) || [];
  }

  function parts(token) {
    if (token.length > 2 && ((token.startsWith('"') && token.endsWith('"')) ||
        (token.startsWith('“') && token.endsWith('”')))) return [token.slice(1,-1)];
    const words = token.split('*').filter(Boolean);
    return words.length ? words : [token];
  }

  // Only expand the query. Neither a second transcript nor a conversion of
  // every message is needed, and the browser returns offsets in the original DOM.
  const hanGroups = "__HAN_GROUPS__";
  let variants;
  function expand(char) {
    if (!variants) {
      variants = new Map();
      for (const group of hanGroups.split(' ')) {
        const source = '[' + group + ']';
        for (const c of group) variants.set(c, source);
      }
    }
    return variants.get(char) || char;
  }

  // Pane names and picker labels are already lowercase. Cache the compiled
  // query pieces, never the contents of the panes being searched.
  const patterns = new Map();
  function endOf(folded, word, offset) {
    if (!/\p{Script=Han}/u.test(word)) {
      const at = folded.indexOf(word, offset);
      return at < 0 ? -1 : at + word.length;
    }
    let pattern = patterns.get(word);
    if (!pattern) {
      pattern = literal(word);
      if (patterns.size >= 64) patterns.delete(patterns.keys().next().value);
      patterns.set(word, pattern);
    }
    pattern.lastIndex = offset;
    return pattern.test(folded) ? pattern.lastIndex : -1;
  }

  function contains(folded, word) {
    return endOf(folded, word, 0) >= 0;
  }

  function matches(folded, token) {
    if (!token.includes('*') && !token.startsWith('"') && !token.startsWith('“')) return contains(folded, token);
    let offset = 0;
    for (const word of parts(token)) {
      offset = endOf(folded, word, offset);
      if (offset < 0) return false;
    }
    return true;
  }

  // Use only escaped literals. Each ordered group advances monotonically, even
  // on a long message containing many copies of the first word and no last word.
  function literal(word) {
    return new RegExp(word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&').replace(/\p{Script=Han}/gu, expand), 'giu');
  }

  function compile(terms) {
    const groups = terms.map(token => parts(token).map(literal));
    return text => {
      const spans = [];
      for (const group of groups) {
        let offset = 0;
        for (const pattern of group) {
          pattern.lastIndex = offset;
          const hit = pattern.exec(text);
          if (!hit) return null;
          offset = pattern.lastIndex;
          spans.push([hit.index, offset]);
        }
      }
      return spans.sort((a,b) => a[0]-b[0]);
    };
  }

  // Escape the original slices after matching, so a literal '<' cannot split
  // an HTML entity and message markup cannot become active in a preview.
  function highlighter(terms, escape) {
    const needles = [...new Set(terms.flatMap(parts))].sort((a,b) => b.length-a.length);
    if (!needles.length) return escape;
    const pattern = new RegExp(needles.map(word => literal(word).source).join('|'), 'giu');
    return value => {
      const text = String(value ?? '');
      let pos = 0, html = '', count = 0;
      pattern.lastIndex = 0;
      for (let hit; count < 96 && (hit = pattern.exec(text)); count++) {
        html += escape(text.slice(pos,hit.index)) + '<mark>' + escape(hit[0]) + '</mark>';
        pos = pattern.lastIndex;
      }
      return html + escape(text.slice(pos));
    };
  }

  function excerpt(text, spans, limit) {
    const first = spans[0][0], last = spans[spans.length-1][1];
    if (last-first > limit && spans.length > 1) {
      const left = Math.max(0,first-12), right = last-limit/2+12;
      return (left?'…':'')+text.slice(left,left+limit/2)+'…'+text.slice(right,right+limit/2)
        +(right+limit/2<text.length?'…':'');
    }
    const start = Math.max(0,first-limit/4,Math.min(first,last-limit));
    return (start?'…':'')+text.slice(start,start+limit)+(start+limit<text.length?'…':'');
  }

  window.TmuxSearch = {tokens, parts, matches, contains, literal, compile, highlighter, excerpt};
})();
