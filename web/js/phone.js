// The iPhone scan page: sign-in, the Scan tab (camera button, upload queue), the Review tab and the Cards tab
// (the owner's cards with their prices).
import { get, post, h, hooks, remember } from './phone-api.js';
import { createQueue, newId } from './phone-queue.js';
import { createReview } from './phone-review.js';
import { createCards } from './phone-cards.js';
import { checkPhoto, SENTENCES, summary } from './phone-check.js';

const $ = (id) => document.getElementById(id);
const CHECK_MS = 8000;
const BATCH_IDLE_MS = 30 * 60 * 1000;

let signedIn = false;
let tab = 'scan';
let note = null;                 // 'unreachable' | 'scanner' | null, from the upload queue
let pcDown = false;
let scanner = 'unknown';
let sent = remember('sent') || [];          // [{id, scan_id, batch, at, status, error, cards}]
let batch = null;
let batchAt = 0;
let toastTimer = null;
let touching = false;
let touchEnd = 0;
let pendingDraw = null;
let question = null;             // photos held back by the check: {held: [File], batch, url}
let retaking = false;
let checkLine = Promise.resolve();

// ---------------------------------------------------------------------------- small pieces
function toast(text, bad) {
  const el = $('toast');
  el.textContent = text;
  el.className = bad ? 'toast bad' : 'toast';
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, bad ? 6000 : 3000);
}

function banner() {
  const el = $('banner');
  let text = null;
  let bad = false;
  if (signedIn && (pcDown || note === 'unreachable')) {
    text = 'The PC is not reachable. Is it on, with the app open? Photos you take are kept on this phone and sent when it is back.';
    bad = true;
  } else if (signedIn && scanner === 'loading') {
    text = 'The scanner on the PC is still starting. Your photos are read as soon as it is ready.';
  } else if (signedIn && (scanner === 'off' || note === 'scanner')) {
    text = 'The scanner on the PC is not running. Photos wait on this phone until it is.';
  }
  el.hidden = !text;
  el.textContent = text || '';
  el.className = bad ? 'banner bad' : 'banner';
}

function show(name) {
  for (const view of ['login', 'scan', 'review', 'cards']) $('view-' + view).hidden = view !== name;
  $('tabs').hidden = name === 'login';
  for (const t of ['scan', 'review', 'cards']) $('tab-' + t).className = name === t ? 'on' : '';
  document.body.dataset.view = name;
  banner();
}

function currentBatch() {
  const now = Date.now();
  if (!batch || now - batchAt > BATCH_IDLE_MS) batch = 'p' + newId().slice(0, 15);
  batchAt = now;
  return batch;
}

// Lists the owner taps must not move under the finger: while a finger is down (and just after), a redraw
// that adds or removes rows waits.
document.addEventListener('touchstart', () => { touching = true; }, { passive: true });
for (const type of ['touchend', 'touchcancel']) {
  document.addEventListener(type, () => {
    touching = false;
    touchEnd = Date.now();
    if (pendingDraw) setTimeout(flushDraw, 350);
  }, { passive: true });
}

function flushDraw() {
  if (touching || Date.now() - touchEnd < 300 || !pendingDraw) return;
  const work = pendingDraw;
  pendingDraw = null;
  work();
}

function calmly(work) {
  if (touching || Date.now() - touchEnd < 300) {
    pendingDraw = work;
    setTimeout(flushDraw, 350);
  } else {
    work();
  }
}

/** Update a keyed list in place: rows keep their place, only texts change; new rows go to the end. */
function syncRows(ul, rows, build, update) {
  const have = new Map([...ul.children].map((li) => [li.dataset.key, li]));
  const want = new Set(rows.map((r) => String(r.key)));
  const structural = rows.some((r) => !have.has(String(r.key))) || [...have.keys()].some((k) => !want.has(k));
  const apply = () => {
    for (const [key, li] of have) if (!want.has(key)) li.remove();
    for (const row of rows) {
      let li = have.get(String(row.key));
      if (!li) {
        li = build(row);
        li.dataset.key = String(row.key);
        ul.append(li);
      }
      update(li, row);
    }
  };
  if (structural) calmly(apply);
  else apply();
}

