// Screen 6: export files, CSV import with a dry-run preview, .ydk deck import.
import { h, fill, listOf, count, own } from './dom.js';
import { qs, get, postRaw } from './api.js';
import { toast, note, problemNote, options, field, changed, showError } from './ui.js';
import { listOptions, loadLists } from './state.js';

const el = {};
let built = false;

const EXPORTS = [
  ['full', 'Everything', 'Every card with all its details, value and costs. This file can be imported back.'],
  ['insurance', 'Insurance list', 'Name, set code, rarity, condition, quantity, value each and total, with the date of the price. Cards with no value are left out, and the page says how many.'],
  ['tcgplayer', 'TCGplayer helper', 'A helper for listing on TCGplayer: one row per card with its TCGplayer product number and a suggested price. Check it against a real TCGplayer seller export before uploading.'],
  ['whatnot', 'Whatnot listing sheet', 'Titles, quantities and suggested start prices. Check the columns before a bulk upload.'],
  ['store', 'Store stock', 'The stock file for your store, in the fixed column layout its import needs, for the list you pick.'],
  ['ledger', 'Tax ledger: purchases', 'Your purchases in the tax tracker format. A purchase with no date entered has an empty date, and its note says so.'],
  ['sold', 'Tax ledger: sold cards', 'Date, place it was sold, card, quantity, sold for, fees, cost and profit.'],
];

const STATUS_WORDS = { ok: 'OK', error: 'Problem', duplicate: 'Already in the collection', unknown_card: 'Card not in the data',
  ready: 'Will be added', not_added: 'Not added', already_there: 'Already on this list', skipped: 'Left out', added: 'Added',
  manual: 'Added as a temporary entry', needs_pick: 'Pick a printing' };

// A status the page has no words for is never shown as its raw code.
function statusWord(s) {
  return own(STATUS_WORDS, s) ? STATUS_WORDS[s] : (s ? 'See the message' : '');
}

// What an export left out, in plain words: "40 rows are in the file. 3 rows (5 cards) are left out: ..."
function exportReport(info) {
  const skipped = listOf(info, 'skipped');
  const notes = listOf(info, 'notes');
  const out = [];
  if (!skipped.length) {
    out.push(h('p', { class: 'note note-ok', text: count(info.rows, 'row') + ' in the file. No card was left out.' }));
  } else {
    const reasons = new Map();
    let cards = 0;
    for (const sk of skipped) {
      reasons.set(sk.reason, (reasons.get(sk.reason) || 0) + 1);
      cards += Number(sk.quantity) || 0;
    }
    out.push(h('p', { class: 'note note-error', text: count(info.rows, 'row') + ' in the file. ' + count(skipped.length, 'row') + ' of your collection (' + count(cards, 'card') + ') ' + (skipped.length === 1 ? 'is' : 'are') + ' left out:' }),
      h('ul', { class: 'field-hint' }, Array.from(reasons, ([reason, n]) => h('li', { text: n + ' × ' + reason }))),
      h('details', null, h('summary', { text: 'Which cards were left out' }),
        h('ul', { class: 'field-hint' }, skipped.slice(0, 200).map((sk) => h('li', { text: [sk.name, sk.set_code].filter(Boolean).join(' · ') + ': ' + sk.reason })),
          skipped.length > 200 ? h('li', { text: 'and ' + (skipped.length - 200) + ' more' }) : null)));
  }
  const extra = skipped.length ? notes.slice(1) : notes;     // the first note repeats the count above
  if (extra.length) out.push(h('ul', { class: 'field-hint' }, extra.map((t) => h('li', { text: t }))));
  return out;
}

