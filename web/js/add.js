// Screen 2: add cards. Three ways side by side: photos, the PC camera, manual search. Then the confirm form.
import { h, fill, clear, listOf, count } from './dom.js';
import { get, post, postRaw } from './api.js';
import { toast, showError, cardPic, note, options, changed } from './ui.js';
import { itemForm } from './itemform.js';
import { refSearch } from './search.js';
import { loadLists } from './state.js';

const el = {};
let built = false;
let search = null;
let stream = null;
let streamIdle = null;
let batchId = null;
const uploads = new Map();   // scan_id -> {line, status}
let pollTimer = null;
let pollUntil = 0;

function newBatchId() {
  const a = new Uint8Array(8);
  crypto.getRandomValues(a);
  return Array.from(a, (b) => b.toString(16).padStart(2, '0')).join('');
}

// ---------------------------------------------------------------- confirm

function showConfirm(printings, info, manual) {
  const first = printings[0] || {};
  const title = manual ? manual.name : (first.name || (info && info.name) || 'Card');
  const code = manual ? (manual.set_code || 'no set code') : first.set_code;
  const form = itemForm({
    printings, manual,
    onCancel: hideConfirm,
    onSubmit: async (body) => {
      const r = await post('/api/items', body);
      const it = (r && r.item) || {};
      toast((r && r.merged ? 'Added to the row you already had: ' : 'Added ') + (it.name || title) + (r && r.merged && it.quantity ? ' (now ' + it.quantity + ')' : '') + '.', { changeId: r && r.change_id });
      hideConfirm();
      changed();
      if (search) { search.reset(); search.focus(); }
    },
  });
  fill(el.confirm,
    h('div', { class: 'confirm-head' },
      cardPic(manual ? null : (first.image_id != null ? first.image_id : (info && info.image_id)), title, 'thumb'),
      h('div', null, h('h3', { id: 'confirm-title', text: title }),
        h('p', { class: 'muted', text: code + (first.set_name ? ' · ' + first.set_name : (manual && manual.set_name ? ' · ' + manual.set_name : '')) }))),
    form.el);
  el.confirm.hidden = false;
  form.focus();
  el.confirm.scrollIntoView({ block: 'nearest' });
}

function hideConfirm() {
  el.confirm.hidden = true;
  clear(el.confirm);
}

// ---------------------------------------------------------------- photos

function uploadLine(name) {
  const status = h('span', { class: 'up-status', text: 'Sending...' });
  const line = h('li', { class: 'up-line' }, h('span', { class: 'up-name', text: name }), status);
  el.uploadList.append(line);
  return status;
}

const STATUS_WORDS = { queued: 'Waiting for the scanner', processing: 'Reading the card...', ready: 'Ready to review', confirmed: 'Added', discarded: 'Discarded', failed: 'Could not be read' };

function drawReviewButton() {
  let ready = 0, waiting = 0;
  for (const u of uploads.values()) { if (u.state === 'ready') ready++; else if (u.state === 'queued' || u.state === 'processing') waiting++; }
  el.reviewBtn.hidden = ready === 0;
  el.reviewBtn.textContent = 'Review ' + count(ready, 'photo') + (waiting ? ' (' + waiting + ' still being read)' : '');
}

async function poll() {
  pollTimer = null;
  if (!batchId || Date.now() > pollUntil) return;
  let waiting = false;
  try {
    const scans = listOf(await get('/api/scan/batch/' + encodeURIComponent(batchId)), 'scans');
    for (const sc of scans) {
      const u = uploads.get(sc.scan_id);
      if (!u) continue;
      u.state = sc.status;
      u.status.textContent = (Object.prototype.hasOwnProperty.call(STATUS_WORDS, sc.status) ? STATUS_WORDS[sc.status] : 'Being worked on') + (sc.status === 'failed' && sc.error ? ': ' + sc.error : '');
      if (sc.status === 'queued' || sc.status === 'processing') waiting = true;
    }
    drawReviewButton();
  } catch (err) {
    waiting = false;
  }
  if (waiting) pollTimer = setTimeout(poll, 1000);
}

