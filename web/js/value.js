// Screen 5: what the collection is worth, how it moved, sold history and alerts.
import { h, fill, listOf, price, money, gain, pct, count, day, own } from './dom.js';
import { get, post, patch, del } from './api.js';
import { toast, showError, note, problemNote, loadInto, options, field } from './ui.js';
import { lineChart } from './chart.js';
import { openCard } from './card.js';
import { listOptions, loadLists, EDITION_NAMES } from './state.js';
import { activeProfile, setProfile } from './profile.js';
import { band } from './art.js';

const el = {};
let built = false;
let listId = '';
let days = 90;
let soldPage = 1;

function tileBox(label, text, cls, sub) {
  return h('div', { class: 'stat' }, h('span', { class: 'stat-label', text: label }), h('span', { class: 'stat-num ' + (cls || ''), text }),
    sub ? h('span', { class: 'stat-sub', text: sub }) : null);
}

// A change is shown against the day it was really compared with, and split into what prices did and what
// adding, selling or correcting cards did.
function changeTile(label, ch) {
  if (!ch || ch.cents == null) return tileBox(label, 'not known yet', 'muted', 'needs a value from that day');
  const title = ch.exact === false && ch.since ? 'Since ' + day(ch.since) : label;
  const parts = [pct(ch.pct)];
  if (ch.price_cents != null && ch.holdings_cents != null) {
    parts.push('prices ' + gain(ch.price_cents) + ', cards added or removed ' + gain(ch.holdings_cents));
  }
  if (ch.since) parts.push('compared with ' + day(ch.since));
  return tileBox(title, gain(ch.cents), ch.cents < 0 ? 'neg' : (ch.cents > 0 ? 'pos' : ''), parts.filter(Boolean).join(' · '));
}

// One of TCGplayer's own numbers added up over the ungraded cards: a plain sum beside the value, not the value.
function listedTile(title, cents, have, of, what) {
  const n = Number(have) || 0;
  const all = Number(of) || 0;
  const sub = n ? what + ' · ' + (n === all ? 'all ' + count(n, 'ungraded card') : n.toLocaleString('en-US') + ' of ' + count(all, 'ungraded card')) : 'no ungraded card has one';
  return tileBox(title, n ? money(cents) : 'no price data', '', sub);
}

