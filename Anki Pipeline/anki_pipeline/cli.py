"""Headless pipeline: python -m anki_pipeline.cli lecture.pdf -o deck.apkg"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .ai_client import AIError, make_client
from .config import PROVIDER_MODELS, Settings
from .generator import Generator
from .job import Job
from .packaging import DeckOptions, build_deck
from .validation import coverage_report


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Convert a lecture PDF into an Anki .apkg deck.")
    p.add_argument("pdf", type=Path)
    p.add_argument("-o", "--out", type=Path, help="output .apkg (default: next to the PDF)")
    p.add_argument("--provider", choices=sorted(PROVIDER_MODELS), default=None)
    p.add_argument("--model", default=None)
    p.add_argument("--deck", default=None, help="deck name (default: PDF file name); use :: for subdecks")
    p.add_argument("--slides", default=None, help="only these slides, e.g. 1-5,9")
    p.add_argument("--regenerate", action="store_true", help="ignore cached slide results")
    p.add_argument("--slides-per-request", type=int, default=None)
    p.add_argument("--io-mode", choices=["native", "tasks"], default="native")
    p.add_argument("--io-include-ai-boxes", action="store_true")
    args = p.parse_args(argv)

    settings = Settings()
    if args.provider:
        settings.provider = args.provider
    if args.model:
        settings.model = args.model
    if args.slides_per_request:
        settings.slides_per_request = args.slides_per_request

    job = Job.create(settings, args.pdf.read_bytes(), args.pdf.name)
    if args.deck:
        job.set_title(args.deck)
    slides = job.extract(settings, lambda i, n, m: print(m, end="\r", file=sys.stderr))
    print(f"\n{args.pdf.name}: {len(slides)} slides (job dir {job.dir})", file=sys.stderr)

    try:
        client = make_client(settings)
    except AIError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    gen = Generator(job, client, settings, log=lambda m: print("  " + m, file=sys.stderr))
    summary = gen.run(_parse_ranges(args.slides), force=args.regenerate, progress=lambda i, n, m: print(f"[{i}/{n}] {m}", file=sys.stderr))
    if summary.aborted:
        print(f"aborted: {summary.aborted}", file=sys.stderr)

    results = job.load_results()
    for row in coverage_report(slides, results):
        if row.status not in ("covered", "no cards (reason given)"):
            print(f"  slide {row.slide_number}: {row.status} {row.note}", file=sys.stderr)
    out = args.out or args.pdf.with_suffix(".apkg")
    deck_name = args.deck or job.title
    _, report, tasks = build_deck(
        slides, results, out, job.media_dir,
        DeckOptions(deck_name, io_mode=args.io_mode, io_include_ai_boxes=args.io_include_ai_boxes),
        max_px=settings.deck_max_px,
    )
    print(f"wrote {out}: {report.notes_by_type} notes, {len(report.media_files)} media, {len(tasks)} occlusion tasks", file=sys.stderr)
    for s in report.skipped_cards:
        print(f"  skipped {s}", file=sys.stderr)
    return 0 if not summary.failed else 1


def _parse_ranges(spec):
    if not spec:
        return None
    out = []
    for part in spec.split(","):
        if "-" in part:
            a, b = part.split("-")
            out += list(range(int(a), int(b) + 1))
        elif part.strip():
            out.append(int(part))
    return out


if __name__ == "__main__":
    raise SystemExit(main())