function buildExports() {
  el.exList = options(h('select', { id: 'export-list', 'aria-label': 'Which list to export' }), listOptions('Whole collection'), '');
  el.exStatus = options(h('select', { id: 'export-status', 'aria-label': 'Which cards to export' }), [['owned', 'Cards you own'], ['sold', 'Sold cards'], ['deleted', 'Deleted cards']], 'owned');
  const links = h('div', { class: 'export-grid' }, EXPORTS.map(([format, label, words]) => {
    const a = h('a', { class: 'btn export-btn', data: { format }, download: '', href: '/api/export.csv?format=' + format, text: label });
    // First ask what the file will hold and say so on the page, then let the download go.
    a.addEventListener('click', async (e) => {
      const params = { format, list_id: el.exList.value, status: el.exStatus.value };
      a.href = '/api/export.csv' + qs(params);
      if (a.dataset.checked === '1') { a.dataset.checked = ''; return; }
      e.preventDefault();
      try {
        const info = await get('/api/export.csv', Object.assign({ preview: 1 }, params));
        fill(el.exReport, h('h4', { text: label + ': what is in the file' }), exportReport(info || {}));
      } catch (err) {
        fill(el.exReport, problemNote(err, 'The export'));
        return;
      }
      a.dataset.checked = '1';
      a.click();
    });
    return h('div', { class: 'export-item' }, a, h('span', { class: 'field-hint', text: words }));
  }));
  el.exReport = h('div', { class: 'preview', id: 'export-report', role: 'status' });
  return h('section', { class: 'panel' }, h('h3', { text: 'Export' }),
    h('div', { class: 'toolbar' }, el.exList, el.exStatus), links, el.exReport,
    h('p', { class: 'field-hint', text: 'Files open in Excel. A card with no price data has an empty price cell, never 0. A value carries the date of its price, and an old price is marked.' }));
}

function notesList(data) {
  const notes = listOf(data, 'notes');
  return notes.length ? h('ul', { class: 'field-hint' }, notes.map((t) => h('li', { text: t }))) : null;
}

function countsLine(rows, counts) {
  const parts = [];
  for (const k of ['ok', 'ready', 'duplicate', 'already_there', 'unknown_card', 'not_added', 'error']) {
    if (own(counts, k) && counts[k]) parts.push(statusWord(k) + ': ' + counts[k]);
  }
  return h('p', { class: 'preview-counts', text: count(rows.length, 'row') + (parts.length ? ' · ' + parts.join(' · ') : '') });
}

// ---------------------------------------------------------------- CSV

function csvTable(data) {
  const rows = listOf(data, 'rows');
  const counts = data && data.counts && typeof data.counts === 'object' ? data.counts : {};
  return [
    countsLine(rows, counts), notesList(data),
    rows.length ? h('div', { class: 'table-wrap tall' }, h('table', { class: 'table preview-table' },
      h('thead', null, h('tr', null, ['Line', 'Status', 'Message', 'What was read'].map((t) => h('th', { text: t })))),
      h('tbody', null, rows.map((r) => {
        const p = r.parsed && typeof r.parsed === 'object' ? r.parsed : {};
        const read = [p.name, p.set_code, p.rarity, p.edition, p.condition, p.quantity != null ? '×' + p.quantity : null].filter(Boolean).join(' · ');
        return h('tr', { class: 'st-' + String(r.status).replace(/[^a-z_]/g, '') },
          h('td', { class: 'num', text: r.line }), h('td', { text: statusWord(r.status) }), h('td', { text: r.message || '' }), h('td', { text: read }));
      })))) : note('The file has no rows.', 'wait'),
  ];
}

function willAdd(data) {
  const rows = listOf(data, 'rows');
  return rows.filter((r) => (own(r, 'will_add') ? r.will_add : r.status === 'ok')).length;
}

