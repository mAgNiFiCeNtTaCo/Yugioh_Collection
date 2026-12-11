// The Review tab: one scanned card at a time. Pick the right card, confirm rarity, edition, condition,
// quantity and list, then Confirm and next. The screen is redrawn only when the owner does something:
// background checks never move what is under the finger.
import { api, get, post, h, remember } from './phone-api.js';
import { lookupLinks } from './phone-lookup.js';

const EDITIONS = ['1st Edition', 'Unlimited', 'Limited'];
const CONDITIONS = [['NM', 'Near Mint'], ['LP', 'Lightly Played'], ['MP', 'Moderately Played'],
  ['HP', 'Heavily Played'], ['DMG', 'Damaged']];
const LANGUAGES = [['EN', 'English'], ['JP', 'Japanese'], ['AE', 'Asian-English'], ['FR', 'French'],
  ['DE', 'German'], ['IT', 'Italian'], ['PT', 'Portuguese'], ['SP', 'Spanish'], ['KR', 'Korean']];
const REGION_LANGUAGE = { EN: 'EN', E: 'EN', JP: 'JP', J: 'JP', AE: 'AE', FR: 'FR', F: 'FR', DE: 'DE', G: 'DE',
  IT: 'IT', I: 'IT', PT: 'PT', P: 'PT', SP: 'SP', S: 'SP', KR: 'KR', K: 'KR' };

function languageOf(code) {
  const hit = /-([A-Z]{1,2})[0-9]/.exec(String(code || '').toUpperCase());
  return (hit && REGION_LANGUAGE[hit[1]]) || 'EN';
}

function art(imageId, name) {
  const blank = () => h('span', { class: 'noart' }, name || 'No picture');
  if (!imageId) return blank();
  const img = h('img', { src: `/img/small/${encodeURIComponent(imageId)}.jpg`, alt: '', loading: 'lazy' });
  img.addEventListener('error', () => img.replaceWith(blank()), { once: true });
  return img;
}

