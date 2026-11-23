"""PDF -> per-slide text + high-resolution renders (PyMuPDF)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Callable, List, Optional

import pymupdf as fitz
from PIL import Image

from . import ocr
from .config import Settings
from .models import SlideInfo

ProgressFn = Optional[Callable[[int, int, str], None]]

MANIFEST = "manifest.json"


def page_count(pdf_path: Path) -> int:
    with fitz.open(pdf_path) as doc:
        return doc.page_count


def _downscale(src: Path, dst: Path, max_px: int, fmt: str = "JPEG") -> None:
    with Image.open(src) as im:
        im = im.convert("RGB")
        im.thumbnail((max_px, max_px), Image.LANCZOS)
        im.save(dst, fmt, quality=88)


def extract(pdf_path: Path, job_dir: Path, settings: Settings, progress: ProgressFn = None) -> List[SlideInfo]:
    """Render every page and extract its text. Cached in ``job_dir/manifest.json``."""
    job_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = job_dir / MANIFEST
    if manifest_path.exists():
        data = json.loads(manifest_path.read_text())
        if data.get("dpi") == settings.render_dpi and all(
            Path(s["image_path"]).exists() for s in data["slides"]
        ):
            return [SlideInfo(**s) for s in data["slides"]]

    render_dir = job_dir / "renders"
    ai_dir = job_dir / "ai_images"
    render_dir.mkdir(exist_ok=True)
    ai_dir.mkdir(exist_ok=True)
    zoom = settings.render_dpi / 72.0
    slides: List[SlideInfo] = []
    with fitz.open(pdf_path) as doc:
        total = doc.page_count
        for idx, page in enumerate(doc):
            number = idx + 1
            if progress:
                progress(number, total, f"Rendering slide {number}/{total}")
            pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
            img_path = render_dir / f"slide_{number:03d}.png"
            pix.save(img_path)
            ai_path = ai_dir / f"slide_{number:03d}.jpg"
            _downscale(img_path, ai_path, settings.ai_max_px)
            text = page.get_text("text", sort=True).strip()
            ocr_text = ""
            has_images = bool(page.get_images(full=False))
            if settings.ocr_enabled and has_images and len(text) < 40 and ocr.available():
                ocr_text = ocr.image_text(img_path)
            slides.append(
                SlideInfo(
                    number=number,
                    text=text,
                    ocr_text=ocr_text,
                    image_path=str(img_path),
                    ai_image_path=str(ai_path),
                    width_px=pix.width,
                    height_px=pix.height,
                    page_width_pt=page.rect.width,
                    page_height_pt=page.rect.height,
                    has_images=has_images,
                    drawing_count=len(page.get_drawings()),
                )
            )
    manifest_path.write_text(
        json.dumps({"dpi": settings.render_dpi, "slides": [s.model_dump() for s in slides]}, indent=1)
    )
    return slides


def page_words(pdf_path: Path, slide_number: int):
    """Words with normalised boxes: list of (x0, y0, x1, y1, text) in 0-1 page coordinates."""
    with fitz.open(pdf_path) as doc:
        page = doc[slide_number - 1]
        w, h = page.rect.width, page.rect.height
        return [
            (x0 / w, y0 / h, x1 / w, y1 / h, text)
            for (x0, y0, x1, y1, text, *_rest) in page.get_text("words")
        ]
