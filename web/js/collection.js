// Screen 1: the collection. Grid or list, search, filters, sort, paging, totals, select several,
// duplicates, sold and deleted views. Nothing here reloads on its own: the list only changes when the
// owner does something, so it never jumps under a click.
import { h, fill, clear, listOf, price, money, gain, count, readDollars, centsToInput, remember, recall, day, own } from './dom.js';
import { get, post, del, patch } from './api.js';
import { toast, showError, askConfirm, cardPic, problemNote, note, options, modal, field, changed } from './ui.js';
import { store, setting, loadLists, listOptions, KINDS, FRAMES, RARITIES, EDITIONS, EDITION_NAMES, CONDITIONS, LANGUAGES } from './state.js';
import { openCard } from './card.js';
import { band, emptyState } from './art.js';
import { profileListId, drawProfileBar } from './profile.js';

const SORTS = [['name', 'Name'], ['set_code', 'Set code'], ['rarity', 'Rarity'], ['value', 'Price per copy'],
  ['total_value', 'Total price'], ['quantity', 'Quantity'], ['added', 'Date added'], ['gain', 'Gain']];
// Sorts by an amount start with the highest first; the direction button says what it does for each sort.
const HIGH_FIRST = ['value', 'total_value', 'gain', 'quantity'];
function dirWords(sort, dir) {
  if (HIGH_FIRST.includes(sort)) return dir === 'desc' ? 'High to low' : 'Low to high';
  if (sort === 'added') return dir === 'desc' ? 'Newest first' : 'Oldest first';
  return dir === 'asc' ? 'A to Z' : 'Z to A';
}
const VIEWS = [['owned', 'Collection'], ['duplicates', 'Duplicates'], ['sold', 'Sold'], ['deleted', 'Deleted']];

const st = {
  view: 'owned', layout: recall('layout', 'grid') === 'list' ? 'list' : 'grid', costs: false, noCost: false,
  q: '', filters: {}, sort: 'name', dir: 'asc', page: 1, selected: new Set(), seq: 0, built: false, items: [],
};
const el = {};

function confidenceDot(it) {
  if (st.view !== 'owned') return null;
  const c = it.est_cents == null ? 'none' : (['high', 'medium', 'low'].includes(it.confidence) ? it.confidence : 'low');
  const words = c !== 'none' ? 'Confidence: ' + c + (it.basis ? ' (' + it.basis + ')' : '')
    : it.asking_cents != null ? 'No sold-based price. Only an asking price is known, and that is not a value.' : 'No price data';
  return h('span', { class: 'dot dot-' + c, title: words, role: 'img', 'aria-label': words });
}

// "old price, 2026-10-01": shown wherever a value rests on old data; "projected" where it rests on similar sales
function oldMark(it) {
  if (it.projected && it.est_cents != null) {
    return h('span', { class: 'badge badge-projected', text: 'projected',
      title: 'No sale of this exact card is known. The price is projected from sales of similar cards. Open the card to see which.' });
  }
  if (!it.stale || it.est_cents == null) return null;
  return h('span', { class: 'badge badge-stale', text: 'old price' + (it.price_on ? ', ' + day(it.price_on) : ''),
    title: 'The newest price for this card is old, so this value may be out of date.' });
}

function askingWords(it) {
  return 'Asking ' + price(it.asking_cents) + (it.asking_on ? ' on ' + day(it.asking_on) : '') + ', not counted';
}

function profitWords(it) {
  if (it.gain_cents != null) return gain(it.gain_cents);
  return it.cost_known ? 'not known' : 'not known (no cost entered)';
}

function badges(it) {
  const out = [];
  if (it.is_graded) out.push(h('span', { class: 'badge badge-graded', text: ((it.grader || 'Graded') + ' ' + (it.grade || '')).trim() }));
  if (it.flagged_fake) out.push(h('span', { class: 'badge badge-fake', text: 'Fake / proxy' }));
  if (it.is_manual) out.push(h('span', { class: 'badge badge-manual', text: 'Temporary entry' }));
  if (it.extended_art) out.push(h('span', { class: 'badge', text: 'Extended art' }));
  if (it.product_pick_open) {
    out.push(h('span', { class: 'badge badge-version', text: 'Which version?',
      title: 'This printing is sold as more than one version and the prices differ. Open the card and pick which one is yours.' }));
  }
  return out;
}

