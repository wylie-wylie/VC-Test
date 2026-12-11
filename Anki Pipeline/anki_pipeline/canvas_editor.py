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


def _pil_to_data_url(image: Any, output_format: str = "PNG") -> str:
    """Encode a PIL image (or bytes-like) as a data URL for canvas backgrounds."""
    import base64
    import io

    from PIL import Image

    if not isinstance(image, Image.Image):
        image = Image.open(image).convert("RGB")
    fmt = str(output_format or "PNG").upper()
    if fmt in ("", "AUTO"):
        fmt = "PNG"
    if fmt not in ("PNG", "JPEG", "JPG", "WEBP"):
        fmt = "PNG"
    if fmt == "JPG":
        fmt = "JPEG"
    buf = io.BytesIO()
    save_im = image.convert("RGB") if fmt == "JPEG" else image
    save_im.save(buf, format=fmt)
    mime = "image/jpeg" if fmt == "JPEG" else f"image/{fmt.lower()}"
    return f"data:{mime};base64,{base64.b64encode(buf.getvalue()).decode('ascii')}"


def image_to_url_compat(image, width, clamp, channels, output_format, image_id):
    """Old canvas 0.9.x signature → Streamlit ≥1.44 ``image_to_url``.

    ``streamlit-drawable-canvas==0.9.3`` calls::

        image_to_url(image, width, True, "RGB", "PNG", image_id)

    Modern Streamlit expects ``LayoutConfig`` as the second argument (not an int),
    which produced ``AttributeError: 'int' object has no attribute 'width'``.
    """
    try:
        from streamlit.elements.lib.image_utils import image_to_url as modern
        from streamlit.elements.lib.layout_utils import LayoutConfig

        layout_width: Any
        if isinstance(width, (int, float)):
            layout_width = int(width)
        else:
            layout_width = width
        url = modern(
            image,
            LayoutConfig(width=layout_width),
            clamp,
            channels,
            output_format,
            image_id,
        )
        if url:
            return url
    except Exception:
        pass
    # Fallback when MediaFileManager is unavailable (or modern call failed).
    # Canvas prepends ``server.baseUrlPath`` (usually empty), so data URLs work.
    return _pil_to_data_url(image, str(output_format))


def patch_streamlit_image_to_url() -> None:
    """Install an old-signature ``image_to_url`` on ``streamlit.elements.image``."""
    try:
        import streamlit.elements.image as st_image
    except Exception:
        return
    existing = getattr(st_image, "image_to_url", None)
    if existing is image_to_url_compat:
        return
    st_image.image_to_url = image_to_url_compat  # type: ignore[attr-defined]


def load_st_canvas():
    """Import ``st_canvas`` after applying the Streamlit compatibility patch."""
    patch_streamlit_image_to_url()
    from streamlit_drawable_canvas import st_canvas

    return st_canvas


def ensure_pil_rgb(image: Any):
    """Return a detached RGB ``PIL.Image`` suitable for ``st_canvas`` background_image."""
    from PIL import Image

    if isinstance(image, Image.Image):
        return image.convert("RGB").copy()
    return Image.open(image).convert("RGB")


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
