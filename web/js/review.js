// Screen 3: review the scan queue. Photo on the left with the found card outlined, the matches as
// pictures, the set code that was read, retake tips, then the confirm form.
// Keyboard: Left / Right move through the queue, 1 to 5 pick a match, Enter confirms.
import { h, s, fill, listOf, count, own } from './dom.js';
import { get, post } from './api.js';
import { toast, showError, cardPic, note, problemNote, askConfirm, options, changed } from './ui.js';
import { itemForm, lastAdded } from './itemform.js';
import { profileListId } from './profile.js';
import { refSearch } from './search.js';
import { artPicker } from './artpick.js';
import { setting, loadLists } from './state.js';
import { backdrop, emptyState } from './art.js';

const el = {};
let built = false;
let queue = [];      // [{scan, index, card, n, of, done}]
let pos = 0;
let form = null;
let seq = 0;
let art = null;          // the "Which picture is yours?" chooser of the card on screen, or null
let artSeq = 0;
let keepPhotos = true;   // "Keep scan photos": when off there is no photo to use as the picture
let printWant = null;    // the printing (and version) the form is on: its photo is offered in the chooser
let printInfo = null;    // the last answer of GET /api/printing-photo for it
let printSeq = 0;

function askPrinting() {
  const w = printWant;
  if (!w || w.printing_id == null) return Promise.resolve(null);
  const q = { printing_id: w.printing_id };
  if (w.product_id != null) q.product_id = w.product_id;
  return get('/api/printing-photo', q).catch(() => null);
}

// The form is on this printing now: show its photo as the first tile of "Which picture is yours?".
async function setPrinting(printingId, productId) {
  const mine = ++printSeq;
  printWant = { printing_id: printingId, product_id: productId };
  printInfo = null;
  const info = await askPrinting();
  if (mine !== printSeq) return;
  printInfo = info;
  if (art) art.setPrinting(info, () => (mine === printSeq ? askPrinting() : Promise.resolve(null)));
}

// The chooser for the card the form is about. The scanner's own answer is used for the card it named;
// for any other card the artworks are looked up and nothing is taken as sure.
async function setArt(entry, cardId, name) {
  const mine = ++artSeq;
  art = null;
  printSeq++;
  printWant = null;
  printInfo = null;
  if (el.artBox) fill(el.artBox);
  if (cardId == null || !el.artBox) return;
  const card = entry.card || {};
  const best = card.best || {};
  let arts = [];
  let picked = null;
  if (best.card_id === cardId && Array.isArray(card.artworks)) {
    arts = card.artworks;
    if (best.art_sure) picked = best.image_id;
  } else {
    try { arts = listOf(await get('/api/ref/card/' + encodeURIComponent(cardId)), 'artworks'); } catch (e) { arts = []; }
    if (mine !== artSeq) return;
  }
  if (!arts.length) return;
  // one artwork: nothing to be unsure about; the chooser only shows when the printing has a photo
  const one = arts.length === 1;
  if (one) picked = arts[0];
  const canPhoto = keepPhotos && !!entry.scan.photo;
  art = artPicker({ artworks: arts, name, picked, photo: card.cutout ? '/photo/' + card.cutout : null, canPhoto,
    usePhoto: picked == null, unsure: !one && picked == null });
  fill(el.artBox, art.el);
  const seen = printSeq;
  if (printInfo) art.setPrinting(printInfo, () => (seen === printSeq ? askPrinting() : Promise.resolve(null)));
}