// TCGplayer's lowest asking price (Near Mint, same printing and edition) under the price. Not for graded
// copies (it is a raw-card number), not on the Sold and Deleted views, and only from a server that sends it.
function askLine(it) {
  if (st.view !== 'owned' && st.view !== 'duplicates') return null;
  const mine = it.ask_cents == null ? null : h('p', { class: 'tile-ask tile-my-ask', title: 'Your own asking price for one copy. It is not the value.' },
    'Your ask ', h('strong', { text: price(it.ask_cents) }));
  if (mine) return mine;
  if (it.is_graded || it.tcg_low_cents == null || it.est_cents == null) return null;
  return h('p', { class: 'tile-ask', title: 'The lowest price a seller asks on TCGplayer for this printing and edition, Near Mint' + (it.tcg_low_on ? ', seen ' + day(it.tcg_low_on) : '') + '. What sellers ask, not what buyers paid.' },
    'TCGplayer lowest ask ', h('strong', { text: price(it.tcg_low_cents) }));
}

function valueLines(it) {
  if (st.view === 'sold') {
    return [h('span', { class: 'v-each', text: 'Sold for ' + money(it.sold_total_cents) + (it.sold_on ? ' on ' + day(it.sold_on) : '') }),
      h('span', { class: 'v-total', text: 'Profit ' + profitWords(it) })];
  }
  if (st.view === 'deleted') return [];
  if (it.est_cents == null && it.asking_cents != null) {
    return [h('span', { class: 'v-each muted', text: 'no sold-based price' }), h('span', { class: 'v-total muted', text: askingWords(it) })];
  }
  if ((it.stale || it.projected) && it.est_cents != null) {
    return [h('span', { class: 'v-each', text: price(it.est_cents) + ' each' }), h('span', { class: 'v-total', text: 'Total ' + price(it.total_value_cents) }), oldMark(it)];
  }
  return [h('span', { class: 'v-each' + (it.est_cents == null ? ' muted' : ''), text: price(it.est_cents) + (it.est_cents == null ? '' : ' each') }),
    it.est_cents == null ? null : h('span', { class: 'v-total', text: 'Total ' + price(it.total_value_cents) })];
}

function selectBox(it) {
  const box = h('input', { type: 'checkbox', class: 'sel', 'aria-label': 'Select ' + it.name, checked: st.selected.has(it.item_id) });
  box.addEventListener('click', (e) => e.stopPropagation());
  box.addEventListener('change', () => {
    if (box.checked) st.selected.add(it.item_id); else st.selected.delete(it.item_id);
    drawBulk();
  });
  return box;
}

function restoreButton(it) {
  return h('button', { type: 'button', class: 'btn btn-small', text: 'Restore', onclick: async (e) => {
    e.stopPropagation();
    try {
      const r = await post('/api/items/' + it.item_id + '/restore');
      toast(it.name + ' is back in the collection.', { changeId: r && r.change_id });
      changed();
    } catch (err) { showError(err); }
  } });
}

function tile(it) {
  const open = () => openCard(it.item_id);
  const t = h('article', { class: 'tile', tabindex: '0', data: { item: it.item_id }, 'aria-label': it.name },
    h('div', { class: 'tile-top' }, st.view === 'owned' ? selectBox(it) : null, confidenceDot(it), h('span', { class: 'qty', text: '×' + it.quantity })),
    cardPic(it.image_id, it.name, 'small', it.picture),
    h('div', { class: 'tile-body' },
      h('h3', { class: 'tile-name', text: it.name }),
      h('p', { class: 'tile-code', text: (it.set_code || 'no set code') + ' · ' + (it.set_name || 'set not known') }),
      h('p', { class: 'tile-rarity', text: it.rarity || 'rarity not set' }),
      h('p', { class: 'tile-meta', text: [EDITION_NAMES[it.edition] || it.edition, it.condition, it.language].filter(Boolean).join(' · ') }),
      h('p', { class: 'tile-badges' }, badges(it)),
      h('p', { class: 'tile-value' }, valueLines(it)),
      askLine(it),
      st.view === 'deleted' ? restoreButton(it) : null));
  t.addEventListener('click', open);
  t.addEventListener('keydown', (e) => { if (e.key === 'Enter' && e.target === t) { e.preventDefault(); e.stopPropagation(); open(); } });
  return t;
}

// ---------------------------------------------------------------- costs mode
// The list with a "Paid" box on each row, to type in what was paid for many cards quickly. Enter, Tab or
// leaving the box saves it through the usual edit (PATCH /api/items/{id}), with Undo in the message like any
// edit. Empty = not entered (unknown, never $0); 0 = it was free (CONTRACT.md section 13). The list does not
// reload after each save, so the rows never jump while the owner types; only the totals are fetched again.