export function createReview(root, cb) {
  let entries = [];
  let pos = 0;
  let form = null;
  let lists = [];
  let tips = null;                 // rarity name -> how to tell
  let loaded = false;
  let loadError = null;
  let keepPhotos = true;           // "Keep scan photos" on the PC: when off there is no photo to use
  const seen = new Set();          // scan ids in the loaded queue
  const done = new Set();          // 'scan:index' confirmed here
  const skipped = new Set();       // 'scan:index' left for the PC, this visit

  const keyOf = (e) => `${e.scan.scan_id}:${e.index === null ? 'x' : e.index}`;

  async function loadTips() {
    if (tips) return;
    try {
      const data = await get('/api/ref/rarities');
      const rows = Array.isArray(data) ? data : (data && (data.rarities || data.items)) || [];
      tips = new Map();
      for (const row of rows) {
        const name = row && (row.name || row.rarity);
        const text = row && (row.how_to_tell || row.how || row.tell || row.hint || row.text || row.description);
        if (name) tips.set(name, text || '');
      }
    } catch (e) {
      tips = null;               // asked again next time
    }
  }

  async function load() {
    loadError = null;
    try {
      const [pending, listData] = await Promise.all([get('/api/scan/pending'), get('/api/lists').catch(() => null)]);
      await loadTips();
      if (listData) lists = Array.isArray(listData) ? listData : (listData.lists || []);
      const scans = Array.isArray(pending) ? pending : (pending.scans || []);
      keepPhotos = !(pending && pending.keep_photos === false);
      entries = [];
      seen.clear();
      for (const scan of scans) {
        seen.add(scan.scan_id);
        const cards = (scan.result && scan.result.cards) || [];
        if (!cards.length) {
          entries.push({ scan, index: null, card: null, of: 1 });
          continue;
        }
        cards.forEach((card, index) => {
          if (card && (card.confirmed || card.item_id)) return;
          entries.push({ scan, index, card, of: cards.length });
        });
      }
      entries = entries.filter((e) => !done.has(keyOf(e)) && !skipped.has(keyOf(e)));
      loaded = true;
    } catch (e) {
      loadError = e.status === 0 ? 'The PC is not reachable. Your photos are safe: review them later, here or on the PC.'
        : (e.message || 'The review list could not be loaded.');
    }
    pos = 0;
    startForm();
    draw();
    cb.onCount(entries.length);
  }

  /** How many of these scan ids are not in the list on screen. */
  function unseen(ids) {
    return loaded ? ids.filter((id) => !seen.has(id)).length : 0;
  }

  // ------------------------------------------------------------------ the form for one card
  function startForm() {
    const e = entries[pos];
    form = {
      entry: e || null, cardId: null, name: '', imageId: null, sets: null, setsError: null, setCode: null,
      artworks: [], artPick: null, artDefault: null, artTouched: false, printPhoto: null,
      printingId: null, edition: null, condition: remember('condition') || 'NM', qty: 1,
      // the chosen profile (Scan tab) decides the list; with All cards, the list used last time
      listId: (cb.profileId && cb.profileId()) || remember('list'), language: 'EN', fake: false, searching: false, results: null,
      searchNote: null, removeArmed: false, sending: false,
    };
    if (!e || !e.card) {
      form.searching = !!e;
      return;
    }
    const best = e.card.best;
    if (best && best.confident && best.card_id) {
      const cand = (e.card.candidates || []).find((c) => c.card_id === best.card_id);
      chooseCard(best.card_id, cand ? cand.name : '', cand ? cand.image_id : null, null, best.printing_id || null);
    }
  }

  function currentSet() {
    return (form.sets || []).find((s) => s.set_code === form.setCode) || null;
  }

  function currentPrinting() {
    const set = currentSet();
    return (set && (set.printings || []).find((p) => p.printing_id === form.printingId)) || null;
  }

  function editionChoices() {
    const p = currentPrinting();
    return p && p.editions && p.editions.length ? p.editions : EDITIONS;
  }

  function pickPrinting(id) {
    form.printingId = id;
    form.edition = null;
    // another printing has another photo: its tile is asked for again (loadPrintPhoto)
    photoSeq += 1;
    form.printPhoto = null;
    if (form.artPick === 'printing') {
      form.artPick = form.artDefault;
      form.artTouched = false;
    }
    if (id === null) return;
    const choices = editionChoices();
    const read = form.entry && form.entry.card && form.entry.card.edition;
    if (read && read.confident && choices.includes(read.value)) form.edition = read.value;
    else if (choices.length === 1) form.edition = choices[0];
  }

  function pickSet(code, printingId) {
    form.setCode = code;
    form.language = languageOf(code);
    const set = currentSet();
    const printings = (set && set.printings) || [];
    if (printings.length === 1) pickPrinting(printings[0].printing_id);
    else if (printingId && printings.some((p) => p.printing_id === printingId)) pickPrinting(printingId);
    else pickPrinting(null);       // several rarities: the owner decides, never the scanner
  }

  async function chooseCard(cardId, name, imageId, code, printingId) {
    const mine = form;
    Object.assign(form, { cardId, name: name || '', imageId: imageId || null, sets: null, setsError: null,
      setCode: null, printingId: null, edition: null, searching: false, results: null, artworks: [], artPick: null,
      artDefault: null, artTouched: false, printPhoto: null });
    photoSeq += 1;
    draw();
    try {
      const data = await get(`/api/ref/card/${encodeURIComponent(cardId)}`);
      if (form !== mine || form.cardId !== cardId) return;
      form.sets = data.sets || [];
      startArt(data.artworks || []);
      if (!form.name && data.card) form.name = data.card.name || '';
      const read = form.entry && form.entry.card && form.entry.card.set_code;
      const wanted = String(code || (read && read.text) || '').toUpperCase();
      const hit = form.sets.find((s) => String(s.set_code).toUpperCase() === wanted);
      if (hit) pickSet(hit.set_code, printingId);
      else if (form.sets.length === 1) pickSet(form.sets[0].set_code, printingId);
      await loadPrintPhoto();
      if (form !== mine || form.cardId !== cardId) return;
    } catch (e) {
      if (form !== mine) return;
      form.setsError = e.status === 0 ? 'The PC is not reachable.' : (e.message || 'The card could not be loaded.');
    }
    draw();
  }

  // "Which picture is yours?" for the chosen card. The scanner's own answer counts only for the card it
  // named; for any other card nothing is taken as sure. Not sure = the owner's own photo, until a pick.
  function canPhoto() {
    return keepPhotos && !!(form.entry && form.entry.scan && form.entry.scan.photo);
  }

  function startArt(all) {
    const card = (form.entry && form.entry.card) || {};
    const best = card.best || {};
    const mine = best.card_id === form.cardId;
    form.artworks = mine && Array.isArray(card.artworks) && card.artworks.length ? card.artworks : all;
    form.artPick = null;
    form.artTouched = false;
    if (form.artworks.length === 1) form.artPick = form.artworks[0];
    else if (form.artworks.length > 1) {
      if (mine && best.art_sure && form.artworks.includes(best.image_id)) form.artPick = best.image_id;
      else if (canPhoto()) form.artPick = 'photo';
    }
    form.artDefault = form.artPick;
  }

  // The photo of the chosen printing (from TCGplayer, kept on the PC): the first tile of "Which picture is
  // yours?". Asked for when the printing is chosen. Answers true when there is a tile to show.
  let photoSeq = 0;
  const askPrintPhoto = (id) => get(`/api/printing-photo?printing_id=${encodeURIComponent(id)}`);
  const tileOf = (info) => (info && (info.state === 'getting' || (info.state === 'ready'
    && /^\/img\/tcg\/[0-9]{1,12}\.jpg$/.test(String(info.url))))) ? info : null;

  async function loadPrintPhoto() {
    const mine = form;
    const id = form.printingId;
    photoSeq += 1;
    const seq = photoSeq;
    form.printPhoto = null;
    if (!id) return false;
    let info = null;
    try {
      info = await askPrintPhoto(id);
    } catch (e) {
      info = null;
    }
    if (form !== mine || form.printingId !== id || seq !== photoSeq) return false;
    form.printPhoto = tileOf(info);
    if (form.printPhoto && form.printPhoto.state === 'getting') watchPrintPhoto(mine, id, seq, 30);
    return !!form.printPhoto;
  }

  // While the PC is fetching the photo, look again every few seconds. Only the tile itself changes when it
  // arrives: nothing else on the screen moves.
  function watchPrintPhoto(mine, id, seq, left) {
    setTimeout(async () => {
      const same = () => form === mine && form.printingId === id && seq === photoSeq;
      if (!same() || left <= 0) return;
      let info = null;
      try {
        info = await askPrintPhoto(id);
      } catch (e) {
        return;
      }
      if (!same()) return;
      if (info && info.state === 'getting') {
        watchPrintPhoto(mine, id, seq, left - 1);
        return;
      }
      form.printPhoto = tileOf(info) || { state: 'gone' };
      const old = root.querySelector('.arts [data-art="printing"]');
      if (old) old.replaceWith(printTile());
      for (const tile of root.querySelectorAll('.arts .pick[data-art]')) {
        const on = tile.dataset.art === String(shownPick());
        tile.classList.toggle('on', on);
        if (tile.hasAttribute('aria-pressed')) tile.setAttribute('aria-pressed', on ? 'true' : 'false');
      }
    }, 4000);
  }

  // After the owner chose a set code or a rarity: draw at once, then once more if a photo tile came.
  function afterPrinting() {
    const mine = form;
    draw();
    loadPrintPhoto().then((tile) => { if (tile && form === mine) draw(); });
  }

  const printReady = () => !!form.printPhoto && form.printPhoto.state === 'ready';

  // The picture the card will show: the photo of the printing when there is one and the owner chose
  // nothing themselves, else their choice (or the scanner's sure artwork, or their own photo).
  function shownPick() {
    if (form.artPick === 'printing') return printReady() ? 'printing' : form.artDefault;
    return !form.artTouched && printReady() ? 'printing' : form.artPick;
  }

  function printTile() {
    const p = form.printPhoto;
    if (!p) return null;
    const words = ['Photo of this printing', h('small', {}, 'from TCGplayer')];
    if (p.state !== 'ready') {
      return h('div', { class: 'pick wait', 'data-art': 'printing' },
        h('span', { class: 'noart' }, p.state === 'getting' ? 'Getting the photo...' : 'No photo for this printing'), words);
    }
    const on = shownPick() === 'printing';
    const img = h('img', { src: p.url, alt: '', loading: 'lazy' });
    img.addEventListener('error', () => img.replaceWith(h('span', { class: 'noart' }, 'No picture')), { once: true });
    return h('button', { type: 'button', class: on ? 'pick on' : 'pick', 'aria-pressed': on ? 'true' : 'false',
      'data-art': 'printing', onclick: () => { form.artPick = 'printing'; form.artTouched = true; draw(); } }, img, words);
  }

  function artBlock(e) {
    if (!form.cardId || !form.artworks.length || (form.artworks.length < 2 && !form.printPhoto)) return [];
    const out = [h('h3', {}, 'Which picture is yours?')];
    const shown = shownPick();
    const picks = form.artworks.map((a, i) => h('button', { type: 'button', class: a === shown ? 'pick on' : 'pick',
      'aria-pressed': a === shown ? 'true' : 'false', 'aria-label': `Picture ${i + 1}`, 'data-art': String(a),
      onclick: () => { form.artPick = a; form.artTouched = true; draw(); } }, art(a, '')));
    const first = printTile();
    if (first) picks.unshift(first);
    if (canPhoto()) {
      const cut = e.card && e.card.cutout;
      const mine = cut ? h('img', { src: `/photo/${encodeURIComponent(cut)}`, alt: '', loading: 'lazy' }) : h('span', { class: 'noart' }, 'Your photo');
      if (cut) mine.addEventListener('error', () => mine.replaceWith(h('span', { class: 'noart' }, 'Your photo')), { once: true });
      picks.push(h('button', { type: 'button', class: shown === 'photo' ? 'pick on' : 'pick',
        'aria-pressed': shown === 'photo' ? 'true' : 'false', 'data-art': 'photo',
        onclick: () => { form.artPick = 'photo'; form.artTouched = true; draw(); } }, mine, 'None of these: use my photo'));
    }
    out.push(h('div', { class: 'cands arts' }, picks));
    const best = (e.card && e.card.best) || {};
    if (form.artworks.length > 1 && !(best.card_id === form.cardId && best.art_sure)) {
      out.push(h('p', { class: 'hint' }, shown === 'printing' && !form.artTouched
        ? 'The scanner could not tell which picture is on your card, so the card shows the photo of this printing until you pick another.'
        : (canPhoto()
          ? 'The scanner could not tell which picture is on your card, so the card shows your own photo until you pick one.'
          : 'The scanner could not tell which picture is on your card. Pick it here.')));
    }
    return out;
  }

  async function search(text) {
    const mine = form;
    const q = text.trim();
    if (q.length < 2) {
      form.searchNote = 'Type at least 2 letters.';
      draw();
      return;
    }
    form.searchNote = 'Searching...';
    form.results = null;
    draw();
    try {
      const data = await get(`/api/ref/search?q=${encodeURIComponent(q)}&limit=20`);
      if (form !== mine) return;
      form.results = { cards: data.cards || [], printings: data.printings || [] };
      form.searchNote = form.results.cards.length || form.results.printings.length ? null
        : 'Nothing found. Check the spelling, or review this card on the PC.';
    } catch (e) {
      if (form !== mine) return;
      form.searchNote = e.status === 0 ? 'The PC is not reachable.' : (e.message || 'The search did not work.');
    }
    draw();
  }

  function missing() {
    if (!form.cardId) return 'Tap the right card first.';
    if (!form.sets) return form.setsError || 'Loading the sets...';
    if (!form.setCode) return 'Choose the set code printed on the card.';
    if (!form.printingId) return 'Choose the rarity.';
    if (!form.edition) return 'Choose the edition.';
    return null;
  }

  function leave(e) {
    entries = entries.filter((x) => x !== e);
    if (pos >= entries.length) pos = 0;
    cb.onCount(entries.length);
    if (!entries.length) {
      load();                      // a fresh look: more may have come in
      return;
    }
    startForm();
    draw();
    window.scrollTo(0, 0);
  }

  async function confirm() {
    const e = form.entry;
    if (form.sending || missing()) return;
    form.sending = true;
    draw();
    const item = { printing_id: form.printingId, edition: form.edition, language: form.language,
      condition: form.condition, quantity: form.qty };
    if (form.listId) item.list_id = form.listId;
    if (form.fake) item.flagged_fake = true;
    // the picture, only when the owner tapped one: the photo of the printing, an artwork, or null for
    // "use my photo". Otherwise nothing is sent and the PC's own order decides.
    if (form.artTouched && form.artPick === 'printing') {
      if (printReady()) item.use_printing_photo = true;
    } else if (form.artTouched && form.artPick !== null) {
      item.image_id = form.artPick === 'photo' ? null : form.artPick;
    }
    try {
      await post(`/api/scan/${encodeURIComponent(e.scan.scan_id)}/confirm`,
        { card_index: e.index === null ? 0 : e.index, item });
    } catch (err) {
      form.sending = false;
      draw();
      cb.toast(err.status === 0 ? 'The PC is not reachable. Nothing was added: try again.' : err.message, true);
      return;
    }
    const p = currentPrinting();
    remember('condition', form.condition);
    remember('list', form.listId);
    done.add(keyOf(e));
    cb.toast(`Added: ${form.qty} x ${form.name} (${form.setCode}${p ? ', ' + p.rarity : ''})`);
    cb.onAdded();
    leave(e);
  }

  function skip() {
    const e = form.entry;
    skipped.add(keyOf(e));
    cb.toast('Skipped. It waits for you on the PC.');
    leave(e);
  }

  async function removePhoto() {
    const e = form.entry;
    if (!form.removeArmed) {
      form.removeArmed = true;
      draw();
      return;
    }
    try {
      await post(`/api/scan/${encodeURIComponent(e.scan.scan_id)}/discard`, {});
    } catch (err) {
      cb.toast(err.status === 0 ? 'The PC is not reachable. The photo was not removed.' : err.message, true);
      return;
    }
    const gone = entries.filter((x) => x.scan.scan_id === e.scan.scan_id);
    gone.forEach((x) => done.add(keyOf(x)));
    entries = entries.filter((x) => x.scan.scan_id !== e.scan.scan_id || x === e);
    cb.toast('Photo removed.');
    leave(e);
  }

  // ------------------------------------------------------------------ drawing
  function choice(label, on, onTap, small) {
    return h('button', { type: 'button', class: on ? 'pick on' : 'pick', 'aria-pressed': on ? 'true' : 'false',
      onclick: onTap }, label, small ? h('small', {}, small) : null);
  }

  function photoBlock(e) {
    const res = e.scan.result || {};
    const name = e.scan.photo || res.photo;
    const wrap = h('div', { class: 'photo-wrap' });
    if (name) {
      const img = h('img', { src: `/photo/${encodeURIComponent(name)}`, alt: 'Your photo' });
      wrap.append(img);
      const corners = e.card && e.card.corners;
      if (Array.isArray(corners) && corners.length === 4) {
        img.addEventListener('load', () => {
          const w = img.naturalWidth;
          const ht = img.naturalHeight;
          if (!corners.every((c) => Array.isArray(c) && c[0] >= 0 && c[0] <= w && c[1] >= 0 && c[1] <= ht)) return;
          const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
          svg.setAttribute('viewBox', `0 0 ${w} ${ht}`);
          const poly = document.createElementNS('http://www.w3.org/2000/svg', 'polygon');
          poly.setAttribute('points', corners.map((c) => `${c[0]},${c[1]}`).join(' '));
          svg.append(poly);
          wrap.append(svg);
        }, { once: true });
      }
    }
    return wrap;
  }

  function searchBlock() {
    const input = h('input', { class: 'field', type: 'search', placeholder: 'Card name or set code',
      autocapitalize: 'off', autocomplete: 'off', enterkeyhint: 'search', 'aria-label': 'Card name or set code' });
    const box = h('form', { onsubmit: (ev) => { ev.preventDefault(); search(input.value); } },
      input, h('button', { class: 'btn', type: 'submit' }, 'Search'));
    const out = h('div', { class: 'results' });
    if (form.searchNote) out.append(h('p', { class: 'hint' }, form.searchNote));
    if (form.results) {
      for (const p of form.results.printings.slice(0, 12)) {
        out.append(h('button', { type: 'button', class: 'pick',
          onclick: () => chooseCard(p.card_id, p.name, p.image_id, p.set_code, p.printing_id) },
        art(p.image_id, ''), h('span', {}, p.name, h('small', {}, `${p.set_code} · ${p.rarity}`))));
      }
      for (const c of form.results.cards.slice(0, 12)) {
        out.append(h('button', { type: 'button', class: 'pick', onclick: () => chooseCard(c.card_id, c.name, c.image_id) },
          art(c.image_id, ''), h('span', {}, c.name, h('small', {}, c.kind || ''))));
      }
    }
    return h('div', {}, h('h3', {}, 'Search by name or set code'), box, out);
  }

  // A card printed in several sets whose code was not read: a close-up photo of the code, read on the PC
  // against this card's codes only. The close-up is not kept.
  function closeUpBlock(e) {
    const read = e.card && e.card.set_code;
    if (!e.card || e.index === null || !form.sets || form.sets.length < 2) return [];
    if (read && read.text && read.confident && read.text === form.setCode) return [];
    const input = h('input', { type: 'file', id: 'closeup-file', accept: 'image/*', capture: 'environment', class: 'file',
      'aria-label': 'Close-up of the set code', onchange: () => sendCloseUp(e, input) });
    const btn = h('button', { type: 'button', class: 'btn small', id: 'closeup', disabled: !!form.closeUpBusy,
      onclick: () => input.click() }, form.closeUpBusy ? 'Reading the close-up...' : 'Close-up of the set code');
    return [h('div', { class: 'closeup' }, btn, input,
      h('p', { class: 'hint' }, 'Hold the phone about 10 cm from the code (bottom right of the picture), flat, '
        + 'no reflection on it. The PC reads it and picks the set code.'))];
  }

  async function sendCloseUp(e, input) {
    const file = input.files && input.files[0];
    if (!file) return;
    const mine = form;
    form.closeUpBusy = true;
    draw();
    let answer = null;
    try {
      answer = await api('POST', `/api/scan/${encodeURIComponent(e.scan.scan_id)}/code-photo?card=${e.index}&card_id=${encodeURIComponent(form.cardId)}`,
        { body: file, headers: { 'Content-Type': file.type || 'image/jpeg' }, timeout: 90000 });
    } catch (err) {
      if (form === mine) form.closeUpBusy = false;
      cb.toast(err.status === 0 ? 'The PC is not reachable. Try the close-up again.' : err.message, true);
      if (form === mine) draw();
      return;
    }
    if (form !== mine) return;
    form.closeUpBusy = false;
    if (answer && answer.found) {
      const fresh = answer.scan && answer.scan.result && answer.scan.result.cards && answer.scan.result.cards[e.index];
      if (fresh) { e.card = fresh; e.scan = answer.scan; }
      if (form.sets.some((s) => s.set_code === answer.set_code)) {
        pickSet(answer.set_code, null);
        afterPrinting();
      }
      cb.toast(answer.message || ('Read ' + answer.set_code));
    } else {
      cb.toast((answer && answer.message) || 'The set code could not be read in the close-up.', true);
    }
    draw();
  }

  function detailBlocks(e) {
    const out = [];
    if (!form.cardId) return out;
    if (!form.sets) {
      out.push(h('p', { class: 'hint' }, form.setsError || 'Loading the sets...'));
      return out;
    }
    if (!form.sets.length) {
      out.push(h('p', { class: 'hint' }, 'This card has no set in the data yet. Skip it and add it on the PC.'));
      return out;
    }
    // set code
    out.push(h('h3', {}, 'Set code (bottom right of the picture)'));
    const sel = h('select', { class: 'field', 'aria-label': 'Set code',
      onchange: () => { pickSet(sel.value || null, null); afterPrinting(); } },
    h('option', { value: '' }, 'Choose the set code'),
    form.sets.map((s) => h('option', { value: s.set_code, selected: s.set_code === form.setCode },
      `${s.set_code} · ${s.set_name || ''}`)));
    out.push(sel);
    out.push(...closeUpBlock(e));
    const set = currentSet();
    if (!set) return out;

    // rarity: only the ones this set code was printed in
    const hints = new Map(((e.card && e.card.rarity_hints) || []).map((r) => [r.rarity, r.score || 0]));
    const printings = [...(set.printings || [])].sort((a, b) => (hints.get(b.rarity) || 0) - (hints.get(a.rarity) || 0));
    out.push(h('h3', {}, printings.length > 1 ? 'Which rarity? This code has ' + printings.length : 'Rarity'));
    out.push(h('div', { class: 'opts tall' }, printings.map((p) => choice(p.rarity, p.printing_id === form.printingId,
      () => { pickPrinting(p.printing_id); afterPrinting(); }, (tips && tips.get(p.rarity)) || null))));
    if (!form.printingId) return out;

    out.push(h('h3', {}, 'Edition'));
    const eds = [...editionChoices(), 'Unknown'];
    out.push(h('div', { class: 'opts' }, eds.map((ed) => choice(ed === 'Unknown' ? 'Not sure' : ed, ed === form.edition,
      () => { form.edition = ed; draw(); }))));

    out.push(h('h3', {}, 'Condition'));
    out.push(h('div', { class: 'opts' }, CONDITIONS.map(([code, label]) => choice(code, code === form.condition,
      () => { form.condition = code; draw(); }, label))));

    out.push(h('h3', {}, 'How many'));
    out.push(h('div', { class: 'qty' },
      h('button', { type: 'button', class: 'btn', 'aria-label': 'One less', disabled: form.qty <= 1,
        onclick: () => { form.qty = Math.max(1, form.qty - 1); draw(); } }, '-'),
      h('output', {}, String(form.qty)),
      h('button', { type: 'button', class: 'btn', 'aria-label': 'One more',
        onclick: () => { form.qty = Math.min(999, form.qty + 1); draw(); } }, '+')));

    if (lists.length) {
      out.push(h('h3', {}, 'List'));
      const listSel = h('select', { class: 'field', 'aria-label': 'List',
        onchange: () => { form.listId = listSel.value ? Number(listSel.value) : null; } },
      h('option', { value: '' }, 'No list'),
      lists.map((l) => h('option', { value: l.list_id, selected: l.list_id === form.listId }, l.name)));
      out.push(listSel);
    }

    out.push(h('h3', {}, 'Language'));
    const langSel = h('select', { class: 'field', 'aria-label': 'Language', onchange: () => { form.language = langSel.value; draw(); } },
      LANGUAGES.map(([code, label]) => h('option', { value: code, selected: code === form.language }, label)));
    out.push(langSel);

    // prices to look at in Safari; for Japanese and Asian-English copies also the Asian shops
    const p = currentPrinting();
    const looks = lookupLinks({ name: form.name, set_code: form.setCode, rarity: p ? p.rarity : null,
      language: form.language, asian_code: (p && p.asian_code) || set.asian_code || null });
    if (looks.length) {
      out.push(h('h3', {}, 'Look up prices'));
      out.push(h('div', { class: 'looks' }, looks));
      out.push(h('p', { class: 'hint' }, 'Opens in Safari. The app reads nothing from these sites.'));
    }

    const fake = h('input', { type: 'checkbox', checked: form.fake, onchange: () => { form.fake = fake.checked; } });
    out.push(h('label', { class: 'tick' }, fake, 'This one is a fake or a proxy'));
    return out;
  }

  function draw() {
    const keepY = window.scrollY;
    root.replaceChildren();
    if (loadError) {
      root.append(h('div', { class: 'empty' }, h('b', {}, 'Not loaded'), loadError),
        h('button', { class: 'btn', type: 'button', onclick: load }, 'Try again'));
      return;
    }
    if (!loaded) {
      root.append(h('div', { class: 'empty' }, 'Loading...'));
      return;
    }
    const e = form && form.entry;
    if (!e) {
      root.append(h('div', { class: 'empty' }, h('b', {}, 'Nothing to review'),
        skipped.size ? `${skipped.size} skipped: they wait for you on the PC.`
          : 'Cards you photograph show up here once the PC has read them.'),
      h('button', { class: 'btn', type: 'button', onclick: load }, 'Look again'));
      return;
    }
    const res = e.scan.result || {};
    root.append(h('p', { class: 'count' }, `Card ${pos + 1} of ${entries.length}`
      + (e.of > 1 ? ` · card ${e.index + 1} of ${e.of} in this photo` : '')));
    root.append(photoBlock(e));

    const notes = [...((res.quality && res.quality.tips) || [])];
    if (res.message) notes.unshift(res.message);
    if (!e.card && !res.message) notes.unshift('No card was found in this photo.');
    if (notes.length) {
      root.append(h('div', { class: 'tips' }, 'For a better photo next time:', h('ul', {}, notes.map((t) => h('li', {}, t)))));
    }

    const code = e.card && e.card.set_code;
    if (code && code.text) {
      root.append(h('p', { class: 'read' }, 'Set code read: ', h('b', {}, code.text),
        code.confident ? null : h('span', { class: 'unsure' }, ' (not sure: check it)')));
    } else if (e.card) {
      root.append(h('p', { class: 'read' }, 'The set code could not be read.'));
    }

    const cands = (e.card && e.card.candidates) || [];
    if (cands.length) {
      root.append(h('h3', {}, 'Which card is it?'));
      root.append(h('div', { class: 'cands' }, cands.slice(0, 5).map((c) => h('button', { type: 'button',
        class: c.card_id === form.cardId && !form.searching ? 'pick on' : 'pick',
        'aria-pressed': c.card_id === form.cardId ? 'true' : 'false',
        onclick: () => chooseCard(c.card_id, c.name, c.image_id) }, art(c.image_id, c.name), c.name))));
    }
    if (form.cardId && !cands.some((c) => c.card_id === form.cardId)) {
      root.append(h('p', { class: 'read' }, 'Chosen: ', h('b', {}, form.name || 'card ' + form.cardId)));
    }
    if (form.searching) root.append(searchBlock());
    else {
      root.append(h('button', { class: 'btn small', type: 'button',
        onclick: () => { form.searching = true; draw(); } }, cands.length ? 'None of these: search' : 'Search for the card'));
    }

    root.append(...artBlock(e));
    root.append(...detailBlocks(e));

    const need = missing();
    root.append(h('p', { class: 'need' }, need || ''));
    root.append(h('div', { class: 'actions' },
      h('button', { class: 'btn primary', type: 'button', id: 'confirm', disabled: !!need || form.sending, onclick: confirm },
        form.sending ? 'Adding...' : 'Confirm and next'),
      h('button', { class: 'btn', type: 'button', onclick: skip }, 'Skip (do it on the PC)'),
      h('button', { class: 'btn danger', type: 'button', onclick: removePhoto },
        form.removeArmed ? 'Tap again to remove this photo' : 'Bad photo: remove it')));
    window.scrollTo(0, keepY);
  }

  return { load, unseen, isLoaded: () => loaded };
}
