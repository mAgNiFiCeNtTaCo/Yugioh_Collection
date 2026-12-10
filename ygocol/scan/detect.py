"""Find the cards in a photo and straighten them.

Adapted from the card finder of the Whatnot_Overlays project (MIT licence, same owner): its edge map,
per-side straight-line fit, card-shape checks and grow-to-the-outer-edge step are kept. Changed here: no
on-screen guide box, the whole photo is searched on a copy about 1080 px long and the corners are mapped
back to the full photo, several cards are returned (a binder page, loose cards on a table), and a toploader
around a card is told apart from the card inside it.
"""
from __future__ import annotations

import cv2
import numpy as np

CARD_ASPECT = 59.0 / 86.0          # width / height of a Yu-Gi-Oh! card (0.686)
SMALL_W, SMALL_H = 420, 612        # the straightened copy used for matching
LARGE_W = 1200                     # the straightened copy used for reading text (card width, at most)
WORK_LONG = 1080                   # the finder was tuned at this size: search a copy this long
ASPECT_TOLERANCE = 0.11            # how far from 0.686 a found shape may be (covers a 25 degree tilt)
MIN_AREA_SHARE = 0.010             # a card must cover at least this share of the photo
MAX_AREA_SHARE = 0.92
MAX_CARDS = 20


def order_corners(pts):
    """Four points -> clockwise on screen starting at the top-left one (smallest x + y)."""
    pts = np.asarray(pts, np.float32).reshape(4, 2)
    centre = pts.mean(axis=0)
    ang = np.arctan2(pts[:, 1] - centre[1], pts[:, 0] - centre[0])
    pts = pts[np.argsort(ang)]                     # image y points down, so rising angle is clockwise
    start = int(np.argmin(pts.sum(axis=1)))
    return np.roll(pts, -start, axis=0)


def _sides(q):
    width = (np.linalg.norm(q[1] - q[0]) + np.linalg.norm(q[2] - q[3])) / 2
    height = (np.linalg.norm(q[3] - q[0]) + np.linalg.norm(q[2] - q[1])) / 2
    return float(width), float(height)


def portrait_corners(quad):
    """Corners as top-left, top-right, bottom-right, bottom-left of the CARD (short sides are top and
    bottom). Which short side is the top is a guess (the upper one in the photo; for a card lying sideways
    the left one): the picture match later says whether the card is upside-down."""
    q = order_corners(quad)
    w, h = _sides(q)
    if w > h:                                      # first edge is a long side: start one corner later
        q = np.roll(q, -1, axis=0)
    top_mid, bottom_mid = (q[0] + q[1]) / 2, (q[2] + q[3]) / 2
    if (top_mid[1], top_mid[0]) > (bottom_mid[1], bottom_mid[0]) and abs(top_mid[1] - bottom_mid[1]) > 1e-3:
        q = np.roll(q, -2, axis=0)
    elif abs(top_mid[1] - bottom_mid[1]) <= 1e-3 and top_mid[0] > bottom_mid[0]:
        q = np.roll(q, -2, axis=0)
    return q.astype(np.float32)


def card_width_px(quad) -> float:
    """Width of the found card in photo pixels (its short side)."""
    w, h = _sides(order_corners(quad))
    return min(w, h)


def warp(image, quad, out_w=SMALL_W, out_h=SMALL_H, flip=False):
    """Straighten the card to out_w x out_h, portrait. flip=True turns it by 180 degrees."""
    q = portrait_corners(quad)
    if flip:
        q = np.roll(q, -2, axis=0)
    dst = np.array([[0, 0], [out_w - 1, 0], [out_w - 1, out_h - 1], [0, out_h - 1]], np.float32)
    m = cv2.getPerspectiveTransform(q, dst)
    interp = cv2.INTER_AREA if card_width_px(quad) > 1.5 * out_w else cv2.INTER_LINEAR
    return cv2.warpPerspective(image, m, (out_w, out_h), flags=interp, borderMode=cv2.BORDER_REPLICATE)


def large_size(quad):
    """(width, height) of the text-reading copy: the card's own width in the photo, 420 to 1,200 px."""
    w = int(max(SMALL_W, min(LARGE_W, round(card_width_px(quad)))))
    return w, int(round(w / CARD_ASPECT))


# ------------------------------------------------------------------ one outline -> a clean four-sided shape

