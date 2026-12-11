// Screen 7: backups, price sources, card data sync, settings, own sales, PriceCharting key, phone set-up,
// where alerts are sent (PC pop-up, iPhone, Discord).
import { h, fill, listOf, count, day, own, price } from './dom.js';
import { get, post, put, del, postRaw, qs, api } from './api.js';
import { toast, showError, note, problemNote, loadInto, options, field, askConfirm, changed, localTime } from './ui.js';
import { buildHistory, showHistory } from './history.js';
import { store, setting, loadSettings, loadLists, listOptions, LANGUAGES, CONDITIONS } from './state.js';
import { openSetup } from './setup.js';

const el = {};
let built = false;
const watching = new Map();   // job_id -> timer

function when(t) {
  return localTime(t, 'never');
}

// What a background job is called on the page (never its internal name) and what its state means.
const JOB_NAMES = { refresh: 'Price refresh', catalog: 'Card data download', scanner: 'Card scanner download', index: 'Scanner picture index' };
const JOB_STATES = { queued: 'Waiting to start', running: 'Working...', done: 'Finished', failed: 'Stopped' };

function jobName(j) {
  return own(JOB_NAMES, j.name) ? JOB_NAMES[j.name] : 'Background job';
}

// A progress line for one background job. It only updates its own bar and words, so nothing else moves.
function watchJob(box, jobId, onDone) {
  if (watching.has(jobId)) return;
  const bar = h('progress', { max: '1', value: '0' });
  const words = h('span', { class: 'job-words', text: 'Starting...' });
  const line = h('div', { class: 'job', data: { job: jobId } }, bar, words);
  box.append(line);
  let misses = 0;
  const tick = async () => {
    try {
      const j = await get('/api/jobs/' + encodeURIComponent(jobId));
      misses = 0;
      bar.value = Math.max(0, Math.min(1, Number(j.progress) || 0));
      words.textContent = jobName(j) + ': ' + (j.message || (own(JOB_STATES, j.state) ? JOB_STATES[j.state] : 'Working...'));
      if (j.state === 'done' || j.state === 'failed') {
        watching.delete(jobId);
        line.classList.add(j.state === 'done' ? 'job-done' : 'job-failed');
        if (j.state === 'done') bar.value = 1;
        words.textContent = jobName(j) + ': ' + (j.state === 'done' ? 'Finished. ' : 'Stopped: ') + (j.message || '');
        if (onDone) onDone(j);
        return;
      }
    } catch (err) {
      if (++misses >= 5) { watching.delete(jobId); words.textContent = 'Lost track of this job: ' + err.message; return; }
    }
    watching.set(jobId, setTimeout(tick, 1000));
  };
  watching.set(jobId, setTimeout(tick, 300));
}

// ---------------------------------------------------------------- card data + prices

async function loadStatus() {
  await loadInto(el.status, get('/api/status'), (s) => {
    const empty = !Number(s.cards);
    const scanner = { ready: 'ready', loading: 'starting up', off: 'off (scanning by photo is not available; search by hand still works)' };
    el.version.textContent = 'Yu-Gi-Oh! Collection ' + String(s.version || '');
    return [
      empty ? h('p', { class: 'note note-wait', id: 'first-run', text: 'The card data has not been downloaded yet. Press Download card data: it takes a few minutes the first time and you can keep using the app meanwhile.' }) : null,
      h('dl', { class: 'facts facts-wide' },
        h('dt', { text: 'Cards known' }), h('dd', { text: (Number(s.cards) || 0).toLocaleString('en-US') }),
        h('dt', { text: 'Printings known' }), h('dd', { text: (Number(s.printings) || 0).toLocaleString('en-US') }),
        h('dt', { text: 'Pictures on this PC' }), h('dd', { text: (Number(s.pictures) || 0).toLocaleString('en-US') }),
        h('dt', { text: 'Scanner' }), h('dd', { text: own(scanner, s.scanner) ? scanner[s.scanner] : String(s.scanner || 'not known') }),
        h('dt', { text: 'Data folder' }), h('dd', { class: s.data_dir_ok === false ? 'warn' : '', text: s.data_dir_ok === false ? 'There is a problem with the data folder' : 'OK' }),
        h('dt', { text: 'App version' }), h('dd', { text: String(s.version || '') })),
    ];
  }, 'The app status');
}

