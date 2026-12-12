"""Voice loop: microphone → STT → assistant, with three activation modes.

* push_to_talk: one utterance per activation (mic button, hotkey, CLI Enter).
* conversation: after each reply PIPO listens again, until silence, "goodbye" or deactivation.
* wake_word: opt-in hands-free mode. Listens continuously **locally** (Whisper) and only acts on utterances
  that start with a wake phrase ("hey pipo …"). The UI shows this mode permanently while it's on.

Half-duplex: the mic is never open while PIPO is speaking, so it cannot hear itself.
"""

from __future__ import annotations

import difflib
import logging
import queue
import re
import threading
import time

from .audio.capture import BrowserMicrophone, EndpointConfig, Microphone, MicError
from .audio.stt import STTError
from .config import Settings
from .engine import Assistant
from .events import EventBus, State

log = logging.getLogger(__name__)


def strip_wake_phrase(text: str, phrases: list[str]) -> tuple[bool, str]:
    """Return (matched, remainder) if the transcript starts with a wake phrase (fuzzy)."""
    words = re.sub(r"[^\w\s']", " ", text.lower()).split()
    for phrase in sorted(phrases, key=lambda p: -len(p.split())):
        n = len(phrase.split())
        head = " ".join(words[:n])
        if head and difflib.SequenceMatcher(None, head, phrase.lower()).ratio() >= 0.75:
            # map back to the original text: drop the first n words
            orig_words = text.split()
            return True, " ".join(orig_words[n:]).lstrip(",.!? ")
    return False, text


