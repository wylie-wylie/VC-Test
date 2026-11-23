"""Model output (text) -> validated SlideResult objects.

Malformed cards are never dropped silently: they are kept in ``SlideResult.malformed`` with the
validation error and raw payload so the UI can show (and let the user fix) them.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Tuple

from pydantic import ValidationError

from .models import Card, CoverageItem, MalformedCard, SlideResult, VisualDecision


class ParseError(ValueError):
    pass


_TYPE_ALIASES = {
    "basic": "basic",
    "qa": "basic",
    "hierarchical": "basic",
    "overview": "basic",
    "detail": "basic",
    "bidirectional": "bidirectional",
    "reversed": "bidirectional",
    "basic_reversed": "bidirectional",
    "reverse": "bidirectional",
    "cloze": "cloze",
    "sequence": "sequence",
    "ordered": "sequence",
    "image_occlusion": "image_occlusion",
    "imageocclusion": "image_occlusion",
    "occlusion": "image_occlusion",
    "io": "image_occlusion",
}


def _close_truncated(text: str) -> str:
    """Best-effort repair of JSON cut off mid-stream: drop the dangling tail and close brackets."""
    stack: List[str] = []
    in_str = esc = False
    last_safe = 0
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]":
            if stack:
                stack.pop()
            last_safe = i + 1
        elif ch == ",":
            last_safe = i
    if not stack and not in_str:
        return text
    head = text[:last_safe].rstrip().rstrip(",")
    # recompute the open brackets for the safe prefix
    stack, in_str, esc = [], False, False
    for ch in head:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]" and stack:
            stack.pop()
    return head + "".join(reversed(stack))


def extract_json(text: str) -> Tuple[Any, bool]:
    """Return (data, repaired). Raises ParseError if nothing usable is found."""
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)\s*(?:```|\Z)", cleaned, re.S)
    if fence:
        cleaned = fence.group(1).strip()
    try:
        return json.loads(cleaned), False
    except json.JSONDecodeError:
        pass
    starts = [i for i in (cleaned.find("{"), cleaned.find("[")) if i >= 0]
    if not starts:
        raise ParseError("Response contained no JSON object.")
    body = cleaned[min(starts):]
    end = max(body.rfind("}"), body.rfind("]"))
    if end > 0:
        try:
            return json.loads(body[: end + 1]), False
        except json.JSONDecodeError:
            pass
    try:
        return json.loads(_close_truncated(body)), True
    except json.JSONDecodeError as exc:
        raise ParseError(f"Invalid JSON: {exc}") from exc


def _slides_list(data: Any) -> List[dict]:
    if isinstance(data, dict):
        if isinstance(data.get("slides"), list):
            return [s for s in data["slides"] if isinstance(s, dict)]
        if "slide_number" in data:
            return [data]
    if isinstance(data, list):
        return [s for s in data if isinstance(s, dict)]
    raise ParseError("JSON did not contain a `slides` list.")


def _normalise_card(raw: dict, slide_number: int) -> dict:
    card = dict(raw)
    ctype = str(card.get("card_type") or card.get("type") or "basic").strip().lower().replace(" ", "_").replace("-", "_")
    card["card_type"] = _TYPE_ALIASES.get(ctype, ctype)
    if ctype in ("overview", "detail") and not card.get("hierarchy_role"):
        card["hierarchy_role"] = ctype
    card.setdefault("source_slide", slide_number)
    if card.get("source_slide") in (None, ""):
        card["source_slide"] = slide_number
    for key in ("front", "back", "cloze_text", "extra"):
        if card.get(key) is None:
            card[key] = ""
        elif not isinstance(card[key], str):
            card[key] = str(card[key])
    if card["card_type"] == "cloze" and "{{c" not in card["cloze_text"]:
        for key in ("front", "back"):
            if "{{c" in card[key]:
                card["cloze_text"], card[key] = card[key], ""
                break
    if card.get("hierarchy_role") in ("", "none", "null"):
        card["hierarchy_role"] = None
    for list_key in ("image_references", "occlusion_targets", "sequence_steps"):
        if card.get(list_key) is None:
            card[list_key] = []
    refs = []
    for ref in card["image_references"]:
        if isinstance(ref, dict):
            ref = dict(ref)
            ref.setdefault("slide_number", slide_number)
            if ref.get("slide_number") in (None, ""):
                ref["slide_number"] = slide_number
            refs.append(ref)
    card["image_references"] = refs
    targets = []
    for t in card["occlusion_targets"]:
        targets.append({"label": t} if isinstance(t, str) else t)
    card["occlusion_targets"] = targets
    card.pop("type", None)
    return card


def parse_slide(raw: dict, fallback_number: int) -> SlideResult:
    try:
        number = int(raw.get("slide_number", fallback_number))
    except (TypeError, ValueError):
        number = fallback_number
    result = SlideResult(
        slide_number=number,
        slide_topic=str(raw.get("slide_topic") or ""),
        no_cards_reason=raw.get("no_cards_reason") or None,
    )
    id_map: Dict[str, str] = {}
    for idx, raw_card in enumerate(raw.get("cards") or []):
        if not isinstance(raw_card, dict):
            result.malformed.append(MalformedCard(slide_number=number, reason="Card is not an object", raw=raw_card))
            continue
        try:
            card = Card(**_normalise_card(raw_card, number))
        except ValidationError as exc:
            result.malformed.append(
                MalformedCard(slide_number=number, reason=_short_validation(exc), raw=raw_card)
            )
            continue
        new_id = f"s{number}-c{len(result.cards) + 1}"
        if card.id:
            id_map[card.id] = new_id
        id_map.setdefault(f"#{idx}", new_id)
        card.id = new_id
        result.cards.append(card)
    for card in result.cards:
        if card.parent_id:
            card.parent_id = id_map.get(card.parent_id, None)
    for item in raw.get("coverage") or []:
        try:
            cov = CoverageItem(**item)
            cov.card_ids = [id_map.get(c, c) for c in cov.card_ids]
            result.coverage.append(cov)
        except (ValidationError, TypeError):
            result.warnings.append(f"Unreadable coverage entry: {str(item)[:120]}")
    for vis in raw.get("visuals") or []:
        try:
            result.visuals.append(VisualDecision(**vis))
        except (ValidationError, TypeError):
            result.warnings.append(f"Unreadable visual decision: {str(vis)[:120]}")
    return result


def parse_response(text: str, expected: List[int]) -> Tuple[Dict[int, SlideResult], List[str]]:
    """Parse a model answer for the ``expected`` slide numbers.

    Returns (results keyed by slide number, problems). Slides missing from the answer are
    reported in ``problems`` so the caller can retry them.
    """
    data, repaired = extract_json(text)
    problems: List[str] = []
    if repaired:
        problems.append("Response was truncated; recovered the complete part only.")
    results: Dict[int, SlideResult] = {}
    raw_slides = _slides_list(data)
    for pos, raw in enumerate(raw_slides):
        fallback = expected[pos] if pos < len(expected) else -1
        if len(expected) == 1 and len(raw_slides) == 1 and raw.get("slide_number") != expected[0]:
            problems.append(f"Model labelled slide {expected[0]} as {raw.get('slide_number')}; corrected.")
            raw = dict(raw, slide_number=expected[0])
        slide = parse_slide(raw, fallback)
        if slide.slide_number not in expected:
            problems.append(f"Ignored unexpected slide_number {slide.slide_number}.")
            continue
        if slide.slide_number in results:
            problems.append(f"Duplicate entry for slide {slide.slide_number}; kept the first.")
            continue
        if repaired:
            slide.warnings.append("Recovered from a truncated response; check coverage.")
        results[slide.slide_number] = slide
    missing = [n for n in expected if n not in results]
    if missing:
        problems.append("Missing slides in response: " + ", ".join(map(str, missing)))
    return results, problems


def _short_validation(exc: ValidationError) -> str:
    msgs = []
    for err in exc.errors()[:4]:
        loc = ".".join(str(p) for p in err.get("loc", ()))
        msgs.append(f"{loc}: {err.get('msg')}" if loc else str(err.get("msg")))
    return "; ".join(msgs)
