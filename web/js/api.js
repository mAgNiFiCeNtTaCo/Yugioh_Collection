// Talks to the app on this PC. Same origin only: no other address is ever requested.

export class ApiError extends Error {
  constructor(status, message, notReady) {
    super(message);
    this.status = status;
    this.notReady = notReady;
  }
}

export function qs(params) {
  if (!params) return '';
  const parts = [];
  for (const key of Object.keys(params)) {
    const v = params[key];
    if (v == null || v === '') continue;
    parts.push(encodeURIComponent(key) + '=' + encodeURIComponent(String(v)));
  }
  return parts.length ? '?' + parts.join('&') : '';
}

export async function api(method, path, body, opts) {
  const o = opts || {};
  const init = { method, headers: {}, cache: 'no-store' };
  if (o.raw !== undefined) {
    init.body = o.raw;
    init.headers['Content-Type'] = o.type || 'application/octet-stream';
    if (o.headers) for (const k of Object.keys(o.headers)) init.headers[k] = o.headers[k];
  } else if (body !== undefined && body !== null) {
    init.body = JSON.stringify(body);
    init.headers['Content-Type'] = 'application/json';
  }
  let res;
  try {
    res = await fetch(path, init);
  } catch (e) {
    throw new ApiError(0, 'The app on this PC is not answering. Check that it is still running.', false);
  }
  const text = await res.text();
  let data = null;
  if (text) {
    try { data = JSON.parse(text); } catch (e) { data = null; }
  }
  if (!res.ok) {
    const said = data && typeof data.error === 'string' ? data.error : '';
    const notReady = res.status === 404 || res.status === 501 || res.status === 503;
    const fallback = notReady ? 'This part is not ready yet.' : 'Something went wrong (error ' + res.status + ').';
    throw new ApiError(res.status, said || fallback, notReady);
  }
  return data;
}

export const get = (path, params) => api('GET', path + qs(params));
export const post = (path, body) => api('POST', path, body === undefined ? {} : body);
export const patch = (path, body) => api('PATCH', path, body);
export const put = (path, body) => api('PUT', path, body);
export const del = (path) => api('DELETE', path);
export const postRaw = (path, raw, type, headers) => api('POST', path, undefined, { raw, type, headers });
