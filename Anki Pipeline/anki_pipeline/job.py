"""On-disk job state: one working directory per uploaded PDF (keyed by content hash).

Results are saved per slide as soon as they finish, so a crash, API outage or app restart
keeps completed slides, and regenerating a slide overwrites its file (no duplicates).
"""
from __future__ import annotations

import hashlib
import json
import shutil
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional

from . import pdf_extract
from .config import Settings
from .models import SlideInfo, SlideResult


def pdf_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


class Job:
    def __init__(self, job_dir: Path):
        self.dir = job_dir
        self.pdf_path = job_dir / "source.pdf"
        self.results_dir = job_dir / "results"
        self.media_dir = job_dir / "media"
        self.meta_path = job_dir / "meta.json"
        self.slides: List[SlideInfo] = []

    @classmethod
    def create(cls, settings: Settings, pdf_bytes: bytes, filename: str) -> "Job":
        job_dir = settings.workdir / "jobs" / pdf_hash(pdf_bytes)
        job_dir.mkdir(parents=True, exist_ok=True)
        job = cls(job_dir)
        if not job.pdf_path.exists():
            job.pdf_path.write_bytes(pdf_bytes)
        meta = job.meta
        meta.setdefault("filename", filename)
        meta.setdefault("title", Path(filename).stem)
        meta.setdefault("created", time.time())
        meta["touched"] = time.time()
        job.meta = meta
        job.results_dir.mkdir(exist_ok=True)
        return job

    @property
    def meta(self) -> dict:
        return json.loads(self.meta_path.read_text()) if self.meta_path.exists() else {}

    @meta.setter
    def meta(self, value: dict) -> None:
        self.meta_path.write_text(json.dumps(value, indent=1))

    @property
    def title(self) -> str:
        return self.meta.get("title") or "Lecture"

    def set_title(self, title: str) -> None:
        meta = self.meta
        meta["title"] = title
        self.meta = meta

    def extract(self, settings: Settings, progress: Optional[Callable[[int, int, str], None]] = None) -> List[SlideInfo]:
        self.slides = pdf_extract.extract(self.pdf_path, self.dir, settings, progress)
        return self.slides

    @property
    def slide_map(self) -> Dict[int, SlideInfo]:
        return {s.number: s for s in self.slides}

    def _result_path(self, number: int) -> Path:
        return self.results_dir / f"slide_{number:03d}.json"

    def save_result(self, result: SlideResult) -> None:
        self.results_dir.mkdir(exist_ok=True)
        tmp = self._result_path(result.slide_number).with_suffix(".tmp")
        tmp.write_text(result.model_dump_json(indent=1))
        tmp.replace(self._result_path(result.slide_number))

    def load_results(self) -> Dict[int, SlideResult]:
        out: Dict[int, SlideResult] = {}
        if not self.results_dir.exists():
            return out
        for path in sorted(self.results_dir.glob("slide_*.json")):
            try:
                r = SlideResult.model_validate_json(path.read_text())
                out[r.slide_number] = r
            except Exception:
                continue
        return out

    def clear_results(self) -> None:
        shutil.rmtree(self.results_dir, ignore_errors=True)
        self.results_dir.mkdir(exist_ok=True)

    def delete(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)


def cleanup_old_jobs(settings: Settings) -> int:
    root = settings.workdir / "jobs"
    if not root.exists():
        return 0
    cutoff = time.time() - settings.job_ttl_days * 86400
    removed = 0
    for job_dir in root.iterdir():
        meta = job_dir / "meta.json"
        try:
            touched = json.loads(meta.read_text()).get("touched", 0) if meta.exists() else job_dir.stat().st_mtime
        except Exception:
            touched = job_dir.stat().st_mtime
        if touched < cutoff:
            shutil.rmtree(job_dir, ignore_errors=True)
            removed += 1
    return removed
