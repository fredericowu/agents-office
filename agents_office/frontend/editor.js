// The "Edit character" editor, rendered inside the inspection drawer (no modal). All text is set with textContent; buttons are
// text, not Unicode symbols. The draft is applied to the agent's rigs in the scene as a live preview (setDraft), and drawn by the
// real character builder into two small canvases that stay visible when the scene is covered (phone bottom sheet).
// Only the server response changes the committed look: Cancel and a failed save drop the draft and the scene shows the saved look.

import { draftToProfile, draftFor, randomOutfit } from './characters.js';

const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

export function createEditor({ store, defaultsOf, resolveLook, setDraft, save, reset, preview, isLive }) {
  let active = null;

  // what the pickers open with: the saved look read through the resolver's rules, or the role outfit when nothing is saved
  const savedDraft = (slug) => draftFor(slug, store.profiles.get(slug), store.catalog);

  function available() { return !!(isLive() && store.catalog && store.canEdit); }
  function shownAs(slug) { const p = store.profiles.get(slug); return p && p.tag ? p.tag : ''; }

  function mount(container, slug, done) {
    const cat = store.catalog;
    const st = { slug, draft: savedDraft(slug), busy: false, msg: '', confirm: '', tab: 'body', turned: false };
    const me = { st, redraw: null }; active = me;
    const dirty = () => !same(draftToProfile(st.draft), draftToProfile(savedDraft(slug)));
    const lookNow = () => resolveLook(defaultsOf(slug), draftToProfile(st.draft));

    const root = el('div', 'ed');
    const head = el('h4', null, 'Edit character');
    const note = el('div', 'dsub', 'Applies to every session of this agent, for everyone in this workspace.');
    const tiles = el('div', 'edprev');
    const cNear = el('canvas', 'edcv');
    cNear.width = 120; cNear.height = 150;
    cNear.setAttribute('aria-label', 'Preview up close');
    const turn = el('button', 'edchip', 'Turn'); turn.type = 'button'; turn.setAttribute('aria-pressed', 'false');
    turn.addEventListener('click', () => { st.turned = !st.turned; turn.setAttribute('aria-pressed', st.turned ? 'true' : 'false'); turn.classList.toggle('on', st.turned); draw(); });
    const t1 = el('figure', 'edtile'); t1.append(cNear, el('figcaption', null, 'Up close '), turn);
    tiles.append(t1);
    const body = el('div', 'edbody');
    const msg = el('div', 'edmsg'); msg.setAttribute('role', 'status');
    const bar = el('div', 'edbar');
    root.append(head, note, tiles, body, msg, bar);
    container.replaceChildren(root);

    function draw() {
      const look = lookNow();
      preview(look, 'near', cNear, st.turned);
    }
    function pushDraft() { setDraft(slug, dirty() ? draftToProfile(st.draft) : null); draw(); renderBar(); }

    function group(title) { const g = el('fieldset', 'edgrp'); g.append(el('legend', null, title)); return g; }
    function chip(label, on, onClick, extraCls) {
      const b = el('button', 'edchip' + (extraCls ? ' ' + extraCls : '') + (on ? ' on' : ''), label); b.type = 'button'; b.setAttribute('aria-pressed', on ? 'true' : 'false');
      b.addEventListener('click', onClick); return b;
    }
    function swatches(slot, title) {
      const g = group(title), cur = st.draft.colors[slot] || '';
      g.append(chip('Default', !cur, () => { delete st.draft.colors[slot]; rebuild(); pushDraft(); }));
      for (const c of cat.colors[slot]) {
        const b = chip('', cur === c.id, () => { st.draft.colors[slot] = c.id; rebuild(); pushDraft(); }, 'sw');
        b.style.background = c.hex; b.title = c.label; b.setAttribute('aria-label', `${title} ${c.label}`); g.append(b);
      }
      return g;
    }
    function variants(slot) {
      const g = group(slot.label), cur = st.draft.parts[slot.id];
      if (slot.optional) g.append(chip('None', cur === 'none', () => { st.draft.parts[slot.id] = 'none'; rebuild(); pushDraft(); }));
      for (const v of slot.variants) g.append(chip(v.label, cur === v.id, () => { st.draft.parts[slot.id] = v.id; rebuild(); pushDraft(); }));
      return g;
    }
    function rebuild() {
      const tabs = el('div', 'edtabs'); tabs.setAttribute('role', 'group'); tabs.setAttribute('aria-label', 'Wardrobe section');
      const sections = [['body', 'Body'], ...cat.slots.map((sl) => [sl.id, sl.label]), ['extras', 'Extras']];
      for (const [id, label] of sections) tabs.append(chip(label, st.tab === id, () => { st.tab = id; rebuild(); }));
      const slot = cat.slots.find((sl) => sl.id === st.tab), parts = [tabs];
      if (slot) parts.push(variants(slot), swatches(slot.color, slot.id === 'top' ? 'Top colour' : slot.label + ' colour'));
      else if (st.tab === 'extras') {
        const accs = group(`Accessories (up to ${cat.max_accessories})`);
        for (const a of cat.accessories.filter((x) => x.id !== 'glasses' && x.id !== 'cap')) {
          const on = st.draft.accessories.includes(a.id);
          accs.append(chip(a.label, on, () => {
            if (on) st.draft.accessories = st.draft.accessories.filter((x) => x !== a.id);
            else if (st.draft.accessories.length < cat.max_accessories) st.draft.accessories = [...st.draft.accessories, a.id];
            else { st.msg = `Pick at most ${cat.max_accessories} accessories.`; renderMsg(); return; }
            st.msg = ''; rebuild(); pushDraft();
          }));
        }
        parts.push(accs);
      } else {
        const bases = group('Character');
        for (const b of cat.bases) bases.append(chip(b.label, st.draft.base === b.id, () => { st.draft.base = b.id; rebuild(); pushDraft(); }));
        const tagG = group('Name tag');
        const inp = el('input', 'edtag'); inp.type = 'text'; inp.maxLength = cat.tag_max; inp.value = st.draft.tag; inp.placeholder = 'Optional, shown above the name';
        inp.setAttribute('aria-label', 'Name tag');
        // eslint-disable-next-line no-control-regex
        inp.addEventListener('input', () => { inp.value = inp.value.replace(/[\u0000-\u001f\u007f-\u009f\u2028\u2029]/g, ''); st.draft.tag = inp.value; pushDraft(); });
        tagG.append(inp, el('div', 'dsub', 'The agent name stays visible under the tag.'));
        parts.push(bases, swatches('skin', 'Skin'), tagG);
      }
      body.replaceChildren(...parts);
    }
    function renderMsg() { msg.textContent = st.msg; msg.dataset.err = st.msg && /could not|no longer|not allowed|at most/i.test(st.msg) ? '1' : ''; }
    function btn(label, cls, fn, disabled) { const b = el('button', 'edbtn ' + cls, label); b.type = 'button'; b.disabled = !!disabled; b.addEventListener('click', fn); return b; }
    // Only the editor that is still current may close the drawer or clear the draft: a late response from a closed one is ignored.
    function finish() { if (active !== me) return; setDraft(slug, null); active = null; done(); }
    function renderBar() {
      renderMsg();
      if (st.confirm) {
        const q = el('div', 'edconfirm', st.confirm === 'discard' ? 'Discard your changes?' : 'Restore the default look for this agent?');
        const yes = btn(st.confirm === 'discard' ? 'Discard' : 'Reset', 'warn', async () => {
          if (st.confirm === 'discard') { finish(); return; }
          st.busy = true; st.confirm = ''; renderBar();
          try { await reset(slug); st.msg = ''; finish(); } catch (e) { if (active !== me) return; st.busy = false; st.msg = e.message; setDraft(slug, null); draw(); renderBar(); }
        });
        const no = btn('Keep editing', '', () => { st.confirm = ''; renderBar(); });
        bar.replaceChildren(q, yes, no); return;
      }
      const d = dirty();
      bar.replaceChildren(
        btn(st.busy ? 'Saving…' : 'Save', 'primary', async () => {
          st.busy = true; st.msg = ''; renderBar();
          try { await save(slug, draftToProfile(st.draft)); finish(); }
          catch (e) { if (active !== me) return; st.busy = false; st.msg = e.message; setDraft(slug, null); draw(); renderBar(); }   // the committed look stays; the draft stays in the pickers for a retry
        }, st.busy || !d),
        btn('Randomize', '', () => {
          const r = randomOutfit(cat);                      // draft only: base, skin, tag and the remaining accessories stay
          st.draft.parts = r.parts; Object.assign(st.draft.colors, r.colors); st.msg = ''; rebuild(); pushDraft();
        }, st.busy),
        btn('Cancel', '', () => { if (d) { st.confirm = 'discard'; renderBar(); } else finish(); }, st.busy),
        btn('Reset to default', 'ghost', () => { st.confirm = 'reset'; renderBar(); }, st.busy || !store.profiles.has(slug)),
      );
    }
    me.redraw = () => { draw(); };
    rebuild(); renderBar();
    // a failed save drops the scene preview but keeps the picker draft: restore the scene draft as soon as the user edits again
    setDraft(slug, dirty() ? draftToProfile(st.draft) : null);
    draw();
    return { close() { if (active === me) { setDraft(slug, null); active = null; } } };
  }

  // A committed look changed while the editor is open (another viewer saved): redraw the previews only.
  function refresh() { if (active && active.redraw) active.redraw(); }
  return { available, shownAs, mount, refresh };
}
