// The photo check on the phone, before a photo is sent: blurry, too dark, or washed out?
// It never blocks: the Scan tab only asks "Retake" or "Send anyway". Nothing leaves the phone here.
//
// How it looks: the middle 60% of the photo, made smaller by averaging whole blocks of pixels (so every
// browser gets the same numbers), about 600 pixels long. Split into small tiles; in the busiest quarter
// of the tiles (where the print is) it measures how strong the finest detail is in four directions and
// takes the weakest direction: focus blur weakens all four, a moving hand weakens one.
//
// The limits were set on 2026-12-09 from the owner's 13 real photos and blurred, darkened and brightened
// copies of them read by the PC scanner (specs/REPORT-F4.md). tests/test_phone_check.py draws its own.

export const LIMITS = {
  sharpMin: 150,       // below: blurry. The 13 real photos: 388 to 1455. Where the set code stops being read: 40 to 160.
  darkP90Max: 75,      // the brighter parts of the middle are still below this: too dark. Real photos: 159 to 213.
  hazeP05Min: 110,     // even the darkest parts of the middle are above this: washed out. Real photos: 25 to 53.
  blownMax: 0.25,      // more than this share of the middle is pure white (real photos: 0 to 0.02) ...
  blownP05Min: 80,     // ... and the darkest parts are above this: washed out. A small card on a white table
                       // has much pure white around it but keeps its dark parts (68 at most), and is let through.
};

const TARGET = 1000;                  // the photo's long side after averaging
const MIDDLE = 0.2;                   // skip this share on every side
const TILE = 24;
const STRIP_PIXELS = 1200000;         // photo pixels read at a time
const GIVE_UP_MS = 4000;

/** Numbers from a grey picture (Float32Array, w x h, values 0-255), or null when it is too small to say. */
export function measure(g, w, h) {
  const tw = Math.floor((w - 2) / TILE);
  const th = Math.floor((h - 2) / TILE);
  const nt = tw * th;
  if (tw < 2 || th < 2) return null;
  const lap = new Float64Array(nt);
  const dh = new Float64Array(nt);
  const dv = new Float64Array(nt);
  const d1 = new Float64Array(nt);
  const d2 = new Float64Array(nt);
  const lum = new Float64Array(nt);
  for (let ty = 0; ty < th; ty += 1) {
    for (let y = ty * TILE + 1; y < (ty + 1) * TILE + 1; y += 1) {
      const row = y * w;
      for (let tx = 0; tx < tw; tx += 1) {
        const t = ty * tw + tx;
        let sl = 0; let sh = 0; let sv = 0; let s1 = 0; let s2 = 0; let sg = 0;
        for (let x = tx * TILE + 1; x < (tx + 1) * TILE + 1; x += 1) {
          const i = row + x;
          const m = g[i];
          const a = 2 * m - g[i - 1] - g[i + 1];
          const b = 2 * m - g[i - w] - g[i + w];
          const c = 2 * m - g[i - w - 1] - g[i + w + 1];
          const d = 2 * m - g[i - w + 1] - g[i + w - 1];
          sh += a * a; sv += b * b; s1 += c * c; s2 += d * d; sl += (a + b) * (a + b); sg += m;
        }
        lap[t] += sl; dh[t] += sh; dv[t] += sv; d1[t] += s1; d2[t] += s2; lum[t] += sg;
      }
    }
  }
  const order = Array.from({ length: nt }, (_, i) => i).sort((p, q) => (lap[q] - lap[p]) || (p - q));
  const top = Math.max(1, Math.floor(nt / 4));
  let sh = 0; let sv = 0; let s1 = 0; let s2 = 0; let sg = 0;
  for (let n = 0; n < top; n += 1) {
    const t = order[n];
    sh += dh[t]; sv += dv[t]; s1 += d1[t]; s2 += d2[t]; sg += lum[t];
  }
  const count = top * TILE * TILE;
  const raw = Math.min(sh, sv, s1 / 2, s2 / 2) / count;
  const busy = sg / count;
  // a dark photo has weak detail even when it is sharp: judge it as if it had middle brightness
  const lift = busy < 128 ? (128 / Math.max(busy, 16)) ** 2 : 1;

  const hist = new Uint32Array(256);
  for (let i = 0; i < g.length; i += 1) hist[Math.max(0, Math.min(255, Math.round(g[i])))] += 1;
  const at = (share) => {
    let seen = 0;
    for (let v = 0; v < 256; v += 1) {
      seen += hist[v];
      if (seen / g.length >= share) return v;
    }
    return 255;
  };
  let blown = 0;
  for (let v = 250; v < 256; v += 1) blown += hist[v];
  return { sharp: raw * lift, raw, busy, p05: at(0.05), p90: at(0.90), blown: blown / g.length };
}

