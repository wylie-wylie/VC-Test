"""Helpers for the Streamlit drawable-canvas mask editor.

Uses ``streamlit-drawable-canvas`` 0.9.x (Components v1). Newer 0.10+ builds
currently fail to import under Streamlit 1.65 (asset_dir packaging), so we pin
0.9.3 and patch ``image_to_url`` which Streamlit moved out of ``elements.image``.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

from .models import OcclusionTarget
from .occlusion import canvas_boxes_to_targets, targets_to_canvas_boxes

# Soft max canvas width so the editor fits a Streamlit column.
MAX_CANVAS_WIDTH = 900


def patch_streamlit_image_to_url() -> None:
    """Restore ``streamlit.elements.image.image_to_url`` for canvas 0.9.x."""
    try:
        import streamlit.elements.image as st_image
    except Exception:
        return
    if hasattr(st_image, "image_to_url"):
        return
    try:
        from streamlit.elements.lib.image_utils import image_to_url
    except Exception:
        return
    st_image.image_to_url = image_to_url  # type: ignore[attr-defined]


def load_st_canvas():
    """Import ``st_canvas`` after applying the Streamlit compatibility patch."""
    patch_streamlit_image_to_url()
    from streamlit_drawable_canvas import st_canvas

    return st_canvas


def canvas_size(image_width: int, image_height: int, max_width: int = MAX_CANVAS_WIDTH) -> Tuple[int, int]:
    if image_width <= 0 or image_height <= 0:
        return max_width, int(max_width * 0.6)
    scale = min(1.0, max_width / float(image_width))
    return max(1, int(image_width * scale)), max(1, int(image_height * scale))


def fabric_drawing_from_targets(
    targets: Sequence[OcclusionTarget],
    width: int,
    height: int,
    *,
    fill: str = "rgba(230, 80, 60, 0.35)",
    stroke: str = "#e6503c",
) -> Dict[str, Any]:
    """Build a Fabric.js ``initial_drawing`` dict for canvas 0.9.x rect mode."""
    objects: List[Dict[str, Any]] = []
    for box in targets_to_canvas_boxes(targets, width, height):
        objects.append(
            {
                "type": "rect",
                "version": "4.4.0",
                "originX": "left",
                "originY": "top",
                "left": box["left"],
                "top": box["top"],
                "width": box["width"],
                "height": box["height"],
                "fill": fill,
                "stroke": stroke,
                "strokeWidth": 2,
                "scaleX": 1,
                "scaleY": 1,
                "angle": 0,
                # Persist the label through Fabric JSON round-trips when possible.
                "label": box["label"],
            }
        )
    return {"version": "4.4.0", "objects": objects}


def _rect_pixel_box(obj: Dict[str, Any]) -> Optional[Dict[str, float]]:
    if str(obj.get("type", "")).lower() != "rect":
        return None
    scale_x = float(obj.get("scaleX", 1) or 1)
    scale_y = float(obj.get("scaleY", 1) or 1)
    width = float(obj.get("width", 0) or 0) * scale_x
    height = float(obj.get("height", 0) or 0) * scale_y
    left = float(obj.get("left", 0) or 0)
    top = float(obj.get("top", 0) or 0)
    origin_x = obj.get("originX", "left")
    origin_y = obj.get("originY", "top")
    if origin_x == "center":
        left -= width / 2
    elif origin_x == "right":
        left -= width
    if origin_y == "center":
        top -= height / 2
    elif origin_y == "bottom":
        top -= height
    if width <= 1 or height <= 1:
        return None
    return {
        "label": str(obj.get("label") or ""),
        "left": left,
        "top": top,
        "width": width,
        "height": height,
    }


def targets_from_canvas_json(
    json_data: Optional[Dict[str, Any]],
    width: int,
    height: int,
    *,
    fallback_labels: Optional[Sequence[str]] = None,
    default_label: str = "label",
) -> List[OcclusionTarget]:
    """Parse Fabric rects from canvas ``json_data`` into occlusion targets."""
    if not json_data:
        return []
    boxes: List[Dict[str, float]] = []
    labels = list(fallback_labels or [])
    for i, obj in enumerate(json_data.get("objects") or []):
        if not isinstance(obj, dict):
            continue
        box = _rect_pixel_box(obj)
        if box is None:
            continue
        label = (box.get("label") or "").strip()
        if not label:
            label = labels[i] if i < len(labels) else ""
        if not label:
            label = default_label if default_label else f"label_{i + 1}"
        box["label"] = label
        boxes.append(box)
    return canvas_boxes_to_targets(boxes, width, height, source="manual")