function summary(sm) {
  const li = sm.listed || {};
  const ch = sm.change || {};
  const cards = Number(sm.cards) || 0;
  const noCost = Number(sm.cost_unknown_cards) || 0;
  const asking = Number(sm.asking_only_cards) || 0;
  const noData = (Number(sm.unpriced) || 0) - asking;
  const hints = [];
  if (noData > 0) hints.push(count(noData, 'card') + (noData === 1 ? ' has' : ' have') + ' no price data. They are left out of the value, not counted as $0.');
  if (asking > 0) hints.push(count(asking, 'card') + (asking === 1 ? ' has' : ' have') + ' only an asking price and no sold-based price. An asking price is not a value, so ' + (asking === 1 ? 'it adds' : 'they add') + ' nothing to the total.');
  if (sm.projected_cards) hints.push(price(sm.projected_cents) + ' of the value is projected: ' + count(sm.projected_cards, 'card') + (sm.projected_cards === 1 ? ' has' : ' have') + ' no sale of their own, so the price comes from sales of similar cards (open a card to see which). A price you type in replaces it.');
  if (sm.stale_cards) hints.push(count(sm.stale_cards, 'card') + (sm.stale_cards === 1 ? ' is' : ' are') + ' priced from old data' + (sm.oldest_price_on ? ' (the oldest price is from ' + day(sm.oldest_price_on) + ')' : '') + ', so the total may be out of date.');
  if (Number(li.market_cards) || Number(li.asking_cards)) hints.push("Market price total and Asking price total add up TCGplayer's own numbers for each card's exact printing and edition, as listed for a Near Mint copy. They are not adjusted for condition and leave out graded cards. The collection value is the app's own estimate.");
  if (noCost > 0) hints.push(count(noCost, 'card') + (noCost === 1 ? ' has' : ' have') + ' no cost entered. An unknown cost is not counted as 0: those cards are left out of What you paid and out of the gain.');
  return [
    h('div', { class: 'stats art-host art-hero', id: 'value-stats' },
      tileBox('Collection value', price(sm.total_cents), 'big', [sm.price_on ? 'newest price from ' + day(sm.price_on) : (sm.as_of ? 'worked out ' + day(sm.as_of) : ''),
        sm.projected_cards ? 'of which projected: ' + price(sm.projected_cents) : ''].filter(Boolean).join(' · ')),
      tileBox('What you paid', cards - noCost > 0 ? money(sm.cost_cents) : 'not entered', '', noCost ? count(noCost, 'card') + ' with no cost entered' : 'every card has a cost'),
      tileBox('Gain', sm.gain_cents == null ? 'not known' : gain(sm.gain_cents), sm.gain_cents == null ? '' : (sm.gain_cents < 0 ? 'neg' : 'pos'),
        'on the ' + count(sm.gain_cards, 'card') + ' with both a price and a cost'),
      tileBox('Cards', cards.toLocaleString('en-US'), '', count(noData, 'card') + ' with no price data' + (asking ? ', ' + asking.toLocaleString('en-US') + ' with only an asking price' : '')),
      listedTile('Market price total', li.market_total_cents, li.market_cards, li.listed_cards, 'TCGplayer market price, Near Mint'),
      listedTile('Asking price total', li.asking_total_cents, li.asking_cards, li.listed_cards, 'lowest TCGplayer asking price'),
      changeTile('Since yesterday', own(ch, '1d') ? ch['1d'] : null),
      changeTile('Since last week', own(ch, '7d') ? ch['7d'] : null),
      changeTile('Since last month', own(ch, '30d') ? ch['30d'] : null)),
    hints.length ? h('ul', { class: 'plain-list field-hint', id: 'value-hints' }, hints.map((t) => h('li', { text: t }))) : null,
  ];
}

function listTotals(sm) {
  const rows = listOf(sm, 'lists');
  if (!rows.length) return note('No lists yet.', 'wait');
  return h('table', { class: 'table' },
    h('thead', null, h('tr', null, ['List', 'Cards', 'Value'].map((t) => h('th', { text: t })))),
    h('tbody', null, rows.map((l) => h('tr', null, h('td', { text: l.name }), h('td', { class: 'num', text: (Number(l.cards) || 0).toLocaleString('en-US') }),
      h('td', { class: 'num', text: price(l.total_cents) })))));
}

function moverRows(items, top) {
  if (!items.length) return note(top ? 'No priced cards yet.' : 'No moves to show yet. This needs values from two different days. A card whose details you corrected starts fresh, so a correction never shows as a price move.', 'wait');
  return h('ol', { class: 'movers' }, items.map((it) => h('li', null,
    h('button', { type: 'button', class: 'linklike mover', onclick: () => openCard(it.item_id) },
      h('span', { class: 'mover-name', text: it.name }),
      h('span', { class: 'muted', text: [it.set_code, it.rarity, EDITION_NAMES[it.edition] || it.edition].filter(Boolean).join(' · ') })),
    top ? h('span', { class: 'num', text: price(it.now_cents != null ? it.now_cents : it.est_cents) })
      : h('span', { class: 'num ' + (it.change_cents < 0 ? 'neg' : 'pos'), text: price(it.then_cents) + ' to ' + price(it.now_cents) + ' (' + pct(it.change_pct) + ')' }))));
}

function profitOf(it) {
  return own(it, 'profit_cents') ? it.profit_cents : it.gain_cents;
}

