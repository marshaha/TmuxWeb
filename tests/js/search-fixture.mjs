// Same character groups and injection point as tmux_web.py's sidebar bundle.
import fs from 'node:fs';

const read = name => fs.readFileSync(new URL('../../web/' + name, import.meta.url), 'utf8');
const groups = read('vendor/opencc/variants.txt').trim().split(/\s+/u).join(' ');
const source = read('assets/search-query.js').replace('"__HAN_GROUPS__"', JSON.stringify(groups));
export const searchScope = {};
new Function('window', source)(searchScope);