function photoView(entry) {
  const name = String(entry.scan.photo || (entry.scan.result && entry.scan.result.photo) || '');
  if (!/^[A-Za-z0-9._-]+$/.test(name)) return h('div', { class: 'photo-wrap' }, note('The photo is not available.', 'wait'));
  const overlay = s('svg', { class: 'photo-outline', 'aria-hidden': 'true' });
  const img = h('img', { class: 'photo', alt: 'Your photo of the card', src: '/photo/' + name });
  img.addEventListener('load', () => {
    overlay.setAttribute('viewBox', '0 0 ' + img.naturalWidth + ' ' + img.naturalHeight);
    const cards = listOf(entry.scan.result, 'cards');
    cards.forEach((c, i) => {
      const pts = listOf(c, 'corners').filter((p) => Array.isArray(p) && p.length === 2 && p.every(Number.isFinite));
      if (pts.length === 4) overlay.append(s('polygon', { class: 'outline' + (i === entry.index ? ' outline-on' : ''), points: pts.map((p) => p[0] + ',' + p[1]).join(' ') }));
    });
  });
  img.addEventListener('error', () => { img.replaceWith(note('The photo is not on disk any more.', 'wait')); });
  return h('div', { class: 'photo-wrap' }, img, overlay);
}

function showForm(entry, printings, preselect) {
  const card = entry.card || {};
  form = itemForm({
    printings, preselect,
    hints: listOf(card, 'rarity_hints'),
    edition: card.edition && card.edition.confident && card.edition.value ? card.edition.value : undefined,
    submitLabel: 'Add to collection (Enter)',
    onSubmit: (body) => confirmEntry(entry, body),
    onPrinting: setPrinting,
  });
  fill(el.formBox, form.el);
}

async function confirmEntry(entry, body, quiet) {
  // the picture, only when the owner chose one themselves: the photo of the printing, a picked artwork, or
  // null for "use my photo". Otherwise nothing is sent and the app's own order decides: the photo of the
  // printing when there is one, else the artwork the scanner was sure of, else the owner's photo.
  const pick = !quiet && art && art.changed() ? art.value() : null;
  if (pick && pick.use_printing_photo) body.use_printing_photo = true;
  else if (pick) body.image_id = pick.use_photo ? null : pick.image_id;
  const r = await post('/api/scan/' + entry.scan.scan_id + '/confirm', { card_index: entry.index, item: body });
  const it = (r && r.item) || r || {};
  entry.done = true;
  if (!quiet) {
    toast('Added ' + (it.name || 'the card') + '.', { changeId: r && r.change_id });
    changed('scan');
    step(1, true);
  }
  return it;
}

function showManual(entry, manual) {
  setArt(entry, null);
  form = itemForm({ printings: [], manual, submitLabel: 'Add to collection (Enter)', onSubmit: (body) => confirmEntry(entry, body) });
  fill(el.formBox, form.el);
}

// The printings to offer for one match: those of the read set code when it belongs to that card,
// otherwise the card's set codes to choose from.
async function loadPrintings(entry, cand) {
  const mine = ++seq;
  form = null;
  setArt(entry, cand.card_id, cand.name);
  fill(el.formBox, note('Looking up printings...', 'wait'));
  const card = entry.card;
  const code = card.set_code && card.set_code.text ? String(card.set_code.text) : '';
  try {
    if (code) {
      const hits = listOf(await get('/api/ref/by-code', { code }), 'printings').filter((p) => p.card_id === cand.card_id);
      if (mine !== seq) return;
      if (hits.length) {
        const best = card.best && card.best.card_id === cand.card_id ? card.best.printing_id : null;
        showForm(entry, hits, best);
        return;
      }
    }
    const data = await get('/api/ref/card/' + encodeURIComponent(cand.card_id));
    if (mine !== seq) return;
    const sets = listOf(data, 'sets');
    if (!sets.length) { fill(el.formBox, note('No printings are listed for ' + cand.name + ' yet. Use the search below to make a temporary entry.', 'wait')); return; }
    if (sets.length === 1 && !code) {
      // printed with one set code only: nothing to read, only the rarity to choose
      showForm(entry, listOf(sets[0], 'printings'), null);
      el.formBox.prepend(h('p', { class: 'note note-ok', id: 'review-only-code',
        text: cand.name + ' was printed with one set code only: ' + sets[0].set_code + '.' }));
      return;
    }
    const pick = options(h('select', { id: 'review-code', 'aria-label': 'Set code printed on the card' }),
      [['', 'Choose the set code printed on the card']].concat(sets.map((st, i) => [String(i), st.set_code + ' · ' + (st.set_name || '')])), '');
    const inner = h('div');
    pick.addEventListener('change', () => {
      if (pick.value === '') { form = null; fill(inner); return; }
      const st = sets[Number(pick.value)];
      form = itemForm({ printings: listOf(st, 'printings'), hints: listOf(card, 'rarity_hints'), submitLabel: 'Add to collection (Enter)', onSubmit: (body) => confirmEntry(entry, body), onPrinting: setPrinting });
      fill(inner, form.el);
    });
    fill(el.formBox,
      h('p', { class: 'note note-wait', text: code ? 'The set code that was read (' + code + ') does not belong to ' + cand.name + '. Choose the right one:' : 'The set code could not be read. Choose it:' }),
      pick, inner);
  } catch (err) {
    if (mine === seq) fill(el.formBox, problemNote(err, 'The printing look-up'));
  }
}

