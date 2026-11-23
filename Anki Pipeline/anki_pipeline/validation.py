"""Card validation and per-slide coverage tracking."""
from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Set

from .models import Card, CardType, MalformedCard, SlideInfo, SlideResult

CLOZE_RE = re.compile(r"\{\{c(\d+)::(.+?)\}\}", re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_NUM_TOKEN = re.compile(r"(?<![\w.])(\d+(?:[.,]\d+)?)(?![\w])")


def plain(text: str) -> str:
    return html.unescape(_TAG_RE.sub(" ", text or "")).strip()


def cloze_errors(text: str) -> List[str]:
    errors = []
    if not CLOZE_RE.search(text or ""):
        errors.append("cloze_text has no {{c1::...}} deletion")
        return errors
    if text.count("{{") != text.count("}}"):
        errors.append("cloze_text has unbalanced {{ }} braces")
    stripped = CLOZE_RE.sub("", text)
    if "{{c" in stripped:
        errors.append("cloze_text contains a malformed or nested deletion")
    for _num, body in CLOZE_RE.findall(text):
        if not body.split("::")[0].strip():
            errors.append("cloze deletion is empty")
    return errors


def card_errors(card: Card, slide_numbers: Set[int]) -> List[str]:
    """Problems that make a card unusable in a deck."""
    errors: List[str] = []
    t = card.card_type
    if t in (CardType.basic, CardType.bidirectional):
        if not plain(card.front):
            errors.append("front is empty")
        if not plain(card.back):
            errors.append("back is empty")
    elif t == CardType.cloze:
        errors += cloze_errors(card.cloze_text)
    elif t == CardType.sequence:
        if not plain(card.front):
            errors.append("sequence card needs a front (question)")
        if len([s for s in card.sequence_steps if plain(s)]) < 2:
            errors.append("sequence card needs at least 2 steps")
    elif t == CardType.image_occlusion:
        if not card.image_references:
            errors.append("image occlusion card has no image")
        if not card.occlusion_targets:
            errors.append("image occlusion card has no occlusion targets")
    for ref in card.image_references:
        if ref.slide_number not in slide_numbers:
            errors.append(f"image reference points to missing slide {ref.slide_number}")
    return errors


def card_warnings(card: Card) -> List[str]:
    warns = []
    front = plain(card.front)
    if len(front) > 300:
        warns.append("front is long (>300 chars)")
    if len(plain(card.back)) > 700:
        warns.append("back is long (>700 chars)")
    if front.count("?") > 1:
        warns.append("front may ask several questions")
    if re.match(r"^\s*(explain|describe|discuss)\b", front, re.I):
        warns.append("front is an open 'explain/describe' prompt")
    return warns


def card_text(card: Card) -> str:
    parts = [card.front, card.back, card.cloze_text, card.extra, *card.sequence_steps]
    parts += [t.label for t in card.occlusion_targets]
    return plain(" ".join(parts))


def _numbers(text: str) -> Set[str]:
    nums = set()
    for m in _NUM_TOKEN.finditer(text or ""):
        tok = m.group(1).replace(",", ".")
        if len(tok.replace(".", "")) >= 2 or "." in tok:
            nums.add(tok)
    return nums


def missing_numbers(slide: SlideInfo, result: SlideResult) -> List[str]:
    """Numbers printed on the slide that appear in none of its cards (cheap coverage check)."""
    in_cards = _numbers(" ".join(card_text(c) for c in result.cards))
    on_slide = _numbers(slide.text)
    # page numbers/footers commonly equal the slide number
    on_slide.discard(str(slide.number))
    return sorted(on_slide - in_cards, key=lambda s: float(s))


def validate_slide(result: SlideResult, slide: Optional[SlideInfo], slide_numbers: Set[int]) -> SlideResult:
    """Move unusable cards into ``malformed`` and attach warnings. Idempotent."""
    good: List[Card] = []
    for card in result.cards:
        errs = card_errors(card, slide_numbers)
        if errs:
            result.malformed.append(
                MalformedCard(slide_number=result.slide_number, reason="; ".join(errs), raw=card.model_dump(mode="json"))
            )
        else:
            good.append(card)
    result.cards = good
    warnings = [w for w in result.warnings if not w.startswith(("Card ", "Numbers on slide", "No cards and no reason"))]
    for card in good:
        for w in card_warnings(card):
            warnings.append(f"Card {card.id}: {w}")
    if slide is not None and result.status == "done":
        nums = missing_numbers(slide, result)
        if nums and good:
            warnings.append("Numbers on slide not found in any card: " + ", ".join(nums[:12]))
    if result.status == "done" and not good and not result.no_cards_reason:
        warnings.append("No cards and no reason given for this slide")
    result.warnings = warnings
    return result


@dataclass
class CoverageRow:
    slide_number: int
    status: str
    cards: int
    topic: str = ""
    note: str = ""
    skipped_items: List[str] = field(default_factory=list)
    malformed: int = 0
    warnings: int = 0


def coverage_report(slides: Iterable[SlideInfo], results: Dict[int, SlideResult]) -> List[CoverageRow]:
    rows = []
    for s in slides:
        r = results.get(s.number)
        if r is None:
            rows.append(CoverageRow(s.number, "pending", 0))
            continue
        if r.status == "failed":
            rows.append(CoverageRow(s.number, "failed", 0, r.slide_topic, r.error or "", malformed=len(r.malformed)))
            continue
        status = "covered" if r.cards else ("no cards (reason given)" if r.no_cards_reason else "no cards (unexplained)")
        skipped = [f"{c.item} ({c.reason})" if c.reason else c.item for c in r.coverage if c.status.value == "skipped"]
        rows.append(
            CoverageRow(
                s.number,
                status,
                len(r.cards),
                r.slide_topic,
                r.no_cards_reason or "",
                skipped,
                len(r.malformed),
                len(r.warnings),
            )
        )
    return rows
