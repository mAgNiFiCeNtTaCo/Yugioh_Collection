// Screen 4: the card page, a panel that slides over the page. Esc closes it.
import { h, fill, clear, listOf, price, money, gain, day, today, readDollars, centsToInput, count, remember, recall } from './dom.js';
import { get, post, patch, del } from './api.js';
import { toast, showError, askConfirm, cardPic, problemNote, note, modal, field, options, changed, loadInto, localTime } from './ui.js';
import { itemForm } from './itemform.js';
import { artPicker } from './artpick.js';
import { lineChart } from './chart.js';
import { EDITION_NAMES, PLATFORMS } from './state.js';
import { backdrop } from './art.js';

let panel = null;
let current = null;
let seq = 0;

export function cardOpen() {
  return !!panel && !panel.hidden;
}

export function closeCard() {
  if (!panel) return;
  panel.hidden = true;
  document.getElementById('card-back').hidden = true;
  current = null;
  seq++;
}

function conditionWords(it) {
  if (it.is_graded) return ((it.grader || 'Graded') + ' ' + (it.grade || '')).trim();
  return it.condition || '';
}

// The estimate written out as a sentence, as the owner asked.
export function estimateSentence(it, est) {
  const who = [it.name, it.set_code, it.rarity, EDITION_NAMES[it.edition] || it.edition, conditionWords(it)].filter(Boolean).join(', ');
  const parts = [];
  if (it.status === 'sold') {
    parts.push(who + '.');
  } else if (est && est.value_cents == null && est.asking && est.asking.cents != null) {
    const a = est.asking;
    parts.push(who + ': no sold-based price, so the app gives no value.');
    parts.push((a.count > 1 ? 'Asking prices only (' + a.count + ' of them, middle ' + price(a.cents) + ', newest ' + day(a.observed_on) + ')'
      : 'Asking price only: ' + price(a.cents) + ' on ' + day(a.observed_on)) + (a.label ? ', from ' + a.label : '') + (/[.!?]$/.test(a.label || '') ? '' : '.'));
    parts.push('An asking price is what a seller wants, not what the card sold for, so this card adds nothing to the collection total.');
  } else if (est && est.projected && est.value_cents != null) {
    const p = est.projected;
    parts.push(who + ': projected ' + price(est.value_cents) + ' (range ' + price(est.low_cents) + ' to ' + price(est.high_cents) + ', confidence: low)' +
      (p.graded_floor ? ', the price of an ungraded copy, as a floor for the ' + p.graded_floor : '') + '.');
    parts.push('No sale of this exact card is known. Similar sales: ' + (p.pair_count === 1 ? 'one other ' : p.pair_count + ' other ') + p.rarity +
      (p.pair_count === 1 ? ' card' : ' cards') + ' sold for about ' + (p.ratio_words || p.ratio) + 'x the same card\'s ' + p.from_rarity + ' (' +
      listOf(p, 'pairs').slice(0, 5).map((s) => s.name + ' ' + price(s.cents) + ' vs ' + price(s.base_cents)).join('; ') + (p.pair_count > 5 ? '; and more' : '') + ').');
    parts.push('This card\'s ' + p.from_rarity + ' sells for ' + price(p.base.cents) + ' (TCGplayer market price, ' + day(p.base.on) + ').' +
      (p.capped ? ' Lowered to its cheapest TCGplayer listing.' : ''));
  } else if (!est || est.value_cents == null) {
    parts.push(who + ': no price data.');
    if (est && est.basis && est.basis !== 'no price data') parts.push(est.basis + '.');
  } else {
    parts.push(who + ': estimated ' + price(est.value_cents) + ' (range ' + price(est.low_cents) + ' to ' + price(est.high_cents) +
      ', confidence: ' + (est.confidence || 'low') + ').');
    const used = listOf(est, 'sources').filter((sr) => sr.used).map((sr) => (sr.label || sr.source) + ' ' + price(sr.usd_cents) + ' (' + day(sr.observed_on) + ')');
    if (used.length) parts.push(used.join(', ') + '.');
    if (est.stale) parts.push('The newest price is old (' + day(est.price_on) + '), so treat this as a rough number.');
  }
  if (it.status === 'sold') {
    parts.push('Sold for ' + money(it.sold_total_cents) + (it.sold_on ? ' on ' + day(it.sold_on) : '') + (it.sold_platform ? ' (' + it.sold_platform + ')' : '') +
      ', fees ' + money(it.sold_fees_cents == null ? 0 : it.sold_fees_cents) + '.');
    parts.push(it.cost_known ? 'Cost ' + money(it.cost_total_cents) + '; profit ' + gain(it.gain_cents) + '.'
      : 'What you paid is not entered, so the profit is not known. Enter it under Correct this sale.');
  } else if (it.status === 'deleted') {
    parts.push('This row is deleted.');
  } else if (it.cost_known && est && est.value_cents == null) {
    parts.push('You paid ' + money(it.cost_total_cents) + (it.quantity > 1 ? ' for ' + it.quantity + ' copies' : '') + '. With no value there is no gain to show.');
  } else if (it.cost_known) {
    parts.push('You paid ' + money(it.cost_total_cents) + (it.quantity > 1 ? ' for ' + it.quantity + ' copies' : '') + '; gain ' + gain(it.gain_cents) + '.');
  } else {
    parts.push('What you paid is not entered, so the gain is not known.');
  }
  return parts.join(' ');
}