function setText(el, text) {
  if (el.textContent !== text) el.textContent = text;
}

// ---------------------------------------------------------------------------- the Scan tab
function size(bytes) {
  return bytes >= 1048576 ? (bytes / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(bytes / 1024)) + ' KB';
}

function drawQueue(lines) {
  document.body.dataset.queue = String(lines.length);
  $('queue-box').hidden = !lines.length;
  setText($('queue-title'), lines.length === 1 ? '1 photo waiting to send' : `${lines.length} photos waiting to send`);
  syncRows($('queue'), lines.map((l) => Object.assign({ key: l.id }, l)), (l) => {
    const pic = l.thumb ? h('img', { class: 'thumb', src: l.thumb, alt: '' }) : h('span', { class: 'thumb' });
    return h('li', {}, pic, h('div', { class: 'what' }, h('b', {}, ''), h('span', {}, '')),
      h('button', { class: 'x', type: 'button', 'aria-label': 'Remove this photo', hidden: true,
        onclick: () => queue.remove(l.id) }, 'x'));
  }, (li, l) => {
    setText(li.querySelector('b'), `Photo · ${size(l.size)}`);
    const state = li.querySelector('.what span');
    setText(state, l.error ? l.error : (l.tries ? 'Waiting for the PC. It is sent by itself.' : 'Sending...'));
    state.className = l.error ? 'state-bad' : '';
    li.querySelector('.x').hidden = !l.error;
  });
}

function sentText(s) {
  if (s.status === 'failed') return ['Could not be read' + (s.error ? ': ' + s.error : '') + '. Take it again.', 'state-bad'];
  if (s.status === 'ready') {
    const n = s.cards || 0;
    return [n === 1 ? 'Ready to review: 1 card found' : (n ? `Ready to review: ${n} cards found` : 'Ready to review: no card found'), 'state-good'];
  }
  if (s.status === 'confirmed') return ['Added to your collection', 'state-good'];
  if (s.status === 'discarded') return ['Removed', ''];
  return ['The PC is reading it...', ''];
}

function drawSent() {
  remember('sent', sent);
  $('sent-box').hidden = !sent.length;
  syncRows($('sent'), sent.map((s) => Object.assign({ key: s.id }, s)),
    () => h('li', {}, h('div', { class: 'what' }, h('b', {}, ''), h('span', {}, ''), h('em', { class: 'tip', hidden: true }, ''))),
    (li, s) => {
      // retake tips from the PC, shown as soon as the photo was read
      const tips = s.status === 'ready' ? (s.tips || []).join(' ') : '';
      setText(li.querySelector('.tip'), tips);
      li.querySelector('.tip').hidden = !tips;
      setText(li.querySelector('b'), 'Photo sent ' + new Date(s.at).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }));
      const [text, cls] = sentText(s);
      const el = li.querySelector('.what span');
      setText(el, text);
      el.className = cls;
    });
}

const FINAL = ['ready', 'failed', 'confirmed', 'discarded'];

async function checkSent() {
  const open = sent.filter((s) => !FINAL.includes(s.status) || s.status === 'ready');
  const batches = [...new Set(open.map((s) => s.batch).filter(Boolean))].slice(0, 4);
  let changed = false;
  for (const b of batches) {
    let data;
    try {
      data = await get(`/api/scan/batch/${encodeURIComponent(b)}`);
    } catch (e) {
      return;
    }
    for (const scan of (data && data.scans) || []) {
      const s = sent.find((x) => x.scan_id === scan.scan_id);
      if (!s) continue;
      const cards = scan.result && scan.result.cards ? scan.result.cards.length : 0;
      const found = scan.result && scan.result.quality && scan.result.quality.tips;
      const tips = Array.isArray(found) ? found.filter((t) => typeof t === 'string').slice(0, 4) : [];
      if (s.status !== scan.status || s.cards !== cards || s.error !== (scan.error || null)
          || (s.tips || []).join('|') !== tips.join('|')) {
        Object.assign(s, { status: scan.status, cards, error: scan.error || null, tips });
        changed = true;
      }
    }
  }
  if (changed) drawSent();
}