def _fit_side(pts, a, b, rng):
    """Best straight line through the outline points along side a->b, or None if too little of that side
    is visible. RANSAC, so a thumb's curve is outvoted by the card's straight edge."""
    d = b - a
    length = float(np.linalg.norm(d))
    if length < 1:
        return None
    u = d / length
    n = np.array([-u[1], u[0]], np.float32)
    rel = pts - a
    along, across = rel @ u, rel @ n
    band = pts[(along > -0.05 * length) & (along < 1.05 * length) & (np.abs(across) < 0.12 * length)]
    need = max(15, int(0.3 * length))
    if len(band) < need:
        return None
    if len(band) > 600:
        band = band[:: len(band) // 600 + 1]
        need = min(need, int(0.6 * len(band)))
    tol = 2.5
    i = rng.integers(0, len(band), 60)
    j = rng.integers(0, len(band), 60)
    v = band[j] - band[i]
    vl = np.linalg.norm(v, axis=1)
    ok = (vl >= 0.15 * length) & (np.abs(v @ u) >= 0.96 * np.maximum(vl, 1e-6))
    if not ok.any():
        return None
    i, v, vl = i[ok], v[ok], vl[ok]
    normals = np.stack([-v[:, 1], v[:, 0]], axis=1) / vl[:, None]
    dist = np.abs((band[None, :, :] - band[i][:, None, :]) @ normals[:, :, None])[..., 0]
    counts = (dist < tol).sum(axis=1)
    k = int(np.argmax(counts))
    if counts[k] < need:
        return None
    vx, vy, x0, y0 = cv2.fitLine(band[dist[k] < tol], cv2.DIST_HUBER, 0, 0.01, 0.01).ravel()
    return np.array([x0, y0], np.float32), np.array([vx, vy], np.float32)


def _cross_lines(lines):
    corners = []
    for i in range(4):
        (p1, d1), (p2, d2) = lines[i - 1], lines[i]
        m = np.array([d1, -d2], np.float32).T
        if abs(float(np.linalg.det(m))) < 1e-6:
            return None
        t, _ = np.linalg.solve(m, p2 - p1)
        corners.append(p1 + t * d1)
    return np.array(corners, np.float32)


def _refine_edges(pts, quad):
    """Re-fit each side of a rough quad as a straight line; corners = line crossings.
    Returns (corners, number of sides found as straight lines)."""
    rng = np.random.default_rng(0)
    lines, straight = [], 0
    for i in range(4):
        a, b = quad[i], quad[(i + 1) % 4]
        fit = _fit_side(pts, a, b, rng)
        if fit is None:
            d = b - a
            lines.append((a, d / max(float(np.linalg.norm(d)), 1e-6)))
        else:
            lines.append(fit)
            straight += 1
    corners = _cross_lines(lines)
    if corners is None:
        return quad, 0
    w, h = _sides(quad)
    if float(np.abs(corners - quad).max()) > 0.2 * max(w, h):   # refinement went wild: keep the rough quad
        return quad, 0
    return corners, straight


def _card_shaped(q):
    """A card in a photo stays close to a rectangle: corners within 25 degrees of square, opposite sides
    within 25% of each other and within 15 degrees of parallel."""
    for i in range(4):
        v1, v2 = q[i - 1] - q[i], q[(i + 1) % 4] - q[i]
        cos = float(v1 @ v2) / (float(np.linalg.norm(v1) * np.linalg.norm(v2)) + 1e-6)
        if abs(cos) > 0.42:
            return False
    side = [float(np.linalg.norm(q[(i + 1) % 4] - q[i])) for i in range(4)]
    if min(side) <= 0:
        return False
    if min(side[0], side[2]) / max(side[0], side[2]) <= 0.75 or min(side[1], side[3]) / max(side[1], side[3]) <= 0.75:
        return False
    for i in (0, 1):
        v1, v2 = q[i + 1] - q[i], q[(i + 3) % 4] - q[(i + 2) % 4]
        cos = abs(float(v1 @ v2)) / (float(np.linalg.norm(v1) * np.linalg.norm(v2)) + 1e-6)
        if cos < 0.966:
            return False
    return True


def _edge_map(gray, boost):
    """Edges of a grey picture. boost=True lifts local contrast first, which brings out a dark card frame
    (Xyz, Fusion, Trap) against a dark sleeve or table."""
    if boost:
        lum = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8)).apply(gray)
        return cv2.Canny(cv2.GaussianBlur(lum, (5, 5), 0), 30, 90)
    blurred = cv2.GaussianBlur(gray, (5, 5), 0)
    median = float(np.median(blurred[::4, ::4]))
    return cv2.Canny(blurred, int(max(10, 0.66 * median)), int(min(255, max(40, 1.33 * median))))