async function loadSources() {
  await loadInto(el.sources, get('/api/prices/status'), (data) => {
    const rows = listOf(data, 'sources');
    if (!rows.length) return note('No price source has run yet.', 'wait');
    return h('div', { class: 'table-wrap' }, h('table', { class: 'table' },
      h('thead', null, h('tr', null, ['Source', 'State', 'Last good run', 'Last try'].map((t) => h('th', { text: t })))),
      h('tbody', null, rows.map((r) => h('tr', { class: r.stale ? 'stale' : '' },
        h('td', { text: r.name || r.source || '' }),
        h('td', null, r.stale ? h('span', { class: 'badge badge-stale', text: 'Stale' }) : null, ' ', r.text || r.sentence || r.message || (r.last_error ? 'Last problem: ' + r.last_error : 'OK')),
        h('td', { text: when(r.last_ok) }),
        h('td', { text: when(r.last_try) }))))));
  }, 'The price sources status');
}

async function startJob(path, body, button, after) {
  button.disabled = true;
  try {
    const r = await post(path, body);
    if (r && r.job_id != null) watchJob(el.jobs, r.job_id, () => { button.disabled = false; after(); changed(); });
    else { button.disabled = false; after(); }
  } catch (err) {
    button.disabled = false;
    showError(err);
  }
}

async function resumeJobs() {
  try {
    for (const j of listOf(await get('/api/jobs'), 'jobs')) {
      if (j.state === 'queued' || j.state === 'running') watchJob(el.jobs, j.job_id, () => { loadStatus(); loadSources(); });
    }
  } catch (e) { /* no jobs route yet */ }
}

// ---------------------------------------------------------------- backups

const BACKUP_KINDS = { auto: 'Daily', manual: 'Made by you', 'before-import': 'Before an import', 'before-restore': 'Before a restore' };

// The second backup folder: said in the list and under the folder box when it is missing right now.
function folderProblem(folder) {
  return folder && folder.ok === false && folder.message ? folder.message : '';
}

async function loadBackups() {
  await loadInto(el.backups, get('/api/backups'), (data) => {
    const rows = listOf(data, 'backups');
    const problem = folderProblem(data && data.folder);
    const warn = problem ? h('p', { class: 'note note-error', id: 'backup-folder-warning', role: 'alert', text: problem }) : null;
    const kept = data && data.kept ? h('p', { class: 'field-hint', id: 'backup-kept', text: data.kept }) : null;
    if (!rows.length) return [warn, note('No backups yet. Press Back up now.', 'wait'), kept];
    return [warn, h('ul', { class: 'plain-list backups' }, rows.map((b) => {
      const name = typeof b === 'string' ? b : b.name;
      const size = b && b.size != null ? ' · ' + (b.size / 1048576).toFixed(1) + ' MB' : '';
      const kind = b && own(BACKUP_KINDS, b.reason) ? BACKUP_KINDS[b.reason] + ' · ' : '';
      const where = b && b.where === 'folder' ? ' · only in the second folder' : '';
      return h('li', { class: 'list-line' }, h('span', { text: name }), h('span', { class: 'muted', text: kind + (b && b.created_at ? when(b.created_at) : '') + size + where }),
        h('button', { type: 'button', class: 'btn btn-small', data: { restore: name }, text: 'Restore', disabled: b && b.can_restore === false, title: b && b.can_restore === false ? 'This backup was made by a newer version of the app' : null, onclick: async () => {
          if (!(await askConfirm('Restore this backup?', 'The collection goes back to how it was in ' + name + '. A safety backup of how it is now is taken first. Pictures and the scanner index are not part of a backup.', 'Restore', true))) return;
          try {
            const r = await post('/api/backups/restore', { name });
            toast((r && (r.message || r.text)) || 'Restored ' + name + '.');
            changed();
            loadBackups();
          } catch (err) { showError(err); }
        } }));
    })), kept];
  }, 'The list of backups');
}

