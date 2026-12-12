"""Text-to-speech engines and the streaming Speaker.

* ``EdgeTTS``: Microsoft Edge neural voices (online, free, natural). The response text is sent to Microsoft.
* ``SapiTTS``: Windows built-in SAPI voices via pyttsx3 (offline fallback).

``Speaker`` synthesises the next sentence while the current one plays, and can be interrupted instantly.
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import queue
import tempfile
import threading
import wave
from typing import Callable, Protocol

import numpy as np

from .player import AudioDeviceError, AudioPlayer

log = logging.getLogger(__name__)


class TTSError(RuntimeError):
    pass


class TTSEngine(Protocol):
    name: str

    def synthesize(self, text: str) -> tuple[np.ndarray, int]: ...


class EdgeTTS:
    name = "edge"

    def __init__(self, voice: str = "en-US-AriaNeural", rate: str = "+5%",
                 voice_hi: str = "hi-IN-SwaraNeural") -> None:
        self.voice = voice
        self.rate = rate
        self.voice_hi = voice_hi

    def voice_for(self, text: str) -> str:
        """An English voice mangles Devanagari, so Hindi sentences get the Hindi voice."""
        return self.voice_hi if self.voice_hi and is_hindi(text) else self.voice

    def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        import edge_tts
        import miniaudio

        async def _collect() -> bytes:
            buf = bytearray()
            comm = edge_tts.Communicate(text, self.voice_for(text), rate=self.rate)
            async for chunk in comm.stream():
                if chunk["type"] == "audio":
                    buf.extend(chunk["data"])
            return bytes(buf)

        try:
            mp3 = asyncio.run(asyncio.wait_for(_collect(), timeout=20))
        except Exception as exc:
            raise TTSError(f"edge-tts failed: {exc.__class__.__name__}: {exc}") from exc
        if not mp3:
            raise TTSError("edge-tts returned no audio")
        dec = miniaudio.decode(mp3, output_format=miniaudio.SampleFormat.FLOAT32, nchannels=1, sample_rate=24000)
        return np.frombuffer(dec.samples, dtype=np.float32).copy(), 24000

    @staticmethod
    def list_voices() -> list[dict]:
        import edge_tts

        return asyncio.run(edge_tts.list_voices())


class SapiTTS:
    """Windows SAPI via pyttsx3, rendered to a temporary WAV (deleted immediately)."""

    name = "sapi"

    def __init__(self, voice: str | None = None, rate: int = 185) -> None:
        self.voice = voice
        self.rate = rate
        self._lock = threading.Lock()

    def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        import pyttsx3

        with self._lock:
            try:
                import pythoncom  # type: ignore

                pythoncom.CoInitialize()
            except ImportError:
                pass
            fd, path = tempfile.mkstemp(suffix=".wav", prefix="pipo_tts_")
            os.close(fd)
            try:
                engine = pyttsx3.init()
                engine.setProperty("rate", self.rate)
                if self.voice:
                    for v in engine.getProperty("voices"):
                        if self.voice.lower() in (v.name or "").lower() or self.voice == v.id:
                            engine.setProperty("voice", v.id)
                            break
                engine.save_to_file(text, path)
                engine.runAndWait()
                engine.stop()
                with wave.open(path, "rb") as w:
                    sr, ch, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
                    raw = w.readframes(w.getnframes())
            except Exception as exc:
                raise TTSError(f"SAPI TTS failed: {exc}") from exc
            finally:
                try:
                    os.remove(path)
                except OSError:
                    pass
        if width != 2:
            raise TTSError(f"unexpected SAPI sample width {width}")
        audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        if ch > 1:
            audio = audio.reshape(-1, ch).mean(axis=1)
        return audio, sr


def is_hindi(text: str) -> bool:
    """True when most letters are Devanagari (so a Hindi word inside an English sentence doesn't switch voice)."""
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return False
    deva = sum(1 for c in letters if "\u0900" <= c <= "\u097f")
    return deva * 2 >= len(letters)


def create_tts(engine: str, voice: str, rate: str, voice_hi: str = "hi-IN-SwaraNeural") -> TTSEngine | None:
    if engine == "none":
        return None
    if engine == "sapi":
        return SapiTTS()
    return EdgeTTS(voice, rate, voice_hi)


class Speaker:
    """Queue sentences; synthesise ahead; play in order; interrupt with :meth:`stop`."""

    def __init__(self, engine: TTSEngine | None, player: AudioPlayer, fallback: TTSEngine | None = None,
                 on_state: Callable[[bool], None] | None = None, on_error: Callable[[str], None] | None = None) -> None:
        self.engine = engine
        self.fallback = fallback
        self.player = player
        self.on_state = on_state or (lambda speaking: None)
        self.on_error = on_error or (lambda msg: None)
        self._gen = 0
        self._pending = 0
        self._cv = threading.Condition()
        self._synth_q: queue.Queue = queue.Queue()
        self._play_q: queue.Queue = queue.Queue()
        self._speaking = False
        self.last_metrics: dict[str, float] = {}
        threading.Thread(target=self._synth_loop, name="pipo-tts-synth", daemon=True).start()
        threading.Thread(target=self._play_loop, name="pipo-tts-play", daemon=True).start()

    @property
    def enabled(self) -> bool:
        return self.engine is not None

    @property
    def speaking(self) -> bool:
        with self._cv:
            return self._pending > 0

    def say(self, text: str) -> None:
        text = text.strip()
        if not text or self.engine is None:
            return
        with self._cv:
            self._pending += 1
            gen = self._gen
        self._synth_q.put((gen, text))

    def stop(self) -> None:
        """Interrupt current speech and drop everything queued."""
        with self._cv:
            self._gen += 1
        self.player.stop()

    def wait_idle(self, timeout: float | None = None) -> bool:
        with self._cv:
            return self._cv.wait_for(lambda: self._pending == 0, timeout=timeout)

    def _done_one(self) -> None:
        with self._cv:
            self._pending = max(0, self._pending - 1)
            idle = self._pending == 0
            if idle:
                self._cv.notify_all()
        if idle:  # also fires when synthesis failed and nothing played, so the UI never sticks on "speaking"
            self._speaking = False
            self.on_state(False)

    def _synth_loop(self) -> None:
        import time

        while True:
            gen, text = self._synth_q.get()
            if gen != self._gen:
                self._done_one()
                continue
            t0 = time.perf_counter()
            try:
                audio, sr = self.engine.synthesize(text)  # type: ignore[union-attr]
            except Exception as exc:
                log.warning("%s", exc)
                if self.fallback is None:
                    self.on_error(f"Speech synthesis failed: {exc}")
                    self._done_one()
                    continue
                try:
                    audio, sr = self.fallback.synthesize(text)
                except Exception as exc2:
                    self.on_error(f"Speech synthesis failed: {exc2}")
                    self._done_one()
                    continue
            self.last_metrics["synth_s"] = time.perf_counter() - t0
            self._play_q.put((gen, audio, sr))

    def _play_loop(self) -> None:
        while True:
            gen, audio, sr = self._play_q.get()
            if gen == self._gen:
                if not self._speaking:
                    self._speaking = True
                    self.on_state(True)
                try:
                    self.player.play(audio, sr)
                except AudioDeviceError as exc:
                    self.on_error(str(exc))
            self._done_one()


def wav_bytes(audio: np.ndarray, sr: int) -> bytes:
    """Encode mono float32 audio as 16-bit PCM WAV bytes (in memory)."""
    pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes()
    bio = io.BytesIO()
    with wave.open(bio, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm)
    return bio.getvalue()
