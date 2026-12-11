// Manual search: name, set code or set name -> card -> set code -> (the confirm form picks the rarity).
import { h, fill, listOf, day, count } from './dom.js';
import { get, post } from './api.js';
import { cardPic, problemNote, note, field, options } from './ui.js';
import { RARITIES } from './state.js';

const LIMIT = 30;   // printings and cards one search shows
// What a typed set code looks like (YAC1-JP001, RA05-EN037, YAS2): it goes into the Set code box, not the name.
const LOOKS_LIKE_CODE = /^[A-Z0-9]{2,6}(-[A-Z]{0,2}[0-9]{0,4})?$/i;
export function looksLikeSetCode(text) { const t = String(text || '').trim(); return /[0-9]/.test(t) && LOOKS_LIKE_CODE.test(t); }

// Group printings by set code, keeping the order they came in.
function byCode(printings) {
  const groups = [];
  const seen = new Map();
  for (const p of printings) {
    const key = p.card_id + '|' + p.set_code;
    if (!seen.has(key)) { seen.set(key, { card_id: p.card_id, name: p.name, set_code: p.set_code, set_name: p.set_name, tcg_date: p.tcg_date, image_id: p.image_id, printings: [] }); groups.push(seen.get(key)); }
    seen.get(key).printings.push(p);
  }
  return groups;
}

function codeRow(group, onPick) {
  return h('button', { type: 'button', class: 'pick-row', data: { code: group.set_code }, onclick: () => onPick(group.printings, group) },
    h('span', { class: 'pick-code', text: group.set_code }),
    h('span', { class: 'pick-main', text: (group.name ? group.name + ' · ' : '') + (group.set_name || 'Set name not known') }),
    h('span', { class: 'pick-side', text: group.printings.map((p) => p.rarity).join(', ') + (group.tcg_date ? ' · ' + day(group.tcg_date) : '') }));
}

// opts.onPick(printings, info): the printings that share the chosen set code (one per rarity).
// opts.onManual(manualCard): the owner made a temporary manual entry.
export function refSearch(opts) {
  const input = h('input', { type: 'search', class: 'search-input', placeholder: 'Card name, set code (RA01-EN008) or set name', autocomplete: 'off', spellcheck: 'false', 'aria-label': 'Search for a card' });
  const results = h('div', { class: 'search-results' });
  let seq = 0, timer = null;

  async function showCard(cardId, name) {
    const mine = ++seq;
    fill(results, note('Loading ' + (name || 'card') + '...', 'wait'));
    try {
      const data = await get('/api/ref/card/' + encodeURIComponent(cardId));
      if (mine !== seq) return;
      const card = data.card || {};
      const sets = listOf(data, 'sets');
      const rows = sets.map((st) => codeRow({ card_id: card.card_id, name: '', set_code: st.set_code, set_name: st.set_name, tcg_date: st.tcg_date, printings: listOf(st, 'printings') }, opts.onPick));
      fill(results,
        h('div', { class: 'search-back' },
          h('button', { type: 'button', class: 'btn btn-small', text: 'Back to results', onclick: run }),
          h('strong', { text: card.name || name || '' }),
          h('span', { class: 'field-hint', text: 'Pick the set code printed on your card (under the picture, on the right).' })),
        rows.length ? h('div', { class: 'pick-list' }, rows) : note('No printings are listed for this card yet. Use the temporary entry below.', 'wait'));
    } catch (err) {
      if (mine === seq) fill(results, problemNote(err, 'The card look-up'));
    }
  }

  // Every printing of one set, so a set can be browsed by its name (a search shows only the first few).
  async function showSet(setName) {
    const mine = ++seq;
    fill(results, note('Loading ' + setName + '...', 'wait'));
    try {
      const data = await get('/api/ref/set', { name: setName });
      if (mine !== seq) return;
      const groups = byCode(listOf(data, 'printings'));
      fill(results,
        h('div', { class: 'search-back' },
          h('button', { type: 'button', class: 'btn btn-small', text: 'Back to results', onclick: run }),
          h('strong', { text: setName }),
          h('span', { class: 'field-hint', text: count(groups.length, 'card') + ' in this set. Pick yours by its set code.' })),
        groups.length ? h('div', { class: 'pick-list' }, groups.map((g) => codeRow(g, opts.onPick))) : note('No printings are listed for this set yet.', 'wait'));
    } catch (err) {
      if (mine === seq) fill(results, problemNote(err, 'The set look-up'));
    }
  }

  async function run() {
    const q = input.value.trim();
    const mine = ++seq;
    if (q.length < 2) { fill(results, h('p', { class: 'field-hint', text: 'Type at least 2 letters.' })); return; }
    try {
      // the sets with that name are asked for beside the search; no answer there just means no Sets rows
      const [data, setData] = await Promise.all([get('/api/ref/search', { q, limit: LIMIT }),
        q.length >= 3 ? get('/api/ref/sets', { q }).catch(() => null) : null]);
      if (mine !== seq) return;
      const cards = listOf(data, 'cards');
      const groups = byCode(listOf(data, 'printings'));
      const sets = listOf(setData, 'sets');
      const out = [];
      if (sets.length) {
        out.push(h('h4', { text: 'Sets' }), h('div', { class: 'pick-list' }, sets.map((st) =>
          h('button', { type: 'button', class: 'pick-row', data: { set: st.set_name }, onclick: () => showSet(st.set_name) },
            h('span', { class: 'pick-code', text: 'Whole set' }),
            h('span', { class: 'pick-main', text: st.set_name }),
            h('span', { class: 'pick-side', text: count(st.printings, 'printing') + (st.tcg_date ? ' · ' + day(st.tcg_date) : '') + ' · show them all' })))));
      }
      if (groups.length) out.push(h('h4', { text: 'Printings' }), h('div', { class: 'pick-list' }, groups.map((g) => codeRow(g, opts.onPick))));
      if (listOf(data, 'printings').length >= LIMIT) out.push(h('p', { class: 'field-hint', id: 'search-more', text: 'Only the first ' + listOf(data, 'printings').length + ' printings are shown. Type more of the name or set code' + (sets.length ? ', or open a whole set above.' : '.') }));
      if (cards.length) {
        out.push(h('h4', { text: 'Cards' }), h('div', { class: 'card-picks' }, cards.map((c) =>
          h('button', { type: 'button', class: 'card-pick', data: { card: c.card_id }, onclick: () => showCard(c.card_id, c.name) },
            cardPic(c.image_id, c.name, 'thumb'),
            h('span', { class: 'card-pick-name', text: c.name }),
            h('span', { class: 'card-pick-side', text: (c.kind || '') + (c.printings_count != null ? ' · ' + c.printings_count + ' printings' : '') })))));
      }
      if (!out.length) {
        out.push(note('Nothing found for "' + q + '". Check the spelling, or make a temporary entry. The card list only has English printings, so Japanese (JP) and other Asian set codes always need one.', 'wait'),
          h('button', { type: 'button', class: 'btn btn-small', id: 'search-make-manual', text: 'Make a temporary entry for ' + q, onclick: () => openManual(true) }));
      }
      fill(results, out);
    } catch (err) {
      if (mine === seq) fill(results, problemNote(err, 'Card search'));
    }
  }

  input.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(run, 220); });
  input.addEventListener('keydown', (e) => {
    if (e.key !== 'Enter') return;
    e.preventDefault();
    e.stopPropagation();
    clearTimeout(timer);
    run().then(() => { const first = results.querySelector('.pick-row, .card-pick'); if (first && results.querySelectorAll('.pick-row, .card-pick').length === 1) first.click(); });
  });

  const manualLink = h('button', { type: 'button', class: 'linklike', text: 'Card not in the list yet? Make a temporary entry' });
  const manualBox = h('div', { class: 'manual-box', hidden: true });
  function openManual(show) {
    manualBox.hidden = show ? false : !manualBox.hidden;
    if (manualBox.hidden) return;
    if (show) fill(manualBox);                     // from Nothing found: start from what was just searched
    if (!manualBox.firstChild) manualBox.append(manualEntry(input.value.trim(), opts.onManual));
    const empty = Array.from(manualBox.querySelectorAll('input')).find((i) => !i.value);
    (empty || manualBox.querySelector('input')).focus();
    manualBox.scrollIntoView({ block: 'nearest' });
  }
  manualLink.addEventListener('click', () => openManual(false));

  const el = h('div', { class: 'ref-search' }, input, results, h('div', { class: 'manual-wrap' }, manualLink, manualBox));
  return { el, input, focus: () => input.focus(), reset() { input.value = ''; seq++; fill(results); } };
}