def _side_support(dil, a, b):
    """Share of the middle 80% of segment a-b that lies on an edge."""
    n = max(12, int(np.linalg.norm(b - a) / 4))
    ts = np.linspace(0.1, 0.9, n)[:, None]
    pts = (a[None, :] * (1 - ts) + b[None, :] * ts).round().astype(int)
    h, w = dil.shape
    ok = (pts[:, 0] >= 0) & (pts[:, 0] < w) & (pts[:, 1] >= 0) & (pts[:, 1] < h)
    hit = np.zeros(len(pts), bool)
    hit[ok] = dil[pts[ok, 1], pts[ok, 0]] > 0
    return float(hit.mean())


def _offset_support(dil, a, b, n, offsets):
    """_side_support of segment a-b shifted outwards by each offset, computed together."""
    if len(offsets) == 0:
        return np.zeros(0)
    count = max(12, int(np.linalg.norm(b - a) / 4))
    ts = np.linspace(0.1, 0.9, count, dtype=np.float32)[:, None]
    base = a[None, :] * (1 - ts) + b[None, :] * ts
    pts = (base[None, :, :] + offsets[:, None, None] * n[None, None, :]).round().astype(int)
    h, w = dil.shape
    ok = (pts[..., 0] >= 0) & (pts[..., 0] < w) & (pts[..., 1] >= 0) & (pts[..., 1] < h)
    hit = np.zeros(pts.shape[:2], bool)
    hit[ok] = dil[pts[..., 1][ok], pts[..., 0][ok]] > 0
    return hit.mean(axis=1)


def _quad_from_contour(c, edges, filled=False):
    """A card-shaped quad from one outline, or None. Returns (quad, method, aspect, support)."""
    hull = cv2.convexHull(c)
    hull_area = cv2.contourArea(hull)
    area = cv2.contourArea(c)
    if hull_area <= 0 or area / hull_area < 0.6:
        return None
    rough = cv2.approxPolyN(hull, 4, ensure_convex=True).reshape(4, 2).astype(np.float32)
    quad, straight = _refine_edges(c.reshape(-1, 2).astype(np.float32), order_corners(rough))
    q = order_corners(quad)
    qw, qh = _sides(q)
    if min(qw, qh) <= 0 or not _card_shaped(q):
        return None
    aspect = min(qw, qh) / max(qw, qh)
    if abs(aspect - CARD_ASPECT) > ASPECT_TOLERANCE:
        return None
    if filled:
        support = 0.8
    else:
        sup = [_side_support(edges, q[i], q[(i + 1) % 4]) for i in range(4)]
        if min(sup) < 0.3 or sum(sup) / 4 < 0.55:
            return None
        support = sum(sup) / 4
    return q, ("edges" if straight == 4 else "box"), float(aspect), float(support)


def _quads(edges, img_area, close):
    """Every card-shaped outline in an edge map. close = how hard to bridge gaps."""
    edges = cv2.dilate(edges, np.ones((3, 3), np.uint8), iterations=close)
    contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
    out = []
    for c in contours:
        area = cv2.contourArea(c)
        if area < MIN_AREA_SHARE * img_area or area > MAX_AREA_SHARE * img_area:
            continue
        found = _quad_from_contour(c, edges)
        if found is not None:
            out.append(_candidate(*found))
    return out


def _mask_quads(small, img_area):
    """Fallback when no edge outline closed: cards as blobs that differ from the table's colour."""
    lab = cv2.cvtColor(cv2.GaussianBlur(small, (7, 7), 0), cv2.COLOR_BGR2LAB).astype(np.float32)
    h, w = lab.shape[:2]
    border = np.concatenate([lab[:12].reshape(-1, 3), lab[-12:].reshape(-1, 3),
                             lab[:, :12].reshape(-1, 3), lab[:, -12:].reshape(-1, 3)])
    dist = np.linalg.norm(lab - np.median(border, axis=0), axis=2)
    out = []
    for thr in (18.0, 32.0):
        mask = (dist > thr).astype(np.uint8) * 255
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((9, 9), np.uint8))
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        for c in contours:
            area = cv2.contourArea(c)
            if area < MIN_AREA_SHARE * img_area or area > MAX_AREA_SHARE * img_area:
                continue
            found = _quad_from_contour(c, mask, filled=True)
            if found is not None:
                cand = _candidate(*found)
                cand["method"] = "blob"
                out.append(cand)
        if out:
            break
    return out