// ---------------------------------------------------------------------------- profiles and the logo
// Profiles are the owner's lists, as on the PC: one tap shows only that list's cards here, and cards confirmed
// in Review go into it. The choice is kept on this phone.
let lists = null;                // [{list_id, name}] from the PC, null until it answered once

async function loadLists() {
  try {
    const data = await get('/api/lists');
    lists = (Array.isArray(data) ? data : (data && data.lists) || [])
      .filter((l) => l && l.list_id != null && l.name).map((l) => ({ list_id: Number(l.list_id), name: String(l.name) }));
  } catch (e) {
    return;                      // the PC is away: keep what was shown
  }
  drawProfiles();
}

/** The chosen profile's list id, or null for All cards. A list that is gone counts as All cards. */
function profileId() {
  const id = Number(remember('profile')) || null;
  if (id === null) return null;
  return lists === null || lists.some((l) => l.list_id === id) ? id : null;
}

function profileName() {
  const id = profileId();
  const hit = id !== null && lists ? lists.find((l) => l.list_id === id) : null;
  return hit ? hit.name : null;
}

function setProfile(id) {
  remember('profile', id === null ? null : Number(id));
  drawProfiles();
  if (tab === 'cards') cards.load();
  else drawRecent();
}

function drawProfiles() {
  const box = $('profile-box');
  box.hidden = !lists || !lists.length;
  $('cards-profile-box').hidden = box.hidden;
  if (box.hidden) return;
  const on = profileId();
  const chip = (id, label) => h('button', { type: 'button', class: on === id ? 'chip on' : 'chip',
    'aria-pressed': on === id ? 'true' : 'false', 'data-profile': id === null ? '' : String(id),
    onclick: () => setProfile(id) }, label);
  const chips = () => [chip(null, 'All cards'), ...lists.map((l) => chip(l.list_id, l.name))];
  $('profiles').replaceChildren(...chips());
  $('cards-profiles').replaceChildren(...chips());     // the same choice, on the Cards tab too
  const name = profileName();
  const first = lists && lists.length ? lists[0].name : '';
  $('profile-hint').textContent = name ? `Cards you confirm in Review go into ${name}.`
    : first ? `Showing every card. Cards you confirm go into ${first} unless you pick another profile (or set a default on the PC).`
      : 'Showing every card.';
}

// The Blue-Eyes White Dragon art from the PC's card pictures in the corner mark, as on the PC page. Until it
// loads (or when the PC has no such picture) the project's own drawn icon stays. The home-screen icon is
// always the drawn one: it lives in the page's files and iOS keeps its own copy.
const LOGO_ART = '/img/cropped/89631144.jpg';

function logoArt() {
  const mark = $('brand-mark');
  if (mark.dataset.art === '1') return;
  const probe = new Image();
  probe.onload = () => { mark.src = LOGO_ART; mark.dataset.art = '1'; mark.classList.add('art'); };
  probe.src = LOGO_ART;
}

async function drawRecent() {
  const list = profileId();
  let data;
  try {
    data = await get('/api/phone/recent?limit=5' + (list === null ? '' : '&list=' + list));
  } catch (e) {
    return;
  }
  if (list !== profileId()) return;            // the owner switched profile meanwhile
  const name = profileName();
  let items = (data && data.items) || [];
  // an app started before profiles came to the phone ignores ?list= and sends no list_id: sort them here
  if (list !== null && items.length && !('list_id' in items[0])) items = items.filter((it) => name && it.list_name === name);
  setText($('recent-title'), name ? `Last added to ${name}` : 'Last added to your collection');
  $('recent-box').hidden = !items.length && list === null;
  const empty = $('recent-empty');
  empty.hidden = !!items.length;
  setText(empty, items.length ? '' : `No cards in ${name || 'this profile'} yet.`);
  calmly(() => {
    $('recent').replaceChildren(...items.map((it) => h('li', {}, h('div', { class: 'what' },
      h('b', {}, `${it.quantity} x ${it.name || 'Card'}`),
      h('span', {}, [it.set_code, it.rarity, it.edition === 'Unknown' ? null : it.edition, it.condition]
        .filter(Boolean).join(' · '))))));
  });
}

