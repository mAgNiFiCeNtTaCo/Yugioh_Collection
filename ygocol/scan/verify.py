"""Second look at the best picture matches: do small details of the photo's artwork line up with the
reference artwork as one flat picture would? SIFT points + RANSAC (OpenCV). The count of points that fit
reorders the candidates.
"""
from __future__ import annotations

import cv2
import numpy as np

from . import embed

SIZE = 320                 # both pictures are compared at this width
RATIO = 0.75               # Lowe's ratio test
MIN_INLIERS = 8            # fewer fitting points than this say nothing
FULL_INLIERS = 40          # this many fitting points count as a certain match

_sift = None


def _detector():
    global _sift
    if _sift is None:
        _sift = cv2.SIFT_create(nfeatures=600)
    return _sift


def _prep(img):
    h, w = img.shape[:2]
    new_h = max(32, int(round(h * SIZE / w)))
    gray = cv2.cvtColor(cv2.resize(img, (SIZE, new_h), interpolation=cv2.INTER_AREA if w > SIZE else cv2.INTER_CUBIC),
                        cv2.COLOR_BGR2GRAY)
    return cv2.createCLAHE(clipLimit=2.0, tileGridSize=(4, 4)).apply(gray)


def features(img):
    """(keypoint positions Nx2, descriptors) of a BGR picture."""
    kp, des = _detector().detectAndCompute(_prep(img), None)
    if des is None or len(kp) < 4:
        return np.zeros((0, 2), np.float32), None
    return np.array([k.pt for k in kp], np.float32), des


def inliers(query, ref) -> int:
    """How many points of two feature sets fit one flat-picture geometry."""
    (qp, qd), (rp, rd) = query, ref
    if qd is None or rd is None or len(qd) < 4 or len(rd) < 4:
        return 0
    pairs = cv2.BFMatcher(cv2.NORM_L2).knnMatch(qd, rd, k=2)
    good = [m for pair in pairs if len(pair) == 2 for m, n in [pair] if m.distance < RATIO * n.distance]
    if len(good) < 4:
        return 0
    src = np.float32([qp[m.queryIdx] for m in good]).reshape(-1, 1, 2)
    dst = np.float32([rp[m.trainIdx] for m in good]).reshape(-1, 1, 2)
    _, mask = cv2.findHomography(src, dst, cv2.RANSAC, 5.0)
    return int(mask.sum()) if mask is not None else 0


def combined(cosine: float, n_inliers: int) -> float:
    """One 0..1 score from the embedding's cosine and the fitting points."""
    geo = 0.0 if n_inliers < MIN_INLIERS else min(1.0, n_inliers / FULL_INLIERS)
    return round(0.5 * max(0.0, min(1.0, cosine)) + 0.5 * geo, 4)


def recheck(card_small, candidates, cropped_dir, flip=False, limit=10):
    """candidates: [(image_id, cosine)] best first. Returns [{"image_id", "cosine", "inliers", "score"}]
    reordered by the combined score. A reference picture that is not on disk keeps its cosine only."""
    card = cv2.rotate(card_small, cv2.ROTATE_180) if flip else card_small
    q_normal = q_pend = None
    out = []
    for image_id, cosine in candidates[:limit]:
        n = 0
        ref = embed.read_image(f"{cropped_dir}/{image_id}.jpg")
        if ref is not None:
            win, is_pend = embed.ref_window(ref)
            if is_pend:
                if q_pend is None:
                    q_pend = features(embed.crop_window(card, embed.PEND_WIN))
                n = inliers(q_pend, features(win))
            else:
                if q_normal is None:
                    q_normal = features(embed.crop_window(card, embed.NORMAL_WIN))
                n = inliers(q_normal, features(win))
        out.append({"image_id": int(image_id), "cosine": round(float(cosine), 4), "inliers": n,
                    "score": combined(cosine, n)})
    out.sort(key=lambda c: (-c["score"], -c["cosine"]))
    return out
