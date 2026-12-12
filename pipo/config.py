"""Configuration.

Precedence (lowest → highest):
  1. defaults in :class:`Settings`
  2. ``data/settings.json`` (written by the UI; never contains secrets)
  3. environment variables / ``.env`` (``PIPO_*`` names, plus legacy names from the old app)

Secrets (API keys) are read only from the environment and are never written to disk by PIPO.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Provider presets for the OpenAI-compatible client.
LLM_PRESETS: dict[str, dict[str, Any]] = {
    # Gemini's OpenAI-compatible endpoint. 3.5 Flash-Lite: fastest stable model (good for voice).
    # "low" reasoning keeps replies quick; Gemini 3/4 models cannot switch thinking off entirely.
    "gemini": {"base_url": "https://generativelanguage.googleapis.com/v1beta/openai", "model": "gemini-3.5-flash-lite",
               "extra": {"reasoning_effort": "low"}},
    "groq": {"base_url": "https://api.groq.com/openai/v1", "model": "openai/gpt-oss-20b"},
    "ollama": {"base_url": "http://127.0.0.1:11434/v1", "model": "qwen2.5:3b"},
    "openai": {"base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini"},
    "openrouter": {"base_url": "https://openrouter.ai/api/v1", "model": "openai/gpt-oss-20b"},
    "custom": {"base_url": "http://127.0.0.1:1234/v1", "model": "local-model"},
}

# Settings the UI may change at runtime (whitelist; everything else is file/env only).
UI_EDITABLE = {
    "assistant_name", "user_name", "llm_provider", "llm_model", "llm_base_url", "llm_temperature",
    "stt_engine", "whisper_model", "language", "stt_hints", "mic_source", "stt_beam_size", "whisper_device", "tts_engine", "tts_voice", "tts_voice_hi", "tts_rate",
    "activation", "wake_phrases", "input_device", "output_device", "default_city",
    "memory_turns", "silence_ms", "vad_aggressiveness", "vad_min_level", "save_history",
}


def _default_home_dirs() -> list[str]:
    home = Path.home()
    return [str(home / d) for d in ("Documents", "Desktop", "Downloads", "Music", "Pictures", "Videos")]


@dataclass
class Settings:
    # Identity
    assistant_name: str = "PIPO"
    user_name: str = ""

    # LLM
    llm_provider: str = "auto"  # auto | gemini | groq | ollama | openai | openrouter | custom | none
    llm_base_url: str = ""
    llm_model: str = ""
    llm_temperature: float = 0.6
    llm_max_tokens: int = 1024
    llm_timeout_s: float = 60.0
    llm_extra: dict[str, Any] = field(default_factory=dict)  # extra JSON body fields

    # Speech-to-text
    stt_engine: str = "whisper"  # whisper | groq
    whisper_model: str = "auto"  # auto (small on GPU, base on CPU) | tiny | base | small | medium
    whisper_device: str = "auto"  # auto (GPU if usable) | cpu | cuda
    mic_source: str = "auto"  # auto (the PIPO page's browser mic when open, else system) | browser | system
    stt_beam_size: int = 5  # 1 = fastest; 5 = noticeably more accurate for ~10% more time
    stt_hints: str = ""  # comma-separated words Whisper should expect (names, places)
    whisper_compute_type: str = "int8"
    language: str = "en,hi"  # ISO code, a list such as "en,hi" (detect among them), or "auto"
    tts_voice_hi: str = "hi-IN-SwaraNeural"  # used for replies written in Hindi (Devanagari)

    # Text-to-speech
    tts_engine: str = "edge"  # edge | sapi | none
    tts_voice: str = "en-US-AriaNeural"
    tts_rate: str = "+5%"

    # Audio devices (None = system default; int index or name substring)
    input_device: int | str | None = None
    output_device: int | str | None = None

    # Voice activity detection / endpointing
    vad_aggressiveness: int = 2  # 0..3 (webrtcvad)
    vad_min_level: int = 40  # absolute floor (int16 RMS) a frame must exceed to count as speech; quiet mics need low values
    silence_ms: int = 1300  # trailing silence that ends an utterance (headsets gate audio mid-sentence)
    min_speech_ms: int = 250
    max_utterance_s: float = 30.0
    listen_timeout_s: float = 8.0  # give up if no speech starts within this time

    # Activation
    activation: str = "push_to_talk"  # push_to_talk | conversation | wake_word
    wake_phrases: list[str] = field(default_factory=lambda: ["hey pipo", "ok pipo", "pipo"])

    # Memory
    save_history: bool = True
    memory_turns: int = 12  # user+assistant pairs kept in the prompt window
    memory_chars: int = 12000  # hard cap on history characters sent to the LLM

    # Automation
    allowed_dirs: list[str] = field(default_factory=_default_home_dirs)
    notes_dir: str = str(Path.home() / "Documents" / "PIPO")
    scripts: dict[str, str] = field(default_factory=dict)  # name -> absolute path (approved)
    apps: dict[str, str] = field(default_factory=dict)  # spoken alias -> executable path / URI

    # Real-time info
    default_city: str = ""

    # Server
    host: str = "127.0.0.1"
    port: int = 8765

    # Secrets: environment only, excluded from settings.json
    llm_api_key: str = field(default="", repr=False)
    groq_api_key: str = field(default="", repr=False)
    gemini_api_key: str = field(default="", repr=False)

    # ------------------------------------------------------------------ helpers
    def resolved_llm(self) -> tuple[str, str, str, str]:
        """Return (provider, base_url, model, api_key) after applying presets and 'auto'."""
        provider = (self.llm_provider or "auto").lower()
        if provider == "auto":
            if self.llm_base_url:
                provider = "custom"
            elif self.gemini_api_key:
                provider = "gemini"
            elif self.groq_api_key:
                provider = "groq"
            else:
                provider = "ollama"  # probed at runtime; falls back to "none" if unreachable
        if provider == "none":
            return "none", "", "", ""
        preset = LLM_PRESETS.get(provider, LLM_PRESETS["custom"])
        base_url = self.llm_base_url or preset["base_url"]
        model = self.llm_model or preset["model"]
        key = self.llm_api_key or {"groq": self.groq_api_key, "gemini": self.gemini_api_key}.get(provider, "")
        return provider, base_url.rstrip("/"), model, key

    def llm_extra_body(self, provider: str) -> dict[str, Any]:
        """Extra JSON fields for the request: the user's llm_extra, else the provider preset's."""
        if self.llm_extra:
            return dict(self.llm_extra)
        if self.llm_model and provider == "gemini" and not self.llm_model.startswith("gemini-"):
            return {}
        return dict(LLM_PRESETS.get(provider, {}).get("extra", {}))

    def public_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d.pop("llm_api_key", None)
        d.pop("groq_api_key", None)
        d.pop("gemini_api_key", None)
        return d


SECRET_FIELDS = {"llm_api_key", "groq_api_key", "gemini_api_key"}

# Legacy names from the original app's .env. They are read from the .env FILE only, never from the
# process environment: on Windows "Username" would otherwise match the OS variable USERNAME.
LEGACY_ENV_MAP = {
    "Assistantname": "assistant_name", "Username": "user_name", "GroqAPIKey": "groq_api_key",
    "InputLanguage": "language", "AssistantVoice": "tts_voice",
}

# env var -> field
ENV_MAP = {
    "PIPO_ASSISTANT_NAME": "assistant_name",
    "PIPO_USER_NAME": "user_name",
    "PIPO_LLM_PROVIDER": "llm_provider",
    "PIPO_LLM_BASE_URL": "llm_base_url",
    "PIPO_LLM_MODEL": "llm_model",
    "PIPO_LLM_API_KEY": "llm_api_key",
    "GROQ_API_KEY": "groq_api_key",
    "GEMINI_API_KEY": "gemini_api_key",
    "GOOGLE_API_KEY": "gemini_api_key",
    "PIPO_STT_ENGINE": "stt_engine",
    "PIPO_WHISPER_MODEL": "whisper_model",
    "PIPO_WHISPER_DEVICE": "whisper_device",
    "PIPO_STT_HINTS": "stt_hints",
    "PIPO_MIC_SOURCE": "mic_source",
    "PIPO_LANGUAGE": "language",
    "PIPO_TTS_VOICE_HI": "tts_voice_hi",
    "PIPO_TTS_ENGINE": "tts_engine",
    "PIPO_TTS_VOICE": "tts_voice",
    "PIPO_INPUT_DEVICE": "input_device",
    "PIPO_OUTPUT_DEVICE": "output_device",
    "PIPO_ACTIVATION": "activation",
    "PIPO_VAD_MIN_LEVEL": "vad_min_level",
    "PIPO_DEFAULT_CITY": "default_city",
    "PIPO_HOST": "host",
    "PIPO_PORT": "port",
}


def data_dir() -> Path:
    """Directory for runtime data (settings, SQLite DB, logs)."""
    env = os.environ.get("PIPO_DATA_DIR")
    if env:
        p = Path(env)
    elif getattr(sys, "frozen", False):
        p = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "PIPO"
    else:
        p = PROJECT_ROOT / "data"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _coerce(name: str, raw: Any) -> Any:
    """Convert a raw (string/JSON) value to the declared type of ``name``."""
    default = Settings.__dataclass_fields__[name].default
    factory = Settings.__dataclass_fields__[name].default_factory  # type: ignore[misc]
    sample = factory() if callable(factory) else default
    if name in ("input_device", "output_device"):
        if raw in (None, "", "default"):
            return None
        try:
            return int(raw)
        except (TypeError, ValueError):
            return str(raw)
    if isinstance(raw, str):
        if isinstance(sample, bool):
            return raw.strip().lower() in ("1", "true", "yes", "on")
        if isinstance(sample, int) and not isinstance(sample, bool):
            return int(raw)
        if isinstance(sample, float):
            return float(raw)
        if isinstance(sample, (list, dict)):
            if isinstance(sample, list) and not raw.strip().startswith("["):
                return [s.strip() for s in raw.split(",") if s.strip()]
            return json.loads(raw)
        return raw
    return raw


def _env_file() -> Path | None:
    for candidate in (Path.cwd() / ".env", PROJECT_ROOT / ".env"):
        if candidate.is_file():
            return candidate
    return None


def _load_dotenv() -> dict[str, str]:
    """Load .env into os.environ (without overriding) and return the file's raw values."""
    path = _env_file()
    if path is None:
        return {}
    from dotenv import dotenv_values, load_dotenv

    load_dotenv(path, override=False)
    return {k: v for k, v in dotenv_values(path).items() if v is not None}


