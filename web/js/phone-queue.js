// The upload queue. Photos wait in IndexedDB on the phone until the PC says it has each one, so a lost
// connection or a closed page loses nothing. Every photo has its own id (sent as X-Client-Id): the PC takes
// the same id in only once, so a retry can never double a photo.
//
// Two databases, both version 1 FOR EVER. If the shape ever has to change, add a third database with a new
// name: a phone still running an older saved page cannot open a database a newer page upgraded.
//   ygocol-phone-queue / queue : one line per photo (no bytes)
//   ygocol-phone-pics  / pics  : the photo's bytes, written before its line

const QUEUE_DB = 'ygocol-phone-queue';
const PICS_DB = 'ygocol-phone-pics';
const WAITS = [5, 10, 20, 40, 80, 160, 300];          // seconds between tries

const opened = {};

function open(name, store) {
  if (!opened[name]) {
    opened[name] = new Promise((resolve, reject) => {
      const req = indexedDB.open(name, 1);
      req.onupgradeneeded = () => req.result.createObjectStore(store, { keyPath: 'id' });
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
    opened[name].catch(() => { delete opened[name]; });
  }
  return opened[name];
}

async function run(name, store, mode, work) {
  const db = await open(name, store);
  return new Promise((resolve, reject) => {
    const tx = db.transaction(store, mode);
    const req = work(tx.objectStore(store));
    tx.oncomplete = () => resolve(req ? req.result : undefined);
    tx.onerror = () => reject(tx.error);
    tx.onabort = () => reject(tx.error || new Error('The phone could not save the photo.'));
  });
}

const lines = {
  all: () => run(QUEUE_DB, 'queue', 'readonly', (s) => s.getAll()),
  put: (line) => run(QUEUE_DB, 'queue', 'readwrite', (s) => s.put(line)),
  del: (id) => run(QUEUE_DB, 'queue', 'readwrite', (s) => s.delete(id)),
};
const pics = {
  get: (id) => run(PICS_DB, 'pics', 'readonly', (s) => s.get(id)),
  put: (pic) => run(PICS_DB, 'pics', 'readwrite', (s) => s.put(pic)),
  del: (id) => run(PICS_DB, 'pics', 'readwrite', (s) => s.delete(id)),
  keys: () => run(PICS_DB, 'pics', 'readonly', (s) => s.getAllKeys()),
};

export function newId() {
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
}

/** A tiny picture for the list. The photo itself is sent untouched. */
async function thumb(file) {
  try {
    const bmp = await createImageBitmap(file, { resizeWidth: 96, resizeQuality: 'low' });
    const canvas = document.createElement('canvas');
    canvas.width = bmp.width;
    canvas.height = bmp.height;
    canvas.getContext('2d').drawImage(bmp, 0, 0);
    if (bmp.close) bmp.close();
    return canvas.toDataURL('image/jpeg', 0.6);
  } catch (e) {
    return null;
  }
}

/**
 * The queue. cb: {onChange(lines), onSent(line, answer), onSignedOut(), onNote(text|null)}
 */
export function createQueue(cb) {
  let busy = false;
  let timer = null;
  let paused = false;          // signed out: wait for the owner

  async function list() {
    const all = await lines.all();
    all.sort((a, b) => a.added - b.added);
    return all;
  }

  async function changed() {
    cb.onChange(await list());
  }

  async function add(file, batch) {
    const id = newId();
    const buf = await file.arrayBuffer();
    await pics.put({ id, buf, type: file.type || 'application/octet-stream' });      // bytes first
    await lines.put({
      id, batch, name: file.name || 'photo', size: file.size, added: Date.now(),
      tries: 0, nextTry: 0, error: null, thumb: await thumb(file),
    });
    await changed();
    pump();
    return id;
  }

  async function remove(id) {
    await lines.del(id);
    await pics.del(id);
    await changed();
  }

  async function sendOne(line) {
    const pic = await pics.get(line.id);
    if (!pic) {
      line.error = 'This photo was lost on the phone. Take it again.';
      await lines.put(line);
      return 'next';
    }
    const ctl = new AbortController();
    const kill = setTimeout(() => ctl.abort(), 120000);
    let res;
    try {
      res = await fetch('/api/scan', {
        method: 'POST',
        body: new Blob([pic.buf], { type: pic.type }),
        headers: {
          'Content-Type': pic.type,
          'X-Client-Id': line.id,
          'X-Batch-Id': line.batch,
          'X-Scan-Source': 'phone',
        },
        credentials: 'same-origin',
        cache: 'no-store',
        signal: ctl.signal,
      });
    } catch (e) {
      cb.onNote('unreachable');
      return 'wait';
    } finally {
      clearTimeout(kill);
    }
    let data = null;
    try { data = await res.json(); } catch (e) { data = null; }
    if (res.ok && data && data.scan_id !== undefined && data.scan_id !== null) {
      await lines.del(line.id);          // the PC has it: only now forget it here
      await pics.del(line.id);
      cb.onNote(null);
      cb.onSent(line, data);
      return 'next';
    }
    if (res.status === 401) {
      paused = true;
      cb.onSignedOut();
      return 'stop';
    }
    if (res.status === 400 || res.status === 413 || res.status === 415 || res.status === 422) {
      line.error = (data && data.error) || 'The PC could not use this photo.';
      await lines.put(line);
      return 'next';
    }
    cb.onNote(res.status === 503 ? 'scanner' : 'unreachable');      // 503, 5xx, a proxy error: try again later
    return 'wait';
  }

  async function pump() {
    if (busy || paused) return;
    busy = true;
    clearTimeout(timer);
    try {
      for (;;) {
        const now = Date.now();
        const todo = (await list()).filter((l) => !l.error);
        const line = todo.find((l) => l.nextTry <= now);
        if (!line) {
          if (todo.length) {
            const soonest = Math.min(...todo.map((l) => l.nextTry));
            timer = setTimeout(pump, Math.max(1000, soonest - now));
          }
          break;
        }
        const verdict = await sendOne(line);
        if (verdict === 'wait') {
          // one photo could not go: the others will not either. Push them all back together.
          const wait = WAITS[Math.min(line.tries, WAITS.length - 1)] * 1000;
          for (const l of todo) {
            l.tries = l.id === line.id ? line.tries + 1 : l.tries;
            l.nextTry = Date.now() + wait;
            await lines.put(l);
          }
        }
        await changed();
        if (verdict === 'stop') break;
      }
    } catch (e) {
      timer = setTimeout(pump, 15000);
    } finally {
      busy = false;
    }
  }

  /** Try everything now (back online, the page is shown again, or the owner pressed Send now). */
  async function kick() {
    paused = false;
    try {
      for (const l of await list()) {
        if (!l.error && l.nextTry) {
          l.nextTry = 0;
          await lines.put(l);
        }
      }
    } catch (e) {
      // the next timer tries again
    }
    pump();
  }

  /** Bytes whose line is gone (the page closed between the two writes): free the space. */
  async function tidy() {
    try {
      const known = new Set((await lines.all()).map((l) => l.id));
      for (const id of await pics.keys()) {
        if (!known.has(id)) await pics.del(id);
      }
    } catch (e) {
      // not important
    }
  }

  async function start() {
    if (navigator.storage && navigator.storage.persist) navigator.storage.persist().catch(() => {});
    await tidy();
    await changed();
    pump();
  }

  return { add, remove, list, kick, start };
}