function profitCell(it) {
  const c = profitOf(it);
  if (c == null) return h('td', { class: 'num muted', text: it.cost_known === false ? 'not known (no cost entered)' : 'not known' });
  return h('td', { class: 'num ' + (c < 0 ? 'neg' : 'pos'), text: gain(c) });
}

function soldView(data) {
  const items = listOf(data, 'items', 'sold');
  const t = data.totals || {};
  const out = [];
  out.push(h('div', { class: 'stats' },
    tileBox('Sold for', money(t.sold_cents == null ? 0 : t.sold_cents)),
    tileBox('Fees', money(t.fees_cents == null ? 0 : t.fees_cents)),
    tileBox('Cost of those cards', t.profit_cards || !t.cost_unknown_cards ? money(t.cost_cents == null ? 0 : t.cost_cents) : 'not entered', '',
      t.cost_unknown_cards ? count(t.cost_unknown_cards, 'card') + ' with no cost entered' : ''),
    tileBox('Profit', t.profit_cents == null ? 'not known' : gain(t.profit_cents), t.profit_cents == null ? '' : (t.profit_cents < 0 ? 'neg' : 'pos'),
      t.cost_unknown_cards ? 'only the ' + count(t.profit_cards, 'card') + ' with a cost entered' : '')));
  if (t.cost_unknown_cards) {
    out.push(h('p', { class: 'field-hint', id: 'sold-hint', text: count(t.cost_unknown_cards, 'sold card') + (t.cost_unknown_cards === 1 ? ' has' : ' have') +
      ' no cost entered. An unknown cost is not counted as 0, so those sales are left out of the profit. Open a sale to enter what you paid.' }));
  }
  if (!items.length) { out.push(note('Nothing sold in this period.', 'wait')); return out; }
  out.push(h('div', { class: 'table-wrap' }, h('table', { class: 'table' },
    h('thead', null, h('tr', null, ['Date', 'Card', 'Qty', 'Where', 'Sold for', 'Fees', 'Profit'].map((x) => h('th', { text: x })))),
    h('tbody', null, items.map((it) => h('tr', null,
      h('td', { text: day(it.sold_on) }),
      h('td', null, h('button', { type: 'button', class: 'linklike', title: 'Open this sale to correct or remove it', text: it.name + ' · ' + (it.set_code || ''), onclick: () => openCard(it.item_id) })),
      h('td', { class: 'num', text: it.quantity }),
      h('td', { text: it.sold_platform || '' }),
      h('td', { class: 'num', text: money(it.sold_total_cents) }),
      h('td', { class: 'num', text: money(it.sold_fees_cents == null ? 0 : it.sold_fees_cents) }),
      profitCell(it)))))));
  const size = Number(data.page_size) || 60;
  const total = Number(data.total) || items.length;
  const pages = Math.max(1, Math.ceil(total / size));
  if (pages > 1) {
    const go = (n) => { soldPage = Math.min(pages, Math.max(1, n)); loadSold(); };
    out.push(h('div', { class: 'pager', id: 'sold-pager' },
      h('button', { type: 'button', class: 'btn btn-small', text: 'Previous', disabled: soldPage <= 1, onclick: () => go(soldPage - 1) }),
      h('span', { class: 'pager-text', text: 'Page ' + soldPage + ' of ' + pages + ' · ' + count(total, 'sale') + '. The totals above cover all of them.' }),
      h('button', { type: 'button', class: 'btn btn-small', text: 'Next', disabled: soldPage >= pages, onclick: () => go(soldPage + 1) })));
  }
  return out;
}

function loadSold() {
  return loadInto(el.sold, get('/api/value/sold', { year: el.year.value, page: soldPage }), (data) => soldView(data || {}), 'Sold history');
}

// "Top gainers since 2026-12-02": the day the values are really compared with.
function moverTitle(box, words, data) {
  const head = box.parentNode && box.parentNode.querySelector('h3');
  if (head) head.textContent = words + (data && data.compared_with ? ' since ' + day(data.compared_with) : ' (about 7 days)');
}

