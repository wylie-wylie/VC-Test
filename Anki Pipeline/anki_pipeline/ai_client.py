"""Vision-LLM clients (Gemini, OpenAI) plus an offline heuristic stand-in.

All clients expose ``generate(system, turns) -> AIResponse`` where ``turns`` is a list of
``Turn`` (role, text, image paths). Retries/backoff live in ``call_with_retries``.
"""
from __future__ import annotations

import base64
import json
import random
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional

from .config import Settings


class AIError(RuntimeError):
    def __init__(self, message: str, retryable: bool = False, retry_after: Optional[float] = None):
        super().__init__(message)
        self.retryable = retryable
        self.retry_after = retry_after


@dataclass
class Turn:
    role: str  # "user" | "model"
    text: str
    images: List[Path] = field(default_factory=list)


@dataclass
class AIResponse:
    text: str
    truncated: bool = False
    model: str = ""


def _redact(text: str, secret: str) -> str:
    return text.replace(secret, "[key]") if secret else text


def _mime(path: Path) -> str:
    return "image/png" if path.suffix.lower() == ".png" else "image/jpeg"


class BaseClient:
    name = "base"

    def __init__(self, model: str, api_key: str = "", timeout_s: float = 180.0):
        self.model = model
        self.api_key = api_key
        self.timeout_s = timeout_s

    def generate(self, system: str, turns: List[Turn]) -> AIResponse:  # pragma: no cover
        raise NotImplementedError


class GeminiClient(BaseClient):
    name = "gemini"

    def __init__(
        self,
        model: str,
        api_key: str = "",
        timeout_s: float = 180.0,
        *,
        use_adc: bool = False,
        project: str = "",
        location: str = "global",
    ):
        super().__init__(model, api_key, timeout_s)
        self.use_adc = bool(use_adc) or not bool(api_key)
        self.project = (project or "").strip()
        self.location = (location or "").strip() or "global"
        self.auth_mode = "adc" if self.use_adc else "api_key"
        try:
            from google import genai
            from google.genai import types
        except ImportError as exc:
            raise AIError("google-genai is not installed: pip install google-genai") from exc
        self._types = types
        http_options = types.HttpOptions(timeout=int(timeout_s * 1000))
        if self.use_adc:
            self._client = self._client_from_adc(genai, http_options)
        else:
            if not api_key:
                raise AIError("GEMINI_API_KEY is not set (add it to your environment or .env).")
            self._client = genai.Client(api_key=api_key, http_options=http_options)

    def _client_from_adc(self, genai, http_options):
        """Build a Vertex AI google-genai Client via Application Default Credentials.

        google-genai only accepts OAuth/ADC on the Vertex AI path (``vertexai=True``).
        The Gemini Developer API still requires an API key.
        """
        try:
            import google.auth
        except ImportError as exc:
            raise AIError("google-auth is not installed: pip install google-auth") from exc
        try:
            credentials, adc_project = google.auth.default(
                scopes=["https://www.googleapis.com/auth/cloud-platform"]
            )
        except Exception as exc:
            raise AIError(
                "Gemini ADC credentials not found. Run:\n"
                "  gcloud auth application-default login\n"
                "Optionally set GOOGLE_CLOUD_PROJECT (or GCLOUD_PROJECT), then retry. "
                f"({type(exc).__name__})"
            ) from exc
        project = self.project or (adc_project or "").strip()
        if not project:
            raise AIError(
                "Could not resolve a Google Cloud project for Gemini ADC. "
                "Set GOOGLE_CLOUD_PROJECT or GCLOUD_PROJECT, or run "
                "`gcloud auth application-default set-quota-project YOUR_PROJECT_ID`."
            )
        self.project = project
        # Pass credentials explicitly so an env GEMINI_API_KEY cannot win over ADC.
        return genai.Client(
            vertexai=True,
            credentials=credentials,
            project=project,
            location=self.location,
            http_options=http_options,
        )

    def generate(self, system: str, turns: List[Turn]) -> AIResponse:
        types = self._types
        contents = []
        for turn in turns:
            parts = [types.Part.from_text(text=turn.text)]
            for img in turn.images:
                parts.append(types.Part.from_bytes(data=Path(img).read_bytes(), mime_type=_mime(Path(img))))
            contents.append(types.Content(role="model" if turn.role == "model" else "user", parts=parts))
        config = types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            temperature=0.2,
            max_output_tokens=32768,
        )
        try:
            resp = self._client.models.generate_content(model=self.model, contents=contents, config=config)
        except Exception as exc:  # google.genai.errors.APIError and transport errors
            raise _classify(exc, self.api_key) from exc
        truncated = False
        try:
            reason = str(resp.candidates[0].finish_reason or "")
            truncated = "MAX_TOKENS" in reason
            if "SAFETY" in reason or "RECITATION" in reason:
                raise AIError(f"Gemini stopped generation ({reason}).", retryable=True)
        except (AttributeError, IndexError, TypeError):
            pass
        text = getattr(resp, "text", None) or ""
        if not text:
            raise AIError("Gemini returned an empty response.", retryable=True)
        return AIResponse(text=text, truncated=truncated, model=self.model)