function pickCandidate(entry, i) {
  const cands = listOf(entry.card, 'candidates');
  if (!cands[i]) return;
  const radios = el.cands.querySelectorAll('input[type=radio]');
  if (radios[i]) radios[i].checked = true;
  loadPrintings(entry, cands[i]);
}

function drawEntry() {
  const left = queue.filter((q) => !q.done);
  el.count.textContent = left.length ? count(left.length, 'card') + ' to review' : '';
  el.acceptAll.hidden = !queue.some((q) => !q.done && confidentPrinting(q) != null);
  if (!left.length) {
    form = null;
    art = null;
    fill(el.body, queue.length ? note('All done. Every scanned card has been reviewed.', 'wait')
      : emptyState(note('Nothing to review. Scan cards on the Add tab or with the phone, and they show up here.', 'wait')));
    return;
  }
  if (queue[pos].done) { step(1, true); return; }
  const entry = queue[pos];
  const scan = entry.scan;
  const result = scan.result || {};
  const card = entry.card;
  // a tip that only repeats the scanner's message is said once (older scans carry both)
  const tips = listOf(result.quality, 'tips').filter((t) => t !== result.message);
  const right = h('div', { class: 'review-side' });
  // the match area (everything above the picture chooser and the form): the best match's art goes behind it
  const top = h('div', { class: 'art-host art-match', id: 'review-art-top' });

  top.append(h('div', { class: 'review-nav' },
    h('button', { type: 'button', class: 'btn btn-small', id: 'review-prev', text: 'Previous (Left)', onclick: () => step(-1) }),
    h('strong', { id: 'review-pos', text: 'Card ' + (left.indexOf(entry) + 1) + ' of ' + left.length }),
    h('button', { type: 'button', class: 'btn btn-small', id: 'review-next', text: 'Next (Right)', onclick: () => step(1) }),
    entry.of > 1 ? h('span', { class: 'badge', text: 'Card ' + entry.n + ' of ' + entry.of + ' in this photo' }) : null));

  if (tips.length) top.append(h('div', { class: 'tips', id: 'review-tips' }, h('strong', { text: 'For a better photo:' }), h('ul', null, tips.map((t) => h('li', { text: t })))));
  if (result.message) top.append(note(result.message, 'wait'));

  el.formBox = h('div', { class: 'review-form', id: 'review-form' });
  el.artBox = h('div', { class: 'review-art', id: 'review-art' });
  art = null;
  artSeq++;
  el.cands = h('div', { class: 'cands', role: 'radiogroup', 'aria-label': 'Which card is it' });
  const manual = refSearch({
    onPick: (printings) => { for (const r of el.cands.querySelectorAll('input')) r.checked = false; seq++; setArt(entry, printings[0] ? printings[0].card_id : null, printings[0] ? printings[0].name : ''); showForm(entry, printings, null); },
    onManual: (m) => { seq++; showManual(entry, m); },
  });

  if (!card) {
    // the scanner's own message (above) already says no card was found: add only what to do next
    top.append(note(result.message ? 'Search for the card by hand below, or discard the photo and take it again.'
      : 'No card was found in this photo. Search for it by hand, or discard the photo and take it again.', 'wait'));
    form = null;
  } else {
    const code = card.set_code || {};
    const sure = !!(card.best && card.best.confident);
    top.append(h('p', { class: 'code-read', id: 'review-code-read' },
      code.text ? ['Set code read: ', h('strong', { text: code.text }), code.confident ? ' (read clearly)' : ' (not sure: check it against the card)'] : 'No set code could be read from the photo.',
      card.edition && card.edition.value ? ' · Edition read: ' + card.edition.value + (card.edition.confident ? '' : ' (not sure)') : ''));
    top.append(h('p', { class: 'match-line ' + (sure ? 'pos' : 'warn'), id: 'review-sure',
      text: sure ? 'The scanner is confident: ' + (card.best.why || 'picture and set code agree') + '.'
        : 'The scanner is not sure. These are the closest matches. Pick the right one or search by hand.' }));
    const cands = listOf(card, 'candidates').slice(0, 5);
    const bestId = card.best && card.best.card_id != null ? card.best.card_id : (cands[0] && cands[0].card_id);
    cands.forEach((c, i) => {
      const radio = h('input', { type: 'radio', name: 'cand', value: i, checked: c.card_id === bestId });
      radio.addEventListener('change', () => loadPrintings(entry, c));
      el.cands.append(h('label', { class: 'cand', data: { cand: i } }, radio, cardPic(c.image_id, c.name, 'thumb'),
        h('span', { class: 'cand-name', text: c.name }), h('span', { class: 'cand-key', text: String(i + 1) })));
    });
    top.append(el.cands);
    const start = cands.find((c) => c.card_id === bestId);
    const bestArt = card.best && card.best.card_id === bestId && card.best.image_id != null ? card.best.image_id : (start ? start.image_id : null);
    if (bestArt != null) backdrop(top, bestArt);
    if (start) loadPrintings(entry, start); else fill(el.formBox, note('No close match. Search for the card by hand below.', 'wait'));
  }
  right.prepend(top);
  right.append(el.artBox, el.formBox);
  right.append(h('details', { class: 'review-manual', open: !card || !(card.best && card.best.confident) },
    h('summary', { text: 'Not the right card? Search by hand' }), manual.el));
  right.append(h('div', { class: 'review-actions' },
    h('button', { type: 'button', class: 'btn btn-small btn-danger', id: 'review-discard', text: entry.of > 1 ? 'Discard the whole photo' : 'Discard', onclick: () => discard(entry) })));

  fill(el.body, h('div', { class: 'review' }, photoView(entry), right));
}

