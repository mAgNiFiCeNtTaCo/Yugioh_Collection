// Drawn rarity swatches (CSS only, no card art). Used by the confirm form and the full guide page.
import { h } from './dom.js';

export function slug(rarity) {
  return String(rarity).toLowerCase().replace(/'/g, '').replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '');
}

// A tiny drawn card: name strip, art window, text box. The class decides foil, name colour and pattern.
export function swatch(rarity, big) {
  return h('span', { class: 'sw sw-' + slug(rarity) + (big ? ' sw-big' : ''), role: 'img', 'aria-label': 'Drawing of how ' + rarity + ' looks' },
    h('span', { class: 'sw-name', text: 'NAME' }),
    h('span', { class: 'sw-art' }),
    h('span', { class: 'sw-box' }),
    h('span', { class: 'sw-over' }));
}

export function guideLink(rarity, text) {
  return h('a', { class: 'guide-link', href: '/guide/index.html#' + slug(rarity), target: '_blank', rel: 'noopener', text: text || 'Full guide' });
}
