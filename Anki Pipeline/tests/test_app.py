"""Headless smoke test of the Streamlit UI with the offline provider."""
import io
from pathlib import Path

import pytest
import streamlit as st

testing = pytest.importorskip("streamlit.testing.v1")

APP = str(Path(__file__).resolve().parent.parent / "app.py")


class FakeUpload(io.BytesIO):
    def __init__(self, path: Path, name=None):
        super().__init__(path.read_bytes())
        self.name = name or path.name

    def getvalue(self):
        return super().getvalue()


def _review_slide_input(at):
    return next(ni for ni in at.number_input if str(ni.key).startswith("review_slide"))


@pytest.fixture
def app(monkeypatch, tmp_path, fixture_pdf):
    monkeypatch.setenv("ANKI_PIPELINE_WORKDIR", str(tmp_path / "work"))
    monkeypatch.setenv("ANKI_PIPELINE_PROVIDER", "offline")
    monkeypatch.setenv("ANKI_PIPELINE_RENDER_DPI", "100")
    # Single object still supported (normalize_uploads); multi returns a list.
    monkeypatch.setattr(st, "file_uploader", lambda *a, **k: FakeUpload(fixture_pdf))
    at = testing.AppTest.from_file(APP, default_timeout=120)
    at.run()
    assert not at.exception, at.exception
    return at


def _button(at, label):
    return next(b for b in at.button if b.label.startswith(label))


def test_generate_review_export_flow(app):
    at = app
    assert any(m.label == "Slides" and m.value == "4" for m in at.metric)
    _button(at, "Generate pending slides").click().run()
    assert not at.exception, at.exception
    assert any(m.label == "Slides done" and m.value == "4/4" for m in at.metric)
    cards = next(m for m in at.metric if m.label == "Cards")
    assert int(cards.value) > 0
    # review tab: go to slide 2 and edit the first card
    _review_slide_input(at).set_value(2).run()
    fronts = [t for t in at.text_area if t.label == "Front"]
    assert fronts
    fronts[0].set_value("Edited question?")
    next(b for b in at.button if b.label == "Save").click().run()
    assert not at.exception, at.exception
    assert any(t.value == "Edited question?" for t in at.text_area)
    # export
    _button(at, "Build .apkg").click().run()
    assert not at.exception, at.exception
    assert any("Deck ready" in s.value for s in at.success)


def test_multi_pdf_upload_keeps_separate_results(monkeypatch, tmp_path, fixture_pdf):
    """Two different PDFs get separate session slots, multi-file controls, and per-file export."""
    import fitz

    other = tmp_path / "Lecture_B.pdf"
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Other lecture — filtration fraction is 0.20")
    doc.save(other)
    doc.close()

    monkeypatch.setenv("ANKI_PIPELINE_WORKDIR", str(tmp_path / "work"))
    monkeypatch.setenv("ANKI_PIPELINE_PROVIDER", "offline")
    monkeypatch.setenv("ANKI_PIPELINE_RENDER_DPI", "100")
    uploads = [
        FakeUpload(fixture_pdf, "Lecture_A.pdf"),
        FakeUpload(other, "Lecture_B.pdf"),
    ]
    monkeypatch.setattr(st, "file_uploader", lambda *a, **k: uploads)
    at = testing.AppTest.from_file(APP, default_timeout=120)
    at.run()
    assert not at.exception, at.exception
    assert any(s.label == "Active lecture" for s in at.selectbox)
    assert any(b.label.startswith("Generate pending for all PDFs") for b in at.button)
    _button(at, "Generate pending for all PDFs").click().run()
    assert not at.exception, at.exception
    _button(at, "Build .apkg").click().run()
    assert not at.exception, at.exception
    assert any("Deck ready" in s.value for s in at.success)
    assert sum(1 for s in at.success if "Deck ready" in s.value) >= 1