async function discard(entry) {
  if (entry.of > 1 && !(await askConfirm('Discard the whole photo?', 'This photo has ' + entry.of + ' cards. Discarding drops all of them that are not added yet.', 'Discard', true))) return;
  try {
    await post('/api/scan/' + entry.scan.scan_id + '/discard');
    for (const q of queue) if (q.scan.scan_id === entry.scan.scan_id) q.done = true;
    toast('Photo discarded.');
    step(1, true);
  } catch (err) { showError(err); }
}

// Move through the cards that are still open. force redraws even when the position does not change.
function step(dir, force) {
  const n = queue.length;
  for (let i = 1; i <= n; i++) {
    const j = ((pos + dir * i) % n + n) % n;
    if (!queue[j].done) { pos = j; seq++; drawEntry(); return; }
  }
  if (force) { seq++; drawEntry(); }
}

function confidentPrinting(q) {
  const b = q.card && q.card.best;
  return b && b.confident && b.printing_id != null ? b.printing_id : null;
}

async function acceptAll() {
  const sure = queue.filter((q) => !q.done && confidentPrinting(q) != null);
  if (!sure.length) return;
  if (!(await askConfirm('Accept ' + count(sure.length, 'confident card') + '?', 'Each is added as 1 copy with your usual condition and language. The edition is set only where it was read clearly. You can edit or undo each one afterwards.', 'Accept all'))) return;
  const last = lastAdded();
  const base = {
    quantity: 1,
    language: own(last, 'language') ? last.language : setting('default_language', 'EN'),
    condition: own(last, 'condition') ? last.condition : setting('default_condition', 'NM'),
    list_id: profileListId() != null ? profileListId() : (own(last, 'list_id') ? last.list_id : setting('default_list_id', null)),
  };
  let ok = 0;
  el.acceptAll.disabled = true;
  try {
    for (const q of sure) {
      const ed = q.card.edition && q.card.edition.confident && q.card.edition.value ? q.card.edition.value : 'Unknown';
      await confirmEntry(q, Object.assign({ printing_id: confidentPrinting(q), edition: ed }, base), true);
      ok++;
    }
    toast('Added ' + count(ok, 'card') + '.');
  } catch (err) {
    showError(err);
    if (ok) toast('Added ' + count(ok, 'card') + ' before that problem.');
  } finally {
    el.acceptAll.disabled = false;
  }
  changed('scan');
  step(1, true);
}

