"""Audio pipeline: endpointing (VAD), Whisper STT accuracy, TTS and the streaming Speaker.

Speech samples are synthesised with edge-tts (real neural voices) and fed through the exact same
frame pipeline the microphone uses. Physical mic/speaker behaviour is covered by `pipo doctor --listen`.
"""

from __future__ import annotations

import asyncio
import re
import threading
import time

import numpy as np
import pytest

from pipo.audio.capture import FRAME, SR, EndpointConfig, Endpointer, frames_from_array
from pipo.audio.player import AudioPlayer
from pipo.audio.tts import EdgeTTS, SapiTTS, Speaker, TTSError

_CACHE: dict[tuple, np.ndarray] = {}


def synth(text: str, voice="en-US-GuyNeural", rate="+0%") -> np.ndarray:
    key = (text, voice, rate)
    if key not in _CACHE:
        import edge_tts
        import miniaudio

        async def go():
            b = bytearray()
            async for c in edge_tts.Communicate(text, voice, rate=rate).stream():
                if c["type"] == "audio":
                    b.extend(c["data"])
            return bytes(b)

        dec = miniaudio.decode(asyncio.run(go()), output_format=miniaudio.SampleFormat.FLOAT32, nchannels=1,
                               sample_rate=SR)
        _CACHE[key] = np.frombuffer(dec.samples, dtype=np.float32).copy()
    return _CACHE[key]


def trim(audio: np.ndarray, thresh: float = 0.01) -> np.ndarray:
    """Remove the leading/trailing silence that TTS clips carry, so inserted gaps are exact."""
    idx = np.flatnonzero(np.abs(audio) > thresh)
    return audio[idx[0]: idx[-1] + 1] if idx.size else audio


def silence(seconds: float) -> np.ndarray:
    return np.zeros(int(SR * seconds), dtype=np.float32)


def noise(seconds: float, level: float, seed=0) -> np.ndarray:
    return (np.random.default_rng(seed).standard_normal(int(SR * seconds)) * level).astype(np.float32)


def endpoint(audio: np.ndarray, **cfg) -> Endpointer:
    ep = Endpointer(EndpointConfig(**cfg))
    for f in frames_from_array(audio):
        ep.feed(f)
        if ep.done:
            break
    return ep


NUMBERS = {"zero": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7",
           "eight": "8", "nine": "9", "ten": "10", "eleven": "11", "twelve": "12", "twenty": "20"}


def words(s: str) -> list[str]:
    """Lower-case words with numerals normalised ("five" == "5"), so WER measures recognition, not formatting."""
    s = re.sub(r"(\d)\s*[x×*]\s*(\d)", r"\1 times \2", s.lower())  # "12x8" == "twelve times eight"
    return [NUMBERS.get(w, w) for w in re.sub(r"[^a-z0-9 ]", " ", s.replace("-", " ")).split()]


def wer(ref: str, hyp: str) -> float:
    r, h = words(ref), words(hyp)
    d = np.zeros((len(r) + 1, len(h) + 1), dtype=int)
    d[:, 0] = range(len(r) + 1)
    d[0, :] = range(len(h) + 1)
    for i in range(1, len(r) + 1):
        for j in range(1, len(h) + 1):
            d[i, j] = min(d[i - 1, j] + 1, d[i, j - 1] + 1, d[i - 1, j - 1] + (r[i - 1] != h[j - 1]))
    return d[len(r), len(h)] / max(1, len(r))


# ----------------------------------------------------------- endpointing (offline)
def test_silence_times_out_without_triggering():
    ep = endpoint(silence(3), listen_timeout_s=2)
    assert ep.done and ep.timed_out and ep.audio() is None


def test_steady_background_noise_does_not_trigger():
    ep = endpoint(noise(4, 0.02), listen_timeout_s=3)
    assert ep.timed_out and ep.audio() is None


def test_normalise_gain():
    from pipo.audio.capture import normalise_gain

    q = np.array([0.0, 0.01, -0.02], dtype=np.float32)
    assert np.abs(normalise_gain(q)).max() == pytest.approx(0.6)
    loud = np.array([0.9, -0.5], dtype=np.float32)
    assert np.array_equal(normalise_gain(loud), loud)
    assert np.abs(normalise_gain(np.array([1e-6], dtype=np.float32))).max() == pytest.approx(3e-5)  # gain capped


def test_empty_input():
    ep = Endpointer(EndpointConfig())
    assert ep.audio() is None


