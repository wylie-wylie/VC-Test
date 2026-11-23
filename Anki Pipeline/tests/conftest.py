from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Callable, List, Union

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from anki_pipeline import ai_client  # noqa: E402
from anki_pipeline.ai_client import AIError, AIResponse, BaseClient  # noqa: E402
from anki_pipeline.config import Settings  # noqa: E402
from anki_pipeline.job import Job  # noqa: E402
import make_fixture  # noqa: E402


@pytest.fixture(scope="session")
def fixture_pdf(tmp_path_factory) -> Path:
    return make_fixture.build(tmp_path_factory.mktemp("pdf") / "renal_fixture.pdf")


@pytest.fixture
def settings(tmp_path) -> Settings:
    s = Settings()
    s.workdir = tmp_path / "work"
    s.render_dpi = 110
    s.max_retries = 2
    s.provider = "offline"
    s.model = ""
    return s


@pytest.fixture
def job(settings, fixture_pdf) -> Job:
    j = Job.create(settings, fixture_pdf.read_bytes(), "Renal Fixture.pdf")
    j.extract(settings)
    return j


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(ai_client.time, "sleep", lambda s: None)


class ScriptedClient(BaseClient):
    """Returns queued responses; a callable is called with the prompt, an exception is raised."""

    name = "scripted"

    def __init__(self, script: List[Union[str, Exception, Callable]]):
        super().__init__("scripted-model")
        self.script = list(script)
        self.calls: List[list] = []

    def generate(self, system, turns):
        self.calls.append(turns)
        if not self.script:
            raise AssertionError("ScriptedClient ran out of responses")
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        if callable(item):
            item = item(turns[-1].text)
        if isinstance(item, AIResponse):
            return item
        return AIResponse(text=item, model="scripted-model")


def slide_json(n: int, **overrides) -> dict:
    """A realistic, valid per-slide answer for the fixture lecture."""
    canned = {
        1: {"slide_number": 1, "slide_topic": "Title", "no_cards_reason": "Title slide", "cards": [], "coverage": []},
        2: {
            "slide_number": 2,
            "slide_topic": "Functions of the Kidney",
            "cards": [
                {"id": "a", "card_type": "basic", "front": "What are the 4 functions of the kidney?",
                 "back": "<ul><li>Fluid/electrolyte balance</li><li>Waste excretion</li><li>Acid-base balance</li><li>Hormone secretion</li></ul>",
                 "hierarchy_role": "overview", "tags": ["kidney functions"]},
                {"id": "b", "card_type": "basic", "front": "Which hormones does the kidney secrete?",
                 "back": "Renin, erythropoietin, calcitriol", "parent_id": "a", "hierarchy_role": "detail"},
                {"id": "c", "card_type": "cloze", "cloze_text": "Normal GFR is {{c1::125 mL/min}}; plasma pH is kept at {{c2::7.40}}.",
                 "image_references": [{"kind": "full_slide", "slide_number": 2, "placement": "back"}]},
                {"id": "d", "card_type": "basic", "front": "Which metabolic wastes does the kidney excrete?", "back": "Urea, creatinine"},
            ],
            "coverage": [{"item": "functions list", "status": "carded", "card_ids": ["a", "b", "c", "d"]}],
        },
        3: {
            "slide_number": 3,
            "slide_topic": "The Nephron",
            "visuals": [{"description": "nephron diagram", "kind": "labeled_diagram", "decision": "occlude", "bbox": [0.15, 0.15, 0.85, 0.95]}],
            "cards": [
                {"id": "io", "card_type": "image_occlusion", "front": "Label the nephron",
                 "image_references": [{"kind": "crop", "slide_number": 3, "bbox": [0.15, 0.15, 0.85, 0.95]}],
                 "occlusion_targets": [{"label": "Glomerulus"}, {"label": "Proximal tubule"}, {"label": "Loop of Henle"}, {"label": "Collecting duct"}]},
                {"id": "seq", "card_type": "sequence", "front": "Order of filtrate flow through the nephron?",
                 "sequence_steps": ["Glomerulus", "Proximal tubule", "Loop of Henle", "Collecting duct"],
                 "image_references": [{"kind": "crop", "slide_number": 3, "bbox": [0.15, 0.15, 0.85, 0.95]}]},
                {"id": "rev", "card_type": "bidirectional", "front": "Glomerulus", "back": "Capillary tuft where filtration occurs",
                 "image_references": [{"kind": "crop", "slide_number": 3, "bbox": [0.15, 0.15, 0.85, 0.95]}]},
            ],
            "coverage": [{"item": "diagram labels", "status": "occluded", "card_ids": ["io"]}],
        },
        4: {
            "slide_number": 4,
            "slide_topic": "Bowman's capsule",
            "cards": [
                {"id": "io2", "card_type": "image_occlusion", "front": "Label the renal corpuscle",
                 "image_references": [{"kind": "full_slide", "slide_number": 4}],
                 "occlusion_targets": [{"label": "Bowman's capsule"}, {"label": "Podocytes"}]},
            ],
            "coverage": [{"item": "corpuscle labels", "status": "occluded", "card_ids": ["io2"]}],
        },
    }
    data = json.loads(json.dumps(canned[n]))
    data.update(overrides)
    return data


def response_for(*numbers: int) -> str:
    return json.dumps({"slides": [slide_json(n) for n in numbers]})


@pytest.fixture
def scripted():
    return ScriptedClient


__all__ = ["ScriptedClient", "slide_json", "response_for", "AIError"]