async function sendPhoto(blob, name, source) {
  if (!batchId) batchId = newBatchId();
  const status = uploadLine(name);
  try {
    const r = await postRaw('/api/scan', blob, blob.type || 'image/jpeg', { 'X-Batch-Id': batchId, 'X-Scan-Source': source });
    if (r && r.batch_id) batchId = r.batch_id;
    uploads.set(r.scan_id, { status, state: 'queued' });
    status.textContent = STATUS_WORDS.queued;
    pollUntil = Date.now() + 5 * 60 * 1000;
    if (!pollTimer) pollTimer = setTimeout(poll, 600);
  } catch (err) {
    status.textContent = err.message;
    status.classList.add('warn');
  }
}

function sendFiles(files, source) {
  const list = Array.from(files || []).filter((f) => /^image\//.test(f.type) || /\.(jpe?g|png|heic|heif|webp)$/i.test(f.name || ''));
  if (!list.length) { toast('Those are not pictures. Use JPEG, PNG or HEIC photos.', { error: true }); return; }
  for (const f of list) sendPhoto(f, f.name || 'Pasted picture', source || 'upload');
}

function buildPhotos() {
  const picker = h('input', { type: 'file', id: 'photo-picker', accept: 'image/*,.heic,.heif', multiple: true, class: 'visually-hidden' });
  picker.addEventListener('change', () => { sendFiles(picker.files); picker.value = ''; });
  const drop = h('div', { class: 'drop', id: 'drop', tabindex: '0', role: 'button', 'aria-label': 'Choose photos of cards' },
    h('strong', { text: 'Drop photos here' }),
    h('span', { text: 'or click to choose, or paste a picture (Ctrl+V)' }),
    h('span', { class: 'field-hint', text: 'One card or several per photo. Fill the picture with the card, sharp, no glare.' }));
  drop.addEventListener('click', () => picker.click());
  drop.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); e.stopPropagation(); picker.click(); } });
  drop.addEventListener('dragover', (e) => { e.preventDefault(); drop.classList.add('over'); });
  drop.addEventListener('dragleave', () => drop.classList.remove('over'));
  drop.addEventListener('drop', (e) => { e.preventDefault(); drop.classList.remove('over'); sendFiles(e.dataTransfer.files); });
  el.uploadList = h('ul', { class: 'plain-list up-list', id: 'upload-list' });
  el.reviewBtn = h('button', { type: 'button', class: 'btn btn-primary', id: 'go-review', hidden: true, onclick: () => { location.hash = '#review'; } });
  return h('section', { class: 'way' }, h('h3', { text: 'Photos' }), drop, picker, el.uploadList, el.reviewBtn);
}

// ---------------------------------------------------------------- camera

function stopCamera() {
  clearTimeout(streamIdle);
  if (stream) for (const t of stream.getTracks()) t.stop();
  stream = null;
  if (el.video) { el.video.srcObject = null; el.camWrap.hidden = true; el.camStart.hidden = false; }
}

async function startCamera() {
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    fill(el.camMsg, note('This browser has no camera access. Use the photo box instead.', 'wait'));
    return;
  }
  try {
    const want = el.camPick.value;
    if (stream) for (const t of stream.getTracks()) t.stop();
    stream = await navigator.mediaDevices.getUserMedia({ audio: false, video: want ? { deviceId: { exact: want }, width: { ideal: 1920 }, height: { ideal: 1080 } } : { width: { ideal: 1920 }, height: { ideal: 1080 } } });
    el.video.srcObject = stream;
    await el.video.play().catch(() => {});
    el.camWrap.hidden = false;
    el.camStart.hidden = true;
    fill(el.camMsg);
    const devices = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === 'videoinput');
    const using = stream.getVideoTracks()[0] && stream.getVideoTracks()[0].getSettings().deviceId;
    options(el.camPick, devices.map((d, i) => [d.deviceId, d.label || 'Camera ' + (i + 1)]), using || want);
    el.camPick.hidden = devices.length < 2;
  } catch (err) {
    stopCamera();
    const denied = err && (err.name === 'NotAllowedError' || err.name === 'SecurityError');
    fill(el.camMsg, note(denied ? 'The camera is blocked for this page. Allow it in the address bar, then press Start camera again.'
      : 'No camera could be started. Check that it is plugged in and not in use by another program.', 'error'));
  }
}

function capture() {
  if (!stream || !el.video.videoWidth) return;
  const canvas = document.createElement('canvas');
  canvas.width = el.video.videoWidth;
  canvas.height = el.video.videoHeight;
  canvas.getContext('2d').drawImage(el.video, 0, 0);
  canvas.toBlob((blob) => { if (blob) sendPhoto(blob, 'Camera photo ' + (uploads.size + 1), 'camera'); }, 'image/jpeg', 0.92);
}

