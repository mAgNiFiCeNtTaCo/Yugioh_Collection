// A small line chart drawn as SVG by hand. points: [{day: 'YYYY-MM-DD', cents: n|null}], oldest first.
import { h, s, price } from './dom.js';

const W = 720, H = 240, L = 64, R = 14, T = 14, B = 30;

function niceMax(v) {
  if (v <= 0) return 100;
  const pow = Math.pow(10, Math.floor(Math.log10(v)));
  for (const m of [1, 2, 2.5, 5, 10]) if (m * pow >= v) return m * pow;
  return 10 * pow;
}

// series: [{name, cls, points}]. opts.estimated marks the whole chart as estimated history.
export function lineChart(series, opts) {
  const o = opts || {};
  const all = [];
  for (const sr of series) for (const p of sr.points) if (p.cents != null) all.push(p);
  const box = h('figure', { class: 'chart' });
  if (all.length < 2) {
    box.append(h('p', { class: 'note note-wait', text: o.empty || 'Not enough history yet to draw a chart. It fills in day by day.' }));
    return box;
  }
  const days = Array.from(new Set(all.map((p) => p.day))).sort();
  const x0 = Date.parse(days[0]), x1 = Date.parse(days[days.length - 1]);
  const span = Math.max(1, x1 - x0);
  const top = niceMax(Math.max(...all.map((p) => p.cents)));
  const px = (d) => L + ((Date.parse(d) - x0) / span) * (W - L - R);
  const py = (c) => T + (1 - c / top) * (H - T - B);
  const svg = s('svg', { class: 'chart-svg' + (o.estimated ? ' chart-estimated' : ''), viewBox: '0 0 ' + W + ' ' + H, role: 'img', 'aria-label': o.label || 'Chart over time' });
  for (let i = 0; i <= 4; i++) {
    const c = (top * i) / 4;
    svg.append(s('line', { class: 'chart-grid', x1: L, x2: W - R, y1: py(c), y2: py(c) }),
      s('text', { class: 'chart-tick', x: L - 6, y: py(c) + 4, 'text-anchor': 'end', text: i === 0 ? '$0' : price(c) }));
  }
  svg.append(s('text', { class: 'chart-tick', x: L, y: H - 8, 'text-anchor': 'start', text: days[0] }),
    s('text', { class: 'chart-tick', x: W - R, y: H - 8, 'text-anchor': 'end', text: days[days.length - 1] }));
  for (const sr of series) {
    const pts = sr.points.filter((p) => p.cents != null);
    if (pts.length < 2) continue;
    svg.append(s('polyline', { class: 'chart-line ' + (sr.cls || ''), points: pts.map((p) => px(p.day).toFixed(1) + ',' + py(p.cents).toFixed(1)).join(' ') }));
    const last = pts[pts.length - 1];
    svg.append(s('circle', { class: 'chart-dot ' + (sr.cls || ''), cx: px(last.day), cy: py(last.cents), r: 3.5 }));
  }
  box.append(svg);
  const legend = h('figcaption', { class: 'chart-legend' });
  for (const sr of series) legend.append(h('span', { class: 'chart-key ' + (sr.cls || ''), text: sr.name }));
  if (o.estimated) legend.append(h('span', { class: 'chart-est-mark', text: 'Estimated history: the cards you hold today at past prices, not what you held then.' }));
  box.append(legend);
  return box;
}
