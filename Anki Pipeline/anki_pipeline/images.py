"""Slide images and crops -> deduplicated, stably-named Anki media files."""
from __future__ import annotations

import hashlib
import io
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from PIL import Image, ImageDraw

from .models import ImageKind, ImageReference, SlideInfo


def slugify(text: str, max_len: int = 40) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_").lower()
    return (slug or "deck")[:max_len]


def crop_box_px(bbox: List[float], width: int, height: int, pad: float = 0.0) -> Tuple[int, int, int, int]:
    """Pixel box for a normalised bbox. Keep pad at 0 for occlusion images: masks are relative to it."""
    x0, y0, x1, y1 = bbox
    x0, y0 = max(0.0, x0 - pad), max(0.0, y0 - pad)
    x1, y1 = min(1.0, x1 + pad), min(1.0, y1 + pad)
    return int(x0 * width), int(y0 * height), int(round(x1 * width)), int(round(y1 * height))


def load_reference_image(ref: ImageReference, slides: Dict[int, SlideInfo]) -> Image.Image:
    slide = slides[ref.slide_number]
    im = Image.open(slide.image_path).convert("RGB")
    if ref.kind == ImageKind.crop and ref.bbox:
        im = im.crop(crop_box_px(ref.bbox, im.width, im.height))
    return im


class MediaRegistry:
    """Writes media files once per unique content and hands back stable filenames."""

    def __init__(self, media_dir: Path, prefix: str, max_px: int = 1600):
        self.media_dir = media_dir
        self.media_dir.mkdir(parents=True, exist_ok=True)
        self.prefix = slugify(prefix, 30)
        self.max_px = max_px
        self._by_hash: Dict[str, str] = {}
        self._by_ref: Dict[Tuple, str] = {}

    @property
    def files(self) -> List[Path]:
        return [self.media_dir / name for name in sorted(set(self._by_hash.values()))]

    def _encode(self, im: Image.Image, kind: ImageKind) -> Tuple[bytes, str]:
        im = im.copy()
        im.thumbnail((self.max_px, self.max_px), Image.LANCZOS)
        buf = io.BytesIO()
        if kind == ImageKind.crop:
            im.save(buf, "PNG", optimize=True)
            return buf.getvalue(), "png"
        im.save(buf, "JPEG", quality=88, optimize=True)
        return buf.getvalue(), "jpg"

    def add_image(self, im: Image.Image, slide_number: int, kind: ImageKind) -> str:
        data, ext = self._encode(im, kind)
        digest = hashlib.sha1(data).hexdigest()[:12]
        if digest in self._by_hash:
            return self._by_hash[digest]
        tag = "full" if kind == ImageKind.full_slide else "crop"
        name = f"{self.prefix}_s{slide_number:03d}_{tag}_{digest}.{ext}"
        (self.media_dir / name).write_bytes(data)
        self._by_hash[digest] = name
        return name

    def add_reference(self, ref: ImageReference, slides: Dict[int, SlideInfo]) -> Optional[str]:
        if ref.slide_number not in slides:
            return None
        key = (ref.kind.value, ref.slide_number, tuple(ref.bbox or ()))
        if key in self._by_ref:
            return self._by_ref[key]
        with load_reference_image(ref, slides) as im:
            name = self.add_image(im, ref.slide_number, ref.kind)
        self._by_ref[key] = name
        return name


def img_tag(filename: str, alt: str = "") -> str:
    alt = alt.replace('"', "'")
    return f'<img src="{filename}" alt="{alt}">'


def draw_masks(im: Image.Image, boxes: List[List[float]], color=(230, 80, 60)) -> Image.Image:
    """Preview helper: draw normalised boxes over an image."""
    out = im.convert("RGB").copy()
    draw = ImageDraw.Draw(out, "RGBA")
    for i, (x0, y0, x1, y1) in enumerate(boxes):
        rect = [x0 * out.width, y0 * out.height, x1 * out.width, y1 * out.height]
        draw.rectangle(rect, fill=color + (110,), outline=color + (255,), width=3)
        draw.text((rect[0] + 4, rect[1] + 2), str(i + 1), fill=(255, 255, 255, 255))
    return out