def settings_path() -> Path:
    return data_dir() / "settings.json"


def load_settings(*, use_env: bool = True, use_file: bool = True) -> Settings:
    s = Settings()
    valid = {f.name for f in fields(Settings)}
    if use_file and settings_path().is_file():
        try:
            stored = json.loads(settings_path().read_text(encoding="utf-8"))
            for k, v in stored.items():
                if k in valid and k not in SECRET_FIELDS:
                    setattr(s, k, _coerce(k, v))
        except (OSError, ValueError, TypeError) as exc:
            log.warning("Ignoring unreadable settings file %s: %s", settings_path(), exc)
    if use_env:
        file_vals = _load_dotenv()
        for env_name, attr in LEGACY_ENV_MAP.items():
            if file_vals.get(env_name):
                try:
                    setattr(s, attr, _coerce(attr, file_vals[env_name]))
                except (ValueError, TypeError):
                    pass
        for env_name, attr in ENV_MAP.items():
            val = os.environ.get(env_name)
            if val not in (None, ""):
                try:
                    setattr(s, attr, _coerce(attr, val))
                except (ValueError, TypeError) as exc:
                    log.warning("Ignoring invalid value for %s: %s", env_name, exc)
    # Legacy .env stored language as e.g. "en-US"; Whisper wants "en". Lists like "en-US, hi-IN" become "en,hi".
    if s.language and s.language.strip().lower() != "auto":
        codes: list[str] = []
        for part in s.language.replace(";", ",").split(","):
            code = part.strip().split("-")[0].lower()
            if code and code not in codes:
                codes.append(code)
        s.language = ",".join(codes)
    return s


def save_settings(s: Settings) -> None:
    """Persist non-secret settings to data/settings.json."""
    path = settings_path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(s.public_dict(), indent=2), encoding="utf-8")
    tmp.replace(path)


def apply_updates(s: Settings, updates: dict[str, Any]) -> list[str]:
    """Apply UI updates (whitelisted keys only). Returns the list of changed keys."""
    changed = []
    for k, v in updates.items():
        if k not in UI_EDITABLE:
            raise ValueError(f"Setting '{k}' cannot be changed from the UI")
        new = _coerce(k, v)
        if getattr(s, k) != new:
            setattr(s, k, new)
            changed.append(k)
    return changed
