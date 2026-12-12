"""Microphone capture with voice-activity endpointing.

Audio is 16 kHz mono int16, processed in 30 ms frames. Speech detection combines webrtcvad with an
adaptive energy gate (the noise floor is learned while waiting for speech), which keeps steady background
noise such as fans from triggering. Audio stays in memory only; nothing is written to disk.
"""

from __future__ import annotations

import collections
import logging
import queue
import threading
import time
from dataclasses import dataclass
from typing import Callable

import numpy as np

from .player import AudioDeviceError, pick_input_device

log = logging.getLogger(__name__)

SR = 16000
FRAME_MS = 30
FRAME = SR * FRAME_MS // 1000  # 480 samples


class MicError(AudioDeviceError):
    pass


@dataclass
class EndpointConfig:
    aggressiveness: int = 2
    silence_ms: int = 1300
    min_speech_ms: int = 250
    max_utterance_s: float = 30.0
    listen_timeout_s: float = 8.0
    preroll_ms: int = 300
    energy_ratio: float = 2.5  # frame RMS must exceed noise floor x ratio to count as speech
    min_level: float = 40.0  # absolute RMS floor (int16 units); low so quiet laptop mic arrays still trigger


class Endpointer:
    """Frame-by-frame utterance detector. Feed int16 frames; read .done / .audio()."""

    def __init__(self, cfg: EndpointConfig) -> None:
        import webrtcvad

        self.cfg = cfg
        self.vad = webrtcvad.Vad(max(0, min(3, cfg.aggressiveness)))
        self.preroll: collections.deque[np.ndarray] = collections.deque(maxlen=max(1, cfg.preroll_ms // FRAME_MS))
        self.window: collections.deque[bool] = collections.deque(maxlen=max(3, 300 // FRAME_MS))
        self.frames: list[np.ndarray] = []
        self.noise_floor = 0.0
        self.noise_n = 0
        self.started = False
        self.done = False
        self.timed_out = False
        self.silence_run = 0
        self.speech_frames = 0
        self.elapsed_frames = 0
        self.last_rms = 0.0

    def _is_speech(self, frame: np.ndarray) -> bool:
        rms = float(np.sqrt(np.mean(frame.astype(np.float32) ** 2)))
        self.last_rms = rms
        try:
            vad = self.vad.is_speech(frame.tobytes(), SR)
        except Exception:
            vad = False
        floor = self.noise_floor if self.noise_n >= 5 else 0.0
        loud = rms > max(self.cfg.min_level, floor * self.cfg.energy_ratio)
        if not self.started and not (vad and loud):
            # Learn the background level while waiting (exponential average).
            self.noise_n += 1
            alpha = 0.05 if self.noise_n > 20 else 1.0 / self.noise_n
            self.noise_floor = (1 - alpha) * self.noise_floor + alpha * rms
        return vad and loud

    def feed(self, frame: np.ndarray) -> None:
        if self.done:
            return
        self.elapsed_frames += 1
        speech = self._is_speech(frame)
        if not self.started:
            self.preroll.append(frame)
            self.window.append(speech)
            need = max(1, self.cfg.min_speech_ms // FRAME_MS)
            if sum(self.window) >= min(need, self.window.maxlen or need):
                self.started = True
                self.frames.extend(self.preroll)
                self.speech_frames = sum(self.window)
                self.silence_run = 0
            elif self.elapsed_frames * FRAME_MS / 1000 >= self.cfg.listen_timeout_s:
                self.done = True
                self.timed_out = True
            return
        self.frames.append(frame)
        if speech:
            self.speech_frames += 1
            self.silence_run = 0
        else:
            self.silence_run += 1
        if self.silence_run * FRAME_MS >= self.cfg.silence_ms:
            self.done = True
        elif len(self.frames) * FRAME_MS / 1000 >= self.cfg.max_utterance_s:
            self.done = True

    def level_report(self) -> str:
        """Loudness of the captured speech before any boost, for the log (no audio content)."""
        if not self.frames:
            return "no speech"
        pcm = np.concatenate(self.frames).astype(np.float32)
        peak = float(np.abs(pcm).max())
        rms = float(np.sqrt(np.mean(pcm ** 2)))
        return (f"{len(pcm) / SR:.1f}s, peak {peak:.0f}/32767, rms {rms:.0f}, "
                f"background {self.noise_floor:.0f}")

    def audio(self) -> np.ndarray | None:
        if not self.started or not self.frames:
            return None
        # Trim most of the trailing silence (keep 150 ms).
        keep = len(self.frames) - max(0, self.silence_run - 150 // FRAME_MS)
        pcm = np.concatenate(self.frames[:keep])
        return normalise_gain(pcm.astype(np.float32) / 32768.0)


def normalise_gain(audio: np.ndarray, target_peak: float = 0.6, max_gain: float = 30.0) -> np.ndarray:
    """Boost quiet recordings (e.g. low-gain mic arrays) so Whisper sees a healthy level. Never attenuates."""
    peak = float(np.abs(audio).max()) if audio.size else 0.0
    if peak <= 0 or peak >= target_peak:
        return audio
    return audio * min(max_gain, target_peak / peak)


def frames_from_array(audio_f32: np.ndarray) -> list[np.ndarray]:
    """Split float32 16 kHz audio into int16 30 ms frames (testing helper)."""
    pcm = (np.clip(audio_f32, -1, 1) * 32767).astype(np.int16)
    n = len(pcm) // FRAME
    return [pcm[i * FRAME:(i + 1) * FRAME] for i in range(n)]


def _resample(x: np.ndarray, src: int, dst: int) -> np.ndarray:
    if src == dst or x.size == 0:
        return x
    n = int(round(len(x) * dst / src))
    return np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(x.dtype)


class Microphone:
    """Opens the input device for one utterance at a time (the mic is closed between turns)."""

    def __init__(self, device: int | str | None, cfg: EndpointConfig,
                 on_level: Callable[[float], None] | None = None,
                 output_device: int | str | None = None) -> None:
        self.device = device
        self.output_device = output_device  # used to pair a headset's mic when no mic is configured
        self.cfg = cfg
        self.on_level = on_level
        self._abort = threading.Event()
        self._finish = threading.Event()

    def abort(self) -> None:
        """Cancel listening; discard audio."""
        self._abort.set()

    def finish(self) -> None:
        """End the utterance now (manual stop) and keep what was captured."""
        self._finish.set()

    def listen(self, cfg: EndpointConfig | None = None) -> np.ndarray | None:
        """Block until one utterance is captured. Returns float32 16 kHz audio, or None (timeout/abort)."""
        import sounddevice as sd

        self._abort.clear()
        self._finish.clear()
        ep = Endpointer(cfg or self.cfg)
        q: queue.Queue[np.ndarray] = queue.Queue()

        def callback(indata, frames, time_info, status):  # runs on the PortAudio thread
            if status:
                log.debug("input status: %s", status)
            q.put(indata[:, 0].copy())

        try:
            dev = pick_input_device(self.device, self.output_device)
            if dev is not None:
                log.debug("Microphone: %s", sd.query_devices(dev)["name"])
            if dev is None and sd.default.device[0] in (-1, None):
                raise MicError("No microphone found. Plug one in or choose a device in settings.")
            try:
                stream = sd.InputStream(samplerate=SR, channels=1, dtype="int16", blocksize=FRAME, device=dev,
                                        callback=callback)
                native = SR
            except sd.PortAudioError:
                native = int(sd.query_devices(dev, "input")["default_samplerate"])
                stream = sd.InputStream(samplerate=native, channels=1, dtype="int16",
                                        blocksize=int(native * FRAME_MS / 1000), device=dev, callback=callback)
        except sd.PortAudioError as exc:
            raise MicError(f"Cannot open microphone: {exc}") from exc
        except MicError:
            raise
        except (ValueError, AudioDeviceError) as exc:
            raise MicError(str(exc)) from exc
        carry = np.zeros(0, dtype=np.int16)
        last_level = 0.0
        with stream:
            while not ep.done:
                if self._abort.is_set():
                    return None
                if self._finish.is_set():
                    break
                try:
                    block = q.get(timeout=0.5)
                except queue.Empty:
                    if not stream.active:
                        raise MicError("The microphone stopped delivering audio (disconnected?).")
                    continue
                if native != SR:
                    block = _resample(block.astype(np.float32), native, SR).astype(np.int16)
                carry = np.concatenate([carry, block])
                while len(carry) >= FRAME and not ep.done:
                    ep.feed(carry[:FRAME])
                    carry = carry[FRAME:]
                now = time.monotonic()
                if self.on_level and now - last_level > 0.08:
                    last_level = now
                    self.on_level(min(1.0, ep.last_rms / 6000.0))
        return ep.audio()


class BrowserMicrophone:
    """Microphone audio captured by the web page (getUserMedia) and streamed over the WebSocket.

    The browser opens the mic the way calling apps do and applies its own noise suppression and automatic
    gain, which helps quiet Bluetooth headsets. Recognition stays local: frames are 16 kHz mono int16 and go
    through the same Endpointer and Whisper as the system microphone. Nothing is stored.

    Same interface as Microphone (listen / abort / finish). `on_capture(active, prefer)` asks pages to start
    or stop capturing; pages answer with push() frames, or fail() if the user blocked the mic.
    """

    START_TIMEOUT_S = 5.0  # first audio must arrive within this long (permission prompt, device start-up)

    def __init__(self, cfg: EndpointConfig, on_level: Callable[[float], None] | None = None,
                 on_capture: Callable[[bool, str, str | None], None] | None = None) -> None:
        self.cfg = cfg
        self.on_level = on_level
        self.on_capture = on_capture
        self.prefer = ""  # mic name the page should pick (e.g. the paired headset), if it can see it
        self.pages: list[str] = []  # ids of open pages that can capture, oldest first
        self.owner: str | None = None  # the one page that captures (last to press Talk, else newest)
        self.label = ""  # name of the mic the owner page actually opened
        self._q: queue.Queue[np.ndarray] = queue.Queue(maxsize=500)
        self._listening = threading.Event()
        self._abort = threading.Event()
        self._finish = threading.Event()
        self._error: str | None = None
        self._carry = np.zeros(0, dtype=np.int16)

    @property
    def clients(self) -> int:
        return len(self.pages)

    @clients.setter
    def clients(self, n: int) -> None:  # convenience for tests
        self.pages = [f"page{i}" for i in range(n)]
        self.owner = self.pages[-1] if self.pages else None

    @property
    def available(self) -> bool:
        return bool(self.pages)

    # ---- page side
    def add_page(self, page_id: str) -> None:
        if page_id not in self.pages:
            self.pages.append(page_id)
        self.owner = page_id

    def remove_page(self, page_id: str) -> None:
        if page_id in self.pages:
            self.pages.remove(page_id)
        if self.owner == page_id:
            self.owner = self.pages[-1] if self.pages else None
            if self._listening.is_set():
                self.fail("The PIPO page that was capturing the microphone was closed.")

    def claim(self, page_id: str) -> None:
        """The page where the user pressed Talk becomes the microphone."""
        if page_id in self.pages:
            self.owner = page_id

    def set_label(self, label: str, page_id: str | None = None) -> None:
        if page_id is None or page_id == self.owner:
            self.label = label

    def push(self, data: bytes, page_id: str | None = None) -> None:
        if not self._listening.is_set() or len(data) < 2:
            return
        if page_id is not None and page_id != self.owner:
            return
        try:
            self._q.put_nowait(np.frombuffer(data[: len(data) - len(data) % 2], dtype="<i2").copy())
        except queue.Full:
            pass

    def fail(self, message: str, page_id: str | None = None) -> None:
        if page_id is not None and page_id != self.owner:
            return
        if self._listening.is_set():
            self._error = message or "The browser could not open the microphone."
            self._abort.set()

    # ---- assistant side
    def abort(self) -> None:
        self._abort.set()

    def finish(self) -> None:
        self._finish.set()

    def listen(self, cfg: EndpointConfig | None = None) -> np.ndarray | None:
        if not self.available:
            raise MicError("No PIPO page is open to capture the microphone.")
        self._abort.clear()
        self._finish.clear()
        self._error = None
        while not self._q.empty():
            self._q.get_nowait()
        ep = Endpointer(cfg or self.cfg)
        carry = np.zeros(0, dtype=np.int16)
        self._listening.set()
        if self.on_capture:
            self.on_capture(True, self.prefer, self.owner)
        started = time.monotonic()
        got_audio = False
        last_level = last_block = 0.0
        try:
            while not ep.done:
                if self._abort.is_set():
                    if self._error:
                        raise MicError(self._error)
                    return None
                if self._finish.is_set():
                    break
                try:
                    block = self._q.get(timeout=0.25)
                except queue.Empty:
                    if not got_audio and time.monotonic() - started > self.START_TIMEOUT_S:
                        raise MicError("The browser didn't send microphone audio. Allow microphone access "
                                       "for this page (the icon in the address bar), or switch Settings › "
                                       "Microphone source to 'system'.")
                    if got_audio and time.monotonic() - last_block > 3.0:
                        raise MicError("The browser stopped sending microphone audio (page closed?).")
                    continue
                got_audio = True
                last_block = time.monotonic()
                carry = np.concatenate([carry, block])
                while len(carry) >= FRAME and not ep.done:
                    ep.feed(carry[:FRAME])
                    carry = carry[FRAME:]
                now = time.monotonic()
                if now - last_level > 0.08:
                    last_level = now
                    if self.on_level:
                        self.on_level(min(1.0, ep.last_rms / 6000.0))
        finally:
            self._listening.clear()
            if self.on_capture:
                self.on_capture(False, "", None)
        log.info("Browser mic (%s): %s", self.label or "unknown device", ep.level_report())
        return ep.audio()