function costMark(text, cls) {
  return h('span', { class: 'cost-mark' + (cls ? ' ' + cls : ''), text });
}

function costBox(it) {
  const box = h('input', { type: 'text', class: 'cost-input', name: 'paid_' + it.item_id, inputmode: 'decimal', autocomplete: 'off',
    placeholder: 'not entered', value: centsToInput(it.paid_total_cents),
    'aria-label': 'What you paid for ' + it.name + ', total for ' + count(it.quantity, 'copy', 'copies') });
  const mark = costMark('');
  const cell = h('td', { class: 'c-cost' }, box, mark);
  let busy = false;
  const save = async () => {
    const got = readDollars(box.value);
    if (got.problem) { fill(mark, 'Not saved: the amount ' + got.problem); mark.className = 'cost-mark bad'; return; }
    const cents = got.cents;
    if (cents === (it.paid_total_cents == null ? null : Number(it.paid_total_cents))) {
      if (mark.classList.contains('bad')) { mark.textContent = ''; mark.className = 'cost-mark'; }
      box.value = centsToInput(cents);
      return;
    }
    if (busy) return;
    busy = true;
    mark.textContent = 'Saving...'; mark.className = 'cost-mark';
    try {
      const r = await patch('/api/items/' + it.item_id, { paid_total_cents: cents });
      it.paid_total_cents = r && r.item ? r.item.paid_total_cents : cents;
      it.cost_known = it.paid_total_cents != null;
      box.value = centsToInput(it.paid_total_cents);
      mark.textContent = it.paid_total_cents == null ? '✓ Cleared (not entered)' : it.paid_total_cents === 0 ? '✓ Saved (free)' : '✓ Saved';
      mark.className = 'cost-mark ok';
      toast(it.paid_total_cents == null ? 'What you paid for ' + it.name + ' is now not entered.' : 'Saved what you paid for ' + it.name + ': ' + money(it.paid_total_cents) + '.',
        { changeId: r && r.change_id });
      refreshTotals();
    } catch (err) {
      fill(mark, 'Not saved: ' + ((err && err.message) || 'the app did not answer.'));
      mark.className = 'cost-mark bad';
    } finally { busy = false; }
  };
  cell.addEventListener('click', (e) => e.stopPropagation());       // a click beside the box does not open the card
  box.addEventListener('change', save);
  box.addEventListener('keydown', (e) => {
    e.stopPropagation();
    if (e.key === 'Enter') { e.preventDefault(); save(); moveCost(box, e.shiftKey ? -1 : 1); }
    if (e.key === 'Tab' && moveCost(box, e.shiftKey ? -1 : 1)) e.preventDefault();
    if (e.key === 'Escape') { box.value = centsToInput(it.paid_total_cents); box.blur(); }
  });
  return cell;
}

// Tab and Enter go to the box of the next row (Shift: the row above). False at the end of the page.
function moveCost(box, step) {
  const boxes = Array.from(el.results.querySelectorAll('.cost-input'));
  const next = boxes[boxes.indexOf(box) + step];
  if (!next) return false;
  next.focus();
  next.select();
  return true;
}

async function refreshTotals() {
  try {
    const data = await get('/api/items', Object.assign(query(), { page_size: 1 }));
    if (st.costs) drawTotals(data || {});
  } catch (e) { /* the totals stay as they were */ }
}

function costsOn() {
  return st.costs && st.view === 'owned';
}

function listRow(it) {
  const tr = h('tr', { class: 'row', tabindex: '0', data: { item: it.item_id } },
    h('td', null, st.view === 'owned' ? selectBox(it) : null),
    h('td', null, confidenceDot(it)),
    h('td', { class: 'c-name' }, h('strong', { text: it.name }), ' ', badges(it)),
    h('td', { text: it.set_code || '' }),
    h('td', { text: it.set_name || '' }),
    h('td', { text: it.rarity || '' }),
    h('td', { text: EDITION_NAMES[it.edition] || it.edition || '' }),
    h('td', { text: it.condition || '' }),
    h('td', { text: it.language || '' }),
    h('td', { class: 'num', text: it.quantity }),
    st.view === 'sold' ? h('td', { class: 'num', text: money(it.sold_total_cents) })
      : st.view === 'deleted' ? h('td')
        : h('td', { class: 'num' + (it.est_cents == null ? ' muted' : '') },
          it.est_cents == null && it.asking_cents != null ? 'no sold-based price (' + askingWords(it) + ')' : price(it.est_cents), ' ', oldMark(it)),
    h('td', { class: 'num', text: st.view === 'sold' ? profitWords(it) : (it.est_cents == null ? '' : price(it.total_value_cents)) }),
    costsOn() ? costBox(it) : null,
    h('td', null, st.view === 'deleted' ? restoreButton(it) : null));
  tr.addEventListener('click', () => openCard(it.item_id));
  tr.addEventListener('keydown', (e) => { if (e.key === 'Enter' && e.target === tr) { e.preventDefault(); e.stopPropagation(); openCard(it.item_id); } });
  return tr;
}

