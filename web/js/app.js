// Starts the page: tabs, keys (Enter confirms, Esc closes, arrows move in review), shared reloads.
import { h, listOf, own } from './dom.js';
import { get } from './api.js';
import { bus, modalOpen, closeTopModal, toast } from './ui.js';
import { loadSettings, loadLists, loadGuide } from './state.js';
import { drawProfileBar } from './profile.js';
import { initCard, cardOpen, closeCard, refreshCard } from './card.js';
import * as collection from './collection.js';
import * as add from './add.js';
import * as review from './review.js';
import * as value from './value.js';
import * as io from './io.js';
import * as settings from './settings.js';
import { openSetup, maybeOpenSetup } from './setup.js';

const TABS = { collection, add, review, value, io, settings };
let active = '';

function tabFromHash() {
  const name = location.hash.replace(/^#/, '');
  return own(TABS, name) ? name : 'collection';
}

function showTab(name) {
  if (name === active) return;
  if (active === 'add') add.hide();
  active = name;
  for (const btn of document.querySelectorAll('.tab')) {
    const on = btn.dataset.tab === name;
    btn.classList.toggle('on', on);
    if (on) btn.setAttribute('aria-current', 'page'); else btn.removeAttribute('aria-current');
  }
  for (const sec of document.querySelectorAll('.tabpane')) sec.hidden = sec.id !== 'tab-' + name;
  TABS[name].show(document.getElementById('tab-' + name));
  if (name === 'review') reviewBadge();
}

async function reviewBadge() {
  const badge = document.getElementById('review-badge');
  try {
    const scans = listOf(await get('/api/scan/pending'), 'scans');
    let n = 0;
    for (const sc of scans) n += Math.max(1, listOf(sc.result, 'cards').length);
    badge.textContent = n ? String(n) : '';
    badge.hidden = n === 0;
  } catch (e) {
    badge.hidden = true;
  }
}

// New alerts: a count on the Value tab, and a message when one arrives while the page is open.
let alertsKnown = null;
async function alertBadge() {
  const badge = document.getElementById('value-badge');
  try {
    const data = await get('/api/alerts/events?unseen=1&limit=5');
    const n = Number(data.unseen) || 0;
    badge.textContent = n ? String(n) : '';
    badge.hidden = n === 0;
    if (alertsKnown !== null && n > alertsKnown) {
      const newest = listOf(data, 'events')[0];
      toast((n - alertsKnown === 1 ? 'New alert: ' : (n - alertsKnown) + ' new alerts. Newest: ') + (newest ? newest.text : '') + ' See the Value tab.');
    }
    alertsKnown = n;
  } catch (e) {
    badge.hidden = true;
  }
}

async function firstRunNote(setup) {
  const box = document.getElementById('top-note');
  try {
    const s = await get('/api/status');
    if (!Number(s.cards)) {
      box.textContent = '';
      if (setup) {
        box.append('The card data has not been downloaded yet, so search and scanning cannot find cards. ',
          h('button', { type: 'button', class: 'linklike', id: 'top-note-setup', text: 'Open Getting Started', onclick: () => openSetup() }),
          ' to download it.');
      } else {
        box.append('The card data has not been downloaded yet, so search and scanning cannot find cards. ',
          h('a', { href: '#settings', text: 'Open Backups and Settings' }), ' and press Download card data.');
      }
      box.hidden = false;
    } else {
      box.hidden = true;
    }
  } catch (e) {
    box.hidden = true;
  }
}

function onKey(e) {
  if (e.key === 'Escape') {
    if (closeTopModal()) { e.preventDefault(); return; }
    if (cardOpen()) { closeCard(); e.preventDefault(); return; }
    if (active === 'add' && add.escape()) e.preventDefault();
    return;
  }
  if (modalOpen() || cardOpen()) return;
  if (active === 'review') review.key(e);
}

// The logo: Blue-Eyes White Dragon's art from the pictures on this PC (the owner's choice). Without the
// picture the drawn mark and icon stay. Konami's art is read at run time only, never kept in the project.
const LOGO_ART = '/img/cropped/89631144.jpg';
function logoArt() {
  const probe = new Image();
  probe.onload = () => {
    const mark = document.getElementById('brand-mark');
    if (mark) { mark.style.backgroundImage = 'url("' + LOGO_ART + '")'; mark.classList.add('brand-art'); }
    const icon = document.querySelector('link[rel=icon]');
    if (icon) { icon.type = 'image/jpeg'; icon.href = LOGO_ART; }
  };
  probe.src = LOGO_ART;
}

// The "How to use" link shows only when this server has the guide page (an older running server has not).
async function howToLink() {
  try {
    const r = await fetch('/api/guide/page', { method: 'HEAD' });
    document.getElementById('how-to-link').hidden = !r.ok;
  } catch (e) { /* stays hidden */ }
}

async function start() {
  logoArt();
  howToLink();
  initCard();
  document.addEventListener('keydown', onKey);
  for (const btn of document.querySelectorAll('.tab')) btn.addEventListener('click', () => { location.hash = '#' + btn.dataset.tab; });
  window.addEventListener('hashchange', () => showTab(tabFromHash()));
  document.addEventListener('ygocol-alerts-seen', alertBadge);
  bus.addEventListener('changed', (e) => {
    if (active === 'collection') collection.refresh();
    if (active === 'value') value.refresh();
    if (e.detail !== 'scan') refreshCard();
    reviewBadge();
  });
  bus.addEventListener('profile', () => {
    if (active === 'collection') collection.refresh();
    if (active === 'value') value.refresh();
  });
  await Promise.all([loadSettings(), loadLists(), loadGuide()]);
  drawProfileBar();
  showTab(tabFromHash());
  reviewBadge();
  alertBadge();
  setInterval(alertBadge, 120000);
  const setup = await maybeOpenSetup();     // the first start of an empty data folder opens Getting Started
  firstRunNote(setup);
  bus.addEventListener('changed', (e) => { if (e.detail === 'setup') firstRunNote(setup); });
  document.documentElement.dataset.ready = '1';
}

start();