class OpenAIClient(BaseClient):
    name = "openai"

    def __init__(self, model: str, api_key: str, timeout_s: float = 180.0):
        super().__init__(model, api_key, timeout_s)
        if not api_key:
            raise AIError("OPENAI_API_KEY is not set (add it to your environment or .env).")
        try:
            from openai import OpenAI
        except ImportError as exc:
            raise AIError("openai is not installed: pip install openai") from exc
        self._client = OpenAI(api_key=api_key, timeout=timeout_s, max_retries=0)

    def generate(self, system: str, turns: List[Turn]) -> AIResponse:
        messages = [{"role": "system", "content": system}]
        for turn in turns:
            if turn.role == "model":
                messages.append({"role": "assistant", "content": turn.text})
                continue
            content = [{"type": "text", "text": turn.text}]
            for img in turn.images:
                b64 = base64.b64encode(Path(img).read_bytes()).decode()
                content.append(
                    {"type": "image_url", "image_url": {"url": f"data:{_mime(Path(img))};base64,{b64}", "detail": "high"}}
                )
            messages.append({"role": "user", "content": content})
        try:
            resp = self._client.chat.completions.create(
                model=self.model,
                messages=messages,
                response_format={"type": "json_object"},
                temperature=0.2,
            )
        except Exception as exc:
            raise _classify(exc, self.api_key) from exc
        choice = resp.choices[0]
        text = choice.message.content or ""
        if not text:
            raise AIError("OpenAI returned an empty response.", retryable=True)
        return AIResponse(text=text, truncated=choice.finish_reason == "length", model=self.model)


class OfflineHeuristicClient(BaseClient):
    """No-AI stand-in: turns slide text lines into simple cards.

    It exists so the whole pipeline (UI, validation, images, packaging) can run without an
    API key. Its cards are crude and are NOT a substitute for the vision model.
    """

    name = "offline"

    def generate(self, system: str, turns: List[Turn]) -> AIResponse:
        prompt = next(t.text for t in reversed(turns) if t.role == "user")
        slides = []
        for match in re.finditer(r"=== SLIDE (\d+) ===\nExtracted text:\n(.*?)(?=\n=== SLIDE |\Z)", prompt, re.S):
            slides.append(_heuristic_slide(int(match.group(1)), match.group(2)))
        return AIResponse(text=json.dumps({"slides": slides}), model="heuristic-demo")


_NUM = re.compile(r"\d+(?:\.\d+)?\s*(?:%|mm\s?Hg|mmHg|mL|ml|L|mg|g|kg|mEq/L|mmol/L|bpm|°C|s|ms|min)?")


