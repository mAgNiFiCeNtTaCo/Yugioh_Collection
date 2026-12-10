// The full rarity guide page. Text comes from rarities.json; the pictures are CSS drawings.
import { h, fill, own } from '../js/dom.js';
import { swatch, slug } from '../js/guide.js';

const PAIRS = [
  ['Secret, Prismatic Secret or Quarter Century Secret', 'Look at the direction of the foil lines in the picture, then at the text box.',
    [['Secret Rare', 'Lines run diagonally. Foil in the picture only.'],
      ['Prismatic Secret Rare', 'Lines make a square grid: up-down and left-right.'],
      ['Quarter Century Secret Rare', 'Foil over the whole card, champagne-gold name, and the 25th watermark in the text box.']]],
  ['Ultra or Ultimate', 'Both have a gold name. Run a finger over the picture.',
    [['Ultra Rare', 'Smooth foil picture. Flat to the touch.'],
      ['Ultimate Rare', 'The picture, its border, the Attribute and the Level stars are embossed: you can feel the relief. It can look dull in a flat photo.']]],
  ['Starlight, Quarter Century Secret or Platinum Secret', 'All three have foil over the whole card. Look at the pattern, the colour tone and the text box.',
    [['Starlight Rare', 'Square grid over the whole card. Newer ones have a rainbow foil outer border.'],
      ['Quarter Century Secret Rare', 'Diagonal lines, champagne-gold name, the 25th watermark in the text box.'],
      ['Platinum Secret Rare', 'Diagonal lines in a platinum (silver-white) tone instead of rainbow.']]],
  ['Common, Rare or Super', 'Look at the name first, then the picture.',
    [['Common', 'Black name, nothing shines.'],
      ['Rare', 'Silver (or bronze-like) name, picture not foil.'],
      ['Super Rare', 'Plain name, foil picture.']]],
];

function row(label, text) {
  return [h('dt', { text: label }), h('dd', { text: text || 'not known' })];
}

async function start() {
  let rows = [];
  try {
    const res = await fetch('/guide/rarities.json', { cache: 'no-store' });
    rows = await res.json();
  } catch (e) {
    const n = document.getElementById('guide-note');
    n.textContent = 'The guide text could not be loaded.';
    n.hidden = false;
    return;
  }
  const by = Object.create(null);
  for (const r of rows) by[r.rarity] = r;

  fill(document.getElementById('pairs'), PAIRS.map(([title, how, cards]) =>
    h('section', { class: 'pair' }, h('h3', { text: title }), h('p', { class: 'muted', text: how }),
      h('div', { class: 'pair-row' }, cards.map(([rarity, words]) =>
        h('div', { class: 'pair-card' }, swatch(rarity, true), h('strong', { text: rarity }), h('span', { text: words })))))));

  fill(document.getElementById('all'), rows.map((r) =>
    h('article', { class: 'guide-card', id: slug(r.rarity) }, swatch(r.rarity, true),
      h('div', null, h('h3', { text: r.rarity }), h('p', { text: r.how_to_tell }),
        h('dl', null, row('Name', r.name_foil), row('Foil', r.art_foil), row('Pattern', r.pattern),
          row('Mixed up with', (r.confused_with || []).filter((x) => own(by, x)).join(', ') || 'nothing in particular')),
        r.confirmed === false ? h('p', { class: 'guide-unsure', text: 'This description was not checked in the research. Go by the set code and compare with the card.' }) : null))));

  if (location.hash) {
    const target = document.getElementById(decodeURIComponent(location.hash.slice(1)));
    if (target) target.scrollIntoView();
  }
}

start();
