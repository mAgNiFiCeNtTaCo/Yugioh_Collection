// Toasts with Undo, in-page dialogs, calm notes, card pictures with a drawn placeholder.
import { h, clear, fill } from './dom.js';
import { post } from './api.js';

export const bus = new EventTarget();

// Tell every screen that the collection changed, so the one on show reloads.
export function changed(what) {
  bus.dispatchEvent(new CustomEvent('changed', { detail: what || 'items' }));
}

// ---------------------------------------------------------------- times

// The one helper for every time shown on the page: this PC's own local time (2026-12-09 06:24), never UTC.
// A plain day (2026-12-09) is shown as it is. Nothing to show gives `empty`.
export function localTime(iso, empty) {
  if (iso == null || iso === '') return empty === undefined ? '' : empty;
  const text = String(iso);
  if (/^\d{4}-\d{2}-\d{2}$/.test(text)) return text;
  const d = new Date(text);
  if (Number.isNaN(d.getTime())) return text;
  const two = (n) => String(n).padStart(2, '0');
  return d.getFullYear() + '-' + two(d.getMonth() + 1) + '-' + two(d.getDate()) + ' ' + two(d.getHours()) + ':' + two(d.getMinutes());
}

// ---------------------------------------------------------------- toasts

export function toast(message, opts) {
  const o = opts || {};
  const box = document.getElementById('toasts');
  const el = h('div', { class: 'toast' + (o.error ? ' toast-error' : ''), role: o.error ? 'alert' : 'status' },
    h('span', { class: 'toast-msg', text: message }));
  const close = () => { clearTimeout(timer); el.remove(); };
  const ids = o.changeIds || (o.changeId != null ? [o.changeId] : []);
  if (ids.length) {
    const btn = h('button', { class: 'btn btn-small toast-undo', type: 'button', text: 'Undo' });
    btn.addEventListener('click', async () => {
      btn.disabled = true;
      try {
        for (const id of ids.slice().reverse()) await post('/api/undo', { change_id: id });
        close();
        toast('Undone.');
        changed();
      } catch (err) {
        close();
        showError(err);
        changed();
      }
    });
    el.append(btn);
  }
  el.append(h('button', { class: 'toast-close', type: 'button', 'aria-label': 'Close this message', text: '×', onclick: close }));
  const timer = setTimeout(close, o.error ? 20000 : (ids.length ? 15000 : 6000));
  box.append(el);
  while (box.children.length > 4) box.firstChild.remove();
  return el;
}

export function showError(err) {
  toast(err && err.message ? err.message : 'Something went wrong.', { error: true });
}

// ---------------------------------------------------------------- dialogs

const openModals = [];

export function modalOpen() {
  return openModals.length > 0;
}

export function closeTopModal() {
  const top = openModals[openModals.length - 1];
  if (top) top.close();
  return !!top;
}

// buttons: [{label, primary, danger, action}]. An action that returns false keeps the dialog open.
export function modal(title, body, buttons, opts) {
  const o = opts || {};
  const back = h('div', { class: 'modal-back' });
  const error = h('p', { class: 'form-error', role: 'alert', hidden: true });
  const foot = h('div', { class: 'modal-foot' });
  const box = h('div', { class: 'modal' + (o.wide ? ' modal-wide' : ''), role: 'dialog', 'aria-modal': 'true', 'aria-label': title },
    h('h2', { class: 'modal-title', text: title }),
    h('div', { class: 'modal-body' }, body),
    error, foot);
  back.append(box);
  const before = document.activeElement;
  const ctl = {
    el: box,
    close() {
      const i = openModals.indexOf(ctl);
      if (i >= 0) openModals.splice(i, 1);
      back.remove();
      if (o.onClose) o.onClose();
      if (before && before.focus && document.contains(before)) before.focus();
    },
    fail(message) {
      error.textContent = message;
      error.hidden = !message;
    },
  };
  let primary = null;
  let busy = false;
  for (const b of buttons || []) {
    const btn = h('button', { type: 'button', class: 'btn' + (b.primary ? ' btn-primary' : '') + (b.danger ? ' btn-danger' : ''), text: b.label });
    btn.addEventListener('click', async () => {
      if (busy) return;
      if (!b.action) { ctl.close(); return; }
      busy = true;
      ctl.fail('');
      try {
        const keep = await b.action(ctl);
        if (keep !== false) ctl.close();
      } catch (err) {
        ctl.fail(err && err.message ? err.message : 'Something went wrong.');
      } finally {
        busy = false;
      }
    });
    if (b.primary || b.danger) primary = primary || btn;
    foot.append(btn);
  }
  back.addEventListener('mousedown', (e) => { if (e.target === back) ctl.close(); });
  box.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && primary && !/^(TEXTAREA|BUTTON|A)$/.test(e.target.tagName)) {
      e.preventDefault();
      primary.click();
    }
  });
  document.body.append(back);
  openModals.push(ctl);
  const first = box.querySelector('input:not([type=hidden]), select, textarea') || primary || box.querySelector('button');
  if (first) first.focus();
  return ctl;
}

