"""Streamlit UI: streamlit run app.py"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List

import streamlit as st
from PIL import Image

from anki_pipeline.ai_client import AIError, make_client
from anki_pipeline.config import PROVIDER_KEY_ENV, PROVIDER_MODELS, Settings
from anki_pipeline.generator import Generator
from anki_pipeline.images import draw_masks, load_reference_image
from anki_pipeline.job import Job, cleanup_old_jobs
from anki_pipeline.models import Card, CardType, OcclusionTarget, SlideResult
from anki_pipeline import occlusion
from anki_pipeline.canvas_editor import (
    canvas_size,
    ensure_pil_rgb,
    fabric_drawing_from_targets,
    load_st_canvas,
    targets_from_canvas_json,
)
from anki_pipeline.packaging import DeckOptions, build_deck
from anki_pipeline.parsing import _normalise_card
from anki_pipeline.validation import card_errors, coverage_report

st.set_page_config(page_title="Lecture → Anki", page_icon="🗂️", layout="wide")

TYPE_LABELS = {
    "basic": "Basic",
    "bidirectional": "Basic + reversed",
    "cloze": "Cloze",
    "sequence": "Sequence",
    "image_occlusion": "Image occlusion",
}


@st.cache_resource
def _startup_cleanup(workdir: str, ttl: int) -> int:
    s = Settings()
    s.workdir, s.job_ttl_days = Path(workdir), ttl
    return cleanup_old_jobs(s)


def bump(slide: int) -> None:
    revs = st.session_state.setdefault("rev", {})
    revs[slide] = revs.get(slide, 0) + 1


def rev(slide: int) -> int:
    return st.session_state.setdefault("rev", {}).get(slide, 0)


# ---------------------------------------------------------------- sidebar
settings = Settings()
_startup_cleanup(str(settings.workdir), settings.job_ttl_days)

with st.sidebar:
    st.header("Model")
    providers = list(PROVIDER_MODELS)
    provider = st.selectbox(
        "Provider",
        providers,
        index=providers.index(settings.provider) if settings.provider in providers else 0,
        format_func=lambda p: {"gemini": "Google Gemini", "openai": "OpenAI", "offline": "Offline demo (no AI)"}[p],
    )
    settings.provider = provider
    models = PROVIDER_MODELS[provider] + (["custom…"] if provider != "offline" else [])
    default_model = settings.model if settings.model in models else models[0]
    choice = st.selectbox("Model", models, index=models.index(default_model))
    settings.model = st.text_input("Custom model id", value=settings.model) if choice == "custom…" else choice
    key_env = PROVIDER_KEY_ENV[provider]
    if provider == "offline":
        st.warning("Offline demo turns text lines into simple cards. It cannot read images and is not a substitute for the AI.")
    elif provider == "gemini":
        if settings.gemini_auth_mode() == "adc":
            project = settings.google_cloud_project() or "(resolved from ADC at request time)"
            forced = " forced via GEMINI_USE_ADC" if settings.gemini_force_adc() else ""
            st.info(
                f"Auth mode: **Application Default Credentials** (Vertex AI){forced}. "
                f"Project: `{project}` · location: `{settings.google_cloud_location()}`. "
                "If calls fail, run `gcloud auth application-default login` and ensure "
                "Vertex AI API is enabled for your user/project."
            )
            if settings.api_key() and settings.gemini_force_adc():
                st.caption(f"{key_env} is set but ignored because ADC is forced.")
            elif not settings.api_key():
                st.caption(f"No {key_env}; will try ADC instead of failing early.")
        elif settings.api_key():
            st.success(f"Auth mode: **API key** (`{key_env}` found in environment)")
        else:
            st.warning(f"No {key_env}; generation will try Application Default Credentials.")
    elif settings.api_key():
        st.success(f"{key_env} found in environment")
    else:
        st.error(f"{key_env} is not set. Add it to `.env` or your shell, then restart.")

    st.header("Generation")
    settings.slides_per_request = st.number_input("Slides per request", 1, 5, settings.slides_per_request,
                                                  help="1 = most reliable. Higher = fewer calls; slide numbers and neighbouring context are kept either way.")
    settings.render_dpi = st.select_slider("Render DPI", [100, 150, 200, 250, 300], value=settings.render_dpi if settings.render_dpi in (100, 150, 200, 250, 300) else 200)

    st.header("Image occlusion")
    io_mode = st.radio("Export IO candidates as", ["native", "tasks"],
                       format_func=lambda m: {"native": "Native Anki IO notes (when masks are ready)", "tasks": "Tasks only (+ fallback cards)"}[m])
    io_ai_boxes = st.checkbox("Also export masks that only have AI-guessed boxes", value=False,
                              help="AI box coordinates are often imprecise. Such notes are tagged io_check_masks.")
    io_fallback = st.checkbox("Fallback basic card for IO candidates not exported", value=True)

    st.header("Housekeeping")
    st.caption(f"Working files: `{settings.workdir}` (auto-deleted after {settings.job_ttl_days} days)")


# ---------------------------------------------------------------- upload
st.title("Lecture PDF → Anki deck")
uploaded = st.file_uploader("Upload a lecture PDF", type=["pdf"])
if not uploaded:
    st.info("Upload a lecture PDF to begin. Finished slides are saved as they complete, so re-uploading the same PDF resumes where you left off.")
    st.stop()

data = uploaded.getvalue()
job = Job.create(settings, data, uploaded.name)
bar = st.progress(0.0, text="Reading PDF…")
try:
    slides = job.extract(settings, lambda i, n, m: bar.progress(i / n, text=m))
except Exception as exc:
    st.error(f"Could not read this PDF: {exc}")
    st.stop()
bar.empty()
slide_map = {s.number: s for s in slides}
results: Dict[int, SlideResult] = job.load_results()

c1, c2, c3 = st.columns([2, 1, 1])
deck_name = c1.text_input("Deck name (use :: for subdecks, e.g. BME 300::Lecture 7)", value=job.title)
if deck_name != job.title:
    job.set_title(deck_name)
c2.metric("File", uploaded.name[:28])
c3.metric("Slides", len(slides))

all_cards: List[Card] = [c for n in sorted(results) for c in results[n].cards]
done = sum(1 for r in results.values() if r.status == "done")
failed = [n for n, r in results.items() if r.status == "failed"]
cols = st.columns(len(TYPE_LABELS) + 2)
cols[0].metric("Slides done", f"{done}/{len(slides)}")
cols[1].metric("Cards", len(all_cards))
for col, (key, label) in zip(cols[2:], TYPE_LABELS.items()):
    col.metric(label, sum(1 for c in all_cards if c.card_type.value == key))

tab_gen, tab_review, tab_cov, tab_io, tab_export = st.tabs(["1 · Generate", "2 · Review & edit", "3 · Coverage", "4 · Image occlusion", "5 · Export"])


def run_generation(numbers, force: bool) -> None:
    try:
        client = make_client(settings)
    except AIError as exc:
        st.error(str(exc))
        return
    log_box = st.empty()
    lines: List[str] = []

    def log(msg: str) -> None:
        lines.append(msg)
        log_box.code("\n".join(lines[-12:]))

    prog = st.progress(0.0, text="Starting…")
    gen = Generator(job, client, settings, log=log)
    summary = gen.run(numbers, force=force, progress=lambda i, n, m: prog.progress(min(1.0, i / max(n, 1)), text=m))
    for n in summary.done + summary.failed:
        bump(n)
    if summary.aborted:
        st.error(f"Stopped: {summary.aborted} Completed slides were kept; fix the problem and press Generate again to resume.")
    elif summary.failed:
        st.warning(f"Failed slides: {summary.failed}. Press Generate again to retry only those.")
    else:
        st.success(f"Generated {len(summary.done)} slide(s) with {client.model}.")
    st.rerun()


# ---------------------------------------------------------------- generate
with tab_gen:
    pending = [s.number for s in slides if s.number not in results or results[s.number].status != "done"]
    st.write(f"**{len(pending)}** slide(s) pending" + (f", **{len(failed)}** failed earlier" if failed else "") + ".")
    g1, g2, g3 = st.columns(3)
    if g1.button("Generate pending slides", type="primary", disabled=not pending):
        run_generation(pending, force=False)
    with g2:
        rng = st.slider("Slide range", 1, max(1, len(slides)), (1, len(slides))) if len(slides) > 1 else (1, 1)
        if st.button("Regenerate range"):
            run_generation(list(range(rng[0], rng[1] + 1)), force=True)
    with g3:
        if st.checkbox("I want to discard all results"):
            if st.button("Clear all results"):
                job.clear_results()
                st.session_state["rev"] = {}
                st.rerun()


# ---------------------------------------------------------------- review
def card_editor(card: Card, result: SlideResult) -> None:
    key = f"{card.id}-{rev(result.slide_number)}"
    errs = card_errors(card, set(slide_map))
    st.markdown(f"**{card.id}** · {TYPE_LABELS[card.card_type.value]}"
                + (f" · {card.hierarchy_role.value}" if card.hierarchy_role else "")
                + (f" · parent {card.parent_id}" if card.parent_id else "")
                + (" · ✏️ edited" if card.edited else ""))
    with st.form(key=f"form-{key}", border=True):
        new = card.model_copy(deep=True)
        if card.card_type == CardType.cloze:
            new.cloze_text = st.text_area("Cloze text ({{c1::…}})", card.cloze_text, key=f"cz-{key}")
        else:
            new.front = st.text_area("Front", card.front, key=f"f-{key}", height=80)
            if card.card_type == CardType.sequence:
                steps = st.text_area("Steps (one per line, in order)", "\n".join(card.sequence_steps), key=f"st-{key}")
                new.sequence_steps = [s.strip() for s in steps.splitlines() if s.strip()]
            elif card.card_type == CardType.image_occlusion:
                st.caption("Targets: " + ", ".join(t.label for t in card.occlusion_targets) + " — edit masks in the Image occlusion tab.")
            else:
                new.back = st.text_area("Back", card.back, key=f"b-{key}", height=80)
        new.extra = st.text_input("Extra", card.extra, key=f"x-{key}")
        new.tags = st.text_input("Tags (space separated)", " ".join(card.tags), key=f"t-{key}").split()
        if card.image_references:
            st.caption("Images: " + "; ".join(
                f"{r.kind.value} of slide {r.slide_number} on {r.placement.value}" + (f" {r.bbox}" if r.bbox else "")
                for r in card.image_references))
        s1, s2 = st.columns(2)
        save = s1.form_submit_button("Save")
        delete = s2.form_submit_button("Delete card")
    if errs:
        st.error("Will be skipped on export: " + "; ".join(errs))
    if save:
        new.edited = True
        result.cards = [new if c.id == card.id else c for c in result.cards]
        job.save_result(result)
        bump(result.slide_number)
        st.rerun()
    if delete:
        result.cards = [c for c in result.cards if c.id != card.id]
        job.save_result(result)
        bump(result.slide_number)
        st.rerun()


with tab_review:
    if not results:
        st.info("No cards yet — generate first.")
    else:
        with st.expander("All cards (table)", expanded=False):
            st.dataframe(
                [{"slide": c.source_slide, "id": c.id, "type": c.card_type.value,
                  "front / text": (c.cloze_text or c.front)[:140],
                  "back": (c.back or " → ".join(c.sequence_steps) or ", ".join(t.label for t in c.occlusion_targets))[:140]}
                 for c in all_cards],
                width="stretch", hide_index=True,
            )
        n = st.number_input("Slide", 1, len(slides), st.session_state.get("review_slide", 1), key="review_slide")
        info = slide_map[n]
        result = results.get(n)
        left, right = st.columns([1, 1])
        with left:
            st.image(info.ai_image_path, caption=f"Slide {n}", width="stretch")
            with st.expander("Extracted text"):
                st.text(info.combined_text or "(none)")
        with right:
            if st.button(f"Regenerate slide {n}", key=f"regen-{n}"):
                run_generation([n], force=True)
            if result is None:
                st.info("Not generated yet.")
            elif result.status == "failed":
                st.error(f"Failed: {result.error}")
            else:
                st.markdown(f"**Topic:** {result.slide_topic or '—'}  ·  model `{result.model}`")
                if result.no_cards_reason:
                    st.info(f"No cards: {result.no_cards_reason}")
                for w in result.warnings:
                    st.warning(w)
                for card in result.cards:
                    card_editor(card, result)
                if st.button("+ Add basic card", key=f"add-{n}-{rev(n)}"):
                    nid = max([int(c.id.split("-c")[-1]) for c in result.cards if "-c" in c.id] + [0]) + 1
                    result.cards.append(Card(id=f"s{n}-c{nid}", card_type=CardType.basic, front="New question", back="Answer", source_slide=n, edited=True))
                    job.save_result(result)
                    bump(n)
                    st.rerun()
                for i, bad in enumerate(result.malformed):
                    with st.expander(f"⚠️ Malformed card {i + 1}: {bad.reason}", expanded=True):
                        raw = st.text_area("Raw JSON (fix and restore)", json.dumps(bad.raw, indent=1), key=f"raw-{n}-{i}-{rev(n)}", height=180)
                        b1, b2 = st.columns(2)
                        if b1.button("Restore", key=f"restore-{n}-{i}-{rev(n)}"):
                            try:
                                fixed = Card(**_normalise_card(json.loads(raw), n))
                                fixed.id = f"s{n}-c{len(result.cards) + 1}"
                                fixed.edited = True
                                trial = result.model_copy(deep=True)
                                trial.cards.append(fixed)
                                trial.malformed.pop(i)
                                errs = card_errors(fixed, set(slide_map))
                                if errs:
                                    st.error("; ".join(errs))
                                else:
                                    job.save_result(trial)
                                    bump(n)
                                    st.rerun()
                            except Exception as exc:
                                st.error(f"Still invalid: {exc}")
                        if b2.button("Discard", key=f"discard-{n}-{i}-{rev(n)}"):
                            result.malformed.pop(i)
                            job.save_result(result)
                            bump(n)
                            st.rerun()


# ---------------------------------------------------------------- coverage
with tab_cov:
    rows = coverage_report(slides, results)
    ok = sum(1 for r in rows if r.status in ("covered", "no cards (reason given)"))
    st.write(f"**{ok}/{len(rows)}** slides accounted for.")
    st.dataframe(
        [{"slide": r.slide_number, "status": r.status, "cards": r.cards, "topic": r.topic,
          "note": r.note, "skipped items": "; ".join(r.skipped_items), "malformed": r.malformed, "warnings": r.warnings}
         for r in rows],
        width="stretch", hide_index=True,
    )
    flagged = [(n, r) for n, r in sorted(results.items()) if r.warnings or r.malformed]
    if flagged:
        st.subheader("Needs a look")
        for n, r in flagged:
            st.markdown(f"**Slide {n}** — " + " · ".join(r.warnings + [f"{len(r.malformed)} malformed card(s)"] * bool(r.malformed)))


# ---------------------------------------------------------------- image occlusion
with tab_io:
    io_cards = [(results[n], c) for n in sorted(results) for c in results[n].cards if c.card_type == CardType.image_occlusion]
    flagged_visuals = [(n, v) for n, r in sorted(results.items()) for v in r.visuals if v.decision == "occlude"]
    st.write(f"**{len(io_cards)}** image-occlusion candidate(s); AI flagged **{len(flagged_visuals)}** visual(s) for occlusion.")
    st.caption(
        "ready = every mask located from PDF text, OCR or set by you · ai_boxes = some masks are AI guesses · "
        "needs_masks = some labels not located. Use the visual editor to draw, drag, resize, relabel, add or delete masks; "
        "Save canvas masks writes them into the export pipeline."
    )
    try:
        st_canvas = load_st_canvas()
        canvas_ok = True
    except Exception as exc:
        st_canvas = None
        canvas_ok = False
        st.warning(f"Visual canvas unavailable ({exc}). Numeric editor still works — install with "
                   "`.venv/bin/pip install -r requirements.txt`.")

    for result, card in io_cards:
        status = card.extra_fields.get("io_status") or occlusion.io_status(card)
        with st.expander(f"Slide {card.source_slide} · {card.id} · {card.front} · {status}", expanded=status != "ready"):
            ref = card.image_references[0]
            key = f"io-{card.id}-{rev(result.slide_number)}"
            dropped = card.extra_fields.get("io_dropped")
            missing = card.extra_fields.get("io_missing")
            if dropped:
                st.info(f"Dropped suspicious auto boxes: {dropped}")
            if missing:
                st.warning(f"Unmatched labels: {missing}")
            if card.extra_fields.get("io_warnings"):
                st.caption(card.extra_fields["io_warnings"])

            with load_reference_image(ref, slide_map) as im:
                preview = draw_masks(im, [t.bbox for t in card.occlusion_targets if t.bbox])
                if canvas_ok and st_canvas is not None:
                    bg = ensure_pil_rgb(im)
                    cw, ch = canvas_size(bg.width, bg.height)
                    mode = st.radio(
                        "Canvas tool",
                        ["rect", "transform"],
                        format_func=lambda m: {
                            "rect": "Draw new box",
                            "transform": "Move / resize (select a box)",
                        }[m],
                        horizontal=True,
                        key=f"{key}-mode",
                    )
                    new_label = st.text_input(
                        "Label for next drawn box",
                        value="",
                        key=f"{key}-draw-label",
                        placeholder="e.g. Glomerulus",
                    )
                    canvas_result = st_canvas(
                        fill_color="rgba(230, 80, 60, 0.35)",
                        stroke_width=2,
                        stroke_color="#e6503c",
                        background_image=bg,
                        update_streamlit=True,
                        height=ch,
                        width=cw,
                        drawing_mode=mode,
                        initial_drawing=fabric_drawing_from_targets(card.occlusion_targets, cw, ch),
                        display_toolbar=True,
                        key=f"{key}-canvas",
                    )
                    c_save, c_auto = st.columns(2)
                    if c_save.button("Save canvas masks", type="primary", key=f"{key}-save-canvas"):
                        fallback = [t.label for t in card.occlusion_targets]
                        drawn = targets_from_canvas_json(
                            canvas_result.json_data if canvas_result else None,
                            cw,
                            ch,
                            fallback_labels=fallback,
                            default_label=(new_label.strip() or "label"),
                        )
                        # Preserve unmatched label-only targets the user still wants, unless canvas cleared everything intentionally.
                        unmatched = [OcclusionTarget(label=t.label, bbox=None, source=t.source)
                                     for t in card.occlusion_targets if t.bbox is None]
                        # If the canvas has boxes, those are authoritative geometry; merge labels from drawn.
                        if drawn:
                            card.occlusion_targets = drawn
                        elif unmatched:
                            card.occlusion_targets = unmatched
                        else:
                            card.occlusion_targets = []
                        # Attach any typed new label that has no box yet.
                        if new_label.strip() and all(t.label != new_label.strip() for t in card.occlusion_targets):
                            card.occlusion_targets.append(OcclusionTarget(label=new_label.strip()))
                        card.edited = True
                        card.extra_fields["io_status"] = occlusion.io_status(card)
                        card.extra_fields.pop("io_dropped", None)
                        job.save_result(result)
                        bump(result.slide_number)
                        st.rerun()
                    if c_auto.button("Re-run automatic label matching", key=f"{key}-auto"):
                        for t in card.occlusion_targets:
                            if t.source != "manual":
                                t.bbox = None
                        occlusion.resolve_slide(result, job)
                        job.save_result(result)
                        bump(result.slide_number)
                        st.rerun()
                else:
                    st.image(preview, width="stretch")
                    if st.button("Re-run automatic label matching", key=f"{key}-auto"):
                        for t in card.occlusion_targets:
                            if t.source != "manual":
                                t.bbox = None
                        occlusion.resolve_slide(result, job)
                        job.save_result(result)
                        bump(result.slide_number)
                        st.rerun()

            with st.expander("Label list / numeric fallback", expanded=not canvas_ok):
                with st.form(f"form-{key}"):
                    new_targets: List[OcclusionTarget] = []
                    for i, t in enumerate(card.occlusion_targets):
                        cc = st.columns([3, 1, 1, 1, 1, 1])
                        label = cc[0].text_input("Label", t.label, key=f"{key}-l{i}")
                        b = t.bbox or [0.0, 0.0, 0.0, 0.0]
                        vals = [cc[j + 1].number_input(nm, 0.0, 1.0, float(b[j]), 0.005, format="%.3f", key=f"{key}-{nm}{i}")
                                for j, nm in enumerate(("x0", "y0", "x1", "y1"))]
                        keep = cc[5].checkbox("keep", True, key=f"{key}-k{i}")
                        if not keep:
                            continue
                        changed = t.bbox is None and any(vals) or (t.bbox and [round(v, 4) for v in vals] != t.bbox)
                        try:
                            bbox = vals if (vals[2] - vals[0] > 0.005 and vals[3] - vals[1] > 0.005) else None
                            nt = OcclusionTarget(label=label, bbox=bbox, source="manual" if changed else t.source)
                        except Exception:
                            nt = OcclusionTarget(label=label, bbox=None)
                        new_targets.append(nt)
                    add_label = st.text_input("Add target label", key=f"{key}-new")
                    if st.form_submit_button("Save masks"):
                        if add_label.strip():
                            new_targets.append(OcclusionTarget(label=add_label.strip()))
                        card.occlusion_targets = new_targets
                        card.edited = True
                        card.extra_fields["io_status"] = occlusion.io_status(card)
                        job.save_result(result)
                        bump(result.slide_number)
                        st.rerun()
            errs = occlusion.mask_errors(card.occlusion_targets)
            if errs:
                st.warning("; ".join(errs))
    if flagged_visuals:
        with st.expander("Visual decisions recorded by the AI"):
            for n, v in flagged_visuals:
                st.markdown(f"- Slide {n}: {v.kind} — {v.description} ({v.reason or ''})")


# ---------------------------------------------------------------- export
with tab_export:
    if not all_cards:
        st.info("Nothing to export yet.")
    else:
        if failed:
            st.warning(f"Slides {failed} failed and will be missing from the deck. Retry them in the Generate tab first if you can.")
        if st.button("Build .apkg", type="primary"):
            out = job.dir / "out" / f"{Path(uploaded.name).stem}.apkg"
            try:
                path, report, tasks = build_deck(
                    slides, results, out, job.media_dir,
                    DeckOptions(deck_name, io_mode=io_mode, io_include_ai_boxes=io_ai_boxes, io_fallback_basic=io_fallback),
                    max_px=settings.deck_max_px,
                )
                st.session_state["built"] = (str(path), report.model_dump(), tasks)
            except Exception as exc:
                st.error(f"Packaging failed: {exc}")
        built = st.session_state.get("built")
        if built and Path(built[0]).exists():
            path, report, tasks = built
            st.success(f"Deck ready: {sum(report['notes_by_type'].values())} notes, {len(report['media_files'])} images.")
            st.json(report["notes_by_type"])
            st.download_button("⬇️ Download .apkg", Path(path).read_bytes(), file_name=Path(path).name, mime="application/octet-stream", type="primary")
            if tasks:
                st.download_button("Download occlusion tasks (.json)", json.dumps(tasks, indent=1), file_name=Path(path).stem + "_occlusion_tasks.json")
            if report["skipped_cards"]:
                st.error("Skipped invalid cards:\n" + "\n".join(report["skipped_cards"]))
            st.caption("In Anki: File → Import… → choose the .apkg. No note-type setup needed.")