class VoiceLoop:
    def __init__(self, assistant: Assistant, settings: Settings, bus: EventBus, stt) -> None:
        self.assistant = assistant
        self.settings = settings
        self.bus = bus
        self.stt = stt
        self.mic = Microphone(settings.input_device, self._endpoint_cfg(),
                              on_level=lambda lvl: bus.emit("level", value=round(lvl, 3)),
                              output_device=settings.output_device)
        self.browser_mic = BrowserMicrophone(
            self._endpoint_cfg(), on_level=lambda lvl: bus.emit("level", value=round(lvl, 3)),
            on_capture=lambda active, prefer, page: bus.emit("mic_capture", active=active, prefer=prefer, page=page))
        self._cmds: queue.Queue[str] = queue.Queue()
        self._active = False
        self._wake_enabled = False
        self._stop_flag = threading.Event()
        self.last_metrics: dict[str, float] = {}
        bus.subscribe(self._on_event)
        self._thread = threading.Thread(target=self._run, name="pipo-voice", daemon=True)
        self._thread.start()

    def _endpoint_cfg(self, **over) -> EndpointConfig:
        s = self.settings
        cfg = EndpointConfig(aggressiveness=s.vad_aggressiveness, silence_ms=s.silence_ms,
                             min_speech_ms=s.min_speech_ms, max_utterance_s=s.max_utterance_s,
                             listen_timeout_s=s.listen_timeout_s, min_level=s.vad_min_level)
        for k, v in over.items():
            setattr(cfg, k, v)
        return cfg

    def reconfigure(self, settings: Settings, stt=None) -> None:
        self.settings = settings
        self.mic.device = settings.input_device
        self.mic.output_device = settings.output_device
        self.mic.cfg = self._endpoint_cfg()
        self.browser_mic.cfg = self._endpoint_cfg()
        if stt is not None:
            self.stt = stt

    # ----------------------------------------------------------- public API
    @property
    def active(self) -> bool:
        return self._active or self._wake_enabled

    def activate(self) -> None:
        """Start listening (button press / hotkey)."""
        if self._wake_enabled:
            self._active = True  # makes the wake loop yield to this explicit activation
            self._abort_mics()
        self._cmds.put("activate")

    def deactivate(self) -> None:
        """Stop listening now and leave conversation/wake mode."""
        self._active = False
        self._wake_enabled = False
        self._abort_mics()
        self._cmds.put("deactivate")

    def finish_utterance(self) -> None:
        """User clicked the mic again while talking: end the utterance now and transcribe it."""
        self.mic.finish()
        self.browser_mic.finish()

    def set_wake_mode(self, enabled: bool) -> None:
        if enabled and self.settings.stt_engine != "whisper":
            self.bus.emit("error", message="Wake-word mode needs local Whisper STT, so speech isn't streamed to the cloud.",
                          source="voice")
            return
        self._wake_enabled = enabled
        self.bus.emit("wake_mode", enabled=enabled)
        if enabled:
            self._cmds.put("wake")
        else:
            self._abort_mics()

    def shutdown(self) -> None:
        self._stop_flag.set()
        self.deactivate()

    # -------------------------------------------------------------- internals
    def _abort_mics(self) -> None:
        self.mic.abort()
        self.browser_mic.abort()

    def _pick_mic(self):
        """Browser capture when a PIPO page can do it (mic_source auto/browser), else the system microphone."""
        source = getattr(self.settings, "mic_source", "auto")
        if source != "system" and self.browser_mic.available:
            self.browser_mic.prefer = self._preferred_mic_name()
            return self.browser_mic
        if source == "browser":
            log.info("mic_source=browser but no PIPO page is open; using the system microphone")
        return self.mic

    def _preferred_mic_name(self) -> str:
        """Name of the mic the system path would pick (e.g. the earbuds' headset mic), so the page can match it."""
        try:
            import sounddevice as sd

            from .audio.player import pick_input_device

            idx = pick_input_device(self.settings.input_device, self.settings.output_device)
            return "" if idx is None else str(sd.query_devices(idx)["name"])
        except Exception:
            return ""

    def _on_event(self, ev) -> None:
        if ev.type == "exit_conversation":
            self._active = False

    def _run(self) -> None:
        while not self._stop_flag.is_set():
            cmd = self._cmds.get()
            if cmd == "activate":
                self._active = True
                mode = self.settings.activation
                try:
                    if mode == "conversation":
                        self._conversation()
                    else:
                        self._one_turn(announce_miss=True)
                finally:
                    self._active = False
                    if not self._wake_enabled and self.assistant.state in (State.LISTENING, State.TRANSCRIBING):
                        self.assistant.set_state(State.IDLE)
                if self._wake_enabled:
                    self._cmds.put("wake")
            elif cmd == "wake":
                self._wake_loop()

    def _listen(self, **cfg_over):
        self.assistant.wait_until_quiet(timeout=120)
        self.assistant.set_state(State.LISTENING, mode=self.settings.activation if not cfg_over.get("wake") else "wake")
        cfg_over.pop("wake", None)
        t0 = time.perf_counter()
        audio = self._pick_mic().listen(self._endpoint_cfg(**cfg_over) if cfg_over else None)
        self.last_metrics["listen_s"] = round(time.perf_counter() - t0, 3)
        return audio

    def _transcribe(self, audio) -> str:
        self.assistant.set_state(State.TRANSCRIBING)
        from .audio.stt import build_prompt

        prompt = build_prompt(self.settings)  # biases Whisper towards names it should expect
        tr = self.stt.transcribe(audio, initial_prompt=prompt)
        self.last_metrics.update(stt_s=round(tr.seconds, 3), audio_s=round(tr.audio_seconds, 2))
        self.bus.emit("transcript", text=tr.text, stt_s=round(tr.seconds, 3), audio_s=round(tr.audio_seconds, 2))
        return tr.text

    def _one_turn(self, announce_miss: bool) -> str:
        """Listen → transcribe → handle. Returns 'ok', 'timeout', 'empty', 'aborted' or 'error'."""
        try:
            audio = self._listen()
            if audio is None:
                if self._active:
                    self.assistant.set_state(State.IDLE)
                    if announce_miss:
                        self.bus.emit("info", message="I didn't hear anything.")
                    return "timeout"
                return "aborted"
            text = self._transcribe(audio)
        except MicError as exc:
            self._fail(str(exc))
            return "error"
        except STTError as exc:
            self._fail(str(exc))
            return "error"
        if not text:
            self.assistant.set_state(State.IDLE)
            if announce_miss:
                self.bus.emit("info", message="Sorry, I didn't catch that.")
                self.assistant._say("Sorry, I didn't catch that.")
            return "empty"
        self.assistant.handle_text(text, source="voice")
        return "ok"

    def _conversation(self) -> None:
        misses = 0
        while self._active and not self._stop_flag.is_set():
            outcome = self._one_turn(announce_miss=False)
            if outcome in ("aborted", "error"):
                return
            misses = misses + 1 if outcome in ("timeout", "empty") else 0
            if misses >= 2:
                self.bus.emit("info", message="Conversation mode paused (no speech).")
                return
            self.assistant.wait_until_quiet(timeout=300)

    def _wake_loop(self) -> None:
        self.bus.emit("info", message="Wake-word mode on: listening locally for “hey PIPO”.")
        while self._wake_enabled and not self._stop_flag.is_set() and not self._active:
            try:
                audio = self._listen(listen_timeout_s=30.0, max_utterance_s=15.0, wake=True)
                if audio is None:
                    continue
                text = self._transcribe(audio)
            except (MicError, STTError) as exc:
                self._fail(str(exc))
                self._wake_enabled = False
                self.bus.emit("wake_mode", enabled=False)
                return
            matched, rest = strip_wake_phrase(text, self.settings.wake_phrases)
            if not matched:
                self.assistant.set_state(State.LISTENING, mode="wake")
                continue  # not addressed to PIPO: discarded, never sent anywhere
            self.bus.emit("wake", text=text)
            if rest and len(rest) > 1:
                self.assistant.handle_text(rest, source="voice")
            else:
                self.assistant._say("Yes?")
                self._active = True
                self._one_turn(announce_miss=True)
                self._active = False
            self.assistant.wait_until_quiet(timeout=300)

    def _fail(self, message: str) -> None:
        log.warning("voice error: %s", message)
        self.assistant.set_state(State.ERROR, message=message)
        self.bus.emit("error", message=message, source="voice")
        self._active = False