async function load() {
  fill(el.body, note('Loading the scan queue...', 'wait'));
  try {
    const pending = await get('/api/scan/pending');
    const scans = listOf(pending, 'scans');
    keepPhotos = !(pending && pending.keep_photos === false);
    queue = [];
    for (const scan of scans) {
      const cards = listOf(scan.result, 'cards');
      if (!cards.length) queue.push({ scan, index: 0, card: null, n: 1, of: 1, done: false });
      // In a photo with several cards, those already added carry an item_id: they are not asked again.
      cards.forEach((card, i) => { if (card.item_id == null) queue.push({ scan, index: i, card, n: i + 1, of: cards.length, done: false }); });
    }
    pos = 0;
    drawEntry();
  } catch (err) {
    queue = [];
    el.count.textContent = '';
    el.acceptAll.hidden = true;
    fill(el.body, problemNote(err, 'The scan queue'));
  }
}

function build(root) {
  el.count = h('strong', { id: 'review-count' });
  el.acceptAll = h('button', { type: 'button', class: 'btn btn-primary', id: 'accept-all', text: 'Accept all confident', hidden: true, onclick: acceptAll });
  el.body = h('div', { id: 'review-body' });
  fill(root, h('div', { class: 'toolbar' }, el.count, el.acceptAll,
    h('button', { type: 'button', class: 'btn btn-small', id: 'review-reload', text: 'Check for new photos', onclick: load }),
    h('span', { class: 'field-hint', text: 'Keys: Left and Right move, 1 to 5 pick a match, Enter adds the card.' })), el.body);
  built = true;
}

export function show(root) {
  if (!built) build(root);
  loadLists();
  load();
}

// Keys for the review screen. Returns true when the key was used.
export function key(e) {
  if (!built || !queue.some((q) => !q.done)) return false;
  const t = e.target;
  const typing = t && (/^(TEXTAREA|SELECT)$/.test(t.tagName) || (t.tagName === 'INPUT' && !/^(radio|checkbox)$/.test(t.type)));
  if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
    if (typing) return false;
    e.preventDefault();
    step(e.key === 'ArrowRight' ? 1 : -1);
    return true;
  }
  if (/^[1-5]$/.test(e.key) && !typing) {
    pickCandidate(queue[pos], Number(e.key) - 1);
    return true;
  }
  if (e.key === 'Enter') {
    if (t && (/^(TEXTAREA|BUTTON|A|SUMMARY)$/.test(t.tagName) || t.type === 'search')) return false;
    if (t && t.closest && t.closest('.manual-form')) return false;
    if (!form) return false;
    e.preventDefault();
    form.send();
    return true;
  }
  return false;
}