// What kind of price a source gives, in plain words.
const KIND_WORDS = { sold: 'Sold for (a finished sale)', market: 'Market price (worked out from recent sales)',
  asking: 'Asking price (a listing, not a sale)', guide: 'Price guide (built from sales)' };

function sourcesTable(est) {
  const rows = listOf(est, 'sources');
  if (!rows.length) return note('No source has a price for this exact card.', 'wait');
  return h('div', { class: 'table-wrap' }, h('table', { class: 'table sources-table' },
    h('thead', null, h('tr', null, ['Source', 'What kind of price', 'Price', 'Date', 'Used', 'Notes'].map((t) => h('th', { text: t })))),
    h('tbody', null, rows.map((sr) => {
      const notes = [];
      if (!sr.used && sr.why_not) notes.push('Not used: ' + sr.why_not);
      if (sr.stale) notes.push('Old price, last seen ' + day(sr.observed_on));
      if (sr.original && sr.original.currency && sr.original.currency !== 'USD') {
        notes.push('Was ' + (sr.original.amount_cents / 100).toFixed(2) + ' ' + sr.original.currency + ', converted at ' + sr.original.fx_rate + ' (rate of ' + day(sr.original.fx_date) + ')');
      }
      return h('tr', { class: sr.used ? '' : 'unused' },
        h('td', { text: sr.label || sr.source || '' }),
        h('td', { text: KIND_WORDS[sr.kind] || 'Not stated' }),
        h('td', { class: 'num', text: price(sr.usd_cents) }),
        h('td', { text: day(sr.observed_on) }),
        h('td', { text: sr.used ? 'Yes' : 'No' }),
        h('td', { class: sr.stale ? 'warn' : '' , text: notes.join('. ') }));
    }))));
}

const ASIAN = { JP: 'Japanese', AE: 'Asian English' };

// The set code as printed on a Japanese or Asian-English copy, worked out from the English one (RA05-EN085 to
// RA05-JP085). Only used when the app could not check the real code (an older running app, or no answer).
function guessAsianCode(it) {
  const code = String(it.set_code || '');
  const tag = it.language === 'JP' ? 'JP' : 'AE';
  return code.replace(/-(EN|E|JP|JA|AE|A|KR)(?=[0-9A-Z]*\d)/, '-' + tag);
}

// Which code the look-up buttons search for. The app answers asian_code_state on the card (CONTRACT.md 13):
// found / own = the real code from YAML Yugi or the card itself; unclear / none = no code, search by name;
// not_checked = the page asks for it (askAsian); failed, or an older app without the field = the guess.
// -> { code, byName, words } where words is the sentence for the hover text.
function asianSearch(it) {
  const state = it.asian_code_state;
  if (state === undefined) {
    const code = guessAsianCode(it);
    return { code, byName: !code, words: code ? 'The code ' + code + ' is a guess from the English code.' : '' };
  }
  if ((state === 'found' || state === 'own') && it.asian_code) return { code: it.asian_code, byName: false, words: it.asian_code_note || '' };
  if (state === 'unclear' || state === 'none') return { code: '', byName: true, words: it.asian_code_note || '' };
  const code = guessAsianCode(it);
  const why = state === 'not_checked' ? 'Checking the exact code. For now ' + code + ' is a guess from the English code.' : (it.asian_code_note || '');
  return { code, byName: !code, words: why };
}

function ebayLink(it) {
  const asian = ASIAN[it.language] ? asianSearch(it) : null;
  const code = asian ? asian.code : it.set_code;
  const words = [it.name, code, it.rarity, ASIAN[it.language]].filter(Boolean).join(' ');
  const url = 'https://www.ebay.com/sch/i.html?_nkw=' + encodeURIComponent(words) + '&LH_Sold=1&LH_Complete=1';
  return h('a', { class: 'btn btn-small', id: 'ebay-link', href: url, target: '_blank', rel: 'noopener noreferrer',
    title: 'Opens eBay in your browser. The app reads nothing from eBay.' + (asian && asian.words ? ' ' + asian.words : ''), text: 'Open eBay sold listings' });
}

