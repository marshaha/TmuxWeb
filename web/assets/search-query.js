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

  function matches(folded, token) {
    if (!token.includes('*') && !token.startsWith('"') && !token.startsWith('“')) return folded.includes(token);
    let offset = 0;
    for (const word of parts(token)) {
      const at = folded.indexOf(word, offset);
      if (at < 0) return false;
      offset = at + word.length;
    }
    return true;
  }

  // Use only escaped literals. Each ordered group advances monotonically, even
  // on a long message containing many copies of the first word and no last word.
  function literal(word) {
    return new RegExp(word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'giu');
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

  window.TmuxSearch = {tokens, parts, matches, literal, compile, highlighter, excerpt};
})();
