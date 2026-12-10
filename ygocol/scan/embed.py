"""Picture matching: the card's artwork as a list of numbers (an embedding), compared with the same numbers
of every reference artwork.

Model: DINOv2-small (Apache-2.0) through transformers. The index is a float16 matrix + the picture ids, kept
in paths.index_dir() and compared with plain NumPy (cosine). Other models can be loaded by name for a
side-by-side test (tools/scan_eval.py --bakeoff).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import cv2
import numpy as np

DEFAULT_MODEL = "facebook/dinov2-small"
INPUT_SIZE = 224
PREP_VERSION = 1                                   # change when the cropping or resizing rules change

NORMAL_WIN = (0.118, 0.181, 0.882, 0.705)          # artwork box on a normal card (x0, y0, x1, y1 shares)
PEND_WIN = (0.060, 0.180, 0.940, 0.620)            # visible artwork on a Pendulum card
PEND_REF_KEEP = 0.58                               # a Pendulum reference picture: the top part is visible

_NORMS = {
    "dinov2": ((0.485, 0.456, 0.406), (0.229, 0.224, 0.225)),
    "clip": ((0.48145466, 0.4578275, 0.40821073), (0.26862954, 0.26130258, 0.27577711)),
    "siglip": ((0.5, 0.5, 0.5), (0.5, 0.5, 0.5)),
}


def slug(model_name: str) -> str:
    return model_name.split("/")[-1].replace(".", "_")


def crop_window(card, box):
    h, w = card.shape[:2]
    x0, y0, x1, y1 = box
    return card[int(round(y0 * h)):int(round(y1 * h)), int(round(x0 * w)):int(round(x1 * w))]


def query_windows(card_small):
    """The four pictures a photo's card is looked up with: normal window and Pendulum window, each upright
    and turned by 180 degrees (the card may be upside-down in the photo)."""
    flipped = cv2.rotate(card_small, cv2.ROTATE_180)
    return [crop_window(card_small, NORMAL_WIN), crop_window(card_small, PEND_WIN),
            crop_window(flipped, NORMAL_WIN), crop_window(flipped, PEND_WIN)]


def is_pendulum_ref(img) -> bool:
    """A reference artwork that is clearly taller than wide is a whole Pendulum painting."""
    return img.shape[0] > 1.15 * img.shape[1]


def ref_window(img):
    """(the part of a reference artwork that shows on the printed card, is_pendulum)."""
    if is_pendulum_ref(img):
        return img[:int(round(PEND_REF_KEEP * img.shape[0]))], True
    return img, False


def read_image(path):
    """A picture file as BGR, or None. Works with any characters in the path."""
    try:
        data = np.fromfile(str(path), dtype=np.uint8)
    except OSError:
        return None
    if data.size == 0:
        return None
    return cv2.imdecode(data, cv2.IMREAD_COLOR)


class Embedder:
    """Loads the model once. embed(list of BGR pictures) -> float32 rows of length 1."""

    def __init__(self, model_name: str = DEFAULT_MODEL, device: str | None = None):
        import torch
        from transformers import AutoModel
        self.torch = torch
        self.model_name = model_name
        self.device = device or ("cuda" if torch.cuda.is_available() else "cpu")
        low = model_name.lower()
        self.family = "siglip" if "siglip" in low else "clip" if "clip" in low else "dinov2"
        try:                                        # the saved copy first: no web request on a normal start
            model = AutoModel.from_pretrained(model_name, local_files_only=True)
        except Exception:
            model = AutoModel.from_pretrained(model_name)
        self.model = model.eval().to(self.device)
        mean, std = _NORMS[self.family]
        self._mean = np.array(mean, np.float32).reshape(1, 3, 1, 1)
        self._std = np.array(std, np.float32).reshape(1, 3, 1, 1)
        self.dim = int(self.embed([np.zeros((32, 32, 3), np.uint8)]).shape[1])

    def _batch(self, images):
        arr = np.empty((len(images), 3, INPUT_SIZE, INPUT_SIZE), np.float32)
        for i, img in enumerate(images):
            interp = cv2.INTER_AREA if img.shape[0] > INPUT_SIZE else cv2.INTER_CUBIC
            rgb = cv2.cvtColor(cv2.resize(img, (INPUT_SIZE, INPUT_SIZE), interpolation=interp), cv2.COLOR_BGR2RGB)
            arr[i] = rgb.transpose(2, 0, 1).astype(np.float32) / 255.0
        return (arr - self._mean) / self._std

    def embed(self, images, batch_size: int = 64):
        torch = self.torch
        out = []
        for start in range(0, len(images), batch_size):
            x = torch.from_numpy(self._batch(images[start:start + batch_size])).to(self.device)
            with torch.inference_mode():
                if self.family == "dinov2":
                    vec = self.model(pixel_values=x).last_hidden_state[:, 0]
                else:
                    vec = self.model.get_image_features(pixel_values=x)
                    if not torch.is_tensor(vec):
                        vec = vec.pooler_output
                vec = torch.nn.functional.normalize(vec.float(), dim=1)
            out.append(vec.cpu().numpy().astype(np.float32))
        return np.concatenate(out) if out else np.zeros((0, getattr(self, "dim", 0)), np.float32)


class Index:
    """The reference artworks' numbers. Files in a folder: <model>.f16.npy, <model>.ids.npy,
    <model>.pend.npy and <model>.json."""

    def __init__(self, folder, model_name: str = DEFAULT_MODEL):
        self.folder = Path(folder)
        self.model_name = model_name
        self._base = self.folder / slug(model_name)
        self.ids = np.zeros(0, np.int64)
        self.pend = np.zeros(0, bool)
        self.mat = np.zeros((0, 0), np.float32)
        self.load()

    def _file(self, ext):
        return Path(str(self._base) + ext)

    def load(self) -> bool:
        try:
            meta = json.loads(self._file(".json").read_text(encoding="utf-8"))
            if meta.get("prep") != PREP_VERSION or meta.get("model") != self.model_name:
                return False
            ids = np.load(self._file(".ids.npy"))
            pend = np.load(self._file(".pend.npy"))
            mat = np.load(self._file(".f16.npy"))
        except (OSError, ValueError):
            return False
        if not (len(ids) == len(pend) == len(mat)):
            return False
        self.ids, self.pend, self.mat = ids.astype(np.int64), pend.astype(bool), mat.astype(np.float32)
        return True

    def __len__(self) -> int:
        return int(len(self.ids))

    def add(self, ids, vecs, pend) -> None:
        vecs = np.asarray(vecs, np.float32)
        if len(self.ids) == 0:
            self.mat = np.zeros((0, vecs.shape[1]), np.float32)
        self.ids = np.concatenate([self.ids, np.asarray(ids, np.int64)])
        self.pend = np.concatenate([self.pend, np.asarray(pend, bool)])
        self.mat = np.concatenate([self.mat, vecs])

    def save(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        parts = {".f16.npy": self.mat.astype(np.float16), ".ids.npy": self.ids, ".pend.npy": self.pend}
        for ext, arr in parts.items():
            tmp = Path(str(self._base) + ext + ".part")
            with open(tmp, "wb") as fh:
                np.save(fh, arr)
            os.replace(tmp, self._file(ext))
        meta = {"model": self.model_name, "prep": PREP_VERSION, "count": len(self),
                "dim": int(self.mat.shape[1]) if len(self) else 0}
        tmp = Path(str(self._base) + ".json.part")
        tmp.write_bytes((json.dumps(meta) + "\n").encode("utf-8"))
        os.replace(tmp, self._file(".json"))

    def scores_for(self, vecs, image_ids, flip: bool = False) -> dict[int, float]:
        """vecs: the four rows of query_windows(). The cosine of the photo's picture against each of the
        given reference pictures, the way up given. Pictures the index does not hold are left out."""
        if len(self) == 0:
            return {}
        if getattr(self, "_rows_for", None) is None or len(self._rows_for) != len(self.ids):
            self._rows_for = {int(i): n for n, i in enumerate(self.ids)}
        vecs = np.asarray(vecs, np.float32)
        out = {}
        for image_id in image_ids:
            n = self._rows_for.get(int(image_id))
            if n is not None:
                row = (3 if flip else 1) if self.pend[n] else (2 if flip else 0)
                out[int(image_id)] = float(vecs[row] @ self.mat[n])
        return out

    def search(self, vecs, top: int = 10):
        """vecs: the four rows of query_windows(). Returns {"flip": bool, "top": [(image_id, score), ...],
        "flip_gap": how much better the chosen way up scored than the other}."""
        if len(self) == 0:
            return {"flip": False, "top": [], "flip_gap": 0.0}
        sims = np.asarray(vecs, np.float32) @ self.mat.T              # 4 x N
        up = np.where(self.pend, sims[1], sims[0])
        down = np.where(self.pend, sims[3], sims[2])
        flip = bool(down.max() > up.max())
        best = down if flip else up
        order = np.argsort(-best)[:top]
        return {"flip": flip, "top": [(int(self.ids[i]), float(best[i])) for i in order],
                "flip_gap": float(abs(down.max() - up.max()))}


def build(embedder: Embedder, cropped_dir, index: Index, batch_size: int = 64, progress=None, limit=None) -> int:
    """Add every picture of cropped_dir that the index does not hold yet. Returns how many were added."""
    have = set(int(i) for i in index.ids)
    todo = []
    for entry in os.scandir(cropped_dir):
        stem, ext = os.path.splitext(entry.name)
        if ext.lower() == ".jpg" and stem.isdigit() and int(stem) not in have:
            todo.append((int(stem), entry.path))
    todo.sort()
    if limit:
        todo = todo[:limit]
    added = 0
    for start in range(0, len(todo), batch_size):
        ids, imgs, pend = [], [], []
        for image_id, path in todo[start:start + batch_size]:
            img = read_image(path)
            if img is None or min(img.shape[:2]) < 32:
                continue
            win, is_pend = ref_window(img)
            ids.append(image_id)
            imgs.append(win)
            pend.append(is_pend)
        if ids:
            index.add(ids, embedder.embed(imgs, batch_size), pend)
            added += len(ids)
        if progress:
            progress(min(1.0, (start + batch_size) / max(1, len(todo))), f"{added} pictures added")
        if added and (start // batch_size) % 20 == 19:
            index.save()
    if added:
        index.save()
    return added