// Shops for Japanese and Asian-English cards, opened in the owner's browser; the app reads nothing from them.
// The search uses the exact Asian code when the app knows it, else the card's name.
function asianLinks(it) {
  if (!ASIAN[it.language]) return [];
  const { code, words } = asianSearch(it);
  const what = code || it.name;
  const out = [];
  if (it.language === 'JP') {
    out.push(h('a', { class: 'btn btn-small', id: 'yuyutei-link', target: '_blank', rel: 'noopener noreferrer',
      href: 'https://yuyu-tei.jp/sell/ygo/s/search?search_word=' + encodeURIComponent(what),
      title: 'Opens the Japanese shop Yuyu-tei in your browser, searching ' + what + '. Prices are in yen. The app reads nothing from it.' + (words ? ' ' + words : ''),
      text: 'Look up on Yuyu-tei' }));
  }
  out.push(h('a', { class: 'btn btn-small', id: 'tcgrepublic-link', target: '_blank', rel: 'noopener noreferrer',
    href: 'https://www.google.com/search?q=' + encodeURIComponent('site:tcgrepublic.com ' + what),
    title: 'Searches TCG Republic\'s pages for ' + what + ' in your browser. The app reads nothing from it.' + (words ? ' ' + words : ''),
    text: 'Look up on TCG Republic' }));
  return out;
}

// A Japanese or Asian-English card whose code the app has not checked yet: ask once (the app looks it up in
// YAML Yugi and keeps the answer 30 days), then redraw the three look-up buttons in place.
async function askAsian(it, mine) {
  if (!ASIAN[it.language] || it.asian_code_state !== 'not_checked') return;
  let got = null;
  try { got = await get('/api/items/' + it.item_id + '/asian-code'); } catch (e) { got = null; }
  if (mine !== seq || !panel) return;
  Object.assign(it, got && got.asian_code_state ? got : { asian_code_state: 'failed', asian_code: null,
    asian_code_note: 'The exact code could not be checked just now, so the buttons use a guess from the English code.' });
  for (const link of [ebayLink(it), ...asianLinks(it)]) {
    const old = panel.querySelector('#' + link.id);
    if (old) old.replaceWith(link);
  }
  panel.dataset.asian = it.asian_code_state;
}

// PriceCharting's own search page in the owner's browser: the owner reads it there; the app fetches nothing
// from pricecharting.com (its prices need the paid key, CONTRACT.md section 9).
function priceChartingLink(it) {
  const words = [it.name, it.set_code].filter(Boolean).join(' ');
  const url = 'https://www.pricecharting.com/search-products?type=prices&q=' + encodeURIComponent(words);
  return h('a', { class: 'btn btn-small', id: 'pricecharting-link', href: url, target: '_blank', rel: 'noopener noreferrer', title: 'Opens PriceCharting in your browser. The app reads nothing from PriceCharting.', text: 'Look up on PriceCharting' });
}

// The exact TCGplayer product (the one the price comes from) in the owner's browser, to see the live listings
// before a sale. The app reads nothing from tcgplayer.com; net.py refuses it.
function tcgplayerLink(it) {
  const id = Number(it.price_product_id);
  if (!Number.isInteger(id) || id <= 0) return [];
  return [h('a', { class: 'btn btn-small', id: 'tcgplayer-link', href: 'https://www.tcgplayer.com/product/' + id, target: '_blank', rel: 'noopener noreferrer',
    title: 'Opens this printing on TCGplayer in your browser, with the live listings. The prices in the app are from TCGplayer\'s daily numbers. The app reads nothing from TCGplayer\'s site.',
    text: 'Open on TCGplayer' })];
}