def _on_photo_edge(q, w, h, margin=4):
    """Three or more corners on the photo's border: that is the photo itself, not a card."""
    near = (q[:, 0] < margin) | (q[:, 0] > w - 1 - margin) | (q[:, 1] < margin) | (q[:, 1] > h - 1 - margin)
    return int(near.sum()) >= 3


def _candidate(q, method, aspect, support):
    area = float(cv2.contourArea(q))
    score = area * (1.0 - 4 * abs(aspect - CARD_ASPECT)) * (1.1 if method == "edges" else 1.0) * support
    return {"quad": q, "method": method, "aspect": aspect, "area": area, "score": float(score)}


def _expand_to_outer(q, dil):
    """A card's art + text area is itself card-shaped (about 87% x 83% of the card), and on a dark card it
    is often the only closed outline. If straight edges sit just outside the sides, at the distance a card
    border would be, grow to them. Needs 3 sides, or one opposite pair. Returns the bigger quad or None."""
    q = order_corners(q)
    centre = q.mean(axis=0)
    qw, qh = _sides(q)
    normals, moves = [], []
    for i in range(4):
        a, b = q[i], q[(i + 1) % 4]
        u = (b - a) / max(float(np.linalg.norm(b - a)), 1e-6)
        n = np.array([-u[1], u[0]], np.float32)
        if float(((a + b) / 2 - centre) @ n) < 0:
            n = -n
        perp = qh if i % 2 == 0 else qw
        # how far a card's border can be: about 10% of the frame's height beyond its short sides, 7.5% of
        # its width beyond its long sides. Looking further finds the next card, a pocket seam or a toploader.
        short_side = float(np.linalg.norm(b - a)) <= perp
        offsets = np.arange(0.045 * perp, (0.14 if short_side else 0.11) * perp, 2.0, dtype=np.float32)
        support = _offset_support(dil, a, b, n, offsets)
        # a real edge stands out from its surroundings; a grainy table gives "edges" at every distance
        floor = max(0.55, float(np.median(support)) + 0.25) if len(support) else 0.55
        good = np.nonzero(support >= floor)[0]
        normals.append((u, n))
        moves.append(float(offsets[good[-1]]) if len(good) else None)
    found = [m is not None for m in moves]
    if sum(found) < 3:
        if found[0] and found[2] and not (found[1] or found[3]):
            grown = qh + moves[0] + moves[2]
            spare = ((grown * CARD_ASPECT if qw < qh else grown / CARD_ASPECT) - qw) / 2
            moves[1] = moves[3] = spare
        elif found[1] and found[3] and not (found[0] or found[2]):
            grown = qw + moves[1] + moves[3]
            spare = ((grown / CARD_ASPECT if qw < qh else grown * CARD_ASPECT) - qh) / 2
            moves[0] = moves[2] = spare
        else:
            return None
        if spare <= 0:
            return None
    lines = [(q[i] + normals[i][1] * (moves[i] or 0.0), normals[i][0]) for i in range(4)]
    corners = _cross_lines(lines)
    if corners is None:
        return None
    out = order_corners(corners)
    ow, oh = _sides(out)
    aspect = min(ow, oh) / max(ow, oh)
    if not (1.04 <= ow / qw <= 1.35 and 1.04 <= oh / qh <= 1.35):
        return None
    # A card's border adds more to the long side than to the short one (frame 87% x 83% of the card).
    # Growth mostly sideways means a binder pocket or a toploader was reached instead.
    short_gain = min(ow, oh) / min(qw, qh)
    long_gain = max(ow, oh) / max(qw, qh)
    if not (0.02 <= long_gain - short_gain <= 0.10):
        return None
    if abs(aspect - CARD_ASPECT) > ASPECT_TOLERANCE or not _card_shaped(out):
        return None
    return out


# ------------------------------------------------------------------ choosing among the outlines

