"""Optional Tesseract OCR (pytesseract). Every function degrades gracefully when it is missing."""
from __future__ import annotations

import shutil
from functools import lru_cache
from pathlib import Path
from typing import List, Tuple

from PIL import Image

Word = Tuple[float, float, float, float, str]


@lru_cache(maxsize=1)
def available() -> bool:
    try:
        import pytesseract  # noqa: F401
    except ImportError:
        return False
    return shutil.which("tesseract") is not None


def image_text(path: Path) -> str:
    if not available():
        return ""
    import pytesseract

    try:
        with Image.open(path) as im:
            return pytesseract.image_to_string(im).strip()
    except Exception:
        return ""


def image_words(image: Image.Image, min_conf: float = 50.0) -> List[Word]:
    """Words with boxes normalised to the given image (0-1)."""
    if not available():
        return []
    import pytesseract

    try:
        data = pytesseract.image_to_data(image, output_type=pytesseract.Output.DICT)
    except Exception:
        return []
    w, h = image.size
    words: List[Word] = []
    for i, text in enumerate(data["text"]):
        text = (text or "").strip()
        try:
            conf = float(data["conf"][i])
        except (TypeError, ValueError):
            conf = -1
        if not text or conf < min_conf:
            continue
        x, y, bw, bh = data["left"][i], data["top"][i], data["width"][i], data["height"][i]
        words.append((x / w, y / h, (x + bw) / w, (y + bh) / h, text))
    return words
