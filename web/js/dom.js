// Small helpers for building the page without innerHTML. Text always goes in through textContent.

const BOOL_PROPS = new Set(['checked', 'disabled', 'selected', 'multiple', 'hidden', 'required', 'readOnly', 'open']);

function append(el, kids) {
  for (const kid of kids) {
    if (kid == null || kid === false) continue;
    if (Array.isArray(kid)) append(el, kid);
    else if (kid instanceof Node) el.appendChild(kid);
    else el.appendChild(document.createTextNode(String(kid)));
  }
}

function setAttrs(el, attrs) {
  let value;
  for (const key of Object.keys(attrs)) {
    const v = attrs[key];
    if (v == null) continue;
    if (key === 'class') el.setAttribute('class', v);
    else if (key === 'text') el.textContent = String(v);
    else if (key === 'value') value = v;
    else if (key === 'data') { for (const d of Object.keys(v)) el.dataset[d] = String(v[d]); }
    else if (key.startsWith('on') && typeof v === 'function') el.addEventListener(key.slice(2), v);
    else if (BOOL_PROPS.has(key)) el[key] = !!v;
    else if (v === false) continue;
    else el.setAttribute(key, v === true ? '' : String(v));
  }
  return value;
}

export function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  const value = attrs ? setAttrs(el, attrs) : undefined;
  append(el, kids);
  if (value !== undefined) el.value = String(value);
  return el;
}

export function s(tag, attrs, ...kids) {
  const el = document.createElementNS('http://www.w3.org/2000/svg', tag);
  if (attrs) setAttrs(el, attrs);
  append(el, kids);
  return el;
}

export function clear(el) {
  while (el.firstChild) el.removeChild(el.firstChild);
  return el;
}

export function fill(el, ...kids) {
  clear(el);
  append(el, kids);
  return el;
}

export function own(obj, key) {
  return obj != null && Object.prototype.hasOwnProperty.call(obj, key);
}

// A list out of an answer that may be the list itself or an object holding it under one of the keys.
export function listOf(answer, ...keys) {
  if (Array.isArray(answer)) return answer;
  for (const key of keys) {
    if (own(answer, key) && Array.isArray(answer[key])) return answer[key];
  }
  return [];
}

function dollars(cents) {
  const n = Math.abs(Math.trunc(cents));
  const whole = Math.floor(n / 100).toLocaleString('en-US');
  const part = String(n % 100).padStart(2, '0');
  return (cents < 0 ? '-$' : '$') + whole + '.' + part;
}

// Costs and other amounts the owner typed in: 0 is a real amount here.
export function money(cents) {
  if (cents == null || !Number.isFinite(Number(cents))) return 'not entered';
  return dollars(Number(cents));
}

export const NO_PRICE = 'no price data';

// Prices, estimates and values: no data is written as words, never as $0.
export function price(cents) {
  if (cents == null || !Number.isFinite(Number(cents)) || Number(cents) <= 0) return NO_PRICE;
  return dollars(Number(cents));
}

// Gains can be negative or zero; null means it cannot be worked out.
export function gain(cents) {
  if (cents == null || !Number.isFinite(Number(cents))) return 'not known';
  const n = Number(cents);
  return (n > 0 ? '+' : '') + dollars(n);
}

// Typed money. The rules are the same as ygocol/money.py (the CSV import uses those):
//   12.50  12  .5  $1,234.50  1,234      US spelling
//   12,50  1.234,50                      decimal comma, only with exactly two digits after it
//   12,5   1.234   1e3   -5   12.505     not read: the page will not guess
// readDollars(text) -> { cents } ('' gives cents null) or { problem: 'a plain sentence part' }.
export function readDollars(text) {
  const raw = String(text == null ? '' : text).trim();
  const shown = '"' + raw.slice(0, 40) + '"';
  let t = raw.replace(/[\s ]/g, '');
  const negative = /^\$?[-(]/.test(t) || t.endsWith('-');
  t = t.replace(/^[-(]+/, '').replace(/[-)]+$/, '');
  if (t.startsWith('$')) t = t.slice(1).replace(/^-/, '');
  else if (t.endsWith('$')) t = t.slice(0, -1);
  if (t === '') return { cents: null };
  const show = (c) => Math.floor(c / 100).toLocaleString('en-US') + '.' + String(c % 100).padStart(2, '0');
  const plain = (c) => show(c).replace(/,/g, '');
  let number;
  if (/^(\d+(\.\d{1,2})?|\.\d{1,2})$/.test(t)) number = t;
  else if (/^\d{1,3}(,\d{3})+(\.\d{1,2})?$/.test(t)) number = t.replace(/,/g, '');
  else if (/^\d+,\d{2}$/.test(t)) number = t.replace(',', '.');
  else if (/^\d{1,3}(\.\d{3})+,\d{2}$/.test(t)) number = t.replace(/\./g, '').replace(',', '.');
  else if (/^\d{1,3}(\.\d{3})+$/.test(t)) {
    const whole = Number(t.replace(/\./g, '')) * 100;
    return { problem: shown + ' could mean ' + show(whole) + ' or a number with three digits after the point, and the app will not guess. Type it like ' + plain(whole) + '.' };
  } else if (/^\d+,\d$/.test(t)) {
    const [head, tail] = t.split(',');
    const small = Number(head) * 100 + Number(tail) * 10;
    return { problem: shown + ' could mean ' + show(small) + ' or ' + show(Number(head + tail) * 100) + ', and the app will not guess. Type it like ' + plain(small) + '.' };
  } else if (/^\d+\.\d{3,}$/.test(t)) {
    return { problem: shown + ' has more than two digits after the point. Type it like 12.50.' };
  } else {
    return { problem: shown + ' is not an amount of money. Type it like 12.50.' };
  }
  if (negative) return { problem: shown + ' is negative. An amount cannot be negative.' };
  const [whole, part] = number.split('.');
  const cents = Number(whole || '0') * 100 + Number((part || '').padEnd(2, '0') || '0');
  if (!Number.isSafeInteger(cents) || cents > 10000000000) return { problem: shown + ' is too large. Check the number.' };
  return { cents };
}

// Typed dollars to whole cents without floating point. '' -> null, anything not read -> NaN.
export function parseDollars(text) {
  const got = readDollars(text);
  return got.problem ? NaN : got.cents;
}

// The sentence for a money box that was not read: 'The paid amount "12,5" could mean 12.50 or 125.00, ...'
export function moneyProblem(label, text) {
  const got = readDollars(text);
  return got.problem ? label + ' ' + got.problem : '';
}

export function centsToInput(cents) {
  if (cents == null) return '';
  const n = Math.abs(Math.trunc(Number(cents)));
  return Math.floor(n / 100) + '.' + String(n % 100).padStart(2, '0');
}

export function today() {
  const d = new Date();
  return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
}

export function day(text) {
  return text ? String(text).slice(0, 10) : '';
}

export function count(n, one, many) {
  const v = Number(n) || 0;
  return v.toLocaleString('en-US') + ' ' + (v === 1 ? one : (many || one + 's'));
}

export function pct(value) {
  if (value == null || !Number.isFinite(Number(value))) return '';
  const n = Number(value);
  return (n > 0 ? '+' : '') + n.toFixed(1) + '%';
}

export function remember(key, value) {
  try { localStorage.setItem('ygocol.' + key, JSON.stringify(value)); } catch (e) { /* storage may be off */ }
}

export function recall(key, fallback) {
  try {
    const raw = localStorage.getItem('ygocol.' + key);
    return raw == null ? fallback : JSON.parse(raw);
  } catch (e) {
    return fallback;
  }
}
