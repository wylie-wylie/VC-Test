"""Runtime settings, read from environment variables (optionally via a local .env)."""
from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List

try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except ImportError:  # pragma: no cover
    pass

PROVIDER_MODELS: Dict[str, List[str]] = {
    "gemini": ["gemini-3.8-flash", "gemini-2.5-flash", "gemini-3-flash-preview"],
    "openai": ["gpt-4.1", "gpt-4.1-mini", "gpt-4o"],
    "offline": ["heuristic-demo"],
}

PROVIDER_KEY_ENV = {"gemini": "GEMINI_API_KEY", "openai": "OPENAI_API_KEY", "offline": ""}


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


@dataclass
class Settings:
    provider: str = field(default_factory=lambda: os.environ.get("ANKI_PIPELINE_PROVIDER", "gemini"))
    model: str = field(default_factory=lambda: os.environ.get("ANKI_PIPELINE_MODEL", ""))
    render_dpi: int = field(default_factory=lambda: _int("ANKI_PIPELINE_RENDER_DPI", 200))
    ai_max_px: int = field(default_factory=lambda: _int("ANKI_PIPELINE_AI_MAX_PX", 1600))
    deck_max_px: int = field(default_factory=lambda: _int("ANKI_PIPELINE_DECK_MAX_PX", 1600))
    slides_per_request: int = field(default_factory=lambda: _int("ANKI_PIPELINE_SLIDES_PER_REQUEST", 1))
    max_retries: int = field(default_factory=lambda: _int("ANKI_PIPELINE_MAX_RETRIES", 4))
    request_timeout_s: float = field(default_factory=lambda: _float("ANKI_PIPELINE_TIMEOUT_S", 180.0))
    workdir: Path = field(
        default_factory=lambda: Path(
            os.environ.get("ANKI_PIPELINE_WORKDIR", Path(tempfile.gettempdir()) / "anki_pipeline")
        )
    )
    job_ttl_days: int = field(default_factory=lambda: _int("ANKI_PIPELINE_JOB_TTL_DAYS", 7))
    ocr_enabled: bool = field(default_factory=lambda: os.environ.get("ANKI_PIPELINE_OCR", "1") != "0")

    def resolved_model(self) -> str:
        return self.model or PROVIDER_MODELS.get(self.provider, [""])[0]

    def api_key(self) -> str:
        env = PROVIDER_KEY_ENV.get(self.provider, "")
        return os.environ.get(env, "") if env else ""