function addPriceDialog(it) {
  // the last choices come back, so pricing a stack of cards from one site is a few keys each
  const last = recall('lastPrice', {}) || {};
  const PLACES = ['eBay sold', 'eBay Terapeak (sold)', 'eBay asking', 'TCGplayer listing', 'TCG Republic', 'Yuyu-tei', 'PriceCharting',
    'Whatnot sale', 'Local store', 'Card show', 'Other'];
  const pick = (value, allowed, fallback) => (allowed.includes(value) ? value : fallback);
  const kind = options(h('select', { name: 'obs_kind' }), [['sold', 'Sold for (a finished sale)'], ['asking', 'Asking (a listing, not sold)']],
    pick(last.kind, ['sold', 'asking'], 'sold'));
  const label = options(h('select', { name: 'obs_label' }), PLACES, pick(last.label, PLACES, 'eBay sold'));
  kind.addEventListener('change', () => { if (label.value.startsWith('eBay')) label.value = kind.value === 'sold' ? 'eBay sold' : 'eBay asking'; });
  const amount = h('input', { type: 'text', name: 'obs_amount', inputmode: 'decimal', placeholder: '0.00' });
  const MONEY = ['USD', 'EUR', 'GBP', 'CAD', 'AUD', 'JPY'];
  const currency = options(h('select', { name: 'obs_currency' }), MONEY, pick(last.currency, MONEY, 'USD'));
  // shops that sell only to buyers or only in one currency set the matching kind and currency
  label.addEventListener('change', () => {
    if (label.value === 'Yuyu-tei') { currency.value = 'JPY'; kind.value = 'asking'; }
    if (label.value === 'TCG Republic') { currency.value = 'USD'; kind.value = 'asking'; }
    if (label.value === 'eBay Terapeak (sold)') kind.value = 'sold';
  });
  const when = h('input', { type: 'date', name: 'obs_date', value: today(), max: today() });
  const noteBox = h('input', { type: 'text', name: 'obs_note', maxlength: '300' });
  const body = h('div', null,
    h('p', { class: 'field-hint', text: 'A price you saw yourself for this exact card (same rarity, edition and condition). It is saved as your own note, with the label and date, and counts in the estimate.' }),
    h('div', { class: 'form-row' }, field('What kind', kind), field('Where', label)),
    h('div', { class: 'form-row' }, field('Price for one copy', h('span', { class: 'joined' }, amount, currency)), field('Date', when)),
    field('Note', noteBox));
  modal('Add a price you saw', body, [{ label: 'Cancel' }, { label: 'Save price', primary: true, action: async () => {
    const got = readDollars(amount.value);
    if (got.problem) throw new Error('The price ' + got.problem);
    const cents = got.cents;
    if (cents == null || cents <= 0) throw new Error('Type the price, like 12.50.');
    const b = { edition: it.edition, language: it.language, condition: it.condition, grader: it.is_graded ? it.grader : null, grade: it.is_graded ? it.grade : null,
      amount_cents: cents, currency: currency.value, observed_on: when.value || today(), kind: kind.value, label: label.value + ' (typed in by you)', note: noteBox.value.trim() || null };
    if (it.printing_id != null) b.printing_id = it.printing_id; else b.manual_id = it.manual_id;
    // the price is for the version of the printing this row is (when one was picked)
    if (it.printing_id != null && it.tcg_product_id != null) b.tcg_product_id = it.tcg_product_id;
    await post('/api/prices/manual', b);
    remember('lastPrice', { kind: kind.value, label: label.value, currency: currency.value });
    toast('Price saved.');
    changed();
    openCard(it.item_id);
  } }]);
}

function sellDialog(it) {
  const qty = h('input', { type: 'number', name: 'sell_qty', min: '1', max: it.quantity, step: '1', value: 1 });
  const total = h('input', { type: 'text', name: 'sell_total', inputmode: 'decimal', placeholder: '0.00' });
  const fees = h('input', { type: 'text', name: 'sell_fees', inputmode: 'decimal', placeholder: '0.00' });
  const when = h('input', { type: 'date', name: 'sell_date', value: today(), max: today() });
  const platform = options(h('select', { name: 'sell_platform' }), PLATFORMS, 'Whatnot');
  const body = h('div', null,
    h('div', { class: 'form-row' }, field('How many (you have ' + it.quantity + ')', qty), field('Where', platform)),
    h('div', { class: 'form-row' }, field('Sold for (total)', total), field('Fees and shipping you paid', fees), field('Date', when)));
  modal('Mark as sold: ' + it.name, body, [{ label: 'Cancel' }, { label: 'Mark as sold', primary: true, action: async () => {
    const q = Number(qty.value);
    if (!Number.isInteger(q) || q < 1) throw new Error('Quantity must be 1 or more.');
    if (q > it.quantity) throw new Error('You only have ' + it.quantity + '.');
    const sold = readDollars(total.value), fee = readDollars(fees.value);
    if (sold.problem) throw new Error('The sold amount ' + sold.problem);
    if (fee.problem) throw new Error('The fees ' + fee.problem);
    const t = sold.cents, f = fee.cents;
    if (t == null) throw new Error('Type what it sold for, like 12.50.');
    if (f != null && f > t && !(await feesOk(f, t))) return false;
    const r = await post('/api/items/' + it.item_id + '/sell', { quantity: q, sold_total_cents: t, sold_fees_cents: f == null ? 0 : f, sold_on: when.value || today(), sold_platform: platform.value });
    toast('Marked ' + count(q, 'copy', 'copies') + ' of ' + it.name + ' as sold.', { changeId: r && r.change_id });
    closeCard();
    changed();
  } }]);
}