// The temporary manual entry for a card or set the data does not have yet.
export function manualEntry(start, onCreated) {
  const isCode = looksLikeSetCode(start);
  const name = h('input', { type: 'text', name: 'manual_name', maxlength: '200', value: isCode ? '' : (start || '') });
  const code = h('input', { type: 'text', name: 'manual_code', maxlength: '24', placeholder: 'ABCD-EN001', spellcheck: 'false',
    value: isCode ? String(start).trim().toUpperCase() : '' });
  const setName = h('input', { type: 'text', name: 'manual_set', maxlength: '200' });
  const rarity = options(h('select', { name: 'manual_rarity' }), [['', 'Not sure yet']].concat(RARITIES.map((r) => [r, r])), '');
  const error = h('p', { class: 'form-error', role: 'alert', hidden: true });
  const btn = h('button', { type: 'submit', class: 'btn', text: 'Use this temporary entry' });
  const form = h('form', { class: 'manual-form', novalidate: true },
    h('p', { class: 'field-hint', text: 'For a new set the app does not know yet. It gets no price until you link it to the real card later; the app offers that when the set code shows up.' }),
    h('div', { class: 'form-row' }, field('Card name', name), field('Set code', code)),
    h('div', { class: 'form-row' }, field('Set name', setName), field('Rarity', rarity)),
    error, btn);
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    e.stopPropagation();
    error.hidden = true;
    if (!name.value.trim()) { error.textContent = 'Type the card name.'; error.hidden = false; return; }
    btn.disabled = true;
    try {
      const r = await post('/api/manual-cards', { name: name.value.trim(), set_code: code.value.trim().toUpperCase() || null, set_name: setName.value.trim() || null, rarity: rarity.value || null });
      const manual = (r && (r.manual || r.manual_card)) || r;
      if (onCreated) onCreated(manual);
    } catch (err) {
      error.textContent = err.message;
      error.hidden = false;
    } finally {
      btn.disabled = false;
    }
  });
  return form;
}
