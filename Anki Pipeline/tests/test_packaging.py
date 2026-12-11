import json
import re
import sqlite3
import zipfile

import pytest

from anki_pipeline import ocr
from anki_pipeline.generator import Generator
from anki_pipeline.packaging import DeckOptions, build_combined_deck, build_deck
from conftest import ScriptedClient, response_for


def _build(job, settings, tmp_path, **opts):
    Generator(job, ScriptedClient([response_for(n) for n in (1, 2, 3, 4)]), settings).run()
    out = tmp_path / "out" / "deck.apkg"
    return build_deck(job.slides, job.load_results(), out, tmp_path / "media", DeckOptions("BME 300::Renal Fixture", **opts))


def _read_apkg(path, tmp_path):
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        media_map = json.loads(z.read("media"))
        z.extract("collection.anki2", tmp_path / "x")
        blobs = {media_map[k]: z.read(k) for k in media_map}
    con = sqlite3.connect(tmp_path / "x" / "collection.anki2")
    notes = con.execute("select flds, tags, mid from notes").fetchall()
    models = json.loads(con.execute("select models from col").fetchone()[0])
    con.close()
    return names, media_map, blobs, notes, models


def test_apkg_structure_notes_and_media(job, settings, tmp_path):
    path, report, tasks = _build(job, settings, tmp_path)
    names, media_map, blobs, notes, models = _read_apkg(path, tmp_path)
    assert "collection.anki2" in names
    # slide 2: 3 basic + 1 cloze; slide 3: IO + sequence + bidirectional; slide 4: IO
    expected_io = 2 if ocr.available() else 1
    assert report.notes_by_type.get("basic") == 3
    assert report.notes_by_type.get("cloze") == 1
    assert report.notes_by_type.get("sequence") == 1
    assert report.notes_by_type.get("bidirectional") == 1
    assert report.notes_by_type.get("image_occlusion") == expected_io
    assert len(notes) == sum(report.notes_by_type.values())
    assert set(media_map.values()) == set(report.media_files)
    # every <img src> refers to an included media file
    srcs = set()
    for flds, _tags, _mid in notes:
        srcs.update(re.findall(r'<img src="([^"]+)"', flds))
    assert srcs and srcs <= set(media_map.values())
    assert all(blobs[s][:4] in (b"\x89PNG", b"\xff\xd8\xff\xe0", b"\xff\xd8\xff\xdb") or blobs[s][:2] == b"\xff\xd8" for s in srcs)
    # sequence + bidirectional share one crop (stored once); the IO crop was widened to fit
    # the clipped "Collecting duct" label, so it is a second, different file
    crops = [m for m in media_map.values() if "_s003_crop_" in m]
    assert len(crops) == 2
    names_by_type = {m["name"] for m in models.values()}
    assert "Lecture Cloze (Anki Pipeline)" in names_by_type
    io_model = next(m for m in models.values() if m["name"].startswith("Image Occlusion"))
    assert io_model["originalStockKind"] == 6 and io_model["type"] == 1


def test_cloze_and_tags(job, settings, tmp_path):
    path, _, _ = _build(job, settings, tmp_path)
    _, _, _, notes, _ = _read_apkg(path, tmp_path)
    cloze = [f for f, t, m in notes if "{{c1::125 mL/min}}" in f]
    assert len(cloze) == 1 and "{{c2::7.40}}" in cloze[0]
    tags = " ".join(t for _, t, _ in notes)
    assert "renal_fixture::slide_002" in tags


def test_tasks_mode_exports_fallback_cards_and_tasks(job, settings, tmp_path):
    path, report, tasks = _build(job, settings, tmp_path, io_mode="tasks")
    assert report.occlusion_notes == 0
    assert len(tasks) == 2 and report.notes_by_type["io_fallback_basic"] == 2
    task = tasks[0]
    assert task["image"] in report.media_files and len(task["targets"]) == 4
    assert (path.parent / "deck_occlusion_tasks.json").exists()


def test_combined_deck_packages_multiple_lectures(job, settings, tmp_path):
    Generator(job, ScriptedClient([response_for(n) for n in (1, 2, 3, 4)]), settings).run()
    results = job.load_results()
    _, single_report, _ = build_deck(
        job.slides,
        results,
        tmp_path / "out" / "one.apkg",
        tmp_path / "media_one",
        DeckOptions("BME 300::Renal Fixture"),
    )
    path, report, _tasks = build_combined_deck(
        [
            (job.slides, results, tmp_path / "media_a", DeckOptions("BME 300::Renal Fixture")),
            (job.slides, results, tmp_path / "media_b", DeckOptions("BME 300::Other Lecture")),
        ],
        tmp_path / "out" / "combined.apkg",
    )
    assert path.exists()
    assert sum(report.notes_by_type.values()) == 2 * sum(single_report.notes_by_type.values())
    names, _, _, notes, _ = _read_apkg(path, tmp_path / "combined_read")
    assert "collection.anki2" in names
    assert len(notes) == sum(report.notes_by_type.values())


def test_imports_into_real_anki_collection(job, settings, tmp_path):
    anki = pytest.importorskip("anki.collection")
    from anki.import_export_pb2 import ImportAnkiPackageRequest

    path, report, _ = _build(job, settings, tmp_path)
    (tmp_path / "anki").mkdir()
    col = anki.Collection(str(tmp_path / "anki" / "collection.anki2"))
    try:
        col.import_anki_package(ImportAnkiPackageRequest(package_path=str(path)))
        assert col.note_count() == sum(report.notes_by_type.values())
        deck_names = [d.name for d in col.decks.all_names_and_ids()]
        assert "BME 300::Renal Fixture" in deck_names
        io_type = col.models.by_name("Image Occlusion (Anki Pipeline)")
        assert io_type["originalStockKind"] == 6
        io_nids = col.find_notes(f'"note:{io_type["name"]}"')
        assert io_nids
        note = col.get_note(io_nids[0])
        q = note.cards()[0].question()
        assert 'data-shape="rect"' in q and "anki.imageOcclusion.setup" in q
        assert len(note.cards()) == 4  # one card per mask
        parsed = col._backend.get_image_occlusion_note(note_id=note.id)
        assert parsed.note.occlusions  # Anki's own IO parser accepts the masks
        cloze_nid = col.find_notes('"note:Lecture Cloze (Anki Pipeline)"')[0]
        assert len(col.get_note(cloze_nid).cards()) == 2
        media_dir = col.media.dir()
        import os
        for name in report.media_files:
            assert os.path.exists(os.path.join(media_dir, name)), name
        assert col.media.check().missing == []
    finally:
        col.close()