function drawItems(items) {
  if (!items.length) {
    const any = st.q || Object.keys(st.filters).length;
    const words = st.view === 'sold' ? 'Nothing sold yet. Mark a card as sold from its card page.'
      : st.view === 'deleted' ? 'Nothing deleted.'
        : costsOn() && st.noCost ? (any ? 'Every card that matches has a cost entered.' : 'Every card has a cost entered.')
          : any ? 'No cards match. Clear the search or the filters.' : null;
    return words ? note(words, 'wait') : emptyState(note('No cards yet. Go to Add to scan or search for your first card.', 'wait'));
  }
  if (st.layout === 'grid' && !costsOn()) return h('div', { class: 'grid' }, items.map(tile));
  const sold = st.view === 'sold';
  const heads = ['', '', 'Name', 'Set code', 'Set', 'Rarity', 'Edition', 'Cond.', 'Lang.', 'Qty', sold ? 'Sold for' : 'Value each', sold ? 'Profit' : 'Total'];
  if (costsOn()) heads.push('Paid (total for the row)');
  heads.push('');
  return h('div', { class: 'table-wrap' }, h('table', { class: 'table items-table' + (costsOn() ? ' costs-table' : '') },
    h('thead', null, h('tr', null, heads.map((t) => h('th', { text: t })))),
    h('tbody', null, items.map(listRow))));
}

// The numbers come added up from the app (the same sums the Value screen shows); nothing is worked out here.
function drawTotals(data) {
  const t = data.totals || {};
  const cell = (label, text, cls, hint) => h('div', { class: 'total', title: hint || null }, h('span', { class: 'total-label', text: label }), h('span', { class: 'total-num ' + (cls || ''), text }));
  const sign = (c) => (c == null ? '' : (c < 0 ? 'neg' : 'pos'));
  const cards = cell('Cards', (Number(t.cards) || 0).toLocaleString('en-US'));
  const noCost = t.cost_unknown_cards ? cell('No cost entered', count(t.cost_unknown_cards, 'card'), 'warn',
    'These cards have no paid amount. Their cost is unknown, not 0, so they are left out of the cost' + (st.view === 'sold' ? ' and the profit.' : ' and the gain.')) : null;
  if (st.view === 'deleted') { fill(el.totals, cards); return; }
  if (st.view === 'sold') {
    fill(el.totals, cards,
      cell('Sold for', money(t.sold_cents)),
      cell('Fees', money(t.fees_cents)),
      cell('Cost', t.profit_cards ? money(t.cost_cents) : 'not entered'),
      cell('Profit', t.profit_cents == null ? 'not known' : gain(t.profit_cents), sign(t.profit_cents),
        'Sold minus fees minus cost, only for the ' + count(t.profit_cards, 'card') + ' that have a cost entered.'),
      noCost);
    return;
  }
  const known = (Number(t.cards) || 0) - (Number(t.cost_unknown_cards) || 0);
  fill(el.totals, cards,
    cell('Value', price(t.value_cents)),
    cell('Cost', known ? money(t.cost_cents) : 'not entered', '', 'What you paid for the ' + count(known, 'card') + ' that have a cost entered.'),
    cell('Gain', t.gain_cents == null ? 'not known' : gain(t.gain_cents), sign(t.gain_cents),
      'Value minus cost, only for the ' + count(t.gain_cards, 'card') + ' that have both a price and a cost.'),
    noCost,
    cell('No price data', count((Number(t.unpriced) || 0) - (Number(t.asking_only_cards) || 0), 'card'), (t.unpriced - (t.asking_only_cards || 0)) ? 'warn' : ''),
    t.asking_only_cards ? cell('Asking price only', count(t.asking_only_cards, 'card'), 'warn',
      'Only an asking price is known for these cards. An asking price is not a value, so they add nothing to the total.') : null,
    t.stale_cards ? cell('Old prices', count(t.stale_cards, 'card'), 'warn', 'These cards are priced from old data. Their value may be out of date.') : null,
    t.projected_cards ? cell('Projected', price(t.projected_cents), 'warn',
      'Part of the value: ' + count(t.projected_cards, 'card') + ' with no sale of their own, priced from sales of similar cards.') : null);
}

