"""Speech-to-text engines.

* ``WhisperSTT``: faster-whisper (CTranslate2), local and offline. The default.
* ``GroqSTT``: Groq's OpenAI-compatible Whisper endpoint (cloud; the audio is sent to Groq).
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass

import httpx
import numpy as np

from .tts import wav_bytes

log = logging.getLogger(__name__)

# Phrases Whisper commonly hallucinates on silence/noise.
HALLUCINATIONS = {"thank you.", "thanks for watching!", "thank you for watching.", "you", "bye.", ".", "",
                  "thanks for watching.", "subscribe.", "please subscribe.", "so", "uh", "um"}


class STTError(RuntimeError):
    pass


@dataclass
class Transcript:
    text: str
    language: str | None
    seconds: float  # processing time
    audio_seconds: float


class WhisperSTT:
    name = "whisper"

    def __init__(self, model: str = "base", device: str = "auto", compute_type: str = "int8",
                 language: str = "en", beam_size: int = 5) -> None:
        self.model_name = model
        self.device = _auto_device() if device == "auto" else device
        # GPUs run int8 weights with float16 maths; CPUs stay pure int8.
        self.compute_type = "int8_float16" if self.device == "cuda" and compute_type == "int8" else compute_type
        self.beam_size = max(1, int(beam_size))
        if model == "auto":
            # Measured on a real Bluetooth-headset recording: small on a GTX 1650 was accurate in 0.7 s;
            # on CPU small takes ~2.5 s, so CPUs get base (0.8 s).
            self.model_name = "small" if self.device == "cuda" else "base"
        self.languages = parse_languages(language)
        # One language: force it. Several: detect, but only choose among those. None: Whisper's own detection.
        self.language = self.languages[0] if len(self.languages) == 1 else None
        self._model = None
        self._lock = threading.Lock()

    def load(self) -> float:
        with self._lock:
            if self._model is None:
                from faster_whisper import WhisperModel

                t0 = time.perf_counter()
                try:
                    self._model = WhisperModel(self.model_name, device=self.device, compute_type=self.compute_type)
                    if self.device == "cuda":
                        # cuBLAS/cuDNN load lazily: run a tiny decode now so a missing library fails here, not mid-turn.
                        list(self._model.transcribe(np.zeros(16000, dtype=np.float32), language="en", beam_size=1)[0])
                except Exception as exc:
                    if self.device != "cpu":
                        log.warning("Whisper on %s failed (%s); falling back to CPU", self.device, exc)
                        self.device, self.compute_type = "cpu", "int8"
                        self._model = WhisperModel(self.model_name, device="cpu", compute_type="int8")
                    else:
                        raise STTError(f"Could not load Whisper model '{self.model_name}': {exc}") from exc
                log.info("Whisper '%s' on %s (%s)", self.model_name, self.device, self.compute_type)
                return time.perf_counter() - t0
        return 0.0

    def transcribe(self, audio: np.ndarray, initial_prompt: str | None = None) -> Transcript:
        if audio is None or audio.size < 16000 * 0.2:
            return Transcript("", None, 0.0, 0.0 if audio is None else audio.size / 16000)
        self.load()
        t0 = time.perf_counter()
        with self._lock:
            language = self.language
            if len(self.languages) > 1:
                language = self._pick_language(audio)
            if language and language != "en":
                # The hints are English words; in a Hindi decode Whisper tends to echo them back instead of listening.
                initial_prompt = None
            segments, info = self._model.transcribe(  # type: ignore[union-attr]
                audio, language=language, beam_size=self.beam_size, vad_filter=False,
                condition_on_previous_text=False, initial_prompt=initial_prompt,
            )
            parts = [s.text for s in segments if not (s.no_speech_prob > 0.6 and s.avg_logprob < -1.0)]
        text = " ".join(p.strip() for p in parts).strip()
        if text.lower() in HALLUCINATIONS or (initial_prompt and text.strip(" .") == initial_prompt.strip(" .")):
            text = ""
        return Transcript(text, getattr(info, "language", None), time.perf_counter() - t0, audio.size / 16000)

    # Another language must be this many times likelier than the first listed one to win. Measured on Indian-accented
    # English over a headset-quality channel: English scored up to 3.7x "more Hindi", while real Hindi scored 150x+.
    SWITCH_RATIO = 10.0

    def _pick_language(self, audio: np.ndarray) -> str:
        """Choose among the allowed languages only (e.g. Hindi vs English), favouring the first listed."""
        _, _, probs = self._model.detect_language(audio)  # type: ignore[union-attr]
        return choose_language(self.languages, dict(probs), self.SWITCH_RATIO)


def choose_language(allowed: list[str], scores: dict[str, float], switch_ratio: float = 10.0) -> str:
    primary = allowed[0]
    best = max(allowed, key=lambda code: scores.get(code, 0.0))
    if best != primary and scores.get(best, 0.0) >= switch_ratio * max(scores.get(primary, 0.0), 1e-9):
        return best
    return primary


def parse_languages(value: str | None) -> list[str]:
    """'en' → ['en']; 'en,hi' → ['en', 'hi']; '' or 'auto' → [] (any language)."""
    if not value or value.strip().lower() == "auto":
        return []
    out: list[str] = []
    for part in value.replace(";", ",").split(","):
        code = part.strip().split("-")[0].lower()
        if code and code not in out:
            out.append(code)
    return out


class GroqSTT:
    name = "groq"

    def __init__(self, api_key: str, model: str = "whisper-large-v3-turbo", language: str = "en",
                 base_url: str = "https://api.groq.com/openai/v1") -> None:
        if not api_key:
            raise STTError("Groq STT selected but GROQ_API_KEY is not set")
        self.model = model
        langs = parse_languages(language)
        self.language = langs[0] if len(langs) == 1 else None  # Groq can't restrict detection to a set
        self.base_url = base_url.rstrip("/")
        self._client = httpx.Client(headers={"Authorization": f"Bearer {api_key}"}, timeout=30.0)

    def load(self) -> float:
        return 0.0

    def transcribe(self, audio: np.ndarray, initial_prompt: str | None = None) -> Transcript:
        if audio is None or audio.size < 16000 * 0.2:
            return Transcript("", None, 0.0, 0.0)
        t0 = time.perf_counter()
        data = {"model": self.model, "response_format": "json", "temperature": "0"}
        if self.language:
            data["language"] = self.language
        if initial_prompt:
            data["prompt"] = initial_prompt
        try:
            r = self._client.post(f"{self.base_url}/audio/transcriptions", data=data,
                                  files={"file": ("speech.wav", wav_bytes(audio, 16000), "audio/wav")})
        except httpx.HTTPError as exc:
            raise STTError(f"Groq transcription failed: {exc.__class__.__name__}") from exc
        if r.status_code >= 400:
            raise STTError(f"Groq transcription HTTP {r.status_code}: {r.text[:200]}")
        text = (r.json().get("text") or "").strip()
        if text.lower() in HALLUCINATIONS:
            text = ""
        return Transcript(text, self.language, time.perf_counter() - t0, audio.size / 16000)


def _auto_device() -> str:
    """'cuda' when an NVIDIA GPU and the CUDA libraries are usable, else 'cpu'."""
    try:
        import ctranslate2

        if ctranslate2.get_cuda_device_count() > 0:
            _add_nvidia_dll_dirs()
            return "cuda"
    except Exception:
        pass
    return "cpu"


def _add_nvidia_dll_dirs() -> None:
    """pip's nvidia-cublas/cudnn wheels put DLLs in site-packages/nvidia/*/bin; Windows must be told where."""
    import os
    import sys
    from pathlib import Path

    if sys.platform != "win32":
        return
    for base in sys.path:
        root = Path(base) / "nvidia"
        if root.is_dir():
            for bin_dir in root.glob("*/bin"):
                try:
                    os.add_dll_directory(str(bin_dir))
                except OSError:
                    pass
                os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")


def build_prompt(settings) -> str:
    """Words Whisper should expect: the assistant's name, the user's city and any custom vocabulary.

    This steers recognition of names it would otherwise mishear (e.g. "Jammu" → "Jamun").
    """
    words = [settings.assistant_name]
    if getattr(settings, "default_city", ""):
        words.append(settings.default_city)
    words += [w.strip() for w in str(getattr(settings, "stt_hints", "")).split(",") if w.strip()]
    return ", ".join(dict.fromkeys(words)) + "."


def create_stt(settings) -> WhisperSTT | GroqSTT:
    if settings.stt_engine == "groq":
        return GroqSTT(settings.groq_api_key or settings.llm_api_key, language=settings.language)
    return WhisperSTT(settings.whisper_model, settings.whisper_device, settings.whisper_compute_type, settings.language,
                      beam_size=getattr(settings, "stt_beam_size", 5))