const queue = createQueue({
  onChange: drawQueue,
  onSent: (line, answer) => {
    sent = [{ id: line.id, scan_id: answer.scan_id, batch: answer.batch_id || line.batch, at: Date.now(),
      status: 'queued', error: null, cards: 0 }, ...sent.filter((s) => s.id !== line.id)].slice(0, 20);
    drawSent();
  },
  onSignedOut: () => signedOut(),
  onNote: (what) => { note = what; if (!what) pcDown = false; banner(); },
});

async function keep(file, inBatch) {
  try {
    await queue.add(file, inBatch);
  } catch (e) {
    toast('The phone could not keep this photo (storage is full?). Take it again.', true);
  }
}

/** Close the photo question. send: the photos held back go to the PC after all; else they are dropped. */
async function answer(send) {
  const q = question;
  if (!q) return;
  question = null;
  retaking = false;
  if (q.url) URL.revokeObjectURL(q.url);
  $('check-pic').removeAttribute('src');
  $('check-box').hidden = true;
  $('shoot').hidden = false;
  document.body.dataset.check = '';
  if (send) for (const file of q.held) await keep(file, q.batch);
}

/** Ask about photos the check did not like. It never blocks: one tap sends them anyway. */
function ask(flagged, total, fromCamera, inBatch) {
  const one = flagged.length === 1 && total === 1;
  question = { held: flagged.map((f) => f.file), batch: inBatch, url: null };
  $('check-text').textContent = one ? SENTENCES[flagged[0].problem] : summary(flagged.map((f) => f.problem), total);
  const pic = $('check-pic');
  pic.hidden = !one;
  if (one) {
    question.url = URL.createObjectURL(flagged[0].file);
    pic.src = question.url;
  }
  $('check-again').hidden = !(one && fromCamera);
  $('check-drop').hidden = one && fromCamera;
  $('check-drop').textContent = one ? 'Leave it out' : 'Leave those out';
  $('check-send').textContent = one ? 'Send anyway' : 'Send all';
  $('check-box').hidden = false;
  $('shoot').hidden = true;
  document.body.dataset.check = one ? flagged[0].problem : 'several';
  window.scrollTo(0, 0);
}

async function checkAndSend(files, fromCamera) {
  if (question) await answer(!retaking);          // a retake drops the photo in question; anything else sends it
  const inBatch = currentBatch();
  const flagged = [];
  const note = $('checking');
  note.textContent = files.length === 1 ? 'Checking the photo...' : `Checking ${files.length} photos...`;
  note.hidden = false;
  try {
    for (const file of files) {
      const seen = await checkPhoto(file);          // never throws; a failed check means "send it"
      if (seen.problem) flagged.push({ file, problem: seen.problem });
      else await keep(file, inBatch);
    }
  } finally {
    note.hidden = true;
  }
  if (flagged.length) ask(flagged, files.length, fromCamera, inBatch);
}

function takePhotos(input, fromCamera) {
  const files = [...input.files];
  input.value = '';                       // ready for the next photo at once
  if (!files.length) return;
  checkLine = checkLine.then(() => checkAndSend(files, fromCamera)).catch(() => {});
}

function drawGuide() {
  const folded = remember('guide-folded') === true;
  $('guide-body').hidden = folded;
  $('guide-word').textContent = folded ? 'Show' : 'Hide';
  $('guide-toggle').setAttribute('aria-expanded', folded ? 'false' : 'true');
}

// ---------------------------------------------------------------------------- the Review tab
const review = createReview($('review'), {
  toast,
  profileId,
  onCount: () => {},
  onAdded: () => { drawRecent(); },
});

// ---------------------------------------------------------------------------- the Cards tab
const cards = createCards({
  list: $('cards'), count: $('cards-count'), empty: $('cards-empty'), more: $('cards-more'), sort: $('cards-sort'),
  title: $('cards-title'),
}, {
  profileId,
  profileName,
  onError: (text) => { const m = $('cards-msg'); m.textContent = text; m.hidden = !text; },
});

