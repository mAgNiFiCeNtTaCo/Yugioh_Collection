// Talking to the PC from the phone page. Every call is same-origin; nothing is kept by the service worker.

export class ApiError extends Error {
  constructor(status, message, data) {
    super(message);
    this.status = status;        // 0 = the PC did not answer
    this.data = data || null;
  }
}

/** Called when the PC says this phone is not signed in. Set by phone.js. */
export const hooks = { onSignedOut: () => {} };

export async function api(method, path, opts = {}) {
  const headers = Object.assign({}, opts.headers || {});
  let body = opts.body;
  if (opts.json !== undefined) {
    headers['Content-Type'] = 'application/json';
    body = JSON.stringify(opts.json);
  }
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), opts.timeout || 15000);
  let res;
  try {
    res = await fetch(path, { method, headers, body, credentials: 'same-origin', cache: 'no-store', signal: ctl.signal });
  } catch (e) {
    throw new ApiError(0, 'The PC did not answer.');
  } finally {
    clearTimeout(timer);
  }
  let data = null;
  try {
    data = await res.json();
  } catch (e) {
    data = null;
  }
  if (!res.ok) {
    if (res.status === 401 && data && data.login) hooks.onSignedOut();
    throw new ApiError(res.status, (data && data.error) || 'The PC answered with an error.', data);
  }
  return data;
}

export const get = (path, opts) => api('GET', path, opts);
export const post = (path, json, opts) => api('POST', path, Object.assign({ json: json === undefined ? {} : json }, opts || {}));

/** Small DOM builder: h('button', {class: 'btn', onclick: fn}, 'text', child). */
export function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === false || value === null || value === undefined) continue;
    if (key.startsWith('on')) el.addEventListener(key.slice(2), value);
    else if (key === 'class') el.className = value;
    else if (key === 'text') el.textContent = value;
    else if (value === true) el.setAttribute(key, '');
    else el.setAttribute(key, String(value));
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

/** Read and write small per-phone conveniences. The page works without them. */
export function remember(key, value) {
  try {
    if (value === undefined) return JSON.parse(localStorage.getItem('ygocol-phone-' + key));
    localStorage.setItem('ygocol-phone-' + key, JSON.stringify(value));
  } catch (e) {
    // private mode or blocked storage
  }
  return null;
}