# Where the artwork box sits on a card, as shares of the card: (left, top, right, bottom).
_ART_BOXES = ((0.118, 0.181, 0.882, 0.705), (0.060, 0.180, 0.940, 0.620))     # normal, Pendulum
_LW, _LH = 210, 306


def _line_at(profile, pos, size):
    """1.0 when the strongest line near pos (a share of size) is AT pos, else 0. Tight window +-1.6%,
    neighbourhood +-7%."""
    centre = pos * size
    tight = max(2, int(round(0.016 * size)))
    wide = max(tight + 3, int(round(0.07 * size)))
    lo, hi = int(max(0, centre - wide)), int(min(size, centre + wide + 1))
    t0, t1 = int(max(0, centre - tight)), int(min(size, centre + tight + 1))
    if t1 <= t0 or hi - lo < 6:
        return 0.0
    inside = float(profile[t0:t1].max())
    around = np.concatenate([profile[lo:t0], profile[t1:hi]])
    outside = float(around.max()) if around.size else 0.0
    return 1.0 if inside > 4.0 and inside >= 1.15 * outside else 0.0


def layout_score(gray, quad) -> float:
    """How well a quad fits a card's printed layout: of the four edges of the artwork box, how many lie
    where they should (0 to 4). Tried upright and upside-down, normal and Pendulum layout; the best counts.
    The frame printed on a card, a binder pocket or a toploader around it put those edges elsewhere."""
    q = portrait_corners(quad)
    dst = np.array([[0, 0], [_LW - 1, 0], [_LW - 1, _LH - 1], [0, _LH - 1]], np.float32)
    flat = cv2.warpPerspective(gray, cv2.getPerspectiveTransform(q, dst), (_LW, _LH), flags=cv2.INTER_AREA)
    flat = cv2.GaussianBlur(flat, (3, 3), 0).astype(np.float32)
    gx = np.abs(cv2.Sobel(flat, cv2.CV_32F, 1, 0, ksize=3))
    gy = np.abs(cv2.Sobel(flat, cv2.CV_32F, 0, 1, ksize=3))
    best = 0.0
    for x0, y0, x1, y1 in _ART_BOXES:
        for flip in (False, True):
            if flip:
                x0, y0, x1, y1 = 1 - x1, 1 - y1, 1 - x0, 1 - y0
            rows = gy[:, int(x0 * _LW) + 6:int(x1 * _LW) - 6].mean(axis=1)
            cols = gx[int(y0 * _LH) + 6:int(y1 * _LH) - 6, :].mean(axis=0)
            score = (_line_at(rows, y0, _LH) + _line_at(rows, y1, _LH) + _line_at(cols, x0, _LW) + _line_at(cols, x1, _LW))
            best = max(best, score)
    return best


def _overlap(a, b):
    """Area two convex quads share."""
    try:
        area, _ = cv2.intersectConvexConvex(a["quad"], b["quad"])
    except cv2.error:
        return 0.0
    return float(area)


def _short_long(q):
    w, h = _sides(q)
    return min(w, h), max(w, h)


