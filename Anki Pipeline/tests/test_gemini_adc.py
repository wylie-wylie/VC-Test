"""Gemini API-key vs Application Default Credentials selection."""
from __future__ import annotations

import sys
import types as pytypes

import pytest

from anki_pipeline.ai_client import AIError, GeminiClient, make_client
from anki_pipeline.config import Settings


@pytest.fixture(autouse=True)
def _clear_gemini_env(monkeypatch):
    for name in (
        "GEMINI_API_KEY",
        "GEMINI_USE_ADC",
        "GOOGLE_GENAI_USE_ADC",
        "GOOGLE_CLOUD_PROJECT",
        "GCLOUD_PROJECT",
        "GOOGLE_CLOUD_LOCATION",
        "ANKI_PIPELINE_PROVIDER",
    ):
        monkeypatch.delenv(name, raising=False)


def test_settings_prefer_api_key_when_set(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    s = Settings(provider="gemini")
    assert s.gemini_auth_mode() == "api_key"
    assert s.gemini_use_adc() is False


def test_settings_adc_when_key_empty(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "  ")
    s = Settings(provider="gemini")
    assert s.gemini_auth_mode() == "adc"
    assert s.gemini_use_adc() is True


def test_settings_force_adc_over_key(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("GEMINI_USE_ADC", "1")
    s = Settings(provider="gemini")
    assert s.gemini_force_adc() is True
    assert s.gemini_use_adc() is True
    assert s.gemini_auth_mode() == "adc"


def test_gcloud_project_alias(monkeypatch):
    monkeypatch.setenv("GCLOUD_PROJECT", "proj-from-gcloud")
    s = Settings()
    assert s.google_cloud_project() == "proj-from-gcloud"
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "proj-preferred")
    s = Settings()
    assert s.google_cloud_project() == "proj-preferred"


def test_make_client_api_key_path(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    import anki_pipeline.ai_client as mod

    created = {}

    def fake_init(self, model, api_key="", timeout_s=180.0, *, use_adc=False, project="", location="global"):
        created.update(use_adc=use_adc, api_key=api_key)
        self.model = model
        self.api_key = api_key
        self.use_adc = use_adc
        self.auth_mode = "adc" if use_adc else "api_key"
        self.name = "gemini"

    monkeypatch.setattr(mod.GeminiClient, "__init__", fake_init)
    client = make_client(Settings(provider="gemini"))
    assert created["use_adc"] is False
    assert created["api_key"] == "test-key"
    assert client.auth_mode == "api_key"


def test_make_client_adc_when_no_key(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "demo-proj")
    import anki_pipeline.ai_client as mod

    created = {}

    def fake_init(self, model, api_key="", timeout_s=180.0, *, use_adc=False, project="", location="global"):
        created.update(use_adc=use_adc, api_key=api_key, project=project, location=location)
        self.model = model
        self.api_key = api_key
        self.use_adc = use_adc
        self.auth_mode = "adc" if use_adc else "api_key"
        self.name = "gemini"

    monkeypatch.setattr(mod.GeminiClient, "__init__", fake_init)
    client = make_client(Settings(provider="gemini"))
    assert created["use_adc"] is True
    assert created["api_key"] == ""
    assert created["project"] == "demo-proj"
    assert created["location"] == "global"
    assert client.auth_mode == "adc"


def test_gemini_adc_missing_credentials_message(monkeypatch):
    class Boom(Exception):
        pass

    class FakeAuth:
        @staticmethod
        def default(**kwargs):
            raise Boom("no adc")

    class FakeTypes:
        class HttpOptions:
            def __init__(self, **kwargs):
                pass

    google_mod = pytypes.ModuleType("google")
    google_mod.auth = FakeAuth
    genai_mod = pytypes.ModuleType("google.genai")
    genai_mod.types = FakeTypes
    google_mod.genai = genai_mod
    monkeypatch.setitem(sys.modules, "google", google_mod)
    monkeypatch.setitem(sys.modules, "google.auth", FakeAuth)
    monkeypatch.setitem(sys.modules, "google.genai", genai_mod)

    with pytest.raises(AIError) as ei:
        GeminiClient("gemini-2.5-flash", use_adc=True, project="p")
    assert "gcloud auth application-default login" in str(ei.value)