@pytest.mark.network
@pytest.mark.slow
class TestEndpointingWithSpeech:
    def test_detects_start_and_end_of_utterance(self):
        speech = synth("Open notepad and search YouTube for music.")
        ep = endpoint(np.concatenate([silence(1.0), speech, silence(2.0)]), silence_ms=900)
        assert ep.done and not ep.timed_out
        out = ep.audio()
        # captured length ≈ speech length (+ pre-roll, + kept tail), not the surrounding silence
        assert abs(len(out) / SR - len(speech) / SR) < 0.9

    def test_short_pause_does_not_cut_sentence(self):
        a, b = trim(synth("Remind me in ten minutes")), trim(synth("to check the oven."))
        ep = endpoint(np.concatenate([silence(0.5), a, silence(0.6), b, silence(1.5)]), silence_ms=900)
        assert len(ep.audio()) / SR > (len(a) + len(b)) / SR

    def test_long_pause_ends_utterance(self):
        a, b = trim(synth("What time is it?")), trim(synth("And the weather?"))
        ep = endpoint(np.concatenate([silence(0.5), a, silence(1.2), b]), silence_ms=900)
        assert len(ep.audio()) / SR < len(a) / SR + 1.0

    def test_max_utterance_cap(self):
        long = np.concatenate([synth("This is a very long sentence that keeps going and going.")] * 4)
        ep = endpoint(np.concatenate([silence(0.3), long]), max_utterance_s=4)
        assert ep.done and len(ep.audio()) / SR <= 4.2

    def test_quiet_microphone_speech_is_detected_and_boosted(self):
        """Laptop mic arrays can deliver speech peaking around 1-2 % of full scale."""
        speech = trim(synth("What is the weather today?"))
        quiet = speech * (0.015 / np.abs(speech).max())
        ep = endpoint(np.concatenate([noise(0.8, 0.00003), quiet, noise(1.5, 0.00003, 4)]))
        out = ep.audio()
        assert out is not None and not ep.timed_out
        assert np.abs(out).max() > 0.3  # normalised before STT

    def test_speech_over_noise_is_detected(self):
        speech = synth("Turn the volume up please.")
        mix = np.concatenate([noise(1.0, 0.01), speech + noise(len(speech) / SR, 0.01, 1)[: len(speech)],
                              noise(1.5, 0.01, 2)])
        ep = endpoint(mix)
        assert ep.audio() is not None and not ep.timed_out


# ---------------------------------------------------------------- STT accuracy
STT_CASES = [
    ("What is the weather like in Delhi today?", "en-US-GuyNeural", "+0%"),
    ("Set a timer for five minutes.", "en-US-AriaNeural", "+0%"),
    ("Open Spotify and play some relaxing music.", "en-IN-NeerjaNeural", "+0%"),
    ("Who won the last football world cup?", "en-GB-RyanNeural", "+0%"),
    ("Remind me in ten minutes to call my mother.", "en-US-AriaNeural", "+35%"),  # fast speech
    ("Explain how photosynthesis works.", "en-US-GuyNeural", "-30%"),  # slow speech
]


@pytest.fixture(scope="module")
def whisper():
    from pipo.audio.stt import WhisperSTT

    stt = WhisperSTT("base", "cpu", "int8", "en")
    stt.load()
    return stt


@pytest.mark.network
@pytest.mark.slow
@pytest.mark.parametrize("text,voice,rate", STT_CASES)
def test_whisper_accuracy(whisper, text, voice, rate):
    audio = synth(text, voice, rate)
    tr = whisper.transcribe(audio)
    err = wer(text, tr.text)
    print(f"\nREF: {text}\nHYP: {tr.text}\nWER={err:.2f} audio={tr.audio_seconds:.1f}s stt={tr.seconds:.2f}s")
    assert err <= 0.25
    assert tr.seconds < tr.audio_seconds  # faster than real time on CPU


@pytest.mark.network
@pytest.mark.slow
def test_whisper_with_background_noise(whisper):
    text = "Search the web for the latest space news."
    speech = synth(text)
    noisy = speech + noise(len(speech) / SR, 0.03, 7)[: len(speech)]  # ~15 dB SNR white noise
    tr = whisper.transcribe(noisy)
    print(f"\nnoisy HYP: {tr.text}")
    assert wer(text, tr.text) <= 0.35


def test_whisper_empty_and_silence(whisper):
    assert whisper.transcribe(np.zeros(100, dtype=np.float32)).text == ""
    assert whisper.transcribe(silence(2.0)).text == ""


@pytest.mark.network
@pytest.mark.slow
def test_full_capture_path_into_whisper(whisper):
    """Frames → Endpointer → Whisper, exactly as the mic pipeline does."""
    text = "Open notepad please."
    ep = endpoint(np.concatenate([noise(0.8, 0.003), synth(text), noise(1.5, 0.003, 3)]))
    assert wer(text, whisper.transcribe(ep.audio()).text) <= 0.34


