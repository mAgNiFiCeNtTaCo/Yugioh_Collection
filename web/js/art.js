// Card art behind parts of the page: the card page, the Value tiles, the Collection totals, the empty
// screens and the match area in Review.
//
// The pictures are the ones the app already keeps on this PC. The page asks the app which ones to use
// (GET /api/art/backdrop) and shows small copies from /img/art/<id>-<width>.jpg. Nothing here is asked for
// before the screen itself is drawn, nothing changes the size or place of anything, and a picture that is
// not there simply does not show: no frame, no broken-picture mark. With the owner's switch off (or an app
// that does not know the switch yet) nothing is asked for at all.
import { h, own, listOf } from './dom.js';
import { get } from './api.js';
import { bus } from './ui.js';
import { store } from './state.js';

const SMALL = 160;      // collage tiles
const WIDE = 320;       // bands and the blurred backdrops
const ASK = 24;         // how many pictures one answer holds: every place shares it
let asked = null;
let known = null;       // the last answer: an empty one means there is no art to show

export function artOn() {
  return !!store.settingsReady && own(store.settings, 'card_art_background') && store.settings.card_art_background === true;
}

function url(id, width) {
  return /^\d{1,12}$/.test(String(id)) ? '/img/art/' + id + '-' + width + '.jpg' : null;
}

// After the screen has been drawn, not before.
function later() {
  return new Promise((done) => {
    if (typeof requestIdleCallback === 'function') requestIdleCallback(() => done(), { timeout: 400 });
    else setTimeout(done, 0);
  });
}

// Which pictures: the owner's most valuable cards first. One answer is kept until the collection changes.
function ask() {
  if (!asked) {
    asked = later().then(() => get('/api/art/backdrop', { count: ASK }))
      .then((data) => (data && data.on ? listOf(data, 'images').filter((id) => url(id, SMALL)) : []))
      .catch(() => [])
      .then((ids) => { known = ids; return ids; });
  }
  return asked;
}

bus.addEventListener('changed', () => { asked = null; });

export function clearArt(host) {
  if (!host) return;
  const old = host.querySelector(':scope > .art-layer');
  if (old) old.remove();
  host.classList.remove('has-art');
}

// Put pictures behind everything inside `host`. kind: 'backdrop' (one, blurred), 'band' (side by side),
// 'collage' (a row of tiles). The same pictures again leave what is there alone.
function paint(host, kind, ids, width) {
  if (!host) return;
  const key = kind + ':' + ids.join(',');
  const old = host.querySelector(':scope > .art-layer');
  if (old && old.dataset.key === key) return;
  clearArt(host);
  if (!ids.length) return;
  const layer = h('div', { class: 'art-layer art-' + kind, 'aria-hidden': 'true', data: { key } });
  const gone = (cell) => {
    cell.remove();
    if (!layer.querySelector('img') && layer.parentNode === host) clearArt(host);
  };
  for (const id of ids) {
    const img = h('img', { alt: '', decoding: 'async', draggable: 'false' });
    const cell = h('span', { class: 'art-cell' }, img);
    const shown = (quick) => {
      if (layer.parentNode !== host) return;           // other pictures took its place meanwhile
      if (quick) layer.classList.add('art-quick');
      img.classList.add('is-in');
      layer.classList.add('is-in');
      host.classList.add('has-art');
    };
    img.addEventListener('load', () => (img.naturalWidth > 0 ? shown(false) : gone(cell)), { once: true });
    img.addEventListener('error', () => gone(cell), { once: true });
    img.src = url(id, width);
    layer.append(cell);
    // a picture the browser already holds shows at once, without fading in again
    if (img.complete && img.naturalWidth > 0) { host.prepend(layer); shown(true); }
  }
  if (layer.parentNode !== host) host.prepend(layer);
}

// One card's own art, large and blurred, behind `host` (the top of the card page, the match area in Review).
export function backdrop(host, imageId) {
  if (!host) return;
  if (!artOn() || !url(imageId, WIDE)) { clearArt(host); return; }
  later().then(() => { if (host.isConnected && artOn()) paint(host, 'backdrop', [imageId], WIDE); });
}

// The art of the owner's most valuable cards, side by side, behind `host` (the Value tiles, the totals).
export async function band(host, n) {
  if (!host) return;
  if (!artOn()) { clearArt(host); return; }
  const ids = (await ask()).slice(0, n || 6);
  if (artOn()) paint(host, 'band', ids, WIDE); else clearArt(host);
}

// What an empty screen shows: its sentence, with a row of art under it once the pictures are there.
export function emptyState(sentence) {
  if (!artOn()) return sentence;
  if (known && !known.length) { ask(); return sentence; }      // no art last time: no room kept for it
  const host = h('div', { class: 'art-host art-empty' }, sentence);
  ask().then((ids) => {
    if (!ids.length || !artOn()) return;
    const tiles = [];
    for (let i = 0; i < 14; i++) tiles.push(ids[i % ids.length]);
    paint(host, 'collage', tiles, SMALL);
  });
  return host;
}