function buildCsv() {
  let text = null;
  const file = h('input', { type: 'file', id: 'csv-file', accept: '.csv,text/csv,text/plain' });
  const manual = h('input', { type: 'checkbox', id: 'csv-manual' });
  const again = h('input', { type: 'checkbox', id: 'csv-again' });
  const preview = h('div', { class: 'preview', id: 'csv-preview' });
  const go = h('button', { type: 'button', class: 'btn btn-primary', id: 'csv-go', text: 'Import', hidden: true });
  const params = (dry) => ({ dry_run: dry, manual_unknown: manual.checked ? 1 : '', add_duplicates: again.checked ? 1 : '' });

  async function dryRun() {
    go.hidden = true;
    if (text == null) return;
    fill(preview, note('Checking the file. Nothing is saved yet...', 'wait'));
    try {
      const data = await postRaw('/api/import/csv' + qs(params(1)), text, 'text/csv');
      const n = willAdd(data);
      fill(preview, h('p', { class: 'note note-wait', text: 'This is a preview. Nothing has been saved yet.' }), csvTable(data));
      go.hidden = n === 0;
      go.disabled = false;
      go.textContent = 'Import ' + count(n, 'row');
    } catch (err) {
      fill(preview, problemNote(err, 'CSV import'));
    }
  }

  file.addEventListener('change', async () => {
    const f = file.files[0];
    text = null;
    if (!f) { fill(preview); go.hidden = true; return; }
    if (f.size > 20 * 1024 * 1024) { fill(preview, note('That file is too big (over 20 MB).', 'error')); return; }
    text = await f.arrayBuffer();
    dryRun();
  });
  manual.addEventListener('change', dryRun);
  again.addEventListener('change', dryRun);
  go.addEventListener('click', async () => {
    if (text == null) return;
    go.disabled = true;
    try {
      const data = await postRaw('/api/import/csv' + qs(params(0)), text, 'text/csv');
      const done = data && data.added && data.added.rows != null ? data.added.rows : willAdd(data);
      fill(preview, h('p', { class: 'note note-ok', id: 'csv-done', text: (data && data.message) || 'Imported ' + count(done, 'row') + '. One Undo removes the whole import.' }), csvTable(data));
      toast('Imported ' + count(done, 'row') + '.', data && data.change_id != null ? { changeId: data.change_id } : {});
      go.hidden = true;
      file.value = '';
      text = null;
      changed();
    } catch (err) {
      showError(err);
      go.disabled = false;
    }
  });

  return h('section', { class: 'panel' }, h('h3', { text: 'Import a spreadsheet (CSV)' }),
    h('p', { class: 'field-hint', text: "Takes this app's own Everything export, or a loose sheet with headers such as name, set code, rarity, edition, condition, quantity, paid. You see a preview first; nothing is saved until you press Import." }),
    h('div', { class: 'form-row' }, field('File', file),
      h('div', { class: 'ticks' },
        h('label', { class: 'tick' }, manual, 'Add cards that are not in the data as temporary entries'),
        h('label', { class: 'tick' }, again, 'Add rows that are already in the collection anyway'))),
    preview, go);
}

// ---------------------------------------------------------------- deck file

