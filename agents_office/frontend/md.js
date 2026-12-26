// Safe Markdown for agent-authored text in the drawer (design `office-safe-markdown-v1`).
// Text in, DOM nodes out: createElement + createTextNode only. No HTML string is ever produced or parsed, so agent text
// cannot become markup (no innerHTML / outerHTML / insertAdjacentHTML / DOMParser anywhere; a test greps for them).
// Subset: paragraphs (a single newline is a line break), **bold**, *em* / _em_, `inline code`, fenced blocks (verbatim,
// an unclosed fence runs to the end), - * + and 1. lists with capped nesting, headings as a bold line, http(s) links.
// Everything else (tables, quotes, raw HTML, images) stays literal text. Links become an anchor only when the destination
// parses with no base and its protocol is exactly http: or https:. Linear time, size cap with plain fallback, never throws,
// no module-level state.

const ALLOWED = new Set(['div', 'p', 'strong', 'em', 'code', 'pre', 'ul', 'ol', 'li', 'a', 'br']);
const MAX_CHARS = 40000;      // above this the text is shown as plain text
const MAX_LIST_DEPTH = 4;
const MAX_INLINE_DEPTH = 3;
const MAX_LABEL = 200, MAX_URL = 1000;
const WORD = /[A-Za-z0-9]/, SPACE = /\s/;

function ce(tag) {
  if (!ALLOWED.has(tag)) throw new Error('element not allowed: ' + tag);
  return document.createElement(tag);
}
const tx = (s) => document.createTextNode(s);

// The one place a destination becomes an anchor. null = not linkable.
function safeUrl(dest) {
  if (typeof dest !== 'string' || !dest || dest.length > MAX_URL || /[\s\u0000-\u001f\u007f]/.test(dest)) return null;
  let u; try { u = new URL(dest); } catch { return null; }          // no base: relative and protocol-relative destinations throw
  if (u.protocol !== 'http:' && u.protocol !== 'https:') return null;
  if (u.username || u.password) return null;
  return u;
}
function anchor(u, label, dest) {
  const a = ce('a');
  a.setAttribute('href', u.href); a.setAttribute('target', '_blank'); a.setAttribute('rel', 'noopener noreferrer'); a.setAttribute('title', dest);
  a.appendChild(tx(label));
  return a;
}