async function checkPending() {
  let data;
  try {
    data = await get('/api/scan/pending');
  } catch (e) {
    return;
  }
  const scans = Array.isArray(data) ? data : ((data && data.scans) || []);
  const badge = $('badge');
  setText(badge, String(scans.length));
  badge.hidden = !scans.length;
  const fresh = review.unseen(scans.map((s) => s.scan_id));
  $('review-new').hidden = !(tab === 'review' && fresh > 0);
  setText($('review-new-text'), fresh === 1 ? '1 more photo is ready.' : `${fresh} more photos are ready.`);
}

function openTab(name) {
  tab = name;
  show(name);
  if (name === 'review') {
    $('review-new').hidden = true;
    review.load();
  } else if (name === 'cards') {
    loadLists().finally(() => cards.load());
  } else {
    loadLists().finally(drawRecent);
  }
}

// ---------------------------------------------------------------------------- sign-in and the PC check
function signedOut() {
  signedIn = false;
  remember('signed', false);
  show('login');
  $('pin').value = '';
}

async function check() {
  let data;
  try {
    data = await get('/api/phone/session', { timeout: 6000 });
  } catch (e) {
    pcDown = true;
    banner();
    return null;
  }
  pcDown = false;
  if (note === 'unreachable') note = null;
  scanner = data.scanner || 'unknown';
  if (scanner === 'ready' && note === 'scanner') note = null;
  if (!data.signed_in && signedIn) signedOut();
  banner();
  return data;
}

async function tick() {
  if (document.hidden) return;
  const data = await check();
  if (!data || !data.signed_in || !signedIn) return;
  await checkSent();
  await checkPending();
}

// ---------------------------------------------------------------------------- notifications (Web Push)
function pushSupported() {
  return 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;
}

function keyBytes(text) {
  const b64 = text.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - (text.length % 4)) % 4);
  return Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
}

async function currentPush() {
  const reg = await navigator.serviceWorker.ready;
  return reg.pushManager.getSubscription();
}

async function drawNotify() {
  const box = $('notify-box');
  box.hidden = false;
  $('notify-on').hidden = true;
  $('notify-off').hidden = true;
  if (!pushSupported()) {
    setText($('notify-text'), navigator.standalone === false
      ? 'To get price alerts here, add this page to your home screen (Share, then Add to Home Screen) and open it from the icon.'
      : 'This browser cannot show notifications. On an iPhone you need iOS 16.4 or newer, with the app opened from its home screen icon.');
    return;
  }
  if (Notification.permission === 'denied') {
    setText($('notify-text'), 'Notifications are blocked for this app. Allow them in the iPhone\'s Settings, Notifications, then come back here.');
    return;
  }
  let on = false;
  try {
    const sub = await currentPush();
    if (sub) on = !!(await get('/api/phone/push?endpoint=' + encodeURIComponent(sub.endpoint))).on;
  } catch (e) {
    // the PC is not reachable: show the button, it says so when pressed
  }
  setText($('notify-text'), on
    ? 'On. When a price alert fires on the PC, it shows up here.'
    : 'Get a notification when a card you own moves by the percent set on the PC (Value tab, Alerts).');
  $('notify-on').hidden = on;
  $('notify-off').hidden = !on;
}

async function notifyOn() {
  $('notify-on').disabled = true;
  try {
    const allowed = await Notification.requestPermission();     // asked straight from the tap, as iOS wants
    if (allowed !== 'granted') {
      toast('Notifications were not allowed.', true);
      return;
    }
    const { key } = await get('/api/phone/push');
    const reg = await navigator.serviceWorker.ready;
    const old = await reg.pushManager.getSubscription();
    if (old) await old.unsubscribe();                            // a fresh sign-up with the PC's current key
    const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(key) });
    const plain = sub.toJSON();
    await post('/api/phone/push', { endpoint: plain.endpoint, keys: plain.keys });
    toast('Notifications are on.');
  } catch (e) {
    toast(e.status === 0 ? 'The PC is not reachable. Is it on, with the app open?' : (e.message || 'Notifications could not be turned on.'), true);
  } finally {
    $('notify-on').disabled = false;
    drawNotify();
  }
}