// Under the folder box: is the saved second folder there right now?
async function loadFolderState() {
  try {
    const s = await get('/api/backups/settings');
    const dir = (s && s.backup_dir) || '';
    if (!dir) { fill(el.folderState, h('span', { class: 'field-hint', text: 'No second folder is set: backups are only in the app\'s own folder on this PC.' })); return s; }
    if (s.backup_dir_ok === false) fill(el.folderState, h('span', { class: 'warn', id: 'backup-dir-missing', text: s.backup_dir_message || 'The second backup folder is not there right now.' }));
    else fill(el.folderState, h('span', { class: 'field-hint', text: 'The second folder is there. Every backup is also copied to ' + dir + '.' }));
    return s;
  } catch (err) {
    fill(el.folderState);
    return null;
  }
}

function buildBackups() {
  el.backups = h('div', { id: 'backups-list' });
  el.backupDir = h('input', { type: 'text', id: 'backup-dir', placeholder: 'For example E:\\Backups\\Yugioh', spellcheck: 'false', autocomplete: 'off' });
  const now = h('button', { type: 'button', class: 'btn btn-primary', id: 'backup-now', text: 'Back up now', onclick: async () => {
    now.disabled = true;
    try {
      const r = await post('/api/backups', {});
      const said = (r && (r.message || r.text)) || 'Backup written' + (r && r.name ? ': ' + r.name : '') + '.';
      const warnings = listOf(r, 'warnings').filter((w) => typeof w === 'string' && w);
      // a missing second folder or a failed copy is an error the owner must see, not a footnote
      if (warnings.length) toast(said.includes(warnings[0]) ? said : said + ' ' + warnings.join(' '), { error: true });
      else toast(said);
      loadBackups();
      loadFolderState();
    } catch (err) { showError(err); } finally { now.disabled = false; }
  } });
  const saveDir = h('button', { type: 'button', class: 'btn', id: 'backup-dir-save', text: 'Save folder', onclick: async () => {
    const dir = el.backupDir.value.trim();
    try {
      await put('/api/settings', { backup_dir: dir });
      await loadSettings();
      const s = await loadFolderState();
      if (!dir) toast('Second backup folder removed. Backups are kept in the app\'s own folder only.');
      else if (s && s.backup_dir_ok === false) toast('Saved, but that folder is not there right now, so no copy can be written to it. ' + (s.backup_dir_message || '') + ' Make the folder (or plug the drive in) and press Back up now to check.', { error: true });
      else toast('Backup folder saved. The folder is there; backups are also written to it.');
      loadBackups();
    } catch (err) { showError(err); }
  } });
  el.folderState = h('p', { id: 'backup-dir-state' });
  return h('section', { class: 'panel' }, h('h3', { text: 'Backups' }),
    h('p', { class: 'field-hint', text: 'A backup holds your collection and your scan photos. It does not hold card pictures (they can be downloaded again) or saved keys.' }),
    now, el.backups,
    h('div', { class: 'form-row' }, field('Second backup folder (another drive is best)', el.backupDir), saveDir),
    el.folderState);
}

// ---------------------------------------------------------------- settings form