def _pick(cands, gray=None):
    """From all card-shaped outlines keep the cards: no doubles, no page or table around several cards,
    the card rather than the frame printed on it, the card rather than the toploader around it."""
    layout: dict[int, float] = {}

    def fits(c):
        if gray is None:
            return 0.0
        if id(c) not in layout:
            layout[id(c)] = layout_score(gray, c["quad"])
        return layout[id(c)]
    cands = sorted(cands, key=lambda c: -c["score"])[:120]
    # 1. the same outline found by two passes: keep the better one
    uniq = []
    for c in cands:
        dup = False
        for u in uniq:
            inter = _overlap(c, u)
            if inter / (c["area"] + u["area"] - inter + 1e-6) > 0.85:
                dup = True
                break
        if not dup:
            uniq.append(c)
    cands = uniq
    n = len(cands)
    inter = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i + 1, n):
            inter[i][j] = inter[j][i] = _overlap(cands[i], cands[j])
    alive = [True] * n
    # 2. an outline holding two or more separate card outlines is a binder page, a playmat or the table
    for i in range(n):
        inside = [j for j in range(n) if j != i and 0.03 * cands[i]["area"] <= cands[j]["area"] <= 0.45 * cands[i]["area"]
                  and inter[i][j] > 0.9 * cands[j]["area"]]
        apart = []
        for j in inside:
            if all(inter[j][k] < 0.2 * min(cands[j]["area"], cands[k]["area"]) for k in apart):
                apart.append(j)
        if len(apart) >= 2:
            alive[i] = False
    # 3. one outline inside another
    for i in range(n):
        for j in range(n):
            if i == j or not (alive[i] and alive[j]):
                continue
            outer, inner = cands[i], cands[j]
            if inner["area"] >= outer["area"] or inter[i][j] < 0.9 * inner["area"]:
                continue
            if inner["area"] < 0.4 * outer["area"]:
                continue
            ow, oh = _short_long(outer["quad"])
            iw, ih = _short_long(inner["quad"])
            wr, hr = ow / iw, oh / ih
            fo, fi = fits(outer), fits(inner)
            if fo != fi and max(fo, fi) >= 2:    # the one whose artwork box is where a card's should be
                alive[i if fi > fo else j] = False
            elif wr < 1.09 and hr < 1.09:
                alive[i] = False            # a sleeve edge just outside the card: keep the card
            elif wr - hr > 0.04:
                alive[i] = False            # much wider than taller: a toploader around the card
            else:
                alive[j] = False            # the frame printed on the card: keep the whole card
    # 4. whatever still overlaps: the better score wins
    kept = []
    for i in range(n):
        if not alive[i]:
            continue
        if all(inter[i][k] < 0.25 * min(cands[i]["area"], cands[k]["area"]) for k in kept):
            kept.append(i)
    out = [cands[i] for i in kept]
    if out:
        biggest = max(c["area"] for c in out)
        out = [c for c in out if c["area"] >= 0.15 * biggest]
    return out[:MAX_CARDS]


def _reading_order(cards):
    """Top row first, left to right (a binder page reads like a page)."""
    if len(cards) < 2:
        return cards
    row_h = float(np.median([_short_long(c["quad"])[1] for c in cards]))
    centres = [c["quad"].mean(axis=0) for c in cards]
    order = sorted(range(len(cards)), key=lambda i: centres[i][1])
    rows, current = [], [order[0]]
    for i in order[1:]:
        if centres[i][1] - centres[current[0]][1] > 0.5 * row_h:
            rows.append(current)
            current = [i]
        else:
            current.append(i)
    rows.append(current)
    return [cards[i] for row in rows for i in sorted(row, key=lambda i: centres[i][0])]


def find_cards(image):
    """Every card in a BGR photo: a list of {"quad": 4x2 corners in photo pixels (clockwise from the
    top-left), "method", "aspect", "width_px"}, in reading order. Empty when none is found."""
    fh, fw = image.shape[:2]
    scale = min(1.0, WORK_LONG / max(fh, fw))
    small = image if scale == 1.0 else cv2.resize(image, (max(1, int(round(fw * scale))), max(1, int(round(fh * scale)))),
                                                  interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    img_area = float(gray.shape[0] * gray.shape[1])
    plain, boosted = _edge_map(gray, False), _edge_map(gray, True)
    cands = _quads(plain, img_area, 2) + _quads(boosted, img_area, 2) + _quads(boosted, img_area, 5)
    dil = cv2.dilate(boosted, np.ones((5, 5), np.uint8))
    for c in list(cands):
        bigger = _expand_to_outer(c["quad"], dil)
        if bigger is not None:
            bw, bh = _short_long(bigger)
            grown = _candidate(bigger, "expanded", bw / bh, 0.8)
            if grown["area"] <= MAX_AREA_SHARE * img_area:
                cands.append(grown)
    cands = [c for c in cands if not _on_photo_edge(c["quad"], gray.shape[1], gray.shape[0])]
    if not cands:
        cands = [c for c in _mask_quads(small, img_area) if not _on_photo_edge(c["quad"], gray.shape[1], gray.shape[0])]
    cards = _reading_order(_pick(cands, gray))
    out = []
    for c in cards:
        quad = (c["quad"] / scale).astype(np.float32)
        quad[:, 0] = np.clip(quad[:, 0], 0, fw - 1)
        quad[:, 1] = np.clip(quad[:, 1], 0, fh - 1)
        out.append({"quad": quad, "method": c["method"], "aspect": round(c["aspect"], 4),
                    "width_px": round(card_width_px(quad), 1)})
    return out
