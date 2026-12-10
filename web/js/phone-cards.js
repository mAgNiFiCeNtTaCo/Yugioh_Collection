// The Cards tab: the owner's cards with their market price, sorted (Price: high to low first). The owner said
// yes to prices on the phone on 2026-12-10. GET /api/phone/cards sends only the price of one copy (with its
// source and date), the row total and TCGplayer's lowest ask; what was paid and profits stay on the PC.
// Nothing here is kept by the service worker: every price comes fresh from the PC.
import { get, h, remember } from './phone-api.js';

export const SORTS = [
  ['price-desc', 'Price: high to low'],
  ['price-asc', 'Price: low to high'],
  ['name-asc', 'Name A to Z'],
  ['added-desc', 'Newest first'],
];
const NO_PRICE = 'no price data';
const EDITIONS = { '1st Edition': '1st Edition', Unlimited: 'Unlimited', Limited: 'Limited' };

/** "$1,234.56"; nothing, zero or less is no price (never "$0"). */
export function dollars(cents) {
  const n = Number(cents);
  if (cents === null || cents === undefined || !Number.isFinite(n) || n <= 0) return NO_PRICE;
  return '$' + Math.floor(n / 100).toLocaleString('en-US') + '.' + String(Math.round(n % 100)).padStart(2, '0');
}

const priced = (it) => it.est_cents != null && Number(it.est_cents) > 0;

/** The line under the price, as on the PC (collection.js askLine): not for graded or unpriced cards. */
export function askText(it) {
  if (it.is_graded || !priced(it) || it.tcg_low_cents == null || Number(it.tcg_low_cents) <= 0) return null;
  return 'TCGplayer lowest ask ' + dollars(it.tcg_low_cents);
}

export function priceText(it) {
  if (!priced(it)) return NO_PRICE;
  const each = dollars(it.est_cents) + ' each';
  return Number(it.quantity) > 1 && it.total_value_cents != null ? `${each} · ${dollars(it.total_value_cents)} for ${it.quantity}` : each;
}

export function sourceText(it) {
  if (!priced(it)) return '';
  const day = it.price_on ? String(it.price_on).slice(0, 10) : '';
  const from = it.price_source || 'Price';
  return (day ? `${from}, ${day}` : from) + (it.stale ? ' (old price)' : '');
}

function detailText(it) {
  const grade = it.is_graded ? ((it.grader || 'Graded') + ' ' + (it.grade || '')).trim() : null;
  return [it.set_code || 'no set code', it.rarity || 'rarity not set', EDITIONS[it.edition] || null,
    it.condition && it.condition !== 'NM' ? it.condition : null, it.language && it.language !== 'EN' ? it.language : null, grade]
    .filter(Boolean).join(' · ');
}

function picture(it) {
  const own = it.picture && /^\/(img\/tcg\/\d{1,12}\.jpg|photo\/[A-Za-z0-9._-]+)$/.test(String(it.picture)) ? it.picture : null;
  const art = it.image_id != null && /^\d{1,12}$/.test(String(it.image_id)) ? `/img/small/${it.image_id}.jpg` : null;
  const first = own || art;
  if (!first) return h('span', { class: 'thumb card-thumb' });
  const img = h('img', { class: 'thumb card-thumb', src: first, alt: '', loading: 'lazy' });
  img.addEventListener('error', () => {
    if (own && art && img.getAttribute('src') !== art) img.src = art;
    else img.replaceWith(h('span', { class: 'thumb card-thumb' }));
  });
  return img;
}

function row(it) {
  const ask = askText(it);
  return h('li', { class: 'card-row', 'data-item': String(it.item_id) }, picture(it),
    h('div', { class: 'what' },
      h('b', {}, `${it.quantity} x ${it.name || 'Card'}`),
      h('span', {}, detailText(it)),
      h('span', { class: priced(it) ? 'price' : 'price none' }, priceText(it)),
      priced(it) ? h('span', { class: 'src' }, sourceText(it)) : null,
      ask ? h('span', { class: 'ask', title: 'What sellers ask on TCGplayer for this printing and edition, Near Mint. Not what buyers paid.' }, ask) : null));
}

/**
 * els: {list, count, empty, more, sort, title}; opts: {profileId(), profileName(), onError(text)}.
 * load() starts over from the first page; more() adds the next one.
 */
export function createCards(els, opts) {
  let seq = 0;
  let page = 0;
  let shown = 0;
  let busy = false;

  const choice = () => {
    const kept = remember('cards-sort');
    return SORTS.some(([key]) => key === kept) ? kept : 'price-desc';
  };
  els.sort.replaceChildren(...SORTS.map(([key, label]) => h('option', { value: key }, label)));
  els.sort.value = choice();
  els.sort.addEventListener('change', () => { remember('cards-sort', els.sort.value); load(); });

  async function fetchPage(next, mine) {
    const [sort, dir] = choice().split('-');
    const list = opts.profileId();
    const query = `sort=${sort}&dir=${dir}&page=${next}` + (list === null ? '' : `&list=${list}`);
    try {
      return { data: await get('/api/phone/cards?' + query), list };
    } catch (e) {
      if (mine !== seq) return null;
      if (e.status === 404) opts.onError('Prices need the app on the PC to be restarted once (close it and open it again).');
      else if (e.status === 0) opts.onError('The PC is not reachable. Prices show when it is back.');
      else if (e.status !== 401) opts.onError(e.message);
      return null;
    }
  }

  function draw(data, list, append) {
    const items = (data && data.items) || [];
    const name = list === null ? null : opts.profileName();
    els.title.textContent = name ? `Cards in ${name}` : 'Your cards';
    if (!append) els.list.replaceChildren();
    els.list.append(...items.map(row));
    shown = els.list.children.length;
    const total = Number(data && data.total) || 0;
    els.empty.hidden = shown > 0;
    els.empty.textContent = shown ? '' : (name ? `No cards in ${name} yet.` : 'No cards in your collection yet.');
    els.count.hidden = !(data && data.more);
    els.count.textContent = els.count.hidden ? '' : `Showing ${shown} of ${total}`;
    els.more.hidden = !(data && data.more);
    document.body.dataset.cards = String(shown);
  }

  async function load() {
    const mine = ++seq;
    opts.onError('');
    const got = await fetchPage(1, mine);
    if (!got || mine !== seq) return;
    page = 1;
    draw(got.data, got.list, false);
  }

  async function more() {
    if (busy) return;
    busy = true;
    const mine = seq;
    try {
      const got = await fetchPage(page + 1, mine);
      if (!got || mine !== seq) return;
      page += 1;
      draw(got.data, got.list, true);
    } finally {
      busy = false;
    }
  }

  els.more.addEventListener('click', more);
  return { load, more, shown: () => shown };
}
