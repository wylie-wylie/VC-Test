# Anki Pipeline — lecture PDF → Anki deck

Upload a lecture PDF, a vision LLM turns every slide (text **and** rendered image) into active-recall
cards following the card-writing rules in `anki_pipeline/prompts.py`, you review/edit, and download an
`.apkg` that imports into Anki with images, formatting and note types included.

## Run

```bash
cd ~/Desktop/"Anki Pipeline"
cp .env.example .env          # then configure Gemini auth (key or ADC)
.venv/bin/streamlit run app.py   # or double-click "Anki Pipeline.command"
```

Fresh setup: `python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt`
(Python ≥ 3.9; Tesseract optional: `brew install tesseract`).

Headless: `.venv/bin/python -m anki_pipeline.cli lecture.pdf -o lecture.apkg --deck "BME 300::Lecture 7"`
(`--slides 3-8 --regenerate` to redo some slides, `--provider offline` to try without a key).

Tests: `.venv/bin/python -m pytest -q`

## Auth (Gemini / OpenAI)

Credentials are read only from the environment (`.env` is loaded automatically and is git-ignored).

| Provider | Auth | Default model |
|---|---|---|
| Google Gemini (default) | `GEMINI_API_KEY` **or** Application Default Credentials | `gemini-3.8-flash` |
| OpenAI | `OPENAI_API_KEY` | `gpt-4.1` |
| Offline demo | — | heuristic, no AI; for trying the app only |

### Gemini API key

Set `GEMINI_API_KEY` in `.env`. Some Google orgs block API keys (`API Keys are Disallowed`); use ADC instead.

### Gemini Application Default Credentials (ADC)

When `GEMINI_API_KEY` is unset/empty, or when `GEMINI_USE_ADC=1`, the client uses ADC on the **Vertex AI** path (`google-genai` with `vertexai=True` — the Developer API still requires a key).

```bash
gcloud auth application-default login
# optional but recommended:
export GOOGLE_CLOUD_PROJECT=your-project-id   # GCLOUD_PROJECT also accepted
# optional:
# export GOOGLE_CLOUD_LOCATION=global
# export GEMINI_USE_ADC=1                     # force ADC even if a key is set
```

Your org may still need **Vertex AI API** enabled for the user/project (and billing/quota that covers Gemini on Vertex). Key-based access uses the Generative Language API instead.

The sidebar shows the active auth mode (`API key` vs `Application Default Credentials`) and does not hard-fail just because the key is missing.

Other knobs (`ANKI_PIPELINE_*`) are listed in `.env.example`.

## Using it

1. **Upload** one or more lecture PDFs; each is rendered at 200 DPI with text extracted (OCR for
   image-only slides). Progress is shown per file. Each PDF keeps its own on-disk job (content hash),
   so switching or adding files does not wipe another lecture's cards.
2. **Generate**: one request per slide by default, with the slide image, extracted text and
   neighbouring-slide context. Each slide is saved as soon as it finishes; on failure, press Generate
   again to retry only the missing slides. Re-uploading the same PDF resumes. With multiple PDFs,
   pick the **Active lecture** for review/IO, or use **Generate pending for all PDFs**.
3. **Review & edit**: per-slide view with the slide image, editable cards, add/delete, regenerate one
   slide, and malformed cards (shown with the validation error and raw JSON, fixable in place).
4. **Coverage**: every slide's status, skipped items and warnings (e.g. numbers on the slide that
   appear in no card).
5. **Image occlusion**: candidates with a visual mask editor (draw / drag / resize boxes on the
   slide image, edit labels, add/delete) plus a numeric fallback. Save canvas masks before export.
   The editor applies to the active lecture only.
6. **Export**: one `.apkg` per PDF by default (named from the filename stem). With multiple uploads
   you can optionally also build a **combined** `.apkg` (one package containing one Anki deck per
   lecture). Occlusion-task JSON is included when relevant.

**Import into Anki:** File → Import… → pick the `.apkg`. Note types are created automatically.
Notes are tagged `<deck>::slide_NNN`; re-importing an updated deck updates the same notes.

## Layout

```
app.py                     Streamlit UI
anki_pipeline/
  config.py                env settings, provider/model lists
  models.py                Pydantic schemas (cards, image refs, occlusion targets, coverage)
  pdf_extract.py           PyMuPDF render + text + word boxes
  ocr.py                   optional Tesseract
  images.py                crops, content-hash dedupe, stable media names, mask previews
  prompts.py               system prompt (rules A–J) and per-slide prompts
  ai_client.py             Gemini / OpenAI / offline clients, error classification, backoff
  parsing.py               JSON extraction/repair, card normalisation, malformed-card capture
  validation.py            card checks, cloze syntax, coverage report
  generator.py             chunking, retries, repair turns, per-slide persistence
  occlusion.py             label location (PDF text → OCR), placement heuristics, mask validation
  canvas_editor.py         Streamlit drawable-canvas helpers for the visual mask editor
  packaging.py             genanki note types + deck building
  job.py                   per-PDF working directory, resume, cleanup
  cli.py                   headless runner
tests/                     fixture PDF builder + 38 tests (incl. real Anki import)
```

## Note types

`Lecture Basic`, `Lecture Basic+Reversed`, `Lecture Cloze` (native cloze), `Lecture Sequence`
(numbered steps on the back), and `Image Occlusion (Anki Pipeline)` — a copy of Anki's stock Image
Occlusion note type (Anki ≥ 23.10) flagged with `originalStockKind = 6`.

## Image occlusion status

* The AI flags occlusion candidates and names **anatomy/histology/diagram labels** to hide (not slide
  titles, headers, footers, or decorative text). Prompts ask for complete label coverage on labeled
  figures. Each label is located from the PDF's own word boxes, then Tesseract OCR. Matching prefers
  OCR/PDF boxes that are not in the top title band or oversized; suspicious AI boxes are dropped and
  flagged (`io_dropped` / `io_missing`). If the AI's crop clipped a label, the crop is widened.
* **Visual editor** (Image occlusion tab): draw new boxes, switch to Move/resize to drag handles,
  edit labels in the list, Save canvas masks to persist into the `.apkg` export. Requires
  `streamlit-drawable-canvas` (in `requirements.txt`).
* A candidate whose masks were all located (or set by you) is exported as a **native Anki IO note**,
  one card per mask. Verified by importing into a real Anki 26.9 collection via the `anki` package:
  the note type is recognised as Image Occlusion, Anki's own IO parser reads the masks, and the cards
  render with masks. Not yet checked by eye in the Anki desktop reviewer or the IO editor.
* Candidates with missing masks become tasks (`*_occlusion_tasks.json`) plus an optional fallback basic
  card listing the labels with the image; nothing blocks the rest of the deck.
* AI-guessed boxes are not exported unless you tick the sidebar option (tagged `io_check_masks`).
