// Profiles: the owner's lists, as a row of buttons under the tabs. One click switches the Collection and
// Value tabs to that list, and new cards go into it. "All cards" only shows everything: a card added
// then goes into the default profile, else the first one (every card is in a profile, owner's rule 2026-12-11).
// The choice is kept in this browser (localStorage), so it is still there after a restart.
import { h, fill, remember, recall } from './dom.js';
import { post } from './api.js';
import { bus, modal, field } from './ui.js';
import { store, loadLists } from './state.js';

// The list_id of the chosen profile as a string, or '' for all cards. A list that no longer exists counts as ''.
export function activeProfile() {
  const id = String(recall('profile', '') || '');
  return id && store.lists.some((l) => String(l.list_id) === id) ? id : '';
}

// The chosen profile as a number for the server, or null.
export function profileListId() {
  const id = activeProfile();
  return id ? Number(id) : null;
}

// The profile a card added under All cards goes into: the default profile setting, else the first one.
function homeName() {
  const pref = store.settings && store.settings.default_list_id;
  const hit = store.lists.find((l) => l.list_id === pref) || store.lists[0];
  return hit ? hit.name : '';
}

export function setProfile(id) {
  const next = id ? String(id) : '';
  if (next === activeProfile()) return;
  remember('profile', next);
  drawProfileBar();
  bus.dispatchEvent(new CustomEvent('profile', { detail: next }));
}

function newProfile() {
  const name = h('input', { type: 'text', maxlength: '40', placeholder: 'e.g. For sale', 'aria-label': 'Name of the new profile' });
  modal('New profile', h('div', {}, field('Name', name),
    h('p', { class: 'field-hint', text: 'A profile is one of your lists. Cards added while it is chosen go into it.' })), [
    { label: 'Cancel' },
    { label: 'Make profile', primary: true, action: async () => {
      if (!name.value.trim()) return false;
      const made = await post('/api/lists', { name: name.value.trim() });   // a refusal shows in the dialog
      await loadLists();
      if (made && made.list_id != null) remember('profile', String(made.list_id));
      drawProfileBar();
      bus.dispatchEvent(new CustomEvent('profile', { detail: activeProfile() }));
      return true;
    } },
  ]);
  setTimeout(() => name.focus(), 0);
}

export function drawProfileBar() {
  const bar = document.getElementById('profile-bar');
  if (!bar) return;
  const on = activeProfile();
  const btn = (id, label, title) => h('button', {
    type: 'button', class: 'seg-btn' + (on === id ? ' on' : ''), 'data-profile': id, text: label, title,
    'aria-pressed': on === id ? 'true' : 'false', onclick: () => setProfile(id),
  });
  fill(bar,
    h('span', { class: 'profile-label', text: 'Profile' }),
    h('span', { class: 'seg', role: 'group', 'aria-label': 'Profiles' },
      btn('', 'All cards', 'Show every card. Cards added now go into ' + (homeName() || 'your first profile')),
      store.lists.map((l) => btn(String(l.list_id), l.name, 'Show only ' + l.name))),
    h('button', { type: 'button', class: 'btn btn-small', id: 'profile-new', text: '+ New profile', onclick: newProfile }));
  bar.hidden = false;
}