// Fees above the sale amount are possible (a sale at a loss) but far more often a slip, so the page asks.
function feesOk(fees, total) {
  return askConfirm('Fees are more than the sale', 'You typed fees of ' + money(fees) + ' on a sale of ' + money(total) + '. That is a loss before the cost of the card. Is that right?', 'Yes, save it', false);
}

// A sold row: correct the sale (amount, fees, date, place, what you paid) or remove it. Both can be undone.
function saleForm(box, it) {
  const total = h('input', { type: 'text', name: 'sale_total', inputmode: 'decimal', value: centsToInput(it.sold_total_cents) });
  const fees = h('input', { type: 'text', name: 'sale_fees', inputmode: 'decimal', value: centsToInput(it.sold_fees_cents) });
  const paid = h('input', { type: 'text', name: 'sale_paid', inputmode: 'decimal', value: centsToInput(it.paid_total_cents), placeholder: 'not entered' });
  const when = h('input', { type: 'date', name: 'sale_date', value: day(it.sold_on), max: today() });
  const platform = options(h('select', { name: 'sale_platform' }), PLATFORMS, it.sold_platform || 'Other');
  const problem = h('p', { class: 'note note-error', id: 'sale-problem', hidden: true });
  const say = (text) => { problem.textContent = text; problem.hidden = !text; };
  const save = h('button', { type: 'button', class: 'btn btn-primary', id: 'sale-save', text: 'Save the correction', onclick: async () => {
    say('');
    const sold = readDollars(total.value), fee = readDollars(fees.value), cost = readDollars(paid.value);
    if (sold.problem) return say('The sold amount ' + sold.problem);
    if (fee.problem) return say('The fees ' + fee.problem);
    if (cost.problem) return say('The paid amount ' + cost.problem);
    if (sold.cents == null) return say('Type what it sold for, like 12.50.');
    if (!when.value) return say('Pick the day it was sold.');
    if (fee.cents != null && fee.cents > sold.cents && !(await feesOk(fee.cents, sold.cents))) return undefined;
    try {
      const r = await patch('/api/items/' + it.item_id, { sold_total_cents: sold.cents, sold_fees_cents: fee.cents == null ? 0 : fee.cents,
        sold_on: when.value, sold_platform: platform.value, paid_total_cents: cost.cents });
      toast('Sale of ' + it.name + ' corrected.', { changeId: r && r.change_id });
      changed();
      openCard(it.item_id);
    } catch (err) { say((err && err.message) || 'The correction was not saved.'); }
    return undefined;
  } });
  const remove = h('button', { type: 'button', class: 'btn btn-danger', id: 'sale-remove', text: 'Remove this sale', onclick: async () => {
    if (!(await askConfirm('Remove this sale of ' + it.name + '?', 'The sold row moves to the Deleted view and leaves the sold history and the profit totals. The ' +
      count(it.quantity, 'copy', 'copies') + ' do not come back into the collection: add them again if the sale never happened. You can undo this.', 'Remove the sale', true))) return;
    try {
      const r = await del('/api/items/' + it.item_id);
      toast('Removed the sale of ' + it.name + '.', { changeId: r && r.change_id });
      closeCard();
      changed();
    } catch (err) { showError(err); }
  } });
  fill(box,
    h('p', { class: 'field-hint', text: 'This is the record of a sale of ' + count(it.quantity, 'copy', 'copies') + '. You can correct what it sold for, the fees, the day, the place and what you paid. The card itself and the quantity stay as they were sold.' }),
    h('div', { class: 'form-row' }, field('Sold for (total)', total), field('Fees and shipping you paid', fees), field('What you paid for the card (total)', paid)),
    h('div', { class: 'form-row' }, field('Date sold', when), field('Place it was sold', platform)),
    problem, h('div', { class: 'card-actions' }, save, remove));
}