# ----------------------------------------------------------------------- TTS
@pytest.mark.network
def test_edge_tts_synthesises_audio():
    audio, sr = EdgeTTS("en-US-AriaNeural").synthesize("Hello, this is a test.")
    assert sr == 24000 and 0.8 < len(audio) / sr < 4 and np.abs(audio).max() > 0.05


def test_edge_tts_bad_voice_raises():
    with pytest.raises(TTSError):
        EdgeTTS("xx-NotAVoice").synthesize("hello")


def test_sapi_offline_tts():
    audio, sr = SapiTTS().synthesize("Offline speech works.")
    assert sr > 8000 and len(audio) / sr > 0.5 and np.abs(audio).max() > 0.01


class FakePlayer(AudioPlayer):
    def __init__(self):
        super().__init__()
        self.played: list[float] = []

    def play(self, samples, samplerate):
        self._stop.clear()
        end = time.time() + len(samples) / samplerate
        while time.time() < end:
            if self._stop.is_set():
                self.played.append(-1)
                return False
            time.sleep(0.01)
        self.played.append(len(samples) / samplerate)
        return True


class ToneTTS:
    name = "tone"

    def __init__(self, fail_on=None):
        self.calls = []
        self.fail_on = fail_on

    def synthesize(self, text):
        self.calls.append(text)
        if self.fail_on and self.fail_on in text:
            raise TTSError("simulated outage")
        return np.zeros(int(0.1 * len(text.split()) * 16000), dtype=np.float32), 16000


def test_speaker_plays_in_order_and_reports_state():
    states = []
    player = FakePlayer()
    spk = Speaker(ToneTTS(), player, on_state=states.append)
    for s in ["one two", "three four five", "six"]:
        spk.say(s)
    assert spk.wait_idle(5)
    assert player.played == pytest.approx([0.2, 0.3, 0.1], abs=0.01)
    assert states[0] is True and states[-1] is False


def test_speaker_stop_interrupts_and_drops_queue():
    player = FakePlayer()
    engine = ToneTTS()
    spk = Speaker(engine, player)
    spk.say("a " * 30)  # 3 s
    spk.say("b " * 30)
    time.sleep(0.3)
    t0 = time.time()
    spk.stop()
    assert spk.wait_idle(2) and time.time() - t0 < 0.5
    assert -1 in player.played and len(player.played) == 1


def test_speaker_falls_back_when_primary_fails():
    errors = []
    player = FakePlayer()
    spk = Speaker(ToneTTS(fail_on="oops"), player, fallback=ToneTTS(), on_error=errors.append)
    spk.say("oops this fails")
    spk.say("this works")
    assert spk.wait_idle(5) and len(player.played) == 2 and errors == []


def test_speaker_reports_error_without_fallback():
    errors = []
    spk = Speaker(ToneTTS(fail_on="x"), FakePlayer(), on_error=errors.append)
    spk.say("x")
    assert spk.wait_idle(3) and errors and "simulated outage" in errors[0]


def test_player_reports_missing_output_device():
    from pipo.audio.player import AudioDeviceError

    with pytest.raises(AudioDeviceError):
        AudioPlayer(device="definitely-not-a-real-device").play(np.zeros(1000, dtype=np.float32), 16000)


def test_microphone_reports_missing_device():
    from pipo.audio.capture import Microphone, MicError

    with pytest.raises(MicError):
        Microphone("definitely-not-a-real-mic", EndpointConfig()).listen()


# --------------------------------------------------------------- device pairing
DEVICES = [
    {"name": "Microsoft Sound Mapper - Input", "hostapi": 0, "max_input_channels": 2, "max_output_channels": 0},
    {"name": "Microphone Array (AMD Audio Dev", "hostapi": 0, "max_input_channels": 2, "max_output_channels": 0},
    {"name": "Headset (Smokin' Buds)", "hostapi": 0, "max_input_channels": 1, "max_output_channels": 0},
    {"name": "Headphones (Smokin' Buds)", "hostapi": 0, "max_input_channels": 0, "max_output_channels": 2},
    {"name": "Speaker (Realtek(R) Audio)", "hostapi": 0, "max_input_channels": 0, "max_output_channels": 2},
    {"name": "Headset (Smokin' Buds)", "hostapi": 2, "max_input_channels": 1, "max_output_channels": 0},
    {"name": "Headphones (Very Long Bluetooth Ea", "hostapi": 0, "max_input_channels": 0, "max_output_channels": 2},
    {"name": "Headset (Very Long Bluetooth Earb", "hostapi": 0, "max_input_channels": 1, "max_output_channels": 0},
]