function alertWords(a) {
  if (a.kind === 'banlist') return 'Banlist changes that hit a card you own';
  const who = a.item_id == null ? 'Any card' : (typeof a.card === 'string' && a.card ? a.card : (a.name || 'One card'));
  return who + ' up or down ' + Math.abs(Number(a.pct) || 0) + '% or more in ' + count(a.days, 'day');
}

async function loadAlerts() {
  await loadInto(el.alerts, get('/api/alerts'), (data) => {
    const rows = listOf(data, 'alerts');
    if (!rows.length) return note('No alerts set. Add one below.', 'wait');
    return h('ul', { class: 'plain-list' }, rows.map((a) => {
      const on = h('input', { type: 'checkbox', checked: !!a.enabled, 'aria-label': 'Alert on' });
      on.addEventListener('change', async () => { try { await patch('/api/alerts/' + a.alert_id, { enabled: on.checked }); } catch (err) { on.checked = !on.checked; showError(err); } });
      return h('li', { class: 'list-line' }, h('label', { class: 'tick' }, on, alertWords(a)),
        h('button', { type: 'button', class: 'btn btn-small', text: 'Remove', onclick: async () => { try { await del('/api/alerts/' + a.alert_id); loadAlerts(); } catch (err) { showError(err); } } }));
    }));
  }, 'Alerts');
}

async function loadEvents() {
  await loadInto(el.events, get('/api/alerts/events'), (data) => {
    const rows = listOf(data, 'events');
    if (!rows.length) return note('No alerts have fired.', 'wait');
    const unseen = rows.some((e) => !e.seen);
    return [
      unseen ? h('button', { type: 'button', class: 'btn btn-small', text: 'Mark all as seen', onclick: async () => { try { await post('/api/alerts/events/seen', {}); loadEvents(); document.dispatchEvent(new Event('ygocol-alerts-seen')); } catch (err) { showError(err); } } }) : null,
      h('ul', { class: 'plain-list' }, rows.map((e) => h('li', { class: e.seen ? 'muted' : 'event-new' },
        h('span', { class: 'when', text: day(e.at) }), ' ',
        e.item_id != null ? h('button', { type: 'button', class: 'linklike', text: e.text, onclick: () => openCard(e.item_id) }) : e.text))),
    ];
  }, 'Alert events');
}

function alertForm() {
  const kind = options(h('select', { name: 'alert_kind' }), [['pct_change', 'A price move'], ['banlist', 'A banlist change']], 'pct_change');
  const pctIn = h('input', { type: 'number', name: 'alert_pct', min: '1', max: '1000', step: '1', value: 20 });
  const daysIn = h('input', { type: 'number', name: 'alert_days', min: '1', max: '365', step: '1', value: 7 });
  const move = h('span', { class: 'form-row' }, field('Any card moves up or down by at least (%)', pctIn), field('Within (days)', daysIn));
  kind.addEventListener('change', () => { move.hidden = kind.value !== 'pct_change'; });
  const form = h('form', { class: 'alert-form', novalidate: true }, h('div', { class: 'form-row' }, field('Tell me about', kind), move),
    h('button', { type: 'submit', class: 'btn', text: 'Add alert' }),
    h('p', { class: 'field-hint', text: 'For one card only, open that card first: this form covers every card you own.' }));
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const body = { kind: kind.value };
    if (kind.value === 'pct_change') {
      const p = Number(pctIn.value), d = Number(daysIn.value);
      if (!Number.isInteger(p) || p < 1 || !Number.isInteger(d) || d < 1) { toast('The percent and the days must be whole numbers of 1 or more.', { error: true }); return; }
      body.pct = p;
      body.days = d;
      body.item_id = null;
    }
    try { await post('/api/alerts', body); toast('Alert added.'); loadAlerts(); } catch (err) { showError(err); }
  });
  return form;
}

