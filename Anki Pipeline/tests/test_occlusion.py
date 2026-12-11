import pytest

from anki_pipeline import ocr, occlusion
from anki_pipeline.canvas_editor import (
    fabric_drawing_from_targets,
    targets_from_canvas_json,
)
from anki_pipeline.generator import Generator
from anki_pipeline.models import OcclusionTarget
from conftest import ScriptedClient, response_for


def _io_card(job, settings, n):
    Generator(job, ScriptedClient([response_for(n)]), settings).run([n])
    return next(c for c in job.load_results()[n].cards if c.card_type.value == "image_occlusion")


def test_labels_located_from_pdf_text(job, settings):
    card = _io_card(job, settings, 3)
    assert card.extra_fields["io_status"] == "ready"
    assert all(t.source == "pdf_text" and t.bbox for t in card.occlusion_targets)
    # the AI crop [0.15,0.15,0.85,0.95] clipped "Collecting duct" (x up to ~0.90): crop is widened
    crop = card.image_references[0].bbox
    assert crop[2] > 0.9 and card.extra_fields.get("io_crop_expanded") == "1"
    glom = card.occlusion_targets[0].bbox
    # "Glomerulus" is at page x 0.198-0.294, y 0.557-0.603 -> relative to the widened crop
    w, h = crop[2] - crop[0], crop[3] - crop[1]
    assert glom[0] == pytest.approx((0.198 - 0.006 - crop[0]) / w, abs=0.01)
    assert glom[1] == pytest.approx((0.557 - 0.006 - crop[1]) / h, abs=0.01)
    assert all(0 <= v <= 1 for t in card.occlusion_targets for v in t.bbox)


@pytest.mark.skipif(not ocr.available(), reason="tesseract not installed")
def test_labels_located_with_ocr_on_raster_slide(job, settings):
    card = _io_card(job, settings, 4)
    sources = {t.label: t.source for t in card.occlusion_targets}
    assert sources["Podocytes"] == "ocr"
    assert card.extra_fields["io_status"] == "ready"


def test_unlocatable_label_needs_masks(job, settings):
    card = _io_card(job, settings, 3)
    card.occlusion_targets.append(OcclusionTarget(label="Distal convoluted tubule"))
    occlusion.resolve_card(card, [], job)
    assert card.extra_fields["io_status"] == "needs_masks"
    assert "Distal" in card.extra_fields["io_missing"]


def test_mask_validation():
    ok = [OcclusionTarget(label="a", bbox=[0.1, 0.1, 0.2, 0.15]), OcclusionTarget(label="b", bbox=[0.5, 0.5, 0.6, 0.55])]
    assert occlusion.mask_errors(ok) == []
    dup = ok + [OcclusionTarget(label="c", bbox=[0.1, 0.1, 0.2, 0.15])]
    assert any("overlap" in e for e in occlusion.mask_errors(dup))
    huge = [OcclusionTarget(label="x", bbox=[0.0, 0.0, 0.9, 0.9])]
    assert occlusion.mask_errors(huge)
    title = [OcclusionTarget(label="Nephron", bbox=[0.1, 0.02, 0.4, 0.08], source="ai")]
    assert any("title band" in e for e in occlusion.mask_errors(title))
    missing = [OcclusionTarget(label="z", bbox=None)]
    assert any("unmatched" in e for e in occlusion.mask_errors(missing))


def test_find_label_rejects_title_band_when_better_exists():
    words = [
        (0.10, 0.02, 0.40, 0.08, "Glomerulus"),  # title-band decoy
        (0.20, 0.55, 0.35, 0.60, "Glomerulus"),  # real label
    ]
    box = occlusion.find_label("Glomerulus", words)
    assert box is not None
    assert box[1] > 0.4


def test_find_label_rejects_title_only_match():
    words = [(0.10, 0.02, 0.50, 0.09, "The"), (0.52, 0.02, 0.80, 0.09, "Nephron")]
    assert occlusion.find_label("The Nephron", words) is None


def test_suspicious_ai_box_dropped(job, settings):
    card = _io_card(job, settings, 3)
    # Replace with a title-band AI guess and no PDF words so matching cannot rescue it.
    card.occlusion_targets = [
        OcclusionTarget(label="Made-up structure", bbox=[0.05, 0.01, 0.55, 0.10], source="ai")
    ]
    occlusion.resolve_card(card, [], job)
    assert card.occlusion_targets[0].bbox is None
    assert "Made-up" in card.extra_fields.get("io_dropped", "")
    assert card.extra_fields["io_status"] == "needs_masks"


def test_occlusion_field_format():
    targets = [OcclusionTarget(label="a", bbox=[0.1, 0.2, 0.4, 0.3]), OcclusionTarget(label="b", bbox=[0.5, 0.5, 0.7, 0.6])]
    field = occlusion.occlusion_field(targets)
    assert field.startswith("{{c1::image-occlusion:rect:left=0.1000:top=0.2000:width=0.3000:height=0.1000:oi=1}}")
    assert "{{c2::image-occlusion:rect:left=0.5000" in field


def test_canvas_round_trip_boxes():
    targets = [
        OcclusionTarget(label="Glomerulus", bbox=[0.2, 0.4, 0.35, 0.48], source="pdf_text"),
        OcclusionTarget(label="Loop of Henle", bbox=[0.5, 0.6, 0.7, 0.68], source="ocr"),
    ]
    drawing = fabric_drawing_from_targets(targets, 800, 450)
    assert len(drawing["objects"]) == 2
    assert drawing["objects"][0]["label"] == "Glomerulus"
    restored = targets_from_canvas_json(drawing, 800, 450)
    assert len(restored) == 2
    assert restored[0].label == "Glomerulus"
    assert restored[0].source == "manual"
    assert restored[0].bbox[0] == pytest.approx(0.2, abs=0.001)
    assert restored[1].bbox[2] == pytest.approx(0.7, abs=0.001)


def test_image_to_url_compat_accepts_legacy_width_int():
    """Canvas 0.9.3 passes width as an int; Streamlit 1.65 needs LayoutConfig."""
    from PIL import Image

    from anki_pipeline.canvas_editor import image_to_url_compat, load_st_canvas, patch_streamlit_image_to_url

    im = Image.new("RGB", (64, 32), color=(200, 40, 40))
    url = image_to_url_compat(im, 64, True, "RGB", "PNG", "test-canvas-bg")
    assert isinstance(url, str) and url
    # Outside a live Streamlit media session this falls back to a data URL.
    assert url.startswith("data:image/") or url.startswith("/")

    patch_streamlit_image_to_url()
    import streamlit.elements.image as st_image

    assert st_image.image_to_url is image_to_url_compat
    # Exercise the same call path streamlit-drawable-canvas uses.
    again = st_image.image_to_url(im, 120, True, "RGB", "PNG", "drawable-canvas-bg-x")
    assert again.startswith("data:image/") or again.startswith("/")
    load_st_canvas()  # import must succeed after patch