function drawPager(data) {
  const size = Number(data.page_size) || pageSize();
  const pages = Math.max(1, Math.ceil((Number(data.total) || 0) / size));
  const go = (p) => { st.page = Math.min(pages, Math.max(1, p)); load(); };
  fill(el.pager,
    h('button', { type: 'button', class: 'btn btn-small', text: 'Previous', disabled: st.page <= 1, data: { page: 'prev' }, onclick: () => go(st.page - 1) }),
    h('span', { class: 'pager-text', text: 'Page ' + st.page + ' of ' + pages + ' · ' + count(data.total, 'row') }),
    h('button', { type: 'button', class: 'btn btn-small', text: 'Next', disabled: st.page >= pages, data: { page: 'next' }, onclick: () => go(st.page + 1) }));
}

function drawBulk() {
  const n = st.selected.size;
  el.bulk.hidden = n === 0 || st.view !== 'owned';
  el.bulkCount.textContent = count(n, 'row') + ' selected';
}

function pageSize() {
  const n = Number(setting('page_size', 60));
  return Number.isInteger(n) && n >= 1 && n <= 200 ? n : 60;
}

function query() {
  const q = { status: st.view, q: st.q, sort: st.sort, dir: st.dir, page: st.page, page_size: pageSize() };
  for (const k of Object.keys(st.filters)) q[k] = st.filters[k];
  if (!own(st.filters, 'list_id') && profileListId() != null) q.list_id = profileListId();   // the chosen profile
  if (costsOn() && st.noCost) q.no_cost = 1;
  return q;
}

async function loadDuplicates() {
  const mine = ++st.seq;
  el.totals.hidden = true; el.pager.hidden = true;
  try {
    const groups = listOf(await get('/api/items/duplicates'), 'groups', 'duplicates');
    if (mine !== st.seq) return;
    if (!groups.length) { fill(el.results, note('No duplicates. Rows that are the same printing, edition, language, condition and grading would show here to be merged. A row with a paid amount and a row without one are not offered together: enter what you paid on both first.', 'wait')); return; }
    fill(el.results, h('p', { class: 'field-hint', text: 'These rows are the same exact card. Merging adds the quantities and the costs into one row. Rows with a paid amount and rows without one are kept apart, so a cost that was never entered is not counted as 0.' }),
      groups.map((g) => {
        const items = listOf(g, 'items');
        const ids = items.map((it) => it.item_id);
        const first = items[0] || {};
        return h('section', { class: 'dupe' },
          h('div', { class: 'dupe-head' },
            h('strong', { text: first.name || 'Card' }),
            h('span', { class: 'muted', text: [first.set_code, first.rarity, EDITION_NAMES[first.edition] || first.edition, first.condition, first.language].filter(Boolean).join(' · ') }),
            h('button', { type: 'button', class: 'btn btn-small btn-primary', text: 'Merge these ' + items.length + ' rows', onclick: async () => {
              try {
                const r = await post('/api/items/merge', { item_ids: ids });
                toast('Merged ' + items.length + ' rows of ' + (first.name || 'the card') + '.', { changeId: r && r.change_id });
                changed();
              } catch (err) { showError(err); }
            } })),
          h('ul', { class: 'dupe-rows' }, items.map((it) => h('li', null,
            h('button', { type: 'button', class: 'linklike', text: 'Quantity ' + it.quantity + (it.list_name ? ' · list ' + it.list_name : ' · no list') + ' · paid ' + money(it.paid_total_cents), onclick: () => openCard(it.item_id) })))));
      }));
  } catch (err) {
    if (mine === st.seq) fill(el.results, problemNote(err, 'The duplicates view'));
  }
}

export async function load() {
  if (!st.built) return;
  if (st.view === 'duplicates') { drawBulk(); return loadDuplicates(); }
  const mine = ++st.seq;
  el.totals.hidden = false; el.pager.hidden = false;
  el.results.classList.add('is-loading');
  try {
    const data = await get('/api/items', query());
    if (mine !== st.seq) return;
    let items = listOf(data, 'items');
    // an older running app does not know no_cost and sends every row: keep only those without a cost here
    if (costsOn() && st.noCost) items = items.filter((it) => !it.cost_known);
    st.items = items;
    const have = new Set(items.map((it) => it.item_id));
    for (const id of Array.from(st.selected)) if (!have.has(id)) st.selected.delete(id);
    fill(el.results, drawItems(items));
    drawTotals(data || {});
    band(el.totalsHost, 6);
    drawPager(data || {});
    drawBulk();
  } catch (err) {
    if (mine !== st.seq) return;
    fill(el.results, problemNote(err, 'The collection'));
    clear(el.totals); clear(el.pager);
  } finally {
    if (mine === st.seq) el.results.classList.remove('is-loading');
  }
}

