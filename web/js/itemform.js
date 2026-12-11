// The confirm form: rarity (only what the set code was printed in), edition, condition, costs and the rest.
// Used when adding a card, when confirming a scan and when editing a card.
import { h, clear, price, day, readDollars, centsToInput, today, remember, recall, own } from './dom.js';
import { field, options } from './ui.js';
import { swatch, guideLink } from './guide.js';
import { EDITIONS, EDITION_NAMES, LANGUAGES, CONDITIONS, GRADERS, guideFor, setting, listOptions } from './state.js';
import { profileListId } from './profile.js';

let formCount = 0;

export function lastAdded() {
  const v = recall('lastAdd', {});
  return v && typeof v === 'object' ? v : {};
}

// opts: printings (same set code, one per rarity) or manual (a manual card), item (when editing),
// preselect (printing_id), hints ([{rarity}] best first), edition (a guess to preselect),
// submitLabel, onSubmit(body) (async; its error message is shown in the form), onCancel,
// onPrinting(printing_id or null, product_id or null): told at the start and whenever the rarity or the
// version changes (Review shows that printing's photo).
export function itemForm(opts) {
  const id = 'f' + (++formCount);
  const item = opts.item || null;
  const printings = opts.printings || [];
  const last = lastAdded();
  const start = (key, settingKey, fallback) => {
    if (item) return item[key];
    if (own(last, key) && last[key] != null) return last[key];
    return settingKey ? setting(settingKey, fallback) : fallback;
  };

  // ---- rarity
  const rarityBox = h('div', { class: 'rar-list', role: 'radiogroup', 'aria-label': 'Rarity' });
  let chosen = null;
  const hintOrder = (opts.hints || []).map((x) => x.rarity);
  const ordered = printings.slice().sort((a, b) => {
    const ia = hintOrder.indexOf(a.rarity), ib = hintOrder.indexOf(b.rarity);
    return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib);
  });
  if (opts.preselect != null) chosen = ordered.find((p) => p.printing_id === opts.preselect) || null;
  if (!chosen && item && item.printing_id != null) chosen = ordered.find((p) => p.printing_id === item.printing_id) || null;
  if (!chosen && ordered.length === 1) chosen = ordered[0];
  for (const p of ordered) {
    const g = guideFor(p.rarity);
    const radio = h('input', { type: 'radio', name: id + '-rarity', value: p.printing_id, checked: chosen === p });
    radio.addEventListener('change', () => { chosen = p; fillEditions(); fillVersions(); tellPrinting(); });
    rarityBox.append(h('div', { class: 'rar-opt' },
      h('label', { class: 'rar-pick' }, radio, swatch(p.rarity),
        h('span', { class: 'rar-text' }, h('span', { class: 'rar-name', text: p.rarity }),
          h('span', { class: 'rar-how', text: g ? g.how_to_tell : '' }))),
      guideLink(p.rarity, 'Guide')));
  }
  if (opts.manual) {
    rarityBox.append(h('p', { class: 'note', text: 'Temporary entry: ' + (opts.manual.rarity || 'rarity not set') + '. You can link it to the real card once the set is in the data.' }));
  } else if (ordered.length > 1) {
    rarityBox.append(h('p', { class: 'field-hint', text: 'This set code was printed in ' + ordered.length + ' rarities. Tilt the card under a light and compare.' }));
  }

  // ---- the plain fields
  const edition = h('select', { name: 'edition' });
  function fillEditions() {
    const keep = edition.value;
    // Only the editions the printing has, when known. Before a rarity is picked: those of all the choices.
    const from = chosen ? [chosen] : ordered;
    const sure = from.length > 0 && from.every((p) => Array.isArray(p.editions) && p.editions.length);
    const known = sure ? EDITIONS.filter((e) => from.some((p) => p.editions.includes(e))) : EDITIONS;
    options(edition, known.map((e) => [e, EDITION_NAMES[e]]).concat([['Unknown', 'Unknown']]));
    const want = keep || (item ? item.edition : (opts.edition || (known.length === 1 ? known[0] : last.edition)));
    edition.value = Array.from(edition.options).some((op) => op.value === want) ? want : (known.length === 1 ? known[0] : 'Unknown');
  }
  fillEditions();

  // ---- which version: TCGplayer sells some printings as several products (a reprint run, a stamp, an
  // extended art). Each has its own price, so the owner says which one the card is. null = not picked yet.
  let version = item && item.tcg_product_id != null ? item.tcg_product_id : null;
  const versionBox = h('div', { class: 'ver-list', role: 'radiogroup', 'aria-label': 'Which version is yours' });
  const versionSet = h('fieldset', { class: 'ver-set', hidden: true }, h('legend', { text: 'Which version is yours?' }), versionBox);
  function versions() {
    return chosen && Array.isArray(chosen.products) && chosen.products.length > 1 ? chosen.products : [];
  }
  function versionPrice(p) {
    const rows = (Array.isArray(p.prices) ? p.prices : []).filter((r) => r && (r.market_cents != null || r.low_cents != null));
    if (!rows.length) return 'no price data';
    const words = (r) => (r.market_cents != null ? 'TCGplayer market ' + price(r.market_cents) : 'lowest asking ' + price(r.low_cents)) + (r.as_of ? ' (' + day(r.as_of) + ')' : '');
    const mine = rows.find((r) => r.edition === edition.value);
    if (mine) return words(mine);
    return rows.map((r) => (EDITION_NAMES[r.edition] || r.edition) + ': ' + words(r)).join(' · ');
  }
  function fillVersions() {
    const list = versions();
    versionSet.hidden = list.length === 0;
    clear(versionBox);
    if (!list.length) return;
    if (!list.some((p) => p.product_id === version)) version = null;
    const row = (value, name, side) => {
      const radio = h('input', { type: 'radio', name: id + '-version', value: value == null ? '' : value, checked: version === value });
      radio.addEventListener('change', () => { version = value; tellPrinting(); });
      return h('label', { class: 'ver-opt' }, radio, h('span', { class: 'ver-text' }, h('span', { class: 'ver-name', text: name }), h('span', { class: 'ver-side', text: side })));
    };
    for (const p of list) versionBox.append(row(p.product_id, p.name || 'TCGplayer product ' + p.product_id, (p.set_name || 'set not known') + ' · ' + versionPrice(p)));
    versionBox.append(row(null, 'Not sure yet', 'The price then comes from the first one above, and the card keeps a mark until you pick.'));
    versionBox.append(h('p', { class: 'field-hint', text: 'This set code and rarity was printed more than once (for example a reprint run or an anniversary edition), and the prices differ. Pick the one in your hand.' }));
  }
  fillVersions();
  edition.addEventListener('change', fillVersions);
  function tellPrinting() {
    if (opts.onPrinting) opts.onPrinting(chosen ? chosen.printing_id : null, chosen && versions().length ? version : null);
  }
  tellPrinting();

  const language = options(h('select', { name: 'language' }), LANGUAGES, start('language', 'default_language', 'EN'));
  const condition = options(h('select', { name: 'condition' }), CONDITIONS, start('condition', 'default_condition', 'NM'));
  const quantity = h('input', { type: 'number', name: 'quantity', min: '1', step: '1', inputmode: 'numeric', value: item ? item.quantity : 1 });
  // Every card is in a profile (no "No list"): the chosen profile, else the default, else the first one.
  const lists = listOptions();
  const list = options(h('select', { name: 'list_id' }), lists, '');
  const wantList = !item && profileListId() != null ? profileListId() : start('list_id', 'default_list_id', '');
  if (wantList != null && Array.from(list.options).some((op) => op.value === String(wantList))) list.value = String(wantList);
  else if (lists.length) list.value = lists[0][0];

  const graded = h('input', { type: 'checkbox', name: 'is_graded', checked: item ? !!item.is_graded : false });
  const grader = options(h('select', { name: 'grader' }), GRADERS, item && item.grader ? item.grader : 'PSA');
  const grade = h('input', { type: 'text', name: 'grade', placeholder: '10', maxlength: '8', value: item && item.grade ? item.grade : '' });
  const cert = h('input', { type: 'text', name: 'cert_number', maxlength: '40', value: item && item.cert_number ? item.cert_number : '' });
  const gradedBox = h('div', { class: 'form-row graded-row', hidden: !graded.checked },
    field('Grader', grader), field('Grade', grade), field('Certificate number', cert));
  graded.addEventListener('change', () => { gradedBox.hidden = !graded.checked; });

  const extended = h('input', { type: 'checkbox', name: 'extended_art', checked: item ? !!item.extended_art : false });
  const fake = h('input', { type: 'checkbox', name: 'flagged_fake', checked: item ? !!item.flagged_fake : false });

  const paid = h('input', { type: 'text', name: 'paid', inputmode: 'decimal', placeholder: '0.00', value: item ? centsToInput(item.paid_total_cents) : '' });
  const paidHow = options(h('select', { name: 'paid_how', 'aria-label': 'Is that per copy or the total' }), [['total', 'total'], ['each', 'per copy']], item ? 'total' : (last.paid_how || 'each'));
  const fee = h('input', { type: 'text', name: 'grading_fee', inputmode: 'decimal', placeholder: '0.00', value: item ? centsToInput(item.grading_fee_cents) : '' });
  const ship = h('input', { type: 'text', name: 'grading_ship', inputmode: 'decimal', placeholder: '0.00', value: item ? centsToInput(item.grading_ship_cents) : '' });
  const insurance = h('input', { type: 'text', name: 'insurance', inputmode: 'decimal', placeholder: '0.00', value: item ? centsToInput(item.insurance_cents) : '' });
  const ask = h('input', { type: 'text', name: 'ask', inputmode: 'decimal', placeholder: '0.00', value: item ? centsToInput(item.ask_cents) : '' });
  const acquired = h('input', { type: 'date', name: 'acquired_on', value: item ? (item.acquired_on || '') : today() });
  const notes = h('textarea', { name: 'notes', rows: '2', maxlength: '2000' });
  notes.value = item && item.notes ? item.notes : '';

  const error = h('p', { class: 'form-error', role: 'alert', hidden: true });
  const submit = h('button', { type: 'submit', class: 'btn btn-primary', text: opts.submitLabel || 'Add to collection' });
  const more = h('details', { class: 'form-more', open: !!item },
    h('summary', { text: 'Costs, grading and notes' }),
    h('div', { class: 'form-row' },
      field('What you paid', h('span', { class: 'joined' }, paid, paidHow)),
      field('Date', acquired)),
    h('label', { class: 'tick' }, graded, 'Graded (in a slab)'),
    gradedBox,
    h('div', { class: 'form-row' }, field('Grading fee', fee), field('Grading shipping', ship), field('Insurance', insurance)),
    field('Your asking price (each)', ask, 'What you want for one copy. Shown on the card; it never changes the value.'),
    h('label', { class: 'tick' }, extended, 'Extended art (the picture goes past its frame)'),
    h('label', { class: 'tick' }, fake, 'Flag as fake / proxy'),
    field('Notes', notes));

  const form = h('form', { class: 'item-form', novalidate: true },
    h('fieldset', { class: 'rar-set' }, h('legend', { text: 'Rarity' }), rarityBox),
    versionSet,
    h('div', { class: 'form-row' }, field('Edition', edition), field('Condition', condition), field('Language', language)),
    h('div', { class: 'form-row' }, field('Quantity', quantity), field('Profile', list)),
    more, error,
    h('div', { class: 'form-actions' }, submit,
      opts.onCancel ? h('button', { type: 'button', class: 'btn', text: 'Cancel', onclick: opts.onCancel }) : null,
      h('span', { class: 'field-hint', text: 'Enter confirms.' })));

  function fail(message) {
    error.textContent = message;
    error.hidden = !message;
    return null;
  }

  function cents(input, name) {
    const got = readDollars(input.value);
    if (got.problem) throw new Error(name + ' ' + got.problem);
    return got.cents;
  }

  // Reads the form into the body for POST / PATCH. Returns null (and shows why) when something is wrong.
  function read() {
    fail('');
    const body = {};
    if (opts.manual) body.manual_id = opts.manual.manual_id;
    else if (chosen) body.printing_id = chosen.printing_id;
    else if (item && item.printing_id == null && item.manual_id != null) body.manual_id = item.manual_id;
    else return fail('Pick the rarity first.');
    const q = Number(quantity.value);
    if (!Number.isInteger(q) || q < 1) {
      return fail(item ? 'Quantity must be 1 or more. To remove this card, use Delete.' : 'Quantity must be 1 or more.');
    }
    body.quantity = q;
    body.edition = edition.value;
    body.language = language.value;
    body.condition = condition.value;
    body.list_id = list.value === '' ? null : Number(list.value);
    body.is_graded = graded.checked;
    if (graded.checked) {
      if (!grade.value.trim()) return fail('A graded card needs its grade (for example 10 or 9.5).');
      body.grader = grader.value;
      body.grade = grade.value.trim();
      body.cert_number = cert.value.trim() || null;
    } else {
      body.grader = null; body.grade = null; body.cert_number = null;
    }
    if (versions().length) body.tcg_product_id = version;
    body.extended_art = extended.checked;
    body.flagged_fake = fake.checked;
    body.notes = notes.value.trim() || null;
    body.acquired_on = acquired.value || null;
    try {
      const p = cents(paid, 'What you paid');
      body.paid_total_cents = p == null ? null : (paidHow.value === 'each' ? p * q : p);
      body.grading_fee_cents = cents(fee, 'Grading fee');
      body.grading_ship_cents = cents(ship, 'Grading shipping');
      body.insurance_cents = cents(insurance, 'Insurance');
      body.ask_cents = cents(ask, 'Your asking price');
    } catch (e) {
      more.open = true;
      return fail(e.message);
    }
    return body;
  }

  let busy = false;
  async function send() {
    if (busy) return false;
    const body = read();
    if (!body) return false;
    busy = true;
    submit.disabled = true;
    try {
      await opts.onSubmit(body);
      if (!item) remember('lastAdd', { language: body.language, condition: body.condition, list_id: body.list_id, edition: body.edition, paid_how: paidHow.value });
      return true;
    } catch (err) {
      fail(err && err.message ? err.message : 'Something went wrong.');
      return false;
    } finally {
      busy = false;
      submit.disabled = false;
    }
  }

  form.addEventListener('submit', (e) => { e.preventDefault(); send(); });
  return { el: form, read, send, focus() { (ordered.length > 1 && !chosen ? rarityBox.querySelector('input') : quantity).focus(); }, clear() { clear(form); } };
}