def _heuristic_slide(number: int, text: str) -> dict:
    lines = [re.sub(r"^[\s•\-\u2022\u25aa\u25cf*–o]+", "", ln).strip() for ln in text.splitlines()]
    lines = [ln for ln in lines if ln and not ln.startswith("(no extractable text") and ln != "[OCR]"]
    if not lines:
        return {
            "slide_number": number,
            "slide_topic": "",
            "no_cards_reason": "No extractable text; the offline heuristic cannot read images.",
            "cards": [],
            "coverage": [],
        }
    topic, body = lines[0], lines[1:]
    if len(lines) <= 2:
        return {"slide_number": number, "slide_topic": topic, "no_cards_reason": "Title slide (offline heuristic).", "cards": [], "coverage": []}
    cards, coverage, leftovers = [], [], []
    for ln in body:
        cid = f"s{number}-c{len(cards) + 1}"
        if ":" in ln and len(ln.split(":", 1)[0]) <= 60 and ln.split(":", 1)[1].strip():
            term, definition = (p.strip() for p in ln.split(":", 1))
            cards.append({"id": cid, "card_type": "basic", "front": f"{topic}: what is <b>{term}</b>?", "back": definition})
        elif _NUM.search(ln) and re.search(r"\d", ln):
            m = next(m for m in _NUM.finditer(ln) if re.search(r"\d", m.group(0)))
            cloze = ln[: m.start()] + "{{c1::" + m.group(0).strip() + "}}" + ln[m.start() + len(m.group(0).rstrip()) :]
            cards.append({"id": cid, "card_type": "cloze", "cloze_text": cloze})
        else:
            leftovers.append(ln)
            continue
        coverage.append({"item": ln, "status": "carded", "card_ids": [cid]})
    if leftovers:
        cid = f"s{number}-c{len(cards) + 1}"
        items = "".join(f"<li>{ln}</li>" for ln in leftovers)
        cards.append({"id": cid, "card_type": "basic", "front": f"{topic}: key points?", "back": f"<ul>{items}</ul>"})
        coverage += [{"item": ln, "status": "folded", "card_ids": [cid]} for ln in leftovers]
    if not cards:
        return {"slide_number": number, "slide_topic": topic, "no_cards_reason": "Title-only slide.", "cards": [], "coverage": []}
    cards[0]["image_references"] = [{"kind": "full_slide", "slide_number": number, "placement": "back"}]
    for c in cards:
        c["tags"] = ["offline_demo"]
    return {"slide_number": number, "slide_topic": topic, "cards": cards, "coverage": coverage, "visuals": []}


def _classify(exc: Exception, secret: str) -> AIError:
    text = _redact(f"{type(exc).__name__}: {exc}", secret)[:500]
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    try:
        code = int(code) if code is not None else None
    except (TypeError, ValueError):
        code = None
    lowered = text.lower()
    if code == 429 or "429" in text or "resource_exhausted" in lowered or "rate limit" in lowered:
        return AIError(f"Rate limited / quota: {text}", retryable=True, retry_after=_retry_after(exc))
    if code in (401, 403) or "api key" in lowered or "permission" in lowered or "authentication" in lowered:
        hint = "check your API key" if secret else "check ADC login, project access, and that Vertex AI API is enabled"
        return AIError(f"Authentication failed - {hint}. {text}", retryable=False)
    if code == 404 or "not_found" in lowered or "notfound" in lowered:
        return AIError(f"Model not found - pick another model. {text}", retryable=False)
    if code == 400 or "invalid_argument" in lowered or "badrequest" in lowered:
        return AIError(f"Request rejected by the API: {text}", retryable=False)
    # 5xx, timeouts, connection resets and anything unknown: worth retrying
    return AIError(f"Temporary API failure: {text}", retryable=True)


def _retry_after(exc: Exception) -> Optional[float]:
    resp = getattr(exc, "response", None)
    headers = getattr(resp, "headers", None) or {}
    try:
        return float(headers.get("retry-after")) if headers.get("retry-after") else None
    except (TypeError, ValueError):
        return None


def call_with_retries(
    fn: Callable[[], AIResponse],
    max_retries: int,
    on_retry: Optional[Callable[[int, AIError, float], None]] = None,
    base_delay: float = 2.0,
    sleep: Callable[[float], None] = time.sleep,
) -> AIResponse:
    attempt = 0
    while True:
        try:
            return fn()
        except AIError as err:
            if not err.retryable or attempt >= max_retries:
                raise
            delay = err.retry_after or min(60.0, base_delay * (2**attempt)) * (0.75 + random.random() / 2)
            attempt += 1
            if on_retry:
                on_retry(attempt, err, delay)
            sleep(delay)


def make_client(settings: Settings) -> BaseClient:
    model = settings.resolved_model()
    if settings.provider == "gemini":
        use_adc = settings.gemini_use_adc()
        return GeminiClient(
            model,
            "" if use_adc else settings.api_key(),
            settings.request_timeout_s,
            use_adc=use_adc,
            project=settings.google_cloud_project(),
            location=settings.google_cloud_location(),
        )
    if settings.provider == "openai":
        return OpenAIClient(model, settings.api_key(), settings.request_timeout_s)
    if settings.provider == "offline":
        return OfflineHeuristicClient(model)
    raise AIError(f"Unknown provider: {settings.provider}")