async function notifyOff() {
  try {
    const sub = await currentPush();
    if (sub) {
      await post('/api/phone/push', { endpoint: sub.endpoint, off: true });
      await sub.unsubscribe();
    }
    toast('Notifications are off on this phone.');
  } catch (e) {
    toast(e.status === 0 ? 'The PC is not reachable. Is it on, with the app open?' : e.message, true);
  }
  drawNotify();
}

function enter() {
  signedIn = true;
  remember('signed', true);
  logoArt();                                   // card pictures answer only a signed-in phone
  openTab('scan');
  drawSent();
  drawNotify();
  queue.kick();
  tick();
}

async function login(ev) {
  ev.preventDefault();
  const pin = $('pin').value.replace(/[^0-9]/g, '');
  const msg = $('login-msg');
  if (pin.length !== 6) {
    msg.textContent = 'The PIN has 6 digits.';
    return;
  }
  $('login-go').disabled = true;
  msg.textContent = '';
  try {
    await post('/api/phone/login', { pin });
    enter();
  } catch (e) {
    msg.textContent = e.status === 0 ? 'The PC is not reachable. Is it on, with the app open?' : e.message;
    $('pin').value = '';
  } finally {
    $('login-go').disabled = false;
  }
}

async function logout() {
  try {
    const sub = pushSupported() ? await currentPush() : null;
    if (sub) {
      await post('/api/phone/push', { endpoint: sub.endpoint, off: true });     // signed out: no more alerts here
      await sub.unsubscribe();
    }
  } catch (e) {
    // the PC forgets this phone's sign-up anyway when a new PIN is made
  }
  try {
    await post('/api/phone/logout', {});
  } catch (e) {
    // signed out on this phone either way
  }
  signedOut();
}

// ---------------------------------------------------------------------------- service worker
function serviceWorker() {
  if (!('serviceWorker' in navigator)) return;
  const had = !!navigator.serviceWorker.controller;
  let reloaded = false;
  navigator.serviceWorker.addEventListener('controllerchange', () => {
    if (!had || reloaded) return;        // the first install is not an update
    reloaded = true;
    location.reload();                   // a new version took over: run its files, once
  });
  navigator.serviceWorker.register('/sw.js', { scope: '/' }).then((reg) => {
    document.addEventListener('visibilitychange', () => { if (!document.hidden) reg.update().catch(() => {}); });
  }).catch(() => {});
}

// ---------------------------------------------------------------------------- start
async function start() {
  hooks.onSignedOut = signedOut;
  $('login-form').addEventListener('submit', login);
  $('cam').addEventListener('change', (ev) => takePhotos(ev.target, true));
  $('lib').addEventListener('change', (ev) => takePhotos(ev.target, false));
  $('check-again').addEventListener('click', () => { retaking = true; });     // the label opens the camera
  $('check-drop').addEventListener('click', () => answer(false));
  $('check-send').addEventListener('click', () => answer(true));
  $('guide-toggle').addEventListener('click', () => { remember('guide-folded', remember('guide-folded') !== true); drawGuide(); });
  drawGuide();
  $('send-now').addEventListener('click', () => queue.kick());
  $('sign-out').addEventListener('click', logout);
  $('notify-on').addEventListener('click', notifyOn);
  $('notify-off').addEventListener('click', notifyOff);
  $('tab-scan').addEventListener('click', () => openTab('scan'));
  $('tab-review').addEventListener('click', () => openTab('review'));
  $('tab-cards').addEventListener('click', () => openTab('cards'));
  $('review-load').addEventListener('click', () => { $('review-new').hidden = true; review.load(); });
  window.addEventListener('online', () => { queue.kick(); tick(); });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) { queue.kick(); tick(); } });
  serviceWorker();

  await queue.start().catch(() => toast('This phone cannot keep photos (private mode?). Photos are sent only while the PC is reachable.', true));
  const data = await check();
  if (data ? data.signed_in : remember('signed')) enter();       // PC away: the Scan tab still works
  else show('login');
  document.body.dataset.ready = '1';
  setInterval(tick, CHECK_MS);
}

start();