function reload() { st.page = 1; load(); }

// ---------------------------------------------------------------- filters

const filterInputs = {};

function readFilters() {
  const f = {};
  for (const key of Object.keys(filterInputs)) {
    const input = filterInputs[key];
    let v = input.type === 'checkbox' ? (input.checked ? '1' : '') : input.value.trim();
    if (v === '') continue;
    if (key === 'min_value' || key === 'max_value') {
      const got = readDollars(v);
      if (got.problem) { toast('The value filter ' + got.problem + ' It is not used.'); continue; }
      if (got.cents == null) continue;
      v = got.cents;
    }
    f[key] = v;
  }
  st.filters = f;
  el.filterCount.textContent = Object.keys(f).length ? ' (' + Object.keys(f).length + ')' : '';
  reload();
}

function buildFilters() {
  const sel = (key, label, items) => {
    filterInputs[key] = options(h('select', { name: 'f_' + key, onchange: readFilters }), [['', 'Any']].concat(items), '');
    return field(label, filterInputs[key]);
  };
  const text = (key, label, listId, placeholder) => {
    filterInputs[key] = h('input', { type: 'text', name: 'f_' + key, list: listId, placeholder: placeholder || 'Any', onchange: readFilters });
    return field(label, filterInputs[key]);
  };
  el.archetypes = h('datalist', { id: 'dl-archetypes' });
  el.sets = h('datalist', { id: 'dl-sets' });
  filterInputs.flagged = h('input', { type: 'checkbox', name: 'f_flagged', onchange: readFilters });
  const panel = h('div', { class: 'filters', id: 'filters', hidden: true },
    sel('kind', 'Type', KINDS), sel('frame', 'Card frame', FRAMES),
    text('archetype', 'Archetype', 'dl-archetypes'), sel('attribute', 'Attribute', []), sel('level', 'Level / Rank', []),
    text('set', 'Set', 'dl-sets'), sel('year', 'Release year', []), sel('rarity', 'Rarity', RARITIES),
    sel('edition', 'Edition', EDITIONS.concat(['Unknown']).map((e) => [e, EDITION_NAMES[e]])),
    sel('condition', 'Condition', CONDITIONS), sel('language', 'Language', LANGUAGES),
    sel('graded', 'Graded', [['1', 'Graded only'], ['0', 'Not graded']]),
    text('min_value', 'Value from ($)', null, '0.00'), text('max_value', 'Value up to ($)', null, 'no limit'),
    sel('list_id', 'List', listOptions()),
    h('label', { class: 'tick' }, filterInputs.flagged, 'Fake / proxy only'),
    h('button', { type: 'button', class: 'btn btn-small', text: 'Clear filters', onclick: () => {
      for (const k of Object.keys(filterInputs)) { if (filterInputs[k].type === 'checkbox') filterInputs[k].checked = false; else filterInputs[k].value = ''; }
      readFilters();
    } }),
    el.archetypes, el.sets);
  return panel;
}

function keepValue(select, items) {
  const v = select.value;
  options(select, [['', 'Any']].concat(items), '');
  if (Array.from(select.options).some((o) => o.value === v)) select.value = v;
}

// The choices that depend on what the owner owns. A missing route leaves the fixed choices in place.
async function loadFilterChoices() {
  keepValue(filterInputs.list_id, listOptions());
  options(el.moveList, listOptions('No list'), el.moveList.value);
  try {
    const f = await get('/api/ref/filters');
    keepValue(filterInputs.attribute, listOf(f, 'attributes').map(String));
    keepValue(filterInputs.level, listOf(f, 'levels').map(String));
    keepValue(filterInputs.year, listOf(f, 'years').map(String));
    const owned = listOf(f, 'rarities');
    if (owned.length) keepValue(filterInputs.rarity, owned.map(String));
    fill(el.archetypes, listOf(f, 'archetypes').map((a) => h('option', { value: a })));
    fill(el.sets, listOf(f, 'sets').map((a) => h('option', { value: a })));
  } catch (e) { /* fixed choices stay */ }
}

// ---------------------------------------------------------------- lists dialog

