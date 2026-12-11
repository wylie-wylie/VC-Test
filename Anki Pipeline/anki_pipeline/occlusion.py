"""Image-occlusion support. Never blocks the deck: anything unresolved becomes a task.

Flow for each ``image_occlusion`` card:
1. The AI names the labels to hide (``occlusion_targets``), optionally with rough boxes.
2. Each label is located in the referenced image using PDF word boxes (exact for vector text),
   then Tesseract OCR on the rendered image (for labels baked into raster images).
3. Matches in the title band / margins are rejected when better candidates exist; suspicious
   AI boxes (too large, too high) are dropped and flagged.
4. Masks are validated; the card's ``extra_fields['io_status']`` becomes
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
Match = Tuple[float, List[float], Tuple[int, int]]  # score, box, word index span

MATCH_THRESHOLD = 0.82
TRUSTED_SOURCES = ("pdf_text", "ocr", "manual")

# Placement heuristics (normalised to the referenced image / crop).
TITLE_BAND_Y = 0.12  # top band where slide titles / headers usually sit
FOOTER_BAND_Y = 0.93
SIDE_MARGIN = 0.015
MAX_LABEL_AREA = 0.06  # a single anatomy label rarely covers >6% of the image
MAX_LABEL_WIDTH = 0.55  # titles are often very wide
MAX_LABEL_HEIGHT = 0.18
MIN_LABEL_AREA = 0.00005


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


def box_center(box: Sequence[float]) -> Tuple[float, float]:
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


def box_area(box: Sequence[float]) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def in_title_band(box: Sequence[float], band: float = TITLE_BAND_Y) -> bool:
    _, cy = box_center(box)
    return cy < band


def in_footer_band(box: Sequence[float], band: float = FOOTER_BAND_Y) -> bool:
    _, cy = box_center(box)
    return cy > band


def in_side_margin(box: Sequence[float], margin: float = SIDE_MARGIN) -> bool:
    cx, _ = box_center(box)
    return cx < margin or cx > (1.0 - margin)


def placement_penalty(box: Sequence[float]) -> float:
    """Lower is better. Penalise title/footer/margin hits and oversized boxes."""
    penalty = 0.0
    area = box_area(box)
    width = box[2] - box[0]
    height = box[3] - box[1]
    if in_title_band(box):
        penalty += 0.45
    if in_footer_band(box):
        penalty += 0.15
    if in_side_margin(box):
        penalty += 0.08
    if area > MAX_LABEL_AREA:
        penalty += min(0.5, (area - MAX_LABEL_AREA) * 4)
    if width > MAX_LABEL_WIDTH:
        penalty += 0.25
    if height > MAX_LABEL_HEIGHT:
        penalty += 0.2
    # Slight preference for compact label-sized boxes.
    if 0.0002 <= area <= 0.02:
        penalty -= 0.03
    return penalty


def is_suspicious_box(box: Sequence[float], *, allow_title: bool = False) -> bool:
    """True when a box looks like a title/header or covers too much of the image."""
    area = box_area(box)
    width = box[2] - box[0]
    height = box[3] - box[1]
    if area > MAX_LABEL_AREA or width > MAX_LABEL_WIDTH or height > MAX_LABEL_HEIGHT:
        return True
    if not allow_title and in_title_band(box):
        return True
    return False


def pad_box(box: List[float], pad: float = 0.006) -> List[float]:
    x0, y0, x1, y1 = box
    return [
        round(max(0.0, x0 - pad), 4),
        round(max(0.0, y0 - pad), 4),
        round(min(1.0, x1 + pad), 4),
        round(min(1.0, y1 + pad), 4),
    ]


def _candidate_matches(label: str, words: List[Word], used: Optional[set] = None) -> List[Match]:
    target = _norm(label)
    if not target or not words:
        return []
    n_tokens = max(1, len(target.split()))
    used = used if used is not None else set()
    matches: List[Match] = []
    for size in {max(1, n_tokens - 1), n_tokens, n_tokens + 1}:
        for i in range(0, len(words) - size + 1):
            if any(j in used for j in range(i, i + size)):
                continue
            joined = _norm(" ".join(w[4] for w in words[i : i + size]))
            if not joined:
                continue
            score = SequenceMatcher(None, target, joined).ratio()
            if score < MATCH_THRESHOLD:
                continue
            chunk = words[i : i + size]
            box = pad_box(
                [
                    min(w[0] for w in chunk),
                    min(w[1] for w in chunk),
                    max(w[2] for w in chunk),
                    max(w[3] for w in chunk),
                ]
            )
            matches.append((score, box, (i, i + size)))
    return matches


def rank_matches(matches: List[Match]) -> List[Match]:
    """Prefer high fuzzy score, then low placement penalty; drop pure title-band hits when alternatives exist."""
    if not matches:
        return []
    non_title = [m for m in matches if not in_title_band(m[1])]
    pool = non_title if non_title else []
    # If every match is in the title band, reject all — better unmatched than masking a title.
    if not pool:
        return []
    ranked = sorted(pool, key=lambda m: (-(m[0] - placement_penalty(m[1])), placement_penalty(m[1]), box_area(m[1])))
    return ranked


def find_label(label: str, words: List[Word], used: Optional[set] = None) -> Optional[List[float]]:
    """Find the best run of consecutive words matching ``label``; returns a union box.

    Prefers anatomy-label placements: rejects title-band / oversized matches when better
    candidates exist, and refuses a title-band-only match entirely.
    """
    used = used if used is not None else set()
    ranked = rank_matches(_candidate_matches(label, words, used))
    if not ranked:
        return None
    _score, box, (i, j) = ranked[0]
    # Final gate: refuse title-band or grossly oversized placements.
    if in_title_band(box) or box_area(box) > MAX_LABEL_AREA * 1.5 or (box[2] - box[0]) > MAX_LABEL_WIDTH:
        return None
    used.update(range(i, j))
    return box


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
            errors.append(f"mask for '{t.label}' is unmatched")
            continue
        x0, y0, x1, y1 = t.bbox
        area = (x1 - x0) * (y1 - y0)
        total += area
        if area < MIN_LABEL_AREA:
            errors.append(f"mask for '{t.label}' is too small")
        if area > MAX_LABEL_AREA:
            errors.append(f"mask for '{t.label}' covers {area:.0%} of the image (likely too large)")
        if (x1 - x0) > MAX_LABEL_WIDTH:
            errors.append(f"mask for '{t.label}' is unusually wide (likely a title)")
        if in_title_band(t.bbox) and t.source != "manual":
            errors.append(f"mask for '{t.label}' sits in the top title band")
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            if iou(boxes[i], boxes[j]) > 0.7:
                errors.append(f"masks '{targets[i].label}' and '{targets[j].label}' overlap heavily")
    if total > 0.7:
        errors.append("masks cover most of the image")
    return errors


def mask_warnings(targets: List[OcclusionTarget]) -> List[str]:
    """Soft flags that do not force ``needs_masks`` by themselves."""
    warnings = []
    for t in targets:
        if not t.bbox:
            continue
        if in_footer_band(t.bbox):
            warnings.append(f"mask for '{t.label}' is near the footer")
        if t.source == "ai":
            warnings.append(f"mask for '{t.label}' is an AI guess — verify placement")
    return warnings


def _blocking_mask_problems(targets: List[OcclusionTarget]) -> List[str]:
    """Severe problems that keep a card out of native IO export."""
    problems = []
    boxes = [t.bbox for t in targets if t.bbox]
    total = 0.0
    for t in targets:
        if not t.bbox:
            problems.append(f"mask for '{t.label}' is unmatched")
            continue
        area = box_area(t.bbox)
        total += area
        if area < MIN_LABEL_AREA:
            problems.append(f"mask for '{t.label}' is too small")
        # Hard ceiling is looser than the soft MAX_LABEL_AREA flag used in mask_errors.
        if area > 0.15 or (t.bbox[2] - t.bbox[0]) > 0.7:
            problems.append(f"mask for '{t.label}' is far too large")
        if in_title_band(t.bbox) and t.source != "manual":
            problems.append(f"mask for '{t.label}' sits in the top title band")
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            if iou(boxes[i], boxes[j]) > 0.7:
                problems.append(f"masks '{targets[i].label}' and '{targets[j].label}' overlap heavily")
    if total > 0.7:
        problems.append("masks cover most of the image")
    return problems


def io_status(card: Card) -> str:
    if not card.occlusion_targets or any(t.bbox is None for t in card.occlusion_targets):
        return "needs_masks"
    if _blocking_mask_problems(card.occlusion_targets):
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


def _drop_suspicious_ai_box(target: OcclusionTarget, region_box: Sequence[float]) -> bool:
    """Return True if an AI (or unresolved) box should be discarded."""
    if target.source == "manual":
        return False
    return is_suspicious_box(region_box)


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
    dropped: List[str] = []
    for idx, target in enumerate(card.occlusion_targets):
        if target.source == "manual" and target.bbox:
            page_boxes[idx] = _to_page(target.bbox, region)
            continue
        # Prefer PDF text inside the crop, then whole page, then OCR on the rendered image.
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
            continue
        if target.bbox:
            rel = list(target.bbox)
            if _drop_suspicious_ai_box(target, rel):
                dropped.append(target.label)
                target.bbox = None
                target.source = "ai"
            else:
                page_boxes[idx], target.source = _to_page(rel, region), "ai"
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
        if idx in page_boxes:
            rel = _from_page(page_boxes[idx], region)
            # After crop remap, drop non-manual boxes that still look like titles / banners.
            if target.source != "manual" and is_suspicious_box(rel):
                dropped.append(target.label)
                target.bbox = None
            else:
                target.bbox = rel
        else:
            target.bbox = None
    # Deduplicate dropped labels while preserving order.
    seen = set()
    dropped_unique = []
    for label in dropped:
        if label not in seen:
            seen.add(label)
            dropped_unique.append(label)
    status = io_status(card)
    card.extra_fields["io_status"] = status
    missing = [t.label for t in card.occlusion_targets if t.bbox is None]
    if missing:
        card.extra_fields["io_missing"] = ", ".join(missing)
    else:
        card.extra_fields.pop("io_missing", None)
    if dropped_unique:
        card.extra_fields["io_dropped"] = ", ".join(dropped_unique)
    else:
        card.extra_fields.pop("io_dropped", None)
    warns = mask_warnings(card.occlusion_targets)
    if warns:
        card.extra_fields["io_warnings"] = "; ".join(warns)
    else:
        card.extra_fields.pop("io_warnings", None)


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


# --- Visual editor helpers (normalised <-> canvas pixel boxes) -----------------


def targets_to_canvas_boxes(
    targets: Sequence[OcclusionTarget], width: int, height: int
) -> List[Dict[str, float]]:
    """Convert occlusion targets to streamlit-drawable-canvas ``boxes`` dicts in pixel space."""
    out: List[Dict[str, float]] = []
    for t in targets:
        if not t.bbox:
            continue
        x0, y0, x1, y1 = t.bbox
        out.append(
            {
                "label": t.label,
                "left": float(x0) * width,
                "top": float(y0) * height,
                "width": max(1.0, (float(x1) - float(x0)) * width),
                "height": max(1.0, (float(y1) - float(y0)) * height),
            }
        )
    return out


def canvas_boxes_to_targets(
    boxes: Sequence[Dict], width: int, height: int, *, source: str = "manual"
) -> List[OcclusionTarget]:
    """Convert canvas pixel boxes back into ``OcclusionTarget``s (normalised 0–1)."""
    if width <= 0 or height <= 0:
        return []
    targets: List[OcclusionTarget] = []
    for box in boxes:
        label = str(box.get("label") or "").strip() or "label"
        left = float(box.get("left", 0))
        top = float(box.get("top", 0))
        bw = float(box.get("width", 0))
        bh = float(box.get("height", 0))
        if bw <= 1 or bh <= 1:
            continue
        x0 = left / width
        y0 = top / height
        x1 = (left + bw) / width
        y1 = (top + bh) / height
        try:
            targets.append(OcclusionTarget(label=label, bbox=[x0, y0, x1, y1], source=source))
        except Exception:
            continue
    return targets
