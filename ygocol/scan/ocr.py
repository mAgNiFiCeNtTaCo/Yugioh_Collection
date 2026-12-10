"""Reading printed text from a straightened card.

First engine: Windows' built-in text recognition (the WinRT approach of the Whatnot_Overlays scanner, MIT,
same owner: wait on the WinRT completion handler with a plain thread event, never an asyncio loop).
Second engine: RapidOCR, when it is installed. Last resort, off unless a setting switches it on: the local
Ollama model qwen3-vl:8b-instruct.

Crops are cut from the LARGE straightened copy (card width up to 1,200 px): on the 420 px copy the set code
is only 9 px tall. Each crop is read in several picture versions, enlarged for small text.
"""
from __future__ import annotations

import base64
import json
import threading
import urllib.request

import cv2
import numpy as np

# Bands of the card, as shares (x0, y0, x1, y1) of the straightened card.
BANDS = {
    "under_art": (0.02, 0.690, 0.98, 0.780),   # set code on the right; "1st Edition" on the left (to 2014)
    "bottom": (0.02, 0.880, 0.98, 0.995),      # passcode bottom-left, edition beside it (2014+), Pendulum set code
    "name": (0.03, 0.022, 0.875, 0.118),
}
OCR_TIMEOUT = 5.0
RAPID_MIN_SIDE = 736           # RapidOCR's own smallest working size for the short side
MAX_SIDE = 4000
OLLAMA_URL = "http://127.0.0.1:11434/api/generate"
OLLAMA_MODEL = "qwen3-vl:8b-instruct"

_lock = threading.Lock()
_win = None            # (engine, helpers) or False when not available
_rapid = None          # engine or False


def crop_band(card, band):
    h, w = card.shape[:2]
    x0, y0, x1, y1 = BANDS[band] if isinstance(band, str) else band
    return card[int(y0 * h):int(y1 * h), int(x0 * w):int(x1 * w)]