function manageLists() {
  const body = h('div', { class: 'lists-dialog' });
  const draw = () => {
    const name = h('input', { type: 'text', maxlength: '40', placeholder: 'New list name, e.g. For sale', 'aria-label': 'New list name' });
    const add = async () => {
      if (!name.value.trim()) return;
      try { await post('/api/lists', { name: name.value.trim() }); await loadLists(); draw(); loadFilterChoices(); drawProfileBar(); } catch (err) { showError(err); }
    };
    name.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); e.stopPropagation(); add(); } });
    fill(body,
      store.lists.length ? h('ul', { class: 'plain-list' }, store.lists.map((l) => {
        const edit = h('input', { type: 'text', maxlength: '40', value: l.name, 'aria-label': 'Name of list ' + l.name });
        return h('li', { class: 'list-line' }, edit,
          h('span', { class: 'muted', text: count(l.cards, 'card') + (l.value_cents != null ? ' · ' + price(l.value_cents) : '') }),
          h('button', { type: 'button', class: 'btn btn-small', text: 'Rename', onclick: async () => {
            try { await patch('/api/lists/' + l.list_id, { name: edit.value.trim() }); await loadLists(); draw(); loadFilterChoices(); drawProfileBar(); changed(); } catch (err) { showError(err); }
          } }),
          h('button', { type: 'button', class: 'btn btn-small btn-danger', text: 'Delete', onclick: async () => {
            try { await del('/api/lists/' + l.list_id); await loadLists(); draw(); loadFilterChoices(); drawProfileBar(); changed(); } catch (err) { showError(err); }
          } }));
      })) : note('No lists yet. Lists are your own groups: Binder, For sale, Deck...', 'wait'),
      h('div', { class: 'joined' }, name, h('button', { type: 'button', class: 'btn btn-primary', text: 'Add list', onclick: add })),
      h('p', { class: 'field-hint', text: 'A list can only be deleted when no cards are in it.' }));
  };
  draw();
  modal('Your lists', body, [{ label: 'Close' }]);
}

// ---------------------------------------------------------------- build

