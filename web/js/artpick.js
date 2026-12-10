// "Which picture is yours?": the photo of the exact printing (from TCGplayer, kept on this PC), the card's
// artworks as small pictures, and "None of these: use my photo". Used in Review and on a card's edit form.
// Drawn for a card with more than one artwork, and for any card whose printing has a photo.
import { h, fill } from './dom.js';
import { cardPic } from './ui.js';

let pickCount = 0;
const ASK_AGAIN_MS = 3000;     // while the printing photo is being fetched, its tile looks again this often
const ASK_AGAIN_TIMES = 40;

// opts: artworks (picture ids, best first), name (the card), picked (picture id or null),
// photo (path of the owner's cut-out photo, or null when there is none to show yet),
// canPhoto (offer "use my photo"), usePhoto (start with it chosen), unsure (the scanner could not tell),
// pickedPrinting (the card shows the printing photo now), autoPrinting (when the printing photo is there and
// the owner chose nothing themselves, it is the picture: start with it chosen. Default true).
// Returns { el, value(), changed(), setPrinting(info, again) }.
// value() is {image_id: n}, {use_photo: true}, {use_printing_photo: true} or null (nothing chosen).
// setPrinting(info, again): info is the answer of GET /api/printing-photo ({state, url}) or null; again is
// a function that asks once more (used while the state is "getting").
export function artPicker(opts) {
  const id = 'art' + (++pickCount);
  const arts = (opts.artworks || []).filter((a) => Number.isInteger(a));
  const auto = opts.autoPrinting !== false;
  let choice = null;
  if (opts.picked != null && arts.includes(opts.picked)) choice = { image_id: opts.picked };
  else if (opts.canPhoto && opts.usePhoto) choice = { use_photo: true };
  const mark = () => (choice ? JSON.stringify(choice) : '');
  let start = mark();
  let touched = false;
  let ready = false;       // the printing tile shows a photo that can be picked
  let hasTile = false;
  let askSeq = 0;

  const box = h('div', { class: 'art-list', role: 'radiogroup', 'aria-label': 'Which picture is yours' });
  const printRadio = h('input', { type: 'radio', name: id, value: 'printing', disabled: true });
  printRadio.addEventListener('change', () => { choice = { use_printing_photo: true }; touched = true; });
  const printPic = h('span', { class: 'art-print-pic' });
  // the tile is only in the page while there is a photo (or one is on its way): first in the row
  const printTile = h('label', { class: 'art-opt art-print', data: { art: 'printing', state: 'none' } }, printRadio, printPic,
    h('span', { class: 'art-own-text', text: 'Photo of this printing' }), h('span', { class: 'art-from', text: 'from TCGplayer' }));
  arts.forEach((a, i) => {
    const radio = h('input', { type: 'radio', name: id, value: a, checked: !!choice && choice.image_id === a });
    radio.addEventListener('change', () => { choice = { image_id: a }; touched = true; });
    box.append(h('label', { class: 'art-opt', data: { art: a }, title: 'Picture ' + (i + 1) }, radio, cardPic(a, opts.name, 'thumb')));
  });
  if (opts.canPhoto) {
    const radio = h('input', { type: 'radio', name: id, value: 'photo', checked: !!choice && !!choice.use_photo });
    radio.addEventListener('change', () => { choice = { use_photo: true }; touched = true; });
    box.append(h('label', { class: 'art-opt art-own', data: { art: 'photo' } }, radio,
      opts.photo ? cardPic(null, opts.name, 'thumb', opts.photo) : h('span', { class: 'cardpic cardpic-thumb art-own-blank', 'aria-hidden': 'true' }),
      h('span', { class: 'art-own-text', text: 'None of these: use my photo' })));
  }
  const hint = h('p', { class: 'field-hint art-hint', hidden: true });
  const el = h('fieldset', { class: 'art-set', hidden: true }, h('legend', { text: 'Which picture is yours?' }), box, hint);

  const visible = () => arts.length >= 2 || hasTile;
  function refresh() {
    el.hidden = !visible();
    let text = null;
    if (opts.unsure) {
      if (ready && !touched && choice && choice.use_printing_photo) text = 'The scanner could not tell which picture is on your card, so the card shows the photo of this printing until you pick another.';
      else if (opts.canPhoto) text = 'The scanner could not tell which picture is on your card, so the card shows your own photo until you pick one.';
      else text = 'The scanner could not tell which picture is on your card. Pick it here.';
    }
    hint.textContent = text || '';
    hint.hidden = !text;
  }
  function check(radio) {
    for (const r of box.querySelectorAll('input[type=radio]')) r.checked = r === radio;
  }

  function setPrinting(info, again) {
    const mine = ++askSeq;
    const state = info && (info.state === 'ready' || info.state === 'getting') ? info.state : 'none';
    printTile.dataset.state = state;
    hasTile = state !== 'none';
    ready = state === 'ready' && !!info.url;
    if (hasTile && !printTile.isConnected && printTile.parentNode !== box) box.prepend(printTile);
    if (!hasTile) printTile.remove();
    printRadio.disabled = !ready;
    if (ready) {
      fill(printPic, cardPic(null, opts.name, 'thumb', info.url));
      // the owner chose nothing themselves: the photo of the printing is the picture the card shows
      if (!touched && (auto || opts.pickedPrinting)) {
        choice = { use_printing_photo: true };
        check(printRadio);
        start = mark();
      }
    } else {
      fill(printPic, hasTile ? h('span', { class: 'cardpic cardpic-thumb art-own-blank art-wait', text: 'Getting the photo...' }) : null);
      if (choice && choice.use_printing_photo) {       // it went away: back to nothing chosen
        choice = null;
        check(null);
        if (!touched) start = mark();
      }
      if (state === 'getting' && typeof again === 'function') {
        let left = ASK_AGAIN_TIMES;
        const look = async () => {
          if (mine !== askSeq || !el.isConnected || left-- <= 0) return;
          let next = null;
          try { next = await again(); } catch (e) { next = null; }
          if (mine !== askSeq) return;
          if (next && next.state === 'getting') setTimeout(look, ASK_AGAIN_MS);
          else setPrinting(next, again);
        };
        setTimeout(look, ASK_AGAIN_MS);
      }
    }
    refresh();
  }
  refresh();
  return {
    el,
    value() { return visible() && !(choice && choice.use_printing_photo && !ready) ? choice : null; },
    changed() { return mark() !== start; },
    setPrinting,
  };
}
