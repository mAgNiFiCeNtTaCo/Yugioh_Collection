// Things several screens share: fixed word lists, settings, the owner's lists, the rarity guide text.
import { get } from './api.js';
import { listOf, own } from './dom.js';

export const EDITIONS = ['1st Edition', 'Unlimited', 'Limited'];
export const EDITION_NAMES = { '1st Edition': '1st Edition', 'Unlimited': 'Unlimited', 'Limited': 'Limited Edition', 'Unknown': 'Unknown' };
export const LANGUAGES = [['EN', 'English'], ['JP', 'Japanese'], ['AE', 'Asian-English'], ['FR', 'French'], ['DE', 'German'],
  ['IT', 'Italian'], ['PT', 'Portuguese'], ['SP', 'Spanish'], ['KR', 'Korean']];
export const CONDITIONS = [['NM', 'Near Mint (NM)'], ['LP', 'Lightly Played (LP)'], ['MP', 'Moderately Played (MP)'],
  ['HP', 'Heavily Played (HP)'], ['DMG', 'Damaged (DMG)']];
export const GRADERS = ['PSA', 'BGS', 'CGC', 'SGC', 'Other'];
export const PLATFORMS = ['Whatnot', 'TCGplayer', 'eBay', 'In person', 'Other'];
export const KINDS = ['Monster', 'Spell', 'Trap'];
export const FRAMES = [['fusion', 'Fusion'], ['synchro', 'Synchro'], ['xyz', 'Xyz'], ['link', 'Link'], ['ritual', 'Ritual'], ['pendulum', 'Pendulum']];
export const RARITIES = ['Common', 'Short Print', 'Super Short Print', 'Rare', 'Super Rare', 'Ultra Rare', 'Secret Rare',
  'Ultimate Rare', 'Ghost Rare', 'Starlight Rare', 'Quarter Century Secret Rare', "Collector's Rare", 'Prismatic Secret Rare',
  'Prismatic Ultimate Rare', "Prismatic Collector's Rare", 'Platinum Rare', 'Platinum Secret Rare', 'Gold Rare',
  'Gold Secret Rare', 'Premium Gold Rare', 'Ghost/Gold Rare', 'Mosaic Rare', 'Shatterfoil Rare', 'Starfoil Rare',
  'Duel Terminal Normal Parallel Rare', 'Duel Terminal Rare Parallel Rare', 'Duel Terminal Super Parallel Rare',
  'Duel Terminal Ultra Parallel Rare', 'Normal Parallel Rare', 'Super Parallel Rare', 'Ultra Parallel Rare',
  "Ultra Pharaoh's Rare", "Secret Pharaoh's Rare", 'Extra Secret Rare', 'Ultra Secret Rare', '10000 Secret Rare',
  'Grand Master Rare',
  'Emblazoned Ultra Rare', 'Emblazoned Secret Rare', '20th Secret Rare', 'Millennium Rare',
  'Millennium Ultra Rare', 'Holographic Parallel Rare', 'Extra Secret Parallel Rare', 'Kaiba Corporation Common'];

export const store = {
  settings: {},
  settingsReady: false,
  lists: [],
  guide: {},        // rarity name -> guide entry (own-property lookups only)
};

export function setting(key, fallback) {
  return own(store.settings, key) && store.settings[key] != null ? store.settings[key] : fallback;
}

export function guideFor(rarity) {
  return own(store.guide, rarity) ? store.guide[rarity] : null;
}

export async function loadSettings() {
  try {
    const s = await get('/api/settings');
    store.settings = s && typeof s === 'object' ? (own(s, 'settings') && typeof s.settings === 'object' ? s.settings : s) : {};
    store.settingsReady = true;
  } catch (e) {
    store.settingsReady = false;
  }
  return store.settings;
}

export async function loadLists() {
  try {
    store.lists = listOf(await get('/api/lists'), 'lists');
  } catch (e) {
    /* keep what we had */
  }
  return store.lists;
}

export async function loadGuide() {
  try {
    const rows = listOf(await get('/guide/rarities.json'), 'rarities');
    const guide = Object.create(null);
    for (const row of rows) if (row && typeof row.rarity === 'string') guide[row.rarity] = row;
    store.guide = guide;
  } catch (e) {
    /* the confirm form still works without the guide lines */
  }
  return store.guide;
}

export function listOptions(emptyLabel) {
  const out = emptyLabel === undefined ? [] : [['', emptyLabel]];
  for (const l of store.lists) out.push([String(l.list_id), l.name]);
  return out;
}
