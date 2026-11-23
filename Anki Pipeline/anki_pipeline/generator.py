"""Orchestrates AI card generation slide-by-slide with retries and partial-result persistence."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional

from . import occlusion
from .ai_client import AIError, BaseClient, Turn, call_with_retries
from .config import Settings
from .job import Job
from .models import SlideInfo, SlideResult
from .parsing import ParseError, parse_response
from .prompts import SYSTEM_PROMPT, build_user_prompt, repair_prompt
from .validation import validate_slide

ProgressFn = Optional[Callable[[int, int, str], None]]
PARSE_ATTEMPTS = 3


class FatalGenerationError(RuntimeError):
    """Errors that make continuing pointless (bad key, unknown model)."""


@dataclass
class RunSummary:
    done: List[int]
    failed: List[int]
    skipped: List[int]
    aborted: Optional[str] = None


def _chunks(numbers: List[int], size: int) -> List[List[int]]:
    """Group into runs of consecutive slide numbers of at most ``size``."""
    out: List[List[int]] = []
    for n in numbers:
        if out and len(out[-1]) < size and out[-1][-1] == n - 1:
            out[-1].append(n)
        else:
            out.append([n])
    return out


class Generator:
    def __init__(self, job: Job, client: BaseClient, settings: Settings, log: Callable[[str], None] = lambda m: None):
        self.job = job
        self.client = client
        self.settings = settings
        self.log = log

    def run(
        self,
        slide_numbers: Optional[List[int]] = None,
        force: bool = False,
        progress: ProgressFn = None,
        should_stop: Callable[[], bool] = lambda: False,
    ) -> RunSummary:
        slides = self.job.slide_map
        existing = self.job.load_results()
        targets = sorted(slide_numbers or slides.keys())
        pending = [n for n in targets if force or n not in existing or existing[n].status != "done"]
        summary = RunSummary(done=[], failed=[], skipped=[n for n in targets if n not in pending])
        total = len(targets)
        finished = len(summary.skipped)
        topics = {n: r.slide_topic for n, r in existing.items()}
        for chunk in _chunks(pending, max(1, self.settings.slides_per_request)):
            if should_stop():
                summary.aborted = "Stopped by user."
                break
            if progress:
                progress(finished, total, f"Generating slide(s) {', '.join(map(str, chunk))} of {len(slides)}")
            try:
                results = self._generate_chunk(chunk, slides, topics)
            except FatalGenerationError as exc:
                summary.aborted = str(exc)
                for n in chunk:
                    self._save_failed(n, str(exc))
                    summary.failed.append(n)
                break
            for n in chunk:
                r = results[n]
                self.job.save_result(r)
                topics[n] = r.slide_topic
                (summary.done if r.status == "done" else summary.failed).append(n)
            finished += len(chunk)
            if progress:
                progress(finished, total, f"Finished slide(s) {', '.join(map(str, chunk))}")
        return summary

    def _save_failed(self, n: int, error: str) -> None:
        self.job.save_result(SlideResult(slide_number=n, status="failed", error=error, model=self.client.model))

    def _generate_chunk(self, chunk: List[int], slides: Dict[int, SlideInfo], topics: Dict[int, str]) -> Dict[int, SlideResult]:
        results: Dict[int, SlideResult] = {}
        remaining = list(chunk)
        last_error = ""
        turns: List[Turn] = []
        for attempt in range(PARSE_ATTEMPTS):
            if not remaining:
                break
            if not turns:
                turns = [self._initial_turn(remaining, slides, topics)]
            try:
                resp = call_with_retries(
                    lambda: self.client.generate(SYSTEM_PROMPT, turns),
                    self.settings.max_retries,
                    on_retry=lambda i, err, d: self.log(f"Retry {i} in {d:.0f}s: {err}"),
                )
            except AIError as err:
                if not err.retryable:
                    raise FatalGenerationError(str(err)) from err
                last_error = str(err)
                break
            try:
                parsed, problems = parse_response(resp.text, remaining)
            except ParseError as err:
                last_error = f"Unusable response ({err})"
                self.log(f"Slides {remaining}: {last_error}; asking the model to repair it")
                turns = turns + [Turn("model", resp.text[:6000]), Turn("user", repair_prompt(str(err)))]
                continue
            for p in problems:
                self.log(f"Slides {remaining}: {p}")
            for n, r in parsed.items():
                if resp.truncated and len(remaining) > 1 and n == max(parsed):
                    continue  # last slide of a truncated multi-slide answer is likely incomplete
                r.model = resp.model or self.client.model
                results[n] = self._finalise(r, slides)
            remaining = [n for n in remaining if n not in results]
            if remaining:
                last_error = "; ".join(problems) or "Slides missing from response"
                turns = []  # fresh request for just the missing slides
        for n in remaining:
            results[n] = SlideResult(slide_number=n, status="failed", error=last_error or "No usable response", model=self.client.model)
        return results

    def _initial_turn(self, numbers: List[int], slides: Dict[int, SlideInfo], topics: Dict[int, str]) -> Turn:
        batch = [slides[n] for n in numbers]
        prev = slides.get(numbers[0] - 1)
        nxt = slides.get(numbers[-1] + 1)
        prompt = build_user_prompt(batch, self.job.title, prev, topics.get(numbers[0] - 1, ""), nxt)
        return Turn("user", prompt, [Path(s.ai_image_path) for s in batch])

    def _finalise(self, result: SlideResult, slides: Dict[int, SlideInfo]) -> SlideResult:
        result.status = "done"
        result = validate_slide(result, slides.get(result.slide_number), set(slides))
        try:
            occlusion.resolve_slide(result, self.job)
        except Exception as exc:  # occlusion must never block the deck
            result.warnings.append(f"Occlusion target matching failed: {exc}")
        return result