// Inline pass over ONE line. Every opener that fails to find a closer is remembered for the rest of the line, so the
// scan stays linear however many unmatched markers there are.
function inline(parent, s, depth) {
  const n = s.length, fail = {}; let buf = '', i = 0, gt = -2;
  const flush = () => { if (buf) { parent.appendChild(tx(buf)); buf = ''; } };
  while (i < n) {
    const c = s[i];
    if (c === '\\' && i + 1 < n && '\\`*_[]()<>#!-+.'.includes(s[i + 1])) { buf += s[i + 1]; i += 2; continue; }
    if (c === '`') {
      let k = 1; while (s[i + k] === '`') k++;
      let at = -1;
      if (!fail[k]) {
        for (let j = i + k; ;) {
          const x = s.indexOf('`', j); if (x < 0) { fail[k] = true; break; }
          let m = 1; while (s[x + m] === '`') m++;
          if (m === k) { at = x; break; }
          j = x + m;
        }
      }
      if (at >= 0) {
        let body = s.slice(i + k, at); if (body.length > 1 && body[0] === ' ' && body[body.length - 1] === ' ') body = body.slice(1, -1);
        flush(); const code = ce('code'); code.appendChild(tx(body)); parent.appendChild(code); i = at + k;
      } else { buf += '`'.repeat(k); i += k; }
      continue;
    }
    if (c === '_' && s[i + 1] === '_') { buf += '__'; i += 2; continue; }   // __bold__ is not in the subset: stays literal
    if ((c === '*' || c === '_') && depth < MAX_INLINE_DEPTH) {
      const d = s[i + 1] === c ? c + c : c, L = d.length;
      const opens = i + L < n && !SPACE.test(s[i + L]) && !(c === '_' && i > 0 && WORD.test(s[i - 1]));
      let at = -1;
      if (opens && !fail[d]) {
        for (let j = i + L; ;) {
          const x = s.indexOf(d, j); if (x < 0) { fail[d] = true; break; }
          if (L === 1 && s[x + 1] === c) { j = x + 2; continue; }               // part of a ** pair
          if (x > i + L && !SPACE.test(s[x - 1]) && !(c === '_' && x + 1 < n && WORD.test(s[x + 1]))) { at = x; break; }
          j = x + 1;
        }
      }
      if (at >= 0) {
        flush(); const e = ce(L === 2 ? 'strong' : 'em'); inline(e, s.slice(i + L, at), depth + 1); parent.appendChild(e); i = at + L;
      } else { buf += d; i += L; }
      continue;
    }
    if (c === '[') {
      const seg = s.slice(i + 1, i + 2 + MAX_LABEL), e = seg.indexOf(']');
      if (e >= 0 && s[i + 2 + e] === '(' && !seg.slice(0, e).includes('[')) {
        const rest = s.slice(i + 3 + e, i + 3 + e + MAX_URL + 2);
        let close = -1;        // the ')' that closes the destination: parentheses inside it must balance
        for (let k = 0, depth = 0; k < rest.length; k++) { if (rest[k] === '(') depth++; else if (rest[k] === ')') { if (!depth) { close = k; break; } depth--; } }
        if (close >= 0) {
          let dest = rest.slice(0, close).trim().split(/\s+/)[0] || '';
          if (dest[0] === '<' && dest[dest.length - 1] === '>') dest = dest.slice(1, -1);
          const u = safeUrl(dest);
          if (u) { flush(); parent.appendChild(anchor(u, seg.slice(0, e), dest)); i = i + 3 + e + close + 1; continue; }
        }
      }
      buf += c; i++; continue;
    }
    if (c === '<') {
      if (gt < i) gt = s.indexOf('>', i + 1);             // the next '>' after i; reused until i passes it
      if (gt > i + 1 && gt - i <= MAX_URL + 1) {
        const dest = s.slice(i + 1, gt), u = safeUrl(dest);
        if (u) { flush(); parent.appendChild(anchor(u, dest, dest)); i = gt + 1; continue; }
      }
      buf += c; i++; continue;
    }
    if ((c === 'h' || c === 'H') && (i === 0 || !WORD.test(s[i - 1])) && /^https?:\/\//i.test(s.slice(i, i + 8))) {
      let j = i; while (j < n && j - i <= MAX_URL && !/[\s<>]/.test(s[j])) j++;
      const cand = s.slice(i, j).replace(/[.,;:!?'")\]]+$/, ''), u = safeUrl(cand);
      if (u) { flush(); parent.appendChild(anchor(u, cand, cand)); i += cand.length; continue; }
    }
    buf += c; i++;
  }
  flush();
}

const FENCE = /^\s*```/, FENCE_END = /^\s*```+\s*$/, HEAD = /^\s{0,3}#{1,6}\s+(\S.*)$/;
const UL = /^([ \t]*)[-*+][ \t]+(\S.*)$/, OL = /^([ \t]*)(\d{1,9})[.)][ \t]+(\S.*)$/;
const indentOf = (ws) => ws.replace(/\t/g, '    ').length;

function plain(s) { const r = ce('div'); r.className = 'md mdplain'; r.appendChild(tx(s)); return r; }

export function renderMarkdown(text) {
  const src = text == null ? '' : String(text);
  try {
    if (src.length > MAX_CHARS) return plain(src);
    const root = ce('div'); root.className = 'md';
    const lines = src.replace(/\r\n?/g, '\n').split('\n');
    let para = null, stack = [];      // stack: open lists, outermost first: { ind, ordered, el, last (li), container }
    const endPara = () => { if (!para) return; const p = ce('p'); para.forEach((ln, k) => { if (k) p.appendChild(ce('br')); inline(p, ln, 0); }); root.appendChild(p); para = null; };
    const item = (ind, ordered, start, body) => {
      while (stack.length && ind < stack[stack.length - 1].ind) stack.pop();
      let top = stack[stack.length - 1];
      if (!(top && ind === top.ind && top.ordered === ordered) && !(top && ind > top.ind && stack.length >= MAX_LIST_DEPTH)) {
        let container = root;
        if (top && ind > top.ind && top.last) container = top.last;
        else if (top && ind === top.ind) { container = top.container; stack.pop(); }
        const l = ce(ordered ? 'ol' : 'ul');
        if (ordered && start > 1) l.setAttribute('start', String(start));
        container.appendChild(l);
        top = { ind, ordered, el: l, last: null, container }; stack.push(top);
      }
      const li = ce('li'); inline(li, body, 0); top.el.appendChild(li); top.last = li;
    };
    for (let i = 0; i < lines.length; i++) {
      const ln = lines[i]; let m;
      if (FENCE.test(ln)) {
        endPara(); stack = [];
        const body = []; i++;
        while (i < lines.length && !FENCE_END.test(lines[i])) body.push(lines[i++]);
        const pre = ce('pre'), code = ce('code'); code.appendChild(tx(body.join('\n'))); pre.appendChild(code); root.appendChild(pre);
        continue;
      }
      if (!ln.trim()) { endPara(); stack = []; continue; }
      if ((m = HEAD.exec(ln))) { endPara(); stack = []; const p = ce('p'), b = ce('strong'); inline(b, m[1], 1); p.appendChild(b); root.appendChild(p); continue; }
      if ((m = UL.exec(ln))) { endPara(); item(indentOf(m[1]), false, 1, m[2]); continue; }
      if ((m = OL.exec(ln))) { endPara(); item(indentOf(m[1]), true, Number(m[2]), m[3]); continue; }
      if (stack.length && /^\s/.test(ln)) {            // an indented line under an item continues that item
        const li = stack[stack.length - 1].last; if (li) { li.appendChild(ce('br')); inline(li, ln.trim(), 0); continue; }
      }
      stack = [];
      (para || (para = [])).push(ln);
    }
    endPara();
    return root;
  } catch { return plain(src); }
}
