"""Image-occlusion support. Never blocks the deck: anything unresolved becomes a task.

Flow for each ``image_occlusion`` card:
1. The AI names the labels to hide (``occlusion_targets``), optionally with rough boxes.
2. Each label is located in the referenced image using PDF word boxes (exact for vector text),
   then Tesseract OCR on the rendered image (for labels baked into raster images).
3. Masks are validated; the card's ``extra_fields['io_status']`` becomes
   ``ready`` (all boxes from text/OCR/manual), ``ai_boxes`` (some boxes only from the AI's guess),
   or ``needs_masks`` (some labels not located).
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import TYPE_CHECKING, Dict, List, Optional, Sequence, Tuple

from . import ocr, pdf_extract
from .images import load_reference_image
from .models import Card, CardType, ImageKind, OcclusionTarget, SlideResult

if TYPE_CHECKING:
    from .job import Job

Word = Tuple[float, float, float, float, str]
MATCH_THRESHOLD = 0.82
TRUSTED_SOURCES = ("pdf_text", "ocr", "manual")


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def region_of(card: Card) -> Tuple[float, float, float, float]:
    ref = card.image_references[0]
    if ref.kind == ImageKind.crop and ref.bbox:
        return tuple(ref.bbox)  # type: ignore[return-value]
    return (0.0, 0.0, 1.0, 1.0)


def to_region(word: Word, region: Sequence[float]) -> Word:
    rx0, ry0, rx1, ry1 = region
    w, h = rx1 - rx0, ry1 - ry0
    x0, y0, x1, y1, text = word
    return ((x0 - rx0) / w, (y0 - ry0) / h, (x1 - rx0) / w, (y1 - ry0) / h, text)


def inside(word: Word, region: Sequence[float], tol: float = 0.01) -> bool:
    x0, y0, x1, y1, _ = word
    rx0, ry0, rx1, ry1 = region
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    return rx0 - tol <= cx <= rx1 + tol and ry0 - tol <= cy <= ry1 + tol


def find_label(label: str, words: List[Word], used: Optional[set] = None) -> Optional[List[float]]:
    """Find the best run of consecutive words matching ``label``; returns a union box."""
    target = _norm(label)
    if not target or not words:
        return None
    n_tokens = max(1, len(target.split()))
    used = used if used is not None else set()
    best: Tuple[float, Optional[Tuple[int, int]]] = (0.0, None)
    for size in {max(1, n_tokens - 1), n_tokens, n_tokens + 1}:
        for i in range(0, len(words) - size + 1):
            if any(j in used for j in range(i, i + size)):
                continue
            joined = _norm(" ".join(w[4] for w in words[i : i + size]))
            if not joined:
                continue
            score = SequenceMatcher(None, target, joined).ratio()
            if score > best[0]:
                best = (score, (i, i + size))
    if best[0] < MATCH_THRESHOLD or best[1] is None:
        return None
    i, j = best[1]
    used.update(range(i, j))
    chunk = words[i:j]
    return pad_box([min(w[0] for w in chunk), min(w[1] for w in chunk), max(w[2] for w in chunk), max(w[3] for w in chunk)])


def pad_box(box: List[float], pad: float = 0.006) -> List[float]:
    x0, y0, x1, y1 = box
    return [round(max(0.0, x0 - pad), 4), round(max(0.0, y0 - pad), 4), round(min(1.0, x1 + pad), 4), round(min(1.0, y1 + pad), 4)]


def iou(a: Sequence[float], b: Sequence[float]) -> float:
    ix0, iy0, ix1, iy1 = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def mask_errors(targets: List[OcclusionTarget]) -> List[str]:
    errors = []
    boxes = [t.bbox for t in targets if t.bbox]
    total = 0.0
    for t in targets:
        if not t.bbox:
            continue
        x0, y0, x1, y1 = t.bbox
        area = (x1 - x0) * (y1 - y0)
        total += area
        if area < 0.00005:
            errors.append(f"mask for '{t.label}' is too small")
        if area > 0.3:
            errors.append(f"mask for '{t.label}' covers {area:.0%} of the image")
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            if iou(boxes[i], boxes[j]) > 0.7:
                errors.append(f"masks '{targets[i].label}' and '{targets[j].label}' overlap heavily")
    if total > 0.7:
        errors.append("masks cover most of the image")
    return errors


def io_status(card: Card) -> str:
    if not card.occlusion_targets or any(t.bbox is None for t in card.occlusion_targets):
        return "needs_masks"
    if mask_errors(card.occlusion_targets):
        return "needs_masks"
    if all(t.source in TRUSTED_SOURCES for t in card.occlusion_targets):
        return "ready"
    return "ai_boxes"


def _to_page(box: Sequence[float], region: Sequence[float]) -> List[float]:
    rx0, ry0, rx1, ry1 = region
    w, h = rx1 - rx0, ry1 - ry0
    return [rx0 + box[0] * w, ry0 + box[1] * h, rx0 + box[2] * w, ry0 + box[3] * h]


def _from_page(box: Sequence[float], region: Sequence[float]) -> List[float]:
    x0, y0, x1, y1, _ = to_region((*box, ""), region)
    return [round(min(1.0, max(0.0, v)), 4) for v in (x0, y0, x1, y1)]


def resolve_card(card: Card, pdf_words: List[Word], job: "Job") -> None:
    """Locate every target label. Boxes are worked out in page coordinates, the crop is widened
    if it clipped a located label, and boxes are finally stored relative to the (new) image."""
    if card.card_type != CardType.image_occlusion or not card.image_references:
        return
    ref = card.image_references[0]
    region = region_of(card)
    inside_words = [w for w in pdf_words if inside(w, region)]
    used_in: set = set()
    used_all: set = set()
    ocr_words: Optional[List[Word]] = None
    page_boxes: Dict[int, List[float]] = {}
    for idx, target in enumerate(card.occlusion_targets):
        if target.source == "manual" and target.bbox:
            page_boxes[idx] = _to_page(target.bbox, region)
            continue
        box = find_label(target.label, inside_words, used_in) or find_label(target.label, pdf_words, used_all)
        if box:
            page_boxes[idx], target.source = box, "pdf_text"
            continue
        if ocr_words is None:
            ocr_words = []
            if ocr.available():
                with load_reference_image(ref, job.slide_map) as im:
                    ocr_words = [(*_to_page(w[:4], region), w[4]) for w in ocr.image_words(im)]
        box = find_label(target.label, ocr_words, None)
        if box:
            page_boxes[idx], target.source = box, "ocr"
        elif target.bbox:
            page_boxes[idx], target.source = _to_page(target.bbox, region), "ai"
    if ref.kind == ImageKind.crop and page_boxes:
        located = [page_boxes[i] for i, t in enumerate(card.occlusion_targets) if i in page_boxes and t.source != "ai"]
        if located:
            margin = 0.01
            grown = [
                round(max(0.0, min([region[0]] + [b[0] - margin for b in located])), 4),
                round(max(0.0, min([region[1]] + [b[1] - margin for b in located])), 4),
                round(min(1.0, max([region[2]] + [b[2] + margin for b in located])), 4),
                round(min(1.0, max([region[3]] + [b[3] + margin for b in located])), 4),
            ]
            if grown != list(region):
                ref.bbox = grown
                card.extra_fields["io_crop_expanded"] = "1"
                region = tuple(grown)
    for idx, target in enumerate(card.occlusion_targets):
        target.bbox = _from_page(page_boxes[idx], region) if idx in page_boxes else None
    status = io_status(card)
    card.extra_fields["io_status"] = status
    missing = [t.label for t in card.occlusion_targets if t.bbox is None]
    if missing:
        card.extra_fields["io_missing"] = ", ".join(missing)
    else:
        card.extra_fields.pop("io_missing", None)


def resolve_slide(result: SlideResult, job: "Job") -> None:
    io_cards = [c for c in result.cards if c.card_type == CardType.image_occlusion]
    if not io_cards:
        return
    words = pdf_extract.page_words(job.pdf_path, result.slide_number) if job.pdf_path.exists() else []
    for card in io_cards:
        ref_slide = card.image_references[0].slide_number if card.image_references else result.slide_number
        card_words = words if ref_slide == result.slide_number else pdf_extract.page_words(job.pdf_path, ref_slide)
        resolve_card(card, card_words, job)


def occlusion_field(targets: List[OcclusionTarget], grouped: bool = False) -> str:
    """Anki native IO 'Occlusion' field: one cloze ordinal per mask (or all on c1 if grouped)."""
    parts = []
    for i, t in enumerate(t for t in targets if t.bbox):
        x0, y0, x1, y1 = t.bbox  # type: ignore[misc]
        ordinal = 1 if grouped else i + 1
        shape = f"image-occlusion:rect:left={x0:.4f}:top={y0:.4f}:width={x1 - x0:.4f}:height={y1 - y0:.4f}:oi=1"
        parts.append("{{c%d::%s}}" % (ordinal, shape))
    return "<br>".join(parts)


def occlusion_task(card: Card, media_name: str) -> Dict:
    """Portable description of an IO candidate for manual completion (e.g. in Anki's IO editor)."""
    return {
        "card_id": card.id,
        "slide": card.source_slide,
        "header": card.front,
        "image": media_name,
        "image_reference": card.image_references[0].model_dump(mode="json") if card.image_references else None,
        "status": card.extra_fields.get("io_status", "needs_masks"),
        "targets": [t.model_dump(mode="json") for t in card.occlusion_targets],
    }
