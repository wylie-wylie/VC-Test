from anki_pipeline.models import Card, SlideResult
from anki_pipeline.parsing import parse_response
from anki_pipeline.validation import card_errors, cloze_errors, coverage_report, validate_slide
from conftest import response_for


def test_cloze_formatting():
    assert cloze_errors("GFR is {{c1::125 mL/min}}") == []
    assert cloze_errors("GFR is {{c1::125::number}} and {{c2::pH}}") == []
    assert cloze_errors("GFR is 125") != []
    assert cloze_errors("GFR is {{c1::125") != []
    assert cloze_errors("GFR is {{c1::}}") != []


def test_card_errors_by_type():
    nums = {1, 2}
    assert card_errors(Card(card_type="basic", front="Q", back="A", source_slide=1), nums) == []
    assert card_errors(Card(card_type="basic", front="Q", back="", source_slide=1), nums)
    assert card_errors(Card(card_type="sequence", front="Order?", sequence_steps=["a"], source_slide=1), nums)
    assert card_errors(Card(card_type="image_occlusion", front="x", source_slide=1), nums)
    bad_ref = Card(card_type="basic", front="Q", back="A", source_slide=1,
                   image_references=[{"kind": "full_slide", "slide_number": 7}])
    assert "missing slide 7" in card_errors(bad_ref, nums)[0]


def test_validate_moves_bad_cards_and_flags_missing_numbers(job):
    results, _ = parse_response(response_for(2), [2])
    r = results[2]
    r.cards.append(Card(card_type="cloze", cloze_text="no deletion here", source_slide=2, id="s2-c9"))
    r.cards = [c for c in r.cards if "GFR" not in c.cloze_text]  # drop the card holding 125 / 7.40
    validate_slide(r, job.slide_map[2], set(job.slide_map))
    assert all("c9" not in c.id for c in r.cards)
    assert any("no {{c1::" in m.reason for m in r.malformed)
    assert any("125" in w and "7.40" in w for w in r.warnings)


def test_coverage_report_statuses(job):
    results, _ = parse_response(response_for(1, 2), [1, 2])
    results[3] = SlideResult(slide_number=3, status="failed", error="timeout")
    rows = {r.slide_number: r for r in coverage_report(job.slides, results)}
    assert rows[1].status == "no cards (reason given)"
    assert rows[2].status == "covered" and rows[2].cards == 4
    assert rows[3].status == "failed"
    assert rows[4].status == "pending"