function buildSettingsForm() {
  const box = h('div', { id: 'settings-form-box' });
  const draw = () => {
    if (!store.settingsReady) { fill(box, note('Settings are not ready yet. If it stays like this, close the app and open it again. The reason is written in server.log in the data folder.', 'wait')); return; }
    const lang = options(h('select', { name: 'default_language' }), LANGUAGES, setting('default_language', 'EN'));
    const cond = options(h('select', { name: 'default_condition' }), CONDITIONS, setting('default_condition', 'NM'));
    const list = options(h('select', { name: 'default_list_id' }), listOptions('No list'), setting('default_list_id', '') == null ? '' : String(setting('default_list_id', '')));
    const size = h('input', { type: 'number', name: 'page_size', min: '10', max: '200', step: '10', value: setting('page_size', 60) });
    const keep = h('input', { type: 'number', name: 'backup_keep', min: '1', max: '365', step: '1', value: setting('backup_keep', 14) });
    const hours = h('input', { type: 'number', name: 'price_refresh_hours', min: '1', max: '168', step: '1', value: setting('price_refresh_hours', 24), title: 'Card list, banlist, exchange rates and prices. New TCGplayer prices are also looked for every hour by themselves.' });
    const photos = h('input', { type: 'checkbox', name: 'keep_scan_photos', checked: !!setting('keep_scan_photos', true) });
    // An app that was started before this switch existed does not know it: then it is neither shown nor
    // sent, so the other settings can still be saved until the app is started again.
    const knowsTcg = own(store.settings, 'tcg_photos');
    const tcgPhotos = h('input', { type: 'checkbox', name: 'tcg_photos', checked: !!setting('tcg_photos', true) });
    const tcgNote = h('p', { class: 'field-hint', id: 'tcg-photos-note', hidden: true });
    const knowsArt = own(store.settings, 'card_art_background');
    const artBack = h('input', { type: 'checkbox', name: 'card_art_background', checked: !!setting('card_art_background', true) });
    // how many photos are kept, or why the app stopped asking for them today
    const tcgStatus = () => knowsTcg && get('/api/printing-photos/status').then((st) => {
      if (!st || !st.sentence) return;
      tcgNote.textContent = st.sentence;
      tcgNote.classList.toggle('warn', !!st.stopped);
      tcgNote.hidden = false;
    }).catch(() => {});
    tcgStatus();
    const factors = setting('condition_factors', {}) || {};
    const fDefaults = { NM: 1, LP: 0.85, MP: 0.7, HP: 0.5, DMG: 0.35 };
    const fInputs = {};
    const fRow = h('div', { class: 'form-row' }, ['NM', 'LP', 'MP', 'HP', 'DMG'].map((c) => {
      const v = own(factors, c) ? Number(factors[c]) : fDefaults[c];
      fInputs[c] = h('input', { type: 'number', name: 'factor_' + c, min: '1', max: '100', step: '1', value: Math.round(v * 100) });
      return field(c + ' (% of Near Mint)', fInputs[c]);
    }));
    const error = h('p', { class: 'form-error', role: 'alert', hidden: true });
    const form = h('form', { id: 'settings-form', novalidate: true },
      h('h4', { text: 'When adding a card, start with' }),
      h('div', { class: 'form-row' }, field('Language', lang), field('Condition', cond), field('List', list)),
      h('h4', { text: 'App' }),
      h('div', { class: 'form-row' }, field('Cards per page', size), field('Backups to keep', keep), field('Full refresh every (hours)', hours)),
      h('label', { class: 'tick' }, photos, 'Keep the scan photo with each card'),
      knowsTcg ? [h('label', { class: 'tick' }, tcgPhotos, "Show TCGplayer's photo of the exact printing"),
        h('p', { class: 'field-hint', id: 'tcg-photos-about', text: "The photo comes from TCGplayer's picture server, one card at a time, only for cards you own or are looking at. It is kept on this PC only." }),
        tcgNote] : null,
      knowsArt ? [h('label', { class: 'tick' }, artBack, 'Card art in the background'),
        h('p', { class: 'field-hint', id: 'card-art-about', text: 'Darkened card art behind the top of the card page, the Value and Collection totals, the Review match and the empty screens. It uses the pictures already on this PC.' })] : null,
      h('h4', { text: 'Condition factors' }),
      h('p', { class: 'field-hint', text: "The app's own assumption: most price sources are for Near Mint, so a played card is valued at this share of the Near Mint price. Change them if your sales say otherwise." }),
      fRow, error,
      h('button', { type: 'submit', class: 'btn btn-primary', text: 'Save settings' }));
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      error.hidden = true;
      const cf = {};
      for (const c of Object.keys(fInputs)) {
        const n = Number(fInputs[c].value);
        if (!Number.isFinite(n) || n < 1 || n > 100) { error.textContent = 'Each condition factor must be between 1 and 100 percent.'; error.hidden = false; return; }
        cf[c] = n / 100;
      }
      try {
        const body = { default_language: lang.value, default_condition: cond.value, default_list_id: list.value === '' ? null : Number(list.value),
          page_size: Number(size.value), backup_keep: Number(keep.value), price_refresh_hours: Number(hours.value), keep_scan_photos: photos.checked, condition_factors: cf };
        if (knowsTcg) body.tcg_photos = tcgPhotos.checked;
        if (knowsArt) body.card_art_background = artBack.checked;
        await put('/api/settings', body);
        await loadSettings();
        tcgStatus();
        toast('Settings saved.');
        changed();
      } catch (err) {
        error.textContent = err.message;
        error.hidden = false;
      }
    });
    fill(box, form);
  };
  el.drawSettings = draw;
  return h('section', { class: 'panel' }, h('h3', { text: 'Settings' }), box);
}

