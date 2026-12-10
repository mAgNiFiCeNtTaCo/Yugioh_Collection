// Getting Started: the first-run screen of a new data folder. Four steps, each a background job on the server
// (ygocol/getstarted.py); this screen only starts, skips and watches them. Where each step stands comes from the
// server, worked out from the data, so closing the app halfway is fine: the next start carries on.
import { h, fill, own } from './dom.js';
import { get, post } from './api.js';
import { modal, toast, showError, changed } from './ui.js';

const STEPS = {
  cards: {
    n: 1, title: 'Card list and prices',
    text: 'Every Yu-Gi-Oh! card, set and printing (from YGOPRODeck), and TCGplayer prices (from TCGCSV). Takes a few minutes.',
  },
  pictures: {
    n: 2, title: 'Card pictures',
    text: 'A picture of every card, about 3 GB. This takes 45 to 90 minutes. You can use the app meanwhile, and if you close it, the download carries on the next time it opens.',
  },
  scanner: {
    n: 3, title: 'Card scanner (you can skip this)',
    text: 'Reads cards from your photos. About 275 MB to download (1.1 GB once unpacked); 5 to 20 minutes on a normal connection. Without it, you add cards by searching for them.',
  },
  index: {
    n: 4, title: "The scanner's picture index",
    text: 'The scanner learns every card picture so it can recognise them. It needs steps 2 and 3 first, then takes about 10 to 40 minutes, depending on the PC. The first time, it also downloads its picture model (about 90 MB).',
  },
};
const STATES = {
  done: 'Done', running: 'Working', skipped: 'Skipped', blocked: 'Waiting', failed: 'Stopped',
  partly: 'Part done', todo: 'Not started', manual: 'Not in this copy',
};

let open = null;        // the dialog while it is showing
let timer = null;
let autoDone = false;   // the installer's "download the scanner too" was acted on in this page

function stepBox(id) {
  const info = STEPS[id];
  const bar = h('progress', { max: '1', value: '0', 'aria-label': info.title + ' progress' });
  const badge = h('span', { class: 'gs-badge' });
  const words = h('p', { class: 'gs-words' });
  const actions = h('div', { class: 'gs-actions' });
  const box = h('li', { class: 'gs-step', data: { step: id } },
    h('span', { class: 'gs-num', 'aria-hidden': 'true', text: String(info.n) }),
    h('div', { class: 'gs-main' },
      h('div', { class: 'gs-head' }, h('h3', { class: 'gs-title', text: info.title }), badge),
      h('p', { class: 'gs-text', text: info.text }),
      h('div', { class: 'gs-bar' }, bar), words),
    actions);
  return { box, bar, badge, words, actions, key: '' };
}

async function act(path, step, button) {
  if (button) button.disabled = true;
  try {
    await post(path, { step });
    await refresh();
  } catch (err) {
    showError(err);
    if (button) button.disabled = false;
  }
}

function drawStep(part, row) {
  const state = own(STATES, row.state) ? row.state : 'todo';
  part.box.className = 'gs-step gs-' + state;
  part.badge.textContent = STATES[state];
  part.bar.value = Math.max(0, Math.min(1, Number(row.progress) || 0));
  part.words.textContent = row.message || '';
  // the buttons are only rebuilt when what can be done changes, so a click is never lost mid-redraw
  const key = state + (row.can_start ? '1' : '0');
  if (key === part.key) return;
  part.key = key;
  const buttons = [];
  if (row.can_start && state !== 'running' && state !== 'done') {
    const label = state === 'partly' || state === 'failed' ? 'Continue' : state === 'skipped' ? 'Do it after all' : 'Start';
    const b = h('button', { type: 'button', class: 'btn btn-small btn-primary', text: label, data: { start: row.id } });
    b.addEventListener('click', () => act('/api/setup/start', row.id, b));
    buttons.push(b);
  }
  if (state !== 'done' && state !== 'skipped' && state !== 'manual') {
    const b = h('button', { type: 'button', class: 'btn btn-small', text: state === 'running' ? 'Stop and skip' : 'Skip', data: { skip: row.id } });
    b.addEventListener('click', () => act('/api/setup/skip', row.id, b));
    buttons.push(b);
  }
  fill(part.actions, buttons);
}

