"""Wires settings, memory, tools, LLM, speech and voice loop into one runtime object."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from .config import Settings, data_dir, load_settings, save_settings
from .engine import Assistant
from .events import EventBus
from .llm import OpenAICompatProvider, create_llm
from .memory import MemoryStore
from .tools import build_registry

log = logging.getLogger(__name__)


@dataclass
class Runtime:
    settings: Settings
    bus: EventBus
    memory: MemoryStore
    assistant: Assistant
    llm: OpenAICompatProvider | None
    speaker: object | None = None
    stt: object | None = None
    voice: object | None = None
    warnings: list[str] = field(default_factory=list)

    def llm_label(self) -> str:
        return f"{self.llm.name} · {self.llm.model}" if self.llm else "none (commands + web fallback only)"

    def apply_settings(self, changed: list[str]) -> None:
        """Rebuild the components affected by a settings change."""
        s = self.settings
        save_settings(s)
        if {"llm_provider", "llm_model", "llm_base_url", "llm_temperature"} & set(changed):
            if self.llm:
                self.llm.close()
            self.llm = create_llm(s)
            self.assistant.llm = self.llm
        if {"tts_engine", "tts_voice", "tts_voice_hi", "tts_rate", "output_device"} & set(changed) and self.speaker is not None:
            from .audio.tts import create_tts

            self.speaker.engine = create_tts(s.tts_engine, s.tts_voice, s.tts_rate, s.tts_voice_hi)
            self.speaker.player.device = s.output_device
        if {"stt_engine", "whisper_model", "language", "stt_beam_size", "whisper_device"} & set(changed) and self.voice is not None:
            from .audio.stt import create_stt

            try:
                self.stt = create_stt(s)
                self.voice.reconfigure(s, self.stt)
            except Exception as exc:
                self.bus.emit("error", message=str(exc), source="stt")
        elif self.voice is not None:
            self.voice.reconfigure(s)
        self.memory.save_history = s.save_history
        self.bus.emit("settings", settings=s.public_dict(), llm=self.llm_label())

    def shutdown(self) -> None:
        if self.voice is not None:
            self.voice.shutdown()
        self.assistant.shutdown()
        if self.llm:
            self.llm.close()
        self.memory.close()


def build_runtime(settings: Settings | None = None, *, audio: bool = True, voice: bool = True,
                  db_path: str | None = None) -> Runtime:
    s = settings or load_settings()
    bus = EventBus()
    memory = MemoryStore(db_path or (data_dir() / "pipo.sqlite3"), save_history=s.save_history)
    registry = build_registry(s)
    llm = create_llm(s)
    warnings: list[str] = []
    if llm is None:
        warnings.append("No language model configured: general questions fall back to web search. "
                        "Set GEMINI_API_KEY in .env or install Ollama.")
    speaker = None
    if audio:
        from .audio.player import AudioPlayer
        from .audio.tts import SapiTTS, Speaker, create_tts

        engine = create_tts(s.tts_engine, s.tts_voice, s.tts_rate, s.tts_voice_hi)
        fallback = SapiTTS() if s.tts_engine == "edge" else None
        speaker = Speaker(engine, AudioPlayer(s.output_device), fallback=fallback)
    assistant = Assistant(s, bus, memory, registry, llm, speaker)
    rt = Runtime(s, bus, memory, assistant, llm, speaker, warnings=warnings)
    if voice:
        from .audio.stt import create_stt
        from .voice import VoiceLoop

        try:
            rt.stt = create_stt(s)
            rt.voice = VoiceLoop(assistant, s, bus, rt.stt)
        except Exception as exc:
            warnings.append(f"Voice input unavailable: {exc}")
            log.warning("voice input unavailable: %s", exc)
    return rt