// ---------------------------------------------------------------- own sales and keys

function buildWhatnot() {
  const on = h('input', { type: 'checkbox', id: 'whatnot-on' });
  const find = h('button', { type: 'button', class: 'btn', id: 'whatnot-find', text: 'Find my sold cards' });
  const table = h('div', { id: 'whatnot-table' });
  el.whatnotOn = on;
  on.addEventListener('change', async () => {
    try { await put('/api/settings', { whatnot_sales_enabled: on.checked }); await loadSettings(); find.disabled = !on.checked; toast(on.checked ? 'Whatnot sales import is on.' : 'Whatnot sales import is off.'); }
    catch (err) { on.checked = !on.checked; showError(err); }
  });
  find.addEventListener('click', async () => {
    fill(table, note('Reading your sales. Nothing is saved yet...', 'wait'));
    try {
      const data = await api('POST', '/api/sources/whatnot-sales?dry_run=1', {});
      const rows = listOf(data, 'candidates', 'rows');
      if (!rows.length) { fill(table, note('No new single-card sales found.', 'wait')); return; }
      const ticks = [], picks = [];
      const label = (p) => [p.name, p.set_code, p.rarity].filter(Boolean).join(' · ');
      const body = rows.map((r) => {
        const sg = r.suggestion || r.suggested || null;
        const choices = listOf(r, 'choices');
        if (sg && !choices.some((c) => c.printing_id === sg.printing_id)) choices.unshift(sg);
        const pick = options(h('select', { 'aria-label': 'Which card was sold' }), [['', 'No card picked']].concat(choices.map((c) => [String(c.printing_id), label(c)])), sg ? String(sg.printing_id) : '');
        const tick = h('input', { type: 'checkbox', checked: !!sg, 'aria-label': 'Use this sale' });
        pick.addEventListener('change', () => { tick.checked = pick.value !== ''; });
        ticks.push(tick); picks.push(pick);
        return h('tr', null, h('td', null, tick), h('td', { text: r.title || '' }),
          h('td', { class: 'num', text: price(r.unit_price_cents != null ? r.unit_price_cents : r.unit_cents) }), h('td', { text: day(r.sold_on) }),
          h('td', null, choices.length ? pick : h('span', { class: 'muted', text: 'No card could be matched' })));
      });
      fill(table,
        h('p', { class: 'field-hint', text: 'Tick the sales where the card shown is right. Only ticked rows are saved as your own sold prices.' + (data && data.skipped ? ' Lots, bundles and playsets were left out.' : '') }),
        h('div', { class: 'table-wrap tall' }, h('table', { class: 'table' },
          h('thead', null, h('tr', null, ['Use', 'Sale title', 'Sold for', 'Date', 'Card'].map((t) => h('th', { text: t })))),
          h('tbody', null, body))),
        h('button', { type: 'button', class: 'btn btn-primary', id: 'whatnot-confirm', text: 'Save the ticked sales', onclick: async () => {
          const chosen = [];
          rows.forEach((r, i) => {
            if (!ticks[i].checked || picks[i].value === '') return;
            const row = { ext_key: r.ext_key, printing_id: Number(picks[i].value) };
            for (const k of ['edition', 'condition', 'language', 'grader', 'grade']) if (r[k] != null) row[k] = r[k];
            chosen.push(row);
          });
          if (!chosen.length) { toast('Tick at least one sale that has a card picked.', { error: true }); return; }
          try {
            const res = await post('/api/sources/whatnot-sales/confirm', { rows: chosen });
            const refused = listOf(res, 'refused');
            toast('Saved ' + count(res && res.added != null ? res.added : chosen.length, 'sale') + ' as your own sold prices.' + (refused.length ? ' ' + refused.length + ' could not be saved: ' + (refused[0].message || '') : ''));
            fill(table);
            changed();
          } catch (err) { showError(err); }
        } }));
    } catch (err) {
      fill(table, problemNote(err, 'Whatnot sales import'));
    }
  });

  let csvText = null;
  const file = h('input', { type: 'file', id: 'seller-file', accept: '.csv,text/csv' });
  const sPreview = h('div', { id: 'seller-preview' });
  const sGo = h('button', { type: 'button', class: 'btn btn-primary', text: 'Save these prices', hidden: true });
  file.addEventListener('change', async () => {
    sGo.hidden = true;
    const f = file.files[0];
    if (!f) return;
    csvText = await f.text();
    try {
      const d = await postRaw('/api/sources/seller-csv' + qs({ dry_run: 1 }), csvText, 'text/csv');
      const rows = listOf(d, 'rows');
      fill(sPreview, h('p', { class: 'note note-wait', text: 'Preview: ' + count(rows.length, 'row') + ' read. Nothing is saved yet.' + (d && d.message ? ' ' + d.message : '') }),
        listOf(d, 'unknown_headers').length ? note('Columns the app did not recognise: ' + listOf(d, 'unknown_headers').join(', '), 'wait') : null);
      sGo.hidden = rows.length === 0;
    } catch (err) { fill(sPreview, problemNote(err, 'Seller export import')); }
  });
  sGo.addEventListener('click', async () => {
    try { const d = await postRaw('/api/sources/seller-csv' + qs({ dry_run: 0 }), csvText, 'text/csv'); toast((d && d.message) || 'Seller prices saved.'); fill(sPreview); sGo.hidden = true; file.value = ''; changed(); }
    catch (err) { showError(err); }
  });

  return h('section', { class: 'panel' }, h('h3', { text: 'Your own sales as prices' }),
    h('label', { class: 'tick' }, on, 'Use my Whatnot sales (read from the Whatnot analytics app on this PC, never changed)'),
    find, table,
    h('h4', { text: 'TCGplayer seller pricing export' }),
    h('p', { class: 'field-hint', text: 'The CSV you export yourself from the TCGplayer Seller Portal. You see a preview first.' }),
    file, sPreview, sGo);
}

