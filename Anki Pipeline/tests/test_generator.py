import json

from anki_pipeline.ai_client import AIError, AIResponse, OfflineHeuristicClient
from anki_pipeline.generator import Generator, _chunks
from conftest import ScriptedClient, response_for, slide_json


def test_chunks_keep_consecutive_numbers():
    assert _chunks([1, 2, 3, 5, 6, 9], 2) == [[1, 2], [3], [5, 6], [9]]


def test_full_run_sends_text_and_image_per_slide(job, settings):
    client = ScriptedClient([response_for(n) for n in (1, 2, 3, 4)])
    summary = Generator(job, client, settings).run()
    assert summary.done == [1, 2, 3, 4] and not summary.failed
    first_turn = client.calls[1][0]
    assert "=== SLIDE 2 ===" in first_turn.text and "125 mL/min" in first_turn.text
    assert "Previous slide 1" in first_turn.text
    assert len(first_turn.images) == 1 and first_turn.images[0].exists()
    results = job.load_results()
    assert len(results[2].cards) == 4


def test_invalid_json_triggers_repair_turn(job, settings):
    client = ScriptedClient(["not json at all", response_for(2)])
    summary = Generator(job, client, settings).run([2])
    assert summary.done == [2]
    repair_turns = client.calls[1]
    assert [t.role for t in repair_turns] == ["user", "model", "user"]
    assert "could not be used" in repair_turns[-1].text


def test_rate_limit_retries_then_succeeds(job, settings):
    client = ScriptedClient([AIError("429", retryable=True), AIError("503", retryable=True), response_for(2)])
    assert Generator(job, client, settings).run([2]).done == [2]
    assert len(client.calls) == 3


def test_fatal_error_aborts_but_keeps_finished_slides(job, settings):
    client = ScriptedClient([response_for(1), response_for(2), AIError("401 bad key", retryable=False)])
    summary = Generator(job, client, settings).run()
    assert summary.done == [1, 2]
    assert summary.failed == [3]
    assert "bad key" in summary.aborted
    results = job.load_results()
    assert results[1].status == "done" and results[2].status == "done"
    assert results[3].status == "failed"
    # resuming only asks for the unfinished slides
    client2 = ScriptedClient([response_for(3), response_for(4)])
    summary2 = Generator(job, client2, settings).run()
    assert summary2.done == [3, 4] and summary2.skipped == [1, 2]


def test_exhausted_retries_marks_slide_failed_and_continues(job, settings):
    errs = [AIError("timeout", retryable=True)] * (settings.max_retries + 1)
    client = ScriptedClient(errs + [response_for(3)])
    summary = Generator(job, client, settings).run([2, 3])
    assert summary.failed == [2] and summary.done == [3]
    assert "timeout" in job.load_results()[2].error


def test_multi_slide_chunk_retries_missing_slide(job, settings):
    settings.slides_per_request = 3
    client = ScriptedClient([response_for(2, 3), response_for(4)])
    summary = Generator(job, client, settings).run([2, 3, 4])
    assert summary.done == [2, 3, 4]
    assert "=== SLIDE 4 ===" in client.calls[1][0].text
    assert "=== SLIDE 2 ===" not in client.calls[1][0].text


def test_truncated_multi_slide_answer_drops_last_slide(job, settings):
    settings.slides_per_request = 2
    client = ScriptedClient([AIResponse(response_for(2, 3), truncated=True), response_for(3)])
    summary = Generator(job, client, settings).run([2, 3])
    assert summary.done == [2, 3]
    assert len(client.calls) == 2


def test_regenerate_single_slide_replaces_without_duplicates(job, settings):
    Generator(job, ScriptedClient([response_for(2)]), settings).run([2])
    changed = slide_json(2)
    changed["cards"] = changed["cards"][:2]
    Generator(job, ScriptedClient([json.dumps({"slides": [changed]})]), settings).run([2], force=True)
    results = job.load_results()
    assert len(results[2].cards) == 2
    assert len(list(job.results_dir.glob("slide_002*"))) == 1


def test_offline_client_end_to_end(job, settings):
    summary = Generator(job, OfflineHeuristicClient("heuristic-demo"), settings).run()
    assert summary.done == [1, 2, 3, 4]
    results = job.load_results()
    assert results[1].no_cards_reason
    texts = " ".join(c.front + c.back + c.cloze_text for c in results[2].cards)
    assert "125 mL/min" in texts and "erythropoietin" in texts
