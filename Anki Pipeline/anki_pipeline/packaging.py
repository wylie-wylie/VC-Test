"""Cards + media -> .apkg (genanki)."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import genanki

from . import occlusion
from .images import MediaRegistry, img_tag, slugify
from .models import Card, CardType, DeckReport, ImageReference, Placement, SlideInfo, SlideResult
from .validation import card_errors

CSS = """
.card { font-family: -apple-system, "Segoe UI", Helvetica, Arial, sans-serif; font-size: 21px;
  line-height: 1.45; color: #1d1d1f; background: #fff; text-align: left; padding: 6px 14px; }
.nightMode .card, .card.nightMode { color: #ececec; background: #1e1e1e; }
.front { font-weight: 600; }
.context { font-size: 14px; color: #8a6d00; margin-bottom: 6px; text-transform: uppercase; letter-spacing: .04em; }
.nightMode .context { color: #e0c060; }
.extra { margin-top: 12px; font-size: 17px; color: #555; }
.nightMode .extra { color: #aaa; }
.slide { margin-top: 16px; font-size: 12px; color: #999; }
.img { margin-top: 12px; text-align: center; }
.img img { max-width: 100%; max-height: 70vh; border-radius: 6px; border: 1px solid #ddd; }
.cloze { font-weight: 700; color: #0a66c2; }
.nightMode .cloze { color: #6cb4ff; }
ol.seq { padding-left: 1.4em; } ol.seq li { margin: 3px 0; }
hr#answer { margin: 14px 0; }
ul, ol { margin: 6px 0; }
"""

_FOOTER = '<div class="slide">{{Source}} · slide {{Slide}}</div>'
_IMG_FRONT = '{{#Image Front}}<div class="img">{{Image Front}}</div>{{/Image Front}}'
_IMG_BACK = '{{#Image Back}}<div class="img">{{Image Back}}</div>{{/Image Back}}'
_EXTRA = '{{#Extra}}<div class="extra">{{Extra}}</div>{{/Extra}}'
_CONTEXT = '{{#Context}}<div class="context">{{Context}}</div>{{/Context}}'

_COMMON = [{"name": "Extra"}, {"name": "Image Front"}, {"name": "Image Back"}, {"name": "Context"},
           {"name": "Slide"}, {"name": "Source"}, {"name": "Card ID"}]

BASIC_MODEL = genanki.Model(
    1607392319,
    "Lecture Basic (Anki Pipeline)",
    fields=[{"name": "Front"}, {"name": "Back"}] + _COMMON,
    templates=[{
        "name": "Card 1",
        "qfmt": _CONTEXT + '<div class="front">{{Front}}</div>' + _IMG_FRONT,
        "afmt": '{{FrontSide}}<hr id="answer"><div class="back">{{Back}}</div>' + _EXTRA + _IMG_BACK + _FOOTER,
    }],
    css=CSS,
)

REVERSED_MODEL = genanki.Model(
    1607392320,
    "Lecture Basic+Reversed (Anki Pipeline)",
    fields=[{"name": "Front"}, {"name": "Back"}] + _COMMON,
    templates=[
        {
            "name": "Forward",
            "qfmt": _CONTEXT + '<div class="front">{{Front}}</div>' + _IMG_FRONT,
            "afmt": '{{FrontSide}}<hr id="answer"><div class="back">{{Back}}</div>' + _EXTRA + _IMG_BACK + _FOOTER,
        },
        {
            "name": "Reverse",
            "qfmt": _CONTEXT + '<div class="front">{{Back}}</div>' + _IMG_FRONT,
            "afmt": '{{FrontSide}}<hr id="answer"><div class="back">{{Front}}</div>' + _EXTRA + _IMG_BACK + _FOOTER,
        },
    ],
    css=CSS,
)

CLOZE_MODEL = genanki.Model(
    1607392321,
    "Lecture Cloze (Anki Pipeline)",
    fields=[{"name": "Text"}] + _COMMON,
    templates=[{
        "name": "Cloze",
        "qfmt": _CONTEXT + "{{cloze:Text}}" + _IMG_FRONT,
        "afmt": _CONTEXT + "{{cloze:Text}}" + _EXTRA + _IMG_BACK + _FOOTER,
    }],
    css=CSS,
    model_type=genanki.Model.CLOZE,
)

SEQUENCE_MODEL = genanki.Model(
    1607392322,
    "Lecture Sequence (Anki Pipeline)",
    fields=[{"name": "Front"}, {"name": "Steps"}] + _COMMON,
    templates=[{
        "name": "Sequence",
        "qfmt": _CONTEXT + '<div class="front">{{Front}}</div><div class="extra">Recall the steps in order.</div>' + _IMG_FRONT,
        "afmt": '{{FrontSide}}<hr id="answer">{{Steps}}' + _EXTRA + _IMG_BACK + _FOOTER,
    }],
    css=CSS,
)


class _ImageOcclusionModel(genanki.Model):
    """Copy of Anki's stock Image Occlusion note type (Anki >= 23.10), flagged as such."""

    def to_json(self, *args, **kwargs):
        data = super().to_json(*args, **kwargs)
        data["originalStockKind"] = 6
        return data


_IO_CORE = """{{#Header}}<div>{{Header}}</div>{{/Header}}
<div style="display: none">{{cloze:Occlusion}}</div>
<div id="err"></div>
<div id="image-occlusion-container">
    {{Image}}
    <canvas id="image-occlusion-canvas"></canvas>
</div>
<script>
try {
    anki.imageOcclusion.setup();
} catch (exc) {
    document.getElementById("err").innerHTML = `Error loading image occlusion. Is your Anki version up to date?<br><br>${exc}`;
}
</script>
"""

IO_CSS = """#image-occlusion-canvas {
    --inactive-shape-color: #ffeba2;
    --active-shape-color: #ff8e8e;
    --inactive-shape-border: 1px #212121;
    --active-shape-border: 1px #212121;
    --highlight-shape-color: #ff8e8e00;
    --highlight-shape-border: 1px #ff8e8e;
}
.card { font-family: arial; font-size: 20px; text-align: center; color: black; background-color: white; }
.nightMode .card, .card.nightMode { color: #ececec; background: #1e1e1e; }
"""

IO_MODEL = _ImageOcclusionModel(
    1607392323,
    "Image Occlusion (Anki Pipeline)",
    fields=[{"name": "Occlusion"}, {"name": "Image"}, {"name": "Header"}, {"name": "Back Extra"}, {"name": "Comments"}],
    templates=[{
        "name": "Image Occlusion",
        "qfmt": _IO_CORE,
        "afmt": _IO_CORE + '\n<div><button id="toggle">Toggle Masks</button></div>\n{{#Back Extra}}<div>{{Back Extra}}</div>{{/Back Extra}}',
    }],
    css=IO_CSS,
    model_type=genanki.Model.CLOZE,
)


@dataclass
class DeckOptions:
    deck_name: str
    io_mode: str = "native"  # "native" | "tasks"
    io_include_ai_boxes: bool = False
    io_fallback_basic: bool = True
    tag_prefix: Optional[str] = None


def _stable_id(text: str) -> int:
    return int(hashlib.sha1(text.encode()).hexdigest()[:12], 16) % (1 << 31) + (1 << 30)


def _images_html(card: Card, registry: MediaRegistry, slides: Dict[int, SlideInfo]) -> Tuple[str, str]:
    front, back = [], []
    for ref in card.image_references:
        name = registry.add_reference(ref, slides)
        if not name:
            continue
        (front if ref.placement == Placement.front else back).append(img_tag(name, ref.caption or f"Slide {ref.slide_number}"))
    return "".join(front), "".join(back)


def _context(card: Card, by_id: Dict[str, Card]) -> str:
    if card.hierarchy_role and card.hierarchy_role.value == "overview":
        return "Overview"
    if card.parent_id and card.parent_id in by_id:
        parent = by_id[card.parent_id]
        return "Detail · " + (parent.front or parent.cloze_text)[:80]
    return ""


def assemble_deck(
    slides: List[SlideInfo],
    results: Dict[int, SlideResult],
    media_dir: Path,
    options: DeckOptions,
    max_px: int = 1600,
) -> Tuple[genanki.Deck, DeckReport, List[dict], List[Path]]:
    """Build one genanki Deck + report/tasks/media paths (no .apkg write)."""
    slide_map = {s.number: s for s in slides}
    deck = genanki.Deck(_stable_id("deck:" + options.deck_name), options.deck_name)
    registry = MediaRegistry(media_dir, options.deck_name, max_px=max_px)
    report = DeckReport()
    tasks: List[dict] = []
    base_tag = slugify(options.tag_prefix or options.deck_name.split("::")[-1], 40)
    source = options.deck_name.split("::")[-1]

    def count(kind: str) -> None:
        report.notes_by_type[kind] = report.notes_by_type.get(kind, 0) + 1

    for number in sorted(results):
        result = results[number]
        if result.status != "done":
            continue
        by_id = {c.id: c for c in result.cards}
        for card in result.cards:
            errs = card_errors(card, set(slide_map))
            if errs:
                report.skipped_cards.append(f"{card.id}: {'; '.join(errs)}")
                continue
            tags = [base_tag, f"{base_tag}::slide_{card.source_slide:03d}"] + [f"{base_tag}::{t}" for t in card.tags]
            if card.edited:
                tags.append("edited")
            guid = genanki.guid_for(options.deck_name, card.id)
            common = _common_fields(card, by_id, source, registry, slide_map)

            if card.card_type == CardType.image_occlusion:
                note = _io_note(card, options, registry, slide_map, tags, guid, tasks, report)
                if note is not None:
                    deck.add_note(note)
                    count("image_occlusion")
                    continue
                if not options.io_fallback_basic:
                    continue
                labels = "".join(f"<li>{t.label}</li>" for t in card.occlusion_targets)
                img = common["Image Back"] or common["Image Front"]
                common = dict(common, **{"Image Front": img, "Image Back": ""})
                note = genanki.Note(
                    BASIC_MODEL,
                    _fields(BASIC_MODEL, Front=card.front or "Name the labeled structures.", Back=f"<ul>{labels}</ul>", **common),
                    tags=tags + ["io_fallback"],
                    guid=guid,
                )
                deck.add_note(note)
                count("io_fallback_basic")
                continue

            if card.card_type == CardType.cloze:
                note = genanki.Note(CLOZE_MODEL, _fields(CLOZE_MODEL, Text=card.cloze_text, **common), tags=tags, guid=guid)
            elif card.card_type == CardType.sequence:
                steps = "<ol class=\"seq\">" + "".join(f"<li>{s}</li>" for s in card.sequence_steps if s.strip()) + "</ol>"
                note = genanki.Note(SEQUENCE_MODEL, _fields(SEQUENCE_MODEL, Front=card.front, Steps=steps, **common), tags=tags, guid=guid)
            elif card.card_type == CardType.bidirectional:
                note = genanki.Note(REVERSED_MODEL, _fields(REVERSED_MODEL, Front=card.front, Back=card.back, **common), tags=tags, guid=guid)
            else:
                note = genanki.Note(BASIC_MODEL, _fields(BASIC_MODEL, Front=card.front, Back=card.back, **common), tags=tags, guid=guid)
            deck.add_note(note)
            count(card.card_type.value)

    report.media_files = [p.name for p in registry.files]
    report.occlusion_tasks = len(tasks)
    return deck, report, tasks, list(registry.files)


def _write_package(
    decks: List[genanki.Deck],
    media_files: List[Path],
    out_path: Path,
    tasks: List[dict],
) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    # Dedupe by basename so Anki media map stays unique.
    seen: Dict[str, Path] = {}
    for path in media_files:
        seen.setdefault(path.name, path)
    package = genanki.Package(decks if len(decks) > 1 else decks[0])
    package.media_files = [str(p) for p in seen.values()]
    package.write_to_file(str(out_path))
    (out_path.parent / (out_path.stem + "_occlusion_tasks.json")).write_text(json.dumps(tasks, indent=1))
    return out_path


def _merge_reports(parts: Sequence[DeckReport]) -> DeckReport:
    merged = DeckReport()
    for report in parts:
        for kind, n in report.notes_by_type.items():
            merged.notes_by_type[kind] = merged.notes_by_type.get(kind, 0) + n
        merged.skipped_cards.extend(report.skipped_cards)
        merged.media_files.extend(report.media_files)
        merged.occlusion_notes += report.occlusion_notes
        merged.occlusion_tasks += report.occlusion_tasks
    # Unique media names for the combined report.
    merged.media_files = sorted(set(merged.media_files))
    return merged


def build_deck(
    slides: List[SlideInfo],
    results: Dict[int, SlideResult],
    out_path: Path,
    media_dir: Path,
    options: DeckOptions,
    max_px: int = 1600,
) -> Tuple[Path, DeckReport, List[dict]]:
    deck, report, tasks, media = assemble_deck(slides, results, media_dir, options, max_px=max_px)
    _write_package([deck], media, out_path, tasks)
    return out_path, report, tasks


def build_combined_deck(
    parts: Sequence[Tuple[List[SlideInfo], Dict[int, SlideResult], Path, DeckOptions]],
    out_path: Path,
    max_px: int = 1600,
) -> Tuple[Path, DeckReport, List[dict]]:
    """One .apkg with a genanki Deck per lecture (Anki shows them as separate decks)."""
    if not parts:
        raise ValueError("build_combined_deck requires at least one lecture")
    decks: List[genanki.Deck] = []
    media: List[Path] = []
    reports: List[DeckReport] = []
    all_tasks: List[dict] = []
    for slides, results, media_dir, options in parts:
        deck, report, tasks, files = assemble_deck(slides, results, media_dir, options, max_px=max_px)
        decks.append(deck)
        media.extend(files)
        reports.append(report)
        all_tasks.extend(tasks)
    merged = _merge_reports(reports)
    _write_package(decks, media, out_path, all_tasks)
    return out_path, merged, all_tasks


def _common_fields(card: Card, by_id: Dict[str, Card], source: str, registry: MediaRegistry, slides: Dict[int, SlideInfo]) -> Dict[str, str]:
    img_front, img_back = _images_html(card, registry, slides)
    return {
        "Extra": card.extra,
        "Image Front": img_front,
        "Image Back": img_back,
        "Context": _context(card, by_id),
        "Slide": str(card.source_slide),
        "Source": source,
        "Card ID": card.id,
    }


def _fields(model: genanki.Model, **values: str) -> List[str]:
    keys = {f["name"].replace(" ", "_"): f["name"] for f in model.fields}
    named = {keys.get(k, k): v for k, v in values.items()}
    return [named.get(f["name"], "") or "" for f in model.fields]


def _io_note(card, options, registry, slide_map, tags, guid, tasks, report) -> Optional[genanki.Note]:
    ref: ImageReference = card.image_references[0]
    media_name = registry.add_reference(ref, slide_map) or ""
    status = card.extra_fields.get("io_status") or occlusion.io_status(card)
    exportable = status == "ready" or (status == "ai_boxes" and options.io_include_ai_boxes)
    if options.io_mode != "native" or not exportable:
        tasks.append(occlusion.occlusion_task(card, media_name))
        return None
    note = genanki.Note(
        IO_MODEL,
        [
            occlusion.occlusion_field(card.occlusion_targets),
            img_tag(media_name, card.front),
            card.front,
            card.extra or ", ".join(t.label for t in card.occlusion_targets),
            f"Slide {card.source_slide} · {card.id}",
        ],
        tags=tags + (["io_check_masks"] if status != "ready" else []),
        guid=guid,
    )
    report.occlusion_notes += 1
    return note