function buildKey() {
  const key = h('input', { type: 'password', id: 'pc-key', autocomplete: 'off', placeholder: 'Paste the key here', 'aria-label': 'PriceCharting key' });
  const save = h('button', { type: 'button', class: 'btn', id: 'pc-key-save', text: 'Save key', onclick: async () => {
    const v = key.value.trim();
    if (!v) { toast('Paste the key first.', { error: true }); return; }
    try { await post('/api/sources/pricecharting/key', { key: v }); key.value = ''; toast('Key saved. It is never shown again.'); loadSources(); } catch (err) { showError(err); }
  } });
  const remove = h('button', { type: 'button', class: 'btn btn-danger', id: 'pc-key-remove', text: 'Remove key', onclick: async () => {
    if (!(await askConfirm('Remove the PriceCharting key?', 'Every price that came from PriceCharting is deleted from this app, as their terms require. Cards that only had those prices will show no price data.', 'Remove key', true))) return;
    try { await del('/api/sources/pricecharting/key'); toast('Key removed and PriceCharting prices deleted.'); loadSources(); changed(); } catch (err) { showError(err); }
  } });
  return h('section', { class: 'panel' }, h('h3', { text: 'PriceCharting (paid, optional)' }),
    h('p', { class: 'field-hint', text: 'Only if you pay for a PriceCharting plan: it adds graded prices and prices built from sold listings. The key is stored on this PC and is never shown back here.' }),
    h('div', { class: 'joined' }, key, save), remove);
}

const PLACES = { pc: 'PC pop-up', phone: 'iPhone', discord: 'Discord', setup: 'Set-up' };

function resultWords(results) {
  const parts = Object.keys(results || {}).map((k) => (PLACES[k] || k) + ': ' + (results[k] === 'sent' ? 'sent' : results[k]));
  return parts.length ? parts.join(' · ') : 'Nothing is set up yet, so nothing was sent.';
}

function buildNotify() {
  el.notify = h('div', { id: 'notify-box' });
  return h('section', { class: 'panel', id: 'notify-panel' }, h('h3', { text: 'Alert notifications' }),
    h('p', { class: 'field-hint', text: 'When a price alert fires, the app tells you in the places below. Set the percent on the Value tab, under Alerts. Alerts are checked after each price refresh, while the app is running on this PC.' }),
    el.notify);
}