function alertDialog(it) {
  const pctIn = h('input', { type: 'number', name: 'card_alert_pct', min: '1', max: '1000', step: '1', value: 20 });
  const daysIn = h('input', { type: 'number', name: 'card_alert_days', min: '1', max: '365', step: '1', value: 7 });
  modal('Alert for ' + it.name, h('div', { class: 'form-row' }, field('Tell me when it moves up or down by at least (%)', pctIn), field('Within (days)', daysIn)),
    [{ label: 'Cancel' }, { label: 'Add alert', primary: true, action: async () => {
      const p = Number(pctIn.value), d = Number(daysIn.value);
      if (!Number.isInteger(p) || p < 1 || !Number.isInteger(d) || d < 1) throw new Error('The percent and the days must be whole numbers of 1 or more.');
      await post('/api/alerts', { kind: 'pct_change', item_id: it.item_id, pct: p, days: d });
      toast('Alert added. It shows on the Value tab when it fires.');
    } }]);
}

async function showHistory(it) {
  const box = h('div', { class: 'history' });
  modal('Change history: ' + it.name, box, [{ label: 'Close' }], { wide: true });
  await loadInto(box, get('/api/changes', { item_id: it.item_id, page: 1, page_size: 100 }), (data) => {
    const rows = listOf(data, 'changes');
    if (!rows.length) return note('No changes recorded for this card yet.', 'wait');
    return h('ul', { class: 'plain-list' }, rows.map((c) => h('li', { class: c.undone ? 'muted' : '' },
      h('span', { class: 'when', text: localTime(c.at) }), ' ', c.summary || c.action || '', c.undone ? ' (undone)' : '')));
  }, 'The change history');
}

async function drawChart(box, it) {
  if (it.printing_id == null) { fill(box, note('A temporary entry has no price history.', 'wait')); return; }
  await loadInto(box, get('/api/prices/history', { item_id: it.item_id, days: 365 }), (data) => {
    const pts = listOf(data, 'points');
    const product = data && data.product;
    const about = [];
    if (product && product.name) about.push('Prices of ' + product.name + (product.set_name ? ' (' + product.set_name + ')' : '') + (data.edition ? ', ' + (EDITION_NAMES[data.edition] || data.edition) : '') + '.');
    if (data && data.note) about.push(data.note);
    return [about.length ? h('p', { class: 'field-hint', id: 'chart-about', text: about.join(' ') }) : null, lineChart([
      { name: 'TCGplayer market', cls: 'line-a', points: pts.map((p) => ({ day: p.day, cents: p.market_cents })) },
      { name: 'Lowest asking', cls: 'line-b', points: pts.map((p) => ({ day: p.day, cents: p.low_cents })) },
    ], { label: 'Price of this printing over time', empty: 'No price history for this printing yet.' })];
  }, 'The price chart');
}

async function editForm(box, it) {
  let printings = [];
  if (it.printing_id != null && it.set_code) {
    try {
      printings = listOf(await get('/api/ref/by-code', { code: it.set_code }), 'printings').filter((p) => p.card_id === it.card_id);
    } catch (e) { printings = []; }
    if (!printings.some((p) => p.printing_id === it.printing_id)) {
      printings.push({ printing_id: it.printing_id, card_id: it.card_id, rarity: it.rarity, set_code: it.set_code, editions: [] });
    }
  }
  // "Which picture is yours?": for a card with more than one artwork, and for any card whose printing has
  // a photo (from TCGplayer, kept on this PC). What is chosen at the start is what the card shows now.
  let art = null;
  const askPhoto = () => get('/api/printing-photo', { item_id: it.item_id }).catch(() => null);
  const photoInfo = it.printing_id != null ? await askPhoto() : null;
  const hasTile = !!photoInfo && (photoInfo.state === 'ready' || photoInfo.state === 'getting');
  if ((it.art_count > 1 || hasTile) && it.card_id != null) {
    try {
      const arts = listOf(await get('/api/ref/card/' + encodeURIComponent(it.card_id)), 'artworks');
      const shows = it.picture_source || (it.own_image_id == null && it.cutout ? 'photo' : 'art');
      const picked = shows !== 'art' ? null : (it.own_image_id != null ? it.own_image_id : (arts.length === 1 ? arts[0] : null));
      art = artPicker({ artworks: arts, name: it.name, picked, photo: it.cutout ? '/photo/' + it.cutout : null,
        canPhoto: !!it.has_photo, usePhoto: shows === 'photo', pickedPrinting: shows === 'tcg', autoPrinting: it.picture_pick == null });
      art.setPrinting(photoInfo, askPhoto);
    } catch (e) { art = null; }
  }
  const form = itemForm({ item: it, printings, manual: it.printing_id == null ? { manual_id: it.manual_id, rarity: it.rarity } : null, submitLabel: 'Save changes',
    onSubmit: async (body) => {
      const pick = art && art.changed() ? art.value() : null;
      if (pick) Object.assign(body, pick);
      const r = await patch('/api/items/' + it.item_id, body);
      toast('Saved ' + it.name + '.', { changeId: r && r.change_id });
      changed();
      openCard(it.item_id);
    } });
  fill(box, art ? art.el : null, form.el);
}