function buildCamera() {
  el.video = h('video', { id: 'cam-video', playsinline: true, muted: true });
  el.video.muted = true;
  el.camPick = h('select', { id: 'cam-pick', 'aria-label': 'Which camera', hidden: true, onchange: startCamera });
  el.camStart = h('button', { type: 'button', class: 'btn', id: 'cam-start', text: 'Start camera', onclick: startCamera });
  el.camWrap = h('div', { class: 'cam-wrap', hidden: true }, el.video,
    h('div', { class: 'cam-bar' },
      h('button', { type: 'button', class: 'btn btn-primary', id: 'cam-shot', text: 'Take photo', onclick: capture }),
      el.camPick,
      h('button', { type: 'button', class: 'btn btn-small', text: 'Stop camera', onclick: stopCamera })));
  el.camMsg = h('div');
  return h('section', { class: 'way' }, h('h3', { text: 'PC camera' }), el.camStart, el.camWrap, el.camMsg,
    h('p', { class: 'field-hint', text: 'Hold one card flat under the camera and press Take photo. The camera stays on between cards and turns off a few minutes after you leave this tab.' }));
}

// ---------------------------------------------------------------- manual-entry banner

async function loadSuggestions() {
  try {
    const rows = listOf(await get('/api/manual-cards/suggestions'), 'suggestions');
    if (!rows.length) { el.banner.hidden = true; return; }
    fill(el.banner, h('strong', { text: 'Temporary entries that can now be linked to the real card:' }),
      h('ul', { class: 'plain-list' }, rows.map((row) => {
        const manual = row.manual || row;
        const printings = listOf(row, 'printings');
        const pick = options(h('select', { 'aria-label': 'Which printing is it' }), printings.map((p) => [String(p.printing_id), p.name + ' · ' + p.set_code + ' · ' + p.rarity]),
          (printings.find((p) => p.rarity === manual.rarity) || printings[0] || {}).printing_id);
        return h('li', { class: 'list-line' }, h('span', { text: manual.name + ' (' + (manual.set_code || 'no set code') + ')' }), pick,
          h('button', { type: 'button', class: 'btn btn-small btn-primary', text: 'Link', disabled: !printings.length, onclick: async () => {
            try {
              const r = await post('/api/manual-cards/' + manual.manual_id + '/link', { printing_id: Number(pick.value) });
              toast('Linked ' + manual.name + '. It now gets prices like any other card.', { changeId: r && r.change_id });
              changed();
              loadSuggestions();
            } catch (err) { showError(err); }
          } }));
      })));
    el.banner.hidden = false;
  } catch (err) {
    el.banner.hidden = true;
  }
}

// ---------------------------------------------------------------- build

function build(root) {
  search = refSearch({
    onPick: (printings, info) => showConfirm(printings, info, null),
    onManual: (manual) => { toast('Temporary entry made for ' + manual.name + '.'); showConfirm([], null, manual); },
  });
  el.banner = h('div', { class: 'banner', id: 'manual-banner', hidden: true });
  el.confirm = h('section', { class: 'confirm', id: 'confirm', hidden: true, 'aria-live': 'polite' });
  fill(root, el.banner,
    h('div', { class: 'ways' }, buildPhotos(), buildCamera(),
      h('section', { class: 'way way-search' }, h('h3', { text: 'Search by hand' }), search.el)),
    el.confirm);
  document.addEventListener('paste', (e) => {
    if (document.getElementById('tab-add').hidden) return;
    const files = Array.from((e.clipboardData && e.clipboardData.files) || []).filter((f) => /^image\//.test(f.type));
    if (!files.length) return;
    e.preventDefault();
    sendFiles(files, 'upload');
  });
  document.addEventListener('visibilitychange', () => { if (document.hidden) stopCamera(); });
  built = true;
}

export function show(root) {
  if (!built) build(root);
  clearTimeout(streamIdle);
  loadLists();
  loadSuggestions();
}

// Leaving the tab: keep the camera a short while for a quick return, then turn it off.
export function hide() {
  if (stream) { clearTimeout(streamIdle); streamIdle = setTimeout(stopCamera, 3 * 60 * 1000); }
}

export function escape() {
  if (built && !el.confirm.hidden) { hideConfirm(); return true; }
  return false;
}