async function loadNotify() {
  await loadInto(el.notify, get('/api/notify'), (n) => {
    const pc = h('input', { type: 'checkbox', id: 'notify-pc' });
    pc.checked = !!n.pc;
    pc.addEventListener('change', async () => {
      try { await put('/api/settings', { notify_pc: pc.checked }); toast(pc.checked ? 'Pop-ups on this PC are on.' : 'Pop-ups on this PC are off.'); }
      catch (err) { pc.checked = !pc.checked; showError(err); }
    });
    const hook = h('input', { type: 'password', id: 'notify-discord', autocomplete: 'off', placeholder: 'Paste the webhook address here', 'aria-label': 'Discord webhook address' });
    const saveHook = h('button', { type: 'button', class: 'btn', id: 'notify-discord-save', text: 'Save', onclick: async () => {
      const v = hook.value.trim();
      if (!v) { toast('Paste the webhook address first.', { error: true }); return; }
      try { await put('/api/notify/discord', { url: v }); hook.value = ''; toast('Discord address saved. It is never shown again.'); loadNotify(); } catch (err) { showError(err); }
    } });
    const dropHook = n.discord ? h('button', { type: 'button', class: 'btn btn-small', id: 'notify-discord-remove', text: 'Stop Discord messages', onclick: async () => {
      try { await del('/api/notify/discord'); toast('Discord messages stopped.'); loadNotify(); } catch (err) { showError(err); }
    } }) : null;
    const dropPhones = n.phones ? h('button', { type: 'button', class: 'btn btn-small', id: 'notify-phones-remove', text: 'Stop phone notifications', onclick: async () => {
      if (!(await askConfirm('Stop phone notifications?', 'Every phone stops getting alerts. You can turn them on again on the phone.', 'Stop them'))) return;
      try { await del('/api/notify/phones'); toast('Phone notifications stopped.'); loadNotify(); } catch (err) { showError(err); }
    } }) : null;
    const test = h('button', { type: 'button', class: 'btn', id: 'notify-test', text: 'Send a test', onclick: async () => {
      test.disabled = true;
      try { const r = await post('/api/notify/test', {}); toast('Test: ' + resultWords(r.results)); loadNotify(); } catch (err) { showError(err); } finally { test.disabled = false; }
    } });
    const last = n.last ? 'Last alert sent ' + localTime(n.last.at) + ' (' + count(n.last.alerts, 'alert') + '): ' + resultWords(n.last.results) : '';
    return [
      h('label', { class: 'tick' }, pc, 'Pop-up on this PC'),
      h('h4', { text: 'iPhone' }),
      h('p', { class: 'field-hint', id: 'notify-phones', text: n.phones
        ? count(n.phones, 'phone') + ' signed up for notifications.'
        : 'No phone yet. On the iPhone, open the app from its home screen icon, then press Turn on notifications at the bottom of the Scan tab.' }),
      dropPhones,
      h('h4', { text: 'Discord' }),
      h('p', { class: 'field-hint', id: 'notify-discord-state', text: n.discord
        ? 'Alerts go to your Discord channel. The address is kept on this PC and never shown again.'
        : 'In Discord, open the channel\'s settings, then Integrations, Webhooks, New Webhook, Copy Webhook URL. Paste it here.' }),
      h('div', { class: 'joined' }, hook, saveHook), dropHook,
      h('div', { class: 'toolbar' }, test),
      last ? h('p', { class: 'field-hint', id: 'notify-last', text: last }) : null,
      n.running ? null : h('p', { class: 'note', id: 'notify-not-running', text: 'This copy of the app does not send notifications. Only the app opened from its shortcut does.' }),
    ];
  }, 'The notification set-up');
}

