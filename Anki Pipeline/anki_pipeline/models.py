"""Pydantic schemas shared by every stage of the pipeline."""
from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator, model_validator


class CardType(str, Enum):
    basic = "basic"
    bidirectional = "bidirectional"
    cloze = "cloze"
    sequence = "sequence"
    image_occlusion = "image_occlusion"


class HierarchyRole(str, Enum):
    overview = "overview"
    detail = "detail"


class ImageKind(str, Enum):
    full_slide = "full_slide"
    crop = "crop"


class Placement(str, Enum):
    front = "front"
    back = "back"


class CoverageStatus(str, Enum):
    carded = "carded"
    folded = "folded"
    occluded = "occluded"
    skipped = "skipped"


def _clamp_bbox(values: Optional[List[float]]) -> Optional[List[float]]:
    if values is None:
        return None
    if len(values) != 4:
        raise ValueError("bbox must have 4 numbers [x0, y0, x1, y1]")
    nums = [float(v) for v in values]
    # Some models answer in percent; normalise to 0-1.
    if max(nums) > 1.0 and max(nums) <= 100.0:
        nums = [v / 100.0 for v in nums]
    nums = [min(1.0, max(0.0, v)) for v in nums]
    x0, y0, x1, y1 = nums
    x0, x1 = sorted((x0, x1))
    y0, y1 = sorted((y0, y1))
    if x1 - x0 < 0.01 or y1 - y0 < 0.01:
        raise ValueError("bbox has (near) zero area")
    return [round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)]


class ImageReference(BaseModel):
    kind: ImageKind = ImageKind.full_slide
    slide_number: int
    bbox: Optional[List[float]] = Field(
        default=None, description="Normalised [x0, y0, x1, y1] on the slide; required for crops"
    )
    placement: Placement = Placement.back
    caption: Optional[str] = None

    @field_validator("bbox")
    @classmethod
    def _bbox(cls, v):
        return _clamp_bbox(v)

    @model_validator(mode="after")
    def _crop_needs_bbox(self):
        if self.kind == ImageKind.crop and self.bbox is None:
            raise ValueError("crop image reference requires a bbox")
        if self.kind == ImageKind.full_slide:
            self.bbox = None
        return self


class OcclusionTarget(BaseModel):
    label: str
    bbox: Optional[List[float]] = Field(
        default=None, description="Normalised [x0, y0, x1, y1] relative to the referenced image"
    )
    hint: Optional[str] = None
    source: str = "ai"

    @field_validator("bbox")
    @classmethod
    def _bbox(cls, v):
        return _clamp_bbox(v)


class Card(BaseModel):
    id: str = ""
    card_type: CardType
    front: str = ""
    back: str = ""
    cloze_text: str = ""
    sequence_steps: List[str] = Field(default_factory=list)
    extra: str = ""
    tags: List[str] = Field(default_factory=list)
    image_references: List[ImageReference] = Field(default_factory=list)
    occlusion_targets: List[OcclusionTarget] = Field(default_factory=list)
    source_slide: int
    parent_id: Optional[str] = None
    hierarchy_role: Optional[HierarchyRole] = None
    extra_fields: Dict[str, str] = Field(default_factory=dict)
    edited: bool = False

    @field_validator("tags", mode="before")
    @classmethod
    def _tags(cls, v):
        if v is None:
            return []
        if isinstance(v, str):
            v = v.replace(",", " ").split()
        return [str(t).strip().replace(" ", "_") for t in v if str(t).strip()]


class CoverageItem(BaseModel):
    item: str
    status: CoverageStatus
    card_ids: List[str] = Field(default_factory=list)
    reason: Optional[str] = None


class VisualDecision(BaseModel):
    description: str
    kind: str = "other"
    decision: str = Field(description="occlude | attach | ignore")
    reason: Optional[str] = None
    bbox: Optional[List[float]] = None

    @field_validator("bbox")
    @classmethod
    def _bbox(cls, v):
        try:
            return _clamp_bbox(v)
        except ValueError:
            return None


class MalformedCard(BaseModel):
    slide_number: int
    reason: str
    raw: Any


class SlideResult(BaseModel):
    slide_number: int
    slide_topic: str = ""
    cards: List[Card] = Field(default_factory=list)
    coverage: List[CoverageItem] = Field(default_factory=list)
    visuals: List[VisualDecision] = Field(default_factory=list)
    no_cards_reason: Optional[str] = None
    malformed: List[MalformedCard] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    status: str = "done"  # done | failed
    error: Optional[str] = None
    model: Optional[str] = None


class SlideInfo(BaseModel):
    number: int
    text: str
    ocr_text: str = ""
    image_path: str
    ai_image_path: str
    width_px: int
    height_px: int
    page_width_pt: float
    page_height_pt: float
    has_images: bool = False
    drawing_count: int = 0

    @property
    def combined_text(self) -> str:
        if self.ocr_text and len(self.text.strip()) < 40:
            return (self.text + "\n[OCR]\n" + self.ocr_text).strip()
        return self.text


class DeckReport(BaseModel):
    notes_by_type: Dict[str, int] = Field(default_factory=dict)
    media_files: List[str] = Field(default_factory=list)
    occlusion_notes: int = 0
    occlusion_tasks: int = 0
    skipped_cards: List[str] = Field(default_factory=list)
