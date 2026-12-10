"""Photo intake: bytes from the phone or a dropped file -> an upright RGB picture, and a clean stored copy.

The file type is decided from the first bytes, never from a name. JPEG, PNG and HEIC/HEIF are accepted.
The EXIF orientation is applied, then every piece of metadata is dropped when the photo is stored: the saved
file holds pixels only, so no GPS position, no camera details.
"""
from __future__ import annotations

import io
import re
import secrets

from PIL import Image, ImageOps

MAX_BYTES = 40 * 1024 * 1024          # the server reads at most this much
MAX_PIXELS = 64_000_000               # a 48 MP iPhone photo fits; a decompression bomb does not
MIN_SIDE = 200                        # smaller than this is not a photo of a card
STORE_QUALITY = 92
PHOTO_NAME_RE = re.compile(r"^[0-9a-f]{32}\.jpg$")

Image.MAX_IMAGE_PIXELS = MAX_PIXELS

_HEIF_BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"hevm", b"hevs", b"mif1", b"msf1"}
_heif_ready: bool | None = None


class IntakeError(Exception):
    """A photo that cannot be used. message is plain words for the owner; status is the HTTP code."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def sniff(data: bytes) -> str | None:
    """'jpeg' | 'png' | 'heic' from the first bytes, or None."""
    if data[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if len(data) >= 12 and data[4:8] == b"ftyp":
        size = int.from_bytes(data[:4], "big")
        box = data[8:max(16, min(size, 64))]
        brands = {box[i:i + 4] for i in range(0, len(box) - 3, 4)}
        if brands & _HEIF_BRANDS:
            return "heic"
    return None


def _heif() -> bool:
    global _heif_ready
    if _heif_ready is None:
        try:
            import pillow_heif
            pillow_heif.register_heif_opener()
            _heif_ready = True
        except Exception:
            _heif_ready = False
    return _heif_ready


def load(data: bytes) -> Image.Image:
    """Decode a photo and turn it upright. Raises IntakeError with a plain message."""
    if not data:
        raise IntakeError("No photo was sent.")
    if len(data) > MAX_BYTES:
        raise IntakeError("That photo is too big (over 40 MB).", 413)
    kind = sniff(data)
    if kind is None:
        raise IntakeError("That file is not a photo this app can read. Use a JPEG, PNG or HEIC photo.", 415)
    if kind == "heic" and not _heif():
        raise IntakeError("This PC cannot open HEIC photos yet. Send a JPEG instead.", 415)
    try:
        img = Image.open(io.BytesIO(data))
        if img.width * img.height > MAX_PIXELS:
            raise IntakeError("That photo is too large to read (over 64 megapixels).", 413)
        img.load()
        img = ImageOps.exif_transpose(img)
        if img.mode != "RGB":
            if img.mode in ("RGBA", "LA", "P"):
                rgba = img.convert("RGBA")
                flat = Image.new("RGB", rgba.size, (255, 255, 255))
                flat.paste(rgba, mask=rgba.getchannel("A"))
                img = flat
            else:
                img = img.convert("RGB")
    except IntakeError:
        raise
    except Image.DecompressionBombError:
        raise IntakeError("That photo is too large to read (over 64 megapixels).", 413) from None
    except Exception:
        raise IntakeError("That photo could not be opened. It may be damaged: take it again.", 415) from None
    if min(img.size) < MIN_SIDE:
        raise IntakeError("That picture is too small to read a card from. Take a new photo.", 400)
    return img


def new_photo_name() -> str:
    """A random name for a stored photo: 32 hex characters + .jpg."""
    return secrets.token_hex(16) + ".jpg"


def valid_photo_name(name: str) -> bool:
    return bool(PHOTO_NAME_RE.match(name or ""))


def clean_jpeg(img: Image.Image) -> bytes:
    """The picture as JPEG bytes with no metadata at all (pixels copied into a fresh image)."""
    fresh = Image.new("RGB", img.size)
    fresh.paste(img)
    buf = io.BytesIO()
    fresh.save(buf, "JPEG", quality=STORE_QUALITY, optimize=False)
    return buf.getvalue()


def store(img: Image.Image, folder) -> str:
    """Save the upright photo under folder with a random name and no metadata. Returns the name."""
    from pathlib import Path
    folder = Path(folder)
    for _ in range(5):
        name = new_photo_name()
        target = folder / name
        if target.exists():
            continue
        tmp = folder / (name + ".part")
        tmp.write_bytes(clean_jpeg(img))
        tmp.replace(target)
        return name
    raise IntakeError("The photo could not be saved. Try again.", 500)


def to_bgr(img: Image.Image):
    """PIL RGB -> the BGR array OpenCV works on."""
    import numpy as np
    return np.ascontiguousarray(np.asarray(img)[:, :, ::-1])


def read_file(path):
    """A stored photo (or any picture file) as a BGR array, upright."""
    from pathlib import Path
    return to_bgr(load(Path(path).read_bytes()))
