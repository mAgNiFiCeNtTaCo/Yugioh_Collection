// The whole change log, newest first, a page at a time, with Undo per line.
// It sits on the Backups and Settings tab. Uses the same /api/changes route as the card page.
import { h, fill, listOf, count } from './dom.js';
import { get, post } from './api.js';
import { toast, showError, note, problemNote, changed, localTime } from './ui.js';

const PAGE_SIZE = 50;
const el = {};
let page = 1;
let seq = 0;

function line(c) {
  const undo = c.can_undo ? h('button', { type: 'button', class: 'btn btn-small', data: { undo: c.change_id }, text: 'Undo', onclick: async (e) => {
    e.target.disabled = true;
    try {
      await post('/api/undo', { change_id: c.change_id });
      toast('Undone.');
      changed();
      load();
    } catch (err) {
      e.target.disabled = false;
      showError(err);
    }
  } }) : null;
  return h('li', { class: 'list-line history-line' + (c.undone ? ' muted' : '') },
    h('span', null, h('span', { class: 'when', text: localTime(c.at) }), ' ', c.summary || 'A change to a card', c.undone ? ' (undone)' : ''),
    undo);
}

export async function load() {
  const mine = ++seq;
  if (!el.list.firstChild) fill(el.list, note('Loading the history...', 'wait'));
  try {
    const data = await get('/api/changes', { page, page_size: PAGE_SIZE });
    if (mine !== seq) return;
    const rows = listOf(data, 'changes');
    const total = Number(data && data.total) || rows.length;
    const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
    if (page > pages) { page = pages; load(); return; }
    fill(el.list, rows.length ? h('ul', { class: 'plain-list history' }, rows.map(line)) : note('Nothing has been changed yet.', 'wait'));
    el.prev.disabled = page <= 1;
    el.next.disabled = page >= pages;
    el.pos.textContent = 'Page ' + page + ' of ' + pages + ' · ' + count(total, 'change');
    el.pager.hidden = pages <= 1;
  } catch (err) {
    if (mine === seq) { fill(el.list, problemNote(err, 'The history')); el.pager.hidden = true; }
  }
}

export function buildHistory() {
  el.list = h('div', { id: 'history-list' });
  el.prev = h('button', { type: 'button', class: 'btn btn-small', id: 'history-prev', text: 'Newer', onclick: () => { if (page > 1) { page--; load(); } } });
  el.next = h('button', { type: 'button', class: 'btn btn-small', id: 'history-next', text: 'Older', onclick: () => { page++; load(); } });
  el.pos = h('span', { class: 'muted', id: 'history-pos' });
  el.pager = h('div', { class: 'pager', hidden: true }, el.prev, el.pos, el.next);
  return h('section', { class: 'panel', id: 'history-panel' }, h('h3', { text: 'History: every change' }),
    h('p', { class: 'field-hint', text: 'Every card added, edited, sold, moved, merged, deleted or imported, newest first, with the time on this PC. Undo puts that one change back; an import is undone as a whole.' }),
    el.list, el.pager);
}

export function showHistory() {
  page = 1;
  load();
}
