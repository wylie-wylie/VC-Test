import pytest

from anki_pipeline import ocr, occlusion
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


def test_occlusion_field_format():
    targets = [OcclusionTarget(label="a", bbox=[0.1, 0.2, 0.4, 0.3]), OcclusionTarget(label="b", bbox=[0.5, 0.5, 0.7, 0.6])]
    field = occlusion.occlusion_field(targets)
    assert field.startswith("{{c1::image-occlusion:rect:left=0.1000:top=0.2000:width=0.3000:height=0.1000:oi=1}}")
    assert "{{c2::image-occlusion:rect:left=0.5000" in field