/** 'bright' | 'dark' | 'blur' | null from the numbers of measure(). */
export function verdict(m) {
  if (!m) return null;
  if (m.p05 > LIMITS.hazeP05Min || (m.blown > LIMITS.blownMax && m.p05 > LIMITS.blownP05Min)) return 'bright';
  if (m.p90 < LIMITS.darkP90Max) return 'dark';
  if (m.sharp < LIMITS.sharpMin) return 'blur';
  return null;
}

/** The middle of a decoded photo as a grey picture: {g, w, h}, or null when the photo is too small. */
export function greyMiddle(bmp) {
  const k = Math.max(1, Math.round(Math.max(bmp.width, bmp.height) / TARGET));
  const gw = Math.floor(bmp.width / k);
  const gh = Math.floor(bmp.height / k);
  const x0 = Math.floor(gw * MIDDLE);
  const y0 = Math.floor(gh * MIDDLE);
  const w = gw - 2 * x0;
  const h = gh - 2 * y0;
  if (w < 2 * TILE + 2 || h < 2 * TILE + 2) return null;
  const g = new Float32Array(w * h);
  const rows = Math.max(1, Math.min(h, Math.floor(STRIP_PIXELS / (w * k * k))));
  const canvas = document.createElement('canvas');
  canvas.width = w * k;
  canvas.height = rows * k;
  const ctx = canvas.getContext('2d', { willReadFrequently: true });
  ctx.imageSmoothingEnabled = false;
  const line = new Float32Array(w);
  const area = k * k;
  for (let r = 0; r < h; r += rows) {
    const n = Math.min(rows, h - r);
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(bmp, x0 * k, (y0 + r) * k, w * k, n * k, 0, 0, w * k, n * k);      // 1 to 1, no resizing
    const px = ctx.getImageData(0, 0, w * k, n * k).data;
    for (let y = 0; y < n; y += 1) {
      line.fill(0);
      for (let sy = 0; sy < k; sy += 1) {
        let i = ((y * k + sy) * w * k) * 4;
        for (let x = 0; x < w; x += 1) {
          let sum = 0;
          for (let sx = 0; sx < k; sx += 1) {
            sum += (px[i] * 77 + px[i + 1] * 150 + px[i + 2] * 29) >> 8;
            i += 4;
          }
          line[x] += sum;
        }
      }
      const out = (r + y) * w;
      for (let x = 0; x < w; x += 1) g[out + x] = line[x] / area;
    }
  }
  canvas.width = 0;                   // give the memory back at once
  canvas.height = 0;
  return { g, w, h };
}

async function look(file) {
  const t0 = performance.now();
  const bmp = await createImageBitmap(file);
  try {
    const grey = greyMiddle(bmp);
    const numbers = grey ? measure(grey.g, grey.w, grey.h) : null;
    return { problem: verdict(numbers), numbers, ms: Math.round(performance.now() - t0) };
  } finally {
    if (bmp.close) bmp.close();
  }
}

/**
 * Check one photo file. Always answers, never throws: {problem: 'blur' | 'dark' | 'bright' | null, numbers, ms}.
 * A photo that cannot be opened here, or a check that fails or takes too long, counts as "no problem":
 * the photo is sent and the PC has the last word.
 */
export async function checkPhoto(file) {
  let timer = null;
  try {
    return await Promise.race([
      look(file),
      new Promise((done) => { timer = setTimeout(() => done({ problem: null, numbers: null, ms: GIVE_UP_MS }), GIVE_UP_MS); }),
    ]);
  } catch (e) {
    return { problem: null, numbers: null, ms: 0 };
  } finally {
    clearTimeout(timer);
  }
}

/** One plain sentence per problem: what is wrong and what to do. */
export const SENTENCES = {
  blur: 'This photo looks blurry: hold the phone still and tap the card to focus.',
  dark: 'This photo looks too dark: use more light, from the side.',
  bright: 'This photo looks washed out: move the light to the side so it does not shine straight onto the card.',
};

const WORDS = { blur: 'blurry', dark: 'too dark', bright: 'washed out' };

/** The one summary line for several photos: "2 of 6 photos look blurry." */
export function summary(problems, total) {
  const kinds = [...new Set(problems)];
  const n = problems.length;
  const what = kinds.length === 1 ? WORDS[kinds[0]] : 'hard to read (' + ['blur', 'dark', 'bright']
    .filter((k) => kinds.includes(k)).map((k) => WORDS[k]).join(', ') + ')';
  return `${n} of ${total} photos ${n === 1 ? 'looks' : 'look'} ${what}.`;
}