function draw(view, s) {
  const rows = Array.isArray(s.steps) ? s.steps : [];
  for (const row of rows) if (own(view.parts, row.id)) drawStep(view.parts[row.id], row);
  view.all.disabled = !!s.chain || !!s.finished;
  view.all.hidden = !!s.finished;
  view.all.textContent = s.chain ? 'Working through the steps...' : 'Download everything';
  view.done.hidden = !s.finished;
  view.where.textContent = s.portable
    ? 'Everything is kept in the "data" folder next to the app: ' + (s.data_dir || '')
    : 'Everything is kept on this PC, in ' + (s.data_dir || 'the app\'s data folder') + '.';
}

async function refresh() {
  if (!open) return null;
  const s = await get('/api/setup/status');
  if (open) draw(open, s);
  return s;
}

function tick() {
  timer = setTimeout(async () => {
    if (!open) return;
    try { await refresh(); } catch (e) { /* the next tick tries again */ }
    if (open) tick();
  }, 1000);
}

async function firstMoves(s) {
  // "Download everything" was running when the app closed: carry on by itself
  if (s.resume) {
    try { await post('/api/setup/all', {}); toast('Carrying on where Getting Started stopped.'); } catch (err) { showError(err); }
  }
  // the installer's tick box "Download the card scanner too": start it once, at the first start
  if (!autoDone && Array.isArray(s.auto_start) && s.auto_start.includes('scanner')) {
    autoDone = true;
    try { await post('/api/setup/start', { step: 'scanner' }); } catch (err) { showError(err); }
  }
}

// Open the screen. `s` is a status the caller already has (the first start), or nothing (Backups and Settings).
export async function openSetup(s) {
  if (open) return;
  let status = s;
  try {
    if (!status) status = await get('/api/setup/status');
  } catch (err) {
    showError(err);
    return;
  }
  const parts = {};
  for (const id of Object.keys(STEPS)) parts[id] = stepBox(id);
  const all = h('button', { type: 'button', class: 'btn btn-primary', id: 'gs-all', text: 'Download everything' });
  const later = h('button', { type: 'button', class: 'btn', id: 'gs-close', text: 'Close (it keeps working)' });
  const never = h('button', { type: 'button', class: 'linklike gs-never', id: 'gs-never', text: 'Don\'t open this by itself' });
  const done = h('div', { class: 'gs-finished', hidden: true },
    h('p', { text: 'Everything is ready. Add your first card: photograph it or search for it on the Add tab.' }),
    h('button', { type: 'button', class: 'btn btn-primary', id: 'gs-add', text: 'Add my first card', onclick: () => { location.hash = '#add'; if (open) open.ctl.close(); } }));
  const where = h('p', { class: 'field-hint gs-where' });
  const body = h('div', { class: 'gs', id: 'getting-started' },
    h('div', { class: 'gs-intro' },
      h('span', { class: 'gs-mark', 'aria-hidden': 'true' }),
      h('p', { text: 'Four steps fill the app with every Yu-Gi-Oh! card. Press Download everything and they run one after another; you can use the app meanwhile. Each step can also be started or skipped on its own.' })),
    h('ol', { class: 'gs-steps' }, Object.keys(STEPS).map((id) => parts[id].box)),
    done,
    h('div', { class: 'gs-foot' }, all, later),
    h('div', { class: 'gs-small' }, where, never),
    h('p', { class: 'gs-version', text: 'Yu-Gi-Oh! Collection ' + (status.version || '') }));
  const ctl = modal('Getting Started', body, [], { wide: true, onClose: () => { open = null; clearTimeout(timer); changed('setup'); } });
  ctl.el.classList.add('modal-setup');
  open = { ctl, parts, all, done, where };
  all.addEventListener('click', async () => {
    all.disabled = true;
    try {
      const r = await post('/api/setup/all', {});
      toast((r && r.message) || 'Downloading everything.');
      await refresh();
    } catch (err) { showError(err); all.disabled = false; }
  });
  later.addEventListener('click', () => ctl.close());
  never.addEventListener('click', async () => {
    try { await post('/api/setup/close', {}); toast('Getting Started no longer opens by itself. It is under Backups and Settings.'); } catch (err) { showError(err); }
    ctl.close();
  });
  draw(open, status);
  tick();
  await firstMoves(status);
  refresh().catch(() => {});
}

// On the first start of an empty data folder: open by itself. An older server without these routes: nothing.
export async function maybeOpenSetup() {
  try {
    const s = await get('/api/setup/status');
    if (s && s.show) await openSetup(s);
    return s;
  } catch (e) {
    return null;
  }
}