// The in-page replacement for confirm(): resolves true when the owner agrees.
export function askConfirm(title, text, okLabel, danger) {
  return new Promise((resolve) => {
    let answer = false;
    modal(title, h('p', { text }), [
      { label: 'Cancel' },
      { label: okLabel || 'OK', primary: !danger, danger: !!danger, action: () => { answer = true; } },
    ], { onClose: () => resolve(answer) });
  });
}

// ---------------------------------------------------------------- notes

export function note(text, kind) {
  return h('p', { class: 'note' + (kind ? ' note-' + kind : ''), text });
}

// What a part of the page shows when its data cannot be had: calm when the route is simply not built yet.
export function problemNote(err, what) {
  if (err && err.notReady) {
    const said = err.message && err.message !== 'This part is not ready yet.' ? ' (' + err.message + ')' : '';
    return h('p', { class: 'note note-wait', data: { notready: '1' }, text: (what || 'This part') + ' is not ready yet. If it stays like this, close the app and open it again. The reason is written in server.log in the data folder.' + said });
  }
  return h('p', { class: 'note note-error', role: 'alert', text: err && err.message ? err.message : 'Something went wrong.' });
}

// Load something into a box: a quiet loading line, then the content or a note.
export async function loadInto(box, promise, render, what) {
  if (!box.firstChild) box.append(h('p', { class: 'note note-wait', text: 'Loading...' }));
  try {
    const data = await promise;
    fill(box, render(data));
    return data;
  } catch (err) {
    fill(box, problemNote(err, what));
    return null;
  }
}

// ---------------------------------------------------------------- pictures

// A card picture from /img/..., or a drawn placeholder when it is not on disk (or there is no picture id).
// photo: an item's "picture": the path of the owner's own photo of the card (/photo/...), or of the kept
// photo of the exact printing (/img/tcg/...). It is shown instead of the artwork; when it is not on disk
// any more, the artwork shows.
export function cardPic(imageId, name, size, photo) {
  const box = h('span', { class: 'cardpic cardpic-' + (size || 'small') });
  const printing = !!photo && /^\/img\/tcg\/\d{1,12}\.jpg$/.test(String(photo));
  if (printing || (photo && /^\/photo\/[A-Za-z0-9._-]+$/.test(String(photo)))) {
    const mine = h('img', { alt: (printing ? 'Photo of this printing of ' : 'Your photo of ') + (name || 'the card'), loading: 'lazy', src: photo });
    mine.addEventListener('error', () => {
      const other = cardPic(imageId, name, size);
      box.replaceWith(other);
      other.dispatchEvent(new CustomEvent('picture-gone', { bubbles: true }));
    }, { once: true });
    box.classList.add(printing ? 'cardpic-tcg' : 'cardpic-own');
    box.append(mine);
    return box;
  }
  const drawn = () => {
    clear(box);
    box.classList.add('cardpic-drawn');
    box.append(h('span', { class: 'cardpic-name', text: name || 'Card' }), h('span', { class: 'cardpic-art' }), h('span', { class: 'cardpic-lines' }));
  };
  if (imageId == null || !/^\d+$/.test(String(imageId))) {
    drawn();
    return box;
  }
  const img = h('img', { alt: name || 'Card picture', loading: 'lazy', src: '/img/small/' + imageId + '.jpg' });
  img.addEventListener('error', drawn, { once: true });
  box.append(img);
  return box;
}

export function field(label, control, hint) {
  return h('label', { class: 'field' }, h('span', { class: 'field-label', text: label }), control, hint ? h('span', { class: 'field-hint', text: hint }) : null);
}

export function options(select, items, value) {
  clear(select);
  for (const it of items) {
    const v = Array.isArray(it) ? it[0] : it;
    const label = Array.isArray(it) ? it[1] : it;
    select.append(h('option', { value: v, text: label }));
  }
  if (value !== undefined && value !== null) select.value = String(value);
  return select;
}
