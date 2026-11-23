from pathlib import Path

import pytest
from PIL import Image

from anki_pipeline import ocr, pdf_extract


def test_page_count(fixture_pdf):
    assert pdf_extract.page_count(fixture_pdf) == 4


def test_extract_renders_every_page_in_order(job, settings):
    slides = job.slides
    assert [s.number for s in slides] == [1, 2, 3, 4]
    for s in slides:
        assert Path(s.image_path).exists() and Path(s.ai_image_path).exists()
        with Image.open(s.image_path) as im:
            # 960pt wide at the configured DPI
            assert im.width == pytest.approx(960 * settings.render_dpi / 72, abs=2)
        assert s.width_px > 0 and s.height_px > 0


def test_text_extraction(job):
    s1, s2, s3, s4 = job.slides
    assert "Renal Physiology I" in s1.text
    assert "125 mL/min" in s2.text and "7.40" in s2.text
    assert "Loop of Henle" in s3.text
    assert s4.text == ""  # diagram-only slide
    assert s4.has_images


@pytest.mark.skipif(not ocr.available(), reason="tesseract not installed")
def test_ocr_fallback_for_image_only_slide(job):
    s4 = job.slides[3]
    assert "Podocytes" in s4.ocr_text
    assert "Podocytes" in s4.combined_text


def test_manifest_cache_reused(job, settings):
    first = job.slides
    again = job.extract(settings)
    assert [s.model_dump() for s in again] == [s.model_dump() for s in first]


def test_page_words_normalised(fixture_pdf):
    words = pdf_extract.page_words(fixture_pdf, 3)
    assert any(w[4] == "Glomerulus" for w in words)
    assert all(0 <= w[0] <= 1 and 0 <= w[3] <= 1 for w in words)