function build(root) {
  const search = h('input', { type: 'search', id: 'col-search', class: 'search-input', placeholder: 'Search name, set code or set name', 'aria-label': 'Search the collection', autocomplete: 'off' });
  let timer = null;
  search.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(() => { st.q = search.value.trim(); reload(); }, 250); });
  search.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); e.stopPropagation(); clearTimeout(timer); st.q = search.value.trim(); reload(); } });

  const views = h('div', { class: 'seg', role: 'group', 'aria-label': 'Which cards to show' }, VIEWS.map(([v, label]) =>
    h('button', { type: 'button', class: 'seg-btn' + (v === st.view ? ' on' : ''), data: { view: v }, text: label, onclick: (e) => {
      st.view = v; st.selected.clear();
      for (const b of views.children) b.classList.toggle('on', b === e.currentTarget);
      drawCostBar();
      reload();
    } })));

  const layout = el.layout = h('div', { class: 'seg', role: 'group', 'aria-label': 'Grid or list' }, [['grid', 'Grid'], ['list', 'List']].map(([v, label]) =>
    h('button', { type: 'button', class: 'seg-btn' + (v === st.layout ? ' on' : ''), data: { layout: v }, text: label, onclick: (e) => {
      st.layout = v; remember('layout', v);
      for (const b of layout.children) b.classList.toggle('on', b === e.currentTarget);
      if (st.view !== 'duplicates') fill(el.results, drawItems(st.items));
    } })));

  const sort = options(h('select', { id: 'col-sort', 'aria-label': 'Sort by', onchange: () => {
    st.sort = sort.value;
    st.dir = HIGH_FIRST.includes(st.sort) ? 'desc' : 'asc';
    dir.textContent = dirWords(st.sort, st.dir);
    reload();
  } }), SORTS, st.sort);
  const dir = h('button', { type: 'button', class: 'btn btn-small', id: 'col-dir', text: dirWords(st.sort, st.dir), title: 'Change the sort direction', onclick: () => {
    st.dir = st.dir === 'asc' ? 'desc' : 'asc';
    dir.textContent = dirWords(st.sort, st.dir);
    reload();
  } });
  // One click: the most valuable copies first. The sort box and the direction button follow.
  const byPrice = h('button', { type: 'button', class: 'btn btn-small', id: 'col-price-sort', text: 'Price: high to low', title: 'Show the most valuable cards first', onclick: () => {
    st.sort = 'value';
    st.dir = 'desc';
    sort.value = 'value';
    dir.textContent = dirWords(st.sort, st.dir);
    reload();
  } });

  el.filterCount = h('span');
  const filters = buildFilters();
  const filterBtn = h('button', { type: 'button', class: 'btn btn-small', id: 'col-filter-btn', 'aria-expanded': 'false', 'aria-controls': 'filters', onclick: () => {
    filters.hidden = !filters.hidden;
    filterBtn.setAttribute('aria-expanded', String(!filters.hidden));
  } }, 'Filters', el.filterCount);

  el.moveList = options(h('select', { 'aria-label': 'List to move to' }), listOptions('No list'), '');
  el.bulkCount = h('strong');
  el.bulk = h('div', { class: 'bulk', hidden: true }, el.bulkCount,
    el.moveList,
    h('button', { type: 'button', class: 'btn btn-small', id: 'bulk-move', text: 'Move to list', onclick: async () => {
      const ids = Array.from(st.selected);
      try {
        const r = await post('/api/items/move', { item_ids: ids, list_id: el.moveList.value === '' ? null : Number(el.moveList.value) });
        st.selected.clear();
        toast('Moved ' + count(ids.length, 'row') + '.', { changeId: r && r.change_id, changeIds: r && r.change_ids });
        changed();
      } catch (err) { showError(err); }
    } }),
    h('button', { type: 'button', class: 'btn btn-small btn-danger', id: 'bulk-delete', text: 'Delete', onclick: async () => {
      const ids = Array.from(st.selected);
      if (!(await askConfirm('Delete ' + count(ids.length, 'row') + '?', 'They move to the Deleted view. You can undo this, or restore them later.', 'Delete', true))) return;
      const done = [];
      try {
        for (const id of ids) { const r = await del('/api/items/' + id); if (r && r.change_id != null) done.push(r.change_id); st.selected.delete(id); }
        toast('Deleted ' + count(ids.length, 'row') + '.', { changeIds: done });
      } catch (err) {
        showError(err);
        if (done.length) toast('Deleted ' + count(done.length, 'row') + ' before that problem.', { changeIds: done });
      }
      changed();
    } }),
    h('button', { type: 'button', class: 'btn btn-small', text: 'Clear selection', onclick: () => { st.selected.clear(); fill(el.results, drawItems(st.items)); drawBulk(); } }));

  // Costs mode: a Paid box on every row of the list. Only on the Collection view (not Sold or Deleted).
  el.costsBtn = h('button', { type: 'button', class: 'btn btn-small', id: 'col-costs-btn', 'aria-pressed': 'false', text: 'Enter costs',
    title: 'Type what you paid for many cards in one list', onclick: () => {
      st.costs = !st.costs;
      if (st.costs) st.noCost = true;                           // start with the cards that still need a cost
      drawCostBar();
      reload();
    } });
  el.noCost = h('input', { type: 'checkbox', id: 'col-nocost', onchange: () => { st.noCost = el.noCost.checked; reload(); } });
  el.costBar = h('div', { class: 'cost-bar', id: 'col-cost-bar', hidden: true },
    h('p', { class: 'field-hint', text: 'Type what you paid for each row, in total for all its copies, like 12.50. Enter or Tab saves it and goes to the next row. Leave a box empty when you do not know: the cost stays "not entered", never $0. Type 0 for a card you got for free.' }),
    h('label', { class: 'tick' }, el.noCost, 'Only cards with no cost'),
    h('button', { type: 'button', class: 'btn btn-small', id: 'col-costs-done', text: 'Done', onclick: () => { st.costs = false; drawCostBar(); reload(); } }));
  el.totals = h('div', { class: 'totals', id: 'col-totals', 'aria-label': 'Totals for the cards shown' });
  el.totalsHost = h('div', { class: 'art-host art-hero', id: 'col-totals-art' }, el.totals);
  el.results = h('div', { class: 'results', id: 'col-results' });
  el.pager = h('div', { class: 'pager', id: 'col-pager' });

  fill(root,
    h('div', { class: 'toolbar' }, search, views, layout,
      h('span', { class: 'toolbar-group' }, byPrice, sort, dir), filterBtn,
      h('button', { type: 'button', class: 'btn btn-small', text: 'Lists', onclick: manageLists }), el.costsBtn),
    filters, el.costBar, el.totalsHost, el.bulk, el.results, el.pager);
  st.built = true;
}

function drawCostBar() {
  el.costsBtn.hidden = st.view !== 'owned';
  el.layout.hidden = costsOn();                               // costs mode is always the list
  el.costsBtn.setAttribute('aria-pressed', String(costsOn()));
  el.costsBtn.classList.toggle('on', costsOn());
  el.costBar.hidden = !costsOn();
  el.noCost.checked = st.noCost;
}

export function show(root) {
  if (!st.built) build(root);
  loadFilterChoices();
  load();
}

export function refresh() {
  if (st.built) { loadFilterChoices(); load(); }
}