// A deck file only names cards. The owner picks, per card, the printing really held; no pick = not added.
function buildYdk() {
  let text = null;
  let picks = new Map();   // card_id -> printing_id
  const file = h('input', { type: 'file', id: 'ydk-file', accept: '.ydk,text/plain' });
  const name = h('input', { type: 'text', id: 'ydk-name', maxlength: '40', placeholder: 'Deck', value: 'Deck' });
  const again = h('input', { type: 'checkbox', id: 'ydk-again' });
  const preview = h('div', { class: 'preview', id: 'ydk-preview' });
  const go = h('button', { type: 'button', class: 'btn btn-primary', id: 'ydk-go', text: 'Add the picked cards', hidden: true });
  const params = (dry) => ({ dry_run: dry, list_name: name.value.trim() || 'Deck', picks: Array.from(picks, ([c, p]) => c + ':' + p).join(','),
    add_duplicates: again.checked ? 1 : '' });

  function table(data, done) {
    const cards = listOf(data, 'cards', 'rows');
    const counts = data && data.counts && typeof data.counts === 'object' ? data.counts : {};
    return [
      countsLine(cards, done ? counts : {}), done ? null : notesList(data),
      cards.length ? h('div', { class: 'table-wrap tall' }, h('table', { class: 'table preview-table' },
        h('thead', null, h('tr', null, ['Card', 'Copies', 'Which printing do you hold', 'Status'].map((t) => h('th', { text: t })))),
        h('tbody', null, cards.map((c) => {
          const printings = listOf(c, 'printings');
          let pick = null;
          if (!done && printings.length) {
            pick = options(h('select', { 'aria-label': 'Printing of ' + (c.name || 'this card'), data: { card: c.card_id } }),
              [['', 'Not added (no printing picked)']].concat(printings.map((p) => [String(p.printing_id), p.set_code + ' · ' + p.rarity + (p.set_name ? ' · ' + p.set_name : '')])),
              picks.has(String(c.card_id)) ? picks.get(String(c.card_id)) : '');
            pick.addEventListener('change', () => {
              if (pick.value) picks.set(String(c.card_id), pick.value); else picks.delete(String(c.card_id));
              go.textContent = 'Add the picked cards (' + picks.size + ')';
              go.disabled = picks.size === 0;
            });
          }
          const where = [c.main ? c.main + ' main' : null, c.extra ? c.extra + ' extra' : null, c.side ? c.side + ' side' : null].filter(Boolean).join(', ');
          return h('tr', { class: 'st-' + String(c.status).replace(/[^a-z_]/g, '') },
            h('td', { text: c.name || 'Card number ' + c.card_id }),
            h('td', { class: 'num', text: (c.count != null ? '×' + c.count : '') + (where ? ' (' + where + ')' : '') }),
            h('td', null, pick || (c.picked ? 'Picked' : '')),
            h('td', { text: c.message || statusWord(c.status) }));
        })))) : note('The deck file names no cards.', 'wait'),
    ];
  }

  async function dryRun() {
    go.hidden = true;
    if (text == null) return;
    fill(preview, note('Reading the deck. Nothing is saved yet...', 'wait'));
    try {
      const data = await postRaw('/api/import/ydk' + qs({ dry_run: 1, list_name: name.value.trim() || 'Deck' }), text, 'text/plain');
      picks = new Map();
      fill(preview, h('p', { class: 'note note-wait', text: 'This is a preview. Nothing has been saved yet.' }), table(data, false));
      go.hidden = !listOf(data, 'cards', 'rows').some((c) => listOf(c, 'printings').length);
      go.disabled = true;
      go.textContent = 'Add the picked cards (0)';
    } catch (err) {
      fill(preview, problemNote(err, 'Deck import'));
    }
  }

  file.addEventListener('change', async () => {
    const f = file.files[0];
    text = null;
    if (!f) { fill(preview); go.hidden = true; return; }
    if (f.size > 1024 * 1024) { fill(preview, note('That file is too big to be a deck file.', 'error')); return; }
    text = await f.arrayBuffer();
    dryRun();
  });
  go.addEventListener('click', async () => {
    if (text == null || !picks.size) return;
    go.disabled = true;
    try {
      const data = await postRaw('/api/import/ydk' + qs(params(0)), text, 'text/plain');
      const done = data && data.added && data.added.rows != null ? data.added.rows : picks.size;
      fill(preview, h('p', { class: 'note note-ok', id: 'ydk-done', text: (data && data.message) || 'Added ' + count(done, 'card') + ' to the list ' + (data && data.list_name ? data.list_name : name.value) + '.' }), table(data, true));
      toast('Added ' + count(done, 'card') + ' from the deck.', data && data.change_id != null ? { changeId: data.change_id } : {});
      go.hidden = true;
      file.value = '';
      text = null;
      await loadLists();
      changed();
    } catch (err) {
      showError(err);
      go.disabled = false;
    }
  });

  return h('section', { class: 'panel' }, h('h3', { text: 'Import a deck (.ydk)' }),
    h('p', { class: 'field-hint', text: 'A deck file only names the cards, not the set, rarity or edition. Pick the printing you really hold for each card you want added to the deck list; cards with no pick are not added.' }),
    h('div', { class: 'form-row' }, field('File', file), field('Name of the deck list', name),
      h('div', { class: 'ticks' }, h('label', { class: 'tick' }, again, 'Add cards that are already on this list anyway'))), preview, go);
}

function build(root) {
  fill(root, buildExports(), buildCsv(), buildYdk());
  built = true;
}

export async function show(root) {
  if (!built) build(root);
  await loadLists();
  options(el.exList, listOptions('Whole collection'), el.exList.value);
}