def test_headset_mic_pairs_with_headset_output():
    from pipo.audio.player import headset_input_for

    assert headset_input_for(None, DEVICES, default_output=3) == 2  # same host API as the output
    assert headset_input_for(3, DEVICES) == 2


def test_laptop_speaker_keeps_system_default_mic():
    from pipo.audio.player import headset_input_for

    assert headset_input_for(None, DEVICES, default_output=4) is None


def test_truncated_mme_names_still_pair():
    from pipo.audio.player import headset_input_for

    assert headset_input_for(6, DEVICES) == 7


def test_configured_mic_wins(monkeypatch):
    from pipo.audio import player

    monkeypatch.setattr(player, "headset_input_for", lambda *a, **k: 99)
    monkeypatch.setattr(player, "prefer_wasapi", lambda idx, *a, **k: idx)  # independent of this PC's devices
    assert player.pick_input_device(5, None) == 5
    assert player.pick_input_device(None, None) == 99


def test_stt_prompt_includes_name_city_and_hints():
    from types import SimpleNamespace

    from pipo.audio.stt import build_prompt

    s = SimpleNamespace(assistant_name="PIPPO", default_city="Jammu", stt_hints="Rahul, Katra , ,Jammu")
    assert build_prompt(s) == "PIPPO, Jammu, Rahul, Katra."
    assert build_prompt(SimpleNamespace(assistant_name="PIPO", default_city="", stt_hints="")) == "PIPO."


def test_prefer_wasapi_twin():
    from pipo.audio.player import prefer_wasapi

    apis = ["MME", "Windows DirectSound", "Windows WASAPI"]
    devs = [
        {"name": "Microphone Array (AMD Audio Dev", "hostapi": 0, "max_input_channels": 2},
        {"name": "Headset (Smokin' Buds)", "hostapi": 0, "max_input_channels": 1},
        {"name": "Headset (Smokin' Buds)", "hostapi": 1, "max_input_channels": 1},
        {"name": "Microphone Array (AMD Audio Device)", "hostapi": 2, "max_input_channels": 2},
        {"name": "Headset (Smokin' Buds)", "hostapi": 2, "max_input_channels": 1},
        {"name": "Microsoft Sound Mapper - Input", "hostapi": 0, "max_input_channels": 2},
    ]
    assert prefer_wasapi(1, devs, apis) == 4  # MME headset -> WASAPI headset
    assert prefer_wasapi(2, devs, apis) == 4  # DirectSound -> WASAPI
    assert prefer_wasapi(0, devs, apis) == 3  # truncated MME name -> full WASAPI name
    assert prefer_wasapi(None, devs, apis, default_input=1) == 4  # system default resolved too
    assert prefer_wasapi(5, devs, apis) == 5  # sound mapper alias untouched
    assert prefer_wasapi(1, devs, ["MME"]) == 1  # no WASAPI on this machine