function load() {
  loadInto(el.summary, get('/api/value/summary', { list_id: listId }), (sm) => { fill(el.lists, listTotals(sm || {})); return summary(sm || {}); }, 'The value summary')
    .then((sm) => {
      if (!sm) fill(el.lists, note('Shown once the value summary is ready.', 'wait'));
      else band(el.summary.querySelector('#value-stats'), 6);
    });
  loadInto(el.chart, get('/api/value/history', { list_id: listId, days }), (data) => {
    const pts = listOf(data, 'points');
    return lineChart([
      { name: 'Value', cls: 'line-a', points: pts.map((p) => ({ day: p.day, cents: p.total_cents })) },
      { name: 'What you paid', cls: 'line-b', points: pts.map((p) => ({ day: p.day, cents: p.cost_cents })) },
    ], { estimated: !!(data && data.estimated_history), label: 'Collection value over time' });
  }, 'The value chart');
  for (const [box, kind] of [[el.gainers, 'gainers'], [el.losers, 'losers'], [el.top, 'top']]) {
    loadInto(box, get('/api/value/movers', { kind, days: 7, limit: 10 }), (data) => {
      if (kind !== 'top') moverTitle(box, kind === 'gainers' ? 'Top gainers' : 'Top losers', data);
      return moverRows(listOf(data, 'items'), kind === 'top');
    }, 'This list');
  }
  loadSold();
  loadAlerts();
  loadEvents();
}

function build(root) {
  el.listPick = options(h('select', { id: 'value-list', 'aria-label': 'Which list', onchange: () => { listId = el.listPick.value; setProfile(listId); load(); } }), listOptions('Whole collection'), '');
  el.daysPick = options(h('select', { id: 'value-days', 'aria-label': 'How far back', onchange: () => { days = Number(el.daysPick.value); load(); } }),
    [['30', 'Last 30 days'], ['90', 'Last 90 days'], ['365', 'Last year'], ['3650', 'All time']], String(days));
  const thisYear = new Date().getFullYear();
  el.year = options(h('select', { id: 'sold-year', 'aria-label': 'Sold in which year', onchange: () => { soldPage = 1; loadSold(); } }),
    [['', 'All years']].concat([0, 1, 2, 3, 4].map((i) => [String(thisYear - i), String(thisYear - i)])), String(thisYear));
  for (const k of ['summary', 'chart', 'lists', 'gainers', 'losers', 'top', 'sold', 'alerts', 'events']) el[k] = h('div', { class: 'box-' + k, id: 'value-' + k });
  fill(root,
    h('div', { class: 'toolbar' }, el.listPick, el.daysPick),
    el.summary,
    h('section', { class: 'panel' }, h('h3', { text: 'Value over time' }), el.chart),
    h('div', { class: 'cols3' },
      h('section', { class: 'panel' }, h('h3', { text: 'Top gainers (about 7 days)' }), el.gainers),
      h('section', { class: 'panel' }, h('h3', { text: 'Top losers (about 7 days)' }), el.losers),
      h('section', { class: 'panel' }, h('h3', { text: 'Most valuable' }), el.top)),
    h('div', { class: 'cols2' },
      h('section', { class: 'panel' }, h('h3', { text: 'Each list' }), el.lists),
      h('section', { class: 'panel' }, h('h3', { text: 'Alerts' }), el.alerts, alertForm(), h('h4', { text: 'What fired' }), el.events)),
    h('section', { class: 'panel' }, h('div', { class: 'panel-head' }, h('h3', { text: 'Sold history and profit' }), el.year), el.sold));
  built = true;
}

export async function show(root) {
  if (!built) build(root);
  await loadLists();
  listId = activeProfile();                        // the profile chosen under the tabs
  options(el.listPick, listOptions('Whole collection'), listId);
  load();
}

export function refresh() {
  if (built && el.listPick.value !== activeProfile()) { listId = activeProfile(); options(el.listPick, listOptions('Whole collection'), listId); }
  if (built) load();
}