def variants(crop, card_width: int):
    """The picture versions OCR is tried on: enlarged as is, contrast-lifted grey, glitter smoothed away,
    and clean black-on-white. Small text is enlarged 3x; a 1,200 px card needs 2x."""
    scale = 3.0 if card_width < 900 else 2.0
    h, w = crop.shape[:2]
    scale = min(scale, MAX_SIDE / max(h, w, 1))
    scale = max(scale, 60.0 / max(h, 1))
    big = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    gray = cv2.cvtColor(big, cv2.COLOR_BGR2GRAY)
    lifted = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(4, 8)).apply(gray)
    smooth = cv2.medianBlur(gray, 5)
    block = max(15, (int(gray.shape[0] * 0.35) // 2) * 2 + 1)
    binary = cv2.adaptiveThreshold(cv2.GaussianBlur(gray, (3, 3), 0), 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                   cv2.THRESH_BINARY, block, 12)
    if binary.mean() < 110:                       # light letters on a dark frame: make them dark on light
        binary = 255 - binary
    return [big, lifted, smooth, binary]


# ---------------------------------------------------------------------------------------- Windows OCR

def _windows():
    global _win
    if _win is None:
        try:
            from winrt.windows.globalization import Language
            from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
            from winrt.windows.media.ocr import OcrEngine
            from winrt.windows.storage.streams import DataWriter
            engine = OcrEngine.try_create_from_language(Language("en-US"))
            _win = (engine, BitmapPixelFormat, SoftwareBitmap, DataWriter) if engine is not None else False
        except Exception:
            _win = False
    return _win


def windows_available() -> bool:
    return bool(_windows())


def _windows_one(img, boxes=False):
    engine, BitmapPixelFormat, SoftwareBitmap, DataWriter = _windows()
    bgra = cv2.cvtColor(img, cv2.COLOR_GRAY2BGRA if img.ndim == 2 else cv2.COLOR_BGR2BGRA)
    writer = DataWriter()
    writer.write_bytes(bgra.tobytes())
    bitmap = SoftwareBitmap.create_copy_from_buffer(writer.detach_buffer(), BitmapPixelFormat.BGRA8,
                                                    img.shape[1], img.shape[0])
    op = engine.recognize_async(bitmap)
    done = threading.Event()
    op.completed = lambda _op, _status: done.set()
    if not done.wait(OCR_TIMEOUT):
        op.cancel()
        return None
    out = []
    width = float(img.shape[1])
    for line in op.get_results().lines:
        xs, ys = [], []
        for word in line.words:
            r = word.bounding_rect
            xs += [r.x, r.x + r.width]
            ys += [r.y, r.y + r.height]
        cx = (min(xs) + max(xs)) / 2 / width if xs else 0.5
        entry = {"text": line.text, "cx": round(float(cx), 3)}
        if boxes and xs:
            entry["rect"] = (float(min(xs)), float(min(ys)), float(max(xs)), float(max(ys)))
        if not boxes or xs:
            out.append(entry)
    return out


def windows_read(images):
    """Text lines of each picture: [[{"text", "cx"}, ...], ...]. cx is the line's centre, 0 left to 1 right.
    Empty lists when Windows OCR is not available or stuck."""
    if not _windows():
        return [[] for _ in images]
    out = []
    with _lock:
        for img in images:
            try:
                lines = _windows_one(img)
            except Exception:
                lines = []
            if lines is None:            # timed out: do not wait on the rest of this read
                return out + [[] for _ in range(len(images) - len(out))]
            out.append(lines)
    return out


# ---------------------------------------------------------------------------------------- RapidOCR

def _rapidocr():
    global _rapid
    if _rapid is None:
        try:
            import logging
            from rapidocr import RapidOCR
            logging.getLogger("RapidOCR").setLevel(logging.ERROR)
            _rapid = RapidOCR()
        except Exception:
            _rapid = False
    return _rapid


def rapid_available() -> bool:
    return bool(_rapidocr())


def rapid_read(images):
    """The same shape of answer as windows_read, from RapidOCR. Empty lists when it is not installed."""
    engine = _rapidocr()
    if not engine:
        return [[] for _ in images]
    out = []
    with _lock:
        for img in images:
            lines = []
            try:
                bgr = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR) if img.ndim == 2 else img
                short = min(bgr.shape[:2])
                if short < RAPID_MIN_SIDE:
                    # a low strip: RapidOCR would enlarge the whole picture until its short side is 736 px
                    # (0.7 to 1 s per strip, measured). Padding it instead costs a third of that.
                    extra = RAPID_MIN_SIDE - short
                    fill = [int(v) for v in np.median(bgr.reshape(-1, 3), axis=0)]
                    if bgr.shape[0] <= bgr.shape[1]:
                        bgr = cv2.copyMakeBorder(bgr, extra // 2, extra - extra // 2, 0, 0, cv2.BORDER_CONSTANT, value=fill)
                    else:
                        bgr = cv2.copyMakeBorder(bgr, 0, 0, extra // 2, extra - extra // 2, cv2.BORDER_CONSTANT, value=fill)
                res = engine(bgr)
                txts = getattr(res, "txts", None) or []
                boxes = getattr(res, "boxes", None)
                for i, text in enumerate(txts):
                    cx = 0.5
                    if boxes is not None and i < len(boxes):
                        cx = float(np.asarray(boxes[i])[:, 0].mean()) / img.shape[1]
                    lines.append({"text": str(text), "cx": round(cx, 3)})
            except Exception:
                lines = []
            out.append(lines)
    return out


# ---------------------------------------------------------------------------------------- whole photo

def _line_box(box):
    """Four corners of a text line -> float32 4x2, clockwise from the line's top-left as the text reads
    (assuming the text is nearer upright than upside-down)."""
    pts = np.asarray(box, np.float32).reshape(4, 2)
    (cx, cy), (w, h), ang = cv2.minAreaRect(pts)
    if w < h:                                      # make 'w' the long side (the reading direction)
        w, h, ang = h, w, ang + 90.0
    ang = (ang + 90.0) % 180.0 - 90.0              # reading direction within -90..90 degrees: points right
    rad = np.deg2rad(ang)
    ex = np.array([np.cos(rad), np.sin(rad)], np.float32)
    ey = np.array([-ex[1], ex[0]], np.float32)
    c = np.array([cx, cy], np.float32)
    return np.array([c - ex * w / 2 - ey * h / 2, c + ex * w / 2 - ey * h / 2,
                     c + ex * w / 2 + ey * h / 2, c - ex * w / 2 + ey * h / 2], np.float32)


def photo_lines(image, long_side: int = 1600):
    """Every text line found in a whole photo, wherever it is: [{"text", "score", "box"}], box = 4x2 corners
    in the photo's own pixels, clockwise from the line's top-left. The photo is read on a copy long_side
    pixels long. RapidOCR finds and reads the lines; without it Windows OCR does (it reads foil far worse).
    Returns (lines, engine name or None)."""
    h, w = image.shape[:2]
    s = min(1.0, long_side / max(h, w))
    small = image if s == 1.0 else cv2.resize(image, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    engine = _rapidocr()
    if engine:
        out = []
        with _lock:
            try:
                res = engine(small)
                txts = getattr(res, "txts", None) or []
                boxes = getattr(res, "boxes", None)
                scores = getattr(res, "scores", None) or []
            except Exception:
                txts, boxes, scores = [], None, []
        for i, text in enumerate(txts):
            if boxes is None or i >= len(boxes) or not str(text).strip():
                continue
            out.append({"text": str(text), "score": float(scores[i]) if i < len(scores) else 0.0,
                        "box": _line_box(np.asarray(boxes[i], np.float32) / s)})
        return out, "rapidocr"
    if _windows():
        out = []
        with _lock:
            try:
                lines = _windows_one(small, boxes=True) or []
            except Exception:
                lines = []
        for ln in lines:
            x0, y0, x1, y1 = (v / s for v in ln["rect"])
            out.append({"text": ln["text"], "score": 0.5,
                        "box": np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], np.float32)})
        return out, "windows"
    return [], None


# ---------------------------------------------------------------------------------------- Ollama (last resort)

def ollama_read(img, timeout: float = 90.0):
    """Ask the local vision model for the small print of a card picture. Returns lines like windows_read
    for ONE picture, or [] when Ollama does not answer. Only called when the owner switched it on."""
    ok, png = cv2.imencode(".png", img)
    if not ok:
        return []
    prompt = ("This is a Yu-Gi-Oh! card. Copy exactly, one per line and nothing else: the set code printed "
              "under the artwork (like RA01-EN008), the edition text if any (1st Edition or LIMITED EDITION), "
              "and the 8-digit number at the bottom left. Write NONE for a line you cannot read.")
    body = json.dumps({"model": OLLAMA_MODEL, "prompt": prompt, "stream": False,
                       "images": [base64.b64encode(png.tobytes()).decode("ascii")],
                       "options": {"temperature": 0, "num_predict": 80}}).encode("utf-8")
    req = urllib.request.Request(OLLAMA_URL, data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            text = json.loads(resp.read().decode("utf-8")).get("response", "")
    except Exception:
        return []
    return [{"text": line.strip(), "cx": 0.5} for line in text.splitlines()
            if line.strip() and line.strip().upper() != "NONE"]


def engines():
    """Names of the engines that work on this PC, in the order they are tried."""
    return [name for name, ok in (("windows", windows_available()), ("rapidocr", rapid_available())) if ok]


def read(images, engine: str):
    return windows_read(images) if engine == "windows" else rapid_read(images)