# ------------------------------------------------------------ browser microphone
def _pcm16(audio: np.ndarray) -> bytes:
    return (np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes()


def _browser_mic(**cfg):
    from pipo.audio.capture import BrowserMicrophone, EndpointConfig

    events = []
    mic = BrowserMicrophone(EndpointConfig(**cfg),
                            on_capture=lambda active, prefer, page: events.append((active, prefer)))
    mic.clients = 1
    return mic, events


def _stream_in(mic, audio: np.ndarray, delay: float = 0.05) -> threading.Thread:
    """Plays the page's role: waits for capture to start, then sends 30 ms binary frames."""
    def run():
        t_end = time.time() + 3
        while not mic._listening.is_set() and time.time() < t_end:
            time.sleep(0.01)
        time.sleep(delay)
        data = _pcm16(audio)
        for i in range(0, len(data), 960):
            mic.push(data[i:i + 960])
            time.sleep(0.001)
    th = threading.Thread(target=run, daemon=True)
    th.start()
    return th


def test_browser_mic_captures_streamed_speech():
    speech = trim(synth("Set a timer for ten minutes."))
    mic, events = _browser_mic(silence_ms=700)
    mic.prefer = "Headset (Smokin' Buds)"
    _stream_in(mic, np.concatenate([noise(0.5, 0.001), speech, noise(1.5, 0.001, 3)]))
    out = mic.listen()
    assert out is not None and abs(len(out) / 16000 - len(speech) / 16000) < 0.8
    assert events == [(True, "Headset (Smokin' Buds)"), (False, "")]  # page asked to start, then to stop


def test_browser_mic_reports_blocked_permission():
    from pipo.audio.capture import MicError

    mic, events = _browser_mic()
    threading.Timer(0.2, mic.fail, args=("Microphone access is blocked for this page.",)).start()
    with pytest.raises(MicError, match="blocked"):
        mic.listen()
    assert events[-1] == (False, "")


def test_browser_mic_times_out_without_audio(monkeypatch):
    from pipo.audio.capture import BrowserMicrophone, MicError

    monkeypatch.setattr(BrowserMicrophone, "START_TIMEOUT_S", 0.4)
    mic, _ = _browser_mic()
    with pytest.raises(MicError, match="didn't send microphone audio"):
        mic.listen()


def test_browser_mic_ignores_frames_when_not_listening():
    mic, _ = _browser_mic()
    mic.push(b"\x00\x01" * 480)
    assert mic._q.empty()


def test_browser_mic_only_owner_page_streams():
    mic, _ = _browser_mic()
    mic.add_page("a")
    mic.add_page("b")  # newest page owns the mic
    mic._listening.set()
    mic.push(b"\x01\x00" * 480, "a")
    assert mic._q.empty()  # ignored: not the owner
    mic.claim("a")  # user pressed Talk on page a
    mic.push(b"\x01\x00" * 480, "a")
    assert mic._q.qsize() == 1
    mic.remove_page("a")
    assert mic.owner == "b"


def test_browser_mic_logs_device_and_level(caplog):
    import logging
    import threading

    from pipo.audio.capture import BrowserMicrophone, EndpointConfig, frames_from_array

    cfg = EndpointConfig(silence_ms=300, listen_timeout_s=3)
    bm = BrowserMicrophone(cfg)
    bm.add_page("p1")
    bm.set_label("Headset (Smokin' Buds)", "p1")
    bm.set_label("ignored", "other-page")
    audio = np.concatenate([np.zeros(8000, np.float32), synth("Hello there, how are you?") * 0.3, np.zeros(16000, np.float32)])

    def feed():
        while not bm._listening.is_set():
            pass
        for f in frames_from_array(audio):
            bm.push(f.tobytes(), "p1")

    t = threading.Thread(target=feed)
    t.start()
    with caplog.at_level(logging.INFO, logger="pipo.audio.capture"):
        bm.listen()
    t.join()
    line = [r.getMessage() for r in caplog.records if "Browser mic" in r.getMessage()][0]
    assert "Smokin' Buds" in line and "peak" in line


def test_language_list_parsing_and_choice():
    from pipo.audio.stt import WhisperSTT, choose_language, parse_languages

    assert parse_languages("en,hi") == ["en", "hi"] and parse_languages("auto") == [] and parse_languages("en") == ["en"]
    assert WhisperSTT("base", "cpu", "int8", "en,hi").language is None
    assert WhisperSTT("base", "cpu", "int8", "hi").language == "hi"
    # Indian-accented English can look a bit "Hindi" to Whisper: English (listed first) keeps it.
    assert choose_language(["en", "hi"], {"en": 0.124, "hi": 0.453}) == "en"
    assert choose_language(["en", "hi"], {"en": 0.001, "hi": 0.949}) == "hi"
    assert choose_language(["en", "hi"], {"en": 0.2, "ur": 0.7, "hi": 0.05}) == "en"  # never a third language


def test_hindi_replies_get_the_hindi_voice():
    from pipo.audio.tts import EdgeTTS, is_hindi

    assert is_hindi("जम्मू में आज धूप है।") and not is_hindi("It's sunny in Jammu, जम्मू.")
    assert not is_hindi("") and not is_hindi("12°C")
    tts = EdgeTTS("en-US-AriaNeural", voice_hi="hi-IN-SwaraNeural")
    assert tts.voice_for("आज मौसम साफ़ है।") == "hi-IN-SwaraNeural"
    assert tts.voice_for("The weather is clear.") == "en-US-AriaNeural"


@pytest.fixture(scope="module")
def whisper_small_multi():
    from pipo.audio.stt import WhisperSTT

    stt = WhisperSTT("small", "auto", "int8", "en,hi")
    stt.load()
    return stt


@pytest.mark.network
def test_whisper_hindi_and_english(whisper_small_multi):
    tr = whisper_small_multi.transcribe(synth("भारत की राजधानी क्या है?", "hi-IN-MadhurNeural"))
    assert tr.language == "hi" and any("ऀ" <= c <= "ॿ" for c in tr.text)
    tr = whisper_small_multi.transcribe(synth("What is the weather in Jammu today?", "en-IN-PrabhatNeural"),
                                        initial_prompt="Jammu.")
    assert tr.language == "en" and "jammu" in tr.text.lower()