// The big picture, with a credit line under it when it is the photo of the printing.
function pictureBox(it) {
  const credit = it.picture_source === 'tcg' ? h('p', { class: 'pic-credit', id: 'card-pic-credit', text: 'Photo: TCGplayer' }) : null;
  const box = h('div', { class: 'card-pic' }, cardPic(it.image_id, it.name, 'big', it.picture), credit);
  if (credit) box.addEventListener('picture-gone', () => credit.remove());     // the file is gone: the artwork shows
  return box;
}

function draw(it) {
  const estBox = h('div', { class: 'est-box' }, note('Working out the estimate...', 'wait'));
  const chartBox = h('div', { class: 'chart-box' });
  const editBox = h('div', { class: 'edit-box' }, note('Loading...', 'wait'));
  const saleBox = h('div', { class: 'edit-box', id: 'sale-box' });
  const owned = it.status === 'owned' || !it.status;

  const actions = h('div', { class: 'card-actions' });
  if (owned) {
    actions.append(
      h('button', { type: 'button', class: 'btn btn-small', id: 'card-add-price', text: 'Add a price you saw', onclick: () => addPriceDialog(it) }),
      ...tcgplayerLink(it), ebayLink(it), priceChartingLink(it), ...asianLinks(it),
      h('button', { type: 'button', class: 'btn btn-small', id: 'card-sell', text: 'Mark as sold', onclick: () => sellDialog(it) }),
      h('button', { type: 'button', class: 'btn btn-small', id: 'card-alert', text: 'Price alert', onclick: () => alertDialog(it) }));
  }
  actions.append(h('button', { type: 'button', class: 'btn btn-small', id: 'card-history', text: 'Change history', onclick: () => showHistory(it) }));
  if (owned) {
    actions.append(h('button', { type: 'button', class: 'btn btn-small btn-danger', id: 'card-delete', text: 'Delete', onclick: async () => {
      if (!(await askConfirm('Delete ' + it.name + '?', 'It moves to the Deleted view. You can undo this, or restore it later.', 'Delete', true))) return;
      try {
        const r = await del('/api/items/' + it.item_id);
        toast('Deleted ' + it.name + '.', { changeId: r && r.change_id });
        closeCard();
        changed();
      } catch (err) { showError(err); }
    } }));
  } else if (it.status === 'deleted') {
    actions.append(h('button', { type: 'button', class: 'btn btn-small btn-primary', text: 'Restore', onclick: async () => {
      try {
        const r = await post('/api/items/' + it.item_id + '/restore');
        toast(it.name + ' is back in the collection.', { changeId: r && r.change_id });
        closeCard();
        changed();
      } catch (err) { showError(err); }
    } }));
  }

  const facts = [['Set code', it.set_code], ['Set', it.set_name], ['Rarity', it.rarity], ['Edition', EDITION_NAMES[it.edition] || it.edition],
    ['Condition', conditionWords(it)], ['Language', it.language], ['Quantity', it.quantity], ['List', it.list_name || 'No list'],
    ];
  if (owned) {
    const askingOnly = it.est_cents == null && it.asking_cents != null;
    facts.push(['Value each', askingOnly ? 'no sold-based price' : price(it.est_cents) + (it.projected && it.est_cents != null ? ' (projected from similar sales)'
      : it.stale && it.est_cents != null ? ' (old price' + (it.price_on ? ', ' + day(it.price_on) : '') + ')' : '')],
      ['Total value', it.est_cents == null ? (askingOnly ? 'not counted' : price(null)) : price(it.total_value_cents)]);
    if (askingOnly) facts.push(['Asking price', price(it.asking_cents) + (it.asking_on ? ' on ' + day(it.asking_on) : '') + ' (not a value)']);
    if (it.ask_cents != null) facts.push(['Your asking price', price(it.ask_cents) + ' each (not the value)']);
  } else if (it.status === 'sold') {
    facts.push(['Sold for', money(it.sold_total_cents)], ['Date sold', day(it.sold_on)], ['Place it was sold', it.sold_platform]);
  }
  if (it.product_count > 1) {
    facts.push(['Version', it.product_pick_open ? 'Not picked yet (see Which version is yours? below)'
      : (it.product_name || 'picked') + (it.product_set_name ? ' (' + it.product_set_name + ')' : '')]);
  }
  if (it.cert_number) facts.push(['Certificate', it.cert_number]);
  if (it.flagged_fake) facts.push(['Flag', 'Fake / proxy (your own flag)']);
  if (it.is_manual) facts.push(['Entry', 'Temporary: not linked to the card data yet']);

  const top = h('div', { class: 'art-host art-cardtop', id: 'card-art-top' },
    h('header', { class: 'card-head' },
      h('h2', { id: 'card-title', text: it.name }),
      h('button', { type: 'button', class: 'btn btn-small', id: 'card-close', text: 'Close (Esc)', onclick: closeCard })),
    h('div', { class: 'card-top' },
      pictureBox(it),
      h('dl', { class: 'facts' }, facts.map(([k, v]) => [h('dt', { text: k }), h('dd', { text: v == null || v === '' ? 'not known' : String(v) })]))));
  fill(panel,
    top,
    it.product_pick_open && owned ? h('p', { class: 'note note-version', id: 'card-version-note',
      text: 'This printing is sold as more than one version (for example a reprint run), and they can differ a lot in price. The estimate uses the first one until you pick yours under Edit this card.' }) : null,
    h('section', null, h('h3', { text: owned ? 'Best estimate' : it.status === 'sold' ? 'This sale' : 'This card' }), estBox),
    actions,
    h('section', null, h('h3', { text: 'Price over time' }), chartBox),
    owned ? h('section', null, h('h3', { text: 'Edit this card' }), editBox) : null,
    it.status === 'sold' ? h('section', null, h('h3', { text: 'Correct this sale' }), saleBox) : null);

  const mine = seq;
  panel.dataset.asian = ASIAN[it.language] ? (it.asian_code_state || 'guess') : '';
  if (owned) askAsian(it, mine);
  backdrop(top, it.image_id);
  get('/api/prices/item/' + it.item_id).then((est) => {
    if (mine !== seq) return;
    const lines = listOf(est, 'assumptions');
    fill(estBox,
      h('p', { class: 'est-sentence', id: 'est-sentence', text: estimateSentence(it, est) }),
      h('h4', { text: 'Every source and its own number' }), sourcesTable(est),
      lines.length ? [h('h4', { text: "The app's own assumptions" }), h('ul', { class: 'plain-list' }, lines.map((t) => h('li', { text: t })))] : null,
      est && est.as_of ? h('p', { class: 'field-hint', text: 'Worked out ' + localTime(est.as_of) + '.' }) : null);
  }).catch((err) => {
    if (mine !== seq) return;
    fill(estBox,
      h('p', { class: 'est-sentence', id: 'est-sentence', text: estimateSentence(it, it.est_cents == null
        ? (it.asking_cents == null ? null : { value_cents: null, asking: { cents: it.asking_cents, count: 1, observed_on: it.asking_on, label: it.asking_label }, sources: [] }) : { value_cents: it.est_cents, low_cents: it.low_cents, high_cents: it.high_cents, confidence: it.confidence, sources: [] }) }),
      it.basis ? h('p', { class: 'field-hint', text: 'Based on: ' + it.basis + (it.as_of ? ' (' + day(it.as_of) + ')' : '') }) : null,
      problemNote(err, 'The list of price sources'));
  });
  drawChart(chartBox, it);
  if (owned) editForm(editBox, it);
  if (it.status === 'sold') saleForm(saleBox, it);
}

export async function openCard(itemId) {
  if (!panel) panel = document.getElementById('card-panel');
  const mine = ++seq;
  const wasOpen = cardOpen();
  panel.hidden = false;
  document.getElementById('card-back').hidden = false;
  if (!wasOpen) fill(panel, note('Loading card...', 'wait'));
  try {
    const it = await get('/api/items/' + encodeURIComponent(itemId));
    if (mine !== seq) return;
    current = (it && it.item) || it;
    draw(current);
    if (!wasOpen) panel.querySelector('#card-close').focus();
  } catch (err) {
    if (mine !== seq) return;
    fill(panel, h('header', { class: 'card-head' }, h('h2', { text: 'Card' }), h('button', { type: 'button', class: 'btn btn-small', id: 'card-close', text: 'Close (Esc)', onclick: closeCard })), problemNote(err, 'This card'));
  }
}

export function refreshCard() {
  if (cardOpen() && current) openCard(current.item_id);
}

export function initCard() {
  panel = document.getElementById('card-panel');
  document.getElementById('card-back').addEventListener('click', closeCard);
  clear(panel);
}
