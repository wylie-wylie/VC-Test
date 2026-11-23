import json

import pytest

from anki_pipeline.models import CardType
from anki_pipeline.parsing import ParseError, extract_json, parse_response
from conftest import response_for, slide_json


def test_parses_valid_response_and_renumbers_ids():
    results, problems = parse_response(response_for(2, 3), [2, 3])
    assert problems == []
    s2 = results[2]
    assert [c.id for c in s2.cards] == ["s2-c1", "s2-c2", "s2-c3", "s2-c4"]
    assert s2.cards[1].parent_id == "s2-c1"
    assert s2.coverage[0].card_ids == ["s2-c1", "s2-c2", "s2-c3", "s2-c4"]
    assert s2.cards[0].tags == ["kidney_functions"]
    assert results[3].cards[0].card_type == CardType.image_occlusion


def test_fenced_json_with_prose():
    text = "Sure! Here you go:\n```json\n" + response_for(2) + "\n```\nHope it helps"
    results, _ = parse_response(text, [2])
    assert len(results[2].cards) == 4


def test_truncated_json_is_partially_recovered():
    full = response_for(2)
    cut = full[: full.index('"id": "d"') - 5]
    results, problems = parse_response(cut, [2])
    assert any("truncated" in p for p in problems)
    assert 1 <= len(results[2].cards) < 4
    assert results[2].warnings


def test_garbage_raises():
    with pytest.raises(ParseError):
        extract_json("I could not read the slide, sorry.")


def test_malformed_cards_are_surfaced_not_dropped():
    data = slide_json(2)
    data["cards"].append({"card_type": "basic", "front": "No source", "image_references": [{"kind": "crop"}]})
    data["cards"].append("just a string")
    data["cards"].append({"card_type": "mystery", "front": "x", "back": "y"})
    results, _ = parse_response(json.dumps({"slides": [data]}), [2])
    assert len(results[2].cards) == 4
    assert len(results[2].malformed) == 3
    reasons = " ".join(m.reason for m in results[2].malformed)
    assert "bbox" in reasons or "crop" in reasons
    assert "card_type" in reasons


def test_missing_and_unexpected_slides_reported():
    results, problems = parse_response(response_for(2, 4), [2, 3])
    assert 3 not in results and 4 not in results
    assert any("Missing slides" in p for p in problems)
    assert any("unexpected" in p for p in problems)


def test_single_slide_wrong_number_is_corrected():
    results, problems = parse_response(json.dumps(slide_json(2, slide_number=9)), [2])
    assert results[2].cards[0].source_slide == 2
    assert results[2].cards[0].id == "s2-c1"
    assert any("corrected" in p for p in problems)


def test_aliases_and_percent_bboxes():
    data = {"slide_number": 3, "cards": [
        {"type": "IO", "front": "Label", "image_references": [{"kind": "crop", "bbox": [15, 15, 85, 95]}],
         "occlusion_targets": ["Glomerulus"]},
        {"card_type": "reversed", "front": "a", "back": "b"},
        {"card_type": "cloze", "front": "GFR is {{c1::125}}"},
    ]}
    results, _ = parse_response(json.dumps({"slides": [data]}), [3])
    io, rev, cloze = results[3].cards
    assert io.card_type == CardType.image_occlusion
    assert io.image_references[0].bbox == [0.15, 0.15, 0.85, 0.95]
    assert io.image_references[0].slide_number == 3
    assert io.occlusion_targets[0].label == "Glomerulus"
    assert rev.card_type == CardType.bidirectional
    assert cloze.cloze_text == "GFR is {{c1::125}}"