async function loadPhone() {
  await loadInto(el.phone, get('/api/phone/status'), (p) => {
    const on = !!(p.on || p.enabled || p.running);
    const address = p.address || p.url || p.https_url || '';
    const pinBox = h('p', { class: 'note note-ok', id: 'phone-pin', hidden: true });
    return [
      h('dl', { class: 'facts facts-wide' },
        h('dt', { text: 'Phone page' }), h('dd', { class: on ? 'pos' : 'muted', text: on ? 'On' : 'Off' }),
        h('dt', { text: 'Address to open on the iPhone' }), h('dd', { id: 'phone-address', text: address || 'Not set up yet (needs Tailscale)' }),
        h('dt', { text: 'PIN' }), h('dd', { class: p.pin_off ? 'warn' : '', text: p.pin_off ? 'Switched off (too many wrong tries)' : (p.has_pin || p.pin_set ? 'Set' : 'Not set yet') }),
        h('dt', { text: 'Wrong PIN tries since the last good sign-in' }), h('dd', { id: 'phone-wrong', text: String(Number(p.wrong_tries) || 0) })),
      p.lock_note ? h('p', { class: 'note note-error', id: 'phone-lock-note', text: p.lock_note }) : null,
      p.note ? h('p', { class: 'field-hint', text: p.note }) : null,
      p.setup_command ? h('p', { class: 'field-hint', text: 'Set-up command (run once in the project folder): ' + p.setup_command }) : null,
      h('button', { type: 'button', class: 'btn btn-small', id: 'phone-new-pin', text: 'New PIN', onclick: async () => {
        if (!(await askConfirm('Make a new PIN?', 'Every phone has to sign in again with the new PIN.', 'New PIN'))) return;
        try {
          const r = await post('/api/phone/pin/new', {});
          pinBox.textContent = 'New PIN: ' + r.pin + '. Type it on the iPhone. It is shown only this once.';
          pinBox.hidden = false;
          const gone = document.getElementById('phone-lock-note');
          if (gone) gone.remove();
          const wrong = document.getElementById('phone-wrong');
          if (wrong) wrong.textContent = '0';
        } catch (err) { showError(err); }
      } }),
      pinBox,
    ];
  }, 'The phone set-up');
}

// ---------------------------------------------------------------- build

function build(root) {
  el.status = h('div', { id: 'status-box' });
  el.sources = h('div', { id: 'sources-box' });
  el.jobs = h('div', { id: 'jobs-box', class: 'jobs' });
  el.phone = h('div', { id: 'phone-box' });
  const refresh = h('button', { type: 'button', class: 'btn btn-primary', id: 'refresh-prices', text: 'Refresh prices' });
  refresh.addEventListener('click', () => startJob('/api/prices/refresh', { scope: 'all' }, refresh, () => { loadSources(); }));
  const catalog = h('button', { type: 'button', class: 'btn', id: 'refresh-catalog', text: 'Download card data' });
  catalog.addEventListener('click', () => startJob('/api/catalog/refresh', {}, catalog, () => { loadStatus(); }));
  const setup = h('button', { type: 'button', class: 'btn', id: 'open-setup', text: 'Getting Started', title: 'The first-run steps: card list, pictures, card scanner, picture index', onclick: () => openSetup() });
  el.version = h('span', { id: 'app-version', text: 'Yu-Gi-Oh! Collection' });
  fill(root,
    h('div', { class: 'cols2' },
      h('section', { class: 'panel' }, h('h3', { text: 'Card data and prices' }), el.status,
        h('div', { class: 'toolbar' }, refresh, catalog, setup), el.jobs,
        h('h4', { text: 'Price sources' }), el.sources),
      buildBackups()),
    h('div', { class: 'cols2' }, buildSettingsForm(), h('div', null, buildWhatnot(), buildKey(),
      h('section', { class: 'panel' }, h('h3', { text: 'Phone scanning' }), el.phone), buildNotify())),
    buildHistory(),
    h('footer', { class: 'app-foot' }, h('span', { class: 'gs-mark', 'aria-hidden': 'true' }), el.version,
      h('button', { type: 'button', class: 'linklike', id: 'foot-setup', text: 'Getting Started', onclick: () => openSetup() })));
  built = true;
}

export async function show(root) {
  if (!built) build(root);
  loadStatus();
  loadSources();
  resumeJobs();
  loadBackups();
  loadFolderState();
  loadPhone();
  loadNotify();
  showHistory();
  await Promise.all([loadSettings(), loadLists()]);
  el.drawSettings();
  el.backupDir.value = setting('backup_dir', '') || '';
  el.whatnotOn.checked = !!setting('whatnot_sales_enabled', false);
  document.getElementById('whatnot-find').disabled = !el.whatnotOn.checked;
}
